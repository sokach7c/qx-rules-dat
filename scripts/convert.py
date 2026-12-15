#!/usr/bin/env python3
"""Convert MetaCubeX/meta-rules-dat `.list` rulesets to Quantumult X format.

Zero external dependencies (Python 3.11+ standard library only).

Supported conversions:
  - geosite/*.list (Mihomo domain behavior) -> HOST-SUFFIX / HOST / HOST-WILDCARD
    with exact domain-suffix pruning to minimize memory usage on iOS QX.
  - geoip/*.list (Mihomo ipcidr behavior)   -> IP-CIDR / IP6-CIDR (with no-resolve)
    with CIDR deduplication and collapsing via ipaddress.collapse_addresses.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

# Valid domain / wildcard character sets (conservative to avoid breaking QX parser).
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")
_WILDCARD_DOMAIN_RE = re.compile(r"^[a-z0-9_.*?-]+$")
_DISALLOWED_CHARS_RE = re.compile(r"[\s,:/\\@#;]")


@dataclass
class FileStats:
    input_rules: int = 0
    output_rules: int = 0
    pruned_rules: int = 0
    skipped_lines: int = 0


@dataclass
class BatchStats:
    files: int = 0
    geosite_files: int = 0
    geoip_files: int = 0
    input_rules: int = 0
    output_rules: int = 0
    pruned_rules: int = 0
    skipped_lines: int = 0
    empty_files: list[str] = field(default_factory=list)

    def add(self, kind: str, rel_path: str, stats: FileStats) -> None:
        self.files += 1
        if kind == "geosite":
            self.geosite_files += 1
        elif kind == "geoip":
            self.geoip_files += 1
        self.input_rules += stats.input_rules
        self.output_rules += stats.output_rules
        self.pruned_rules += stats.pruned_rules
        self.skipped_lines += stats.skipped_lines
        if stats.output_rules == 0:
            self.empty_files.append(rel_path)


def _strip_comment(raw: str) -> str:
    line = raw.strip()
    if not line or line.startswith(("#", ";", "//")):
        return ""
    for marker in (" #", "\t#", " //", "\t//"):
        idx = line.find(marker)
        if idx != -1:
            line = line[:idx].strip()
    return line


def _is_valid_domain(domain: str) -> bool:
    if not domain or len(domain) > 253 or ".." in domain:
        return False
    labels = domain.split(".")
    return all(_DOMAIN_LABEL_RE.match(label) for label in labels)


def _is_valid_wildcard(pattern: str) -> bool:
    if not pattern or len(pattern) > 253 or ".." in pattern:
        return False
    if _DISALLOWED_CHARS_RE.search(pattern):
        return False
    if "*" not in pattern and "?" not in pattern:
        return False
    return bool(_WILDCARD_DOMAIN_RE.match(pattern))


def _parent_suffixes(domain: str) -> list[str]:
    """Return strict parent suffixes of `domain` from nearest to TLD."""
    parts = domain.split(".")
    return [".".join(parts[i:]) for i in range(1, len(parts))]


def convert_geosite_lines(
    lines: list[str],
    *,
    policy: str = "PROXY",
    prune: bool = True,
) -> tuple[list[str], FileStats]:
    """Convert Mihomo geosite `.list` lines into Quantumult X host rules."""
    stats = FileStats()
    suffixes: set[str] = set()
    hosts: set[str] = set()
    wildcards: set[str] = set()

    for raw in lines:
        item = _strip_comment(raw)
        if not item:
            continue

        # Defensive: skip unsupported prefixes (e.g. regexp:, full:, keyword:).
        if ":" in item or "," in item or "/" in item:
            stats.skipped_lines += 1
            continue

        normalized = item.lower().rstrip(".")
        if not normalized:
            stats.skipped_lines += 1
            continue

        if normalized.startswith("+."):
            domain = normalized[2:]
            if _is_valid_domain(domain):
                stats.input_rules += 1
                suffixes.add(domain)
            else:
                stats.skipped_lines += 1
        elif normalized.startswith("."):
            # Mihomo `.example.com` matches subdomains only (not apex).
            domain = normalized[1:]
            if _is_valid_domain(domain):
                stats.input_rules += 1
                wildcards.add(f"*.{domain}")
            else:
                stats.skipped_lines += 1
        elif "*" in normalized or "?" in normalized:
            if _is_valid_wildcard(normalized):
                stats.input_rules += 1
                wildcards.add(normalized)
            else:
                stats.skipped_lines += 1
        else:
            if _is_valid_domain(normalized):
                stats.input_rules += 1
                hosts.add(normalized)
            else:
                stats.skipped_lines += 1

    if prune:
        kept_suffixes: set[str] = set()
        for domain in sorted(suffixes, key=lambda d: (d.count("."), d)):
            if any(parent in kept_suffixes for parent in _parent_suffixes(domain)):
                continue
            kept_suffixes.add(domain)

        kept_hosts = {
            host
            for host in hosts
            if host not in kept_suffixes and not any(parent in kept_suffixes for parent in _parent_suffixes(host))
        }

        kept_wildcards: set[str] = set()
        for pattern in wildcards:
            if pattern.startswith("*."):
                rest = pattern[2:]
                if "*" not in rest and "?" not in rest:
                    if rest in kept_suffixes or any(parent in kept_suffixes for parent in _parent_suffixes(rest)):
                        continue
            kept_wildcards.add(pattern)
    else:
        kept_suffixes = suffixes
        kept_hosts = hosts
        kept_wildcards = wildcards

    out: list[str] = []
    out.extend(f"HOST-SUFFIX,{d},{policy}" for d in sorted(kept_suffixes))
    out.extend(f"HOST,{h},{policy}" for h in sorted(kept_hosts))
    out.extend(f"HOST-WILDCARD,{w},{policy}" for w in sorted(kept_wildcards))

    stats.output_rules = len(out)
    stats.pruned_rules = max(0, stats.input_rules - stats.output_rules)
    return out, stats


def convert_geoip_lines(
    lines: list[str],
    *,
    policy: str = "PROXY",
    no_resolve: bool = True,
    collapse: bool = True,
) -> tuple[list[str], FileStats]:
    """Convert Mihomo geoip `.list` lines into Quantumult X IP-CIDR/IP6-CIDR rules."""
    stats = FileStats()
    v4_nets: list[ipaddress.IPv4Network] = []
    v6_nets: list[ipaddress.IPv6Network] = []

    for raw in lines:
        item = _strip_comment(raw)
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            stats.skipped_lines += 1
            continue
        stats.input_rules += 1
        if isinstance(net, ipaddress.IPv4Network):
            v4_nets.append(net)
        else:
            v6_nets.append(net)

    if collapse:
        final_v4 = list(ipaddress.collapse_addresses(v4_nets))
        final_v6 = list(ipaddress.collapse_addresses(v6_nets))
    else:
        final_v4 = sorted(set(v4_nets))
        final_v6 = sorted(set(v6_nets))

    suffix = ",no-resolve" if no_resolve else ""
    out: list[str] = []
    out.extend(f"IP-CIDR,{net.with_prefixlen},{policy}{suffix}" for net in final_v4)
    out.extend(f"IP6-CIDR,{net.with_prefixlen},{policy}{suffix}" for net in final_v6)

    stats.output_rules = len(out)
    stats.pruned_rules = max(0, stats.input_rules - stats.output_rules)
    return out, stats


def _render_file(rules: list[str], *, source_label: str, stats: FileStats) -> str:
    header = [
        f"# Source: {source_label}",
        f"# Rules: {stats.output_rules} (input={stats.input_rules}, pruned={stats.pruned_rules})",
    ]
    if not rules:
        return "\n".join(header) + "\n"
    return "\n".join([*header, *rules]) + "\n"


def convert_tree(
    source_root: Path,
    output_root: Path,
    *,
    policy: str = "PROXY",
    no_resolve: bool = True,
    prune: bool = True,
    clean: bool = True,
    upstream_repo: str = "MetaCubeX/meta-rules-dat",
    upstream_branch: str = "meta",
    upstream_sha: str = "",
    target_branch: str = "",
) -> BatchStats:
    """Convert `geo/geosite/*.list` and `geo/geoip/*.list` from `source_root` into `output_root`."""
    geo_src = source_root / "geo"
    if not geo_src.is_dir():
        raise FileNotFoundError(f"Upstream geo directory not found: {geo_src}")

    geo_dst = output_root / "geo"
    if clean and geo_dst.exists():
        shutil.rmtree(geo_dst)

    batch = BatchStats()
    for kind in ("geosite", "geoip"):
        src_dir = geo_src / kind
        if not src_dir.is_dir():
            continue
        dst_dir = geo_dst / kind
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src_file in sorted(src_dir.glob("*.list")):
            raw_lines = src_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            if kind == "geosite":
                rules, file_stats = convert_geosite_lines(raw_lines, policy=policy, prune=prune)
            else:
                rules, file_stats = convert_geoip_lines(
                    raw_lines, policy=policy, no_resolve=no_resolve, collapse=prune
                )
            rel_path = f"geo/{kind}/{src_file.name}"
            dst_file = dst_dir / src_file.name
            dst_file.write_text(
                _render_file(rules, source_label=f"{upstream_repo}@{upstream_branch}/{rel_path}", stats=file_stats),
                encoding="utf-8",
            )
            batch.add(kind, rel_path, file_stats)

    manifest = {
        "schema": "qx-rules-dat/v1",
        "upstream_repo": upstream_repo,
        "upstream_branch": upstream_branch,
        "upstream_sha": upstream_sha,
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "policy_placeholder": policy,
        "geoip_no_resolve": no_resolve,
        "pruned": prune,
        "stats": {
            "files": batch.files,
            "geosite_files": batch.geosite_files,
            "geoip_files": batch.geoip_files,
            "input_rules": batch.input_rules,
            "output_rules": batch.output_rules,
            "pruned_rules": batch.pruned_rules,
            "skipped_lines": batch.skipped_lines,
            "empty_file_count": len(batch.empty_files),
        },
    }
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if target_branch:
        short_sha = upstream_sha[:12] if upstream_sha else "local"
        (output_root / "README.md").write_text(
            "\n".join(
                [
                    f"# qx-rules-dat (`{target_branch}` branch)",
                    "",
                    f"Auto-generated Quantumult X rulesets converted from [`{upstream_repo}@{upstream_branch}`](https://github.com/{upstream_repo}/tree/{upstream_branch}).",
                    "",
                    f"- Upstream commit: `{short_sha}`",
                    f"- Converted files: {batch.files} (geosite={batch.geosite_files}, geoip={batch.geoip_files})",
                    f"- Rules: {batch.output_rules} (pruned {batch.pruned_rules} redundant entries from {batch.input_rules})",
                    "- Layout: `geo/geosite/<name>.list` and `geo/geoip/<name>.list`",
                    "- Metadata: see `manifest.json`",
                    "",
                ]
            ),
            encoding="utf-8",
        )
    return batch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert MetaCubeX/meta-rules-dat `.list` rulesets to Quantumult X `.list` format."
    )
    parser.add_argument("--source", type=Path, required=True, help="Path to upstream repo root containing geo/")
    parser.add_argument("--output", type=Path, required=True, help="Output directory for converted geo/ and manifest")
    parser.add_argument("--policy", default="PROXY", help="Placeholder policy name (default: PROXY)")
    parser.add_argument("--no-prune", action="store_true", help="Disable suffix pruning and CIDR collapsing")
    parser.add_argument("--resolve-geoip", action="store_true", help="Omit ,no-resolve on geoip IP-CIDR rules")
    parser.add_argument("--keep-existing", action="store_true", help="Do not clean output/geo before writing")
    parser.add_argument("--upstream-repo", default="MetaCubeX/meta-rules-dat", help="Upstream repo name for metadata")
    parser.add_argument("--upstream-branch", default="meta", help="Upstream branch name for metadata")
    parser.add_argument("--upstream-sha", default="", help="Upstream commit SHA for manifest tracking")
    parser.add_argument("--target-branch", default="", help="If set, also generate a branch README.md in output dir")
    args = parser.parse_args(argv)

    batch = convert_tree(
        args.source,
        args.output,
        policy=args.policy,
        no_resolve=not args.resolve_geoip,
        prune=not args.no_prune,
        clean=not args.keep_existing,
        upstream_repo=args.upstream_repo,
        upstream_branch=args.upstream_branch,
        upstream_sha=args.upstream_sha,
        target_branch=args.target_branch,
    )
    print(
        f"Converted {batch.files} files (geosite={batch.geosite_files}, geoip={batch.geoip_files}): "
        f"{batch.input_rules} -> {batch.output_rules} rules "
        f"(pruned={batch.pruned_rules}, skipped={batch.skipped_lines})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

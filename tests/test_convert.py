"""Unit tests for Quantumult X ruleset converter."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.convert import convert_geoip_lines, convert_geosite_lines, convert_tree


class ConvertGeositeTests(unittest.TestCase):
    def test_domain_syntax_mapping_and_filtering(self) -> None:
        lines = [
            "# comment",
            "  // another comment",
            "",
            "+.OpenAI.com",
            "chatgpt.com",
            ".sub.example.org",
            "*.cdn.example.net",
            "api-*.test.io",
            "regexp:^foo.*$",
            "invalid,comma.com",
            "bad domain.com",
            "example.com. # trailing dot and inline comment",
        ]
        rules, stats = convert_geosite_lines(lines, policy="PROXY", prune=False)
        self.assertEqual(
            rules,
            [
                "HOST-SUFFIX,openai.com,PROXY",
                "HOST,chatgpt.com,PROXY",
                "HOST,example.com,PROXY",
                "HOST-WILDCARD,*.cdn.example.net,PROXY",
                "HOST-WILDCARD,*.sub.example.org,PROXY",
                "HOST-WILDCARD,api-*.test.io,PROXY",
            ],
        )
        self.assertEqual(stats.input_rules, 6)
        self.assertEqual(stats.output_rules, 6)
        self.assertEqual(stats.skipped_lines, 3)

    def test_suffix_pruning_removes_covered_rules(self) -> None:
        lines = [
            "+.google.com",
            "+.mail.google.com",
            "+.a.b.google.com",
            "google.com",
            "www.google.com",
            "*.docs.google.com",
            "api-*.google.com",  # non-prefix wildcard is preserved conservatively
            "+.googleapis.com",
            "foo.bar.org",
        ]
        rules, stats = convert_geosite_lines(lines, policy="PROXY", prune=True)
        self.assertEqual(
            rules,
            [
                "HOST-SUFFIX,google.com,PROXY",
                "HOST-SUFFIX,googleapis.com,PROXY",
                "HOST,foo.bar.org,PROXY",
                "HOST-WILDCARD,api-*.google.com,PROXY",
            ],
        )
        self.assertEqual(stats.input_rules, 9)
        self.assertEqual(stats.output_rules, 4)
        self.assertEqual(stats.pruned_rules, 5)


class ConvertGeoipTests(unittest.TestCase):
    def test_ipv4_ipv6_collapse_and_no_resolve(self) -> None:
        lines = [
            "# header",
            "1.1.1.0/25",
            "1.1.1.128/25",  # merges with 1.1.1.0/25 -> 1.1.1.0/24
            "1.1.1.42/32",  # covered by 1.1.1.0/24
            "2606:4700::/32",
            "2606:4700:4700::1111/128",  # covered by 2606:4700::/32
            "not-an-ip",
        ]
        rules, stats = convert_geoip_lines(lines, policy="PROXY", no_resolve=True, collapse=True)
        self.assertEqual(
            rules,
            [
                "IP-CIDR,1.1.1.0/24,PROXY,no-resolve",
                "IP6-CIDR,2606:4700::/32,PROXY,no-resolve",
            ],
        )
        self.assertEqual(stats.input_rules, 5)
        self.assertEqual(stats.output_rules, 2)
        self.assertEqual(stats.pruned_rules, 3)
        self.assertEqual(stats.skipped_lines, 1)


class ConvertTreeTests(unittest.TestCase):
    def test_batch_conversion_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "upstream"
            out = root / "dist"
            (src / "geo" / "geosite").mkdir(parents=True)
            (src / "geo" / "geoip").mkdir(parents=True)

            (src / "geo" / "geosite" / "xai.list").write_text("+.x.ai\n+.grok.com\napi.x.ai\n", encoding="utf-8")
            (src / "geo" / "geosite" / "empty.list").write_text("# only comments\n", encoding="utf-8")
            (src / "geo" / "geoip" / "telegram.list").write_text("91.108.4.0/22\n2001:b28:f23d::/48\n", encoding="utf-8")

            batch = convert_tree(src, out, upstream_sha="abc1234")
            self.assertEqual(batch.files, 3)
            self.assertEqual(batch.geosite_files, 2)
            self.assertEqual(batch.geoip_files, 1)
            self.assertEqual(batch.empty_files, ["geo/geosite/empty.list"])

            xai_out = (out / "geo" / "geosite" / "xai.list").read_text(encoding="utf-8")
            self.assertIn("HOST-SUFFIX,grok.com,PROXY", xai_out)
            self.assertIn("HOST-SUFFIX,x.ai,PROXY", xai_out)
            self.assertNotIn("HOST,api.x.ai,PROXY", xai_out)

            tg_out = (out / "geo" / "geoip" / "telegram.list").read_text(encoding="utf-8")
            self.assertIn("IP-CIDR,91.108.4.0/22,PROXY,no-resolve", tg_out)
            self.assertIn("IP6-CIDR,2001:b28:f23d::/48,PROXY,no-resolve", tg_out)

            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["upstream_sha"], "abc1234")
            self.assertEqual(manifest["stats"]["output_rules"], 4)
            self.assertEqual(manifest["stats"]["pruned_rules"], 1)


if __name__ == "__main__":
    unittest.main()

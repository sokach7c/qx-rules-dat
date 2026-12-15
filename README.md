# qx-rules-dat

将 [MetaCubeX/meta-rules-dat](https://github.com/MetaCubeX/meta-rules-dat)（`meta` 分支）中的 `geo/geosite/*.list` 与 `geo/geoip/*.list` 自动转换为 **Quantumult X** 原生 `[filter_remote]` 格式，并每日通过 GitHub Actions 增量发布到独立的 orphan 分支 `qx`。

## 特性

- **1:1 路径与命名对齐**：产物分支 `qx` 严格沿用 `geo/geosite/<name>.list` 与 `geo/geoip/<name>.list`，与 Clash `.mrs` / sing-box `.srs` 完全同名，无需维护额外映射表。
- **零外部依赖**：转换脚本仅使用 Python 3.11+ 标准库，本地和 CI 均可直接运行。
- **面向 iOS 内存优化**：
  - `geosite` 自动执行**域名后缀剪枝**（已存在 `HOST-SUFFIX,google.com` 时自动裁剪冗余的 `HOST,www.google.com`、`HOST-SUFFIX,mail.google.com` 等），大幅缩小超大规则集体积；
  - `geoip` 自动执行 **CIDR 合并与去重**，默认附加 `,no-resolve` 避免触发无效 DNS 解析。
- **防仓库体积膨胀**：转换产物强制发布到单提交 orphan 分支 `qx`，`main` 分支仅保留脚本与工作流；CI 同步前先比对上游 commit SHA，上游无变更直接跳过。

## 语法映射

### `geo/geosite/*.list`

| 上游格式（Mihomo domain） | Quantumult X 输出 |
|---|---|
| `+.example.com` | `HOST-SUFFIX,example.com,PROXY` |
| `example.com` | `HOST,example.com,PROXY` |
| `.example.com` | `HOST-WILDCARD,*.example.com,PROXY` |
| `*.example.com` / 含 `*`、`?` | `HOST-WILDCARD,<pattern>,PROXY` |
| 注释 / 空行 / 不支持语法（如 `regexp:`） | 自动跳过并计入 `manifest.json` 统计 |

### `geo/geoip/*.list`

| 上游格式（Mihomo ipcidr） | Quantumult X 输出 |
|---|---|
| IPv4 CIDR | `IP-CIDR,<cidr>,PROXY,no-resolve` |
| IPv6 CIDR | `IP6-CIDR,<cidr>,PROXY,no-resolve` |

## Quantumult X 配置与自定义规则

`main` 分支同时维护成品配置与自定义规则（不受 `qx` 分支每日强制同步影响）：

- **成品配置**：`QuantumultX.conf`（`https://raw.githubusercontent.com/sokach7c/qx-rules-dat/main/QuantumultX.conf`）
- **自定义规则目录**：`rules/`（原生 Quantumult X 语法，`opt-parser=false`）
  - `rules/category-cryptocurrency.list`：加密货币补充规则

## Quantumult X 引用示例

将仓库推送到 GitHub 并运行一次 `Sync Quantumult X Rules` 工作流后，产物位于 `qx` 分支：

- **GitHub Raw**：`https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/<name>.list`
- **jsDelivr CDN**：`https://cdn.jsdelivr.net/gh/sokach7c/qx-rules-dat@qx/geo/geosite/<name>.list`

在 Quantumult X 的 `[filter_remote]` 中配合 `force-policy` 指定实际策略组即可：

```ini
[filter_remote]
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/category-ads-all.list, tag=广告拦截, force-policy=reject, enabled=true
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/google-gemini.list, tag=Gemini, force-policy=✨ Gemini, enabled=true
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/anthropic.list, tag=Anthropic, force-policy=🔶 Anthropic, enabled=true
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/openai.list, tag=ChatGPT, force-policy=🧠 ChatGPT, enabled=true
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geosite/xai.list, tag=Grok, force-policy=🛸 Grok, enabled=true
https://raw.githubusercontent.com/sokach7c/qx-rules-dat/qx/geo/geoip/cn.list, tag=国内IP, force-policy=🔒 国内服务, enabled=true
```

## 本地运行与测试

```bash
# 运行单元测试
python3 -m unittest discover -s tests -v

# 本地拉取上游并转换到 dist/
git clone --depth 1 --branch meta --filter=blob:none --sparse \
  https://github.com/MetaCubeX/meta-rules-dat.git upstream
git -C upstream sparse-checkout set geo/geosite geo/geoip

python3 scripts/convert.py --source upstream --output dist
```

### 常用参数

- `--policy PROXY`：占位策略名（默认 `PROXY`，在 QX 中由 `force-policy` 覆盖）
- `--no-prune`：关闭域名后缀剪枝与 CIDR 合并
- `--resolve-geoip`：不在 `geoip` 规则末尾附加 `,no-resolve`
- `--keep-existing`：不清空输出目录下的旧 `geo/` 目录

## GitHub Actions 配置说明

工作流位于 `.github/workflows/sync-rules.yml`：

1. **定时同步**：每天 UTC `04:15`（北京时间 `12:15`）自动检查 `MetaCubeX/meta-rules-dat@meta` 最新提交；
2. **手动触发**：可在 Actions 页面手动触发，勾选 `force` 可忽略 SHA 校验强制重建；
3. **权限**：工作流已声明 `permissions: { contents: write }`，首次推送后在仓库 **Settings → Actions → General → Workflow permissions** 确认允许读写即可。

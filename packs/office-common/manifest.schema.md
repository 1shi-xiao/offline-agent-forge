# manifest.json v1 集成协议

所有散列为小写 SHA-256 十六进制，所有文件路径采用 `/`。清单不包含绝对路径、上级跳转或运行时生成的 `__pycache__`。清单的 `schemaVersion` 为 `1`，`id` 与 `runtime_id` 为 `office-common`，`version` 为 `1.0.0`。

| 字段 | 含义 |
| --- | --- |
| `python.version/implementation/platform` | 固定 `3.7.9` / `CPython` / `win_amd64` |
| `frozenBase[]` | 冻结的发行包 `name/version/modules`；`files[]` 为基础包原始文件的 `path/sha256/bytes`，路径相对运行时 site-packages；不含运行时缓存 |
| `modules[]` | 顶层导入 `name`、对应发行包版本 `version` 与 `distribution`；版本是发行包版本，不假设每个模块都具有 `__version__` |
| `packages[]` | 新增发行包固定记录：名称、版本、原始 wheel 文件名、官方 `sourceUrl`、`sha256/bytes`、`metadataUrl/metadataSha256`、`requiresPython/requiresDist`、许可标识和 `licenseFiles[]` |
| `packages[].licenseFiles[]` | 许可副本 `path/sha256`；路径相对本包根目录 |
| `packages[].upstreamAdvisories[]` | 获取官方发布元数据时记录的告警 `id/link/fixedIn`；不承诺完整漏洞扫描 |
| `overlay.directory` | `overlay`，相对本包根目录 |
| `overlay.archive` | `office-common-cp37-win_amd64.zip`，相对本包根目录 |
| `overlay.sha256/bytes` | overlay ZIP 本身的哈希和字节数 |
| `overlay.files[]` | 安装后文件的 `path/sha256/bytes`，`path` 相对目标 `Lib/site-packages/`，也是 ZIP 内部成员路径；禁止覆盖基础包 |
| `excludedFiles[]` | 原始轮子中明确未进入 overlay 的文件、所属包与原因（ReportLab 字体目录、XlsxWriter 宏提取助手） |
| `acceptance.script/report/artifactsDirectory` | 验收脚本、实际验收报告和产物目录，均相对本包根目录 |

文件校验应覆盖清单内全部文件，并拒绝额外 overlay 文件或 archive 内非清单文件。ZIP 是按文件名排序、固定时间戳生成的稳定副本。原始轮子的哈希与安装后 overlay 的哈希是不同层次：原始轮子证明来源，overlay 清单描述实际再分发文件，包括明确的字体排除。

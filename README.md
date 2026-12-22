# Offline Agent Forge · 离线智能体工坊

面向内网、每个人电脑独立运行的 Agent 打包工具。仓库名为 `offline-agent-forge`；现有程序和包名暂沿用 Inner Harness，便于兼容已部署版本。为明确的目标系统和办公场景，组合 Agent 核心、执行运行时与冻结依赖，生成可搬入内网的软件包。

当前版本：**v0.1.0-alpha.2（Windows 预览版）**。LibreOffice 暂未集成。

在 [GitHub Releases](https://github.com/1shi-xiao/offline-agent-forge/releases/tag/v0.1.0-alpha.2) 下载 Win7 SP1 x64 完整办公 EXE 安装包或 ZIP 便携包及 SHA256 校验值。安装或使用前请阅读并接受 [Windows 分发条款](portable/LICENSE-WINDOWS.txt)。

## 打包工具台

双击 `启动离线包构建台.cmd`，或运行 `python -I -B builder/server.py`。选择目标平台、场景与格式，查看依赖，开始打包，下载产物。只显示当前构建；退出后不保存构建状态。已生成的软件包仍保留在输出目录。

当前提供 Win7 SP1 x64 的 Word 基础包、办公合集，以及银河麒麟桌面 V10 SP1 2503 x86_64 的办公合集。Win10、Ubuntu 与其他架构需补充独立配方和目标验证。构建通过只表示文件校验通过，不代表新包已完成目标机验收。

- [工具台使用与素材准备](builder/README.zh.md)
- [公开内容与发布边界](docs/公开内容说明.md)
- [Agent 核心](backend/README.md)
- [办公能力范围](packs/office-common/README.md)
- [已有成品包：使用指南](docs/InnerHarness-简明使用说明.md)
- [开发者：源码测试](tests/README.md)
- [参与贡献](docs/CONTRIBUTING.md) · [安全说明](docs/SECURITY.md) · [第三方声明](docs/THIRD_PARTY_NOTICES.md)

## Agent 工作台

- 支持 OpenAI 兼容模型、流式输出、任务历史、继续执行、停止和归档。
- 多步骤计划、进度和验收依据随会话持久化；支持单任务只读方案模式。
- 支持 Python、独立 Shell 开关、文件浏览、搜索、精确编辑与 Office/PDF 文档分页阅读。
- 提供可自定义技能模板、按工作区共享的记忆与项目笔记，以及工具内容提醒。
- 支持跨任务 Token 用量校准、语义摘要、手动压缩和长任务工具批次压缩。
- 支持工具 Schema 按需加载，常用工具直接可用，其余能力由模型查询后加载，减少上下文占用。
- 构建端支持独立冻结素材目录、输出目录、安装器编译报告及 ZIP/EXE 文件完整性验证。

## 公开组成

| 组成 | 位置与用途 |
| --- | --- |
| 打包平台 | `builder/`、`portable/`、`installer/`、`linux/` 和 `native/sandbox/`：交互、组包、校验、安装与执行限制 |
| 配方配置 | `builder/recipes/`、`packs/office-common/`：目标、场景、版本锁定、依赖清单与验收脚本 |
| Agent 核心 | `backend/`：循环、模型接口、工具协议、上下文、会话与跨系统执行 |
| 成品软件包 | 单独发布的 ZIP / EXE / TAR.GZ，附 SHA256、第三方许可和包内清单 |
| 测试工具 | 各模块 `tests/`、`tests/`、`lab/`：自动化测试和虚拟机验证脚本 |

实验日志、截图、历史报告、虚拟机磁盘、系统镜像、凭据和本机运行配置不属于公开内容。当前研发目录含这些本机资料，不能直接整体压缩作为公开源码。

导出明确的源码候选包：`python -I -B builder/export.py <输出.zip>`。它只读取 `builder/public-source.json` 中逐文件列出的内容，并生成源码哈希清单；不会扫描实验目录或自动加入新文件。成品包与构建素材单独管理，不把整个 `artifacts/` 放进源码。

项目仍处于实验原型阶段。自有源码采用 [MIT 许可证](LICENSE)，第三方原有许可仍然适用；Windows 成品的 UCRT 分发依据及原始第三方许可见[第三方声明](docs/THIRD_PARTY_NOTICES.md)。

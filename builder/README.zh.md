# 离线打包工具台

在准备软件包的构建机上运行，与内网用户的 Agent 工作台分开。双击根目录“启动离线包构建台.cmd”，或执行 `python -I -B builder/server.py`。构建机需要 Python 3.7+ 与冻结素材；不需要模型、Node 或在线安装依赖。仅监听127.0.0.1，由启动入口打开带本次凭据的浏览器页面。不要传递会话文件。

选择目标平台、场景和格式，查看依赖版本，点击“开始构建”。只显示当前这一次的进度和产物，刷新页面可以继续查看；下一次构建替换当前状态，退出服务后不恢复。没有历史列表，不生成或读取 job.json。Agent 使用端自身的任务会话不受影响。

完成后下载软件包、SHA256 和包的配方清单 build-selection.json。安装器还提供编译与文件清单报告。产物保存在 `artifacts/build-console/BUILD-日期-序号/`，不覆盖已有文件；配方清单用于核对运行时、依赖和验收边界，不保存操作过程。重新打开工具台不会索引这些目录，旧包由本人管理。以前版本遗留的实验记录不会自动删除，也不进入公开源码。

| 目标 | 场景 | 格式 |
| --- | --- | --- |
| Win7 SP1 x64 | Word 文档基础包 | ZIP / EXE（附 ZIP） |
| Win7 SP1 x64 | 日常办公合集 | ZIP / EXE（附 ZIP） |
| 麒麟桌面 V10 SP1 2503 x86_64 | 日常办公合集 | TAR.GZ |

Word 基础包使用冻结 CPython3.7.9、python-docx 和 lxml。办公合集额外带入表格、演示、PDF 和图片依赖。Linux 使用独立 CPython3.11.17 与 bubblewrap。Windows 安装器仅支持 Windows 构建机。Win10、Ubuntu、其他架构和麒麟独立 Word 配方尚未注册，界面不可选。

## 配方和素材

`recipes/catalog.json` 注册目标平台和场景，`recipes/kylin-inputs.lock.json`、`recipes/nsis.lock.json` 保存公开的版本、来源与哈希。办公场景依赖由 `packs/office-common/manifest.json` 和 `dependencies.lock.json` 锁定。修改一张卡片不能替代输入准备、构建器支持和目标验收。

冻结二进制素材不在源码 ZIP 内，构建前须按锁文件准备到以下相对位置。默认素材目录为源码目录，也可以通过 `FORGE_MATERIALS_ROOT` 环境变量或启动参数 `--materials-root` 指定另一处本机素材目录。源码和锁文件由当前版本提供。工具台只检查是否存在，真正组包时才逐项校验哈希；缺素材时禁止构建，不在线下载。

- Windows 基础输入：`artifacts/independent-backend-win7-python37-20261014-v2.zip`，哈希固定在 `portable/build.py`。它是独立的构建输入附件，不是任意一个最新成品包；尚不能单凭源码 ZIP 从零重建此基础输入。
- Windows 办公叠加包：`packs/office-common/office-common-cp37-win_amd64.zip`，哈希及文件清单见该目录 manifest。
- Windows 原生执行器：`native/sandbox/inner-harness-sandbox.exe`；源码和编译脚本随源码导出，编译工具需自行准备。
- Linux 素材：按公开 kylin-inputs.lock.json 准备解释器、wheels、bwrap 和许可到 `research/.local/linux-x86_64-inputs/`。这是本机素材缓存，目录名不意味着实验记录随源码公开。
- 安装器编译素材：按 nsis.lock.json 准备 ZIP 和完整解压目录。编译器仅构建时使用，不进入成品软件。

例如，在独立的源码目录中使用已准备好的素材：

```powershell
python -I -B builder/server.py --materials-root "D:\ForgeInputs" --output-root "D:\ForgePackages"
```

默认输出仍为源码目录内的 artifacts/build-console。办公叠加包以已校验的 ZIP 为输入，无需另行解压；如素材目录同时有解压后的 overlay，将逐文件核对其一致性。

关闭浏览器不停止服务。空闲时点击右上角“退出构建台”，构建中不允许退出；终端 Ctrl+C 会等待构建结束。重复运行入口复用当前实例。同一输出根目录只允许一个构建服务。不要在构建过程中替换输出目录。

“文件已校验”不代表目标机验收通过；新包须测试模型协议、执行限制与办公显示。麒麟按原策略由管理员授权固定软件文件，构建台不更改系统防护。

源码职责：catalog.py 读取配方；jobs.py 串行执行并在内存保存当前状态；server.py 提供本机接口；ui/ 提供配置和当前进度；export.py 按 public-source.json 导出源码，不包含实验记录。详见[公开内容说明](../docs/公开内容说明.md)。

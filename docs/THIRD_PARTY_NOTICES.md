# 第三方声明

本项目自有源码采用 [MIT 许可证](../LICENSE)；该许可不替代第三方原有许可证。

## DeepSeek Harness

Agent 后端参考 DeepSeek Harness 的循环、工具与执行语义。Windows 原生写入限制执行器的令牌/ACL 设计改编自固定上游版本 `d743267388641bc76f17c45ce8b4c231aed1d32c`，其 MIT 许可及版权声明保存在 [LICENSE.deepseek](../native/sandbox/LICENSE.deepseek)，再分发相关代码或二进制时须保留。

上游项目：<https://github.com/deepseek-ai/deepseek-harness>。本项目不代表上游官方发行版。

## 办公依赖

Windows 配方的依赖版本、来源、哈希与原始声明见 [依赖锁](../packs/office-common/dependencies.lock.json)，许可原文在 `packs/office-common/licenses/`。基础 python-docx、lxml、CPython 等许可保留在对应冻结运行时和成品包中；源码导出不包含这些二进制素材。

Linux 配方见 [输入锁](../builder/recipes/kylin-inputs.lock.json) 和 [依赖列表](../linux/requirements.txt)。解释器发行物可能含多种组件，bubblewrap 也有独立许可；构建时须保留原文，并核对适用的源码提供等再分发义务，不能将全部成品笼统标为一种许可证。

## 构建工具及系统组件

NSIS 是构建期工具，输入锁见 [nsis.lock.json](../builder/recipes/nsis.lock.json)；它不作为终端用户运行时安装。生成的安装器仍应满足所用 stub 等组件的许可要求。

当前 Windows 冻结运行时包含 Microsoft UCRT 文件。其来源、适用授权和可再分发条件仍待针对当前发行物核实；既有 ZIP/EXE 不能仅因源码准备开源就自动取得公开再分发资格。微软部署文档：<https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment>。

不随项目分发操作系统镜像、Office/WPS、商业字体、浏览器、模型权重或真实办公数据。

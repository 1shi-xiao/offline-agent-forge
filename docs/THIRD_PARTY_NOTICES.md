# 第三方声明

本项目自有源码采用 [MIT 许可证](../LICENSE)；该许可不替代第三方原有许可证。

## DeepSeek Harness

Windows 原生写入限制执行器的令牌/ACL 设计改编自固定上游版本 `d743267388641bc76f17c45ce8b4c231aed1d32c`，其 MIT 许可及版权声明保存在 [LICENSE.deepseek](../native/sandbox/LICENSE.deepseek)，再分发相关代码或二进制时须保留。

上游项目：<https://github.com/deepseek-ai/deepseek-harness>。本项目不代表上游官方发行版。

## 办公依赖

Windows 配方的依赖版本、来源、哈希与原始声明见 [依赖锁](../packs/office-common/dependencies.lock.json)，许可原文在 `packs/office-common/licenses/`。基础 python-docx、lxml、CPython 等许可保留在对应冻结运行时和成品包中；源码导出不包含这些二进制素材。

Linux 配方见 [输入锁](../builder/recipes/kylin-inputs.lock.json) 和 [依赖列表](../linux/requirements.txt)。解释器发行物可能含多种组件，bubblewrap 也有独立许可；构建时须保留原文，并核对适用的源码提供等再分发义务，不能将全部成品笼统标为一种许可证。

## 构建工具及系统组件

NSIS 是构建期工具，输入锁见 [nsis.lock.json](../builder/recipes/nsis.lock.json)；它不作为终端用户运行时安装。生成的安装器包含 NSIS stub 和压缩模块。原始 NSIS 3.11 COPYING（包括 LZMA 特殊链接例外）载于 Windows 分发条款。

Windows 发行包包含 Microsoft UCRT 10.0.10240.16384 的 41 个 x64 DLL，来源为 Windows SDK 的 Redist/ucrt/DLLs/x64 目录。2026-12-21 已逐一核对微软 REDIST.TXT 清单和本机 SDK 原件，包内文件的 SHA256 均与冻结输入及原件一致。微软允许满足 SDK 条款的经典 Windows 应用随包分发这些原始二进制文件。UCRT 的许可归微软所有；项目的 MIT 许可适用于自有源码。完整许可、版权和 NSIS 原始声明随包保留，安装向导显示 [Windows 分发条款](../portable/LICENSE-WINDOWS.txt)，便携版使用前须阅读并接受相同条款。

官方依据：[REDIST.TXT 清单](https://learn.microsoft.com/en-us/legal/windows-sdk/redist)、[Windows SDK 许可第 2(a) 节](https://learn.microsoft.com/en-us/legal/windows-sdk/license)、[UCRT 部署说明](https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment)。

不随项目分发操作系统镜像、Office/WPS、商业字体、浏览器、模型权重或真实办公数据。

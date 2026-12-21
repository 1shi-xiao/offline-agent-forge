# Inner Harness 当前用户离线安装包

构建只读取已经由 `portable/verify.py` 验证的便携 ZIP，不扫描工作目录。
安装内容为该清单列出的全部文件和清单自身；另生成两个维护文件：
`data/installed-product.ini`（产品归属标记）、`data/Uninstall.exe` 和安装失败时生成的 `data/install-error.txt`。
这两个文件位于安装目录内的 `data`，由原有便携校验器排除。实际应用配置、
会话和结果仍全部位于 `%LOCALAPPDATA%\InnerHarness\data`，卸载不会删除。
另外独立读取固定的 `artifacts/independent-backend-win7-python37-20261014-v2.zip`
验证其 SHA256 和清单，把该冻结基础文件集合与 `portable/build.py` 的明确覆盖
清单合并；本版额外从源码目录独立核验 office-common 清单和原生沙盒的字节及身份。
只有 ZIP 自洽的哈希不足以授权新增依赖。拒绝其他任何新增文件，并逐字节验证
没有声明覆盖的冻结后端和运行时未被修改。

构建工具为固定的 NSIS Unicode 3.11，ZIP 缓存及完整性锁分别在
`research/cache/nsis` 与 `builder/recipes/nsis.lock.json`。来自官方 NSIS 指向的
SourceForge HTTPS 下载，不安装到构建电脑，不打包进应用。锁中的 SHA256
是实际下载文件的观测值，并非独立验证的官方签名。构建会校验 ZIP 和全部
解压后的编译器、插件、头文件、安装器 stub 字节。
构建进程显式固定 NSISDIR/NSISCONFDIR 为该已校验目录，并使用 /NOCONFIG，
不读取构建电脑的额外 NSIS 配置。

在仓库根目录使用 Python 3.7+：

```powershell
python -m unittest discover -s installer/tests -v
python installer/build.py --portable artifacts/InnerHarness-offline-current.zip --output artifacts/InnerHarness-setup-current.exe
```

输出文件必须不存在，同时生成 `.exe.sha256` 和 `.exe.build.json`。构建报告
包含精确安装/卸载清单、输入 ZIP 和编译器 SHA256，不包含机器配置或凭据。
保留 ZIP 校验器和其独立提供的 SHA256 文件进行复核。此本地原型未签名。

默认目录为 `%LOCALAPPDATA%\Programs\InnerHarness`，无需管理员权限。
桌面和开始菜单快捷方式执行 bundled `runtime-python\pythonw.exe`，参数为
`-I -B -X utf8 "<安装目录>\app\desktop.py"`，工作目录为安装目录。
卸载项注册在当前用户的
`Software\Microsoft\Windows\CurrentVersion\Uninstall\InnerHarness`。

安装器：`InnerHarness-setup-current.exe /S`；自定义目录可在最后添加
`/D=D:\应用目录\InnerHarness`。NSIS 的 `/D=` 必须为最后参数，不在值外加
引号，值可包含空格。卸载器：`<安装目录>\data\Uninstall.exe /S`。
交互安装和卸载提供明确提示；静默成功退出码为 0，应用正在运行或另一项
安装操作占锁为 20，非空目标目录没有正确归属标记为 21，写入失败为 22。
这些退出码属于实际执行引擎。NSIS 的正常卸载器会先把自身复制到临时目录
并启动子进程；`Uninstall.exe /S` 的初始进程可能在子进程结束前返回 0，
不会转发子进程的 20/22。因此不能仅凭初始进程退出码判定卸载成功，应同时
检查界面提示及应用文件、注册项状态。实验验收为观察直接引擎退出码，可把
卸载器副本放到实验目录，使用 `/S _?=<安装目录>\data` 绕过自动自复制；
这是实验检查方式，日常卸载仍通过注册卸载项或原始卸载器运行。

交互安装向导会显示包内 `LICENSE-WINDOWS.txt` 对应的完整分发条款。静默安装前应确认已接受这些条款。

安装、升级和卸载使用与桌面启动器同一个文件
`%LOCALAPPDATA%\InnerHarness\.installation.lock`，通过 CreateFileW
读写、零共享、OPEN_ALWAYS 持有句柄直到文件变更结束。请先在工作台中
选择退出，等待服务结束后再升级或卸载。只关闭浏览器页不会停止服务。
占用或竞争启动时拒绝变更；未归属本产品的非空目录不能作为安装目录。

卸载只按构建清单逐一 Delete 已安装文件，目录按深度优先用非递归 RMDir。
此外，只删除每个已验证、声明归属的 `.py` 源文件所对应的三个确切可选
字节码路径：`__pycache__/<模块名>.cpython-37.pyc` 及 `.opt-1.pyc`、
`.opt-2.pyc` 变体。标签来自这个固定的 CPython 3.7.9 安装运行时对象，
不会使用构建电脑的 Python 标签。它们在构建报告的 `optionalDerivedCleanup`
中单独记录，不属于 ZIP 清单或构建报告中的必需归属文件。不会用通配符删除缓存；
没有归属源文件的模块缓存、其他 Python 标签和其他未知文件均保留。
删除已知缓存后，只尝试非递归移除空 `__pycache__` 目录及其已知父目录。
未知文件以及其父目录保留；外部用户数据保留。安装目录的 `data` 仅用于
安装器维护，放入其中的其他文件也会保留。此版本的清单对应该安装器版本，
未来版本改变文件清单时需要增加跨版本迁移设计。

安装在提取第一个应用文件前写入归属标记和卸载器，所以提取失败后可以在
同一目录重试。新目录先写临时归属文件再原子重命名；应用文件尚未提取时
若准备失败，会尽力删除本次产生的两个确切归属路径，再非递归移除空目录。
已通过校验的旧归属标记不会被升级截断或被准备失败清理删除。卸载逐个
检查已存在的清单文件，遇到删除失败会返回 22 并
保留归属标记、卸载器和注册信息，不会声称完成卸载。部分文件可能已经
删除，安装此时可能不完整；修复文件权限或关闭占用程序后重试卸载/重装。
已缺失的清单文件会跳过，未知文件导致空目录无法移除不算删除失败。
维护文件最终清理前会临时备份卸载器；若归属标记删除失败，会尝试恢复
卸载器。当前用户卸载注册项在维护文件删除前清理，并检查权限错误；
注册删除失败也返回 22，保留维护文件。后续维护清理失败会尽力恢复注册项。
异常权限或并发权限变更仍可能使归属准备清理、卸载器恢复或注册恢复失败，
需要先修复目录或注册表权限；错误提示不会声称卸载完成或完全回滚。

Windows 7 SP1 x64 是首个实机验收目标；NSIS 支持声明不代替实际安装、
重复启动、退出、卸载及重装验证。Office 界面渲染仍需另行验证。

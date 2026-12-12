# Inner Harness 麒麟桌面测试版

目标：银河麒麟桌面V10 SP1 2503、x86_64，具体通过情况以同一SHA256验收报告为准。Windows、ARM64、龙芯使用各自的包；本包不代表所有Linux均已支持。

完整解压到本人可写目录，执行 `./start.sh`。无需另装Python、pip、Node或Docker。可执行 `./runtime-python/bin/python3 -I -B install-desktop.py` 添加当前用户的应用菜单入口，以后从应用菜单启动。请保留解压目录。双击启动入口使用浏览器工作台，后台日志位于用户数据目录的 `data/.private/desktop.log`。

麒麟开启KySEC应用执行控制时，首次解压的解释器、bwrap及动态库可能显示“未授权程序”“failed to map segment”。这不等同于缺少Python包。应先核验本包SHA256，再由管理员按单位策略在“安全中心→应用防护→应用程序执行控制→高级配置”中授权本软件的固定文件。安装路径变更或升级后可能需要重新授权。仅授权已校验的软件文件，不授权工作目录、临时目录或模型生成脚本，不关闭全局执行控制；本软件不会自动提权修改系统策略。系统安全策略禁止授权时，需要单位运维处理。参见[麒麟官方V10常见问题第17页](https://www.kylinos.cn/upload/1/kycms/20250617/1934877956515139584.pdf)。

配置和历史默认保存在 `~/.local/share/InnerHarness/data`；设置XDG_DATA_HOME时采用该目录下的InnerHarness。首次填写模型地址、模型ID等配置，然后选择并应用工作目录，才能输入任务。文件只写入所选目录与沙盒临时目录。模型仍需能通过内网访问；离线包不包含模型权重或账号。

内含独立CPython3.11、Word/Excel/PPT/PDF/图片处理库、bubblewrap写入沙盒、共用Agent Loop、上下文管理、流式输出和任务管理。办公边界是DOCX/XLSX/PPTX/PDF/CSV/TXT/JSON/PNG/JPEG文件操作，不包含旧DOC/XLS/PPT、宏、OCR、公式计算引擎、Office/WPS桌面自动操控或高保真PDF转换。WPS和字体不在包内；显示效果需目标软件核对。

沙盒必须能在普通用户下建立用户/PID/mount命名空间；失败就拒绝执行。允许工作目录写入，目录外只读；读取和联网没有隔离，不能当作恶意代码容器。系统需提供目标glibc、libcap、libselinux、libpcre2等共享库和桌面浏览器。冻结输入清单记录具体目标；没有通过更高权限运行来替代普通用户验收。

校验：`./runtime-python/bin/python3 -I -B verify-linux.py .`。外部SHA256用于核对下载完整性，不认证发布者。包内data与与源码对应的派生pyc不计入运行后校验。

这是本地兼容性测试包；真实内网模型联调、其他发行版/架构、完整商业授权和第三方再分发审查须分别完成。卸载时先退出工作台，再删除解压目录和应用菜单入口；用户数据和工作目录由本人决定是否保留。

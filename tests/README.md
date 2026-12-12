# 测试和虚拟机验证

测试源码与验证工具属于公开内容；实验日志、截图、历史报告、VM 状态、虚拟磁盘及凭据不属于公开内容。结果应在本机保存，不提交到公开仓库。

## 源码测试

从源码根目录使用所需版本的 Python 执行：

Windows 上先从 `native/sandbox/runner.c` 编译原生执行器，完整沙盒测试不会把缺少执行器当作通过。使用支持脚本所列选项的 MinGW-w64 GCC，例如：

```text
powershell -NoProfile -File native/sandbox/build.ps1 -Compiler C:\toolchain\bin\gcc.exe
```

编译脚本的默认编译器位置是开发机示例，请按本机路径提供 `-Compiler`。测试源码不含 EXE；编译输出不属于公开源码清单。目录权限测试应以普通 Windows 用户完整令牌运行，外层受限测试环境可能无法为自己的测试目录设置 ACL。

```text
python -I -B backend/tests/run_tests.py
python -I -B -m unittest discover -s portable/tests -v
python -I -B -m unittest discover -s builder/tests -v
python -I -B -m unittest discover -s linux/tests -v
python -I -B -m unittest discover -s installer/tests -v
```

后端和工作台测试覆盖模型协议 fixture、循环、上下文、任务会话、执行取消、目录、沙盒错误及网页接口。工具台测试不依赖真实模型或冻结运行时；实际构建测试和安装器测试还需要准备对应冻结输入。缺素材的失败应记录为未准备环境，不能说目标平台不兼容或验收通过。部分平台专用测试会跳过；跳过不代表通过。

## 目标机验证

优先把完整成品包复制进干净测试 VM，按包内自检说明运行，再做办公场景和真实模型联调。Windows 用 verify.cmd / self-test.cmd；Linux 用包内解释器运行 verify-linux.py 和 backend/tests/run_tests.py。需另行核对生成的文档、表格、演示文件在实际办公软件的显示效果。

`lab/` 中的 VirtualBox 脚本保留用于启动、传包和客体运行；包含输出路径约束测试 `lab/tests/test-vm-path-guard.ps1`。使用前阅读脚本并配置本机 VM 名、隔离测试目录、ISO 路径和凭据文件，不向公开目录放入真实密码。仅有 VM 启动成功不能证明客体命令执行成功。

验证顺序：恢复本人基线 → 启动测试 VM → 传入包并核对 SHA256 → 运行自检和场景 → 回收本机证据 → 由测试者决定是否关闭。新包必须对应自己的哈希和实际环境，不沿用旧实验报告。当前用户电脑的运行部署仍为每人本机执行。

`tests/acceptance/` 保留完整成品的办公、长文档上下文、停止继续和任务目录验收脚本。使用各脚本的 `--help` 查看参数；以成品自带解释器运行，显式指定包目录和独立测试输出目录。不需要真实模型密钥，协议使用本机确定性测试服务；真实模型质量需另验。`build-tool-ui.cjs` 是构建机上的浏览器验收工具，需要 Node 和 Chrome（路径按本机调整），不属于终端用户运行时依赖。

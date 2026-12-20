# 独立 Agent 后端候选

Python 3.7+ 标准库内核；本机 HTTP API、持久会话、OpenAI-compatible JSON/SSE 模型接口、显式选择本机 Python 执行工具。当前产品叠加办公能力包和原生写入沙盒，目标机结果以对应不可变发布包的验收报告为准；真实内网模型和办公显示效果需另验。

## 本机运行

上下文用量按 UTF-8 字节和结构余量估算。按模型端点与模型名隔离校准样本，同一工作台的数据目录内跨任务共享，最多使用最近 100 次有效服务端输入用量。至少 5 个样本后取第 90 百分位并增加 10% 余量，支持向上和向下校准。样本不足时系数为 1，校准后最低为 0.25，原始输入容量最多放宽到初始值的 4 倍。样本持久化在本地 SQLite 校准库中，按请求 ID 去重；会话日志保留自身的样本，校准库不可用时回退到会话级校准。服务端未返回有效用量时继续使用已有校准。

多步骤任务可以通过 `update_plan` 维护计划与验收清单。条目包含说明、步骤或验收类型、待处理/进行中/已完成状态，已完成的验收项须附依据。每次更新整体替换清单并写入会话日志，重新打开和上下文压缩后可恢复。计划仍有未完成项时，最终答复后的回合进入暂停，用户可继续任务或要求调整计划。验收依据由模型填写，供用户审阅。

技能库支持任务模板的按需发现和加载，内置办公报告、表格分析、演示文稿、代码审查、任务计划五个流程。用户可在工作台新增、编辑和删除自定义技能，或在本机数据目录的 sessions/.skills 中管理相应 JSON 文件。模板包含 `{input}`，在输入 `/技能名 任务要求` 时展开，原始命令和展开后的任务一同留档。模型可通过 `skill` 工具查看目录或按名称读取正文。技能调用沿用当前任务权限及已安装能力。历史消息不会随模板修改而变化。

工作区知识库提供可持久保存的记忆和项目笔记。模型通过 `save_memory`、`recall_memory`、`forget_memory`、`save_note`、`query_notes` 和 `read_note` 操作记录，用户可在界面查看、搜索、编辑和删除。使用规范化工作目录标识隔离不同项目，同一目录的各个任务共享。检索采用本地关键词匹配，返回记录 ID、来源任务及时间，笔记正文按需读取。数据保存在 sessions/.knowledge.sqlite3；每个项目最多 1000 条，每条正文最多 16 KiB。历史消息中已经引用的知识仍随原始日志保留。

各任务支持独立的 `permissionMode`（auto 或 readonly），重开会话后恢复。“只读 / 方案模式”仅提供固定文件阅读、搜索、知识检索、技能和任务计划工具，收起脚本、Shell、文件修改与知识写入工具；固定文件读取走只读执行器。运行中的任务须先结束或停止才可切换。模型设置和其他任务不受该会话模式影响。

开启本机执行后提供 `list_dir`、`read_file`、`search_files`、`write_file` 和 `edit_file` 工具。它们通过相同的执行器处理工作区相对路径，支持分页浏览、UTF-8 文本按行读取、字面量搜索、创建文件和精确文本替换。覆盖和编辑需要读取时返回的完整 SHA256，内容发生变更或旧文本不唯一时返回 conflict。拒绝路径越界、链接、设备名和多重硬链接，保留原始换行符。单个文本文件限 1 MiB，工具参数仍受执行器输入上限约束，大文件或二进制文件可使用 Python 工具。只读执行模式禁止写入类工具。

配置 `allow_code_execution` 和 `allow_shell_execution` 均为 `true`，并启用 OS 沙箱后，模型可以在任务工作区前台调用 Shell。Windows 7 使用 `cmd`，较新的 Windows 使用 `pwsh`，Linux 使用 `bash`。每次调用启动新进程，支持各自 Shell 的原生管道和重定向，返回退出码及有上限的 stdout/stderr。工具接受可选 `workdir`，必须是工作区内已有目录。超时和停止沿用执行器的进程树清理。PowerShell 入口优先查找本机 PATH 上安装的 PowerShell 7，再选用系统自带的 Windows PowerShell。Windows 7 系统自带的 PowerShell 在实测环境中无法以受限令牌启动，因此使用系统 `cmd.exe`，输出按系统 OEM 代码页读取。当前范围为前台一次性命令。

Windows 7 的 `cmd` 使用指定的 `workdir` 作为本次沙箱写入根，与专用临时目录一起构成可写范围。对已有子目录需要写入时，将各目录分别指定为命令的 `workdir`。

在项目或候选包根目录执行：

    python -I backend/tests/run_tests.py
    python -I backend/demo.py --out research/.local/independent-backend-text-demo

第二条启动一个真实 HTTP 的确定性 OpenAI-compatible fixture，经后端 API 创建会话、执行两轮模型返回的代码、验证历史并下载文件。它不是真实 Qwen，也不测模型生成质量。TXT 示例无外部依赖；使用已安装 python-docx 的解释器可加 --word。Windows 文件采用显式 UTF-8 字节写入，避免 CRLF 改变测试摘要。

候选 ZIP 包含 runtime-python/python.exe 和冻结办公库：

    runtime-python\python.exe -I backend/tests/run_tests.py
    runtime-python\python.exe -I backend/demo.py --word --out research/.local/independent-backend-word-demo

或双击 run-tests.cmd / run-demo-word.cmd；无暂停、无下载。输出和会话在 research/.local 内。DOCX 只检查结构与文字，不承诺分页显示。

## 连接实际内网模型

复制 backend/config.example.json 为被忽略的 backend/config.local.json，填写实际 base_url、模型 id 和 python.executable；相对解释器路径以配置文件所在目录解析。鉴权从配置指定的环境变量读取，不写入配置、仓库或日志。执行模型代码必须在配置中显式设置 allow_code_execution=true；默认 false。

    python -I backend/run.py serve --config backend/config.local.json --port 8765

ZIP 可使用 run-backend.cmd --config backend/config.local.json。默认数据目录 research/.local/independent-backend-data，默认凭据文件为其 .private/backend-token。--storage 和 --token-file 可指定本地私人目录，请勿放入源码跟踪路径。--port 0 可由系统分配端口。启动只显示地址、数据目录与执行开关，不显示密钥。token 首次随机生成并持久化，重启复用；直接 token 符号链接被拒绝。Unix 新文件权限为 0600；Windows 权限继承父目录，请使用本人私有目录。父目录需可信，本实现不提供同账户隔离或 Windows ACL 沙箱。

API 所有路径需 Authorization: Bearer <本地凭据>，包括 /health。凭据应由本地客户端读取私人文件，不从模型消息或终端共享。POST /v1/sessions 必须以 JSON {"workspace":"D:\\本人项目"} 创建会话，不允许缺省目录；POST /v1/sessions/{id}/messages 以 JSON {"text":"任务","workspace":"D:\\本人项目"} 提交，附带目录用于在入队前核对路径是否已被其他窗口更改；GET /v1/sessions/{id} 查询真实目录和 workspaceSelected/workspaceReady；GET /v1/sessions/{id}/events?after=0 查询事件；POST /v1/sessions/{id}/workspace 以 {"workspace":"绝对路径"} 为闲置任务设置目录；POST /v1/sessions/{id}/cancel 取消；GET /v1/sessions/{id}/artifacts/{relative} 下载结果。无明确目录记录的旧任务可以查看但不能继续执行，须先设置目录。绑定 127.0.0.1，限制 Host/Origin，不配置跨域公共访问。

上下文包含已提交的用户、模型、工具结果及有来源的重复调用提醒。按模型窗口减去单次最大输出和安全余量计算输入容量，达到输入容量或窗口的 80% 时，尝试调用当前模型生成持久化的历史语义摘要（调用不提供工具），保留近期完整回合；输入 /compact 可立即压缩已结束的历史。摘要分批生成，采用原始事件序号记录覆盖范围，恢复会话后直接复用。摘要失败时自动回退到本地摘录，必要时缩短完整配对的工具结果；执行状态、结果头尾摘录与原始日志编号保留，用户要求、调用编号和完整参数不改，不重放工具操作。模型服务明确返回 `context_length_exceeded` 时，将输入预算收紧至上次估值的 75%，尝试压缩后重发一次。无法缩短时停止，不重复执行工具。摘要与摘录均可能遗漏细节，原始日志完整保留；必须保留的内容仍超限时拒绝发送。服务返回 usage 时记录实报值，否则标明估算。统计不作为累计用量停止条件。

AgentLoop 没有总轮次、工具次数、总时长或累计 Token 限制。相同工具和规范化参数连续重复 3/5/8 次只提醒。非空无工具最终答复结束；空答复暂停；用户取消或实际协议/执行故障明确结束。turn.end 和状态 API 返回 stop 原因；未正常完成时 turn.notice 提供本地说明，agent.reminder/turn.notice 在界面标为工作台来源。继续通过 /messages 新提交用户回合，不自动重放旧工具。单请求/单工具超时、上下文/输出/日志容量和隔离限制保留。

不配置原生沙盒的独立开发入口不提供文件或网络隔离。产品包启用 workspace-write 时使用受限令牌、Low 完整性与 Job 约束普通文件写入及进程清理，建立限制失败则拒绝执行；读取和联网不隔离。完整边界见 native/sandbox/README.md。工具取消主动终止进程范围；模型请求取消为协作式，DNS 工作线程可暂存但有并发上限。任务期间不安装依赖。

## 任务目录和元数据

`GET /v1/sessions?view=active&q=关键词&offset=0&limit=50` 返回 `sessions,total,nextOffset,warnings`，支持 active/archived/all、摘要检索、分页，置顶优先/最近活动排序。`POST /v1/sessions/{id}/metadata` 接受 title/pinned/archived 的非空子集，返回任务摘要；标题1–80字、布尔字段严格校验。运行中的任务拒绝更改；归档后的任务在 service.submit 中拒绝执行，恢复后重新校验工作目录。

内部UUID保持稳定；首条已接收请求在本地提炼标题，无额外模型请求。显示元数据在 task.json 原子保存，列表只读扫描未加载历史，或使用现存 live Journal 的已提交快照，不创建 Journal、不做恢复或改写。缓存满时只关闭闲置会话，不限制磁盘任务历史为32条；有问题的任务用只读记录和 warnings 单独标明。分页 nextOffset=null 表示结束。

## 离线构建与核验

    python -I backend/scripts/build_candidate.py --out artifacts/independent-backend-candidate.zip

构建器只读取固定 SHA256 的 artifacts/win7-x64-probe-kit-20261012.zip，按原 kit-manifest.json 逐文件校验 runtime-python，加入当前 backend 源码和测试。不会使用可变研究环境中的库，不下载 Node 或其他资源。候选中的 independent-backend-manifest.json 列出文件校验值；ZIP 同目录提供 .sha256。解包后可运行 runtime-python\python.exe -I backend/scripts/build_candidate.py --verify . 核验所有清单文件。摘要用于检查完整性，不证明发布者身份。包标记 targetQualified=false。

模型消息会发往配置的内网模型服务。日志与产物可能包含任务资料，应保存在私人目录；源代码测试使用公开模拟文本。未提供真实模型接口和 Win7 完整测试环境时，相应验收保持待验证。

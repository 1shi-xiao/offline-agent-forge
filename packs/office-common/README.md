# office-common 1.0.0 离线办公能力包

本包为 Inner Harness 的 CPython 3.7.9 / Windows x64 文件处理扩展，运行身份为 `office-common`。基础 `python-docx 0.8.11`、`lxml 4.9.4` 保持不变。模型可生成 Python 脚本，组合这些库在用户选定的目录内处理文件；库本身不需要联网、Office、WPS、Docker 或 Node。

## 日常场景和验收边界

| 场景示例 | 库与操作范围 | 边界 |
| --- | --- | --- |
| “按这份内容生成中文周报，加入明细表，再修改第二段” | python-docx：创建 DOCX、中文段落、表格、保存后重新读取和修改 | 不处理旧 DOC；不执行宏；不保证任意模板的视觉排版与 Word 完全一致 |
| “把 CSV 整理成 XLSX，设置金额格式，写入合计公式” | csv / openpyxl：UTF-8 BOM、引号/逗号/换行往返，XLSX 读写、格式、公式保存 | 可写公式，不提供计算引擎；openpyxl 保存的新公式在 `data_only=True` 下没有已算缓存 |
| “生成带柱状图的汇总表” | XlsxWriter：新建 XLSX、柱状图、公式和显式提供的结果缓存，再用 openpyxl 读取 | XlsxWriter 新建文件，不读取或原地修改现有文件；示例中的公式缓存需由脚本提供，不是库执行公式 |
| “生成中文汇报幻灯片，放上表格与本地图片” | python-pptx / Pillow：文字、表格、PNG 图片、保存后重新读取和修改 | 不处理旧 PPT；不承诺动画、复杂模板、嵌入对象等完整保真；不驱动 PowerPoint 窗口 |
| “提取这份文本 PDF；每页拆开，再按指定顺序合并” | pypdf：文本提取、页数核验、拆分、逆序合并和再次提取 | 无 OCR；图形页没有文本时得到空字符串；复杂字体、阅读顺序、表格还原、加密 PDF 不在验收范围 |
| “把结果生成一个基础 PDF” | ReportLab：内置 Helvetica 字体指标，生成两页英文文本 PDF 并以 pypdf 核对内容 | 不附带字体文件；中文及其他字体需要用户自行提供并确认使用权；未验收中文 PDF 字体呈现 |
| “把 CSV 转 JSON，并生成 TXT 汇总” | 标准库 csv/json/pathlib：中文、换行、数值求和、文件回读 | CSV 无格式/工作表；编码、分隔符和数值规则需由脚本按任务指定 |

验收使用合成数据，不使用真实办公文件。`acceptance.py` 是可复用的完整脚本示例，每个测试都会实际创建并回读文件；运行脚本可生成本机验收结果与产物；既有结果文件和产物不随公开源码导出。四类损坏输入均应抛出异常，图形 PDF 应明确得到空文本。


## 包与许可

| 发行包 | 固定版本 | 用途 | 许可 |
| --- | --- | --- | --- |
| openpyxl | 3.0.10 | XLSX 读取、编辑、格式 | MIT |
| et_xmlfile | 1.1.0 | openpyxl 的 XML 写入依赖 | MIT |
| python-pptx | 0.6.23 | PPTX 创建与编辑 | MIT |
| Pillow | 9.5.0 | 图片读写、尺寸及格式支持 | HPND；附带第三方许可全文 |
| XlsxWriter | 3.1.9 | 新建 XLSX 与图表 | BSD-2-Clause |
| pypdf | 3.17.4 | PDF 读取、提取、拆分合并 | BSD-3-Clause |
| reportlab | 3.6.13 | 基础 PDF 输出 | BSD-3-Clause |
| typing_extensions | 4.7.1 | pypdf 在 Python 3.7 下的类型依赖 | PSF-2.0 |
| defusedxml | 0.7.1 | openpyxl 自动使用的 XML 解析防护 | PSF-2.0 |

以上仅安装默认运行依赖，不安装开发/文档/加密扩展。全部文件来自 `pypi.org` 的官方发布元数据及 `files.pythonhosted.org`；文件名、字节数、SHA-256、Python 版本约束、原始依赖声明和源地址均在 `dependencies.lock.json`。许可原文保留在 `licenses/` 和 overlay 中。原始轮子缓存位于仓库 `research/cache/office-common/`，不从开发环境扫描或拷贝包。

版本与内容约束：0.6.21 的 python-pptx 仅提供源码发行包，选择官方通用 wheel 0.6.23 ，具体目标机兼容性仍需验收。ReportLab 3.6.12 的官方元数据记录 CVE-2023-33733，采用仍支持 CP37 的 3.6.13。为满足不分发字体的边界，明确去除 ReportLab wheel 内的 `reportlab/fonts/`；同时不安装 XlsxWriter 附带的 `vba_extract.py` 命令行助手，因宏不在范围内。两包的安装记录 RECORD 同步去除这些条目；其余文件均逐字节等于校验后的原始 wheel，未重编译。

Python 3.7 兼容意味着保留历史依赖。Pillow 9.5.0 和 pypdf 3.17.4 的官方元数据含已知安全告警，锁及清单的 `upstreamAdvisories` 保留来源记录；相关修复版本可能要求更新的 Python。`defusedxml` 不会消除图片/PDF 解码器的风险。此包的功能验收不是恶意文件安全认证，系统写限制也不等同于读取、网络或完整进程隔离。

不包含 Office/WPS 程序、商业字体、任何字体程序、模型权重、pandas、宏、COM、GUI 自动化、旧 DOC/XLS/PPT 二进制格式、扫描件 OCR、通用 Office/PDF 高保真互转或公式计算引擎。没有对字体、打印机、Office 查看器或 Win7 上的逐页视觉输出做认证。

## 运行和复现

最终产品内，从产品根目录运行：

```powershell
& '.\runtime-python\python.exe' -B '.\packs\office-common\acceptance.py' --out '.\office-check' --report '.\office-check-results.json'
```

仓库中已有官方缓存时，下面的 build 完全离线；fetch 只用于首次取得固定轮子，不在终端用户机器上执行：

```powershell
python packs/office-common/build.py fetch
python packs/office-common/build.py build --base D:/build-inputs/cp37/runtime-python --stage research/.local/office-common-cp37/runtime-python
python packs/office-common/build.py verify
& 'research/.local/office-common-cp37/runtime-python/python.exe' -B packs/office-common/acceptance.py --out packs/office-common/acceptance-artifacts --report packs/office-common/acceptance-results.json
```

build 拒绝覆盖已有 overlay、ZIP 或 stage，避免悄悄改变固定产物。重新制作新版本应先单独保留旧版并选择新的版本输出；不要在原有冻结发行目录中安装依赖。示例命令的 `python` 只用于标准库下载/组装工具；办公功能验收必须使用上面明确指定的 CP37 可执行文件。

## 集成接口

详见 `manifest.schema.md`。集成时仅将 `overlay.files` 列出的文件叠加到运行时 `Lib/site-packages/`；所有路径都应验证在该目录内，逐个核验 SHA-256 和字节数，同时校验 ZIP。不要从整个研究 stage 或开发环境导入额外包。保留本包文档、许可、锁、清单和验收脚本；最终打包后须再次使用成品自带 Python 跑验收，研究 stage 成功不能代替成品证据。

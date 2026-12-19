# ChartProof — 护理病例校对审核系统

HIS 录入后的护理文书质量检查辅助工具：单机 Windows 桌面软件 + **本地运行的网页版**，默认离线运行。对从 HIS 导出的 PDF（以及纸质打印件/屏幕照片）做一次自动校对，输出可查看、可定位、可打印的问题清单、复核清单和人工检查清单，责任人员对照清单回 HIS 修改。

需求基线：`护理病例校对审核系统需求说明（详细版 V7）.md`（FR-01～FR-54 全量实现，不分期）。

> 本系统只检查“写得全不全、前后一致不一致、写法是否符合科室约定”，不替代 HIS，不给出诊断、治疗或用药建议，不替代质控人员下结论。“未发现已配置规则问题”不等同于绝对合格。

## 主要功能

- **导入与归组**：PDF / JPG / JPEG / PNG / HEIC（批处理、文件夹导入、失败逐条提示）；患者组、患者信息、病例概况、母婴身份预留；照片合并/调序/旋转/拆分双页/拆出页面；PDF 再次导入新版本（保留历史）。
- **解析与识别**：逐页文本层有效性判定（有效直接提取，无效转本地 RapidOCR）；图像预处理（EXIF 方向、裁边、去歪斜、增强）；页级/字段级识别质量检查；后台任务队列、进度与失败原因。
- **模板与字段**：12 类预置文书模板（配套开发自造模拟样本，真实 HIS 导出 PDF 到位后另建/校准模板）；模板版本管理；图形化框选字段区域；样本页测试提取；勾选框、签名区域、体温曲线图样判读。
- **规则引擎与两层台账**：94 类问题类型 + 75 条预置规则（L1 63 / L2 9 / L3 3），规则族含单文书、跨文书一致性、应有文书、医嘱频次、全文检索；条件类型含必填/空项、时间先后与间隔、频次、数值范围/计算、文本匹配、词典匹配、名册匹配、跨文书相等、多人同人关系、勾选/签名区域、签名图样相似度、应有文书存在性等；例外清单、字段质量门槛、版本快照、标准测试用例（361 个全部通过）。
- **清单与结论**：问题清单、复核清单、人工检查清单；结论按 不合格 > 待人工复核 > 无法校对 > 未发现已配置规则问题 计算；点击定位到原页高亮；识别文字与字段值人工校正后重跑本地规则（保留修正人/时间与原值）；问题处理标记、备注、“已在 HIS 修改”登记与处理留痕。
- **打印与导出**：打印预览、系统打印对话框直接打印、导出 PDF；结构化结果导出 JSON / Excel / CSV（患者标识可选，不含接口密钥）。
- **数据与系统管理**：SQLite 本地库；原始文件只读保留；增量备份、校验、恢复（恢复前自动备份）、备份位置与保留份数；作废/回收站/物理清理；操作日志查询；系统设置与版本信息；**无需登录、无需选择操作人，双击打开直接进入主界面可用**（日志同时记录 Windows 用户名，打印/记录上的默认操作人为“本机操作人”）。
- **可选大模型辅助（默认关闭）**：关闭时软件不发起任何网络请求；开启须知情确认；OpenAI 兼容接口；标识遮蔽；测试连接；多模态识别（AI 来源、须人工确认）；语义检查（只生成“AI 提示”复核项，校验引用原文）；模型调用记录与请求/响应本机留存；API Key 只存数据目录 `config/llm.key`，不写库、不写日志、不进备份和导出。
- **界面“大道至简”（V7 体验优化）**：打开即用、无登录弹窗；主窗口顶部四步流程引导条（导入文书 → 开始校对 → 处理问题与复核 → 打印清单 / 标记已在 HIS 修改）动态提示下一步；没有病例时显示“三步开始使用”欢迎页，可一键**载入演示病例（模拟数据）**；工具栏与工作台账单只保留主操作，其余收进“更多 ▾”；右侧只默认显示问题清单/复核清单/人工检查，字段值、规则执行记录、处理留痕收进“更多视图 ▾”；主操作按钮统一高亮。参考两个 Next.js 原型项目的优点与问题见 [`docs/参考项目评审与改进说明.md`](docs/参考项目评审与改进说明.md)。
- **本地网页版（新增）**：标准库 `http.server` 本地服务 + 原生 HTML/CSS/JS 界面，零前端构建、离线可用；**只监听 `127.0.0.1`**，与桌面版共用同一 SQLite 数据目录与服务层（不是另写一套假实现）；双击根目录 **`启动网页版.bat`** 自动启动并打开默认浏览器。覆盖患者组列表、导入 PDF/照片、自动校对、原页预览与文字块校正、问题/复核/人工检查、字段与规则执行（更多视图）、打印预览、导出 PDF/Excel/JSON/CSV、真实备份校验/恢复与打印隐私设置；规则台账与模板只读查看。详见 [`docs/网页版使用说明.md`](docs/网页版使用说明.md)。

## 快速开始（开发环境）

```powershell
# Python 3.11（64 位）+ 依赖
.venv\Scripts\python -m pip install -e .[dev]

# 运行桌面版（无需登录/选择操作人，打开直接进主界面；数据目录自动使用 D:\ChartProof，没有 D 盘则为 C:\ChartProof，可在设置中迁移）
.venv\Scripts\python -m chartproof

# 运行本地网页版（在根目录直接双击 启动网页版.bat 也可以；会自动打开默认浏览器，使用期间保持命令行窗口开启）
.venv\Scripts\python -m chartproof.web
# 可选参数：--port 8765（被占用自动顺延）、--no-browser、--strict-port、--data-dir D:\某目录
# 默认只监听 127.0.0.1；如需局域网访问必须显式加 --allow-lan（网页版没有登录鉴权，请确认网络可信）

# 生成开发自造模拟样本（标准病例 + 缺陷病例 + 答案卡 + 模板）
.venv\Scripts\python tools\make_sim_docs.py --out sim_samples

# 刷新预置模板 JSON
.venv\Scripts\python tools\make_sim_docs.py --write-presets

# 测试与静态检查
.venv\Scripts\python -m pytest tests -q          # 快速测试（含界面冒烟与网页版接口测试）
.venv\Scripts\python -m pytest tests\unit\test_web.py -q  # 仅网页版接口测试
.venv\Scripts\python -m pytest tests -q -m slow  # 真实 OCR 慢测（3 个）
.venv\Scripts\python -m ruff check src tests tools

# 交付资料：规则台账 Excel/JSON/CSV、应有文书清单、模拟样本、版本清单、依赖锁定
.venv\Scripts\python tools\make_deliverables.py

# 本机实测（真实照片只在本机 .local/ 下使用，结果不进交付物）
.venv\Scripts\python tools\measure_photos.py

# 离线可执行程序与分发包（需开发机安装 PyInstaller；Inno Setup 6 可选）
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# 打包后离线自检（不联网、不读写正式数据目录）：验证预置数据、OCR 模型加载、PDF 导出与界面装配
dist\ChartProof\ChartProof.exe --self-test --self-test-out=selftest.json
```

## 目录结构

```text
src/chartproof/
  config.py / util.py / presets.py / operator.py / version.py / launch.py
  ledger.py                        两层规则台账服务（同步/版本/测试用例/导入导出）
  db/                              SQLite 连接、结构迁移、仓储
  core/ocr.py core/pdf.py          本地 RapidOCR 后端、PDF 文本层判定与提取
  core/imaging/                    预处理、勾选/签名判读、曲线读数、双页拆分
  core/templates/                  模板模型、区域/锚点/表格/勾选/签名/曲线提取、身份与类型建议
  core/rules/                      规则模型、条件处理器、引擎、结论、标准用例生成
  core/quality.py                  页级/字段级识别质量
  services/                        设置、名册与操作人、患者组、词典、模板、文书、任务队列、识别、校对流水线、结果处理、校正、导出打印版式、备份恢复、AI、审计、演示病例载入
  services/demo.py                 一键载入演示病例（桌面版与网页版共用）
  simdocs/                         开发自造模拟文书与配套模板生成器（全部为自造数据）
  presets/                         doc_types / problem_types / check_items / field_names / dictionaries / rules / templates
  ui/                              PySide6 界面（主窗口、工作台、台账、模板管理、词典名册、设置、日志、AI 记录、备份恢复、回收站、打印）
  web/                             本地网页版（server.py 标准库 HTTP 服务、pdf_export.py 独立 PDF 导出子进程、static/ 原生前端）
测试入口：启动网页版.bat           双击启动本地网页服务并自动打开浏览器
tests/unit/                        单元测试、界面冒烟测试与网页版接口测试（全部自造数据）
tools/                             模拟样本、交付资料、真实照片实测脚本
docs/                              安装、使用、网页版使用、规则维护、大模型辅助、备份恢复说明、参考项目评审与本机实测报告（Markdown + Word）
deliverables/                      规则台账、映射表、应有文书清单、模拟样本、版本清单、依赖锁定
packaging/                         PyInstaller spec、Inno Setup 脚本、构建脚本
```

## 默认数据目录

```text
<数据目录>/                         默认 D:\ChartProof（没有 D 盘时 C:\ChartProof）
  db/chartproof.db                 SQLite 数据库（WAL、外键、事务）
  originals/<患者组>/<文书>/        原始 PDF / 照片（只读）
  working/<文书>/pages/            页面渲染图/照片工作副本/缩略图（可重建缓存）
  backup/<时间戳>/                 备份集（位置可配置）
  exports/                         导出的清单与结构化结果
  ai/calls/                        模型请求与响应留存（不含密钥）
  config/llm.key                   模型接口密钥覆盖（不进备份和导出）
  templates/ rules/ dictionaries/  用户修改的模板/规则/词典
  logs/                            运行日志目录
```

## 测试与验收现状

- 快速测试：251 通过（含 14 个界面/校正测试、3 个网页版接口与流程测试）；慢测：3 通过（真实 RapidOCR 识别图片型 PDF）。
- 本地网页版已在本机浏览器实测：工作台列表、病例详情（12 份文书 / 9 条问题）、点击问题定位原页高亮、人工检查清单、字段值视图、规则台账、模板与字段、设置与备份均正常渲染，浏览器控制台无错误；`启动网页版.bat` 启动与健康检查通过。
- 修复了一个此前未覆盖的隐患：同一数据目录再次启动（桌面版重开 / 网页版 PDF 导出子进程）时，预置模板同步会因删除 `template_field` 触发外键约束失败；现改为按字段编码原地更新并保留 `template_field.id`，已补回归测试。
- 规则标准测试用例：361 个全部通过（见 `deliverables/规则台账_94类问题类型与规则映射.xlsx`）。
- 模拟样本端到端：标准病例 12 类文书 0 问题 0 待复核；缺陷病例预期规则全部命中并可定位到原文与坐标。
- 真实照片（12 张，含真实患者信息，仅本机 `.local/` 实测）：全部导入、预处理、识别、质量检查、定位不崩溃，详见 `docs/本机实测报告.md`（脱敏汇总）。
- **离线安装包与可执行程序**：已用 PyInstaller 6.22.3 构建 `dist\ChartProof\ChartProof.exe`（随带 Python 运行时、PySide6、RapidOCR 模型 3 个、预置数据），用 Inno Setup 6.7.4 编译 `packaging\output\ChartProof-Setup-0.1.0.exe`，并生成离线分发包 `packaging\output\ChartProof-0.1.0-win64.zip`；冻结后的 exe 与静默安装后的 exe 均通过 `--self-test`（预置 75 规则/94 问题类型/12 模板、OCR 引擎实际加载推理、PDF 导出、离屏主窗口装配全部通过），校验值见 `packaging\output\SHA256SUMS.txt` 与 `deliverables\打包产物清单.json`。
- **尚未完成的外部条件**：真实 HIS 导出的 PDF 与业务方补充的 8 类文书样本尚未到位，预置模板目前对应开发自造模拟样本（版式与模拟件严格对应），真实版式到位后需在“模板与字段管理”中新建/校准模板并补入答案卡；大模型辅助的真实接口联调需提供可用接口后验证（开关关闭状态、配置界面、遮蔽、失败降级、调用留痕已有自动测试）；目标参考机与 150 份批量压测待在真实环境补测。

## 数据与隐私

- 真实照片（`病例照片/`）与业务资料（`护理文书问题/`）含真实患者信息，仅用于本机实测，已加入 `.gitignore`，不进入代码仓库；测试用例、模拟样本与交付资料全部使用自造数据（如“测试患者甲”“T000001”）。
- 大模型接口的内置密钥文件 `src/chartproof/llm_defaults.json` 已加入 `.gitignore`，不进入仓库；仓库只提供模板 `src/chartproof/llm_defaults.example.json`。需要内置服务时复制为 `llm_defaults.json` 并填入自己的接口密钥，或在“设置 → 大模型辅助设置”中配置自定义接口与 API Key（密钥保存在本机数据目录 `config/llm.key`，不写库、不进日志、不进备份/导出）。
- 默认离线；大模型辅助默认关闭；开启时发送前遮蔽患者标识，调用留痕不含密钥；日志只记操作要素（患者用代号），不记密钥和患者姓名。
- 本软件仅作为文书质量控制辅助工具，不改变原始病历的法律效力和医护人员的书写责任；最终由责任人结合临床实际判断。

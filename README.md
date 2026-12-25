# ChartProof V8 — 护理文书智能审核（本地知识库 + 大语言模型网页版）

ChartProof V8 是面向护理文书质控的本地 Web 服务：上传护理文书 PDF 后自动识别患者身份、建立/归并病例，结合**本地知识库（RAG）+ 文书类型 Prompt 技能包 + 大语言模型语义审核**输出可核验的问题清单，支持护士长反馈纠偏并沉淀为技能/知识的新版本。

> 本系统只检查“写得全不全、前后一致不一致、写法是否符合科室约定”，不替代 HIS，不给出诊断、治疗或用药建议，不替代质控人员下结论。“未发现已配置规则问题”不等同于绝对合格。

## 快速开始

1. 使用项目自带虚拟环境（或 Python 3.11）：
   ```powershell
   .venv\Scripts\python.exe -m chartproof_v8
   ```
   Windows 下也可以直接双击根目录的 **`启动V8网页版.bat`**。
2. 浏览器访问：**`http://127.0.0.1:8770/`**（默认只监听本机）。
3. 在“模型日志与设置”页填写自己的云端模型 API Key（内置默认云端模型见下），或新增自定义 OpenAI 兼容模型（如本地网关）。
4. 回到首页，直接拖拽/选择护理文书 PDF，系统会自动识别身份、建病例并审核新病例。

常用参数：

```powershell
.venv\Scripts\python.exe -m chartproof_v8 --port 8770 --host 127.0.0.1 --no-browser --data-dir D:\ChartProof\v8
```

- 默认数据目录：`D:\ChartProof\v8`（无 D 盘时 `C:\ChartProof\v8`），可用 `--data-dir` 或环境变量 `CHART_PROOF_V8_DATA_DIR` 覆盖；
- 数据目录包含：`v8.db`、`originals/<case_id>/`、`working/pages/`、`skills/`、`knowledge/`、`versions/`、`feedback/`、`config/`、`logs/v8.log`；
- 网页静态资源与默认配置在 `src/chartproof_v8/static/`、`src/chartproof_v8/llm_defaults.json`。

## 模型配置

- 内置云端默认配置：`src/chartproof_v8/llm_defaults.json`（**不含 API Key**，可随包分发）：
  - SenseNova（商汤）：`deepseek-flash`（默认显式 `reasoning_effort: none`）
  - AMD：`DeepSeek-V4.1-Flash`
  - TokenFuture：`deepseek-v4-1-flash-1214`
- 页面配置：“模型日志 → 模型接口与 API Key”可编辑模型名称、模型 ID、Base URL、`reasoning_effort`（默认不发送该参数，仅显式配置时发送），填写/清除 API Key，新增/删除自定义模型，或恢复默认云端模型；
- 密钥保存位置：`<数据目录>/config/llm.key`（也兼容 `<数据目录父目录>/config/llm.key`、`ROOT/config/llm.key` 与环境变量 `CHART_PROOF_LLM_KEY`）；密钥不写入数据库、调用日志、接口响应；
- 审核自动按配置顺序切换模型（主 → 备 → 三备）：
  - 401/403/404/400 等配置类错误直接切换，不重复空跑第二轮；
  - 429/5xx/网络/超时等可重试错误自动重试一轮；
  - 单次超时默认 120 秒，指“模型无新输出”的空闲超时（持续流式输出不会因总耗时超过 120 秒被中断）；
  - 不支持流式或部分参数的接口自动降级（串联去除 `reasoning_effort`/`stream_options` 或非流式请求），`stream must be false`、中文“不支持 stream 模式”等均可自动兼容；
  - 输出 `max_tokens` 默认 `131072`（128K，适配 1M 上下文档模型；输入上下文已全量发送不截断），可在设置页调整（1024–131072）；
  - 修改模型或 API Key 未保存直接点“测试连接”会自动保存且不覆盖页面输入；保存下方系统设置或清除单行密钥不会吞掉其他未保存的模型修改；
  - 审核可点击“取消审核”，取消后不写入本次结果。

## 主要功能

- **导入与病例**：首页直接上传 PDF，自动识别姓名/住院号/床号/入院日期/科室；病例按**病案号主号**归并（忽略 `_1/_2` 分支与入院日期差异），姓名“某某之子/某某之女”按孕妇“某某”归一，同主号母婴文书归入同一病例，主号不同即使同名也不混用；同一批导入中未识别身份的文书优先归入本批唯一已识别病例并提醒；重复内容 PDF 自动跳过并提示；病例列表支持按姓名/住院号/病例编号/床号/科室搜索；病例内上传后弹出一个合并结果窗口（汇总新文书、失败/重复提醒和其他患者文书去向，标题已 HTML 转义），可随时选择“立即审核”（单份聚焦/多份全量），中途切换页面也不会审错病例。
- **智能审核**：全量审核或聚焦单文书审核，完整时间线与全部页面原文（不截断）送入模型；脱敏日期采用独立占位符 `【D0】【D1】…`（同日不同格式用 `【D0_2】` 区分）并按原始写法还原，不会误改“维生素D3”等医学写法；跨年无年份日期结合相邻完整日期与入院日期推断（支持 12 月→次年 1 月连续记录）；床号按前缀/语境脱敏且表头专用脱敏，短数字床号不误伤日期与生命体征；同类型多份文书用 `HL#ID` 标签区分并按 `document_id` 核验证据；`rule_ref` 只保留本次实际注入的技能/知识 ID；新问题与历史问题按文书合并，保留人工“已确认/已忽略”状态。
- **问题清单**：每条问题显示所属文书、页码、证据核验状态、原因与建议；支持按文书筛选（全部/各文书/跨文书）与状态筛选；点击问题可在 PDF 原页红框高亮并自动滚动到证据位置（忽略模型附加的引用前缀；电子体温单等文本层图表文书也能按坐标高亮；若证据只引用了表格表头行，则改为高亮问题所涉及列的数据单元格而非表头）；删除文书同步清理依赖跨文书上下文的问题，不残留失效问题；PDF 预览对 HIS 导出的未内嵌宋体等中文字体文书统一按仿宋（FangSong，英文/数字沿用仿宋字形，避免 `LOA` 等字母重叠）渲染，原 PDF 不改动，找不到仿宋字体时自动回退。
- **反馈纠偏闭环**：问题可提交护士长反馈；反馈中心支持 AI 生成技能/知识草稿、人工编辑发布、版本历史与回滚；草稿禁止脱敏占位符写入并在生成与入库前做本地通用化清理（不还原为真实患者信息）；提交时固化关联问题快照，已忽略/已处理反馈可重新打开；同类型唯一技能自动更新不重复新建。
- **技能包与知识库**：Markdown 文件持久化，版本归档在 `versions/`；技能包页支持按文书类型筛选；默认 13 个技能、95 条知识条目；未改动的内置官方技能升级时自动更新并归档旧版，用户自行修改过的技能不覆盖；知识检索在本机内存 SQLite FTS5（中文 2/3-gram 分词 + BM25 加分）与事件标签/文书类型综合打分，每次审核按启用条目重建索引保证实时同步，检索词覆盖全文风险事件不丢后段跌倒/压力性损伤条款。
- **整改文档**：护士长可在“整改文档”页多选病例（按已确认/待确认/已忽略问题范围，默认仅纳入已确认问题），系统对文书签名区域（表格行最右侧签名列与底部签名栏）做 RapidOCR 识读，把每个问题归属到对应责任人并按人名分组；每位责任人单独生成一份 A4 整改通知单 PDF（仿宋字体，含问题说明、整改建议、原文依据与签字确认栏），每份 PDF/每页页眉只出现该责任人姓名，不会同页出现两人，便于打印分发；支持单责任人导出、每人一份 ZIP、合并 PDF 三种导出方式；OCR 结果按文书缓存于 `working/signatures/`，姓名可人工修改或合并后导出。
- **日志与统计**：模型调用日志、流式输出实时展示、token 消耗统计（首页与日志页口径一致）、运行日志 `logs/v8.log`；旧版 `max_tokens=6000`（无版本号）或 v2 旧默认 `32768` 设置会自动升级为新默认 `131072`，新版本明确保存后的自定义值按用户值保留。

## 目录结构

```text
src/chartproof_v8/
  __init__.py / __main__.py
  server.py            本地 HTTP 服务与 API
  audit.py             PDF 导入、脱敏摘要、技能/RAG 组装、审核与问题合并、反馈草稿
  store.py             SQLite 存储、技能/知识 Markdown 集合与版本历史
  llm.py               大模型客户端（流式、失败切换、取消、日志）
  live.py              实时输出状态仓库
  config.py / util.py / log.py
  pdf.py                PDF 文字层解析与页面渲染
  rectification.py      整改文档：签名 OCR、按责任人分组、整改通知单 PDF/ZIP 导出
  deidentify.py         患者标识脱敏与还原
  kb_rag.py             本地知识库检索（SQLite FTS）
  timeline.py           跨文书摘要与时间线
  llm_defaults.json     默认云端模型配置（不含密钥）
  assets/chartproof.png
  presets/quality_standards.json  默认知识库种子
  static/               原生 HTML/CSS/JS 前端
tests/
  conftest.py
  unit/test_v8.py               V8 接口/存储/审核/模型切换/导入等测试
  unit/test_pdf.py              PDF 解析与渲染测试
  unit/test_ai_rag_pipeline.py  脱敏/知识库检索/时间线/实时状态测试
  unit/test_rectification.py    整改文档签名归属/分组/PDF 导出测试
启动V8网页版.bat
pyproject.toml
护理病例校对审核系统需求说明（详细版 V8）.md
docs/网页版使用说明.md
```

> 说明：旧版本 V7 桌面端（PySide6 UI）、本地 exe 打包脚本与产物、旧规则/OCR 引擎、旧网页版及“参考代码”已清理；`docs/` 中除 `网页版使用说明.md` 外的其他文件为 V7 阶段历史文档，V8 请以本 README 和 V8 需求说明为准。`病例照片/`、`护理文书问题/`、`deliverables/` 为业务资料与历史交付数据，保留未动。

## 开发与测试

```powershell
# 安装依赖（运行时依赖：numpy / Pillow / pypdfium2 / pymupdf / pdfplumber / openpyxl / reportlab / rapidocr / onnxruntime；开发另需 pytest / ruff）
.venv\Scripts\python.exe -m pip install -e ".[dev]"
# 运行测试
.venv\Scripts\python.exe -m pytest tests -q
```

## 数据与隐私

- `病例照片/`、`护理文书问题/` 包含真实患者信息，请勿公开传播；对外部署或开源前请脱敏或移除。
- 真实 API Key 只保存在本机数据目录 `config/llm.key`，请勿提交到代码仓库或随安装包分发；随包提供的 `src/chartproof_v8/llm_defaults.json` 不含任何密钥。
- 测试用例、模拟样本与交付资料均使用自造数据（如“测试患者甲”“T000001”“界面测试甲”）。

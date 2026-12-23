// 预置数据：12 类文书、94 类问题类型（附录 A）、规则台账（6.3 / 附录 B）、词典、应有文书清单（6.9）、测试用例
export const DOC_TYPES: { code: string; name: string; desc: string }[] = [
  { code: "TW", name: "体温单", desc: "体温、脉搏、呼吸、血压、疼痛、大便、体重等" },
  { code: "YZ", name: "医嘱单", desc: "长期/临时医嘱，频次与时间链的来源文书" },
  { code: "FM", name: "分娩单", desc: "分娩记录、用药、诊断、手术/操作名称" },
  { code: "CC", name: "产程单", desc: "产程观察、宫口、先露、胎心、宫缩" },
  { code: "CY", name: "催产单", desc: "缩宫素静滴催产记录" },
  { code: "XSE", name: "新生儿单", desc: "新生儿记录、Apgar、转科" },
  { code: "DC", name: "待产单", desc: "待产记录、胎心监测、转科/转产房" },
  { code: "HC", name: "核查单", desc: "临产、接产、产后 2 小时核查" },
  { code: "HL", name: "护理单", desc: "护理记录单（疼痛评估、出入量）" },
  { code: "TZ", name: "体征单", desc: "生命体征、心电监护" },
  { code: "XT", name: "血糖单", desc: "血糖监测记录" },
  { code: "BZ", name: "病重单", desc: "病重护理记录" },
];

// [序号, 文书简称, 问题类型, 条数]
export const PROBLEM_TYPES: [number, string, string, number][] = [
  [1, "TW", "疼痛评估缺失/未评", 165], [2, "TW", "大便记录缺失或不规范", 123], [3, "TW", "生命体征/血压/TPR漏录", 69],
  [4, "TW", "体重缺失或错误", 61], [5, "TW", "其他记录问题", 22], [6, "TW", "转科/转出/出院时间不符", 20],
  [7, "TW", "数值或时间记录错误", 18], [8, "TW", "分娩/手术/清宫未录", 13], [9, "TW", "出入量记录问题", 10],
  [10, "TW", "勾选/标记漏", 9], [11, "TW", "体温未按频次监测", 7],
  [12, "YZ", "临时医嘱漏签字/未签字", 87], [13, "YZ", "医嘱未接/未执行", 85], [14, "YZ", "新生儿医嘱未接/未改", 81],
  [15, "YZ", "会诊医嘱未接/未签", 23], [16, "YZ", "与医嘱时间/记录不一致", 18], [17, "YZ", "其他记录问题", 12],
  [18, "YZ", "医嘱下错/未取消(医生侧)", 8],
  [19, "FM", "诊断不全或错误", 40], [20, "FM", "卡孕栓用法错误", 36], [21, "FM", "手术/操作名称错或空项", 16],
  [22, "FM", "时间不一致", 13], [23, "FM", "产后2h膀胱评估缺失", 10], [24, "FM", "签名/勾选问题", 9],
  [25, "FM", "其他记录问题", 8], [26, "FM", "错别字/备注错误", 7], [27, "FM", "缩宫素/益母草用法未写", 6],
  [28, "FM", "与新生儿单/体温单信息不符", 3], [29, "FM", "出院评估/交接单未评估", 1],
  [30, "CC", "先露位置/检查方式未写", 30], [31, "CC", "宫颈韧度/硬度记录问题", 27], [32, "CC", "预产期错误", 23],
  [33, "CC", "胎次/胎位/时间等错误", 19], [34, "CC", "胎心记录缺失/重复/间隔过长", 17], [35, "CC", "膀胱/小便评估缺失", 16],
  [36, "CC", "破水/破膜记录错误", 12], [37, "CC", "其他记录问题", 7], [38, "CC", "宫缩记录缺失或与催产单不符", 6],
  [39, "CC", "无痛记录缺失或重复", 3], [40, "CC", "转手术室/转产房时间缺失", 3], [41, "CC", "错别字/附注错误", 2],
  [42, "CY", "预产期错误", 8], [43, "CY", "胎次/其他缺项", 6], [44, "CY", "宫缩记录错误或与产程不符", 5],
  [45, "CY", "缩宫素滴数/浓度错误", 4], [46, "CY", "膀胱/小便评估缺失", 4], [47, "CY", "破水/破膜写错", 3],
  [48, "CY", "胎心记录缺失", 2], [49, "CY", "其他记录问题", 2],
  [50, "XSE", "转科时间/原因/医嘱问题", 18], [51, "XSE", "5分钟/10分钟评分缺失或错误", 16], [52, "XSE", "签名与医嘱执行人不一致", 12],
  [53, "XSE", "孕周/孕产次/畸形信息错误", 9], [54, "XSE", "其他记录问题", 5], [55, "XSE", "腕带/脚印/皮肤接触等处置漏项", 2],
  [56, "DC", "胎心漏记或间隔超4小时", 43], [57, "DC", "转科/转产房/接手术室记录缺失", 40], [58, "DC", "与医嘱/产程单时间不符", 18],
  [59, "DC", "入院/交接胎心未记录", 17], [60, "DC", "表头/年份/时间录入错误", 16], [61, "DC", "其他记录问题", 12],
  [62, "DC", "预产期/孕产史/既往史等基本信息错误", 6], [63, "DC", "出入量未总结/记录", 5],
  [64, "HC", "漏项/空项/未填全", 64], [65, "HC", "勾选错误(备血/抗生素/缩宫素/母乳/皮肤接触)", 28], [66, "HC", "医师工号/签名问题", 22],
  [67, "HC", "其他记录问题", 22], [68, "HC", "临产/核查时间错误", 20], [69, "HC", "合并症/并发症/特殊情况漏登", 13],
  [70, "HC", "整份未建/未建立", 12], [71, "HC", "产后2h核查未建/未录", 10], [72, "HC", "操作者与清点者同一人", 2],
  [73, "HL", "疼痛评估缺失", 17], [74, "HL", "出入量/入院护理记录缺失", 2], [75, "HL", "错别字", 1], [76, "HL", "其他记录问题", 1],
  [77, "TZ", "血压tid未勾选/漏记", 30], [78, "TZ", "体温未按2h/频次监测", 30], [79, "TZ", "心电监护未勾选/无医嘱", 23],
  [80, "TZ", "单次时段漏记录", 15], [81, "TZ", "血氧漏记", 4], [82, "TZ", "数值/时间错误", 3],
  [83, "TZ", "分娩后2h体征未录", 3], [84, "TZ", "其他记录问题", 3],
  [85, "XT", "餐后/空腹血糖漏测漏记", 39], [86, "XT", "执行者/签名与医嘱不一致", 20], [87, "XT", "时间段错误", 6],
  [88, "XT", "其他记录问题", 4], [89, "XT", "无医嘱多测或医嘱不符", 1],
  [90, "BZ", "下病重无生命体征", 21], [91, "BZ", "接班评估缺失", 6], [92, "BZ", "出入量无小结/入量未计", 5],
  [93, "BZ", "其他记录问题", 4], [94, "BZ", "大小便性状/颜色未记录", 4],
];

export type RuleSeed = {
  no: string; name: string; pt: number[]; docs: string[]; tier: "L1" | "L2" | "L3"; sev: string; cond: any; sug: string;
  msg?: string; fam?: string; basis?: string; prem?: string; req?: string[]; ex?: string[]; ai?: boolean; aiInstruction?: string; loc?: string; fields?: string;
};
const DT_RE = "(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2}日?[ T]*\\d{1,2}[:：时]\\d{2})";
const TIME_RE = "\\d{1,2}[:：]\\d{2}";
const SIG_RE = "(护士|签名|签字|执行者|执行人|接)\\s*[:：]?\\s*[\\u4e00-\\u9fa5A-Za-z0-9]{2,}";

export const RULES: RuleSeed[] = [
  { no: "R-ALL-01", name: "年份或日期时间明显错误", pt: [60, 7], docs: ["*"], tier: "L1", sev: "严重", cond: { type: "year_check" }, sug: "核对年份、日期、时间是否录入错误", prem: "文书中出现完整日期时间", basis: "附录B 通用；6.3 R-ALL-01（默认口径：早于2020年或晚于当前年份）", fields: "全文日期时间" },
  { no: "R-ALL-02", name: "应有文书存在性检查", pt: [], docs: ["*"], tier: "L1", sev: "警告", fam: "应有文书", cond: { type: "document_presence", exclude: ["HC"] }, sug: "确认文书是未导出还是未建立；未建立请回 HIS 补建", prem: "病例概况已填写分娩方式", req: ["deliveryMode"], basis: "6.9 应有文书清单初稿；FR-45" },
  { no: "R-ALL-03", name: "必填项为空", pt: [64], docs: ["*"], tier: "L1", sev: "警告", cond: { type: "empty_fields" }, sug: "补填该项内容；确无内容请写明“无”", basis: "附录B 通用：必填项为空；核查单五段无空项", loc: "以冒号结尾且无内容的文字行" },
  { no: "R-ALL-04", name: "疑似非本患者文书", pt: [], docs: ["*"], tier: "L2", sev: "提示", cond: { type: "identity_check", excludeCodes: ["XSE"] }, sug: "核对表头姓名/住院号，确认是否复制粘贴残留或归组错误", basis: "FR-02", ex: [] },
  { no: "R-ALL-05", name: "错别字与描述规范", pt: [26, 41, 75], docs: ["*"], tier: "L3", sev: "提示", cond: { type: "checklist" }, sug: "人工通读核对错别字和描述规范", ai: true, aiInstruction: "检查文书文字中的错别字、病历用语不规范之处，只引用原文，不要推测。", basis: "附录B 分娩单/护理单：错别字与描述规范" },

  { no: "R-TW-01", name: "入院生命体征", pt: [3], docs: ["TW"], tier: "L1", sev: "严重", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "入院", label: "入院当日", terms: ["体温", "脉搏", "呼吸", "血压"], mode: "all" }] }, sug: "补录入院当日体温、脉搏、呼吸、血压", prem: "已识别到入院记录", basis: "6.3 R-TW-01；附录B 体温单", fields: "入院行 T/P/R/Bp" },
  { no: "R-TW-02", name: "大便记录成对", pt: [2], docs: ["TW"], tier: "L1", sev: "警告", cond: { type: "paired_terms", a: "大便次数", b: "大便量", labelA: "大便次数", labelB: "大便量" }, sug: "大便次数与量应成对记录，请补齐", basis: "6.3 R-TW-02；附录B 体温单" },
  { no: "R-TW-03", name: "疼痛评估时点缺失", pt: [1, 73], docs: ["TW", "HL"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 2, anchors: ["入院", "术前", "分娩", "开全", "产后\\s*(2|两)\\s*(小时|h)", "无痛后"].map((a) => ({ anchor: a, label: a.replace(/\\s\*|\(.*?\)|\\/g, ""), terms: ["疼痛"], mode: "all" })) }, sug: "在对应时点补录疼痛评估", prem: "文书中出现入院/术前/分娩/开全/产后2小时/无痛后等时点", basis: "6.3 R-TW-03；附录B 疼痛评估时点" },
  { no: "R-TW-04", name: "疼痛评分≥4分未复评", pt: [1, 73], docs: ["TW", "HL"], tier: "L1", sev: "警告", cond: { type: "score_reeval", pattern: "疼痛[^\\d\\n]{0,8}(\\d{1,2})", threshold: 4, follow: "复评|再评|止痛|镇痛|措施|处理|药物" }, sug: "补录复评分值及止痛措施；复评分值不能与上次相同且无干预", basis: "6.3 R-TW-04；附录B 疼痛评估" },
  { no: "R-TW-05", name: "无痛/术后体温频次", pt: [11, 78], docs: ["TW", "TZ"], tier: "L1", sev: "警告", cond: { type: "max_gap", pattern: "体温", thresholdMinutes: 120, unlessOrder: "测体温", profileAny: ["analgesia", "surgery"] }, msg: "体温记录间隔超过 {th} 分钟（应每2小时一次）：{prev} 至 {next}", sug: "核对并补录漏测时点的体温", prem: "无医嘱频次可依据；病例概况为无痛分娩或有手术", basis: "6.3 R-TW-05；附录B 体温单/体征单" },
  { no: "R-TW-06", name: "体重记录缺失", pt: [4], docs: ["TW"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "入院|分娩|手术", label: "入院/分娩/手术当日", terms: ["体重|卧床"], mode: "any" }] }, sug: "补录体重；卧床不能测请写“卧床”", basis: "6.3 R-TW-06；附录B 体温单" },
  { no: "R-TW-07", name: "体温单数值范围", pt: [7], docs: ["TW"], tier: "L1", sev: "警告", cond: { type: "multi", conds: [
    { type: "number_range", label: "体温", pattern: "体温\\s*[:：]?\\s*(\\d{2}(?:\\.\\d)?)", min: 34, max: 42, unit: "℃" },
    { type: "number_range", label: "脉搏", pattern: "脉搏\\s*[:：]?\\s*(\\d{2,3})", min: 30, max: 220, unit: "次/分" },
    { type: "number_range", label: "呼吸", pattern: "呼吸\\s*[:：]?\\s*(\\d{1,2})", min: 5, max: 60, unit: "次/分" }] }, sug: "核对数值是否录入错误", basis: "数值范围类规则（默认范围，待科室确认）" },

  { no: "R-YZ-01", name: "临时医嘱执行记录", pt: [12], docs: ["YZ"], tier: "L1", sev: "严重", cond: { type: "line_require", linePattern: "临时|临嘱", exclude: "已取消|作废|停止", window: 1, require: [{ re: TIME_RE, label: "执行时间" }, { re: SIG_RE, label: "护士签名" }] }, sug: "补录执行时间和护士签名（回 HIS 补签）", prem: "有效且未取消的临时医嘱", basis: "6.3 R-YZ-01；附录B 医嘱单", loc: "临时医嘱行及其后一行" },
  { no: "R-YZ-02", name: "医嘱未接/未执行", pt: [13, 15], docs: ["YZ"], tier: "L1", sev: "严重", cond: { type: "line_require", linePattern: "检查|会诊|静滴|肌注|口服|注射", exclude: "已取消|作废|停止", window: 1, require: [{ re: "(?<!未)(已接|已执行|已接收|接收|执行)", label: "已接/已执行确认" }] }, sug: "检查/会诊/用药类医嘱应接收并执行确认；会诊需有结果或“未到”说明", basis: "6.3 R-YZ-02；附录B 医嘱单" },
  { no: "R-YZ-03", name: "新生儿医嘱归属", pt: [14], docs: ["YZ"], tier: "L2", sev: "提示", cond: { type: "keyword_hint", pattern: "新生儿|婴儿", limit: 3 }, msg: "新生儿医嘱：请核对医嘱对象是否正确、有无重复或被覆盖、是否已接", sug: "核对新生儿医嘱归属、接收与执行", basis: "6.3 R-YZ-03；母婴归组方式待科室确认" },

  { no: "R-FM-01", name: "卡孕栓用法词典", pt: [20], docs: ["FM"], tier: "L1", sev: "严重", cond: { type: "drug_usage", drugs: ["卡孕栓"] }, sug: "卡孕栓途径应为舌下含服、口服、肌注、直肠给药；请回 HIS 更正", prem: "出现“卡孕栓”；药名词典非空", basis: "6.3 R-FM-01；附录B 分娩单" },
  { no: "R-FM-02", name: "诊断完整性提示", pt: [19], docs: ["FM"], tier: "L3", sev: "提示", cond: { type: "checklist" }, sug: "核对诊断是否完整（巨大儿≥4000g、急产、绕颈、产后出血、裂伤、死胎、胎窘、球拍胎盘等）", ai: true, aiInstruction: "核对分娩单诊断是否与出生体重、产程、并发症等描述相符，是否有遗漏（如出生体重≥4000g未见巨大儿）。只引用原文。", basis: "6.3 R-FM-02；附录B 分娩单" },
  { no: "R-FM-03", name: "缩宫素/益母草用法", pt: [27], docs: ["FM"], tier: "L1", sev: "警告", cond: { type: "drug_usage", drugs: ["缩宫素", "益母草"] }, sug: "补写用法、途径、剂量", basis: "附录B 分娩单" },
  { no: "R-FM-04", name: "产后2小时膀胱评估", pt: [23], docs: ["FM"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 2, anchors: [{ anchor: "产后\\s*(2|两)\\s*(小时|h)", label: "产后2小时", terms: ["膀胱"], mode: "all" }] }, sug: "补记产后2小时膀胱充盈度评估", basis: "附录B 分娩单" },

  { no: "R-CC-01", name: "先露位置/检查方式未写", pt: [30], docs: ["CC"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "查体|宫口开全|开全", label: "查体及宫口开全记录", terms: ["先露", "检查方式|肛查|阴道检查|阴检"], mode: "all" }] }, sug: "补记先露位置和检查方式", basis: "6.3 R-CC-01（字段能否稳定提取以实测为准）" },
  { no: "R-CC-02", name: "膀胱/小便评估", pt: [35, 46], docs: ["CC", "CY"], tier: "L1", sev: "警告", cond: { type: "required_terms", terms: ["膀胱|小便|排尿|导尿"], mode: "any" }, sug: "补记膀胱/小便评估（2小时未解需导尿并记录）", basis: "附录B 产程单/催产单" },
  { no: "R-CY-01", name: "停滴记录", pt: [45], docs: ["CY"], tier: "L1", sev: "严重", cond: { type: "multi", conds: [
    { type: "line_require", linePattern: "停滴", window: 0, require: [{ re: TIME_RE, label: "停止时间" }] },
    { type: "after_forbid", anchor: "停滴", anchorLabel: "停滴", forbid: "\\d+\\s*滴|滴数|剂量" }] }, sug: "停滴须写停止时间，停滴后不再写剂量/滴数", basis: "6.3 R-CY-01；附录B 催产单" },

  { no: "R-XSE-01", name: "Apgar 评分齐全", pt: [51], docs: ["XSE"], tier: "L1", sev: "严重", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "Apgar|评分", label: "Apgar 评分", terms: ["(?<!\\d)1\\s*(分钟|min|')", "(?<!\\d)5\\s*(分钟|min|')", "(?<!\\d)10\\s*(分钟|min|')"], labels: ["1分钟评分", "5分钟评分", "10分钟评分"], mode: "all" }] }, sug: "补记1、5、10分钟 Apgar 评分", basis: "6.3 R-XSE-01" },

  { no: "R-DC-01", name: "胎心时间间隔（默认阈值）", pt: [56], docs: ["DC"], tier: "L1", sev: "严重", cond: { type: "max_gap", pattern: "胎心", thresholdMinutes: 240, unlessOrder: "胎心监测" }, msg: "相邻胎心记录间隔超过4小时：{prev} 至 {next}", sug: "核对并补齐缺失的胎心记录", prem: "待产时段内至少两条可信胎心记录，且没有可依据的医嘱频次", basis: "6.3 R-DC-01；附录C.1", ex: ["跨午夜缺日期"] },
  { no: "R-DC-02", name: "入院/交接胎心未记录", pt: [59], docs: ["DC"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 2, anchors: [{ anchor: "入院|交接", label: "入院/交接", terms: ["胎心"], mode: "all" }] }, sug: "入院或交接时应记录胎心", basis: "6.3 R-DC-02" },
  { no: "R-DC-03", name: "胎心记录符合医嘱频次", pt: [56, 34, 48], docs: ["DC", "CC", "CY"], tier: "L1", sev: "严重", fam: "医嘱频次", cond: { type: "order_frequency", orderTerm: "胎心监测", recordPattern: "胎心", orderDocs: ["YZ"] }, sug: "按医嘱频次补齐胎心记录", prem: "医嘱单中有胎心监测医嘱且频次可解析；无则由 R-DC-01 兜底", basis: "FR-48；6.3 R-DC-03；附录C.2" },
  { no: "R-DC-05", name: "转产后先总结出入量", pt: [63], docs: ["DC"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "转产后|接手术|转手术", label: "转产后/接手术前", terms: ["出入量|总结|小结"], mode: "any" }] }, sug: "转产后/接手术前先总结出入量", basis: "附录B 待产单" },

  { no: "R-HC-01", name: "核查单应建已建", pt: [70, 71], docs: ["*"], tier: "L1", sev: "严重", fam: "应有文书", cond: { type: "document_presence", codes: ["HC"] }, sug: "顺产/顺转剖病例应建核查单（临产、接产、产后2小时），确认未建立请回 HIS 补建", prem: "病例概况已填写，且分娩方式为顺产或顺转剖（前提经人工确认后生效）", req: ["deliveryMode"], basis: "6.3 R-HC-01；FR-45；附录C.3" },
  { no: "R-HC-02", name: "操作者与清点者不得同一人", pt: [72], docs: ["HC"], tier: "L1", sev: "严重", cond: { type: "same_person", labelA: "操作者", labelB: "清点者" }, sug: "操作者与清点者应为不同人员，请更正", basis: "附录B 核查单" },
  { no: "R-HC-03", name: "医师工号/姓名核对", pt: [66], docs: ["HC", "YZ"], tier: "L2", sev: "提示", cond: { type: "staff_check" }, sug: "只显示工号不显示姓名、或工号与名册不符，请核对签名", basis: "附录B 通用；FR-47 人员名册" },

  { no: "R-BZ-01", name: "下病重无生命体征", pt: [90], docs: ["BZ"], tier: "L1", sev: "严重", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "下病重|转\\s*ICU|病重", label: "下病重/转ICU", terms: ["生命体征|体温|脉搏|呼吸|血压"], mode: "any" }] }, sug: "下病重或转ICU即刻应记录生命体征与首次评估", basis: "6.3 R-BZ-01" },
  { no: "R-BZ-02", name: "病重接班评估", pt: [91], docs: ["BZ"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 2, anchors: [{ anchor: "接班", label: "接班", terms: ["评估|评分|病情"], mode: "any" }] }, sug: "白班、夜班接班评估应齐全", basis: "附录B 病重单" },
  { no: "R-BZ-03", name: "出入量小结/总结", pt: [92], docs: ["BZ"], tier: "L1", sev: "警告", cond: { type: "if_then_terms", if: "出入量|入量|尿量", ifLabel: "出入量", then: "小结|总结", thenLabel: "小结/总结" }, sug: "出入量应有小结/总结，特殊用药计入入量", basis: "附录B 病重单" },
  { no: "R-BZ-04", name: "大小便性状/颜色", pt: [94], docs: ["BZ"], tier: "L1", sev: "警告", cond: { type: "line_require", linePattern: "大便|小便|尿量", window: 0, require: [{ re: "性状|颜色|色|黄|清|淡|血", label: "性状/颜色" }] }, sug: "大小便量应同时记录性状、颜色", basis: "附录B 病重单" },

  { no: "R-TZ-01", name: "tid 血压时点漏记", pt: [77], docs: ["TZ"], tier: "L1", sev: "警告", cond: { type: "daily_count", pattern: "血压|BP", minPerDay: 3, unlessOrder: "测血压" }, msg: "{day} 血压仅记录 {n} 次，tid 应不少于 {min} 次", sug: "补记漏测时点的血压", prem: "没有医嘱频次可依据时按每班三次核对", basis: "6.3 R-TZ-01" },
  { no: "R-TZ-02", name: "心电监护勾选与医嘱", pt: [79], docs: ["TZ", "YZ"], tier: "L2", sev: "提示", cond: { type: "cross_hint", label: "心电监护", recordDocs: ["TZ"], orderDocs: ["YZ"], recordPattern: "心电显示|心电监护|心电监测", orderPattern: "心电监护|心电监测|持续心电" }, sug: "有心电记录无医嘱、或有医嘱未勾“心电显示”，请人工确认", basis: "6.3 R-TZ-02（勾选为辅助提示）" },
  { no: "R-TZ-03", name: "血压记录符合医嘱频次", pt: [77], docs: ["TZ"], tier: "L1", sev: "严重", fam: "医嘱频次", cond: { type: "order_frequency", orderTerm: "测血压", recordPattern: "血压|BP", orderDocs: ["YZ"] }, sug: "按医嘱频次补齐血压记录", basis: "FR-48；6.3 R-TZ-03" },
  { no: "R-TZ-05", name: "心电监测应有血氧", pt: [81], docs: ["TZ"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "心电", label: "心电监测", terms: ["血氧|SpO2|指脉氧"], mode: "any" }] }, sug: "心电监测应同时记录血氧", basis: "附录B 体征单" },
  { no: "R-TZ-06", name: "血氧数值范围", pt: [82], docs: ["TZ"], tier: "L1", sev: "警告", cond: { type: "number_range", label: "血氧", pattern: "(?:血氧|SpO2)\\s*[:：]?\\s*(\\d{2,3})", min: 50, max: 100, unit: "%" }, sug: "核对血氧数值", basis: "数值范围类规则（默认，待科室确认）" },
  { no: "R-TZ-07", name: "分娩后2小时体征", pt: [83], docs: ["TZ"], tier: "L1", sev: "警告", cond: { type: "anchor_required", window: 3, anchors: [{ anchor: "分娩后|产后\\s*(2|两)\\s*(小时|h)", label: "分娩后2小时", terms: ["血压|生命体征|体温|脉搏"], mode: "any" }] }, sug: "分娩后2小时生命体征应连续记录", basis: "附录B 体征单" },
  { no: "R-XT-01", name: "血糖时点漏记", pt: [85], docs: ["XT"], tier: "L1", sev: "警告", cond: { type: "required_terms", terms: ["空腹", "餐后", "睡前"], mode: "all" }, sug: "空腹、三餐后2小时、睡前、随机血糖时点应齐全；未进食也需说明", prem: "按适用模板逐点核对；有医嘱频次时以医嘱为准", basis: "6.3 R-XT-01；附录B 血糖单" },

  { no: "R-X-01", name: "破膜时间一致", pt: [22, 36, 47], docs: ["DC", "CC", "CY", "FM"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "cross_equal", label: "破膜时间", pattern: "(?:破膜|破水)[^\\d\\n]{0,10}" + DT_RE, normalize: "dt" }, sug: "核对并统一各文书破膜时间（回 HIS 修改）", basis: "6.3 R-X-01；6.6" },
  { no: "R-X-02", name: "预产期一致", pt: [32, 42, 62], docs: ["TW", "DC", "CC", "CY", "FM", "XSE"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "cross_equal", label: "预产期", pattern: "预产期[^\\d\\n]{0,6}(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", normalize: "date" }, sug: "预产期应与入院记录/B超及各文书一致", basis: "附录B 产程单/催产单；6.6" },
  { no: "R-X-03", name: "姓名一致", pt: [62], docs: ["TW", "YZ", "FM", "CC", "CY", "DC", "HC", "HL", "TZ", "XT", "BZ"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "cross_equal", label: "姓名", pattern: "姓名\\s*[:：]?\\s*([\\u4e00-\\u9fa5·]{2,6})", normalize: "text" }, sug: "核对患者姓名，防止复制粘贴残留其他患者信息", basis: "6.6 基本信息一致" },
  { no: "R-X-04", name: "住院号一致", pt: [62], docs: ["TW", "YZ", "FM", "CC", "CY", "DC", "HC", "HL", "TZ", "XT", "BZ"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "cross_equal", label: "住院号", pattern: "住院号\\s*[:：]?\\s*([A-Za-z0-9]{4,})", normalize: "text" }, sug: "核对住院号，防止复制粘贴残留其他患者信息", basis: "6.6 基本信息一致" },
  { no: "R-X-05", name: "规律宫缩时间一致", pt: [22, 38, 44, 68], docs: ["DC", "CC", "CY", "FM", "HC"], tier: "L1", sev: "警告", fam: "跨文书", cond: { type: "cross_equal", label: "规律宫缩时间", pattern: "(?:规律宫缩|临产时间)[^\\d\\n]{0,10}" + DT_RE, normalize: "dt" }, sug: "核对规律宫缩/临产时间并统一", basis: "6.6 关键事件时间" },
  { no: "R-X-06", name: "分娩时间一致", pt: [22, 28], docs: ["FM", "XSE", "HC", "CC"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "cross_equal", label: "分娩/出生时间", pattern: "(?:分娩时间|出生时间|胎儿娩出)[^\\d\\n]{0,10}" + DT_RE, normalize: "dt" }, sug: "分娩单、新生儿单、核查单的分娩/出生时间应一致", basis: "6.6 新生儿信息一致" },
  { no: "R-X-07", name: "新生儿体重一致", pt: [28, 53], docs: ["FM", "XSE", "TW"], tier: "L1", sev: "警告", fam: "跨文书", cond: { type: "cross_equal", label: "新生儿体重", pattern: "(?:新生儿体重|出生体重|婴儿体重)[^\\d\\n]{0,6}(\\d{3,4})", normalize: "num" }, sug: "核对新生儿体重并统一", basis: "6.6 新生儿信息一致" },
  { no: "R-X-08", name: "转产房/接手术室时间一致", pt: [40, 57, 58], docs: ["DC", "CC", "YZ", "FM"], tier: "L1", sev: "警告", fam: "跨文书", cond: { type: "cross_equal", label: "转产房/接手术室时间", pattern: "(?:转产房|转入产房|接手术室|转手术室)[^\\d\\n]{0,10}" + DT_RE, normalize: "dt" }, sug: "核对转科/转产房/接手术室时间与医嘱、产程单一致", basis: "6.6 转科时间一致" },
  { no: "R-X-09", name: "接生者与护婴者不得同一人", pt: [52], docs: ["FM", "XSE"], tier: "L1", sev: "严重", fam: "跨文书", cond: { type: "same_person", labelA: "接生者|接生人", labelB: "护婴者|护婴人", labelAName: "接生者", labelBName: "护婴者" }, sug: "接生者与护婴者应为不同人员，请核对签名", basis: "附录B 分娩单/新生儿单" },
  { no: "R-X-10", name: "新生儿性别一致", pt: [28], docs: ["FM", "XSE"], tier: "L1", sev: "警告", fam: "跨文书", cond: { type: "cross_equal", label: "新生儿性别", pattern: "性别\\s*[:：]?\\s*(男|女)", normalize: "text" }, sug: "核对新生儿性别并统一", basis: "6.6 新生儿信息一致" },
];

export const EXPECTED_CFG: Record<string, string[]> = {
  所有病例: ["TW", "YZ", "XSE"],
  顺产: ["FM", "CC", "HC", "TZ"],
  剖宫产: ["DC"],
  顺转剖: ["FM", "CC", "HC", "TZ", "DC"],
  下病重: ["BZ"],
};

type D = { type: string; term: string; aliases?: string[]; attrs?: Record<string, any> };
export const DICT_SEED: D[] = [
  { type: "drug", term: "卡孕栓", aliases: ["卡前列甲酯栓"], attrs: { routes: ["舌下含服", "口服", "肌注", "直肠给药"], badTerms: ["肠线", "设下"] } },
  { type: "drug", term: "缩宫素", aliases: ["催产素"], attrs: { routes: ["静滴", "静脉滴注", "入液", "静点", "肌注", "肌内注射", "宫体注射"] } },
  { type: "drug", term: "益母草", aliases: ["益母草注射液"], attrs: { routes: ["肌注", "肌内注射", "静滴", "口服"] } },
  { type: "exam", term: "胎心监测", aliases: ["持续胎心监护", "胎心监护", "听胎心", "胎心率监测"] },
  { type: "exam", term: "测血压", aliases: ["血压监测", "监测血压"] },
  { type: "exam", term: "测体温", aliases: ["体温监测", "监测体温"] },
  { type: "exam", term: "血糖监测", aliases: ["测血糖", "监测血糖"] },
  { type: "exam", term: "心电监护", aliases: ["心电监测"] },
  { type: "exam", term: "会诊" },
  { type: "exam", term: "OCT", aliases: ["缩宫素激惹试验"] },
  { type: "frequency", term: "qd", aliases: ["每日一次", "每天一次"], attrs: { minutes: 1440, perDay: 1 } },
  { type: "frequency", term: "bid", aliases: ["每日两次"], attrs: { minutes: 720, perDay: 2 } },
  { type: "frequency", term: "tid", aliases: ["每日三次"], attrs: { minutes: 480, perDay: 3 } },
  { type: "frequency", term: "qid", aliases: ["每日四次"], attrs: { minutes: 360, perDay: 4 } },
  { type: "frequency", term: "q1h", attrs: { minutes: 60 } },
  { type: "frequency", term: "q2h", attrs: { minutes: 120 } },
  { type: "frequency", term: "q4h", attrs: { minutes: 240 } },
  { type: "frequency", term: "q6h", attrs: { minutes: 360 } },
  { type: "frequency", term: "q8h", attrs: { minutes: 480 } },
  { type: "frequency", term: "q12h", attrs: { minutes: 720 } },
  { type: "frequency", term: "qn", aliases: ["每晚"], attrs: { minutes: 1440 } },
  { type: "frequency", term: "prn", aliases: ["必要时"], attrs: { minutes: null } },
  { type: "synonym", term: "破膜", aliases: ["破水"] },
  { type: "synonym", term: "宫口开全", aliases: ["开全"] },
  { type: "unit", term: "mmHg" }, { type: "unit", term: "次/分" }, { type: "unit", term: "ml" }, { type: "unit", term: "g" }, { type: "unit", term: "kg" }, { type: "unit", term: "U" },
  { type: "diagnosis", term: "巨大儿", attrs: { hint: "出生体重≥4000g" } },
  { type: "diagnosis", term: "急产" }, { type: "diagnosis", term: "绕颈" }, { type: "diagnosis", term: "产后出血" },
  { type: "diagnosis", term: "裂伤" }, { type: "diagnosis", term: "死胎" }, { type: "diagnosis", term: "胎窘" }, { type: "diagnosis", term: "球拍胎盘" },
  { type: "diagnosis", term: "会阴裂伤缝合术" }, { type: "diagnosis", term: "会阴切开术" }, { type: "diagnosis", term: "清宫术" }, { type: "diagnosis", term: "徒手剥离胎盘" },
];

// 预置模板字段：[字段编码, 名称, 锚点, 正则, 语义角色]
const COMMON_FIELDS: [string, string, string, string, string][] = [
  ["patient_name", "患者姓名", "姓名", "姓名\\s*[:：]?\\s*([\\u4e00-\\u9fa5·]{2,6})", "patient_name"],
  ["inpatient_no", "住院号", "住院号", "住院号\\s*[:：]?\\s*([A-Za-z0-9]{4,})", "inpatient_no"],
  ["bed_no", "床号", "床号", "床号\\s*[:：]?\\s*([A-Za-z0-9]{1,6})", "bed_no"],
];
export const TEMPLATE_FIELDS: Record<string, [string, string, string, string, string][]> = {
  TW: [["admission_date", "入院日期", "入院日期", "入院日期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "admission_date"], ["edd", "预产期", "预产期", "预产期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "edd"]],
  DC: [["admission_date", "入院日期", "入院日期", "入院日期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "admission_date"], ["edd", "预产期", "预产期", "预产期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "edd"], ["rupture_time", "破膜时间", "破膜|破水", "(?:破膜|破水)[^\\d\\n]{0,10}(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2}日?[ T]*\\d{1,2}[:：时]\\d{2})", "rupture_time"]],
  CC: [["edd", "预产期", "预产期", "预产期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "edd"], ["rupture_time", "破膜时间", "破膜|破水", "(?:破膜|破水)[^\\d\\n]{0,10}(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2}日?[ T]*\\d{1,2}[:：时]\\d{2})", "rupture_time"]],
  CY: [["edd", "预产期", "预产期", "预产期\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2})", "edd"]],
  FM: [["delivery_time", "分娩时间", "分娩时间", "分娩时间\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2}日?[ T]*\\d{1,2}[:：时]\\d{2})", "delivery_time"], ["newborn_weight", "新生儿体重", "新生儿体重|出生体重", "(?:新生儿体重|出生体重)[^\\d\\n]{0,6}(\\d{3,4})", "newborn_weight"]],
  XSE: [["birth_time", "出生时间", "出生时间", "出生时间\\s*[:：]?\\s*(\\d{4}[-/.年]\\d{1,2}[-/.月]\\d{1,2}日?[ T]*\\d{1,2}[:：时]\\d{2})", "birth_time"], ["newborn_weight", "出生体重", "出生体重", "出生体重[^\\d\\n]{0,6}(\\d{3,4})", "newborn_weight"]],
};

// 规则测试用例：[规则, 类型, 文书, 期望, 文本（@@XX 分隔多文书）, 概况JSON]
export const TEST_CASES: [string, string, string, string, string, string?][] = [
  ["R-ALL-01", "hit", "DC", "hit", "2002-12-01 08:00 入院记录"],
  ["R-ALL-01", "normal", "DC", "miss", "2024-12-01 08:00 入院记录"],
  ["R-TW-02", "hit", "TW", "hit", "大便次数：1"],
  ["R-TW-02", "normal", "TW", "miss", "大便次数：1 大便量：中"],
  ["R-TW-04", "hit", "TW", "hit", "疼痛评分 6分\n其他记录"],
  ["R-TW-04", "normal", "TW", "miss", "疼痛评分 6分\n已复评 2分 给予止痛措施"],
  ["R-TW-04", "boundary", "TW", "miss", "疼痛评分 3分\n其他记录"],
  ["R-TW-05", "hit", "TW", "hit", "体温：36.8 2024-12-01 08:00\n体温：37.0 2024-12-01 13:00", '{"analgesia":true}'],
  ["R-TW-05", "normal", "TW", "miss", "体温：36.8 2024-12-01 08:00\n体温：37.0 2024-12-01 10:00", '{"analgesia":true}'],
  ["R-TW-05", "boundary", "TW", "skipped", "体温：36.8 2024-12-01 08:00\n体温：37.0 2024-12-01 13:00", '{"analgesia":false,"surgery":false}'],
  ["R-TW-07", "hit", "TW", "hit", "体温：45.2"],
  ["R-TW-07", "normal", "TW", "miss", "体温：36.8 脉搏：80 呼吸：20"],
  ["R-YZ-01", "hit", "YZ", "hit", "临时医嘱 静脉血常规 2024-12-01 10:00"],
  ["R-YZ-01", "normal", "YZ", "miss", "临时医嘱 静脉血常规 2024-12-01 10:00 护士 孙燕"],
  ["R-FM-01", "hit", "FM", "hit", "卡孕栓 0.5mg 肠线给药"],
  ["R-FM-01", "normal", "FM", "miss", "卡孕栓 0.5mg 舌下含服"],
  ["R-FM-04", "hit", "FM", "hit", "产后2小时 观察 血压正常"],
  ["R-FM-04", "normal", "FM", "miss", "产后2小时 观察 膀胱空虚 血压正常"],
  ["R-CY-01", "hit", "CY", "hit", "停滴\n2024-12-01 20:00 滴数 20滴/分"],
  ["R-CY-01", "normal", "CY", "miss", "2024-12-01 19:00 缩宫素 8滴/分\n停滴 2024-12-01 20:00"],
  ["R-XSE-01", "hit", "XSE", "hit", "Apgar评分：1分钟 9分 5分钟 10分"],
  ["R-XSE-01", "normal", "XSE", "miss", "Apgar评分：1分钟 9分 5分钟 10分 10分钟 10分"],
  ["R-DC-01", "hit", "DC", "hit", "2024-12-01 08:00 胎心 140次/分\n2024-12-01 13:00 胎心 142次/分"],
  ["R-DC-01", "normal", "DC", "miss", "2024-12-01 08:00 胎心 140次/分\n2024-12-01 11:00 胎心 142次/分"],
  ["R-DC-01", "boundary", "DC", "needs_review", "23:00 胎心 140次/分\n01:00 胎心 142次/分"],
  ["R-DC-03", "hit", "DC", "hit", "2024-12-01 09:00 胎心 140\n2024-12-01 15:00 胎心 140\n@@YZ\n2024-12-01 08:00 胎心监测 q2h 临时医嘱 停止 2024-12-01 16:00"],
  ["R-DC-03", "normal", "DC", "miss", "2024-12-01 08:30 胎心 140\n2024-12-01 10:00 胎心 140\n2024-12-01 12:00 胎心 140\n2024-12-01 14:00 胎心 140\n2024-12-01 16:00 胎心 140\n@@YZ\n2024-12-01 08:00 胎心监测 q2h 临时医嘱 停止 2024-12-01 16:00"],
  ["R-DC-03", "boundary", "DC", "needs_review", "2024-12-01 09:00 胎心 140\n@@YZ\n2024-12-01 08:00 胎心监测 prn 临时医嘱"],
  ["R-HC-02", "hit", "HC", "hit", "操作者：李娜  清点者：李娜"],
  ["R-HC-02", "normal", "HC", "miss", "操作者：李娜  清点者：王芳"],
  ["R-BZ-03", "hit", "BZ", "hit", "入量 500ml 尿量 300ml"],
  ["R-BZ-03", "normal", "BZ", "miss", "入量 500ml 尿量 300ml 出入量小结：+200ml"],
  ["R-XT-01", "hit", "XT", "hit", "空腹血糖 5.1"],
  ["R-XT-01", "normal", "XT", "miss", "空腹血糖 5.1 餐后2小时 7.0 睡前 6.1"],
  ["R-X-01", "hit", "DC", "hit", "破膜时间：2024-12-01 18:20\n@@CC\n破膜时间：2024-12-01 18:40"],
  ["R-X-01", "normal", "DC", "miss", "破膜时间：2024-12-01 18:20\n@@CC\n破膜时间：2024-12-01 18:20"],
  ["R-X-01", "boundary", "DC", "skipped", "破膜时间：2024-12-01 18:20"],
  ["R-X-02", "hit", "DC", "hit", "预产期：2024-12-10\n@@CC\n预产期：2024-12-12"],
  ["R-X-02", "normal", "DC", "miss", "预产期：2024-12-10\n@@CC\n预产期：2024年12月10日"],
  ["R-X-09", "hit", "FM", "hit", "接生者：王丽\n@@XSE\n护婴者：王丽"],
  ["R-X-09", "normal", "FM", "miss", "接生者：王丽\n@@XSE\n护婴者：赵敏"],
];

// ---------- 演示病例（自造模拟数据，注入已知错误）：{D1}/{D2} 为日期占位 ----------
export const DEMO_PROFILE = { deliveryMode: "顺产", analgesia: true, critical: false, surgery: false, newbornTransfer: false, discharged: false, fetusCount: 1 };
export const DEMO_DOCS: { code: string; title: string; text: string }[] = [
  { code: "TW", title: "体温单（模拟）", text: `体温单
姓名：张小红  住院号：ZY20261201  床号：12
入院日期：{D1} 08:30
预产期：{EDD}
入院 体温36.8 脉搏82 呼吸20 血压120/80
疼痛评估：2分
{D1} 分娩前 疼痛评分 6分
大便次数：1
体温：36.9 {D1} 20:00
体温：37.0 {D2} 03:00` },
  { code: "YZ", title: "医嘱单（模拟）", text: `医嘱单
姓名：张小红  住院号：ZY20261201  床号：12
{D1} 09:00 胎心监测 q2h 临时医嘱 停止 {D1} 20:00 执行 09:05 护士 赵敏
{D1} 10:00 临时医嘱 静脉血常规 检查 已接 护士 孙燕 10:10
{D1} 11:00 临时医嘱 会诊 麻醉科 未接
{D1} 12:00 临时医嘱 缩宫素 5U 静滴
新生儿 {D1} 22:30 新生儿临时医嘱 血糖监测 q3h
2002-12-01 08:00 医嘱记录时间（年份示例）` },
  { code: "DC", title: "待产单（模拟）", text: `待产记录单
姓名：张小红  住院号：ZY20261201  床号：12
入院日期：{D1} 08:30
预产期：{EDD}
规律宫缩：{D1} 14:10
入院 {D1} 08:40 胎心 140次/分
{D1} 09:40 胎心 142次/分
{D1} 10:40 胎心 138次/分
{D1} 17:20 胎心 141次/分
破膜时间：{D1} 18:20
转产房：{D1} 21:30` },
  { code: "CC", title: "产程单（模拟）", text: `产程记录单
姓名：张小红  住院号：ZY20261201  床号：12
预产期：{EDD2}
规律宫缩：{D1} 14:10
破膜时间：{D1} 18:40
{D1} 19:00 查体 宫口 4cm 胎心 140次/分
{D1} 21:00 宫口开全 胎心 142次/分
转产房：{D1} 21:40
膀胱：已评估` },
  { code: "CY", title: "催产单（模拟）", text: `催产素静滴记录单
姓名：张小红  住院号：ZY20261202  床号：12
预产期：{EDD}
{D1} 15:00 缩宫素 2.5U 入液静滴 滴数 8滴/分
{D1} 17:00 缩宫素 滴数 16滴/分
停滴
{D1} 20:00 滴数 20滴/分 缩宫素
膀胱评估：已排尿` },
  { code: "FM", title: "分娩单（模拟）", text: `分娩记录单
姓名：张小红  住院号：ZY20261201  床号：12
预产期：{EDD}
规律宫缩：{D1} 14:10
破膜时间：{D1} 18:20
分娩时间：{D1} 22:05
卡孕栓 0.5mg 肠线给药
缩宫素 10U 肌注
接生者：王丽
性别：女
诊断：G1P1 孕39周 LOA 单胎顺产
产后2小时 观察 血压正常 阴道出血量少` },
  { code: "XSE", title: "新生儿单（模拟）", text: `新生儿记录单
姓名：张小红之女  住院号：ZY20261201
出生时间：{D1} 22:05
出生体重：3540g
性别：女
Apgar评分：1分钟 9分  5分钟 10分
护婴者：王丽
预产期：{EDD}` },
  { code: "HC", title: "核查单（模拟）", text: `产时核查单
姓名：张小红  住院号：ZY20261201
临产时间：{D1} 14:10
操作者：李娜  清点者：李娜
医师：工号 10234
特殊情况：` },
];

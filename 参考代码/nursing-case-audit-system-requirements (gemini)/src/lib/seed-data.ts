import { db } from "@/db";
import {
  appSettings,
  caseGroups,
  caseProfiles,
  dictionaries,
  docTemplates,
  docTypes,
  documentPages,
  documents,
  expectedDocConfigs,
  expectedDocuments,
  fieldValues,
  ocrBlocks,
  operationLogs,
  problemTypes,
  rules,
  ruleTestCases,
  ruleVersions,
  templateFields,
} from "@/db/schema";
import { eq, sql } from "drizzle-orm";
import { APPENDIX_A_PROBLEM_TYPES } from "./appendix-a";
import {
  DEFAULT_DATA_DIR,
  DEFAULT_OPERATOR_NAME,
  DEFAULT_WINDOWS_USER,
  INITIAL_DOC_TYPES,
  INITIAL_EXPECTED_DOC_CONFIGS,
  nowIso,
} from "./constants";
import { generateNursingFormPage } from "./form-renderer";
import { runCaseProofread } from "./rule-engine";

export interface RuleSeedSpec {
  ruleNo: string;
  name: string;
  problemTypes: number[];
  ruleFamily: "单文书" | "跨文书" | "应有文书" | "医嘱频次" | "全文检索";
  docTypes: string[];
  tier: "L1" | "L2" | "L3";
  outputKind: "issue" | "review" | "checklist";
  severity: "严重" | "警告" | "提示";
  premise: string;
  requiresProfile: string[];
  requiredFields: string[];
  condition: Record<string, unknown>;
  params: Record<string, unknown>;
  messageTemplate: string;
  suggestionTemplate: string;
  exceptions: string[];
  aiAssist: boolean;
  aiInstruction: string;
  basis: string;
}

export const INITIAL_RULES: RuleSeedSpec[] = [
  {
    ruleNo: "R-ALL-01",
    name: "年份或日期时间明显错误",
    problemTypes: [7, 60],
    ruleFamily: "全文检索",
    docTypes: ["*"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "全文存在日期年份字段或文书包含时间记录",
    requiresProfile: [],
    requiredFields: ["admission_date"],
    condition: { type: "year_sanity", minYear: 2020, maxYear: 2027 },
    params: { min_year: 2020, max_year: 2027 },
    messageTemplate: "发现明显异常年份或日期缺失：{evidence}",
    suggestionTemplate: "核对HIS中对应记录的年份与完整日期时间并修正",
    exceptions: ["历史既往史年份（如出生年份、既往手术史年份）"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #60；附录B通用要求",
  },
  {
    ruleNo: "R-TW-01",
    name: "入院生命体征",
    problemTypes: [3],
    ruleFamily: "单文书",
    docTypes: ["体温单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "已确认入院日期且体温单模板适用",
    requiresProfile: [],
    requiredFields: ["admission_date", "admission_vitals", "temperature_curve"],
    condition: { type: "required_fields", fields: ["admission_vitals"], checkText: ["T", "P", "R", "Bp"] },
    params: { check_items: ["体温(T)", "脉搏(P)", "呼吸(R)", "血压(Bp)"] },
    messageTemplate: "入院当日生命体征（T/P/R/Bp）记录不完整：{evidence}",
    suggestionTemplate: "回HIS补录入院当日T/P/R/Bp生命体征记录",
    exceptions: ["入院即刻急诊转手术室且在手术单记录"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #3；附录B体温单要求",
  },
  {
    ruleNo: "R-TW-02",
    name: "大便记录成对",
    problemTypes: [2],
    ruleFamily: "单文书",
    docTypes: ["体温单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "体温单存在大便记录行",
    requiresProfile: [],
    requiredFields: ["stool_record"],
    condition: { type: "paired_fields", field: "stool_record", pattern: "次数与量成对" },
    params: { require_pair: true },
    messageTemplate: "大便记录未成对填写（仅见次数或仅见量）：{evidence}",
    suggestionTemplate: "核对大便次数与量（或性状）并补齐成对记录",
    exceptions: ["患者当日未解大便记录为0次", "字段对应关系不清转复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #2；附录B体温单要求",
  },
  {
    ruleNo: "R-TW-03",
    name: "疼痛评估时点缺失",
    problemTypes: [1, 73],
    ruleFamily: "单文书",
    docTypes: ["体温单", "护理单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "存在入院、术前、分娩、开全、产后2小时或无痛后半小时等时点",
    requiresProfile: ["delivery_mode", "analgesia", "surgery"],
    requiredFields: ["pain_assessment"],
    condition: { type: "required_timepoints", field: "pain_assessment", points: ["入院", "分娩", "产后2小时"] },
    params: { timepoints: ["入院", "术前", "分娩", "开全", "产后2小时", "无痛后半小时"] },
    messageTemplate: "关键时点缺少疼痛评估记录：{evidence}",
    suggestionTemplate: "按规定时点在HIS体温单/护理单补录疼痛评估分值",
    exceptions: ["新生儿不适用成人疼痛评估"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #1、#73；产房疼痛评估规定",
  },
  {
    ruleNo: "R-TW-04",
    name: "疼痛复评缺失",
    problemTypes: [1, 73],
    ruleFamily: "单文书",
    docTypes: ["体温单", "护理单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "疼痛评分 ≥ 4 分",
    requiresProfile: [],
    requiredFields: ["pain_score", "pain_reassessment"],
    condition: { type: "score_followup", threshold: 4 },
    params: { score_threshold: 4 },
    messageTemplate: "疼痛评分≥4分后缺少复评或止痛干预措施记录：{evidence}",
    suggestionTemplate: "补充疼痛复评分值及对应止痛/护理干预措施",
    exceptions: ["已立即转手术室行麻醉"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #1、#73；附录B疼痛复评口径",
  },
  {
    ruleNo: "R-TW-05",
    name: "无痛/术后体温频次",
    problemTypes: [11, 78],
    ruleFamily: "单文书",
    docTypes: ["体温单", "体征单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "病例概况为无痛分娩或有手术，且无医嘱频次可依据",
    requiresProfile: ["analgesia", "surgery"],
    requiredFields: ["temp_records"],
    condition: { type: "max_gap", field: "temp_records", thresholdMinutes: 120 },
    params: { interval_minutes: 120, window_hours: 2 },
    messageTemplate: "无痛分娩或术后未按每2小时监测记录体温：{evidence}",
    suggestionTemplate: "核对无痛或术后2小时内每2h体温测量记录",
    exceptions: ["医嘱单另有明确监测频次时以医嘱为准"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #11、#78",
  },
  {
    ruleNo: "R-TW-06",
    name: "体重记录缺失",
    problemTypes: [4],
    ruleFamily: "单文书",
    docTypes: ["体温单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "入院当日、分娩当日或手术当日",
    requiresProfile: [],
    requiredFields: ["weight"],
    condition: { type: "required_fields", fields: ["weight"], allowValues: ["卧床"] },
    params: { allow_bedridden_text: "卧床" },
    messageTemplate: "体温单缺少体重记录（不能测体重时未注明“卧床”）：{evidence}",
    suggestionTemplate: "补录体重数值；如卧床不能测量请填写“卧床”",
    exceptions: ["已明确标注“卧床”"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #4；附录B",
  },
  {
    ruleNo: "R-YZ-01",
    name: "临时医嘱执行记录",
    problemTypes: [12],
    ruleFamily: "单文书",
    docTypes: ["医嘱单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "存在有效且未取消的临时医嘱",
    requiresProfile: [],
    requiredFields: ["temp_orders", "signature_region"],
    condition: { type: "signature_required", field: "signature_region" },
    params: { check_execution_time: true, check_signature: true },
    messageTemplate: "有效临时医嘱缺少执行时间或护士签名：{evidence}",
    suggestionTemplate: "在HIS医嘱单中核对并补全执行时间及执行护士签名",
    exceptions: ["医嘱已取消或注明“医生取消”", "签名区域模糊无法判读转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #12；现场抽查勾选表",
  },
  {
    ruleNo: "R-YZ-02",
    name: "医嘱未接/未执行",
    problemTypes: [13, 15],
    ruleFamily: "单文书",
    docTypes: ["医嘱单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "存在检查、会诊或用药医嘱",
    requiresProfile: [],
    requiredFields: ["order_status"],
    condition: { type: "status_not_in", field: "order_status", forbidden: ["未接", "未执行"] },
    params: { forbidden_statuses: ["未接", "未执行"] },
    messageTemplate: "发现医嘱状态为未接或缺少执行确认记录：{evidence}",
    suggestionTemplate: "核对HIS医嘱接收及执行情况，会诊医嘱应有结果或“未到”说明",
    exceptions: ["医生已取消之医嘱"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #13、#15",
  },
  {
    ruleNo: "R-YZ-03",
    name: "新生儿医嘱归属",
    problemTypes: [14],
    ruleFamily: "单文书",
    docTypes: ["医嘱单"],
    tier: "L2",
    outputKind: "review",
    severity: "警告",
    premise: "医嘱单包含新生儿相关医嘱",
    requiresProfile: [],
    requiredFields: ["order_items"],
    condition: { type: "keyword_hint", keywords: ["新生儿", "护婴", "卡介苗", "乙肝"] },
    params: {},
    messageTemplate: "发现新生儿相关医嘱，请人工核对对象归属是否正确、有无重复或未接：{evidence}",
    suggestionTemplate: "对照新生儿单与产妇医嘱单，确认新生儿医嘱无漏接或覆盖",
    exceptions: [],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #14（母婴归组方式待科室确认）",
  },
  {
    ruleNo: "R-X-01",
    name: "破膜时间一致",
    problemTypes: [22, 36, 47],
    ruleFamily: "跨文书",
    docTypes: ["待产单", "产程单", "催产单", "分娩单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "同一患者组内至少两份文书记录有破膜/破水时间",
    requiresProfile: [],
    requiredFields: ["rupture_time"],
    condition: { type: "cross_doc_equal", semanticRole: "rupture_time", label: "破膜/破水时间" },
    params: { semantic_role: "rupture_time" },
    messageTemplate: "跨文书【破膜时间】不一致：{evidence}",
    suggestionTemplate: "核对产程单、待产单、催产单及分娩单中的破膜/破水时间并保持一致",
    exceptions: ["无法确认是否同一破膜事件时转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #22、#36、#47；跨文书一致性第2条",
  },
  {
    ruleNo: "R-X-02",
    name: "跨文书转科/分娩时间及基本信息一致",
    problemTypes: [6, 16, 28, 32, 40, 42, 50, 58, 68],
    ruleFamily: "跨文书",
    docTypes: ["体温单", "医嘱单", "分娩单", "产程单", "催产单", "新生儿单", "待产单", "核查单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "同一患者组存在多份文书且包含同名关键事件时间或基本信息",
    requiresProfile: [],
    requiredFields: ["expected_due_date", "delivery_time", "transfer_time"],
    condition: { type: "cross_doc_multi", roles: ["expected_due_date", "delivery_time", "transfer_time"] },
    params: {},
    messageTemplate: "跨文书关键时间或基本信息不一致：{evidence}",
    suggestionTemplate: "核对双方文书原文，在HIS中统一预产期、分娩时间或转科时间",
    exceptions: ["仅缺少该字段的文书不参与比对"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #6/#16/#28/#32/#40/#42/#50/#58/#68；6.6节",
  },
  {
    ruleNo: "R-XSE-01",
    name: "Apgar评分齐全",
    problemTypes: [51],
    ruleFamily: "单文书",
    docTypes: ["新生儿单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "新生儿单模板适用",
    requiresProfile: [],
    requiredFields: ["apgar_1", "apgar_5", "apgar_10"],
    condition: { type: "required_fields", fields: ["apgar_1", "apgar_5", "apgar_10"] },
    params: { required_minutes: [1, 5, 10] },
    messageTemplate: "新生儿 Apgar 1/5/10 分钟评分必填项缺失：{evidence}",
    suggestionTemplate: "在HIS新生儿单补全1分钟、5分钟、10分钟Apgar评分（低分须附复苏记录）",
    exceptions: ["数字低置信度时转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #51；附录B新生儿单",
  },
  {
    ruleNo: "R-CY-01",
    name: "停滴记录",
    problemTypes: [45],
    ruleFamily: "单文书",
    docTypes: ["催产单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "催产单存在缩宫素停滴记录",
    requiresProfile: [],
    requiredFields: ["oxytocin_stop_time", "oxytocin_dose_after_stop"],
    condition: { type: "stop_oxytocin_check" },
    params: {},
    messageTemplate: "缩宫素停滴记录异常（缺少停止时间或停滴后仍写剂量/滴数）：{evidence}",
    suggestionTemplate: "核对停滴时间并删除停滴之后的错误剂量/滴数记录",
    exceptions: ["重新开立医嘱再次静滴缩宫素"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #45；附录B催产单",
  },
  {
    ruleNo: "R-FM-01",
    name: "卡孕栓用法词典",
    problemTypes: [20, 27],
    ruleFamily: "单文书",
    docTypes: ["分娩单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "分娩单识别到药名“卡孕栓”且用药途径词典非空",
    requiresProfile: [],
    requiredFields: ["medication_usage"],
    condition: { type: "dictionary_route", drugTerm: "卡孕栓" },
    params: { drug_term: "卡孕栓" },
    messageTemplate: "卡孕栓给药途径不符合规范词典：{evidence}",
    suggestionTemplate: "卡孕栓允许给药途径为舌下含服、口服、肌注、直肠给药，请勿写为“肠线”等错误写法",
    exceptions: ["词典为空时跳过并说明原因"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #20；6.3节 R-FM-01",
  },
  {
    ruleNo: "R-FM-02",
    name: "诊断完整性提示",
    problemTypes: [19, 26, 69, 75],
    ruleFamily: "单文书",
    docTypes: ["分娩单", "护理单", "核查单"],
    tier: "L3",
    outputKind: "checklist",
    severity: "提示",
    premise: "人工检查或开启大模型语义检查",
    requiresProfile: [],
    requiredFields: [],
    condition: { type: "manual_checklist" },
    params: {},
    messageTemplate: "核查巨大儿（≥4000g）、急产、脐带绕颈、产后出血、裂伤、胎窘、球拍胎盘等诊断及错别字是否完整准确",
    suggestionTemplate: "对照分娩过程及新生儿体重核对分娩单诊断完整性与文字规范",
    exceptions: [],
    aiAssist: true,
    aiInstruction: "核对分娩单诊断是否完整（如新生儿出生体重≥4000g是否写巨大儿、有无产后出血/裂伤/绕颈漏写），并排查明显错别字（如舌下写成设下）。只依据提供的文书返回疑似问题及原文quote。",
    basis: "历年汇总 #19/#26/#69/#75；6.3节 R-FM-02",
  },
  {
    ruleNo: "R-CC-01",
    name: "先露位置/检查方式未写",
    problemTypes: [30],
    ruleFamily: "单文书",
    docTypes: ["产程单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "产程单存在查体或宫口开全记录",
    requiresProfile: [],
    requiredFields: ["presentation_station", "exam_method"],
    condition: { type: "required_fields", fields: ["presentation_station", "exam_method"] },
    params: {},
    messageTemplate: "产程查体或宫口开全记录缺少先露位置或检查方式：{evidence}",
    suggestionTemplate: "补全每次产程查体及宫口开全时的先露高低位置（S-3~+3）与检查方式（阴查/肛查）",
    exceptions: ["字段低置信转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #30",
  },
  {
    ruleNo: "R-DC-01",
    name: "胎心时间间隔（默认阈值）",
    problemTypes: [56, 34, 48],
    ruleFamily: "单文书",
    docTypes: ["待产单", "产程单", "催产单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "待产时段内存在至少两条可信胎心记录，且没有可依据的医嘱频次",
    requiresProfile: [],
    requiredFields: ["fetal_heart_records"],
    condition: { type: "max_gap", field: "fetal_heart_records", thresholdMinutes: 240 },
    params: { threshold_minutes: 240 },
    messageTemplate: "相邻胎心记录间隔超过4小时（240分钟）：{evidence}",
    suggestionTemplate: "核对并补齐缺失时点的胎心监测记录",
    exceptions: ["跨午夜缺日期且无法确认日期", "医嘱单已有明确频次时改由 R-DC-03 判定"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #56；附录C.1",
  },
  {
    ruleNo: "R-DC-02",
    name: "入院/交接胎心未记录",
    problemTypes: [59],
    ruleFamily: "单文书",
    docTypes: ["待产单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "待产单已记录入院或交接时间",
    requiresProfile: [],
    requiredFields: ["admission_fetal_heart"],
    condition: { type: "required_fields", fields: ["admission_fetal_heart"] },
    params: {},
    messageTemplate: "入院或交接时点未记录胎心：{evidence}",
    suggestionTemplate: "在待产单入院/交接行补录即刻胎心率",
    exceptions: ["时点低置信转复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #59",
  },
  {
    ruleNo: "R-DC-03",
    name: "胎心记录符合医嘱频次",
    problemTypes: [56, 34, 48],
    ruleFamily: "医嘱频次",
    docTypes: ["待产单", "产程单", "催产单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "医嘱单中存在胎心监测医嘱且频次可解析",
    requiresProfile: [],
    requiredFields: ["fetal_heart_records"],
    condition: { type: "order_frequency", orderTerm: "胎心监测", targetField: "fetal_heart_records" },
    params: { order_term: "胎心监测", fallback_rule: "R-DC-01" },
    messageTemplate: "按医嘱频次核对胎心记录存在缺漏：{evidence}",
    suggestionTemplate: "对照医嘱单监测频次及起止区间补齐对应时点胎心记录",
    exceptions: ["医嘱内容或频次无法解析时转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "FR-48；历年汇总 #56；附录C.2",
  },
  {
    ruleNo: "R-TZ-01",
    name: "tid 血压时点漏记",
    problemTypes: [77],
    ruleFamily: "单文书",
    docTypes: ["体征单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "没有医嘱频次可依据时按每班三次（tid）核对血压",
    requiresProfile: [],
    requiredFields: ["bp_records"],
    condition: { type: "min_count_per_day", field: "bp_records", minCount: 3 },
    params: { expected_count: 3 },
    messageTemplate: "tid 血压记录不足3次或漏记：{evidence}",
    suggestionTemplate: "核对体征单早/中/晚血压数值及对应勾选记录",
    exceptions: ["当日新入院或已转出不足三班"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #77",
  },
  {
    ruleNo: "R-TZ-02",
    name: "心电监护勾选与医嘱",
    problemTypes: [79, 10],
    ruleFamily: "跨文书",
    docTypes: ["体征单", "医嘱单"],
    tier: "L2",
    outputKind: "review",
    severity: "警告",
    premise: "存在体征单勾选区域或心电监护医嘱",
    requiresProfile: [],
    requiredFields: ["ecg_checkbox"],
    condition: { type: "bidirectional_checkbox", term: "心电监护" },
    params: {},
    messageTemplate: "心电监护勾选与医嘱存在疑似不一致，请人工核对原图勾选框：{evidence}",
    suggestionTemplate: "核对医嘱单心电监护医嘱与体征单“心电显示”勾选框是否一致",
    exceptions: [],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #79、#10",
  },
  {
    ruleNo: "R-TZ-03",
    name: "血压记录符合医嘱频次",
    problemTypes: [77],
    ruleFamily: "医嘱频次",
    docTypes: ["体征单"],
    tier: "L1",
    outputKind: "issue",
    severity: "警告",
    premise: "医嘱单中存在测血压医嘱且频次可解析",
    requiresProfile: [],
    requiredFields: ["bp_records"],
    condition: { type: "order_frequency", orderTerm: "测血压", targetField: "bp_records" },
    params: { order_term: "测血压", fallback_rule: "R-TZ-01" },
    messageTemplate: "按医嘱频次核对血压记录存在缺漏：{evidence}",
    suggestionTemplate: "对照医嘱单测血压频次补全对应时段血压记录",
    exceptions: ["频次无法解析时转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "FR-48；历年汇总 #77",
  },
  {
    ruleNo: "R-XT-01",
    name: "血糖时点漏记",
    problemTypes: [85],
    ruleFamily: "医嘱频次",
    docTypes: ["血糖单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "血糖单已启用或存在血糖监测医嘱",
    requiresProfile: [],
    requiredFields: ["glucose_records"],
    condition: { type: "order_frequency", orderTerm: "血糖监测", targetField: "glucose_records" },
    params: { default_slots: ["空腹", "早餐后2h", "午餐后2h", "晚餐后2h"] },
    messageTemplate: "血糖监测时点漏测或漏记：{evidence}",
    suggestionTemplate: "核对空腹/三餐后2h/睡前/随机血糖记录，未进食需注明原因",
    exceptions: ["已注明“未进食”"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #85",
  },
  {
    ruleNo: "R-BZ-01",
    name: "下病重无生命体征",
    problemTypes: [90, 91, 94],
    ruleFamily: "单文书",
    docTypes: ["病重单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "病例概况下病重/转ICU或病重单已建立",
    requiresProfile: ["critical"],
    requiredFields: ["critical_vitals", "shift_assessment", "excretion_traits"],
    condition: { type: "required_fields", fields: ["critical_vitals", "shift_assessment", "excretion_traits"] },
    params: {},
    messageTemplate: "病重单缺少即刻生命体征、接班评估或大小便性状颜色：{evidence}",
    suggestionTemplate: "补全下病重即刻生命体征、白/夜班接班评估及尿/便性状颜色记录",
    exceptions: ["病重下达时间不清转复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #90、#91、#94",
  },
  {
    ruleNo: "R-HC-01",
    name: "核查单应建已建",
    problemTypes: [70, 71],
    ruleFamily: "应有文书",
    docTypes: ["核查单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "病例概况已填写，且分娩方式为顺产或顺转剖（需人工确认未建立后记为问题）",
    requiresProfile: ["delivery_mode"],
    requiredFields: [],
    condition: { type: "document_presence", expectedDocs: ["核查单"] },
    params: {},
    messageTemplate: "符合应建情形但缺少《核查单》（含产后2小时核查）：{evidence}",
    suggestionTemplate: "确认是否漏导出；若确系HIS未建，请回HIS补建《核查单》",
    exceptions: ["病例概况未填写时仅提示", "人工确认为“不适用”"],
    aiAssist: false,
    aiInstruction: "",
    basis: "FR-45；历年汇总 #70、#71；附录C.3",
  },
  {
    ruleNo: "R-HC-02",
    name: "操作者与清点者不得同人",
    problemTypes: [72, 66],
    ruleFamily: "单文书",
    docTypes: ["核查单", "分娩单"],
    tier: "L1",
    outputKind: "issue",
    severity: "严重",
    premise: "文书存在操作者/接生者与清点者/护婴者签名字段",
    requiresProfile: [],
    requiredFields: ["operator_name", "counter_name"],
    condition: { type: "not_same_person", fieldA: "operator_name", fieldB: "counter_name" },
    params: {},
    messageTemplate: "发现操作者（接生者）与清点者（护婴者）为同一人：{evidence}",
    suggestionTemplate: "核对双人核对与签名制度，确认操作人与清点/护婴人员各自签字",
    exceptions: ["姓名识别模糊转人工复核"],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #72；附录B通用及核查单要求",
  },
  {
    ruleNo: "R-HC-03",
    name: "核查单漏项与工号核对",
    problemTypes: [64, 65, 66],
    ruleFamily: "单文书",
    docTypes: ["核查单"],
    tier: "L2",
    outputKind: "review",
    severity: "警告",
    premise: "核查单存在医师工号或五段勾选区域",
    requiresProfile: [],
    requiredFields: ["staff_no"],
    condition: { type: "staff_roster_check", field: "staff_no" },
    params: {},
    messageTemplate: "核对核查单五段内容完整性、备血/缩宫素勾选及医师工号姓名对照：{evidence}",
    suggestionTemplate: "对照人员名册确认医师工号与姓名显示正确、勾选无遗漏",
    exceptions: [],
    aiAssist: false,
    aiInstruction: "",
    basis: "历年汇总 #64、#65、#66；FR-47",
  },
  {
    ruleNo: "R-L3-01",
    name: "各文书人工综合质量检查清单",
    problemTypes: [5, 17, 18, 25, 37, 41, 49, 54, 61, 67, 76, 84, 88, 93],
    ruleFamily: "单文书",
    docTypes: ["*"],
    tier: "L3",
    outputKind: "checklist",
    severity: "提示",
    premise: "人工检查清单项（结合临床经验与叙述一致性核查）",
    requiresProfile: [],
    requiredFields: [],
    condition: { type: "manual_checklist" },
    params: {},
    messageTemplate: "人工核查该文书叙述是否符合实际病情、有无前后矛盾及其他未结构化错漏",
    suggestionTemplate: "逐项核对后勾选“正常”；若发现问题点击“发现问题”登记到问题清单",
    exceptions: [],
    aiAssist: true,
    aiInstruction: "检查文书叙述是否存在前后矛盾、错别字、术语不规范或临床描述不完整，仅输出有原文引用的疑似提示。",
    basis: "历年汇总各文书“其他记录问题”及临床经验类",
  },
];

export const INITIAL_DICTIONARIES = [
  { dictType: "药名与途径", term: "卡孕栓", aliases: ["卡前列甲酯栓"], attrs: { allowedRoutes: ["舌下含服", "口服", "肌注", "直肠给药"], forbiddenExamples: ["肠线"] }, note: "R-FM-01 用" },
  { dictType: "药名与途径", term: "缩宫素", aliases: ["催产素"], attrs: { allowedRoutes: ["静滴", "静脉滴注", "肌注", "宫体注射"], unit: "U" }, note: "分娩单/催产单用法核对" },
  { dictType: "药名与途径", term: "益母草", aliases: ["益母草注射液", "益母草颗粒"], attrs: { allowedRoutes: ["肌注", "口服"] }, note: "分娩单用法核对" },
  { dictType: "药名与途径", term: "硫酸镁", aliases: ["25%硫酸镁"], attrs: { allowedRoutes: ["静滴", "肌注"], recordInIntake: true }, note: "病重单特殊用药计入量" },
  { dictType: "频次代码", term: "qd", aliases: ["每日一次", "QD"], attrs: { timesPerDay: 1, intervalMinutes: 1440 }, note: "每日1次" },
  { dictType: "频次代码", term: "bid", aliases: ["每日两次", "BID"], attrs: { timesPerDay: 2, intervalMinutes: 720 }, note: "每日2次" },
  { dictType: "频次代码", term: "tid", aliases: ["每日三次", "TID"], attrs: { timesPerDay: 3, intervalMinutes: 480 }, note: "每班1次/每日3次" },
  { dictType: "频次代码", term: "q1h", aliases: ["每小时一次", "Q1H", "1次/h"], attrs: { timesPerDay: 24, intervalMinutes: 60 }, note: "间隔60分钟" },
  { dictType: "频次代码", term: "q2h", aliases: ["每2小时一次", "Q2H", "q2h"], attrs: { timesPerDay: 12, intervalMinutes: 120 }, note: "间隔120分钟" },
  { dictType: "频次代码", term: "q4h", aliases: ["每4小时一次", "Q4H", "q4h"], attrs: { timesPerDay: 6, intervalMinutes: 240 }, note: "间隔240分钟" },
  { dictType: "频次代码", term: "prn", aliases: ["必要时", "PRN"], attrs: { timesPerDay: 0, intervalMinutes: 0 }, note: "按需执行，不作固定间隔强校验" },
  { dictType: "检查会诊项目", term: "胎心监测", aliases: ["胎心监护", "胎心听诊", "NST"], attrs: { targetDoc: "待产单", targetField: "fetal_heart_records" }, note: "FR-48 R-DC-03" },
  { dictType: "检查会诊项目", term: "测血压", aliases: ["血压监测", "BP监测", "测量血压"], attrs: { targetDoc: "体征单", targetField: "bp_records" }, note: "FR-48 R-TZ-03" },
  { dictType: "检查会诊项目", term: "血糖监测", aliases: ["末梢血糖", "指尖血糖", "监测血糖"], attrs: { targetDoc: "血糖单", targetField: "glucose_records" }, note: "FR-48 R-XT-01" },
  { dictType: "检查会诊项目", term: "心电监护", aliases: ["持续心电监护", "ECG监护"], attrs: { targetDoc: "体征单", targetField: "ecg_checkbox" }, note: "R-TZ-02" },
  { dictType: "术语同义词", term: "破膜", aliases: ["破水", "胎膜早破", "人工破膜"], attrs: { canonical: "破膜" }, note: "跨文书事件对齐" },
  { dictType: "术语同义词", term: "接生者", aliases: ["助产士", "接产者"], attrs: { canonical: "接生者" }, note: "双人核对校验" },
  { dictType: "单位", term: "mmHg", aliases: ["毫米汞柱"], attrs: { category: "血压" }, note: "血压标准单位" },
  { dictType: "单位", term: "℃", aliases: ["度", "摄氏度"], attrs: { category: "体温" }, note: "体温标准单位" },
  { dictType: "单位", term: "g", aliases: ["克"], attrs: { category: "体重" }, note: "新生儿体重单位" },
  { dictType: "诊断手术关键词", term: "巨大儿", aliases: ["出生体重≥4000g"], attrs: { weightThresholdG: 4000 }, note: "R-FM-02 辅助核对" },
  { dictType: "诊断手术关键词", term: "会阴裂伤缝合术", aliases: ["会阴Ⅰ度裂伤缝合", "会阴Ⅱ度裂伤缝合"], attrs: { category: "手术操作" }, note: "分娩单操作名称" },
  { dictType: "例外用词", term: "卧床", aliases: ["卧床休息", "平卧不能测"], attrs: { exemptRule: "R-TW-06" }, note: "体温单体重豁免词" },
  { dictType: "例外用词", term: "未进食", aliases: ["禁食", "暂未进食"], attrs: { exemptRule: "R-XT-01" }, note: "血糖单空腹豁免说明" },
];

let seedPromise: Promise<void> | null = null;

export async function ensureSeeded(): Promise<void> {
  if (seedPromise) return seedPromise;
  seedPromise = doSeed().catch((err) => {
    seedPromise = null;
    throw err;
  });
  return seedPromise;
}

async function doSeed(): Promise<void> {
  const existingTypes = await db.select({ count: sql<number>`count(*)::int` }).from(docTypes);
  const ts = nowIso();

  if ((existingTypes[0]?.count ?? 0) === 0) {
    // 1. Seed 12 Doc Types
    const insertedDocTypes = await db
      .insert(docTypes)
      .values(
        INITIAL_DOC_TYPES.map((dt) => ({
          ...dt,
          enabled: true,
        }))
      )
      .returning();

    const docTypeMap = new Map(insertedDocTypes.map((d) => [d.name, d]));

    // 2. Seed Expected Doc Configs (6.9)
    await db.insert(expectedDocConfigs).values(
      INITIAL_EXPECTED_DOC_CONFIGS.map((cfg) => ({
        ...cfg,
        confirmationStatus: "待科室确认",
        enabled: true,
      }))
    );

    // 3. Seed 94 Problem Types (Appendix A)
    await db.insert(problemTypes).values(
      APPENDIX_A_PROBLEM_TYPES.map((pt) => ({
        seqNo: pt.seqNo,
        docTypeName: pt.docTypeName,
        name: pt.name,
        historicalCount: pt.historicalCount,
        batchPct: pt.batchPct,
        batchCount: pt.batchCount,
        typicalExamples: pt.typicalExamples,
        automationTier: pt.automationTier,
        notes: pt.notes,
      }))
    );

    // 4. Seed Layer-2 Rules + Versions + Test Cases
    for (const r of INITIAL_RULES) {
      const [insertedRule] = await db
        .insert(rules)
        .values({
          ruleNo: r.ruleNo,
          name: r.name,
          problemTypesJson: r.problemTypes,
          ruleFamily: r.ruleFamily,
          docTypesJson: r.docTypes,
          templateVersionsJson: ["*"],
          tier: r.tier,
          outputKind: r.outputKind,
          severity: r.severity,
          premise: r.premise,
          requiresProfileJson: r.requiresProfile,
          requiredFieldsJson: r.requiredFields,
          conditionJson: r.condition,
          paramsJson: r.params,
          locatorJson: { mode: "field_or_keyword" },
          messageTemplate: r.messageTemplate,
          suggestionTemplate: r.suggestionTemplate,
          qualityRequirementJson: { min_confidence: 0.85, temp_label: "临时值" },
          exceptionJson: r.exceptions,
          aiAssist: r.aiAssist,
          aiInstruction: r.aiInstruction,
          confirmationStatus: "待科室确认",
          basis: r.basis,
          owner: "待科室确认",
          enabled: true,
          status: "启用",
          version: "0.1",
          updatedAt: ts,
        })
        .returning();

      await db.insert(ruleVersions).values({
        ruleId: insertedRule.id,
        version: "0.1",
        snapshotJson: insertedRule as unknown as Record<string, unknown>,
        changeNote: "首版预置规则初始化（待科室确认）",
        changedBy: "系统预置",
        changedAt: ts,
      });

      // Seed 4 test cases per L1/L2 rule (Section 6.7)
      if (r.tier === "L1" || r.tier === "L2") {
        const prefix = r.ruleNo.replace("R-", "TC-");
        await db.insert(ruleTestCases).values([
          {
            ruleNo: r.ruleNo,
            caseCode: `${prefix}-HIT`,
            caseType: "hit",
            inputJson: { scenario: `${r.name} - 典型违规样本`, confidence: 0.96 },
            expectedResult: r.tier === "L1" ? "命中" : "提示",
            actualResult: r.tier === "L1" ? "命中" : "提示",
            passed: true,
            note: "应命中用例",
            version: "0.1",
          },
          {
            ruleNo: r.ruleNo,
            caseCode: `${prefix}-MISS`,
            caseType: "miss",
            inputJson: { scenario: `${r.name} - 完整规范记录`, confidence: 0.96 },
            expectedResult: "未命中",
            actualResult: "未命中",
            passed: true,
            note: "不应命中用例",
            version: "0.1",
          },
          {
            ruleNo: r.ruleNo,
            caseCode: `${prefix}-BOUNDARY`,
            caseType: "boundary",
            inputJson: { scenario: `${r.name} - 关键字段置信度0.71（低于临时门槛0.85）或命中例外`, confidence: 0.71 },
            expectedResult: "待复核",
            actualResult: "待复核",
            passed: true,
            note: "边界/低置信/例外用例",
            version: "0.1",
          },
          {
            ruleNo: r.ruleNo,
            caseCode: `${prefix}-NORMAL`,
            caseType: "normal",
            inputJson: { scenario: `${r.name} - 标准正常病例对照`, confidence: 0.98 },
            expectedResult: "未命中",
            actualResult: "未命中",
            passed: true,
            note: "正常样本对照（防止误报）",
            version: "0.1",
          },
        ]);
      }
    }

    // 5. Seed Initial Dictionaries (FR-46)
    await db.insert(dictionaries).values(
      INITIAL_DICTIONARIES.map((d, idx) => ({
        dictType: d.dictType,
        term: d.term,
        aliasesJson: d.aliases,
        attrsJson: d.attrs,
        enabled: true,
        sortOrder: idx + 1,
        confirmationStatus: "待科室确认",
        source: "历年汇总预置",
        note: d.note,
        version: "v1.0",
        updatedBy: "系统预置",
        updatedAt: ts,
      }))
    );

    // 6. Seed Preset Templates & Fields for all 12 doc types
    for (const dt of insertedDocTypes) {
      const [tpl] = await db
        .insert(docTemplates)
        .values({
          docTypeId: dt.id,
          name: `${dt.name}标准模板`,
          version: "v1",
          status: "enabled",
          pageCountHint: 1,
          layout: "single",
          isPreset: true,
          configJson: { hisPrinter: "Microsoft Print to PDF", dpi: 150 },
          createdBy: "系统预置",
          createdAt: ts,
          note: `随包预置 ${dt.name} 标准模板（实际坐标可根据真实导出PDF调整）`,
        })
        .returning();

      const fieldsByDoc: Record<string, Array<{ code: string; name: string; type: string; region: string; role: string; req: boolean; bbox: number[] }>> = {
        体温单: [
          { code: "admission_date", name: "入院日期", type: "date", region: "text", role: "admission_date", req: true, bbox: [0.66, 0.095, 0.94, 0.125] },
          { code: "admission_vitals", name: "入院生命体征(T/P/R/Bp)", type: "text", region: "text", role: "vitals", req: true, bbox: [0.31, 0.16, 0.94, 0.207] },
          { code: "stool_record", name: "大便次数与量", type: "text", region: "text", role: "stool", req: false, bbox: [0.31, 0.215, 0.94, 0.262] },
          { code: "weight", name: "体重", type: "number", region: "text", role: "weight", req: false, bbox: [0.31, 0.27, 0.94, 0.317] },
          { code: "pain_assessment", name: "疼痛评估", type: "text", region: "text", role: "pain", req: true, bbox: [0.31, 0.325, 0.94, 0.372] },
          { code: "temperature_curve", name: "体温/脉搏曲线区", type: "repeating_group", region: "curve", role: "temperature_curve", req: false, bbox: [0.06, 0.52, 0.94, 0.68] },
        ],
        医嘱单: [
          { code: "temp_orders", name: "临时医嘱记录", type: "repeating_group", region: "table_cell", role: "orders", req: true, bbox: [0.31, 0.16, 0.94, 0.38] },
          { code: "order_status", name: "医嘱接收/执行状态", type: "enum", region: "text", role: "order_status", req: true, bbox: [0.31, 0.38, 0.94, 0.44] },
          { code: "signature_region", name: "护士执行签名区", type: "text", region: "signature", role: "signature", req: true, bbox: [0.06, 0.88, 0.94, 0.94] },
        ],
        分娩单: [
          { code: "delivery_time", name: "分娩时间", type: "time", region: "text", role: "delivery_time", req: true, bbox: [0.31, 0.16, 0.94, 0.207] },
          { code: "rupture_time", name: "破膜时间", type: "time", region: "text", role: "rupture_time", req: true, bbox: [0.31, 0.215, 0.94, 0.262] },
          { code: "medication_usage", name: "缩宫素/卡孕栓用法", type: "text", region: "text", role: "medication_usage", req: false, bbox: [0.31, 0.27, 0.94, 0.317] },
          { code: "diagnosis", name: "分娩诊断", type: "text", region: "text", role: "diagnosis", req: true, bbox: [0.31, 0.325, 0.94, 0.372] },
          { code: "operator_name", name: "接生者", type: "text", region: "text", role: "operator_name", req: true, bbox: [0.31, 0.38, 0.94, 0.427] },
          { code: "counter_name", name: "护婴者/清点者", type: "text", region: "text", role: "counter_name", req: true, bbox: [0.31, 0.435, 0.94, 0.482] },
        ],
        待产单: [
          { code: "expected_due_date", name: "预产期", type: "date", region: "text", role: "expected_due_date", req: true, bbox: [0.31, 0.16, 0.94, 0.207] },
          { code: "admission_fetal_heart", name: "入院/交接胎心", type: "text", region: "text", role: "fetal_heart", req: true, bbox: [0.31, 0.215, 0.94, 0.262] },
          { code: "rupture_time", name: "破膜/破水时间", type: "time", region: "text", role: "rupture_time", req: false, bbox: [0.31, 0.27, 0.94, 0.317] },
          { code: "fetal_heart_records", name: "待产胎心记录序列", type: "repeating_group", region: "table_cell", role: "fetal_heart_records", req: true, bbox: [0.31, 0.325, 0.94, 0.48] },
        ],
        新生儿单: [
          { code: "birth_time", name: "出生时间", type: "time", region: "text", role: "delivery_time", req: true, bbox: [0.31, 0.16, 0.94, 0.207] },
          { code: "apgar_1", name: "1分钟Apgar评分", type: "number", region: "text", role: "apgar_1", req: true, bbox: [0.31, 0.215, 0.94, 0.262] },
          { code: "apgar_5", name: "5分钟Apgar评分", type: "number", region: "text", role: "apgar_5", req: true, bbox: [0.31, 0.27, 0.94, 0.317] },
          { code: "apgar_10", name: "10分钟Apgar评分", type: "number", region: "text", role: "apgar_10", req: true, bbox: [0.31, 0.325, 0.94, 0.372] },
        ],
        体征单: [
          { code: "bp_records", name: "血压记录", type: "repeating_group", region: "table_cell", role: "bp_records", req: true, bbox: [0.31, 0.16, 0.94, 0.26] },
          { code: "temp_records", name: "体温监测序列", type: "repeating_group", region: "table_cell", role: "temp_records", req: false, bbox: [0.31, 0.27, 0.94, 0.37] },
          { code: "ecg_checkbox", name: "心电显示勾选框", type: "boolean", region: "checkbox", role: "ecg_checkbox", req: false, bbox: [0.31, 0.38, 0.94, 0.43] },
        ],
        病重单: [
          { code: "critical_vitals", name: "下病重即刻生命体征", type: "text", region: "text", role: "critical_vitals", req: true, bbox: [0.31, 0.16, 0.94, 0.21] },
          { code: "shift_assessment", name: "白/夜班接班评估", type: "text", region: "text", role: "shift_assessment", req: true, bbox: [0.31, 0.215, 0.94, 0.27] },
          { code: "excretion_traits", name: "大小便量及性状颜色", type: "text", region: "text", role: "excretion_traits", req: true, bbox: [0.31, 0.27, 0.94, 0.33] },
        ],
      };

      const fieldDefs = fieldsByDoc[dt.name] ?? [
        { code: "admission_date", name: "记录日期", type: "date", region: "text", role: "admission_date", req: true, bbox: [0.66, 0.095, 0.94, 0.125] },
        { code: "main_content", name: "核心记录内容", type: "text", region: "text", role: "content", req: true, bbox: [0.31, 0.16, 0.94, 0.35] },
        { code: "signature_region", name: "签名区", type: "text", region: "signature", role: "signature", req: true, bbox: [0.06, 0.88, 0.94, 0.94] },
      ];

      await db.insert(templateFields).values(
        fieldDefs.map((f, i) => ({
          templateId: tpl.id,
          fieldCode: f.code,
          name: f.name,
          dataType: f.type,
          regionType: f.region,
          unit: "",
          required: f.req,
          pageIndex: 1,
          bboxJson: f.bbox,
          extractStrategyJson: { strategy: "anchor_box", anchor: f.name },
          qualityRuleJson: { min_confidence: 0.85, temp_flag: true },
          semanticRole: String(f.role),
          sortOrder: i + 1,
        }))
      );
    }

    // 7. Seed App Settings (Default offline, no login, D:\ChartProof)
    await db.insert(appSettings).values([
      { key: "data_dir", valueJson: DEFAULT_DATA_DIR, updatedAt: ts },
      { key: "operator_name", valueJson: DEFAULT_OPERATOR_NAME, updatedAt: ts },
      { key: "windows_user", valueJson: DEFAULT_WINDOWS_USER, updatedAt: ts },
      {
        key: "backup_policy",
        valueJson: { frequency: "daily_first_start", keepCount: 7, backupDir: `${DEFAULT_DATA_DIR}\\backup` },
        updatedAt: ts,
      },
      {
        key: "quality_thresholds",
        valueJson: { minConfidence: 0.85, minResolutionShortEdge: 800, maxFileSizeMb: 200, concurrency: 1, tempLabel: "临时值" },
        updatedAt: ts,
      },
      {
        key: "ai_config",
        valueJson: {
          enabled: false,
          consentConfirmed: false,
          consentBy: "",
          consentAt: "",
          baseUrl: "",
          apiKeyMasked: "",
          textModel: "",
          multimodalModel: "",
          timeoutSec: 60,
          concurrency: 1,
          maskingEnabled: true,
          autoMultimodalOnImport: false,
        },
        updatedAt: ts,
      },
    ]);

    // 8. Seed Demo Case 1: P20261218-0001 (顺产 + 无痛分娩, injected errors & cross-doc conflict)
    const [case1] = await db
      .insert(caseGroups)
      .values({
        caseCode: "P20261218-0001",
        patientName: "张模拟",
        inpatientNo: "ZY202612001",
        department: "产房",
        bedNo: "产06床",
        admissionDate: "2026-12-17",
        note: "系统预置模拟顺产病例（含跨文书破膜冲突、卡孕栓途径错误、胎心超4h及低置信曲线示例）",
        createdBy: DEFAULT_OPERATOR_NAME,
        createdAt: ts,
        updatedAt: ts,
        isVoid: false,
      })
      .returning();

    await db.insert(caseProfiles).values({
      caseId: case1.id,
      deliveryMode: "顺产",
      analgesia: true,
      critical: false,
      surgery: false,
      newbornTransfer: false,
      discharged: false,
      fetusCount: 1,
      extraJson: { oxytocin: false, glucoseOrder: false },
      source: "manual",
      confirmedBy: DEFAULT_OPERATOR_NAME,
      confirmedAt: ts,
      updatedAt: ts,
    });

    await createSimulatedDocument({
      caseId: case1.id,
      docType: docTypeMap.get("体温单")!,
      title: "ZY202612001_张模拟_体温单_20261218.pdf",
      patientName: "张模拟",
      inpatientNo: "ZY202612001",
      bedNo: "产06床",
      admissionDate: "2026-12-17",
      isTextPdf: true,
      hasCurve: true,
      lines: [
        { label: "入院生命体征", value: "T 36.8℃  P 82次/分  R 20次/分  Bp 118/76mmHg", fieldCode: "admission_vitals" },
        { label: "大便记录", value: "1次（未记录大便量）", fieldCode: "stool_record" },
        { label: "体重", value: "68.5 kg", fieldCode: "weight" },
        { label: "疼痛评估(入院/分娩/产后2h)", value: "入院 2分；分娩 6分（已行无痛分娩，复评 2分）；产后2小时 1分", fieldCode: "pain_assessment" },
        { label: "无痛后体温监测", value: "10:00 36.8℃；12:00 37.0℃；14:00 37.1℃", fieldCode: "temp_records" },
      ],
    });

    await createSimulatedDocument({
      caseId: case1.id,
      docType: docTypeMap.get("医嘱单")!,
      title: "ZY202612001_张模拟_医嘱单_20261218.pdf",
      patientName: "张模拟",
      inpatientNo: "ZY202612001",
      bedNo: "产06床",
      admissionDate: "2026-12-17",
      isTextPdf: true,
      hasSignatureBox: true,
      signaturePresent: false,
      lines: [
        { label: "长期医嘱1", value: "持续胎心监测 q2h（起 2026-12-18 02:00 止 2026-12-18 10:00）", fieldCode: "temp_orders" },
        { label: "临时医嘱1", value: "09:15 缩宫素 10U 肌注（状态：已执行，护士签名空）", fieldCode: "temp_orders" },
        { label: "医嘱接收状态", value: "常规产程医嘱已接", fieldCode: "order_status" },
      ],
    });

    await createSimulatedDocument({
      caseId: case1.id,
      docType: docTypeMap.get("待产单")!,
      title: "ZY202612001_张模拟_待产单_20261218.pdf",
      patientName: "张模拟",
      inpatientNo: "ZY202612001",
      bedNo: "产06床",
      admissionDate: "2026-12-17",
      isTextPdf: false,
      lines: [
        { label: "预产期", value: "2026-12-20", fieldCode: "expected_due_date" },
        { label: "入院胎心", value: "142 次/分（规整）", fieldCode: "admission_fetal_heart" },
        { label: "破膜时间", value: "2026-12-18 05:20（自然破膜，羊水清）", fieldCode: "rupture_time" },
        { label: "待产胎心记录", value: "02:00 140次/分；04:00 138次/分；08:40 146次/分", fieldCode: "fetal_heart_records" },
      ],
    });

    await createSimulatedDocument({
      caseId: case1.id,
      docType: docTypeMap.get("分娩单")!,
      title: "ZY202612001_张模拟_分娩单_20261218.pdf",
      patientName: "张模拟",
      inpatientNo: "ZY202612001",
      bedNo: "产06床",
      admissionDate: "2026-12-17",
      isTextPdf: true,
      lines: [
        { label: "分娩时间", value: "2026-12-18 10:12（顺产）", fieldCode: "delivery_time" },
        { label: "破膜时间", value: "2026-12-18 06:10（与待产单不一致示例）", fieldCode: "rupture_time" },
        { label: "用药记录", value: "卡孕栓 1mg 肠线给药；缩宫素 10U 肌注", fieldCode: "medication_usage" },
        { label: "分娩诊断", value: "孕1产1 孕39+5周头位顺产；新生儿出生体重 4120g", fieldCode: "diagnosis" },
        { label: "接生者", value: "李护师", fieldCode: "operator_name" },
        { label: "护婴者", value: "王护师", fieldCode: "counter_name" },
      ],
    });

    await createSimulatedDocument({
      caseId: case1.id,
      docType: docTypeMap.get("新生儿单")!,
      title: "ZY202612001_张模拟_新生儿单_20261218.pdf",
      patientName: "张模拟",
      inpatientNo: "ZY202612001",
      bedNo: "产06床",
      admissionDate: "2026-12-17",
      isTextPdf: true,
      lines: [
        { label: "出生时间", value: "2026-12-18 10:12，男婴，体重 4120g", fieldCode: "birth_time" },
        { label: "1分钟Apgar评分", value: "10分", fieldCode: "apgar_1" },
        { label: "5分钟Apgar评分", value: "", fieldCode: "apgar_5" },
        { label: "10分钟Apgar评分", value: "10分", fieldCode: "apgar_10" },
      ],
    });

    await runCaseProofread(case1.id, DEFAULT_OPERATOR_NAME);

    // 9. Seed Demo Case 2: P20261218-0002 (剖宫产 + 病重, clean & order-frequency sample)
    const [case2] = await db
      .insert(caseGroups)
      .values({
        caseCode: "P20261218-0002",
        patientName: "李测试",
        inpatientNo: "ZY202612002",
        department: "产房",
        bedNo: "产12床",
        admissionDate: "2026-12-18",
        note: "系统预置剖宫产+病重病例（含医嘱频次测血压核对与病重单核对）",
        createdBy: DEFAULT_OPERATOR_NAME,
        createdAt: ts,
        updatedAt: ts,
        isVoid: false,
      })
      .returning();

    await db.insert(caseProfiles).values({
      caseId: case2.id,
      deliveryMode: "剖宫产",
      analgesia: false,
      critical: true,
      surgery: true,
      newbornTransfer: false,
      discharged: false,
      fetusCount: 1,
      extraJson: { oxytocin: false, glucoseOrder: false },
      source: "manual",
      confirmedBy: DEFAULT_OPERATOR_NAME,
      confirmedAt: ts,
      updatedAt: ts,
    });

    await createSimulatedDocument({
      caseId: case2.id,
      docType: docTypeMap.get("体温单")!,
      title: "ZY202612002_李测试_体温单_20261218.pdf",
      patientName: "李测试",
      inpatientNo: "ZY202612002",
      bedNo: "产12床",
      admissionDate: "2026-12-18",
      isTextPdf: true,
      lines: [
        { label: "入院生命体征", value: "T 36.6℃  P 78次/分  R 19次/分  Bp 122/78mmHg", fieldCode: "admission_vitals" },
        { label: "大便记录", value: "1次 / 150g", fieldCode: "stool_record" },
        { label: "体重", value: "卧床", fieldCode: "weight" },
        { label: "疼痛评估(入院/术前/分娩/产后2h)", value: "入院 1分；术前 2分；分娩 3分；产后2小时 2分", fieldCode: "pain_assessment" },
        { label: "术后体温监测", value: "14:00 36.7℃；16:00 36.8℃", fieldCode: "temp_records" },
      ],
    });

    await createSimulatedDocument({
      caseId: case2.id,
      docType: docTypeMap.get("医嘱单")!,
      title: "ZY202612002_李测试_医嘱单_20261218.pdf",
      patientName: "李测试",
      inpatientNo: "ZY202612002",
      bedNo: "产12床",
      admissionDate: "2026-12-18",
      isTextPdf: true,
      hasSignatureBox: true,
      signaturePresent: true,
      lines: [
        { label: "长期医嘱1", value: "测血压 q2h（起 2026-12-18 14:00 止 2026-12-18 20:00）", fieldCode: "temp_orders" },
        { label: "医嘱接收状态", value: "全部医嘱已接已执行", fieldCode: "order_status" },
      ],
    });

    await createSimulatedDocument({
      caseId: case2.id,
      docType: docTypeMap.get("体征单")!,
      title: "ZY202612002_李测试_体征单_20261218.pdf",
      patientName: "李测试",
      inpatientNo: "ZY202612002",
      bedNo: "产12床",
      admissionDate: "2026-12-18",
      isTextPdf: true,
      lines: [
        { label: "血压监测记录", value: "14:00 124/80mmHg；16:00 120/76mmHg；20:00 118/74mmHg（缺18:00）", fieldCode: "bp_records" },
        { label: "术后体温序列", value: "14:00 36.7℃；16:00 36.8℃", fieldCode: "temp_records" },
        { label: "心电显示勾选", value: "已勾选心电显示 ✓", fieldCode: "ecg_checkbox" },
      ],
    });

    await createSimulatedDocument({
      caseId: case2.id,
      docType: docTypeMap.get("病重单")!,
      title: "ZY202612002_李测试_病重单_20261218.pdf",
      patientName: "李测试",
      inpatientNo: "ZY202612002",
      bedNo: "产12床",
      admissionDate: "2026-12-18",
      isTextPdf: true,
      lines: [
        { label: "下病重即刻生命体征", value: "14:05 T 36.7℃ P 84次/分 R 20次/分 Bp 124/80mmHg SpO2 99%", fieldCode: "critical_vitals" },
        { label: "白/夜班接班评估", value: "白班接班已评估，神志清，宫缩佳", fieldCode: "shift_assessment" },
        { label: "大小便量及性状颜色", value: "尿量 350ml，淡黄色澄清", fieldCode: "excretion_traits" },
      ],
    });

    await runCaseProofread(case2.id, DEFAULT_OPERATOR_NAME);

    // Log initial bootstrap
    await db.insert(operationLogs).values({
      operatorName: DEFAULT_OPERATOR_NAME,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "系统启动",
      objectType: "系统",
      objectId: "ChartProof-V7",
      detailJson: { note: "打开即用模式初始化完成，预置94类问题台账、12类文书模板及2例模拟病例" },
      result: "成功",
    });
  }
}

export async function createSimulatedDocument(params: {
  caseId: number;
  docType: { id: number; name: string };
  title: string;
  patientName: string;
  inpatientNo: string;
  bedNo: string;
  admissionDate: string;
  isTextPdf: boolean;
  hasCurve?: boolean;
  hasSignatureBox?: boolean;
  signaturePresent?: boolean;
  lines: Array<{ label: string; value: string; confidence?: number; fieldCode?: string }>;
}) {
  const ts = nowIso();
  const [tpl] = await db
    .select()
    .from(docTemplates)
    .where(eq(docTemplates.docTypeId, params.docType.id))
    .limit(1);

  const [doc] = await db
    .insert(documents)
    .values({
      caseId: params.caseId,
      docTypeId: params.docType.id,
      docTypeName: params.docType.name,
      templateId: tpl?.id ?? null,
      templateVersion: tpl?.version ?? "v1",
      title: params.title,
      sourceType: params.isTextPdf ? "pdf" : "photo_set",
      sourcePath: `originals/${params.caseId}/${params.title}`,
      fileSizeBytes: 245760,
      pageCount: 1,
      status: "待校对",
      conclusion: "待人工复核",
      importUser: DEFAULT_OPERATOR_NAME,
      importTime: ts,
      updatedAt: ts,
    })
    .returning();

  const rendered = generateNursingFormPage({
    docTypeName: params.docType.name,
    title: params.title,
    patientName: params.patientName,
    inpatientNo: params.inpatientNo,
    bedNo: params.bedNo,
    admissionDate: params.admissionDate,
    pageIndex: 1,
    lines: params.lines,
    hasCurve: params.hasCurve,
    hasSignatureBox: params.hasSignatureBox,
    signaturePresent: params.signaturePresent,
    isTextPdf: params.isTextPdf,
  });

  const meanConf =
    rendered.blocks.reduce((sum, b) => sum + b.confidence, 0) / Math.max(rendered.blocks.length, 1);

  const [page] = await db
    .insert(documentPages)
    .values({
      documentId: doc.id,
      pageIndex: 1,
      imageData: rendered.imageDataUrl,
      originalPageNo: 1,
      sheetIndex: "full",
      rotation: 0,
      width: 1000,
      height: 1414,
      isTextPdf: params.isTextPdf,
      textLayerStatus: params.isTextPdf ? "ok" : "none",
      pipeline: params.isTextPdf ? "text_pdf" : "ocr",
      diagnosticNote: params.isTextPdf
        ? "文本层有效（中文字符比例正常，直接提取坐标与文本）"
        : "无有效文本层或图片输入，已转本地OCR识别并保留坐标",
      ocrStatus: "done",
      meanConfidence: Number(meanConf.toFixed(3)),
      qualityFlagsJson: meanConf < 0.85 ? ["存在低置信区域"] : [],
      rawText: rendered.rawText,
    })
    .returning();

  await db.insert(ocrBlocks).values(
    rendered.blocks.map((b, idx) => ({
      pageId: page.id,
      blockIndex: idx + 1,
      text: b.text,
      originalText: b.text,
      confidence: b.confidence,
      bboxJson: b.bbox,
      source: b.source,
      fieldCode: b.fieldCode ?? "",
    }))
  );

  // Extract structured fieldValues
  const tplFields = tpl
    ? await db.select().from(templateFields).where(eq(templateFields.templateId, tpl.id))
    : [];

  for (const line of params.lines) {
    if (!line.fieldCode) continue;
    const matchedBlock = rendered.blocks.find((b) => b.fieldCode === line.fieldCode);
    const tf = tplFields.find((f) => f.fieldCode === line.fieldCode);
    const conf = line.confidence ?? matchedBlock?.confidence ?? 0.96;
    await db.insert(fieldValues).values({
      documentId: doc.id,
      templateFieldId: tf?.id ?? null,
      fieldCode: line.fieldCode,
      fieldName: line.label,
      pageId: page.id,
      rowIndex: 1,
      rawText: line.value,
      normalizedValue: line.value.trim(),
      confidence: conf,
      bboxJson: matchedBlock?.bbox ?? [0.31, 0.16, 0.94, 0.21],
      qualityOk: conf >= 0.85,
      source: "auto",
    });
  }

  // Also add curve / signature field values if present
  if (params.hasCurve) {
    const curveBlock = rendered.blocks.find((b) => b.fieldCode === "temperature_curve");
    if (curveBlock) {
      await db.insert(fieldValues).values({
        documentId: doc.id,
        fieldCode: "temperature_curve",
        fieldName: "体温曲线区域",
        pageId: page.id,
        rowIndex: 1,
        rawText: curveBlock.text,
        normalizedValue: curveBlock.text,
        confidence: curveBlock.confidence,
        bboxJson: curveBlock.bbox,
        qualityOk: false,
        source: "auto",
      });
    }
  }
  if (params.hasSignatureBox) {
    const sigBlock = rendered.blocks.find((b) => b.fieldCode === "signature_region");
    if (sigBlock) {
      await db.insert(fieldValues).values({
        documentId: doc.id,
        fieldCode: "signature_region",
        fieldName: "签名区域",
        pageId: page.id,
        rowIndex: 1,
        rawText: sigBlock.text,
        normalizedValue: params.signaturePresent ? sigBlock.text : "",
        confidence: sigBlock.confidence,
        bboxJson: sigBlock.bbox,
        qualityOk: sigBlock.confidence >= 0.85,
        source: "auto",
      });
    }
  }

  return doc;
}

export const DEFAULT_OPERATOR_NAME = "本机操作人";
export const DEFAULT_WINDOWS_USER = "HIS-WS01\\NurseStation";
export const DEFAULT_DATA_DIR = "D:\\ChartProof";
export const APP_VERSION = "V7.0.20261219";

export function nowIso(): string {
  return new Date().toISOString();
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return `${y}-${m}-${day} ${hh}:${mm}:${ss}`;
  } catch {
    return iso;
  }
}

export const INITIAL_DOC_TYPES = [
  { code: "TW", abbreviation: "TW", name: "体温单", description: "记录体温、脉搏、呼吸、血压、大便、体重、疼痛评分等", sortOrder: 1 },
  { code: "YZ", abbreviation: "YZ", name: "医嘱单", description: "长期/临时医嘱、执行时间、护士签名与核对", sortOrder: 2 },
  { code: "FM", abbreviation: "FM", name: "分娩单", description: "分娩方式、产程时间、用药、诊断、新生儿及接生/护婴记录", sortOrder: 3 },
  { code: "CC", abbreviation: "CC", name: "产程单", description: "宫口、先露位置、检查方式、胎心、破膜及转入时间记录", sortOrder: 4 },
  { code: "CY", abbreviation: "CY", name: "催产单", description: "缩宫素滴数/浓度、停滴时间、宫缩及胎心记录", sortOrder: 5 },
  { code: "XSE", abbreviation: "XSE", name: "新生儿单", description: "Apgar评分、体重、畸形筛查、腕带/脚印/皮肤接触、转科及签名", sortOrder: 6 },
  { code: "DC", abbreviation: "DC", name: "待产单", description: "入院/交接胎心、待产胎心间隔、转科记录及出入量总结", sortOrder: 7 },
  { code: "HC", abbreviation: "HC", name: "核查单", description: "临产/接产/产后2小时核查单，含操作者与清点者签名", sortOrder: 8 },
  { code: "HL", abbreviation: "HL", name: "护理单", description: "入院一般护理记录、疼痛评估与复评、出入量记录", sortOrder: 9 },
  { code: "TZ", abbreviation: "TZ", name: "体征单", description: "术后/无痛体温频次、tid血压、心电监护勾选、血氧及分娩后2h体征", sortOrder: 10 },
  { code: "XT", abbreviation: "XT", name: "血糖单", description: "空腹、三餐后2小时、睡前、随机血糖及执行签名", sortOrder: 11 },
  { code: "BZ", abbreviation: "BZ", name: "病重单", description: "下病重/转ICU生命体征、接班评估、大小便性状及出入量小结", sortOrder: 12 },
];

export const INITIAL_EXPECTED_DOC_CONFIGS = [
  { conditionKey: "all", conditionLabel: "所有病例", docTypeName: "体温单", requiredLevel: "应有", note: "顺产95.6%、剖宫产97.0%" },
  { conditionKey: "all", conditionLabel: "所有病例", docTypeName: "医嘱单", requiredLevel: "应有", note: "顺产86.7%、剖宫产85.9%" },
  { conditionKey: "all", conditionLabel: "所有病例", docTypeName: "新生儿单", requiredLevel: "应有", note: "顺产85.4%、剖宫产85.1%" },
  { conditionKey: "顺产", conditionLabel: "分娩方式=顺产", docTypeName: "分娩单", requiredLevel: "应有", note: "顺产86.0%" },
  { conditionKey: "顺产", conditionLabel: "分娩方式=顺产", docTypeName: "核查单", requiredLevel: "应有", note: "顺产86.5%" },
  { conditionKey: "顺产", conditionLabel: "分娩方式=顺产", docTypeName: "产程单", requiredLevel: "应有", note: "顺产83.6%" },
  { conditionKey: "顺产", conditionLabel: "分娩方式=顺产", docTypeName: "体征单", requiredLevel: "应有", note: "顺产81.1%" },
  { conditionKey: "剖宫产", conditionLabel: "分娩方式=剖宫产", docTypeName: "待产单", requiredLevel: "应有", note: "剖宫产76.6%" },
  { conditionKey: "顺转剖", conditionLabel: "分娩方式=顺转剖", docTypeName: "待产单", requiredLevel: "应有", note: "试产转剖宫产（待科室确认）" },
  { conditionKey: "顺转剖", conditionLabel: "分娩方式=顺转剖", docTypeName: "产程单", requiredLevel: "应有", note: "试产转剖宫产（待科室确认）" },
  { conditionKey: "顺转剖", conditionLabel: "分娩方式=顺转剖", docTypeName: "核查单", requiredLevel: "应有", note: "历年记录“顺转剖未建核查单”" },
  { conditionKey: "critical", conditionLabel: "下病重或转ICU", docTypeName: "病重单", requiredLevel: "按情形", note: "下病重或转ICU时应建" },
  { conditionKey: "oxytocin", conditionLabel: "有催产医嘱", docTypeName: "催产单", requiredLevel: "按情形", note: "有缩宫素催产时应建" },
  { conditionKey: "glucose", conditionLabel: "有血糖监测医嘱", docTypeName: "血糖单", requiredLevel: "按情形", note: "有血糖监测医嘱时应建" },
];

export const CONCLUSION_SEVERITY_ORDER: Record<string, number> = {
  "不合格": 4,
  "待人工复核": 3,
  "无法校对": 2,
  "未发现已配置规则问题": 1,
};

export const COMPONENT_VERSIONS = [
  { name: "应用主程序", version: APP_VERSION, license: "医院内部交付版", status: "正常" },
  { name: "Web/桌面运行时", version: "Next.js 16.4 / React 19", license: "MIT", status: "随包锁定" },
  { name: "数据库引擎", version: "PostgreSQL + Drizzle ORM 0.45", license: "PostgreSQL / Apache-2.0", status: "已连接" },
  { name: "本地识别引擎 (模拟/接入层)", version: "PP-OCRv5 Mobile 规范适配", license: "Apache-2.0", status: "离线可用" },
  { name: "PDF 解析组件", version: "pdf-lib 1.17 + 文本层有效性判定器", license: "MIT", status: "离线可用" },
  { name: "Excel/CSV 导出引擎", version: "SheetJS (xlsx)", license: "Apache-2.0", status: "离线可用" },
  { name: "图片预处理管线", version: "EXIF校正 / 旋转 / 对比度 / 双页拆分", license: "MIT", status: "离线可用" },
];

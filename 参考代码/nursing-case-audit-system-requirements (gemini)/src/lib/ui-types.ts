export interface OcrBlockDTO {
  id: number;
  pageId: number;
  blockIndex: number;
  text: string;
  originalText: string;
  confidence: number;
  bboxJson: number[];
  source: string;
  fieldCode: string;
  correctedBy: string;
  correctedAt: string;
}

export interface DocumentPageDTO {
  id: number;
  documentId: number;
  pageIndex: number;
  imageData: string;
  originalPageNo: number;
  sheetIndex: string;
  rotation: number;
  contrastBoost: boolean;
  width: number;
  height: number;
  isTextPdf: boolean;
  textLayerStatus: string;
  pipeline: string;
  diagnosticNote: string;
  ocrStatus: string;
  meanConfidence: number;
  qualityFlagsJson: string[];
  rawText: string;
  blocks: OcrBlockDTO[];
}

export interface DocumentDTO {
  id: number;
  caseId: number;
  docTypeId: number | null;
  docTypeName: string;
  templateId: number | null;
  templateVersion: string;
  title: string;
  sourceType: string;
  sourcePath: string;
  fileSizeBytes: number;
  pageCount: number;
  status: string;
  conclusion: string;
  failureReason: string;
  importUser: string;
  importTime: string;
  updatedAt: string;
  handledBy: string;
  handledAt: string;
  pages: DocumentPageDTO[];
  fieldValues: Array<{
    id: number;
    fieldCode: string;
    fieldName: string;
    pageId: number | null;
    rawText: string;
    normalizedValue: string;
    confidence: number;
    bboxJson: number[];
    qualityOk: boolean;
    source: string;
    confirmedBy: string;
    correctedBy: string;
  }>;
  ruleRuns: Array<{
    id: number;
    ruleNo: string;
    ruleVersion: string;
    status: string;
    reason: string;
    runAt: string;
  }>;
}

export interface IssueDTO {
  id: number;
  caseId: number;
  documentId: number;
  pageId: number | null;
  pageIndex: number;
  ruleNo: string;
  ruleVersion: string;
  problemType: string;
  severity: string;
  source: string;
  relatedDocumentId: number | null;
  relatedDocName: string;
  bboxJson: number[];
  originalText: string;
  description: string;
  suggestion: string;
  confidenceMeta: string;
  confirmationStatus: string;
  status: string;
  createdAt: string;
  handledBy: string;
  handledAt: string;
  remark: string;
}

export interface ReviewItemDTO {
  id: number;
  caseId: number;
  documentId: number | null;
  pageId: number | null;
  pageIndex: number;
  ruleNo: string;
  source: string;
  reasonType: string;
  evidenceText: string;
  bboxJson: number[];
  description: string;
  suggestedAction: string;
  aiCallId: number | null;
  status: string;
  resolvedBy: string;
  resolvedAt: string;
  note: string;
}

export interface ManualCheckDTO {
  id: number;
  caseId: number;
  documentId: number;
  ruleNo: string;
  ruleName: string;
  problemType: string;
  status: string;
  issueId: number | null;
  operator: string;
  checkedAt: string;
  note: string;
}

export interface CaseProfileDTO {
  id: number;
  caseId: number;
  deliveryMode: string;
  analgesia: boolean;
  critical: boolean;
  surgery: boolean;
  newbornTransfer: boolean;
  discharged: boolean;
  fetusCount: number;
  extraJson: Record<string, unknown>;
  source: string;
  confirmedBy: string;
  confirmedAt: string;
}

export interface CaseSummaryDTO {
  id: number;
  caseCode: string;
  patientName: string;
  inpatientNo: string;
  department: string;
  bedNo: string;
  admissionDate: string;
  note: string;
  createdAt: string;
  profile: CaseProfileDTO | null;
  docCount: number;
  hisModifiedDocs: number;
  conclusion: string;
  issueStats: { total: number; pending: number; done: number; ignored: number };
  reviewStats: { total: number; pending: number };
  manualStats: { total: number; checked: number };
  expectedMissingCount: number;
}

export function conclusionBadgeClass(conclusion: string): string {
  switch (conclusion) {
    case "不合格":
      return "bg-rose-50 text-rose-700 border-rose-200";
    case "待人工复核":
      return "bg-amber-50 text-amber-700 border-amber-200";
    case "无法校对":
      return "bg-slate-200 text-slate-700 border-slate-300";
    case "未发现已配置规则问题":
      return "bg-emerald-50 text-emerald-700 border-emerald-200";
    default:
      return "bg-slate-100 text-slate-600 border-slate-200";
  }
}

export function severityBadgeClass(severity: string): string {
  switch (severity) {
    case "严重":
      return "bg-rose-100 text-rose-800 border-rose-300";
    case "警告":
      return "bg-amber-100 text-amber-800 border-amber-300";
    default:
      return "bg-sky-100 text-sky-800 border-sky-300";
  }
}

export function tierBadgeClass(tier: string): string {
  switch (tier) {
    case "L1":
      return "bg-teal-50 text-teal-800 border-teal-200";
    case "L2":
      return "bg-amber-50 text-amber-800 border-amber-200";
    default:
      return "bg-slate-100 text-slate-700 border-slate-300";
  }
}

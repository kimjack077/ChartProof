import {
  pgTable,
  serial,
  text,
  integer,
  boolean,
  doublePrecision,
  timestamp,
  jsonb,
} from "drizzle-orm/pg-core";

// 1. 患者组（病例组）
export const caseGroups = pgTable("case_group", {
  id: serial("id").primaryKey(),
  caseCode: text("case_code").notNull().unique(),
  patientName: text("patient_name").notNull().default(""),
  inpatientNo: text("inpatient_no").notNull().default(""),
  department: text("department").notNull().default("产房"),
  bedNo: text("bed_no").notNull().default(""),
  admissionDate: text("admission_date").notNull().default(""),
  note: text("note").notNull().default(""),
  createdBy: text("created_by").notNull().default("本机操作人"),
  createdAt: text("created_at").notNull(),
  updatedAt: text("updated_at").notNull(),
  isVoid: boolean("is_void").notNull().default(false),
  voidReason: text("void_reason").notNull().default(""),
});

// 2. 患者组内其他身份（母婴预留）
export const caseIdentities = pgTable("case_identity", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  role: text("role").notNull().default("新生儿"), // 母亲 / 新生儿
  patientName: text("patient_name").notNull().default(""),
  inpatientNo: text("inpatient_no").notNull().default(""),
  babyNo: text("baby_no").notNull().default(""),
  gender: text("gender").notNull().default(""),
  birthTime: text("birth_time").notNull().default(""),
  note: text("note").notNull().default(""),
});

// 3. 病例概况 (FR-44)
export const caseProfiles = pgTable("case_profile", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .unique()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  deliveryMode: text("delivery_mode").notNull().default(""), // 顺产 / 剖宫产 / 顺转剖 / ""
  analgesia: boolean("analgesia").notNull().default(false),
  critical: boolean("critical").notNull().default(false),
  surgery: boolean("surgery").notNull().default(false),
  newbornTransfer: boolean("newborn_transfer").notNull().default(false),
  discharged: boolean("discharged").notNull().default(false),
  fetusCount: integer("fetus_count").notNull().default(1),
  extraJson: jsonb("extra_json").$type<Record<string, unknown>>().notNull().default({}),
  source: text("source").notNull().default("manual"), // manual / suggested
  confirmedBy: text("confirmed_by").notNull().default(""),
  confirmedAt: text("confirmed_at").notNull().default(""),
  updatedAt: text("updated_at").notNull(),
});

// 4. 文书类型 (FR-16)
export const docTypes = pgTable("doc_type", {
  id: serial("id").primaryKey(),
  code: text("code").notNull().unique(),
  abbreviation: text("abbreviation").notNull().unique(), // TW, YZ, FM, CC, CY, XSE, DC, HC, HL, TZ, XT, BZ
  name: text("name").notNull().unique(),
  description: text("description").notNull().default(""),
  enabled: boolean("enabled").notNull().default(true),
  sortOrder: integer("sort_order").notNull().default(0),
});

// 5. 应有文书配置规则 (Section 6.9)
export const expectedDocConfigs = pgTable("expected_doc_config", {
  id: serial("id").primaryKey(),
  conditionKey: text("condition_key").notNull(), // all / 顺产 / 剖宫产 / 顺转剖 / critical / analgesia / surgery / oxytocin / glucose
  conditionLabel: text("condition_label").notNull(),
  docTypeName: text("doc_type_name").notNull(),
  requiredLevel: text("required_level").notNull().default("应有"), // 应有 / 按情形 / 待确认
  confirmationStatus: text("confirmation_status").notNull().default("待科室确认"),
  enabled: boolean("enabled").notNull().default(true),
  note: text("note").notNull().default(""),
});

// 6. 应有文书核对结果 (FR-45)
export const expectedDocuments = pgTable("expected_document", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  docTypeId: integer("doc_type_id").references(() => docTypes.id),
  docTypeName: text("doc_type_name").notNull(),
  ruleNo: text("rule_no").notNull().default("R-HC-01"),
  status: text("status").notNull().default("missing_review"), // missing_review / confirmed_missing / not_applicable / present
  confirmedBy: text("confirmed_by").notNull().default(""),
  confirmedAt: text("confirmed_at").notNull().default(""),
  note: text("note").notNull().default(""),
});

// 7. 文书模板与版本 (FR-17)
export const docTemplates = pgTable("doc_template", {
  id: serial("id").primaryKey(),
  docTypeId: integer("doc_type_id")
    .notNull()
    .references(() => docTypes.id, { onDelete: "cascade" }),
  name: text("name").notNull(),
  version: text("version").notNull().default("v1"),
  status: text("status").notNull().default("enabled"), // draft / enabled / retired
  pageCountHint: integer("page_count_hint").notNull().default(1),
  layout: text("layout").notNull().default("single"), // single / double
  isPreset: boolean("is_preset").notNull().default(true),
  configJson: jsonb("config_json").$type<Record<string, unknown>>().notNull().default({}),
  createdBy: text("created_by").notNull().default("系统预置"),
  createdAt: text("created_at").notNull(),
  note: text("note").notNull().default(""),
});

// 8. 模板字段定义 (FR-18)
export const templateFields = pgTable("template_field", {
  id: serial("id").primaryKey(),
  templateId: integer("template_id")
    .notNull()
    .references(() => docTemplates.id, { onDelete: "cascade" }),
  fieldCode: text("field_code").notNull(),
  name: text("name").notNull(),
  dataType: text("data_type").notNull().default("text"), // text / number / date / time / enum / boolean / table_cell / repeating_group
  regionType: text("region_type").notNull().default("text"), // text / checkbox / signature / curve
  unit: text("unit").notNull().default(""),
  required: boolean("required").notNull().default(false),
  pageIndex: integer("page_index").notNull().default(1),
  bboxJson: jsonb("bbox_json").$type<number[]>().notNull().default([0.1, 0.1, 0.4, 0.15]),
  extractStrategyJson: jsonb("extract_strategy_json").$type<Record<string, unknown>>().notNull().default({}),
  qualityRuleJson: jsonb("quality_rule_json").$type<Record<string, unknown>>().notNull().default({ min_confidence: 0.85, temp_flag: true }),
  semanticRole: text("semantic_role").notNull().default(""),
  sortOrder: integer("sort_order").notNull().default(0),
});

// 9. 文书主表
export const documents = pgTable("document", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  identityId: integer("identity_id"),
  docTypeId: integer("doc_type_id").references(() => docTypes.id),
  docTypeName: text("doc_type_name").notNull().default("未分类"),
  templateId: integer("template_id").references(() => docTemplates.id),
  templateVersion: text("template_version").notNull().default(""),
  title: text("title").notNull(),
  sourceType: text("source_type").notNull().default("pdf"), // pdf / photo_set
  sourcePath: text("source_path").notNull().default(""),
  fileSizeBytes: integer("file_size_bytes").notNull().default(0),
  pageCount: integer("page_count").notNull().default(1),
  status: text("status").notNull().default("待校对"), // 待校对 / 校对中 / 待处理 / 已处理 / 校对失败 / 已作废
  conclusion: text("conclusion").notNull().default("待人工复核"), // 不合格 / 未发现已配置规则问题 / 待人工复核 / 无法校对
  failureReason: text("failure_reason").notNull().default(""),
  importUser: text("import_user").notNull().default("本机操作人"),
  importTime: text("import_time").notNull(),
  updatedAt: text("updated_at").notNull(),
  handledBy: text("handled_by").notNull().default(""),
  handledAt: text("handled_at").notNull().default(""),
  versionNo: integer("version_no").notNull().default(1),
  isVoid: boolean("is_void").notNull().default(false),
  voidReason: text("void_reason").notNull().default(""),
});

// 10. 文书历史版本文件
export const documentSourceHistories = pgTable("document_source_history", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  versionNo: integer("version_no").notNull().default(1),
  sourcePath: text("source_path").notNull(),
  importUser: text("import_user").notNull().default("本机操作人"),
  importTime: text("import_time").notNull(),
  note: text("note").notNull().default(""),
});

// 11. 文书页面/照片页
export const documentPages = pgTable("document_page", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  pageIndex: integer("page_index").notNull().default(1),
  imageData: text("image_data").notNull().default(""), // SVG/Base64 data URL or simulated form descriptor
  originalPageNo: integer("original_page_no").notNull().default(1),
  sheetIndex: text("sheet_index").notNull().default("full"), // full / left / right
  rotation: integer("rotation").notNull().default(0), // 0 / 90 / 180 / 270
  contrastBoost: boolean("contrast_boost").notNull().default(false),
  width: integer("width").notNull().default(1200),
  height: integer("height").notNull().default(1697),
  isTextPdf: boolean("is_text_pdf").notNull().default(false),
  textLayerStatus: text("text_layer_status").notNull().default("none"), // ok / none / garbled
  pipeline: text("pipeline").notNull().default("ocr"), // text_pdf / ocr
  diagnosticNote: text("diagnostic_note").notNull().default(""),
  ocrStatus: text("ocr_status").notNull().default("done"), // pending / done / failed
  meanConfidence: doublePrecision("mean_confidence").notNull().default(0.92),
  qualityFlagsJson: jsonb("quality_flags_json").$type<string[]>().notNull().default([]),
  rawText: text("raw_text").notNull().default(""),
});

// 12. OCR/文本块
export const ocrBlocks = pgTable("ocr_block", {
  id: serial("id").primaryKey(),
  pageId: integer("page_id")
    .notNull()
    .references(() => documentPages.id, { onDelete: "cascade" }),
  blockIndex: integer("block_index").notNull().default(0),
  text: text("text").notNull(),
  originalText: text("original_text").notNull(),
  confidence: doublePrecision("confidence").notNull().default(0.95),
  bboxJson: jsonb("bbox_json").$type<number[]>().notNull().default([0.1, 0.1, 0.5, 0.14]),
  source: text("source").notNull().default("ocr"), // text_pdf / ocr / ai / manual
  fieldCode: text("field_code").notNull().default(""),
  correctedBy: text("corrected_by").notNull().default(""),
  correctedAt: text("corrected_at").notNull().default(""),
});

// 13. 文书字段提取值
export const fieldValues = pgTable("field_value", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  templateFieldId: integer("template_field_id"),
  fieldCode: text("field_code").notNull(),
  fieldName: text("field_name").notNull(),
  pageId: integer("page_id").references(() => documentPages.id, { onDelete: "cascade" }),
  rowIndex: integer("row_index").notNull().default(0),
  rawText: text("raw_text").notNull().default(""),
  normalizedValue: text("normalized_value").notNull().default(""),
  confidence: doublePrecision("confidence").notNull().default(0.95),
  bboxJson: jsonb("bbox_json").$type<number[]>().notNull().default([0.1, 0.1, 0.3, 0.14]),
  qualityOk: boolean("quality_ok").notNull().default(true),
  source: text("source").notNull().default("auto"), // auto / ai / manual
  confirmedBy: text("confirmed_by").notNull().default(""),
  confirmedAt: text("confirmed_at").notNull().default(""),
  correctedBy: text("corrected_by").notNull().default(""),
  correctedAt: text("corrected_at").notNull().default(""),
});

// 14. 第一层台账：94类问题类型 (Appendix A)
export const problemTypes = pgTable("problem_type", {
  id: serial("id").primaryKey(),
  seqNo: integer("seq_no").notNull().unique(), // 1..94
  docTypeName: text("doc_type_name").notNull(),
  name: text("name").notNull(),
  historicalCount: integer("historical_count").notNull().default(0),
  batchPct: text("batch_pct").notNull().default("0%"),
  batchCount: integer("batch_count").notNull().default(0),
  typicalExamples: text("typical_examples").notNull().default(""),
  automationTier: text("automation_tier").notNull().default("L3"), // L1 / L2 / L3
  notes: text("notes").notNull().default(""),
});

// 15. 第二层台账：具体规则 (Section 6.1)
export const rules = pgTable("rule", {
  id: serial("id").primaryKey(),
  ruleNo: text("rule_no").notNull().unique(),
  name: text("name").notNull(),
  problemTypesJson: jsonb("problem_types_json").$type<number[]>().notNull().default([]),
  ruleFamily: text("rule_family").notNull().default("单文书"), // 单文书 / 跨文书 / 应有文书 / 医嘱频次 / 全文检索
  docTypesJson: jsonb("doc_types_json").$type<string[]>().notNull().default([]),
  templateVersionsJson: jsonb("template_versions_json").$type<string[]>().notNull().default(["*"]),
  tier: text("tier").notNull().default("L1"), // L1 / L2 / L3
  outputKind: text("output_kind").notNull().default("issue"), // issue / review / checklist
  severity: text("severity").notNull().default("警告"), // 严重 / 警告 / 提示
  premise: text("premise").notNull().default(""),
  requiresProfileJson: jsonb("requires_profile_json").$type<string[]>().notNull().default([]),
  requiredFieldsJson: jsonb("required_fields_json").$type<string[]>().notNull().default([]),
  conditionJson: jsonb("condition_json").$type<Record<string, unknown>>().notNull().default({}),
  paramsJson: jsonb("params_json").$type<Record<string, unknown>>().notNull().default({}),
  locatorJson: jsonb("locator_json").$type<Record<string, unknown>>().notNull().default({}),
  messageTemplate: text("message_template").notNull().default(""),
  suggestionTemplate: text("suggestion_template").notNull().default(""),
  qualityRequirementJson: jsonb("quality_requirement_json").$type<Record<string, unknown>>().notNull().default({ min_confidence: 0.85 }),
  exceptionJson: jsonb("exception_json").$type<string[]>().notNull().default([]),
  aiAssist: boolean("ai_assist").notNull().default(false),
  aiInstruction: text("ai_instruction").notNull().default(""),
  confirmationStatus: text("confirmation_status").notNull().default("待科室确认"), // 待科室确认 / 已确认
  basis: text("basis").notNull().default("历年汇总与现场抽查勾选表"),
  owner: text("owner").notNull().default("待科室确认"),
  enabled: boolean("enabled").notNull().default(true),
  status: text("status").notNull().default("启用"), // 启用 / 停用 / 草稿
  version: text("version").notNull().default("0.1"),
  updatedAt: text("updated_at").notNull(),
});

// 16. 规则版本快照 (FR-22)
export const ruleVersions = pgTable("rule_version", {
  id: serial("id").primaryKey(),
  ruleId: integer("rule_id")
    .notNull()
    .references(() => rules.id, { onDelete: "cascade" }),
  version: text("version").notNull(),
  snapshotJson: jsonb("snapshot_json").$type<Record<string, unknown>>().notNull(),
  changeNote: text("change_note").notNull().default(""),
  changedBy: text("changed_by").notNull().default("本机操作人"),
  changedAt: text("changed_at").notNull(),
});

// 17. 规则测试用例 (Section 6.7)
export const ruleTestCases = pgTable("rule_test_case", {
  id: serial("id").primaryKey(),
  ruleNo: text("rule_no").notNull(),
  caseCode: text("case_code").notNull(),
  caseType: text("case_type").notNull(), // hit / miss / boundary / normal
  inputJson: jsonb("input_json").$type<Record<string, unknown>>().notNull().default({}),
  expectedResult: text("expected_result").notNull(), // 命中 / 未命中 / 待复核 / 跳过
  actualResult: text("actual_result").notNull().default(""),
  passed: boolean("passed").notNull().default(true),
  note: text("note").notNull().default(""),
  version: text("version").notNull().default("0.1"),
});

// 18. 规则执行记录 (Section 6.2)
export const ruleRuns = pgTable("rule_run", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  ruleNo: text("rule_no").notNull(),
  ruleVersion: text("rule_version").notNull().default("0.1"),
  status: text("status").notNull(), // hit / miss / skipped / needs_review / hint / manual_only / error
  reason: text("reason").notNull().default(""),
  outputJson: jsonb("output_json").$type<Record<string, unknown>>().notNull().default({}),
  runBatchId: text("run_batch_id").notNull(),
  runAt: text("run_at").notNull(),
});

// 19. 问题项 (FR-29)
export const issues = pgTable("issue", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  pageId: integer("page_id"),
  pageIndex: integer("page_index").notNull().default(1),
  ruleNo: text("rule_no").notNull().default("MANUAL"),
  ruleVersion: text("rule_version").notNull().default("0.1"),
  problemType: text("problem_type").notNull().default(""),
  severity: text("severity").notNull().default("警告"), // 严重 / 警告 / 提示
  source: text("source").notNull().default("rule"), // rule / manual
  relatedDocumentId: integer("related_document_id"),
  relatedDocName: text("related_doc_name").notNull().default(""),
  bboxJson: jsonb("bbox_json").$type<number[]>().notNull().default([]),
  originalText: text("original_text").notNull().default(""),
  description: text("description").notNull(),
  suggestion: text("suggestion").notNull().default(""),
  confidenceMeta: text("confidence_meta").notNull().default(""),
  confirmationStatus: text("confirmation_status").notNull().default("待科室确认"),
  status: text("status").notNull().default("pending"), // pending / done / ignored
  createdAt: text("created_at").notNull(),
  handledBy: text("handled_by").notNull().default(""),
  handledAt: text("handled_at").notNull().default(""),
  remark: text("remark").notNull().default(""),
  isVoid: boolean("is_void").notNull().default(false),
});

// 20. 复核项 (FR-30)
export const reviewItems = pgTable("review_item", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  documentId: integer("document_id").references(() => documents.id, { onDelete: "cascade" }),
  pageId: integer("page_id"),
  pageIndex: integer("page_index").notNull().default(1),
  ruleNo: text("rule_no").notNull().default(""),
  source: text("source").notNull().default("quality"), // quality / rule / l2 / expected_doc / ai
  reasonType: text("reason_type").notNull().default(""),
  evidenceText: text("evidence_text").notNull().default(""),
  bboxJson: jsonb("bbox_json").$type<number[]>().notNull().default([]),
  description: text("description").notNull(),
  suggestedAction: text("suggested_action").notNull().default(""),
  aiCallId: integer("ai_call_id"),
  status: text("status").notNull().default("pending"), // pending / verified / corrected
  resolvedBy: text("resolved_by").notNull().default(""),
  resolvedAt: text("resolved_at").notNull().default(""),
  note: text("note").notNull().default(""),
});

// 21. 人工检查清单记录 (L3, FR-49)
export const manualCheckRecords = pgTable("manual_check_record", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id")
    .notNull()
    .references(() => caseGroups.id, { onDelete: "cascade" }),
  documentId: integer("document_id")
    .notNull()
    .references(() => documents.id, { onDelete: "cascade" }),
  ruleNo: text("rule_no").notNull(),
  ruleName: text("rule_name").notNull(),
  problemType: text("problem_type").notNull().default(""),
  status: text("status").notNull().default("unchecked"), // unchecked / ok / issue_found
  issueId: integer("issue_id"),
  operator: text("operator").notNull().default(""),
  checkedAt: text("checked_at").notNull().default(""),
  note: text("note").notNull().default(""),
});

// 22. 词典 (FR-46)
export const dictionaries = pgTable("dictionary", {
  id: serial("id").primaryKey(),
  dictType: text("dict_type").notNull(), // 药名与途径 / 检查会诊项目 / 频次代码 / 术语同义词 / 单位 / 诊断手术关键词 / 例外用词
  term: text("term").notNull(),
  aliasesJson: jsonb("aliases_json").$type<string[]>().notNull().default([]),
  attrsJson: jsonb("attrs_json").$type<Record<string, unknown>>().notNull().default({}),
  enabled: boolean("enabled").notNull().default(true),
  sortOrder: integer("sort_order").notNull().default(0),
  confirmationStatus: text("confirmation_status").notNull().default("待科室确认"),
  source: text("source").notNull().default("历年汇总预置"),
  note: text("note").notNull().default(""),
  version: text("version").notNull().default("v1.0"),
  updatedBy: text("updated_by").notNull().default("系统预置"),
  updatedAt: text("updated_at").notNull(),
});

// 23. 人员名册 (FR-47)
export const staffRoster = pgTable("staff", {
  id: serial("id").primaryKey(),
  name: text("name").notNull(),
  staffNo: text("staff_no").notNull().unique(),
  role: text("role").notNull().default("护士"), // 医师 / 护士 / 其他
  enabled: boolean("enabled").notNull().default(true),
  note: text("note").notNull().default(""),
  updatedAt: text("updated_at").notNull(),
});

// 24. 模型调用记录 (FR-54)
export const aiCalls = pgTable("ai_call", {
  id: serial("id").primaryKey(),
  operator: text("operator").notNull().default("本机操作人"),
  caseId: integer("case_id"),
  caseCode: text("case_code").notNull().default(""),
  documentId: integer("document_id"),
  docTitle: text("doc_title").notNull().default(""),
  callType: text("call_type").notNull().default("semantic"), // multimodal / semantic / test
  ruleNo: text("rule_no").notNull().default(""),
  model: text("model").notNull().default(""),
  masked: boolean("masked").notNull().default(true),
  requestText: text("request_text").notNull().default(""),
  responseJson: jsonb("response_json").$type<Record<string, unknown>>().notNull().default({}),
  usageJson: jsonb("usage_json").$type<Record<string, unknown>>().notNull().default({}),
  durationMs: integer("duration_ms").notNull().default(0),
  status: text("status").notNull().default("success"), // success / failed / timeout
  errorMessage: text("error_message").notNull().default(""),
  startedAt: text("started_at").notNull(),
  finishedAt: text("finished_at").notNull(),
});

// 25. 任务队列 (FR-09)
export const tasks = pgTable("task", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id"),
  documentId: integer("document_id"),
  taskName: text("task_name").notNull().default(""),
  taskType: text("task_type").notNull().default("proofread"), // import / ocr / proofread / backup
  status: text("status").notNull().default("queued"), // queued / running / completed / failed / cancelled
  progress: integer("progress").notNull().default(0),
  totalPages: integer("total_pages").notNull().default(1),
  processedPages: integer("processed_pages").notNull().default(0),
  startedAt: text("started_at").notNull().default(""),
  finishedAt: text("finished_at").notNull().default(""),
  errorMessage: text("error_message").notNull().default(""),
  cancelRequested: boolean("cancel_requested").notNull().default(false),
});

// 26. 操作日志 (FR-40)
export const operationLogs = pgTable("operation_log", {
  id: serial("id").primaryKey(),
  operatorId: integer("operator_id"),
  operatorName: text("operator_name").notNull().default("本机操作人"),
  windowsUser: text("windows_user").notNull().default("HIS-WS01\\NurseStation"),
  operatedAt: text("operated_at").notNull(),
  actionType: text("action_type").notNull(),
  objectType: text("object_type").notNull(),
  objectId: text("object_id").notNull().default(""),
  detailJson: jsonb("detail_json").$type<Record<string, unknown>>().notNull().default({}),
  result: text("result").notNull().default("成功"),
});

// 27. 问题/文档处理留痕 (FR-33)
export const issueActionLogs = pgTable("issue_action_log", {
  id: serial("id").primaryKey(),
  issueId: integer("issue_id"),
  documentId: integer("document_id"),
  action: text("action").notNull(),
  remark: text("remark").notNull().default(""),
  operatorName: text("operator_name").notNull().default("本机操作人"),
  windowsUser: text("windows_user").notNull().default("HIS-WS01\\NurseStation"),
  operatedAt: text("operated_at").notNull(),
});

// 28. 备份记录 (FR-39)
export const backupRecords = pgTable("backup_record", {
  id: serial("id").primaryKey(),
  backupType: text("backup_type").notNull().default("manual"), // auto / manual
  backupPath: text("backup_path").notNull(),
  startedAt: text("started_at").notNull(),
  finishedAt: text("finished_at").notNull(),
  sizeBytes: integer("size_bytes").notNull().default(0),
  itemCount: integer("item_count").notNull().default(0),
  snapshotJson: jsonb("snapshot_json").$type<Record<string, unknown>>().notNull().default({}),
  status: text("status").notNull().default("completed"), // completed / failed / restored
  errorMessage: text("error_message").notNull().default(""),
});

// 29. 应用设置 (FR-41, FR-51)
export const appSettings = pgTable("app_setting", {
  key: text("key").primaryKey(),
  valueJson: jsonb("value_json").$type<unknown>().notNull(),
  updatedAt: text("updated_at").notNull(),
});

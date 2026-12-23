import {
  boolean,
  doublePrecision,
  integer,
  pgTable,
  serial,
  text,
} from "drizzle-orm/pg-core";

// 时间统一存本机时间 ISO 8601 字符串（需求 7.1）

export const caseGroup = pgTable("case_group", {
  id: serial("id").primaryKey(),
  caseCode: text("case_code").notNull(),
  patientName: text("patient_name").default("").notNull(),
  inpatientNo: text("inpatient_no").default("").notNull(),
  department: text("department").default("").notNull(),
  bedNo: text("bed_no").default("").notNull(),
  admissionDate: text("admission_date").default("").notNull(),
  note: text("note").default("").notNull(),
  createdBy: text("created_by").default("").notNull(),
  createdAt: text("created_at").notNull(),
  updatedAt: text("updated_at").notNull(),
  isVoid: boolean("is_void").default(false).notNull(),
});

export const caseIdentity = pgTable("case_identity", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull(),
  role: text("role").default("母亲").notNull(),
  patientName: text("patient_name").default("").notNull(),
  inpatientNo: text("inpatient_no").default("").notNull(),
  babyNo: text("baby_no").default("").notNull(),
  gender: text("gender").default("").notNull(),
  birthTime: text("birth_time").default("").notNull(),
  note: text("note").default("").notNull(),
});

export const caseProfile = pgTable("case_profile", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull().unique(),
  deliveryMode: text("delivery_mode"), // 顺产/剖宫产/顺转剖
  analgesia: boolean("analgesia"),
  critical: boolean("critical"),
  surgery: boolean("surgery"),
  newbornTransfer: boolean("newborn_transfer"),
  discharged: boolean("discharged"),
  fetusCount: integer("fetus_count"),
  extraJson: text("extra_json").default("{}").notNull(),
  source: text("source").default("manual").notNull(), // manual/suggested
  confirmedBy: text("confirmed_by").default("").notNull(),
  confirmedAt: text("confirmed_at").default("").notNull(),
  updatedAt: text("updated_at").notNull(),
});

export const expectedDocument = pgTable("expected_document", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull(),
  docTypeCode: text("doc_type_code").notNull(),
  ruleNo: text("rule_no").default("").notNull(),
  status: text("status").notNull(), // missing_review/confirmed_missing/not_applicable
  confirmedBy: text("confirmed_by").default("").notNull(),
  confirmedAt: text("confirmed_at").default("").notNull(),
  note: text("note").default("").notNull(),
});

export const docType = pgTable("doc_type", {
  id: serial("id").primaryKey(),
  code: text("code").notNull().unique(),
  abbreviation: text("abbreviation").notNull(),
  name: text("name").notNull(),
  description: text("description").default("").notNull(),
  enabled: boolean("enabled").default(true).notNull(),
  sortOrder: integer("sort_order").default(0).notNull(),
});

export const docTemplate = pgTable("doc_template", {
  id: serial("id").primaryKey(),
  docTypeId: integer("doc_type_id").notNull(),
  name: text("name").notNull(),
  version: integer("version").default(1).notNull(),
  status: text("status").default("draft").notNull(), // draft/enabled/retired
  pageCountHint: integer("page_count_hint").default(1).notNull(),
  layout: text("layout").default("single").notNull(),
  isPreset: boolean("is_preset").default(false).notNull(),
  note: text("note").default("").notNull(),
  createdBy: text("created_by").default("").notNull(),
  createdAt: text("created_at").notNull(),
});

export const templateField = pgTable("template_field", {
  id: serial("id").primaryKey(),
  templateId: integer("template_id").notNull(),
  fieldCode: text("field_code").notNull(),
  name: text("name").notNull(),
  dataType: text("data_type").default("text").notNull(),
  regionType: text("region_type").default("text").notNull(), // text/checkbox/signature/curve
  unit: text("unit").default("").notNull(),
  required: boolean("required").default(false).notNull(),
  pageIndex: integer("page_index").default(1).notNull(),
  bboxJson: text("bbox_json").default("").notNull(),
  anchor: text("anchor").default("").notNull(),
  regex: text("regex").default("").notNull(),
  minConfidence: doublePrecision("min_confidence").default(0.85).notNull(),
  semanticRole: text("semantic_role").default("").notNull(),
  sortOrder: integer("sort_order").default(0).notNull(),
});

export const document = pgTable("document", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull(),
  identityId: integer("identity_id"),
  docTypeId: integer("doc_type_id"),
  templateId: integer("template_id"),
  templateVersion: integer("template_version"),
  title: text("title").notNull(),
  sourceType: text("source_type").default("pdf").notNull(), // pdf/photo_set/text
  sourcePath: text("source_path").default("").notNull(),
  pageCount: integer("page_count").default(0).notNull(),
  status: text("status").default("待校对").notNull(),
  checkStateJson: text("check_state_json").default("").notNull(),
  importUser: text("import_user").default("").notNull(),
  importTime: text("import_time").notNull(),
  updatedAt: text("updated_at").notNull(),
  versionNo: integer("version_no").default(1).notNull(),
  hisModified: boolean("his_modified").default(false).notNull(),
  hisModifiedBy: text("his_modified_by").default("").notNull(),
  hisModifiedAt: text("his_modified_at").default("").notNull(),
  diagnosisNote: text("diagnosis_note").default("").notNull(),
  isVoid: boolean("is_void").default(false).notNull(),
});

export const documentSourceHistory = pgTable("document_source_history", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id").notNull(),
  versionNo: integer("version_no").notNull(),
  sourcePath: text("source_path").notNull(),
  importUser: text("import_user").default("").notNull(),
  importTime: text("import_time").notNull(),
  note: text("note").default("").notNull(),
});

export const documentPage = pgTable("document_page", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id").notNull(),
  pageIndex: integer("page_index").notNull(),
  imagePath: text("image_path").default("").notNull(),
  originalName: text("original_name").default("").notNull(),
  originalPageNo: integer("original_page_no").default(1).notNull(),
  rotation: integer("rotation").default(0).notNull(),
  width: doublePrecision("width").default(0).notNull(),
  height: doublePrecision("height").default(0).notNull(),
  isTextPdf: boolean("is_text_pdf").default(false).notNull(),
  textLayerStatus: text("text_layer_status").default("none").notNull(), // ok/none/garbled/manual
  pipeline: text("pipeline").default("ocr").notNull(), // text_pdf/ocr/manual
  ocrStatus: text("ocr_status").default("pending").notNull(), // done/pending/failed
  meanConfidence: doublePrecision("mean_confidence"),
  qualityFlags: text("quality_flags").default("").notNull(),
  diagnosis: text("diagnosis").default("").notNull(),
});

export const ocrBlock = pgTable("ocr_block", {
  id: serial("id").primaryKey(),
  pageId: integer("page_id").notNull(),
  documentId: integer("document_id").notNull(),
  blockIndex: integer("block_index").notNull(),
  text: text("text").notNull(),
  originalText: text("original_text").notNull(),
  confidence: doublePrecision("confidence"),
  bboxJson: text("bbox_json").default("").notNull(),
  source: text("source").default("text_pdf").notNull(), // text_pdf/ocr/ai/manual
  correctedBy: text("corrected_by").default("").notNull(),
  correctedAt: text("corrected_at").default("").notNull(),
  confirmedBy: text("confirmed_by").default("").notNull(),
  confirmedAt: text("confirmed_at").default("").notNull(),
});

export const fieldValue = pgTable("field_value", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id").notNull(),
  templateFieldId: integer("template_field_id"),
  fieldCode: text("field_code").notNull(),
  fieldName: text("field_name").default("").notNull(),
  rawText: text("raw_text").default("").notNull(),
  normalizedValue: text("normalized_value").default("").notNull(),
  oldValue: text("old_value").default("").notNull(),
  confidence: doublePrecision("confidence"),
  blockId: integer("block_id"),
  qualityOk: boolean("quality_ok").default(true).notNull(),
  source: text("source").default("auto").notNull(), // auto/ai/manual
  confirmedBy: text("confirmed_by").default("").notNull(),
  correctedBy: text("corrected_by").default("").notNull(),
  correctedAt: text("corrected_at").default("").notNull(),
});

export const dictionary = pgTable("dictionary", {
  id: serial("id").primaryKey(),
  dictType: text("dict_type").notNull(), // drug/exam/frequency/synonym/unit/diagnosis/exception
  term: text("term").notNull(),
  aliasesJson: text("aliases_json").default("[]").notNull(),
  attrsJson: text("attrs_json").default("{}").notNull(),
  enabled: boolean("enabled").default(true).notNull(),
  confirmationStatus: text("confirmation_status").default("待科室确认").notNull(),
  source: text("source").default("预置").notNull(),
  note: text("note").default("").notNull(),
  version: integer("version").default(1).notNull(),
  updatedBy: text("updated_by").default("").notNull(),
  updatedAt: text("updated_at").notNull(),
});

export const staff = pgTable("staff", {
  id: serial("id").primaryKey(),
  name: text("name").notNull(),
  staffNo: text("staff_no").default("").notNull(),
  role: text("role").default("护士").notNull(),
  enabled: boolean("enabled").default(true).notNull(),
  note: text("note").default("").notNull(),
  updatedAt: text("updated_at").notNull(),
});

export const problemType = pgTable("problem_type", {
  id: integer("id").primaryKey(), // 附录 A 序号 1~94
  docCode: text("doc_code").notNull(),
  name: text("name").notNull(),
  count: integer("count").default(0).notNull(),
  tier: text("tier").default("L3").notNull(),
  note: text("note").default("").notNull(),
  confirmationStatus: text("confirmation_status").default("待科室确认").notNull(),
});

export const rule = pgTable("rule", {
  id: serial("id").primaryKey(),
  ruleNo: text("rule_no").notNull().unique(),
  name: text("name").notNull(),
  problemTypesJson: text("problem_types_json").default("[]").notNull(),
  ruleFamily: text("rule_family").default("单文书").notNull(),
  docTypesJson: text("doc_types_json").default("[]").notNull(),
  templateVersions: text("template_versions").default("*").notNull(),
  tier: text("tier").default("L1").notNull(),
  outputKind: text("output_kind").default("issue").notNull(),
  severity: text("severity").default("警告").notNull(),
  premise: text("premise").default("").notNull(),
  requiresProfileJson: text("requires_profile_json").default("[]").notNull(),
  requiredFields: text("required_fields").default("").notNull(),
  conditionJson: text("condition_json").default("{}").notNull(),
  locator: text("locator").default("").notNull(),
  messageTemplate: text("message_template").default("").notNull(),
  suggestionTemplate: text("suggestion_template").default("").notNull(),
  qualityRequirement: text("quality_requirement").default("").notNull(),
  exceptionJson: text("exception_json").default("[]").notNull(),
  aiAssist: boolean("ai_assist").default(false).notNull(),
  aiInstruction: text("ai_instruction").default("").notNull(),
  confirmationStatus: text("confirmation_status").default("待科室确认").notNull(),
  basis: text("basis").default("").notNull(),
  owner: text("owner").default("待定").notNull(),
  enabled: boolean("enabled").default(true).notNull(),
  version: integer("version").default(1).notNull(),
  updatedAt: text("updated_at").notNull(),
});

export const ruleVersion = pgTable("rule_version", {
  id: serial("id").primaryKey(),
  ruleNo: text("rule_no").notNull(),
  version: integer("version").notNull(),
  snapshotJson: text("snapshot_json").notNull(),
  changeNote: text("change_note").default("").notNull(),
  changedBy: text("changed_by").default("").notNull(),
  changedAt: text("changed_at").notNull(),
});

export const ruleTestCase = pgTable("rule_test_case", {
  id: serial("id").primaryKey(),
  caseNo: text("case_no").notNull(),
  ruleNo: text("rule_no").notNull(),
  caseType: text("case_type").notNull(), // hit/miss/boundary/normal
  docCode: text("doc_code").notNull(),
  inputText: text("input_text").notNull(),
  profileJson: text("profile_json").default("").notNull(),
  expectedResult: text("expected_result").notNull(), // hit/miss/needs_review/skipped
  actualResult: text("actual_result").default("").notNull(),
  note: text("note").default("").notNull(),
  lastRunAt: text("last_run_at").default("").notNull(),
});

export const ruleRun = pgTable("rule_run", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id"),
  caseId: integer("case_id").notNull(),
  ruleNo: text("rule_no").notNull(),
  ruleVersion: integer("rule_version").default(1).notNull(),
  status: text("status").notNull(), // hit/miss/skipped/needs_review/hint/manual_only/error
  reason: text("reason").default("").notNull(),
  outputJson: text("output_json").default("").notNull(),
  runBatchId: text("run_batch_id").default("").notNull(),
  runAt: text("run_at").notNull(),
});

export const issue = pgTable("issue", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull(),
  documentId: integer("document_id"),
  pageId: integer("page_id"),
  blockId: integer("block_id"),
  ruleNo: text("rule_no").default("").notNull(),
  ruleVersion: integer("rule_version").default(1).notNull(),
  problemType: text("problem_type").default("").notNull(),
  severity: text("severity").default("警告").notNull(),
  source: text("source").default("rule").notNull(), // rule/manual
  relatedDocumentId: integer("related_document_id"),
  relatedPageId: integer("related_page_id"),
  relatedText: text("related_text").default("").notNull(),
  bboxJson: text("bbox_json").default("").notNull(),
  originalText: text("original_text").default("").notNull(),
  description: text("description").default("").notNull(),
  suggestion: text("suggestion").default("").notNull(),
  confirmationStatus: text("confirmation_status").default("待科室确认").notNull(),
  fingerprint: text("fingerprint").default("").notNull(),
  status: text("status").default("pending").notNull(), // pending/done/ignored
  createdAt: text("created_at").notNull(),
  handledBy: text("handled_by").default("").notNull(),
  handledAt: text("handled_at").default("").notNull(),
  remark: text("remark").default("").notNull(),
  checkRuleNo: text("check_rule_no").default("").notNull(), // 关联的人工检查项
  isVoid: boolean("is_void").default(false).notNull(),
});

export const reviewItem = pgTable("review_item", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id").notNull(),
  documentId: integer("document_id"),
  pageId: integer("page_id"),
  blockId: integer("block_id"),
  ruleNo: text("rule_no").default("").notNull(),
  source: text("source").notNull(), // quality/rule/l2/expected_doc/ai
  reasonType: text("reason_type").default("").notNull(),
  evidenceText: text("evidence_text").default("").notNull(),
  bboxJson: text("bbox_json").default("").notNull(),
  description: text("description").default("").notNull(),
  suggestedAction: text("suggested_action").default("").notNull(),
  aiCallId: integer("ai_call_id"),
  fingerprint: text("fingerprint").default("").notNull(),
  status: text("status").default("pending").notNull(), // pending/verified/corrected
  resolvedBy: text("resolved_by").default("").notNull(),
  resolvedAt: text("resolved_at").default("").notNull(),
  note: text("note").default("").notNull(),
  createdAt: text("created_at").notNull(),
  confirmationStatus: text("confirmation_status").default("待科室确认").notNull(),
});

export const manualCheckRecord = pgTable("manual_check_record", {
  id: serial("id").primaryKey(),
  documentId: integer("document_id").notNull(),
  ruleNo: text("rule_no").notNull(),
  status: text("status").default("unchecked").notNull(), // unchecked/ok/issue_found
  issueId: integer("issue_id"),
  operator: text("operator").default("").notNull(),
  checkedAt: text("checked_at").default("").notNull(),
  note: text("note").default("").notNull(),
});

export const aiCall = pgTable("ai_call", {
  id: serial("id").primaryKey(),
  operator: text("operator").default("").notNull(),
  windowsUser: text("windows_user").default("").notNull(),
  caseId: integer("case_id"),
  caseCode: text("case_code").default("").notNull(),
  documentId: integer("document_id"),
  callType: text("call_type").notNull(), // multimodal/semantic/test
  ruleNo: text("rule_no").default("").notNull(),
  model: text("model").default("").notNull(),
  masked: boolean("masked").default(true).notNull(),
  requestText: text("request_text").default("").notNull(),
  responseJson: text("response_json").default("").notNull(),
  usageJson: text("usage_json").default("").notNull(),
  status: text("status").default("").notNull(),
  errorMessage: text("error_message").default("").notNull(),
  startedAt: text("started_at").notNull(),
  finishedAt: text("finished_at").default("").notNull(),
  durationMs: integer("duration_ms").default(0).notNull(),
});

export const task = pgTable("task", {
  id: serial("id").primaryKey(),
  caseId: integer("case_id"),
  documentId: integer("document_id"),
  taskType: text("task_type").notNull(),
  status: text("status").default("queued").notNull(), // queued/running/done/failed/cancelled
  progress: integer("progress").default(0).notNull(),
  startedAt: text("started_at").default("").notNull(),
  finishedAt: text("finished_at").default("").notNull(),
  errorMessage: text("error_message").default("").notNull(),
  cancelRequested: boolean("cancel_requested").default(false).notNull(),
  createdAt: text("created_at").notNull(),
});

export const operationLog = pgTable("operation_log", {
  id: serial("id").primaryKey(),
  operatorName: text("operator_name").notNull(),
  windowsUser: text("windows_user").default("").notNull(),
  operatedAt: text("operated_at").notNull(),
  actionType: text("action_type").notNull(),
  objectType: text("object_type").default("").notNull(),
  objectId: text("object_id").default("").notNull(),
  detail: text("detail").default("").notNull(),
  result: text("result").default("成功").notNull(),
});

export const backupRecord = pgTable("backup_record", {
  id: serial("id").primaryKey(),
  backupType: text("backup_type").notNull(), // auto/manual
  backupPath: text("backup_path").default("").notNull(),
  startedAt: text("started_at").notNull(),
  finishedAt: text("finished_at").default("").notNull(),
  sizeBytes: integer("size_bytes").default(0).notNull(),
  status: text("status").default("").notNull(),
  errorMessage: text("error_message").default("").notNull(),
});

export const appSetting = pgTable("app_setting", {
  key: text("key").primaryKey(),
  valueJson: text("value_json").notNull(),
  updatedAt: text("updated_at").notNull(),
});

"""数据库结构（V7 7.2）。每个版本一个迁移脚本；只允许追加，不允许修改已发布的迁移。"""

from __future__ import annotations

SCHEMA_V1 = """
CREATE TABLE staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    staff_no TEXT,
    role TEXT NOT NULL DEFAULT '护士',
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE case_group (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_code TEXT NOT NULL UNIQUE,
    patient_name TEXT,
    inpatient_no TEXT,
    department TEXT,
    bed_no TEXT,
    admission_date TEXT,
    note TEXT,
    created_by TEXT,
    created_by_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_void INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE case_identity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES case_group(id),
    role TEXT NOT NULL,
    patient_name TEXT,
    inpatient_no TEXT,
    baby_no INTEGER,
    gender TEXT,
    birth_time TEXT,
    note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE case_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL UNIQUE REFERENCES case_group(id),
    delivery_mode TEXT,
    analgesia INTEGER,
    critical INTEGER,
    surgery INTEGER,
    newborn_transfer INTEGER,
    discharged INTEGER,
    fetus_count INTEGER,
    extra_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'manual',
    confirmed_by TEXT,
    confirmed_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE doc_type (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    abbreviation TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT
);

CREATE TABLE doc_template (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type_id INTEGER NOT NULL REFERENCES doc_type(id),
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'enabled',
    page_count_hint INTEGER,
    layout TEXT NOT NULL DEFAULT 'single',
    config_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT,
    created_at TEXT NOT NULL,
    note TEXT,
    preset_key TEXT UNIQUE,
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    UNIQUE(doc_type_id, name, version)
);

CREATE TABLE template_field (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id INTEGER NOT NULL REFERENCES doc_template(id),
    field_code TEXT NOT NULL,
    name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    region_type TEXT NOT NULL DEFAULT 'text',
    unit TEXT,
    required INTEGER NOT NULL DEFAULT 0,
    page_index INTEGER NOT NULL DEFAULT 1,
    bbox_json TEXT,
    extract_strategy_json TEXT,
    quality_rule_json TEXT,
    semantic_role TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE(template_id, field_code)
);

CREATE TABLE document (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER REFERENCES case_group(id),
    identity_id INTEGER REFERENCES case_identity(id),
    doc_type_id INTEGER REFERENCES doc_type(id),
    template_id INTEGER REFERENCES doc_template(id),
    template_version TEXT,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_path TEXT NOT NULL,
    file_sha256 TEXT,
    file_size INTEGER,
    page_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    conclusion TEXT,
    import_user TEXT,
    import_time TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_void INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE document_source_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id),
    version_no INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    file_sha256 TEXT,
    import_user TEXT,
    import_time TEXT NOT NULL,
    note TEXT
);

CREATE TABLE document_page (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id),
    page_index INTEGER NOT NULL,
    image_path TEXT,
    original_page_no INTEGER,
    sheet_index TEXT,
    rotation INTEGER NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    is_text_pdf INTEGER NOT NULL DEFAULT 0,
    text_layer_status TEXT,
    pipeline TEXT,
    transform_json TEXT,
    ocr_status TEXT NOT NULL DEFAULT 'pending',
    mean_confidence REAL,
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    UNIQUE(document_id, page_index)
);

CREATE TABLE ocr_block (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL REFERENCES document_page(id),
    block_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    original_text TEXT,
    confidence REAL,
    bbox_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'ocr',
    corrected_by TEXT,
    corrected_at TEXT,
    UNIQUE(page_id, block_index)
);

CREATE TABLE field_value (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id),
    template_field_id INTEGER REFERENCES template_field(id),
    page_id INTEGER REFERENCES document_page(id),
    field_code TEXT NOT NULL,
    row_index INTEGER NOT NULL DEFAULT 0,
    raw_text TEXT,
    normalized_value TEXT,
    value_type TEXT,
    confidence REAL,
    bbox_json TEXT,
    quality_ok INTEGER,
    source TEXT NOT NULL DEFAULT 'auto',
    confirmed_by TEXT,
    confirmed_at TEXT,
    corrected_by TEXT,
    corrected_at TEXT
);

CREATE INDEX idx_field_value_doc ON field_value(document_id, field_code);

CREATE TABLE dictionary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dict_type TEXT NOT NULL,
    term TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    attrs_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    confirmation_status TEXT NOT NULL DEFAULT '待科室确认',
    source TEXT,
    note TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    preset_key TEXT UNIQUE,
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_dictionary_type ON dictionary(dict_type, term);

CREATE TABLE problem_type (
    no INTEGER PRIMARY KEY,
    doc_type_code TEXT NOT NULL,
    name TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    pct REAL NOT NULL DEFAULT 0,
    batches INTEGER NOT NULL DEFAULT 0,
    examples TEXT,
    tier TEXT NOT NULL DEFAULT 'L3',
    confirmation_status TEXT NOT NULL DEFAULT '待科室确认',
    note TEXT,
    user_modified INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE rule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    problem_types_json TEXT NOT NULL DEFAULT '[]',
    rule_family TEXT NOT NULL DEFAULT 'single',
    doc_types_json TEXT NOT NULL DEFAULT '[]',
    template_versions_json TEXT NOT NULL DEFAULT '["*"]',
    tier TEXT NOT NULL,
    output_kind TEXT NOT NULL DEFAULT 'issue',
    severity TEXT NOT NULL DEFAULT '警告',
    premise TEXT NOT NULL DEFAULT '',
    requires_profile_json TEXT NOT NULL DEFAULT '[]',
    profile_when_json TEXT NOT NULL DEFAULT '{}',
    required_fields_json TEXT NOT NULL DEFAULT '[]',
    condition_json TEXT NOT NULL DEFAULT '{}',
    params_json TEXT NOT NULL DEFAULT '{}',
    locator_json TEXT,
    message_template TEXT NOT NULL DEFAULT '',
    suggestion_template TEXT NOT NULL DEFAULT '',
    quality_requirement_json TEXT NOT NULL DEFAULT '{}',
    exception_json TEXT NOT NULL DEFAULT '[]',
    ai_assist INTEGER NOT NULL DEFAULT 0,
    ai_instruction TEXT,
    confirmation_status TEXT NOT NULL DEFAULT '待科室确认',
    basis TEXT,
    owner TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    version TEXT NOT NULL DEFAULT '0.1',
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    updated_by TEXT
);

CREATE TABLE rule_version (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL REFERENCES rule(id),
    version TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    change_note TEXT,
    changed_by TEXT,
    changed_at TEXT NOT NULL
);

CREATE TABLE rule_test_case (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_no TEXT NOT NULL REFERENCES rule(rule_no),
    case_type TEXT NOT NULL,
    title TEXT,
    input_json TEXT NOT NULL,
    expected_result TEXT NOT NULL,
    actual_result TEXT,
    note TEXT,
    version TEXT
);

CREATE TABLE rule_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER REFERENCES document(id),
    case_id INTEGER REFERENCES case_group(id),
    rule_no TEXT NOT NULL,
    rule_version TEXT,
    status TEXT NOT NULL,
    reason TEXT,
    output_json TEXT NOT NULL DEFAULT '{}',
    run_batch_id TEXT,
    run_at TEXT NOT NULL
);

CREATE INDEX idx_rule_run_case ON rule_run(case_id, run_batch_id);

CREATE TABLE issue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES case_group(id),
    document_id INTEGER REFERENCES document(id),
    page_id INTEGER REFERENCES document_page(id),
    rule_no TEXT,
    rule_version TEXT,
    problem_type INTEGER,
    severity TEXT NOT NULL DEFAULT '警告',
    source TEXT NOT NULL DEFAULT 'rule',
    related_document_id INTEGER,
    bbox_json TEXT,
    original_text TEXT,
    description TEXT NOT NULL,
    suggestion TEXT,
    confidence_meta_json TEXT,
    confirmation_status TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    loc_key TEXT,
    created_at TEXT NOT NULL,
    handled_by TEXT,
    handled_at TEXT,
    remark TEXT
);

CREATE INDEX idx_issue_case ON issue(case_id, status);

CREATE TABLE review_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES case_group(id),
    document_id INTEGER REFERENCES document(id),
    page_id INTEGER REFERENCES document_page(id),
    rule_no TEXT,
    source TEXT NOT NULL DEFAULT 'quality',
    reason_type TEXT NOT NULL,
    evidence_text TEXT,
    bbox_json TEXT,
    description TEXT NOT NULL,
    suggested_action TEXT,
    ai_call_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    loc_key TEXT,
    resolved_by TEXT,
    resolved_at TEXT,
    note TEXT
);

CREATE INDEX idx_review_case ON review_item(case_id, status);

CREATE TABLE check_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type_code TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    how_to TEXT,
    problem_types_json TEXT NOT NULL DEFAULT '[]',
    preset_key TEXT UNIQUE,
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE manual_check_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id),
    rule_no TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unchecked',
    issue_id INTEGER REFERENCES issue(id),
    operator TEXT,
    checked_at TEXT,
    note TEXT,
    UNIQUE(document_id, rule_no)
);

CREATE TABLE expected_document (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES case_group(id),
    doc_type_id INTEGER NOT NULL REFERENCES doc_type(id),
    rule_no TEXT,
    status TEXT NOT NULL,
    confirmed_by TEXT,
    confirmed_at TEXT,
    note TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(case_id, doc_type_id)
);

CREATE TABLE ai_call (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator TEXT,
    case_id INTEGER REFERENCES case_group(id),
    document_id INTEGER REFERENCES document(id),
    call_type TEXT NOT NULL,
    rule_no TEXT,
    model TEXT,
    masked INTEGER NOT NULL DEFAULT 1,
    request_path TEXT,
    response_json TEXT,
    usage_json TEXT,
    status TEXT NOT NULL,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER,
    document_id INTEGER,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE operation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER,
    operator_name TEXT,
    windows_user TEXT,
    operated_at TEXT NOT NULL,
    action_type TEXT NOT NULL,
    object_type TEXT,
    object_id TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    result TEXT NOT NULL DEFAULT 'ok'
);

CREATE INDEX idx_log_time ON operation_log(operated_at);

CREATE TABLE issue_action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id INTEGER,
    document_id INTEGER,
    action TEXT NOT NULL,
    remark TEXT,
    operator_name TEXT,
    windows_user TEXT,
    operated_at TEXT NOT NULL
);

CREATE TABLE backup_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backup_type TEXT NOT NULL,
    backup_path TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    size_bytes INTEGER,
    file_count INTEGER,
    status TEXT NOT NULL,
    error_message TEXT
);

CREATE TABLE app_setting (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# v2：规则增加“草稿”状态；测试用例补充编号、来源、执行结果与差异原因（V7 6.7）
SCHEMA_V2 = """
ALTER TABLE rule ADD COLUMN draft INTEGER NOT NULL DEFAULT 0;

ALTER TABLE rule_test_case ADD COLUMN case_no TEXT;

ALTER TABLE rule_test_case ADD COLUMN source TEXT NOT NULL DEFAULT 'auto';

ALTER TABLE rule_test_case ADD COLUMN passed INTEGER;

ALTER TABLE rule_test_case ADD COLUMN diff_reason TEXT;

ALTER TABLE rule_test_case ADD COLUMN updated_at TEXT;

ALTER TABLE problem_type ADD COLUMN preset_version INTEGER NOT NULL DEFAULT 0;

ALTER TABLE task ADD COLUMN label TEXT;

ALTER TABLE task ADD COLUMN message TEXT;

ALTER TABLE document ADD COLUMN conclusion_reason TEXT;

ALTER TABLE document ADD COLUMN summary_json TEXT NOT NULL DEFAULT '{}';

ALTER TABLE field_value ADD COLUMN block_ids_json TEXT NOT NULL DEFAULT '[]';

ALTER TABLE field_value ADD COLUMN note TEXT
"""

# v3：质量评价标准台账（需求方 95 项护理文书质量评价标准，第三层台账）
SCHEMA_V3 = """
CREATE TABLE quality_standard (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    standard_no TEXT NOT NULL UNIQUE,
    seq INTEGER NOT NULL,
    category TEXT NOT NULL,
    text TEXT NOT NULL,
    score REAL,
    deduction REAL,
    disposition TEXT NOT NULL,
    doc_type_code TEXT,
    rule_nos_json TEXT NOT NULL DEFAULT '[]',
    note TEXT,
    confirmation_status TEXT NOT NULL DEFAULT '待科室确认',
    source_row INTEGER,
    preset_key TEXT UNIQUE,
    preset_version INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
)
"""

MIGRATIONS: list[tuple[int, str]] = [
    (1, SCHEMA_V1),
    (2, SCHEMA_V2),
    (3, SCHEMA_V3),
]

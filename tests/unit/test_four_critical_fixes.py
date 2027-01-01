"""四项严重问题复现与修复回归测试：

1. 旧的 dismissed 判断与同次响应去重不得因相同简短标题吞掉不同原因的新问题；
2. 整列漏填的真实字段表头与空单元格在 PDF -> Markdown 解析与送审时必须保留；
3. 双人连写/分隔签名确认一次后不得被学成单人全局别名，且历史误存别名也不得自动归人；
4. 快速切换文书或病例时，旧的 loadPageDetail 异步响应不得覆盖当前病例的原文预览。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_review_regressions import FakeLlm, _add_doc, _new_store
from test_v8 import _make_table_pdf, needs_cn_font

from chartproof_v8 import audit, pdf, rectification
from chartproof_v8.deidentify import Deidentifier

APP_JS_PATH = Path(__file__).resolve().parents[2] / "src" / "chartproof_v8" / "static" / "app.js"


# ------------------------------------------------------------------ 1. 旧忽略判断与同次响应去重


def test_dismissed_finding_does_not_swallow_different_reason_on_same_row(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "同题异因", "inpatient_no": "R101"})
        row_text = "|2026-12-20|08:00|体温38.5|胎心170|吸氧|"
        doc_id = _add_doc(store, case["id"], "待产记录", "DC", row_text)
        run1 = store.create_audit_run(case["id"])
        old = store.replace_findings(
            case["id"],
            run1,
            [
                {
                    "severity": "中",
                    "category": "记录缺失",
                    "title": "记录缺失",
                    "document_id": doc_id,
                    "document_title": "待产记录",
                    "page": 1,
                    "evidence": row_text,
                    "reason": "胎心处理记录缺失",
                    "suggestion": "补充胎心处理记录",
                }
            ],
        )[0]
        store.update_finding_status(old["id"], "dismissed")

        # 同一文书、同一行证据、相同简短标题，但原因是完全不同的体温复测问题：不得被旧 dismissed 抑制
        run2 = store.create_audit_run(case["id"])
        merged = store.merge_findings(
            case["id"],
            run2,
            [
                {
                    "severity": "中",
                    "category": "记录缺失",
                    "title": "记录缺失",
                    "document_id": doc_id,
                    "document_title": "待产记录",
                    "page": 1,
                    "evidence": row_text,
                    "reason": "体温复测记录缺失",
                    "suggestion": "补充体温复测记录",
                }
            ],
        )
        assert merged["added"] == 1
        assert merged["suppressed"] == 0
        rows = store.list_findings(case["id"])
        assert len(rows) == 2
        by_reason = {r["reason"]: r for r in rows}
        assert by_reason["胎心处理记录缺失"]["status"] == "dismissed"
        assert by_reason["体温复测记录缺失"]["status"] == "pending"

        # 仅格式不同的同一问题（标点/空白）仍会被正确抑制；改写原因则不再由代码猜测
        run3 = store.create_audit_run(case["id"])
        merged_same = store.merge_findings(
            case["id"],
            run3,
            [
                {
                    "severity": "中",
                    "category": "记录缺失",
                    "title": "记录缺失",
                    "document_id": doc_id,
                    "document_title": "待产记录",
                    "page": 1,
                    "evidence": row_text,
                    "reason": "胎心处理记录缺失。",
                    "suggestion": "补充胎心处理记录",
                }
            ],
        )
        assert merged_same["added"] == 0
        assert merged_same["suppressed"] == 1
    finally:
        store.close()


def test_parse_findings_preserves_distinct_reasons_with_same_short_title_and_row():
    row_text = "|2026-12-20|08:00|体温38.5|胎心170|吸氧|"
    docs = [{"id": 1, "doc_type": "DC", "title": "待产记录", "page_count": 1}]
    answer = {
        "findings": [
            {
                "severity": "中",
                "category": "记录缺失",
                "title": "记录缺失",
                "document_title": "待产记录",
                "page": 1,
                "evidence": row_text,
                "reason": "胎心处理记录缺失",
                "suggestion": "补充胎心处理",
            },
            {
                "severity": "中",
                "category": "记录缺失",
                "title": "记录缺失",
                "document_title": "待产记录",
                "page": 1,
                "evidence": row_text,
                "reason": "体温复测记录缺失",
                "suggestion": "补充体温复测",
            },
            # 格式不同的完全重复条目仍应去重；“改写”不再由代码猜测
            {
                "severity": "中",
                "category": "记录缺失",
                "title": "记录缺失",
                "document_title": "待产记录",
                "page": 1,
                "evidence": row_text,
                "reason": "体温复测 记录缺失。",
                "suggestion": "补充体温复测",
            },
        ]
    }
    parsed = audit._parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=docs,
        masked_digest="",
        masked_pages={(1, 1): row_text},
        session=Deidentifier(enabled=False).create_session(),
    )
    assert len(parsed) == 2
    assert {f["reason"] for f in parsed} == {"胎心处理记录缺失", "体温复测记录缺失"}


# ------------------------------------------------------------------ 2. 整列漏填的真实字段保留


def test_table_rows_to_markdown_keeps_empty_headered_column_and_drops_spurious_blank_cols():
    md = pdf.table_rows_to_markdown(
        [
            ["日期", "时间", "体温℃", "血压(mmHg)", "胎心(次/分)", "", ""],
            ["2026-12-20", "08:00", "36.5", "", "140", "", ""],
            ["2026-12-20", "10:00", "36.8", "", "144", "", ""],
        ]
    )
    assert "本页全空列" not in md
    assert "|日期|时间|体温℃|血压(mmHg)|胎心(次/分)|" in md
    assert "|2026-12-20|08:00|36.5| |140|" in md
    assert "|2026-12-20|10:00|36.8| |144|" in md
    # 无原始表头也无数据的末尾空列不得因合并表头右填产生重复列
    header_line = [ln for ln in md.splitlines() if ln.startswith("|")][0]
    assert header_line == "|日期|时间|体温℃|血压(mmHg)|胎心(次/分)|"


@needs_cn_font
def test_pdf_with_entirely_empty_bp_column_preserves_header_in_audit_prompt(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "空血压列", "inpatient_no": "BP001", "admission_date": "2026-12-20"})
        pdf_file = tmp_path / "待产记录.pdf"
        _make_table_pdf(
            pdf_file,
            ["日期", "时间", "体温", "血压", "胎心", "备注"],
            [
                ["2026-12-20", "08:00", "36.6", "", "142", "一般情况可"],
                ["2026-12-20", "10:00", "36.7", "", "146", "宫缩规律"],
            ],
        )
        doc = audit.import_pdf_bytes(paths, store, case["id"], "待产记录.pdf", pdf_file.read_bytes())
        page_text = store.document_page_texts(doc["id"])[0][1]
        assert "|日期|时间|体温|血压|胎心|备注|" in page_text
        assert "本页全空列" not in page_text

        fake = FakeLlm({"findings": []})
        audit.run_audit(paths, store, fake, case["id"])
        assert "|日期|时间|体温|血压|胎心|备注|" in fake.prompts[0]
        assert "|08:00|36.6| |142|一般情况可|" in fake.prompts[0]
        assert "|10:00|36.7| |146|宫缩规律|" in fake.prompts[0]
    finally:
        store.close()


# ------------------------------------------------------------------ 3. 双人签名不学成单人全局别名


def test_combined_double_signature_never_learned_or_auto_matched_as_single_alias(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        zhang = store.create_nurse("张三")
        li = store.create_nurse("李小四")

        # 后端存储层拒绝将名单双人拼接/分隔签名写入单人别名，但保留正常的单人错字别名
        updated = store.update_nurse(zhang["id"], add_aliases=["张三李小四", "张三/李小四", "张散"])
        assert updated["aliases"] == ["张散"]
        wang = store.create_nurse("王五", aliases=["张三王五", "王武"])
        assert wang["aliases"] == ["王武"]

        # 即使历史库里已经误存了“张三李小四”为张三别名，匹配时也必须识别为双人签名待人工确认，不能自动归给张三
        nurses_with_legacy_polluted_alias = [
            {"id": zhang["id"], "name": "张三", "aliases": ["张三李小四"]},
            {"id": li["id"], "name": "李小四", "aliases": []},
        ]
        res = rectification.match_signer_to_roster("张三李小四", nurses_with_legacy_polluted_alias)
        assert res["status"] == rectification.MATCH_AMBIGUOUS
        assert res["combined_signer"] is True
        assert res["nurse_id"] is None
        assert {c["name"] for c in res["candidates"]} == {"张三", "李小四"}

        # 单人合法别名仍正常自动匹配
        res_single = rectification.match_signer_to_roster("张散", store.list_nurses())
        assert res_single["status"] == rectification.MATCH_ALIAS
        assert res_single["signer"] == "张三"
    finally:
        store.close()


# ------------------------------------------------------------------ 4. 前端：双签名不学习别名 + 旧页面请求不覆盖新病例预览


def _run_node_harness(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=20, check=False)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_frontend_stale_page_load_and_double_signature_alias_guard():
    js_path = json.dumps(str(APP_JS_PATH))
    script = f"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync({js_path}, "utf8");

// 从 IIFE 末尾导出内部待测函数与 state，在不改动生产代码全局污染的前提下直接测试真实 app.js 实现
const marker = "handleRoute();";
const idx = src.lastIndexOf(marker);
if (idx < 0) throw new Error("marker not found");
const instrumented = src.slice(0, idx)
  + "window.__testHooks = {{ state, handleRoute, loadCaseData, loadPageDetail, selectDocument, gotoPage, locateFinding, rcAssignGroupToNurse, rcIsCombinedRosterName, rcLearnableAliases }};"
  + src.slice(idx + marker.length);

const requests = [];
const deferreds = {{}};
function makeDeferred() {{
  let resolve, reject;
  const promise = new Promise((res, rej) => {{ resolve = res; reject = rej; }});
  return {{ promise, resolve, reject }};
}}

const elStub = () => ({{
  innerHTML: "",
  textContent: "",
  style: {{}},
  dataset: {{}},
  classList: {{ toggle() {{}}, add() {{}}, remove() {{}}, contains() {{ return false; }} }},
  addEventListener() {{}},
  querySelector() {{ return null; }},
  querySelectorAll() {{ return []; }},
  scrollIntoView() {{}},
  scrollTop: 0,
}});
const mainEl = elStub();
const docStub = {{
  body: elStub(),
  getElementById(id) {{ return id === "main" ? mainEl : elStub(); }},
  querySelector() {{ return elStub(); }},
  querySelectorAll() {{ return []; }},
  addEventListener() {{}},
  createElement() {{ return elStub(); }},
  documentElement: {{ scrollTop: 0 }},
}};

const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  clearInterval() {{}},
  URLSearchParams,
  localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }},
  location: {{ hash: "#/case/1", pathname: "/" }},
  history: {{ replaceState() {{}} }},
  document: docStub,
  window: {{}},
  fetch: (url, opts) => {{
    requests.push({{ url, method: (opts && opts.method) || "GET", body: opts && opts.body ? JSON.parse(opts.body) : null }});
    const d = makeDeferred();
    deferreds[url] = deferreds[url] || [];
    deferreds[url].push(d);
    return d.promise.then((payload) => ({{
      ok: true,
      status: 200,
      headers: {{ get: () => "application/json" }},
      json: async () => payload,
      text: async () => JSON.stringify(payload),
    }}));
  }},
}};
sandbox.window = sandbox;
sandbox.window.addEventListener = () => {{}};
sandbox.window.scrollTo = () => {{}};
vm.runInNewContext(instrumented, sandbox);

(async () => {{
  const h = sandbox.window.__testHooks;

  // --- 场景 A：病例甲慢页面请求在切换到病例乙后返回，绝不能覆盖病例乙预览 ---
  h.state.view = "case";
  h.state.caseId = 1;
  h.state.caseData = {{
    case: {{ id: 1, patient_name: "甲" }},
    documents: [
      {{ id: 10, title: "甲-文书1", page_count: 2 }},
      {{ id: 11, title: "甲-文书2", page_count: 1 }},
    ],
    findings: [],
  }};
  h.state.selectedDocId = 10;
  h.state.pageIndex = 1;
  h.state.pageDetail = {{ document_id: 10, page_index: 1, text: "甲-文书1原文" }};

  // 点击甲-文书2（慢请求挂起）
  const slowSelectA = h.selectDocument(11, 1);

  // 立即切换到病例乙并加载完成
  h.state.caseId = 2;
  const loadB = h.loadCaseData(2);
  deferreds["/api/cases/2"][0].resolve({{
    case: {{ id: 2, patient_name: "乙" }},
    documents: [{{ id: 20, title: "乙-文书1", page_count: 1 }}],
    findings: [],
  }});
  await new Promise((r) => setImmediate(r));
  deferreds["/api/documents/20/pages/1"][0].resolve({{ document_id: 20, page_index: 1, text: "乙-文书1原文" }});
  await loadB;

  // 现在甲-文书2的旧请求终于返回
  deferreds["/api/documents/11/pages/1"][0].resolve({{ document_id: 11, page_index: 1, text: "甲-文书2原文" }});
  await slowSelectA;

  const afterCrossCase = {{
    caseId: h.state.caseId,
    selectedDocId: h.state.selectedDocId,
    pageText: h.state.pageDetail && h.state.pageDetail.text,
  }};

  // --- 场景 B：同一病例内快速切文书，旧请求后返回不得覆盖新文书 ---
  h.state.caseData.documents.push({{ id: 21, title: "乙-文书2", page_count: 1 }});
  h.state.caseData.documents.push({{ id: 22, title: "乙-文书3", page_count: 1 }});
  const slowDoc21 = h.selectDocument(21, 1);
  const fastDoc22 = h.selectDocument(22, 1);
  deferreds["/api/documents/22/pages/1"][0].resolve({{ document_id: 22, page_index: 1, text: "乙-文书3原文" }});
  await fastDoc22;
  deferreds["/api/documents/21/pages/1"][0].resolve({{ document_id: 21, page_index: 1, text: "乙-文书2原文" }});
  await slowDoc21;

  const afterSameCase = {{
    selectedDocId: h.state.selectedDocId,
    pageText: h.state.pageDetail && h.state.pageDetail.text,
  }};

  // --- 场景 C：双人签名指定责任人时不得调用 PATCH add_aliases 学习全局别名 ---
  h.state.rcNurses = [
    {{ id: 1, name: "张三", aliases: [] }},
    {{ id: 2, name: "李小四", aliases: [] }},
  ];
  h.state.rcPreview = {{
    groups: [
      {{
        signer: "张三李小四",
        unknown: false,
        roster_status: "ambiguous",
        roster_id: null,
        combined_signer: true,
        ocr_names: ["张三李小四"],
        candidates: [{{ id: 1, name: "张三" }}, {{ id: 2, name: "李小四" }}],
        findings: [{{ id: 901, case_id: 2, severity: "中" }}],
        sources: ["row"],
      }},
      {{
        signer: "张散",
        unknown: false,
        roster_status: "unmatched",
        roster_id: null,
        combined_signer: false,
        ocr_names: ["张散"],
        candidates: [],
        findings: [{{ id: 902, case_id: 2, severity: "中" }}],
        sources: ["row"],
      }},
    ],
  }};
  const reqCountBefore = requests.length;
  const combinedAssign = h.rcAssignGroupToNurse(0, 1, true);
  await new Promise((r) => setImmediate(r));
  deferreds["/api/rectification/assign"].shift().resolve({{
    ok: true,
    finding_ids: [901],
    nurses: [{{ id: 1, name: "张三", aliases: [] }}, {{ id: 2, name: "李小四", aliases: [] }}],
  }});
  await combinedAssign;
  const reqsForCombined = requests.slice(reqCountBefore);
  const patchForCombined = reqsForCombined.filter((r) => r.method === "PATCH");
  const combinedAddAliases = reqsForCombined[0] && reqsForCombined[0].body && reqsForCombined[0].body.add_aliases;

  // 显式选择记住写法后，普通单人错字分组仍会通过持久化接口学习别名
  const reqCountBeforeSingle = requests.length;
  const singleAssign = h.rcAssignGroupToNurse(1, 1, true);
  await new Promise((r) => setImmediate(r));
  deferreds["/api/rectification/assign"].shift().resolve({{
    ok: true,
    finding_ids: [902],
    nurses: [{{ id: 1, name: "张三", aliases: ["张散"] }}, {{ id: 2, name: "李小四", aliases: [] }}],
  }});
  await singleAssign;
  const reqsForSingle = requests.slice(reqCountBeforeSingle);
  const singleAddAliases = reqsForSingle[0] && reqsForSingle[0].body && reqsForSingle[0].body.add_aliases;

  // --- 场景 D：病例甲的未传 routeSeq 的 loadCaseData 刷新在切回工作台或切到病例乙期间返回，不得覆盖当前页 ---
  h.state.view = "case";
  h.state.caseId = 1;
  h.state.caseData = {{
    case: {{ id: 1, patient_name: "甲" }},
    documents: [{{ id: 10, title: "甲-文书1", page_count: 1 }}],
    findings: [],
  }};
  h.state.selectedDocId = 10;
  h.state.pageIndex = 1;
  h.state.pageDetail = {{ document_id: 10, page_index: 1, text: "甲-文书1原文" }};

  // 模拟保存患者信息后触发 loadCaseData(1)（不传 opts）
  const staleSaveRefresh1 = h.loadCaseData(1);
  // 刷新尚未返回时切回工作台（handleRoute 仍在等待 /api/overview）
  sandbox.location.hash = "#/cases";
  const routeToCases = h.handleRoute();
  // 旧的病例甲请求先返回：必须判为过期返回 false，不得改写状态
  deferreds["/api/cases/1"].shift().resolve({{
    case: {{ id: 1, patient_name: "甲-保存后" }},
    documents: [{{ id: 10, title: "甲-文书1", page_count: 1 }}],
    findings: [],
  }});
  const staleResultOnWorkbench = await staleSaveRefresh1;
  // 让工作台路由完成
  deferreds["/api/overview"].shift().resolve({{ cases: 2 }});
  await new Promise((r) => setImmediate(r));
  deferreds["/api/cases"].shift().resolve({{ cases: [] }});
  await routeToCases;
  const viewAfterWorkbench = h.state.view;

  // 再模拟从病例甲切到病例乙加载期间，病例甲旧刷新返回
  h.state.view = "case";
  h.state.caseId = 1;
  const staleSaveRefresh2 = h.loadCaseData(1);
  sandbox.location.hash = "#/case/2";
  const routeToCaseB = h.handleRoute();
  deferreds["/api/cases/1"].shift().resolve({{
    case: {{ id: 1, patient_name: "甲-串台" }},
    documents: [{{ id: 10, title: "甲-文书1", page_count: 1 }}],
    findings: [],
  }});
  const staleResultOnCaseB = await staleSaveRefresh2;
  deferreds["/api/overview"].shift().resolve({{ cases: 2 }});
  await new Promise((r) => setImmediate(r));
  deferreds["/api/cases/2"].pop().resolve({{
    case: {{ id: 2, patient_name: "乙" }},
    documents: [{{ id: 20, title: "乙-文书1", page_count: 1 }}],
    findings: [],
  }});
  await new Promise((r) => setImmediate(r));
  deferreds["/api/documents/20/pages/1"].pop().resolve({{ document_id: 20, page_index: 1, text: "乙-文书1原文" }});
  await routeToCaseB;
  const caseBAfterRace = {{
    caseId: h.state.caseId,
    patientName: h.state.caseData && h.state.caseData.case && h.state.caseData.case.patient_name,
    pageText: h.state.pageDetail && h.state.pageDetail.text,
  }};

  console.log(JSON.stringify({{
    afterCrossCase,
    afterSameCase,
    patchForCombinedCount: patchForCombined.length,
    combinedAddAliases,
    patchForSingleAliases: singleAddAliases,
    staleResultOnWorkbench,
    viewAfterWorkbench,
    staleResultOnCaseB,
    caseBAfterRace,
  }}));
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    res = _run_node_harness(script)
    assert res["afterCrossCase"] == {"caseId": 2, "selectedDocId": 20, "pageText": "乙-文书1原文"}
    assert res["afterSameCase"] == {"selectedDocId": 22, "pageText": "乙-文书3原文"}
    assert res["patchForCombinedCount"] == 0
    assert res["combinedAddAliases"] == []
    assert res["patchForSingleAliases"] == ["张散"]
    assert res["staleResultOnWorkbench"] is False
    assert res["viewAfterWorkbench"] == "cases"
    assert res["staleResultOnCaseB"] is False
    assert res["caseBAfterRace"] == {"caseId": 2, "patientName": "乙", "pageText": "乙-文书1原文"}

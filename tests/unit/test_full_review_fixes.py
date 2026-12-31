"""全流程审查修复回归测试：时间线日期继承、2字姓名模糊匹配、RAG分层配额、内置规范v3对齐、文书代码校验与前端统计一致性。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from chartproof_v8 import audit, kb_rag, rectification
from chartproof_v8.config import V8Paths
from chartproof_v8.server import V8App
from chartproof_v8.store import CATEGORY_DOC_TYPES, DOC_TYPE_CODES, V8Store, normalize_doc_types
from chartproof_v8.timeline import DocPacket, build_case_digest


APP_JS_PATH = Path(__file__).resolve().parents[2] / "src" / "chartproof_v8" / "static" / "app.js"


class _FakeReq:
    def __init__(self, body: dict | None = None):
        self._body = body or {}

    def read_json(self) -> dict:
        return dict(self._body)


def test_timeline_merged_datetime_column_inherits_same_day_date():
    """合并「日期时间」列中，同日后续行仅写 HH:MM 时必须继承前一行日期，不得丢弃复评记录。"""
    md_table = (
        "|日期时间|血压(mmHg)|疼痛评分|护理措施与观察|\n"
        "|---|---|---|---|\n"
        "|2026-01-01 08:00|155/98|6|予降压镇痛处理|\n"
        "|09:00|125/80|2|复评好转|\n"
        "|10:00|120/78|1|生命体征平稳|\n"
        "|1月2日 07:30|118/76|0|晨间巡视|\n"
        "|08:30|116/74|0|复测正常|\n"
    )
    digest = build_case_digest(
        [DocPacket(doc_code="BZ", title="危重护理记录单", pages=[(1, md_table)])],
        admission_date="2026-01-01",
    )
    lines = "\n".join(digest.timeline_lines)
    for ts in (
        "2026-01-01 08:00",
        "2026-01-01 09:00",
        "2026-01-01 10:00",
        "2026-01-02 07:30",
        "2026-01-02 08:30",
    ):
        assert ts in lines, f"missing {ts} in:\n{lines}"
    assert "复评好转" in lines and "复测正常" in lines


def test_rectification_two_char_fuzzy_match_requires_manual_confirmation():
    """2 字中文姓名编辑距离=1（50% 不同）不得自动模糊归人，必须降级为 ambiguous；3 字姓名仍允许唯一模糊匹配。"""
    nurses = [
        {"id": 1, "name": "张敏", "aliases": []},
        {"id": 2, "name": "王芳", "aliases": []},
        {"id": 3, "name": "宋铜铜", "aliases": []},
    ]
    for ocr_name in ("李敏", "张伟", "刘敏"):
        res = rectification.match_signer_to_roster(ocr_name, nurses)
        assert res["status"] == rectification.MATCH_AMBIGUOUS, ocr_name
        assert res["nurse_id"] is None
        assert [c["name"] for c in res["candidates"]] == ["张敏"]
        assert "短姓名" in res["match_note"]

    # 3 字姓名仅 1 字之差且候选唯一，仍可自动模糊匹配
    res3 = rectification.match_signer_to_roster("守铜铜", nurses)
    assert res3["status"] == rectification.MATCH_FUZZY
    assert res3["nurse_id"] == 3 and res3["signer"] == "宋铜铜"


def test_kb_rag_indexes_title_supports_custom_tags_and_caps_tag_bonus():
    """标题(source_name)进入 FTS/分词索引、自定义标签触发加分，且多标签加分封顶不压过精准条款。"""
    svc = kb_rag.KbRagService()
    try:
        svc.upsert_chunks(
            [
                kb_rag.KbChunk(
                    chunk_id="C-TITLE",
                    source_name="分娩镇痛后三十分钟复评规范",
                    category="专科经验",
                    doc_types=["*"],
                    text="应按科室流程落实复评。",
                    tags=["分娩镇痛"],
                ),
                kb_rag.KbChunk(
                    chunk_id="C-MULTI",
                    source_name="多标签泛化条款",
                    category="电子体温单",
                    doc_types=["TW"],
                    text="常规发热疼痛血压胎心宫缩记录要求。",
                    tags=["发热", "疼痛评估", "血压异常", "胎心异常", "宫缩", "分娩"],
                ),
            ]
        )
        # 关键词仅出现在标题中也能被检索命中
        title_hits = svc.retrieve(query_text="三十分钟复评规范", doc_types=["*"], top_k=2)
        assert title_hits and title_hits[0].chunk_id == "C-TITLE"

        # 自定义标签“分娩镇痛”与多标签打分封顶验证
        scored = dict((c.chunk_id, (sc, sig)) for sc, c, sig in svc.retrieve_scored(
            query_text="孕妇行分娩镇痛，伴有发热、疼痛、血压升高、胎心异常、宫缩、分娩",
            doc_types=["*"],
        ))
        assert scored["C-TITLE"][1] is True
        # C-MULTI 命中 6 个内置标签，若无上限标签分将高达 21.0；封顶后标签分最多 7.0
        assert scored["C-MULTI"][0] < 16.0
    finally:
        svc.close()


def test_retrieve_kb_quotas_prevent_doc_type_and_custom_kb_starvation(tmp_path):
    """12 类文书全量审核时，按文书保底配额与自定义知识保底配额避免文书与反馈知识被饿死。"""
    store = V8Store(V8Paths(data_dir=tmp_path / "v8data"))
    try:
        custom = store.knowledge.save(
            None,
            meta={
                "title": "分娩镇痛后30分钟必须复评疼痛评分",
                "category": "专科经验",
                "doc_types": ["*"],
                "tags": ["分娩镇痛"],
                "enabled": True,
            },
            body="实施分娩镇痛后 30 分钟内必须复评疼痛评分并记录效果。",
        )
        all_codes = sorted(DOC_TYPE_CODES)
        query = (
            "发热 疼痛 分娩镇痛 血压异常 胎心异常 宫缩 产后出血 血糖 缩宫素 "
            "医嘱执行时间 护理记录格式 病情观察 出生体重 分娩安全核查 体温单 危重护理"
        )
        hits = audit.retrieve_kb(store, query, all_codes, kb_rag.detect_event_tags(query), top_k=18)
        hit_ids = {c.chunk_id for c in hits}
        assert custom["id"] in hit_ids, "自定义/反馈知识条目被内置多标签条款饿死"

        # 全部 12 类文书均有对应启用条款被召回
        covered_codes = {code for c in hits for code in (c.doc_types or []) if code != "*"}
        missing = set(all_codes) - covered_codes
        assert not missing, f"存在召回为 0 的文书类型：{missing}"
    finally:
        store.close()


def test_category_doc_types_unified_and_v3_preset_migration_preserves_user_edits(tmp_path):
    """分类-文书映射单一真源，v3 预置规范消除与技能冲突并安全迁移旧数据目录。"""
    assert set(CATEGORY_DOC_TYPES) == set(kb_rag.CATEGORY_TO_DOC_TYPES)
    for cat, codes in kb_rag.CATEGORY_TO_DOC_TYPES.items():
        assert CATEGORY_DOC_TYPES[cat] == ",".join(codes)

    paths = V8Paths(data_dir=tmp_path / "v8data")
    store = V8Store(paths)
    try:
        # 校验默认禁用 7 条与纯文本技能冲突的条款
        for sid in ("QS-05", "QS-06", "QS-28", "QS-29", "QS-32", "QS-57", "QS-59"):
            assert store.knowledge.get(sid)["enabled"] is False, sid
        # 校验 HL/YZ 补齐的默认启用条款
        for sid in ("QS-30", "QS-36", "QS-37", "QS-43"):
            assert store.knowledge.get(sid)["enabled"] is True, sid
        # 校验文本瑕疵修复与 FM Apgar 冲突消除
        assert "☆" in store.knowledge.get("QS-22")["body"]
        assert "治疗方式" in store.knowledge.get("QS-27")["body"] and "治疔" not in store.knowledge.get("QS-27")["body"]
        assert "显示示" not in store.knowledge.get("QS-77")["body"]
        assert "Apgar" not in store.knowledge.get("QS-98")["body"].split("来源")[0]
        assert "Apgar" not in store.knowledge.get("QS-99")["body"].split("来源")[0]

        # 模拟旧目录升级：还原 QS-27 为旧错别字、QS-05 为旧启用状态、QS-22 改为用户自定义内容，删掉 v3 标记后重开
        store.knowledge.save("QS-27", body=store.knowledge.get("QS-27")["body"].replace("治疗方式", "治疔方式"))
        store.knowledge.save("QS-05", meta={"enabled": True})
        store.knowledge.save("QS-22", body="## 评价标准\n用户自行定制的体温单大便规则")
        marker = paths.config_dir / "knowledge_presets_v3.migrated"
        if marker.exists():
            marker.unlink()
    finally:
        store.close()

    reopened = V8Store(paths)
    try:
        assert "治疗方式" in reopened.knowledge.get("QS-27")["body"]
        assert reopened.knowledge.get("QS-05")["enabled"] is False
        assert "用户自行定制的体温单大便规则" in reopened.knowledge.get("QS-22")["body"]
    finally:
        reopened.close()


def test_doc_types_normalization_and_api_validation(tmp_path):
    """文书代码规范化支持中文别名，非法代码在 strict 模式及 /api/kb、/api/skills 接口被拦截。"""
    assert normalize_doc_types("体温单, 危重单", strict=True) == ["TW", "BZ"]
    assert normalize_doc_types(["通用"], strict=True) == ["*"]
    with pytest.raises(ValueError, match="不支持的文书类型代码"):
        normalize_doc_types(["不存在的文书"], strict=True)

    app = V8App(V8Paths(data_dir=tmp_path / "v8data"))
    try:
        code, raw, _, _ = app.handle(
            "POST",
            "/api/kb",
            {},
            _FakeReq({"title": "规范化测试", "doc_types": ["体温单", "bz"], "body": "正文"}),
        )
        assert code == 200
        kb_entry = json.loads(raw)["entry"]
        assert kb_entry["doc_types"] == ["TW", "BZ"]

        code, raw, _, _ = app.handle(
            "POST",
            "/api/kb",
            {},
            _FakeReq({"title": "非法代码测试", "doc_types": ["BAD_CODE"], "body": "正文"}),
        )
        assert code == 400 and "不支持的文书类型代码" in json.loads(raw)["error"]

        code, raw, _, _ = app.handle(
            "PUT",
            f"/api/kb/{kb_entry['id']}",
            {},
            _FakeReq({"doc_types": ["UNKNOWN_DOC"]}),
        )
        assert code == 400

        code, raw, _, _ = app.handle(
            "POST",
            "/api/skills",
            {},
            _FakeReq({"name": "非法技能", "doc_types": ["BAD_SKILL_DOC"], "body": "正文"}),
        )
        assert code == 400

        code, raw, _, _ = app.handle(
            "PUT",
            "/api/skills/skill-BZ",
            {},
            _FakeReq({"doc_types": ["NOT_A_CODE"]}),
        )
        assert code == 400
    finally:
        app.close()


def test_frontend_doc_findings_matches_doc_filter_for_cross_doc_items():
    """病例详情页左侧文书统计数 docFindings(docId) 必须与右侧 matchesDocFilter(f, docId) 口径完全一致。"""
    js_path = json.dumps(str(APP_JS_PATH))
    script = f"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync({js_path}, "utf8");
const marker = "handleRoute();";
const idx = src.lastIndexOf(marker);
if (idx < 0) throw new Error("marker not found");
const instrumented = src.slice(0, idx)
  + "window.__testHooks = {{ state, docFindings, matchesDocFilter }};"
  + src.slice(idx + marker.length);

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
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  clearInterval() {{}},
  URLSearchParams,
  localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }},
  location: {{ hash: "#/cases", pathname: "/" }},
  history: {{ replaceState() {{}} }},
  document: {{
    body: elStub(),
    getElementById() {{ return elStub(); }},
    querySelector() {{ return elStub(); }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    createElement() {{ return elStub(); }},
    documentElement: {{ scrollTop: 0 }},
  }},
  window: {{}},
  fetch: () => Promise.resolve({{ ok: true, status: 200, headers: {{ get: () => "application/json" }}, json: async () => ({{}}), text: async () => "{{}}" }}),
}};
sandbox.window = sandbox;
sandbox.window.addEventListener = () => {{}};
sandbox.window.scrollTo = () => {{}};
vm.runInNewContext(instrumented, sandbox);

const h = sandbox.window.__testHooks;
h.state.caseData = {{
  findings: [
    {{ id: 1, document_id: 10, category: "记录规范", title: "单文书问题" }},
    {{ id: 2, document_id: 10, category: "跨文书矛盾", title: "带document_id的跨文书问题" }},
    {{ id: 3, document_id: null, category: "跨文书矛盾", title: "无document_id的跨文书问题" }},
  ],
}};
const doc10 = h.docFindings(10).map((f) => f.id);
const filtered10 = h.state.caseData.findings.filter((f) => h.matchesDocFilter(f, 10)).map((f) => f.id);
const filteredCross = h.state.caseData.findings.filter((f) => h.matchesDocFilter(f, "cross")).map((f) => f.id);
console.log(JSON.stringify({{ doc10, filtered10, filteredCross }}));
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    res = json.loads(proc.stdout.strip())
    assert res["doc10"] == [1]
    assert res["filtered10"] == [1]
    assert res["filteredCross"] == [2, 3]

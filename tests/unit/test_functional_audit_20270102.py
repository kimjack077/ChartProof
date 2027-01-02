"""2027-01-02 功能审查修复回归：日期折行、体温单/核查单还原与程序核对、重审沿用、旧版替换等。全部使用合成数据。"""

import json
import re
from datetime import date
from types import SimpleNamespace

import pytest

from chartproof_v8 import audit, pdf, precheck, rectification, timeline
from chartproof_v8.config import V8Paths
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.evidence import normalize_quote
from chartproof_v8.store import V8Store
from chartproof_v8.tempsheet import extract_temperature_sheet

REFS = {"QS-02", "QS-22", "QS-103", "skill-TW", "skill-HC"}


class FakeLlm:
    def __init__(self, answer=None):
        self.answer = answer or {"findings": []}
        self.prompts = []
        self.settings = {"mask": True, "shift_dates": True, "max_tokens": 4096}

    def complete(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        return {"text": json.dumps(self.answer, ensure_ascii=False), "model": "fake", "usage": {}, "call_id": None}


@pytest.fixture
def env(tmp_path):
    paths = V8Paths(data_dir=tmp_path / "v8")
    store = V8Store(paths)
    yield paths, store
    store.close()


def add_doc(store, case_id, title, code, *texts):
    return store.add_document(
        case_id, title=title, doc_type=code, original_name=f"{title}.pdf", stored_path=f"originals/{title}-{len(texts)}.pdf",
        page_count=len(texts), parse_note=audit.MARKDOWN_FORMAT_MARK,
        pages=[{"page_index": i, "text": t, "blocks": [], "pipeline": "text_pdf"} for i, t in enumerate(texts, start=1)],
    )


def item(title, evidence, reason, doc="待产记录", **extra):
    return {"severity": "中", "category": "记录缺失", "title": title, "document_title": doc, "page": 1,
            "evidence": evidence, "reason": reason, "suggestion": "核对", **extra}


# ------------------------------------------------------------------ 1. 日期折行

def test_wrapped_date_cell_keeps_real_month():
    assert pdf.join_wrapped_date("2026.1 2.23") == "2026.12.23"
    assert pdf.join_wrapped_date("2026-12-20 13:04") == "2026-12-20 13:04"
    assert pdf.join_wrapped_date("2026.1 9.99") == "2026.1 9.99"


def test_timeline_reads_wrapped_dates_from_already_stored_markdown():
    page = "|日期|时间|体温℃|备注|\n|---|---|---|---|\n|2026.1 2.23|08:51|36.3|下病重|\n| |12:00|36.2|继续观察|"
    records = timeline._page_records(page, 2026)
    assert [ts for ts, _ in records] == ["2026-12-23 08:51", "2026-12-23 12:00"]


def test_old_documents_are_reparsed_once_with_blocks(env, monkeypatch):
    paths, store = env
    case = store.create_case({"patient_name": "旧版"})
    doc_id = add_doc(store, case["id"], "核查", "HC", "旧文本")
    store.update_document_pages_and_note(doc_id, [(1, "旧文本")], "共 1 页，解析增强版v3，类别识别依据：正文标题")
    source = paths.data_dir / store.get_document(doc_id)["stored_path"]
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"%PDF-")
    line = pdf.TextLine("√ 是", [0.1, 0.1, 0.2, 0.12])
    monkeypatch.setattr(pdf, "inspect_pdf", lambda _p: SimpleNamespace(ok=True, pages=[]))
    monkeypatch.setattr(pdf, "extract_text", lambda _p, _i: [[line]])
    monkeypatch.setattr(pdf, "pages_to_markdown", lambda _p, _t: (["√ 是 □ 否"], 0))
    assert audit._document_pages_for_audit(paths, store, {"id": doc_id}) == [(1, "√ 是 □ 否")]
    assert store.get_page(doc_id, 1)["blocks"][0]["text"] == "√ 是"
    note = store.get_document(doc_id)["parse_note"]
    assert audit.MARKDOWN_FORMAT_MARK in note and "v3" not in note


# ------------------------------------------------------------------ 2. 体温单

def _sheet_page(days, *, start="2026.12.20", admission="2026-12-20", stays=None):
    """按真实体温单的几何结构合成一页：days 为每日 {temp: {slot: 值}, pulse, pain, bp, stool, weight, height, event}。"""
    left, width, top, degree = 117.0, 63.0, 112.0, 46.25
    chars = []

    def put(text, x, y, size=8.0):
        for ch in text:
            chars.append({"text": ch, "x0": x, "x1": x + size * 0.5, "top": y - size / 2, "bottom": y + size / 2, "size": size})
            x += size * 0.5

    put("体温记录单", 250, 20)
    put(f"姓名 测试甲 入院日期{admission}", 60, 40)
    put("日期", 70, 62)
    first = date(*map(int, start.split(".")))
    for i in range(7):
        put(start if i == 0 else str(first.day + i), left + i * width + 15, 62)
    rows = {"呼吸(次/分)": 491, "大便(次/日)": 510, "尿量(ml)": 530, "总量(ml)": 650, "入量(ml)": 670,
            "血压(mmHg)": 684, "体重(Kg)": 698, "身高(cm)": 712, "手术后天数": 726, "住院天数": 740}
    for label, y in rows.items():
        put(label, 50, y)
    base = top + 8 * degree
    slot = width / 6
    for i in range(7):
        x0 = left + i * width
        put(str((stays or range(1, 8))[i]), x0 + 28, 740)
        day = days[i] if i < len(days) else {}
        for mark, key, scale in (("✘", "temp", lambda v: (v - 34) * degree), ("●", "pulse", lambda v: (v - 20) / 20 * degree)):
            for s, v in day.get(key, {}).items():
                cy = base - scale(v) + 8 * (0.34 if mark == "✘" else 0.05)
                for _ in range(3):  # HIS 会把同一符号重复描画多次
                    chars.append({"text": mark, "x0": x0 + (s + 0.5) * slot - 4, "x1": x0 + (s + 0.5) * slot + 4, "top": cy - 4, "bottom": cy + 4, "size": 8.0})
        for s, v in day.get("pain", {}).items():
            cy = base - v / 10 * degree + 2
            chars.append({"text": "▲", "x0": x0 + (s + 0.5) * slot - 4, "x1": x0 + (s + 0.5) * slot + 4, "top": cy - 4, "bottom": cy + 4, "size": 8.0})
        for s, v in day.get("resp", {}).items():
            put(str(v), x0 + s * slot + 1, 491)
        for key, y in (("stool", 510), ("bp", 684), ("weight", 698), ("height", 712), ("postop", 726)):
            if key in day:
                put(str(day[key]), x0 + 15, y)
        for n, ch in enumerate(day.get("event", "")):
            put(ch, x0 + 3.2 * slot, 125 + n * 9)
    lines = [{"x0": left + i * width, "x1": left + i * width, "top": 50, "bottom": 750, "width": 0, "height": 700} for i in range(8)]
    lines += [{"x0": 46, "x1": left + 7 * width, "top": top + i * degree, "bottom": top + i * degree, "width": 512, "height": 0} for i in range(9)]
    return SimpleNamespace(chars=chars, lines=lines, rects=[], images=[], width=590, height=780)


FULL_DAY = {"temp": {3: 36.5}, "pulse": {3: 88}, "resp": {3: 20}, "pain": {3: 0}, "bp": "120/80", "stool": "1", "weight": "65", "height": "160"}


def test_temperature_sheet_is_decoded_to_one_row_per_day():
    page = _sheet_page([
        {**FULL_DAY, "event": "入院八点"},
        {"temp": {1: 38.2, 2: 37.4}, "pulse": {1: 104}, "pain": {1: 0, 4: 4}, "stool": "0"},
        {"bp": "110/70"},
    ])
    md = extract_temperature_sheet(page).to_markdown()
    rows = [ln for ln in md.splitlines() if ln.startswith("|2026")]
    assert len(rows) == 3  # 尚未到来的日期不输出，避免当成漏记
    assert "|2026-12-20|1|15时36.5|15时88|15时20|15时0|120/80|1|" in rows[0] and "入院八点" in rows[0]
    assert "7时38.2 11时37.4" in rows[1] and "7时104" in rows[1] and "7时0 19时4" in rows[1]
    assert rows[2].startswith("|2026-12-22|3| | |") and "110/70" in rows[2]


def test_temperature_sheet_falls_back_when_layout_unknown():
    page = _sheet_page([FULL_DAY])
    page.lines = []
    assert extract_temperature_sheet(page) is None
    assert extract_temperature_sheet(SimpleNamespace(chars=[], lines=[], rects=[], images=[], width=590, height=780)) is None


def _tw(days, **kw):
    text = extract_temperature_sheet(_sheet_page(days, **kw)).to_markdown()
    return precheck.check_temperature_sheet({"id": 1, "title": "体温单"}, [(1, text)], REFS)


def test_temperature_checks_find_missing_items_but_tolerate_last_day():
    ok_last = {"bp": "118/76"}
    assert _tw([FULL_DAY, {"temp": {1: 36.4}, "stool": "1"}, ok_last]) == []
    found = _tw([
        {k: v for k, v in FULL_DAY.items() if k not in ("weight", "stool")},
        {"temp": {1: 36.4}},
        {"temp": {1: 36.4}, "stool": "1", "event": "手术", "postop": "0", "pain": {1: 0}},
        ok_last,
    ])
    titles = [f["title"] for f in found]
    assert titles == [
        "入院当日（2026-12-20）体温单缺大便、体重记录",
        "手术当日（2026-12-22）体温单缺体重记录",
        "体温单大便漏记（2026-12-21）",
    ]
    assert all(f["evidence"].startswith("|2026-12-") and f["rule_ref"] for f in found)


def test_temperature_checks_report_blank_vitals_on_export_day_as_low():
    found = _tw([{"pain": {2: 0}, "weight": "60.5"}], start="2026.12.25", admission="2026-12-18", stays=range(8, 15))
    assert [(f["severity"], f["title"]) for f in found] == [("低", "体温单最后一日（2026-12-25）体温、脉搏、呼吸、血压均为空")]


# ------------------------------------------------------------------ 3. 核查单

def _checkbox_page(mark):
    rects, chars, images = [], [], []
    for i in range(10):
        y = 100 + i * 20
        for x, label, on in ((100, "是", i % 2 == 0), (150, "否", i % 2 == 1)):
            rects.append({"x0": x, "x1": x + 11.3, "top": y, "bottom": y + 11.3})
            chars.append({"text": label, "x0": x + 14, "x1": x + 23, "top": y + 1, "bottom": y + 10, "size": 9.0})
            if on and mark == "text":
                chars.append({"text": "√", "x0": x - 2, "x1": x + 14, "top": y - 4, "bottom": y + 12, "size": 16.0})
            elif on:
                images.append({"x0": x + 2, "x1": x + 9.9, "top": y + 1, "bottom": y + 10.4})
    return SimpleNamespace(chars=chars, rects=rects, images=images, width=595, height=842)


@pytest.mark.parametrize("mark", ["text", "image"])
def test_checkboxes_are_restored_for_both_export_formats(mark):
    page = _checkbox_page(mark)
    lines = [ln.text.replace(" ", "") for ln in pdf.lines_from_chars(pdf.page_chars(page), (0, 0, 595, 842))]
    joined = "".join(lines)
    assert joined == ("√是□否" + "□是√否") * 5


def test_checkboxes_untouched_when_no_mark_is_recognised():
    page = _checkbox_page("text")
    page.chars = [c for c in page.chars if c["text"] != "√"]
    assert pdf.page_chars(page) == page.chars


def _hc(a, b, c="1.转儿科 □是 √否 2.开始母乳喂养 √是 □否 3.特殊交接 □是 √否"):
    text = f"√单胎 □多胎 □初产妇 √经产妇\n\n|确定临产|准备接产|分娩后2小时|\n|---|---|---|\n|{a}|{b}|{c}|"
    return precheck.check_safety_checklist({"id": 1, "title": "核查表"}, [(1, text)], REFS)


STAGE_A = "一.病史信息 1.急产史： □是 √否 2.产后出血史： □是 √否 二.孕妇治疗 1.是否已使用糖皮质激素： □是 □否 √不需使用"


def test_checklist_clean_form_has_no_findings():
    assert _hc(STAGE_A, "1.开放静脉 √是 □否 四.分娩结束，清点物品无误 √是 □否 分娩前纱布 8 块 术中增加纱布 2 块 分娩后纱布 10 块") == []


def test_checklist_reports_wrong_count_missing_and_conflicting_ticks():
    found = _hc(
        STAGE_A.replace("2.产后出血史： □是 √否", "2.产后出血史： □是 □否"),
        "1.开放静脉 √是 √否 四.分娩结束，清点物品无误 □是 √否 分娩前纱布 8 块 术中增加纱布 0 块 分娩后纱布 8 块",
    )
    by_title = {f["title"]: f for f in found}
    assert set(by_title) == {"安全核查表漏勾：产后出血史", "安全核查表同时勾选是和否：开放静脉", "安全核查表“清点物品无误”勾选为“否”"}
    assert by_title["安全核查表“清点物品无误”勾选为“否”"]["severity"] == "高"
    assert "疑似误勾" in by_title["安全核查表“清点物品无误”勾选为“否”"]["reason"]


def test_checklist_reports_gauze_mismatch_and_blank_stage():
    found = _hc(STAGE_A, "四.分娩结束，清点物品无误 √是 □否 分娩前纱布 8 块 术中增加纱布 0 块 分娩后纱布 7 块",
                "1.转儿科 □是 □否 2.开始母乳喂养 □是 □否 3.特殊交接 □是 □否")
    assert [f["title"] for f in found] == ["安全核查表纱布数量与“清点无误”矛盾", "安全核查表“分娩后2小时”阶段整列未勾选"]


def test_prechecks_join_audit_result_and_follow_skill_switch(env):
    paths, store = env
    case = store.create_case({"patient_name": "核查甲", "inpatient_no": "H100", "admission_date": "2026-12-20"})
    add_doc(store, case["id"], "安全核查", "HC", "|准备接产|\n|---|\n|1.开放静脉 √是 □否 2.清点物品无误 □是 √否|")
    text = "|阶段|准备接产|\n|---|---|\n|核查|1.开放静脉 √是 □否 2.清点物品无误 □是 √否|"
    store.update_document_pages_and_note(store.list_documents(case["id"])[0]["id"], [(1, text)], audit.MARKDOWN_FORMAT_MARK)
    fake = FakeLlm()
    first = audit.run_audit(paths, store, fake, case["id"])
    assert first["program_findings_count"] == 1 and first["findings_count"] == 1
    assert "程序已核对出的问题" in fake.prompts[0] and "“√”表示紧随其后的选项已勾选" in fake.prompts[0]
    fid = first["findings"][0]["id"]
    store.update_finding_status(fid, "dismissed")
    again = audit.run_audit(paths, store, fake, case["id"])
    assert again["suppressed_findings_count"] == 1 and again["new_findings_count"] == 0
    store.skills.save("skill-HC", meta={"enabled": False})
    assert audit.run_audit(paths, store, fake, case["id"])["program_findings_count"] == 0


# ------------------------------------------------------------------ 4. 重审沿用上次结论

ROW = "2026-12-20 19:30 胎心110 心慌"


def _reworded_case(store, status):
    case = store.create_case({"patient_name": "重审"})
    doc = add_doc(store, case["id"], "待产记录", "DC", ROW)
    base = {**item("心慌处理后无复评记录", ROW, "19:30 心慌后仅写继续观察，未见症状缓解复评"), "document_id": doc}
    run = store.create_audit_run(case["id"])
    store.merge_findings(case["id"], run, [base])
    old = store.list_findings(case["id"])[0]["id"]
    store.update_finding_status(old, status)
    variant = {**base, "title": "心慌处理后缺少复评", "reason": "处理后未记录心慌是否缓解，也没有复评"}
    return case["id"], doc, old, base, variant


@pytest.mark.parametrize("status", ["dismissed", "accepted"])
def test_reworded_issue_is_paired_then_adopted_and_remembered(env, status):
    _paths, store = env
    cid, _doc, old, _base, variant = _reworded_case(store, status)
    merged = store.merge_findings(cid, store.create_audit_run(cid), [variant])
    new = next(f for f in merged["findings"] if f["status"] == "pending")
    assert merged["added"] == 1 and new["similar_finding_id"] == old  # 只提示，不自动吞掉
    result = store.adopt_prior_decisions(cid, [new["id"]])
    assert result["adopted"] == [{"finding_id": new["id"], "prior_id": old, "status": status}]
    assert [(f["id"], f["status"]) for f in result["findings"]] == [(old, status)]
    run = store.create_audit_run(cid)
    again = store.merge_findings(cid, run, [variant])
    assert again["added"] == 0 and len(again["findings"]) == 1
    kept = store.get_finding(old)
    assert kept["title"] == "心慌处理后无复评记录"  # 保留人工结论原文
    if status == "accepted":
        assert kept["run_id"] == run


def test_unrelated_or_other_document_issue_is_not_paired(env):
    _paths, store = env
    cid, _doc, _old, base, variant = _reworded_case(store, "dismissed")
    other = add_doc(store, cid, "产程记录", "CC", ROW)
    store.merge_findings(cid, store.create_audit_run(cid), [
        {**variant, "document_id": other},
        {**base, "title": "胎心单位书写不规范", "reason": "单位应为次/分"},
        {**variant, "evidence": "2026-12-21 08:00 胎心140"},
    ])
    assert all(f["similar_finding_id"] is None for f in store.list_findings(cid) if f["status"] == "pending")
    with pytest.raises(ValueError, match="没有可沿用"):
        store.adopt_prior_decisions(cid, [next(f["id"] for f in store.list_findings(cid) if f["status"] == "pending")])


# ------------------------------------------------------------------ 5/11. 空白病例、旧版替换

def _prep(monkeypatch, identity):
    def fake(paths, filename, data):
        temp = paths.working_dir / "uploads" / f"{abs(hash((filename, data)))}.pdf"
        temp.parent.mkdir(parents=True, exist_ok=True)
        temp.write_bytes(data)
        parsed = {"title": filename[:-4], "doc_type": "DC", "page_count": 1, "parse_note": "", "doc_type_warning": "",
                  "pages": [{"page_index": 1, "text": "x", "blocks": []}]}
        return {"filename": filename, "original_name": filename, "safe": filename, "temp_path": temp, "parsed": parsed, "identity": identity,
                "has_identity": bool(identity), "weak_identity": not identity.get("inpatient_no"), "file_hash": filename + data.decode()}
    monkeypatch.setattr(audit, "_prepare_pdf_upload", fake)


@pytest.mark.parametrize("batch", [True, False])
def test_upload_into_blank_case_fills_identity_instead_of_new_case(env, monkeypatch, batch):
    paths, store = env
    _prep(monkeypatch, {"patient_name": "测试乙", "inpatient_no": "1009000"})
    blank = store.create_case({})
    if batch:
        result = audit.auto_import_pdf_batch(paths, store, [("a.pdf", b"1"), ("b.pdf", b"2")], fallback_case_id=blank["id"])
        assert len(result["documents"]) == 2 and not result["reassigned"]
    else:
        assert audit.auto_import_pdf(paths, store, "a.pdf", b"1", fallback_case_id=blank["id"])["reassigned"] is False
    cases = store.list_cases()
    assert [(c["id"], c["patient_name"], c["inpatient_no"]) for c in cases] == [(blank["id"], "测试乙", "1009000")]


def test_upload_into_blank_case_still_goes_to_existing_patient(env, monkeypatch):
    paths, store = env
    _prep(monkeypatch, {"patient_name": "测试乙", "inpatient_no": "1009000"})
    known = store.create_case({"patient_name": "测试乙", "inpatient_no": "1009000"})
    blank = store.create_case({})
    result = audit.auto_import_pdf_batch(paths, store, [("a.pdf", b"1")], fallback_case_id=blank["id"])
    assert result["reassigned"][0]["case"]["id"] == known["id"]


def test_superseding_keeps_human_decisions_and_hides_old_version(env):
    paths, store = env
    case = store.create_case({"patient_name": "更正"})
    old = add_doc(store, case["id"], "待产记录", "DC", "旧", "旧2")
    other = add_doc(store, case["id"], "产程记录", "CC", "x")
    f = {**item("漏记", "旧", "缺"), "document_id": old, "page": 2}
    cross = {**item("矛盾", "旧", "不一致"), "category": "跨文书矛盾", "document_id": None,
             "related_docs": [{"document_id": old, "title": "待产记录", "page": 1}, {"document_id": other, "title": "产程记录", "page": 1}]}
    store.merge_findings(case["id"], store.create_audit_run(case["id"]), [f, cross, {**f, "title": "待定"}])
    for row in store.list_findings(case["id"]):
        if row["title"] != "待定":
            store.update_finding_status(row["id"], "accepted")
    new = add_doc(store, case["id"], "待产记录", "DC", "新")
    result = store.supersede_document(new, old)
    assert (result["kept_findings"], result["removed_findings"]) == (2, 1)
    assert [d["id"] for d in store.list_documents(case["id"])] == [other, new]
    assert [d["id"] for d in store.list_superseded_documents(case["id"])] == [old]
    rows = {r["title"]: r for r in store.list_findings(case["id"])}
    assert rows["漏记"]["document_id"] == new and rows["漏记"]["page_index"] == 1
    assert {d["document_id"] for d in rows["矛盾"]["related_docs"]} == {new, other}
    with pytest.raises(ValueError, match="已被新版替换"):
        audit.run_audit(paths, store, FakeLlm(), case["id"], document_id=old)
    with pytest.raises(ValueError):
        store.supersede_document(new, old)
    store.delete_document(new)
    assert store.get_document(old) is None


# ------------------------------------------------------------------ 6/9. 日期文字与 D0 说明

def test_restore_handles_bare_day_codes_and_glued_time():
    session = Deidentifier().create_session(admission_date="2026-12-01")
    assert session.mask("2026-12-25 08:33，2026.12.0313:04") == "【D24】 08:33，【D2】13:04"
    assert session.restore_prose("D24 08:33 多次减速，【D2】13:04 泵入") == "2026-12-25 08:33 多次减速，2026.12.03 13:04 泵入"
    for text in ("维生素D3 缺乏", "碳酸钙D3片", "口服D2片", "D7 未出现过", "D24%"):
        assert session.restore_prose(text) == text
    assert normalize_quote("2026-12-0313:04 给予") == normalize_quote("2026.12.03 13:04 给予")


def test_day_zero_is_not_called_admission_when_unknown(env):
    paths, store = env
    case = store.create_case({"patient_name": "无入院日"})
    add_doc(store, case["id"], "分娩记录", "FM", "2026-12-20 20:28 胎儿娩出，评估胎盘情况及出血量")
    add_doc(store, case["id"], "催产记录", "CY", "2026-12-18 09:43 静滴缩宫素，胎心155次/分")
    fake = FakeLlm()
    audit.run_audit(paths, store, fake, case["id"])
    prompt = fake.prompts[0]
    assert "不代表入院日" in prompt and "【D0】为入院当日" not in prompt
    assert "【D0】 09:43" in prompt and "【D2】 20:28" in prompt and "【D-" not in prompt


def test_existing_findings_with_day_codes_are_repaired_once(env):
    paths, store = env
    case = store.create_case({"patient_name": "历史", "admission_date": "2026-12-01"})
    doc = add_doc(store, case["id"], "待产记录", "DC", "x")
    store.merge_findings(case["id"], store.create_audit_run(case["id"]), [
        {**item("D24胎心减速无复评", "2026-12-2508:33 胎心", "2026-12-2508:33 后无复评"), "document_id": doc},
    ])
    store.conn.execute("PRAGMA user_version = 1")
    store.conn.commit()
    store.close()
    reopened = V8Store(paths)
    try:
        row = reopened.list_findings(case["id"])[0]
        assert row["title"] == "2026-12-25胎心减速无复评"
        assert row["evidence"] == "2026-12-25 08:33 胎心" and row["reason"].startswith("2026-12-25 08:33")
        assert reopened._migrate_finding_date_text() == 0
    finally:
        reopened.close()


# ------------------------------------------------------------------ 7/8/12. 规则送审与误报

def test_every_enabled_applicable_rule_is_sent(env):
    paths, store = env
    for i in range(20):
        store.knowledge.save(None, meta={"title": f"科室规则{i}", "category": "专科经验", "doc_types": ["BZ"]}, body=f"危重单科室规则第{i}条")
    store.knowledge.save(None, meta={"title": "停用", "category": "专科经验", "doc_types": ["BZ"], "enabled": False}, body="停用条款")
    case = store.create_case({"patient_name": "规则"})
    add_doc(store, case["id"], "危重单", "BZ", "2026-12-20 08:00 接班评估，生命体征平稳")
    result = audit.run_audit(paths, store, FakeLlm(), case["id"])
    expected = {e["id"] for e in store.knowledge.list(enabled_only=True) if {"*", "BZ"} & set(e["doc_types"])}
    assert set(result["kb_ids"]) == expected and len(expected) >= 23 and result["kb_omitted"] == []


def test_rules_over_budget_are_reported_not_silently_dropped(env, monkeypatch):
    paths, store = env
    monkeypatch.setattr(audit, "KB_PROMPT_CHAR_BUDGET", 300)
    case = store.create_case({"patient_name": "规则"})
    add_doc(store, case["id"], "危重单", "BZ", "2026-12-20 08:00 接班评估")
    result = audit.run_audit(paths, store, FakeLlm(), case["id"])
    assert result["kb_ids"] and result["kb_omitted"] and not set(result["kb_ids"]) & set(result["kb_omitted"])


def test_builtin_rules_match_printed_form_and_upgrade_only_untouched(env):
    from chartproof_v8 import store as store_mod

    paths, store = env
    assert "脐带" not in store.knowledge.get("QS-102")["body"] and "调节依据" not in store.knowledge.get("QS-96")["body"]
    item96 = next(x for x in store_mod._preset_standards() if x["id"] == "QS-96")
    store.knowledge.save("QS-96", body=store_mod._preset_body({**item96, "text": store_mod._V4_LEGACY_PRESET_TEXTS["QS-96"]}))
    store.knowledge.save("QS-102", body="科室自行修改的出生记录规则")
    (paths.config_dir / "knowledge_presets_v4.migrated").unlink()
    assert store_mod._migrate_knowledge_presets_v4(paths, store.knowledge) == 1
    assert "调节依据" not in store.knowledge.get("QS-96")["body"]
    assert store.knowledge.get("QS-102")["body"].strip() == "科室自行修改的出生记录规则"


def test_unreadable_signature_findings_are_dropped(env):
    paths, store = env
    case = store.create_case({"patient_name": "签名"})
    add_doc(store, case["id"], "出生记录", "XSE", "出生时间：2026-12-20 20:28\n记录者签名：")
    fake = FakeLlm({"findings": [
        item("记录者签名栏需人工核对", "记录者签名：", "文字层为空，手写签名不体现在文字层", doc="出生记录"),
        item("签名与执行人不一致", "记录者签名：", "医嘱执行人与护婴签名不是同一人", doc="出生记录"),
    ]})
    result = audit.run_audit(paths, store, fake, case["id"])
    assert [f["title"] for f in result["findings"]] == ["签名与执行人不一致"]


# ------------------------------------------------------------------ 10/13/15. 签名识别与编号

def test_ocr_failure_is_not_cached(env, monkeypatch):
    paths, store = env
    case = store.create_case({"patient_name": "签名"})
    doc = add_doc(store, case["id"], "出生记录", "XSE", "x")
    source = paths.data_dir / store.get_document(doc)["stored_path"]
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"%PDF-")
    monkeypatch.setattr(rectification, "_get_ocr_engine", lambda: None)
    assert rectification.get_page_signers(paths, store, doc, 1)["ocr_error"]
    good = {"row_signers": [], "record_signers": [], "bottom_signers": [{"name": "测试护士"}], "page_width": 1.0, "page_height": 1.0}
    monkeypatch.setattr(rectification, "_get_ocr_engine", lambda: object())
    monkeypatch.setattr(rectification, "_extract_page_signers", lambda *_a: good)
    assert rectification.get_page_signers(paths, store, doc, 1)["bottom_signers"]


def test_unlocated_group_suggests_nurses_who_signed_that_page(env, monkeypatch):
    paths, store = env
    names = ["赵一一", "钱二二"]
    store.add_nurses(names)
    case = store.create_case({"patient_name": "整列"})
    doc = add_doc(store, case["id"], "催产记录", "CY", "x")
    store.merge_findings(case["id"], store.create_audit_run(case["id"]), [{**item("血压列全程未填", "不存在的引文", "整列未填"), "document_id": doc}])
    signers = [{"name": n, "score": 0.9, "bbox": [0, i, 1, i + 1]} for i, n in enumerate(["钱二二", "赵一一", "钱二二", "孙三三三"])]
    monkeypatch.setattr(rectification, "get_page_signers", lambda *_a, **_k: {"row_signers": signers, "record_signers": signers, "page_width": 1, "page_height": 1})
    group = rectification.build_rectification_preview(paths, store, [case["id"]], ["pending"])["groups"][0]
    assert group["roster_status"] == "unlocated" and group["roster_id"] is None
    assert [s["name"] for s in group["page_signers"]] == ["钱二二", "赵一一"]


def test_case_code_is_not_reused_after_delete(env):
    _paths, store = env
    store.create_case({})
    last = store.create_case({})
    store.delete_case(last["id"])
    assert store.create_case({})["case_code"] != last["case_code"]
    assert re.fullmatch(r"P\d{8}-0003", store.list_cases()[0]["case_code"])


def test_skill_left_on_an_early_official_version_still_upgrades(env, monkeypatch):
    """跳过多个版本升级的数据目录：正文是更早的官方版本时也要升级，科室改过的仍保留。"""
    import hashlib

    from chartproof_v8 import store as store_mod

    paths, store = env
    early, recent = "最早官方正文", "上一版官方正文"
    monkeypatch.setitem(store_mod._BUILTIN_SKILL_OFFICIAL_HASHES, "skill-TW", tuple(hashlib.sha256(x.encode()).hexdigest() for x in (early, recent)))
    official = next(s["body"] for s in store_mod.DEFAULT_SKILLS if s["id"] == "skill-TW")
    for body, expected in ((early, official), (recent, official), ("科室自行修改", "科室自行修改")):
        store.skills.save("skill-TW", body=body)
        store_mod._write_skill_files(paths, store.skills)
        assert store.skills.get("skill-TW")["body"].strip() == expected.strip()


# ------------------------------------------------------------------ 整列未填、诊断序号粘连

def _rows_doc(code, header, *rows):
    text = "|" + header + "|\n|" + "---|" * (header.count("|") + 1) + "\n" + "\n".join(f"|{r}|" for r in rows)
    return precheck.check_blank_columns({"id": 1, "title": "记录单", "doc_type": code}, [(1, text), (2, text)], {"QS-96", "QS-100"})


def test_printed_column_left_blank_is_reported_once_per_document():
    cy = _rows_doc("CY", "时间|血压(mmHg)|胎心", "08:00|/|140", "08:30|/|142")
    assert [(f["severity"], f["title"], f["rule_ref"]) for f in cy] == [("中", "记录单血压栏全程未记录", "QS-96")]
    assert "全部 4 行" in cy[0]["reason"] and cy[0]["evidence"] == "|08:00|/|140|"
    dc = _rows_doc("DC", "时间|血压（mmhg）|胎心|先露部|备注", "08:00||140||", "08:30||142||平稳")
    assert [(f["severity"], f["title"]) for f in dc] == [("低", "记录单血压、先露部栏全程未记录")]


def test_blank_column_check_ignores_unprinted_partial_and_short_tables():
    assert _rows_doc("DC", "时间|胎心|宫缩|备注", "08:00|140|无|", "08:30|142|无|") == []  # 表单没有血压栏
    assert _rows_doc("CY", "时间|血压(mmHg)|胎心", "08:00|120/80|140", "08:30|/|142") == []
    assert _rows_doc("CY", "时间|血压(mmHg)|胎心", "08:00|/|140") == []


def test_gravida_is_separated_from_following_diagnosis_number():
    assert pdf.split_glued_gravida("2.孕26周 G2P0A1L03.妊娠合并糖尿病") == "2.孕26周 G2P0A1L0 3.妊娠合并糖尿病"
    for text in ("G3P1A0L1", "G1P1A0L1LOA2.妊娠期糖尿病", "G2P0A1L0 3.妊娠"):
        assert pdf.split_glued_gravida(text) == text


def test_official_skill_hash_table_covers_every_builtin_skill():
    """哈希表缺项时旧安装的内置技能会停留在旧版且没有任何提示，因此直接检查真实表，不用替身。"""
    from chartproof_v8 import store as store_mod

    table = store_mod._BUILTIN_SKILL_OFFICIAL_HASHES
    assert set(table) == {s["id"] for s in store_mod.DEFAULT_SKILLS}
    for known in table.values():
        assert known and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in ((known,) if isinstance(known, str) else known))
    # 2027-01-02 修订前的体温单、核查单官方正文必须能升级
    assert "99d1fdd4fd7b5a69ef91cdc344d9d3117da3214cd4b1548de972fc05b8256108" in table["skill-TW"]
    assert "aaf07244d7abd3bf14084b51f07940ebeb72a953046b4e0619eebe9e9c223f95" in table["skill-TW"]
    assert "d7967689162cdd5322f7131685acdc319d57199b50eada498c0b5bc0ac9799da" in table["skill-HC"]


# ------------------------------------------------------------------ 程序与模型结果去重、相近项防误配

def _m(title, doc_id=1, evidence=""):
    return {"title": title, "document_id": doc_id, "evidence": evidence}


def test_model_repeats_of_program_findings_are_dropped_but_distinct_ones_stay():
    dc = {"id": 1, "title": "待产记录", "doc_type": "DC"}
    program = [{"title": "待产记录血压、先露部栏全程未记录", "document_id": 1, "reason": ""}]
    repeats = [_m("待产记录先露部栏全程空白"), _m("待产记录血压栏全程空白"), _m("待产记录全程未记录血压及先露部")]
    distinct = [_m("待产记录胎动、血压栏全程空白"), _m("血压下降后未记录复测"), _m("待产记录血压栏全程空白", doc_id=2), _m("跨文书血压栏全程空白", doc_id=None)]
    kept, dropped = precheck.drop_repeated([*repeats, *distinct], program, [dc], {})
    assert kept == distinct and len(dropped) == 3
    hc = {"id": 1, "title": "核查表", "doc_type": "HC"}
    program = [{"title": "安全核查表“清点物品无误”勾选为“否”", "document_id": 1, "reason": ""}]
    kept, _ = precheck.drop_repeated([_m("“清点物品无误”勾选为“否”与纱布数量矛盾"), _m("已用抗菌药物但勾选为“否”")], program, [hc], {})
    assert [f["title"] for f in kept] == ["已用抗菌药物但勾选为“否”"]


def test_model_gaps_on_temperature_sheet_export_day_are_dropped():
    text = extract_temperature_sheet(_sheet_page([FULL_DAY, {"temp": {1: 36.4}, "stool": "1"}, {"bp": "118/76"}])).to_markdown()
    docs, pages = [{"id": 1, "title": "体温单", "doc_type": "TW"}], {1: [(1, text)]}
    items = [_m("2026-12-22大便未记录"), _m("体温、脉搏未记录", evidence="|2026-12-22|3| | |"),
             _m("2026-12-21疼痛评分未记录"), _m("2026-12-22体温38.5℃后未记录复测"), _m("2026-12-22血压与危重单不一致")]
    kept, dropped = precheck.drop_repeated(items, [], docs, pages)
    assert dropped == ["2026-12-22大便未记录", "体温、脉搏未记录"] and len(kept) == 3


def test_titles_naming_different_metrics_are_never_paired():
    a = {"title": "血糖单位书写不规范（mm ol/L）", "reason": "单位大小写不规范", "evidence": "", "document_id": 1}
    b = {"title": "待产记录血压单位书写不规范（mmhg）", "reason": "单位大小写不规范", "evidence": "", "document_id": 1}
    assert V8Store._similarity(a, b) == 0.0
    assert V8Store._similarity(b, {**b, "title": "血压单位书写不规范"}) > 0


def test_adjacent_dates_are_separated_when_restored():
    session = Deidentifier().create_session(admission_date="2026-12-20")
    session.mask("2026-12-22 2026-12-23")
    assert session.restore_prose("体温单【D2】【D3】未记录") == "体温单2026-12-22、2026-12-23未记录"


def test_rules_describe_printed_columns_truthfully(env):
    """产程记录印有血压、胎位列，出生记录印有 Apgar 10 分钟栏：不能告诉模型“表单没有”。"""
    from chartproof_v8 import store as store_mod

    paths, store = env
    bodies = {x["id"]: x["body"] for x in store_mod.DEFAULT_SKILLS}
    assert "印有血压、胎位列" in bodies["skill-CC"] and "没有血压" not in bodies["skill-CC"]
    assert "Apgar 10 分钟栏仅在需要时填写" in bodies["skill-XSE"]
    case = store.create_case({"patient_name": "产程"})
    add_doc(store, case["id"], "产程记录", "CC", "|时间|血压|胎心|\n|---|---|---|\n|2026-12-20 08:00| |140|")
    fake = FakeLlm()
    audit.run_audit(paths, store, fake, case["id"])
    assert "没有血压列" not in fake.prompts[0]

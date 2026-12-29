"""问题身份与对账回归：任何“文字相似”或“模型误认领”都不能让一个问题吞掉另一个问题。

稳定规则（本文件围绕它们断言，而不是围绕某几个词）：
1. 同次响应与跨次审核的自动合并/抑制，只认“逐项完全相同”（仅无损格式归一，保留比较运算符与完整数值）；
2. 检查项、阶段（前/后）、部位、数量/剂量/途径、比较方向（</>/≤/≥）、前导小数点（.5 vs 5）任一不同，就一定是不同问题；
3. 模型填写的 matched_finding_id 仅记录为非破坏性的候选重复提示（candidate_finding_id），绝不直接触发自动抑制或覆盖人工状态；
4. 信息不足时一律保留为新的待确认问题——代价只是可能多一条重复，绝不静默漏报。
"""

from __future__ import annotations

import json

from test_review_regressions import FakeLlm, _add_doc, _new_store

from chartproof_v8 import audit
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.store import V8Store, coerce_finding_id, finding_text_key

ROW = "|2026-12-20|08:00|分娩|出血200ml|"


def _f(doc_id, title, reason, *, evidence=ROW, category="记录缺失", page=1, **extra):
    return {
        "severity": "中", "category": category, "title": title, "document_id": doc_id,
        "document_title": "分娩记录", "page": page, "evidence": evidence, "reason": reason,
        "suggestion": "补充", **extra,
    }


def _seed(store, case_id, rows, statuses=None):
    """直接落库若干历史问题，返回带 id 的行；statuses 按序设定人工状态。"""
    run = store.create_audit_run(case_id)
    saved = store.replace_findings(case_id, run, rows)
    saved.sort(key=lambda r: r["id"])
    for row, status in zip(saved, statuses or [], strict=False):
        if status != "pending":
            store.update_finding_status(row["id"], status)
    return saved, run


# ------------------------------------------------------------------ 无损归一


def test_finding_text_key_only_normalizes_format_and_keeps_clinical_meaning():
    # 格式差异（全半角/空白/标点/大小写）不影响身份
    assert finding_text_key("未记录 镇痛前疼痛评分。") == finding_text_key("未记录镇痛前疼痛评分")
    assert finding_text_key("体温（℃）：36.5") == finding_text_key("体温(℃):36.5")
    assert finding_text_key("ＦＨＲ１６０") == finding_text_key("fhr160")
    # 有临床含义的字词与比较/数值符号一律保留：前/后、左/右、量/部位、</>、前导小数点、时间冒号
    assert finding_text_key("镇痛前疼痛评分") != finding_text_key("镇痛后疼痛评分")
    assert finding_text_key("左侧乳房") != finding_text_key("右侧乳房")
    assert finding_text_key("未记录出血量") != finding_text_key("未记录出血部位")
    assert finding_text_key("体温36.5") != finding_text_key("体温365")
    assert finding_text_key(".5mg") != finding_text_key("5mg")
    assert finding_text_key("0.5mg") != finding_text_key("5mg")
    assert finding_text_key("血糖<3.9") != finding_text_key("血糖>3.9")
    assert finding_text_key("血糖＜3.9") == finding_text_key("血糖<3.9")
    assert finding_text_key("08:00") != finding_text_key("0800")
    assert finding_text_key("尿蛋白+") != finding_text_key("尿蛋白-")
    # 不做同义词归并
    assert finding_text_key("未签名") != finding_text_key("缺少签名")


def test_coerce_finding_id_accepts_only_positive_integers():
    for raw, expected in ((12, 12), ("12", 12), ("F12", 12), ("f12", 12), (" #12 ", 12), ("F 7", 7)):
        assert coerce_finding_id(raw) == expected
    for raw in (None, True, False, 0, -3, "", "abc", "F", "12a", 1.5, [3], {"id": 3}):
        assert coerce_finding_id(raw) is None


# ------------------------------------------------------------------ 用户报告的两个原始漏报场景


def test_same_title_different_attribute_is_never_swallowed_by_dismissed(tmp_path):
    """同标题“出血记录缺失”下，“出血量”与“出血部位”是两个问题：忽略前者不得抑制后者。"""
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "出血", "inpatient_no": "B1"})
        doc = _add_doc(store, case["id"], "分娩记录", "FM", ROW)
        saved, run = _seed(store, case["id"], [_f(doc, "出血记录缺失", "未记录出血量")], ["dismissed"])
        merged = store.merge_findings(case["id"], run, [_f(doc, "出血记录缺失", "未记录出血部位")])
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        by_reason = {r["reason"]: r for r in store.list_findings(case["id"])}
        assert by_reason["未记录出血量"]["status"] == "dismissed"
        assert by_reason["未记录出血部位"]["status"] == "pending"
    finally:
        store.close()


def test_before_after_analgesia_are_distinct_problems(tmp_path):
    """“镇痛前”与“镇痛后”是不同时序：忽略镇痛前，镇痛后的独立问题必须保留。"""
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "镇痛", "inpatient_no": "B2"})
        doc = _add_doc(store, case["id"], "分娩记录", "FM", ROW)
        before = _f(doc, "未记录镇痛前疼痛评分", "镇痛前未见疼痛评分")
        after = _f(doc, "未记录镇痛后疼痛评分", "镇痛后未见疼痛评分")
        _, run = _seed(store, case["id"], [before], ["dismissed"])
        merged = store.merge_findings(case["id"], run, [after])
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        # 即使标题完全相同、仅原因里写了前/后，也必须是两个问题
        _, run2 = _seed(store, case["id"], [_f(doc, "疼痛评分缺失", "镇痛前未见疼痛评分")], ["dismissed"])
        merged2 = store.merge_findings(case["id"], run2, [_f(doc, "疼痛评分缺失", "镇痛后未见疼痛评分")])
        assert (merged2["added"], merged2["suppressed"]) == (1, 0)
    finally:
        store.close()


def test_all_clinical_pairs_never_merged_or_suppressed_without_heuristic_lists(tmp_path):
    """覆盖此前多轮打地鼠反复踩坑的全部临床对照对：风险评估、长句模板、单字差异、后置属性、前后时序。"""
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "全量临床对照", "inpatient_no": "B3"})
        doc = _add_doc(store, case["id"], "护理记录", "HL", ROW)
        docs = [{"id": doc, "doc_type": "HL", "title": "护理记录", "page_count": 1}]
        pairs = [
            ("风险评估缺失", "跌倒风险未评估", "压疮风险未评估"),
            ("风险评估缺失", "入院时未对患者进行跌倒风险评估", "入院时未对患者进行压疮风险评估"),
            ("用药记录缺失", "胰岛素注射剂量未记录", "抗生素注射剂量未记录"),
            ("复测记录缺失", "血压复测结果未记录", "血糖复测结果未记录"),
            ("常规检查缺失", "血常规结果未记录", "尿常规结果未记录"),
            ("给药记录缺失", "未记录给药剂量", "未记录给药途径"),
            ("宫缩记录缺失", "未记录宫缩强度", "未记录宫缩频率"),
            ("引流记录缺失", "未记录引流颜色", "未记录引流量"),
            ("出血记录缺失", "未记录出血量", "未记录出血部位"),
            ("疼痛评分缺失", "未记录镇痛前疼痛评分", "未记录镇痛后疼痛评分"),
            ("血糖异常未处理", "血糖<3.9mmol/L未处理", "血糖>3.9mmol/L未处理"),
            ("给药剂量错误", "实给.5mg与医嘱不符", "实给5mg与医嘱不符"),
        ]
        for title, reason_a, reason_b in pairs:
            # 1) 同次响应两条都必须保留
            answer = {
                "findings": [
                    {"severity": "中", "category": "记录缺失", "title": title, "document_title": "护理记录", "page": 1, "evidence": ROW, "reason": reason_a},
                    {"severity": "中", "category": "记录缺失", "title": title, "document_title": "护理记录", "page": 1, "evidence": ROW, "reason": reason_b},
                ]
            }
            parsed = audit._parse_findings(
                json.dumps(answer, ensure_ascii=False),
                docs=docs,
                masked_digest="",
                masked_pages={(doc, 1): ROW},
                session=Deidentifier(enabled=False).create_session(),
            )
            assert len(parsed) == 2, (title, reason_a, reason_b)
            # 2) 忽略第一条后重审第二条，绝不能被抑制
            _, run = _seed(store, case["id"], [_f(doc, title, reason_a)], ["dismissed"])
            merged = store.merge_findings(case["id"], run, [_f(doc, title, reason_b)])
            assert (merged["added"], merged["suppressed"]) == (1, 0), (title, reason_a, reason_b)
    finally:
        store.close()


def test_parse_keeps_distinct_findings_and_only_drops_exact_duplicates():
    docs = [{"id": 1, "doc_type": "FM", "title": "分娩记录", "page_count": 1}]

    def item(title, reason, **extra):
        return {"severity": "中", "category": "记录缺失", "title": title, "document_title": "分娩记录", "page": 1, "evidence": ROW, "reason": reason, **extra}

    answer = {"findings": [
        item("出血记录缺失", "未记录出血量"),
        item("出血记录缺失", "未记录出血部位"),
        item("未记录镇痛前疼痛评分", "镇痛前未见评分"),
        item("未记录镇痛后疼痛评分", "镇痛后未见评分"),
        # 仅格式不同的完全重复：合并，且保留其中的对账编号
        item("出血记录缺失。", "未记录 出血量", matched_finding_id="F7"),
    ]}
    parsed = audit._parse_findings(
        json.dumps(answer, ensure_ascii=False), docs=docs, masked_digest="", masked_pages={(1, 1): ROW},
        session=Deidentifier(enabled=False).create_session(),
    )
    assert [f["reason"] for f in parsed] == ["未记录出血量", "未记录出血部位", "镇痛前未见评分", "镇痛后未见评分"]
    assert parsed[0]["matched_finding_id"] == 7
    assert all(f["matched_finding_id"] is None for f in parsed[1:])


# ------------------------------------------------------------------ 严格相同才自动继承


def test_identical_findings_inherit_status_with_lossless_formatting_only(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "严格", "inpatient_no": "S1"})
        doc = _add_doc(store, case["id"], "分娩记录", "FM", ROW)
        _, run = _seed(store, case["id"], [_f(doc, "缺少“签名”", "签名栏为空", evidence="[FM P1] 记录者签名：")], ["dismissed"])
        merged = store.merge_findings(case["id"], run, [_f(doc, "缺少 签名", "签名栏为空。", evidence="记录者签名：")])
        assert (merged["added"], merged["suppressed"]) == (0, 1)
        # 同义改写（未签名 vs 缺少签名）不再被代码猜测：保留为新的待确认问题
        _, run2 = _seed(store, case["id"], [_f(doc, "缺少签名", "签名栏为空")], ["dismissed"])
        merged2 = store.merge_findings(case["id"], run2, [_f(doc, "未签名", "签名栏为空")])
        assert (merged2["added"], merged2["suppressed"]) == (1, 0)
    finally:
        store.close()


def test_any_single_difference_prevents_inheritance(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "差异", "inpatient_no": "S2"})
        doc_a = _add_doc(store, case["id"], "分娩记录", "FM", ROW)
        doc_b = _add_doc(store, case["id"], "催产引产", "CY", ROW)
        base = _f(doc_a, "胎心异常未复查", "未见复查", evidence="08:00 胎心100", category="临床逻辑")
        old = {**base, "status": "dismissed", "page_index": 1}
        assert V8Store._findings_identical(old, base)
        for change in (
            {"document_id": doc_b}, {"page": 2}, {"category": "记录缺失"},
            {"title": "胎动异常未复查"}, {"evidence": "08:00 胎心160"}, {"evidence": "09:00 胎心100"},
            {"reason": "未见处理"}, {"title": "镇痛后胎心异常未复查"},
        ):
            assert not V8Store._findings_identical(old, {**base, **change}), change
        # 跨文书问题按关联文书与页码区分
        cross = {**base, "document_id": None, "related_docs": [{"document_id": doc_a, "page": 1}]}
        other = {**cross, "related_docs": [{"document_id": doc_a, "page": 2}]}
        assert V8Store._findings_identical(cross, cross) and not V8Store._findings_identical(cross, other)
    finally:
        store.close()


# ------------------------------------------------------------------ 模型显式认领 + 客观否决


def _claim_setup(store, status="dismissed"):
    case = store.create_case({"patient_name": "认领", "inpatient_no": "C1"})
    doc = _add_doc(store, case["id"], "分娩记录", "FM", ROW)
    other = _add_doc(store, case["id"], "催产引产", "CY", ROW)
    old = _f(doc, "出血量未记录", "出血量栏为空", evidence="|2026-12-20|08:00|分娩|出血200ml|", category="记录缺失")
    saved, run = _seed(store, case["id"], [old], [status])
    return case["id"], doc, other, saved[0]["id"], run, old


def test_model_claim_is_candidate_hint_only_and_never_suppresses_or_overwrites(tmp_path):
    """即使模型主动认领 matched_finding_id（包括误将镇痛后认领为镇痛前），也不得触发自动抑制或覆盖人工状态。"""
    _, store = _new_store(tmp_path)
    try:
        cid, doc, _other, old_id, run, old = _claim_setup(store)
        reworded = {**old, "title": "产时出血情况缺少记录", "reason": "未填写出血量", "matched_finding_id": old_id}
        merged = store.merge_findings(cid, run, [reworded], claimable_ids={old_id})
        # 绝不抑制：保留为 pending，仅记录 candidate_finding_id 供界面提示人工核对
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        rows = store.list_findings(cid)
        assert len(rows) == 2
        new_row = next(r for r in rows if r["id"] != old_id)
        assert new_row["status"] == "pending" and new_row["candidate_finding_id"] == old_id
        assert store.get_finding(old_id)["status"] == "dismissed"

        # 关键反例：模型把“镇痛后评分缺失”误认领成已忽略的“镇痛前评分缺失”，仍必须是新增 1、抑制 0
        before = _f(doc, "疼痛评分缺失", "镇痛前未见疼痛评分")
        after = _f(doc, "疼痛评分缺失", "镇痛后未见疼痛评分")
        saved_b, run_b = _seed(store, cid, [before], ["dismissed"])
        bid = saved_b[0]["id"]
        merged_misclaim = store.merge_findings(cid, run_b, [{**after, "matched_finding_id": bid}], claimable_ids={bid})
        assert (merged_misclaim["added"], merged_misclaim["suppressed"]) == (1, 0)
        by_reason = {r["reason"]: r for r in store.list_findings(cid)}
        assert by_reason["镇痛前未见疼痛评分"]["status"] == "dismissed"
        assert by_reason["镇痛后未见疼痛评分"]["status"] == "pending"
        assert by_reason["镇痛后未见疼痛评分"]["candidate_finding_id"] == bid
    finally:
        store.close()


def test_model_claim_on_accepted_does_not_overwrite_accepted_row(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        cid, doc, _other, old_id, run, old = _claim_setup(store, "accepted")
        merged = store.merge_findings(cid, run, [{**old, "title": "出血量栏漏填", "severity": "高", "matched_finding_id": old_id}], claimable_ids={old_id})
        assert (merged["added"], merged["matched"], merged["suppressed"]) == (1, 0, 0)
        old_row = store.get_finding(old_id)
        assert old_row["status"] == "accepted" and old_row["title"] == "出血量未记录"
        new_row = next(r for r in store.list_findings(cid) if r["id"] != old_id)
        assert new_row["status"] == "pending" and new_row["candidate_finding_id"] == old_id
    finally:
        store.close()


def test_invalid_or_conflicting_claims_do_not_attach_candidate_link(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        cid, doc, other_doc, old_id, run, old = _claim_setup(store)

        def attempt(change, *, claimable=True):
            fresh, fresh_run = _seed(store, cid, [old], ["dismissed"])
            fid = fresh[0]["id"]
            item = {**old, "title": "改写后的标题", "reason": "改写后的原因", "matched_finding_id": fid, **change}
            merged = store.merge_findings(cid, fresh_run, [item], claimable_ids={fid} if claimable else set())
            new_row = next(r for r in store.list_findings(cid) if r["id"] != fid)
            return merged, new_row

        # 客观冲突：不同文书 / 页码 / 类别 / 事件时间 / 数值 —— 不抑制，也不挂无效候选关联
        for change in (
            {"document_id": other_doc}, {"page": 2}, {"category": "临床逻辑"},
            {"evidence": "|2026-12-20|09:30|分娩|出血200ml|"}, {"evidence": "|2026-12-20|08:00|分娩|出血800ml|"},
        ):
            merged, new_row = attempt(change)
            assert (merged["added"], merged["suppressed"]) == (1, 0), change
            assert new_row["candidate_finding_id"] is None, change
        # 编号不在本次提示范围内（模型臆造）：不挂候选关联
        merged, new_row = attempt({}, claimable=False)
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        assert new_row["candidate_finding_id"] is None
        # 垃圾编号、不存在的编号：不挂候选关联
        for bad in ("abc", True, -3, 999999):
            fresh, fresh_run = _seed(store, cid, [old], ["dismissed"])
            fid = fresh[0]["id"]
            merged = store.merge_findings(cid, fresh_run, [{**old, "title": "另一种写法", "matched_finding_id": bad}])
            new_row = next(r for r in store.list_findings(cid) if r["id"] != fid)
            assert (merged["added"], merged["suppressed"]) == (1, 0), bad
            assert new_row["candidate_finding_id"] is None, bad
    finally:
        store.close()


def test_claim_cannot_target_pending_or_already_exact_matched_row(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        cid, doc, _other, old_id, run, old = _claim_setup(store)
        # pending 旧问题不可作为候选关联目标
        pend, run_p = _seed(store, cid, [{**old, "title": "待确认旧问题"}], ["pending"])
        merged = store.merge_findings(cid, run_p, [{**old, "title": "新写法", "reason": "新原因", "matched_finding_id": pend[0]["id"]}])
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        assert store.list_findings(cid)[0]["candidate_finding_id"] is None
        # 两条均声称关联同一旧问题：两条都保留为 pending，绝不抑制
        saved, run2 = _seed(store, cid, [old], ["dismissed"])
        fid = saved[0]["id"]
        a = {**old, "title": "写法甲", "reason": "原因甲", "matched_finding_id": fid}
        b = {**old, "title": "写法乙", "reason": "原因乙", "matched_finding_id": fid}
        merged2 = store.merge_findings(cid, run2, [a, b], claimable_ids={fid})
        assert (merged2["added"], merged2["suppressed"]) == (2, 0)
        # 严格相同优先：若某旧问题已被另一条精确命中，其他条目的认领不再挂到它头上
        saved3, run3 = _seed(store, cid, [old, {**old, "title": "第二条旧问题", "reason": "第二条原因"}], ["dismissed", "dismissed"])
        id1, id2 = saved3[0]["id"], saved3[1]["id"]
        exact_for_1 = {**old}
        claims_1 = {**old, "title": "无关写法", "reason": "无关原因", "matched_finding_id": id1}
        merged3 = store.merge_findings(cid, run3, [claims_1, exact_for_1], claimable_ids={id1, id2})
        assert (merged3["added"], merged3["suppressed"]) == (1, 1)
        new_row = next(r for r in store.list_findings(cid) if r["status"] == "pending")
        assert new_row["candidate_finding_id"] is None
    finally:
        store.close()


def test_frequency_findings_with_different_periods_cannot_be_claimed(tmp_path):
    _, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "频次", "inpatient_no": "F1"})
        doc = _add_doc(store, case["id"], "护理记录", "HL", ROW)
        old = _f(doc, "体温记录频次不足", "2026-12-20 08:00-12:00 未按频次记录体温", evidence="", category="记录缺失")
        saved, run = _seed(store, case["id"], [old], ["dismissed"])
        fid = saved[0]["id"]
        other_period = {**old, "reason": "2026-12-21 14:00-18:00 未按频次记录体温", "matched_finding_id": fid}
        merged = store.merge_findings(case["id"], run, [other_period], claimable_ids={fid})
        assert (merged["added"], merged["suppressed"]) == (1, 0)
        new_row = next(r for r in store.list_findings(case["id"]) if r["id"] != fid)
        assert new_row["candidate_finding_id"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 提示词对账清单与端到端


def test_prompt_lists_human_judged_findings_masked_and_only_when_present(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "张三丰", "inpatient_no": "P1", "admission_date": "2026-12-20"})
        doc = _add_doc(store, case["id"], "分娩记录", "FM", "2026-12-20 08:00 分娩 出血200ml 张三丰")
        fake = FakeLlm({"findings": []})
        audit.run_audit(paths, store, fake, case["id"])
        assert "历史人工结论对账" not in fake.prompts[0]
        assert '"matched_finding_id":null' in fake.prompts[0]

        saved, _ = _seed(
            store, case["id"],
            [_f(doc, "出血量未记录", "张三丰出血量栏为空", evidence="张三丰 出血200ml"), _f(doc, "待确认问题", "仍待确认")],
            ["dismissed", "pending"],
        )
        audit.run_audit(paths, store, fake, case["id"])
        prompt = fake.prompts[-1]
        assert "历史人工结论对账" in prompt
        assert f"F{saved[0]['id']} [已忽略]" in prompt
        assert f"F{saved[1]['id']} " not in prompt  # pending 不进入对账清单
        assert "张三丰" not in prompt  # 清单同样经过脱敏
    finally:
        store.close()


def test_end_to_end_reaudit_never_loses_the_second_problem(tmp_path):
    """真实解析 + 数据库重审：模型每次都返回“量”和“部位”两条，忽略其中一条后另一条必须始终保留。"""
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "端到端", "inpatient_no": "E1", "admission_date": "2026-12-20"})
        _add_doc(store, case["id"], "分娩记录", "FM", "2026-12-20 08:00 分娩 出血200ml")
        item = {"severity": "中", "category": "记录缺失", "title": "出血记录缺失", "document_title": "分娩记录", "page": 1,
                "evidence": "出血200ml", "suggestion": "补充"}
        volume = {**item, "reason": "未记录出血量"}
        place = {**item, "reason": "未记录出血部位"}
        fake = FakeLlm({"findings": [volume, place]})
        first = audit.run_audit(paths, store, fake, case["id"])
        assert first["new_findings_count"] == 2
        rows = {r["reason"]: r for r in store.list_findings(case["id"])}
        store.update_finding_status(rows["未记录出血量"]["id"], "dismissed")

        # 重审：两条都再次出现 —— 量被精确抑制，部位保持待确认，没有丢失、没有重复
        second = audit.run_audit(paths, store, fake, case["id"])
        assert (second["new_findings_count"], second["suppressed_findings_count"], second["matched_findings_count"]) == (0, 1, 1)
        # 重审：模型只发现“部位”（量已被人工忽略不再提示）—— 部位不得被量的忽略吞掉
        fake.answer = {"findings": [place]}
        third = audit.run_audit(paths, store, fake, case["id"])
        assert third["suppressed_findings_count"] == 0
        statuses = {r["reason"]: r["status"] for r in store.list_findings(case["id"])}
        assert statuses == {"未记录出血量": "dismissed", "未记录出血部位": "pending"}

        # 模型把已忽略的“量”换了说法并填 matched_finding_id → 仅挂候选关联提示、不自动抑制；对“部位”填 null → 正常保留
        volume_id = rows["未记录出血量"]["id"]
        fake.answer = {"findings": [
            {**item, "title": "产时出血情况缺少记录", "reason": "出血量栏漏填", "matched_finding_id": f"F{volume_id}"},
            {**item, "reason": "出血部位漏填", "matched_finding_id": None},
        ]}
        fourth = audit.run_audit(paths, store, fake, case["id"])
        assert fourth["suppressed_findings_count"] == 0
        by_reason = {r["reason"]: r for r in store.list_findings(case["id"])}
        assert set(by_reason) == {"未记录出血量", "出血量栏漏填", "出血部位漏填"}
        assert by_reason["出血量栏漏填"]["status"] == "pending"
        assert by_reason["出血量栏漏填"]["candidate_finding_id"] == volume_id
        assert by_reason["出血部位漏填"]["candidate_finding_id"] is None
    finally:
        store.close()

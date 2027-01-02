"""护士长反馈口径回归：线上反馈中心 14 条反馈各一例，并配“相似但必须保留”的反例。全部使用合成数据。"""

import json

import pytest

from chartproof_v8 import audit, precheck, rectification
from chartproof_v8 import store as store_mod
from chartproof_v8.config import V8Paths
from chartproof_v8.store import V8Store
from chartproof_v8.ward_rules import drop_by_ward_rules, postpartum_minutes, ward_rules_prompt

DC = "床号：001 姓名：测试\n|日期|时间|血压（mmhg）|胎心（分/次）|宫缩|胎动|先露部|备注|\n|---|---|---|---|---|---|---|---|\n|2026-12-24|11:00| |160|无|好| | |\n|2026-12-24|14:00| |165|无|好| | |"
CC = ("|时间|血压|胎心|胎位|宫缩|胎膜|附注|\n|---|---|---|---|---|---|---|\n|2026-12-29 18:20| |120| |30S/ 2-3min|破| |\n"
      "|2026-12-29 18:25| |114| |30S/ 2-3min|破| |\n|2026-12-29 18:40| |108| |30S/ 2-3min|破| |\n|2026-12-29 18:50| |110-140| |30S/ 2-3min|破|汇报大夫，暂观察。|")
CY = "压疮高危因素：\n|日期|时间|血压(mmHg)|胎心(次/分)|宫缩|备注|\n|---|---|---|---|---|---|\n|2026-12-24|08:00|/|140|无| |"
FM_HEAD = "第一产程：1时55分 第二产程：0时7分 第三产程：0时8分 总产程：{total}\n会阴裂伤情况：Ⅰ° 缝合：{stitch} 针数：/ 缝合用线：3-0\n诊断：1、急产\n"
FM_TABLE = "|产后时间|血压（mmhg）|心率（分/次）|宫底高度|宫缩情况|阴道出血量|签名|\n|---|---|---|---|---|---|---|\n"
SKIP_75, SKIP_105 = "|1小时15分钟|///|/|平脐|良好|未测量| |", "|1小时45分钟|///|/|平脐|良好|未测量| |"


def fm(total="2时10分", stitch="内", rows=None):
    rows = rows or ["|15分钟|120/69|86|平脐|良好|80| |", "|30分钟|115/68|77|平脐|良好|30| |", "|45分钟|110/68|77|平脐|良好|10| |", "|1小时|114/65|77|平脐|良好|20| |",
                    SKIP_75, "|1小时30分钟|105/62|72|平脐|良好|20| |", SKIP_105, "|2小时|110/65|68|平脐|良好|10| |"]
    return FM_HEAD.format(total=total, stitch=stitch) + FM_TABLE + "\n".join(rows)


def xse(transfer):
    return f"产后1小时内母婴皮肤接触、吸吮30分钟： 未做\n转新生儿科:{transfer}\n出院（转科）诊断:"


def dropped(code, text, title, evidence="", reason=""):
    docs = [{"id": 1, "title": "文书", "doc_type": code}]
    kept, gone = drop_by_ward_rules([{"title": title, "evidence": evidence, "reason": reason, "document_id": 1}], docs, {1: [(1, text)]})
    assert len(kept) + len(gone) == 1
    return bool(gone)


def dropped_cross(title, reason, texts):
    docs = [{"id": i, "title": f"文书{i}", "doc_type": c} for i, (c, _t) in enumerate(texts, start=1)]
    related = [{"document_id": d["id"], "page": 1} for d in docs]
    _kept, gone = drop_by_ward_rules(
        [{"title": title, "evidence": "", "reason": reason, "document_id": None, "related_docs": related}], docs, {i: [(1, t)] for i, (_c, t) in enumerate(texts, start=1)},
    )
    return bool(gone)


@pytest.mark.parametrize("code,text,title,evidence,reason", [
    ("CY", CY, "催产引产记录单“压疮高危因素”栏空白", "压疮高危因素：", "未填写"),  # 1
    ("FM", fm(), "分娩记录诊断“急产”与产程时限不符", "总产程：2时10分", "未达到急产标准"),  # 2
    ("DC", DC, "待产记录宫缩记录不完整", "", "宫缩列多记录“无”"),  # 4
    ("DC", DC, "入院时未记录身高、体重", "生命体征： T 36.5", ""),  # 6
    ("XSE", xse("有转出时间：2026-12-24 11:40"), "产后1小时内母婴皮肤接触、吸吮30分钟记录为“未做”且未说明原因", "", ""),  # 9
    ("XSE", "", "Apgar评分10分钟列未记录", "|阿氏积分共计：|10|10| |", "1、5分钟均为10分"),  # 8
    ("CC", CC, "胎心下降至114次/分后未记录处理措施及复查", "|2026-12-29 18:20| |120| |30S/ 2-3min|破| |\n|2026-12-29 18:25| |114| |30S/ 2-3min|破| |", ""),  # 10
    ("FM", fm(), "分娩记录产后观察记录缺产后2小时血压、宫缩及出血量完整记录", f"{SKIP_75}\n{SKIP_105}", ""),  # 11
    ("FM", fm(), "分娩记录缝合针数栏空白", "缝合：内 针数：/", ""),  # 12（针数）
    ("FM", fm(), "分娩记录产后观察记录签名栏空白", "", "文字层未见签名"),  # 12（签名）
    ("DC", DC, "待产记录签名列全程空白", "", ""),  # 13
    # 线上已忽略的同类问题
    ("XT", "", "自理能力评估表评分者栏空白", "", "无法追溯评估责任人"), ("CC", CC, "产程记录检查者列未填写", "", ""),
    ("FM", fm(), "分娩记录接生者/巡回者/清宫者/督导者栏空白", "", ""),
    ("DC", DC, "待产记录缺血压、先露部、宫口扩张及疼痛评分等产程评估记录", "", ""), ("DC", DC, "入院时未记录疼痛评分", "", ""),
    ("DC", DC, "2026-12-24 11:00胎心160次/分达正常上限，无后续复查记录", "|2026-12-24|11:00| |160|无|好| | |", ""),
    ("CY", CY, "催产记录血压列全程为“/”未记录血压", "|2026-12-24|08:00|/|140|无| |", ""), ("CC", CC, "产程观察记录血压列全程空白", "", ""),
])
def test_feedback_cases_are_no_longer_reported(code, text, title, evidence, reason):
    assert dropped(code, text, title, evidence, reason)


@pytest.mark.parametrize("code,text,title,evidence,reason", [
    ("CC", CC, "胎心下降至108次/分后未记录处理措施", "|2026-12-29 18:40| |108| |30S/ 2-3min|破| |", ""),
    ("DC", DC, "胎心165次/分偏快无复查", "|2026-12-24|14:00| |165|无|好| | |", ""),
    ("CC", CC, "胎心110-140次/分异常后仅“暂观察”，无复查及处理记录", "|2026-12-29 18:50| |110-140| |30S/ 2-3min|破|汇报大夫，暂观察。|", ""),  # 已记录为异常事件
    ("CC", CC, "胎心频发减速后未见复查", "胎心频发减速，吸氧", ""),
    ("CC", CC, "血压下降后未记录复测血压", "最低至84/41mmHg", ""), ("CY", CY, "血压骤升后未记录复测血压", "", ""),
    ("DC", DC, "右下腹疼痛处理后无胎心及疼痛复评记录", "", ""), ("DC", DC, "镇痛后未记录疼痛评分", "", ""),
    ("DC", DC, "入院生命体征未记录血压", "", ""), ("DC", DC, "待产记录胎动、血压栏空白", "", ""),
    ("FM", fm(stitch="外"), "分娩记录缝合针数栏空白", "", ""), ("FM", fm(total="3时10分"), "分娩记录诊断“急产”与产程时限不符", "", ""),
    ("FM", fm(), "分娩记录漏写急产诊断", "", ""), ("FM", fm(), "产后观察阴道出血量合计与逐次记录缺失不符", SKIP_75, ""),
    ("FM", fm(), "产后2小时观察缺30分钟宫缩记录", "|30分钟|115/68|77|平脐||30| |", ""),
    ("XSE", xse("无"), "产后1小时内母婴皮肤接触记录为“未做”且未说明原因", "", ""),
    ("XSE", "产后1小时内母婴皮肤接触、吸吮30分钟：\n转新生儿科:有", "产后1小时内母婴皮肤接触、吸吮30分钟未记录", "", ""),
    ("XSE", "", "Apgar评分5分钟列未记录", "", ""),
    ("YZ", "", "临时医嘱执行护士签名空白", "", ""), ("XSE", "", "签名与医嘱执行人不一致", "", ""),
])
def test_similar_but_real_problems_are_kept(code, text, title, evidence, reason):
    assert not dropped(code, text, title, evidence, reason)


def test_cross_document_rules_for_bed_and_history():
    waiting, ward, other = ("TW", "体温记录单 床号待08"), ("DC", "床号：BX20 姓名：测试"), ("BZ", "床号：002")
    assert dropped_cross("体温单床号与待产记录床号不一致", "两份文书床号不同", [waiting, ward])
    assert not dropped_cross("危重单床号与待产记录床号不一致", "两份文书床号不同", [other, ward])
    assert not dropped_cross("体温单床号、年龄与待产记录不一致", "", [waiting, ward])
    hc = ("HC", "2.产后出血史：√是 □否")
    assert dropped_cross("核查表“产后出血史”勾选与分娩记录出血量不一致", "分娩记录合计出血量220ml", [hc, ("FM", fm())])  # 14
    assert not dropped_cross("核查表“产后出血史”与待产记录既往史不一致", "待产记录既往史写明无产后出血", [hc, ("DC", DC)])


def test_postpartum_observation_requires_every_slot_except_75_and_105_minutes():
    def check(rows=None):
        return precheck.check_postpartum_observation({"id": 1, "title": "分娩记录"}, [(1, fm(rows=rows))], {"QS-99"})

    assert check() == []
    base = fm().split("---|\n")[-1].splitlines()
    gap45 = ["|45分钟|///|/|/|/|/| |" if r.startswith("|45分钟") else r for r in base]
    found = check(gap45)
    assert [(f["severity"], f["title"], f["rule_ref"]) for f in found] == [("中", "产后观察缺 45分钟 记录", "QS-99")]
    # 模型把 45 分钟与无需测量的时点合在一起重复报告时并入程序结果
    assert dropped("FM", fm(rows=gap45), "分娩记录产后观察记录部分时间点生命体征空白", f"|45分钟|///|/|/|/|/| |；{SKIP_75}")
    unfinished = check([*base[:4], *[f"|{t}|/|/|/|/|/| |" for t in ("1小时15分钟", "1小时30分钟", "1小时45分钟", "2小时")]])
    assert [(f["severity"], f["title"]) for f in unfinished] == [("低", "产后观察缺 1小时30分钟、2小时 记录")]
    assert check(["|15分钟|/|/|/|/|/| |", "|30分钟|/|/|/|/|/| |"]) == []  # 整表未用，不判断
    assert [postpartum_minutes(x) for x in ("15分钟", "1小时", "1小时30分钟", "合计")] == [15, 60, 90, None]


@pytest.fixture
def env(tmp_path):
    paths = V8Paths(data_dir=tmp_path / "v8")
    store = V8Store(paths)
    yield paths, store
    store.close()


def _doc(store, case_id, code, text, title="文书"):
    return store.add_document(case_id, title=title, doc_type=code, original_name="a.pdf", stored_path=f"originals/{code}.pdf", page_count=1,
                              parse_note=audit.MARKDOWN_FORMAT_MARK, pages=[{"page_index": 1, "text": text, "blocks": []}])


def test_rules_reach_prompt_override_custom_skill_and_filter_results(env):
    """科室改过的技能不会自动升级，口径必须仍然生效；催产、待产整列空白不再由程序报告。"""
    paths, store = env
    store.skills.save("skill-CC", body="胎心低于120必须报告处理措施")
    case = store.create_case({"patient_name": "口径"})
    _doc(store, case["id"], "CC", CC, "产程记录")
    _doc(store, case["id"], "CY", CY, "催产记录")
    _doc(store, case["id"], "DC", DC, "待产记录")

    class Fake:
        settings = {"mask": True, "shift_dates": True, "max_tokens": 4096}
        prompt = ""

        def complete(self, prompt, **_k):
            self.prompt = prompt
            row = next(ln for ln in prompt.splitlines() if "|114|" in ln)
            f = {"severity": "中", "category": "记录缺失", "title": "胎心下降至114次/分后未记录处理", "document_title": "产程记录", "page": 1, "evidence": row, "reason": "低于正常", "suggestion": "补"}
            return {"text": json.dumps({"findings": [f]}, ensure_ascii=False), "model": "fake", "usage": {}, "call_id": None}

    fake = Fake()
    result = audit.run_audit(paths, store, fake, case["id"])
    assert result["ward_rule_dropped_count"] == 1 and result["findings_count"] == 0 and result["program_findings_count"] == 0
    assert "110～160 次/分（含 110 和 160）" in fake.prompt and fake.prompt.index("本院判定口径") > fake.prompt.index("胎心低于120必须报告")
    assert "急产" not in ward_rules_prompt(["DC"]) and ward_rules_prompt(["TZ"]) == ""


def test_builtin_rules_follow_feedback_and_migrate_only_untouched(env):
    paths, store = env
    bodies = {k: store.knowledge.get(k)["body"] for k in store_mod._V5_LEGACY_PRESET_TEXTS}
    assert "血压" not in bodies["QS-96"] and "先露" not in bodies["QS-100"] and "每15分钟" in bodies["QS-99"]
    items = {x["id"]: x for x in store_mod._preset_standards()}
    legacy = store_mod._preset_body({**items["QS-96"], "text": store_mod._V5_LEGACY_PRESET_TEXTS["QS-96"]})
    store.knowledge.save("QS-96", body=legacy)
    store.knowledge.save("QS-100", body="科室自行修改")
    (paths.config_dir / "knowledge_presets_v5.migrated").unlink()
    assert store_mod._migrate_knowledge_presets_v5(paths, store.knowledge) == 1
    assert "血压" not in store.knowledge.get("QS-96")["body"] and store.knowledge.get("QS-100")["body"].strip() == "科室自行修改"


def test_header_problem_goes_to_first_fetal_heart_signer(env, monkeypatch):
    paths, store = env
    case = store.create_case({"patient_name": "表头"})
    head = "诊断：孕35周\n生育史: G 3P 0A 2 L 0"
    rows = ["|2026-12-24|15:57| |办理入院| |", "|2026-12-24|16:00|142| | |", "|2026-12-24|17:00|150| | |"]
    doc = _doc(store, case["id"], "DC", head + "\n|日期|时间|胎心（分/次）|备注|签名|\n|---|---|---|---|---|\n" + "\n".join(rows))
    asked = []
    monkeypatch.setattr(rectification, "get_page_signers", lambda *_a, **_k: {"row_signers": [{"name": "甲"}]})

    def locate(_store, _signers, _doc_id, _page, finding, *, source):
        asked.append((finding["evidence"], source))
        return {"name": "乙护士", "source": source} if source == "header_first_record" else None

    monkeypatch.setattr(rectification, "_locate_row_signer", locate)
    signer = rectification.resolve_finding_signer(paths, store, {"document_id": doc, "page_index": 1, "evidence": "生育史: G 3P 0A 2 L 0"})
    assert signer["source"] == "header_first_record" and asked[-1][0] == rows[1]  # 跳过没有胎心的“办理入院”行
    other = rectification.resolve_finding_signer(paths, store, {"document_id": doc, "page_index": 1, "evidence": "表格里找不到的引文"})
    assert other["source"] == "unlocated"

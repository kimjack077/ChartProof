"""规则台账与规则维护（V7 FR-21、FR-22、6.7、6.8）：预置同步、版本与快照、测试用例、两层台账、导入导出。"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from chartproof.config import AppPaths
from chartproof.db import Database, Repo, migrate
from chartproof.ledger import COVERAGE_AUTO, COVERAGE_DISABLED, COVERAGE_NONE, RuleService, bump_version, rule_diff
from chartproof.operator import Operator
from chartproof.presets import load_presets

PRESETS = Path(__file__).resolve().parents[2] / "src" / "chartproof" / "presets"
OP = Operator(name="测试护士甲", staff_id=1, staff_no="N001")


@pytest.fixture(scope="module")
def pack():
    return load_presets(PRESETS)


@pytest.fixture
def paths(tmp_path):
    p = AppPaths(data_dir=tmp_path / "data", install=tmp_path / "install")
    p.ensure_dirs()
    return p


@pytest.fixture
def service(repo, paths):
    return RuleService(repo, paths)


@pytest.fixture
def synced(service, pack):
    service.sync_presets(pack)
    return service


# ------------------------------------------------------------------ 预置同步
def test_sync_presets_populates_tables(synced, repo, pack):
    assert repo.count("doc_type") == 12
    assert repo.count("problem_type") == 94
    assert repo.count("check_item") == 94
    assert repo.count("quality_standard") == 95
    assert repo.count("quality_standard", "disposition = 'mapped'") == 19
    assert repo.count("dictionary") == len(pack.dictionaries)
    assert repo.count("rule") == len(pack.rules)
    assert repo.count("rule", "user_modified = 1") == 0
    for rule in pack.rules:
        if rule.tier != "L3":
            assert repo.count("rule_test_case", "rule_no = ?", (rule.rule_no,)) >= 4, rule.rule_no
    assert repo.find("app_setting", "key = ?", ("field_names",))["value_json"]["adm_T"] == "入院体温"
    assert synced.field_labels()["adm_T"] == "入院体温" and synced.doc_type_labels()["TW"] == "体温单"


def test_resync_is_idempotent_and_keeps_user_changes(synced, repo, pack, paths):
    again = synced.sync_presets(pack)
    assert sum(again.inserted.values()) == 0, "重复同步不应再新增任何条目"
    assert repo.count("rule") == len(pack.rules)

    rule = synced.get_rule("R-DC-01")
    data = {**rule.model_dump(), "condition": {"type": "max_gap", "field": "fh_time", "threshold_minutes": 300}}
    updated, results = synced.save_rule(data, operator=OP, change_note="科室要求放宽到 5 小时")
    assert updated.version == "0.2" and updated.condition.threshold_minutes == 300
    assert results and all(r.passed for r in results), [r for r in results if not r.passed]
    row = repo.find("rule", "rule_no = 'R-DC-01'")
    assert row["user_modified"] == 1 and row["version"] == "0.2" and row["updated_by"] == "测试护士甲"

    third = synced.sync_presets(pack)
    assert third.kept.get("rule") == 1, "用户改过的规则升级时必须保留"
    assert synced.get_rule("R-DC-01").condition.threshold_minutes == 300


def test_modification_keeps_old_version_snapshot_and_diff(synced, repo):
    rule = synced.get_rule("R-DC-01")
    synced.save_rule({**rule.model_dump(), "severity": "提示"}, operator=OP, change_note="调整严重程度")
    versions = synced.rule_versions("R-DC-01")
    assert [v["version"] for v in versions] == ["0.2", "0.1"], "每个版本一行快照，新的在前"
    old, new = versions[1], versions[0]
    assert new["changed_by"] == "测试护士甲" and "调整严重程度" in new["change_note"] and f"严重程度：{old['snapshot']['severity']} → 提示" in new["change_note"]
    assert new["snapshot"]["severity"] == "提示" and old["snapshot"]["severity"] != "提示", "旧版本内容完整保留，可回看"
    assert old["change_note"] == "预置规则", "预置规则的初始版本也留有快照"
    logs = synced.audit.list(action_type="rule_change", object_id="R-DC-01")
    assert logs and logs[0]["detail_json"]["change"].startswith("严重程度")


def test_rule_diff_lists_changed_fields_in_chinese(synced):
    old = synced.get_rule("R-TW-02")
    new = old.model_copy(update={"severity": "提示", "message": "第{row}行"})
    assert rule_diff(old, new) == f"严重程度：{old.severity} → 提示；提示语：第{{row}}行大便次数与大便量只填了一项 → 第{{row}}行"
    assert rule_diff(old, old) == ""


def test_bump_version():
    assert bump_version("0.1") == "0.2"
    assert bump_version("0.3", major=True) == "1.0"
    assert bump_version("2.4", major=True) == "3.0"
    assert bump_version("") == "0.1"


def test_restore_preset(synced, pack, paths):
    rule = synced.get_rule("R-TW-01")
    synced.save_rule({**rule.model_dump(), "message": "改过的提示语"}, operator=OP)
    assert (paths.user_rules_dir / "R-TW-01.json").exists(), "用户修改的规则应同时存入数据目录"
    restored = synced.restore_preset("R-TW-01", pack, operator=OP)
    assert restored.message == pack.rule_by_no("R-TW-01").message
    assert synced.repo.find("rule", "rule_no = 'R-TW-01'")["user_modified"] == 0
    assert not (paths.user_rules_dir / "R-TW-01.json").exists()
    assert "恢复为预置内容" in synced.rule_versions("R-TW-01")[0]["change_note"]
    assert synced.restore_preset("R-ZZ-99", pack) is None


# ------------------------------------------------------------------ 启停、草稿、确认状态
def test_set_rule_flags(synced):
    rule = synced.set_rule_flags("R-TW-01", enabled=False, operator=OP)
    assert rule.version == "0.1" and not rule.active and rule.status_label == "停用", "启停不递增版本"
    assert "R-TW-01" not in {r.rule_no for r in synced.active_rules()}
    log = synced.audit.list(action_type="rule_change", object_id="R-TW-01")[0]
    assert log["detail_json"]["changes"] == ["停用"] and log["operator_name"] == "测试护士甲"

    rule = synced.set_rule_flags("R-TW-01", confirmation_status="已确认", operator=OP)
    assert rule.version == "1.0" and rule.confirmation_status == "已确认", "科室确认后进入 1.x 版次"
    assert [v["version"] for v in synced.rule_versions("R-TW-01")] == ["1.0", "0.1"]

    rule = synced.set_rule_flags("R-TW-05", draft=True, operator=OP)
    assert rule.status_label == "草稿" and not rule.active
    assert synced.set_rule_flags("R-TW-05", draft=True).status_label == "草稿"
    with pytest.raises(KeyError):
        synced.set_rule_flags("R-ZZ-99", enabled=False)


# ------------------------------------------------------------------ 测试用例
def test_run_tests_all_pass_and_reports_failures(synced, repo):
    results = synced.run_tests(operator=OP)
    assert results and all(r.passed for r in results), [r for r in results if not r.passed]
    data = synced.ledger()
    assert data.stat("R-TW-01").ok is True and data.summary()["rules_without_tests"] == []
    assert synced.audit.list(action_type="rule_test")[0]["detail_json"]["failed"] == 0

    case = repo.find("rule_test_case", "rule_no = ? AND case_type = 'hit'", ("R-TW-01",))
    repo.update("rule_test_case", case["id"], {"expected_result": "miss"})
    bad = [r for r in synced.run_tests(["R-TW-01"]) if not r.passed]
    assert len(bad) == 1 and "不应命中却条件成立" in bad[0].diff_reason
    row = repo.get("rule_test_case", case["id"])
    assert row["passed"] == 0 and row["actual_result"] == "hit" and row["diff_reason"]
    summary = synced.ledger().summary()
    assert summary["rules_tests_failing"] == ["R-TW-01"] and summary["tests_failed"] == 1


def test_regenerate_follows_rule_parameters(synced):
    synced.save_rule(
        {**synced.get_rule("R-DC-01").model_dump(), "condition": {"type": "max_gap", "field": "fh_time", "threshold_minutes": 60}},
        operator=OP,
    )
    cases = synced.cases_of("R-DC-01")
    hit = next(c for c in cases if c["case_type"] == "hit")
    times = hit["spec"]["documents"][0]["fields"]["fh_time"]
    assert len(times) == 2 and "09:30" in times[1], "阈值改为 60 分钟后，应命中用例的间隔应随之变化"
    assert all(c["passed"] == 1 for c in synced.cases_of("R-DC-01"))
    assert synced.ledger().stat("R-DC-01").ok is True


def test_manual_case_is_kept_and_protected(synced):
    rule = synced.get_rule("R-TW-02")
    no = synced.add_case("R-TW-02", {"case_type": "special", "title": "人工用例：整日未解大便", "spec": {"documents": [{"doc_type": "TW", "fields": {"stool_count": ["0"], "stool_amount": ["0"]}}]}, "expected": "miss"})
    assert no == "TC-R-TW-02-special"
    synced.save_rule({**rule.model_dump(), "severity": "提示"}, operator=OP)  # 重新生成自动用例
    kinds = {c["case_type"]: c for c in synced.cases_of("R-TW-02")}
    assert kinds["special"]["source"] == "manual" and kinds["hit"]["source"] == "auto"
    with pytest.raises(ValueError):
        synced.delete_case(kinds["hit"]["id"])
    synced.delete_case(kinds["special"]["id"])
    assert "special" not in {c["case_type"] for c in synced.cases_of("R-TW-02")}


# ------------------------------------------------------------------ 新增规则、导入导出、删除
def test_new_rule_lifecycle_and_import_export(synced, tmp_path):
    data = {
        "rule_no": "R-TW-90",
        "name": "测试规则：入院体温上限",
        "problem_types": [3],
        "doc_types": ["TW"],
        "tier": "L1",
        "output_kind": "issue",
        "condition": {"type": "numeric_range", "field": "adm_T", "max": 42},
        "message": "入院体温 {value} 超出可记录范围",
        "draft": True,
    }
    rule, results = synced.save_rule(data, operator=OP)
    assert rule.version == "0.1" and rule.draft and rule.status_label == "草稿"
    assert rule.rule_no not in {r.rule_no for r in synced.active_rules()}, "新规则先为草稿，通过测试后再启用"
    assert len(results) >= 4 and all(r.passed for r in results)
    assert synced.repo.find("rule", "rule_no = 'R-TW-90'")["preset_version"] == 0

    with pytest.raises(ValidationError):
        synced.save_rule({**data, "rule_no": "R-TW-91", "tier": "L2", "output_kind": "issue"})  # L2 必须输出复核项

    synced.set_rule_flags("R-TW-90", draft=False, operator=OP)
    assert "R-TW-90" in {r.rule_no for r in synced.active_rules()}
    type3 = next(t for t in synced.ledger().types if t.no == 3)
    assert "R-TW-90" in {r.rule_no for r in type3.rules}

    out_json = tmp_path / "out" / "rules.json"
    synced.export_rules(out_json, ["R-TW-90", "R-DC-01"])
    assert [r["rule_no"] for r in json.loads(out_json.read_text(encoding="utf-8"))["rules"]] == ["R-DC-01", "R-TW-90"]
    out_yaml = tmp_path / "out" / "rules.yaml"
    synced.export_rules(out_yaml, ["R-TW-90"])
    assert "R-TW-90" in out_yaml.read_text(encoding="utf-8")

    # 导入到另一个数据库
    other_db = Database(tmp_path / "other" / "chartproof.db")
    migrate(other_db)
    try:
        other = RuleService(Repo(other_db))
        stats = other.import_rules(out_json, operator=OP)
        assert stats == {"created": 2, "updated": 0, "skipped": 0, "errors": 0}
        assert other.get_rule("R-TW-90").condition.max == 42 and other.repo.count("rule_test_case", "rule_no = 'R-TW-90'") >= 4
        assert other.import_rules(out_json)["skipped"] == 2
        assert other.import_rules(out_json, overwrite=True)["updated"] == 2
        bad_file = tmp_path / "bad.json"
        bad_file.write_text(json.dumps({"rules": [{"rule_no": "R-X-99", "tier": "L9"}]}), encoding="utf-8")
        assert other.import_rules(bad_file)["errors"] == 1
        with pytest.raises(ValueError):  # 文件里没有 rules 列表
            other.import_rules(_write(tmp_path, {"nope": 1}))
    finally:
        other_db.close_all()

    assert synced.delete_rule("R-TW-90", operator=OP) is True
    assert synced.get_rule("R-TW-90") is None and synced.repo.count("rule_test_case", "rule_no = 'R-TW-90'") == 0
    with pytest.raises(ValueError, match="预置规则不能删除"):
        synced.delete_rule("R-TW-01")


def _write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "no-rules.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_user_files_survive_database_rebuild(synced, pack, paths, tmp_path):
    synced.save_rule({**synced.get_rule("R-TW-01").model_dump(), "severity": "提示"}, operator=OP)
    rebuilt_db = Database(tmp_path / "rebuilt" / "chartproof.db")
    migrate(rebuilt_db)
    try:
        rebuilt = RuleService(Repo(rebuilt_db), paths)
        rebuilt.sync_presets(pack)
        assert rebuilt.get_rule("R-TW-01").severity == "提示", "数据库重建后，数据目录里的用户规则文件应重新套用"
        (paths.user_rules_dir / "R-BAD-99.json").write_text("{bad json", encoding="utf-8")
        rebuilt.apply_user_files()
        assert any("R-BAD-99.json" in e for e in rebuilt.load_errors)
    finally:
        rebuilt_db.close_all()


# ------------------------------------------------------------------ 两层台账
def test_ledger_two_levels(synced, pack):
    data = synced.ledger()
    assert len(data.types) == 94 and len(data.rules) == len(pack.rules)
    assert set(data.by_doc_type()) == {d["code"] for d in pack.doc_types}

    type3 = next(t for t in data.types if t.no == 3)
    assert "R-TW-01" in {r.rule_no for r in type3.rules} and type3.coverage == COVERAGE_AUTO and type3.effective_tier == "L1"
    pain = next(t for t in data.types if t.no == 1)
    assert {"R-TW-03", "R-TW-04"} <= {r.rule_no for r in pain.rules}, "一种问题类型下挂多条规则"
    assert "R-TW-03" in {r.rule_no for t in data.types if t.no == 73 for r in t.rules}, "一条规则对应多个问题类型"
    assert "TW-04" in " ".join(pain.manual_items), "勾选表里覆盖该项的条目应带出"

    for t in data.types:
        if not t.rules:
            assert t.coverage == COVERAGE_NONE and t.effective_tier == "L3"
        if t.effective_tier == "L1":
            assert any(r.tier == "L1" and r.active for r in t.rules)
    summary = data.summary()
    assert sum(summary["types_by_coverage"].values()) == 94
    assert summary["rules_pending_confirm"] == len(pack.rules), "科室确认前所有规则都是“待科室确认”"
    assert len(data.quality_standards) == 95 and summary["quality_standards"] == 95
    assert summary["quality_standards_by_disposition"] == {"mapped": 19, "candidate": 20, "manual": 22, "out_of_scope": 34}
    rule_nos = {r.rule_no for r in data.rules}
    for s in data.quality_standards:
        assert set(s["rule_nos"]) <= rule_nos, s["id"]
        assert s["note"], s["id"]
        if s["disposition"] == "mapped":
            assert s["rule_nos"], s["id"]

    csv_path = synced.export_ledger(synced.paths.exports_dir / "ledger.csv")
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        lines = list(csv.reader(f))
    assert len(lines) == 95 and lines[0][:3] == ["序号", "文书", "问题类型"] and lines[3][0] == "3"


def test_ledger_reflects_disabled_rules(synced):
    synced.set_rule_flags("R-DC-02", enabled=False, operator=OP)
    type59 = next(t for t in synced.ledger().types if t.no == 59)
    assert type59.coverage == COVERAGE_DISABLED and type59.effective_tier == "L3"


def test_export_ledger_formats(synced, tmp_path):
    xlsx = synced.export_ledger(tmp_path / "台账.xlsx")
    from openpyxl import load_workbook

    wb = load_workbook(xlsx)
    assert wb.sheetnames == ["问题类型-规则映射", "规则台账", "测试用例", "质量评价标准", "说明"]
    assert wb["问题类型-规则映射"].max_row == 95
    header = [c.value for c in wb["规则台账"][1]]
    assert header[:6] == ["规则编号", "规则名称", "问题类型", "规则族", "适用文书", "模板版本"] and header[-2:] == ["关联测试用例", "用例通过情况"]
    assert wb["规则台账"].max_row == len(synced.rules()) + 1
    assert wb["质量评价标准"].max_row == 96

    js = json.loads(synced.export_ledger(tmp_path / "台账.json").read_text(encoding="utf-8"))
    assert js["format"] == "chartproof-ledger" and len(js["types"]) == 94 and js["summary"]["problem_types"] == 94
    assert len(js["quality_standards"]) == 95 and js["quality_standards"][0]["id"] == "QS-01"
    with pytest.raises(ValueError):
        synced.export_ledger(tmp_path / "台账.docx")


def test_problem_type_can_be_added_and_edited(synced):
    no = synced.save_problem_type({"doc_type_code": "TW", "name": "测试新增问题类型", "tier": "L2"}, operator=OP)
    assert no == 95
    row = synced.repo.get("problem_type", 95)
    assert row["name"] == "测试新增问题类型" and row["user_modified"] == 1 and row["confirmation_status"] == "待科室确认"
    assert synced.save_problem_type({"no": 95, "name": "测试改名", "count": 3}, operator=OP) == 95
    assert synced.repo.get("problem_type", 95)["name"] == "测试改名" and synced.repo.get("problem_type", 95)["count"] == 3
    assert len(synced.ledger().types) == 95
    with pytest.raises(ValueError):
        synced.save_problem_type({"name": "缺文书类型"})


def test_corrupt_rule_row_is_reported_not_fatal(synced, repo):
    row_id = repo.find("rule", "rule_no = 'R-TW-01'")["id"]
    repo.update("rule", row_id, {"condition_json": "{不是合法 JSON"})
    rules = synced.rules()
    assert len(rules) == 74 and "R-TW-01" not in {r.rule_no for r in rules}
    assert any("R-TW-01" in e and "结构校验失败" in e for e in synced.load_errors)


def test_rule_without_writing_operator_still_logs(synced):
    synced.set_rule_flags("R-TW-03", enabled=False)
    log = synced.audit.list(action_type="rule_change", object_id="R-TW-03")[0]
    assert log["operator_name"] == "（未选择操作人）"

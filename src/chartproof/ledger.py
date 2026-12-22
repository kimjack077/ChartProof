"""规则台账与规则维护（V7 FR-21、FR-22、FR-27、6.5～6.8）。

- 预置同步：预置的文书类型、问题类型、勾选表、词典、规则入库；用户改过的条目升级时不覆盖；
- 规则维护：新增、修改（递增版本并保存旧版本快照、变更差异、修改人和时间）、启停、确认状态、恢复预置、导入导出；
- 测试用例：为每条自动规则生成标准用例、入库、运行并记录期望/实际/差异原因；
- 两层台账：第一层 94 类问题类型，第二层具体规则，多对多；逐项给出“可自动查 / 仅辅助提示 / 仍需人工查 / 暂无可执行规则”。
"""

from __future__ import annotations

import csv
import logging
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from chartproof.config import AppPaths
from chartproof.core.rules.context import DictionarySet
from chartproof.core.rules.engine import RuleEngine
from chartproof.core.rules.model import Rule
from chartproof.core.rules.stdcases import StdCase, standard_cases
from chartproof.core.rules.testcases import run_test_case_detail
from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.presets import QUALITY_DISPOSITION_LABELS, QUALITY_DISPOSITIONS, PresetPack
from chartproof.services.audit import RULE_CHANGE, RULE_TEST, AuditLog
from chartproof.util import json_dumps, json_loads, now_iso, read_json, write_json_atomic

log = logging.getLogger(__name__)

RULE_FILE_FORMAT = "chartproof-rule"

RULE_FIELD_LABELS = {
    "rule_no": "规则编号",
    "name": "规则名称",
    "problem_types": "问题类型",
    "rule_family": "规则族",
    "doc_types": "适用文书",
    "template_versions": "模板版本",
    "tier": "自动化层级",
    "output_kind": "输出形态",
    "severity": "严重程度",
    "premise": "触发前提",
    "requires_profile": "依赖病例概况",
    "profile_when": "概况适用条件",
    "required_fields": "所需字段",
    "condition": "判定条件",
    "params": "参数",
    "locator": "原文定位方式",
    "message": "提示语",
    "suggestion": "修改建议",
    "quality": "质量要求",
    "exceptions": "例外条件",
    "ai_assist": "大模型辅助",
    "ai_instruction": "检查指令",
    "confirmation_status": "确认状态",
    "basis": "依据来源",
    "owner": "负责人",
    "enabled": "启用",
    "draft": "草稿",
    "version": "版本",
}

COVERAGE_AUTO = "可自动查"
COVERAGE_HINT = "仅辅助提示"
COVERAGE_MANUAL = "仍需人工查"
COVERAGE_NONE = "暂无可执行规则"
COVERAGE_DISABLED = "规则已停用，仍需人工查"
TIER_LABELS = {"L1": "L1 自动判定", "L2": "L2 辅助提示", "L3": "L3 仅人工检查"}


def coverage_of(tiers: set[str]) -> tuple[str, str]:
    """按所挂规则的层级给出 (覆盖情况, 实际层级)。"""
    if "L1" in tiers:
        return (f"{COVERAGE_AUTO}＋辅助提示" if "L2" in tiers else COVERAGE_AUTO), "L1"
    if "L2" in tiers:
        return COVERAGE_HINT, "L2"
    if "L3" in tiers:
        return COVERAGE_MANUAL, "L3"
    return COVERAGE_NONE, "L3"


@dataclass
class SyncStats:
    inserted: dict[str, int] = field(default_factory=dict)
    updated: dict[str, int] = field(default_factory=dict)
    kept: dict[str, int] = field(default_factory=dict)
    changed_rules: set[str] = field(default_factory=set)

    def summary(self) -> str:
        total = lambda d: sum(d.values())  # noqa: E731
        return f"预置同步：新增 {total(self.inserted)}，更新 {total(self.updated)}，保留用户修改 {total(self.kept)}"


@dataclass
class TestStat:
    total: int = 0
    passed: int = 0
    failed: int = 0

    @property
    def ok(self) -> bool | None:
        """None 表示尚无可用的运行结果。"""
        if self.total == 0 or self.passed + self.failed < self.total:
            return None
        return self.failed == 0


@dataclass
class CaseResult:
    case_no: str
    rule_no: str
    case_type: str
    title: str
    expected: str
    actual: str
    passed: bool
    diff_reason: str = ""


@dataclass
class LedgerType:
    no: int
    doc_type_code: str
    doc_type_name: str
    name: str
    count: int
    pct: float
    batches: int
    tier: str  # 预置的初拟层级（待科室确认）
    effective_tier: str  # 按现有启用规则的实际自动化程度
    coverage: str
    confirmation_status: str
    examples: list[str]
    note: str
    rules: list[Rule] = field(default_factory=list)
    manual_items: list[str] = field(default_factory=list)  # 现场勾选表里覆盖该项的条目


@dataclass
class Ledger:
    types: list[LedgerType]
    rules: list[Rule]
    stats: dict[str, TestStat] = field(default_factory=dict)
    user_modified: set[str] = field(default_factory=set)
    quality_standards: list[dict[str, Any]] = field(default_factory=list)

    def stat(self, rule_no: str) -> TestStat:
        return self.stats.get(rule_no, TestStat())

    def by_doc_type(self) -> dict[str, list[LedgerType]]:
        out: dict[str, list[LedgerType]] = {}
        for t in self.types:
            out.setdefault(t.doc_type_code, []).append(t)
        return out

    def summary(self) -> dict[str, Any]:
        def n(prefix: str) -> int:
            return sum(1 for t in self.types if t.coverage.startswith(prefix))

        return {
            "problem_types": len(self.types),
            "rules": len(self.rules),
            "rules_active": sum(1 for r in self.rules if r.active),
            "rules_by_tier": {tier: sum(1 for r in self.rules if r.tier == tier) for tier in ("L1", "L2", "L3")},
            "types_by_coverage": {
                COVERAGE_AUTO: n(COVERAGE_AUTO),
                COVERAGE_HINT: n(COVERAGE_HINT),
                COVERAGE_MANUAL: n(COVERAGE_MANUAL) - n(COVERAGE_DISABLED),
                COVERAGE_DISABLED: n(COVERAGE_DISABLED),
                COVERAGE_NONE: n(COVERAGE_NONE),
            },
            "types_with_rules": sum(1 for t in self.types if t.rules),
            "types_auto": sum(1 for t in self.types if t.effective_tier == "L1" and not t.coverage.startswith(COVERAGE_DISABLED)),
            "types_pending_confirm": sum(1 for t in self.types if t.confirmation_status != "已确认"),
            "rules_pending_confirm": sum(1 for r in self.rules if r.confirmation_status != "已确认"),
            "tests_total": sum(s.total for s in self.stats.values()),
            "tests_failed": sum(s.failed for s in self.stats.values()),
            "tests_not_run": sum(1 for s in self.stats.values() if s.ok is None and s.total),
            "rules_without_tests": [r.rule_no for r in self.rules if r.tier != "L3" and self.stat(r.rule_no).total == 0],
            "rules_tests_failing": sorted(rule_no for rule_no, s in self.stats.items() if s.failed),
            "quality_standards": len(self.quality_standards),
            "quality_standards_by_disposition": {
                d: sum(1 for s in self.quality_standards if s["disposition"] == d) for d in QUALITY_DISPOSITIONS
            },
        }


def bump_version(version: str, major: bool = False) -> str:
    """版本号递增：一般修改加小位；科室确认后加大位（整数位即确认过的版次）。"""
    parts = (version or "").split(".")
    try:
        major_no, minor_no = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        major_no, minor_no = 0, 0  # 空值或无法解析的版本从 0.0 起算
    return f"{major_no + 1}.0" if major else f"{major_no}.{minor_no + 1}"


def _short(value: Any, limit: int = 40) -> str:
    text = json_dumps(value) if isinstance(value, (list, dict)) or value is None or isinstance(value, bool) else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def rule_diff(old: Rule, new: Rule) -> str:
    """两版规则的变更差异（中文，写入版本记录与操作日志）。"""
    a, b = old.model_dump(mode="json"), new.model_dump(mode="json")
    skip = {"version", "preset_version", "test_cases"}
    changes = []
    for key in [*a, *(k for k in b if k not in a)]:
        if key in skip or a.get(key) == b.get(key):
            continue
        changes.append(f"{RULE_FIELD_LABELS.get(key, key)}：{_short(a.get(key))} → {_short(b.get(key))}")
    return "；".join(changes)


def explain_difference(expected: str, run) -> str:
    """用例不符时的差异原因（中文）。"""
    status, reason = run.status, run.reason
    if status == "error":
        return f"执行失败：{reason}"
    if expected in ("hit", "hint") and status == "skipped":
        return f"前提不满足或字段缺失：{reason}"
    if expected in ("hit", "hint") and status == "needs_review":
        return f"转为复核而未判定：{reason}"
    if expected == "miss" and status in ("hit", "hint"):
        return "不应命中却条件成立：" + ("；".join(run.messages[:2]) or "请核对阈值或条件")
    if expected == "miss" and status == "needs_review":
        return f"应为未命中却转为复核：{reason}"
    if expected == "skipped" and status != "skipped":
        return f"应跳过却得到“{status}”：{reason or '、'.join(run.messages[:1])}"
    return f"期望“{expected}”，实际“{status}”"


class RuleService:
    def __init__(self, repo: Repo, paths: AppPaths | None = None):
        self.repo = repo
        self.paths = paths
        self.audit = AuditLog(repo)
        self.load_errors: list[str] = []  # 启动时加载失败的条目及原因，由界面提示

    # ------------------------------------------------------------------ 读取
    def rules(self, *, include_inactive: bool = True) -> list[Rule]:
        """全部规则（按编号排序），并填入关联测试用例编号；个别行损坏时跳过并记入 load_errors。"""
        self.load_errors = []
        case_nos: dict[str, list[str]] = {}
        for row in self.repo.list("rule_test_case", "case_no IS NOT NULL", order="id"):
            case_nos.setdefault(row["rule_no"], []).append(row["case_no"])
        out: list[Rule] = []
        for row in self.repo.list("rule", "1=1" if include_inactive else "enabled = 1 AND draft = 0", order="rule_no"):
            try:
                rule = Rule.from_row(row)
            except (ValidationError, TypeError, ValueError, KeyError) as exc:
                reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) and exc.errors() else f"{type(exc).__name__}: {exc}"
                self.load_errors.append(f"规则 {row.get('rule_no')}（数据库 id={row.get('id')}）结构校验失败：{reason}")
                log.error("规则行损坏，已跳过: %s", row.get("rule_no"))
                continue
            rule.test_cases = case_nos.get(rule.rule_no, [])
            out.append(rule)
        return out

    def get_rule(self, rule_no: str) -> Rule | None:
        return next((r for r in self.rules() if r.rule_no == rule_no), None)

    def active_rules(self) -> list[Rule]:
        return self.rules(include_inactive=False)

    def rule_versions(self, rule_no: str) -> list[dict[str, Any]]:
        """某规则各版本的快照（新的在前，含当前版本）。预置规则首次同步时没有快照，这里补上。"""
        row = self.repo.find("rule", "rule_no = ?", (rule_no,))
        if not row:
            return []
        self.ensure_version_snapshot(rule_no)
        versions = self.repo.list("rule_version", "rule_id = ?", (row["id"],), order="id DESC")
        for v in versions:
            v["snapshot"] = _decoded(v.get("snapshot_json"), dict)
        return versions

    def ensure_version_snapshot(self, rule_no: str) -> None:
        """当前版本还没有快照时补一行（预置规则首次同步、或数据库重建后）。"""
        row = self.repo.find("rule", "rule_no = ?", (rule_no,))
        if not row or self.repo.find("rule_version", "rule_id = ? AND version = ?", (row["id"], row["version"])):
            return
        note = "预置规则" if row["preset_version"] else "用户规则"
        self._snapshot(row["id"], Rule.from_row(row), note, Operator(name=row.get("updated_by") or ""), row.get("updated_at") or now_iso())

    def field_labels(self) -> dict[str, str]:
        row = self.repo.find("app_setting", "key = ?", ("field_names",))
        return dict(_decoded((row or {}).get("value_json"), dict))

    def doc_type_labels(self) -> dict[str, str]:
        return {r["code"]: r["name"] for r in self.repo.list("doc_type")}

    def dictionary_set(self) -> DictionarySet:
        return DictionarySet.from_rows(self.repo.list("dictionary", "enabled = 1"))

    def make_engine(self, page_image_fn: Callable[[int | None, int | None], Any] | None = None) -> RuleEngine:
        return RuleEngine(
            dictionaries=self.dictionary_set(), field_labels=self.field_labels(), doc_type_labels=self.doc_type_labels(), page_image_fn=page_image_fn
        )

    def _set_setting(self, key: str, value: Any) -> None:
        payload = {"value_json": value, "updated_at": now_iso()}
        if self.repo.find("app_setting", "key = ?", (key,)):
            self.repo.update("app_setting", key, payload)
        else:
            self.repo.insert("app_setting", {"key": key, **payload})

    # ------------------------------------------------------------------ 预置同步
    def sync_presets(self, pack: PresetPack) -> SyncStats:
        """预置入库。用户改过的条目保留；未改过的条目始终与当前预置保持一致。"""
        stats = SyncStats()
        now = now_iso()
        with self.repo.db.write() as conn:
            for row in pack.doc_types:
                self._sync_row(
                    "doc_type",
                    "code",
                    row["code"],
                    {k: row.get(k) for k in ("code", "abbreviation", "name", "description", "sort_order")} | {"enabled": int(row.get("enabled", 1))},
                    pack.version,
                    conn,
                    stats,
                )
            for row in pack.problem_types:
                self._sync_row(
                    "problem_type",
                    "no",
                    row["no"],
                    {
                        **{k: row.get(k) for k in ("no", "doc_type_code", "name", "count", "pct", "batches", "tier", "confirmation_status")},
                        "examples": json_dumps(row.get("examples") or []),
                        "note": row.get("tier_note"),
                    },
                    pack.version,
                    conn,
                    stats,
                )
            for row in pack.dictionaries:
                key = f"{row['dict_type']}|{row['term']}"
                self._sync_row(
                    "dictionary",
                    "preset_key",
                    key,
                    {
                        "preset_key": key,
                        "dict_type": row["dict_type"],
                        "term": row["term"],
                        "aliases_json": row.get("aliases") or [],
                        "attrs_json": row.get("attrs") or {},
                        "enabled": int(row.get("enabled", 1)),
                        "confirmation_status": row.get("confirmation_status", "待科室确认"),
                        "source": row.get("source"),
                        "note": row.get("note"),
                        "version": int(row.get("version", 1)),
                        "updated_at": now,
                    },
                    pack.version,
                    conn,
                    stats,
                )
            for row in pack.check_items:
                self._sync_row(
                    "check_item",
                    "preset_key",
                    row["id"],
                    {
                        "preset_key": row["id"],
                        "doc_type_code": row["doc_type_code"],
                        "seq": row["seq"],
                        "text": row["text"],
                        "how_to": row.get("how_to"),
                        "problem_types_json": row.get("problem_types") or [],
                        "enabled": 1,
                    },
                    pack.version,
                    conn,
                    stats,
                )
            for row in pack.quality_standards:
                self._sync_row(
                    "quality_standard",
                    "preset_key",
                    row["id"],
                    {
                        "preset_key": row["id"],
                        "standard_no": row["id"],
                        "seq": int(row["seq"]),
                        "category": row["category"],
                        "text": row["text"],
                        "score": row.get("score"),
                        "deduction": row.get("deduction"),
                        "disposition": row["disposition"],
                        "doc_type_code": row.get("doc_type_code"),
                        "rule_nos_json": list(row.get("rule_nos") or []),
                        "note": row.get("note"),
                        "confirmation_status": row.get("confirmation_status") or "待科室确认",
                        "source_row": row.get("source_row"),
                        "enabled": 1,
                    },
                    pack.version,
                    conn,
                    stats,
                )
            for rule in pack.rules:
                if self._sync_row("rule", "rule_no", rule.rule_no, {**rule.to_row(), "updated_at": now}, pack.version, conn, stats):
                    stats.changed_rules.add(rule.rule_no)
        with self.repo.db.write():
            self._set_setting("preset_pack_version", {"version": pack.version, "synced_at": now})
            self._set_setting("field_names", pack.field_names)
        self.regenerate_cases(stats.changed_rules)
        self.apply_user_files()
        return stats

    def _sync_row(self, table: str, key_col: str, key: Any, data: dict[str, Any], version: int, conn, stats: SyncStats) -> bool:
        """按预置键同步一行：没有则新增；用户改过则保留；否则更新为预置内容。返回内容是否发生变化。"""
        existing = conn.execute(f"SELECT * FROM {table} WHERE {key_col} = ?", (key,)).fetchone()
        if existing is None:
            self.repo.insert(table, {**data, "preset_version": version, "user_modified": 0}, conn=conn)
            stats.inserted[table] = stats.inserted.get(table, 0) + 1
            return True
        if existing["user_modified"]:
            stats.kept[table] = stats.kept.get(table, 0) + 1
            return False
        self.repo.update(table, existing[Repo.pk(table)], {**data, "preset_version": version}, conn=conn)
        stats.updated[table] = stats.updated.get(table, 0) + 1
        return True

    def apply_user_files(self) -> int:
        """把数据目录里用户修改过的规则文件套用到数据库（数据库重建或升级后仍保留用户修改）。"""
        if self.paths is None:
            return 0
        applied = 0
        for path in sorted(self.paths.user_rules_dir.glob("*.json")):
            try:
                data = read_json(path)
                rule = Rule.model_validate(data["rule"])
            except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
                self.load_errors.append(f"用户规则文件 {path.name} 无法读取：{exc}")
                continue
            row = self.repo.find("rule", "rule_no = ?", (rule.rule_no,))
            file_time = str(data.get("updated_at") or "")
            if row and row["user_modified"] and str(row.get("updated_at") or "") >= file_time:
                continue  # 库里已是该版本或更新
            payload = {**rule.to_row(), "updated_at": file_time or now_iso(), "updated_by": data.get("updated_by"), "user_modified": 1}
            if row is None:
                self.repo.insert("rule", {**payload, "preset_version": 0})
            else:
                self.repo.update("rule", row["id"], payload)
            manual = [
                StdCase(rule.rule_no, c["case_type"], c.get("title") or "人工用例", c.get("spec") or {}, c.get("expected") or "miss", c.get("note") or "", "manual")
                for c in data.get("test_cases") or []
            ]
            self._store_cases(rule.rule_no, manual, rule.version, replace_manual=True)
            applied += 1
        return applied

    # ------------------------------------------------------------------ 测试用例
    def regenerate_cases(self, rule_nos: Iterable[str] | None = None) -> int:
        """生成标准用例。指定规则：删除其自动用例后重建；未指定：只为还没有自动用例的规则补齐。"""
        engine = self.make_engine()
        wanted = set(rule_nos or ())
        count = 0
        for rule in self.rules():
            if rule.tier == "L3" or rule.condition.type == "manual":
                continue
            has_auto = self.repo.count("rule_test_case", "rule_no = ? AND source = 'auto'", (rule.rule_no,)) > 0
            if has_auto and rule.rule_no not in wanted:
                continue
            count += self._store_cases(rule.rule_no, standard_cases(rule, engine.dictionaries), rule.version, replace_auto=has_auto)
        return count

    def _store_cases(self, rule_no: str, cases: list[StdCase], version: str, *, replace_auto: bool = False, replace_manual: bool = False) -> int:
        with self.repo.db.write() as conn:
            if replace_auto:
                conn.execute("DELETE FROM rule_test_case WHERE rule_no = ? AND source = 'auto'", (rule_no,))
            if replace_manual:
                conn.execute("DELETE FROM rule_test_case WHERE rule_no = ? AND source = 'manual'", (rule_no,))
            for case in cases:
                self.repo.insert(
                    "rule_test_case",
                    {
                        "case_no": case.case_no,
                        "rule_no": rule_no,
                        "case_type": case.case_type,
                        "title": case.title,
                        "input_json": case.spec,
                        "expected_result": case.expected,
                        "note": case.note,
                        "version": version,
                        "source": case.source,
                        "updated_at": now_iso(),
                    },
                    conn=conn,
                )
        return len(cases)

    def cases_of(self, rule_no: str) -> list[dict[str, Any]]:
        return [{**row, "spec": _decoded(row.get("input_json"), dict)} for row in self.repo.list("rule_test_case", "rule_no = ?", (rule_no,), order="id")]

    def add_case(self, rule_no: str, case: dict[str, Any]) -> str:
        """人工补充用例（如特殊的例外情形）。"""
        rule = self.get_rule(rule_no)
        if rule is None:
            raise KeyError(f"规则不存在：{rule_no}")
        case_type = str(case.get("case_type") or "manual").replace(" ", "_")
        case_no = str(case.get("case_no") or f"TC-{rule_no}-{case_type}")
        if self.repo.find("rule_test_case", "case_no = ?", (case_no,)):
            case_no += f"-{now_iso()[11:19].replace(':', '')}"  # 同类用例已有多个时加时间后缀
        new_case = StdCase(
            rule_no, case_type, str(case.get("title") or "人工用例"), dict(case.get("spec") or {}), str(case.get("expected") or "miss"), str(case.get("note") or ""), "manual", case_id=case_no
        )
        self._store_cases(rule_no, [new_case], rule.version)
        return case_no

    def delete_case(self, case_id: int) -> None:
        row = self.repo.get("rule_test_case", case_id)
        if row and row.get("source") == "auto":
            raise ValueError("标准用例由规则自动生成，不能单独删除；可修改规则参数后重新生成")
        self.repo.delete("rule_test_case", case_id)

    def run_tests(self, rule_nos: Iterable[str] | None = None, *, operator: Operator | None = None) -> list[CaseResult]:
        """运行用例并把期望/实际/差异原因写回用例记录。未指定规则时运行全部。"""
        engine = self.make_engine()
        wanted = set(rule_nos) if rule_nos is not None else None
        results: list[CaseResult] = []
        for rule in self.rules():
            if wanted is not None and rule.rule_no not in wanted:
                continue
            for row in self.repo.list("rule_test_case", "rule_no = ?", (rule.rule_no,), order="id"):
                run = run_test_case_detail(engine, rule, _decoded(row.get("input_json"), dict))
                passed = run.status == row["expected_result"]
                reason = "" if passed else explain_difference(row["expected_result"], run)
                self.repo.update(
                    "rule_test_case",
                    row["id"],
                    {"actual_result": run.status, "passed": int(passed), "diff_reason": reason, "version": rule.version, "updated_at": now_iso()},
                )
                results.append(CaseResult(row["case_no"] or f"#{row['id']}", rule.rule_no, row["case_type"], row.get("title") or "", row["expected_result"], run.status, passed, reason))
        failed = [r for r in results if not r.passed]
        if operator is not None and operator.is_set:
            self.audit.record(
                RULE_TEST,
                operator=operator,
                object_type="rule_set",
                detail={"scope": "全部规则" if wanted is None else "、".join(sorted(wanted)), "total": len(results), "failed": len(failed), "failed_cases": [r.case_no for r in failed][:50]},
                result="ok" if not failed else "failed",
            )
        return results

    # ------------------------------------------------------------------ 规则维护
    def save_rule(self, data: dict[str, Any], *, operator: Operator | None = None, change_note: str = "") -> tuple[Rule, list[CaseResult]]:
        """新增或修改规则。修改时递增版本、保存旧版本快照与变更差异、记入操作日志，并重新生成和运行标准用例。"""
        incoming = Rule.model_validate(data)  # 结构不合格直接抛 ValidationError，由调用方提示
        operator = operator or Operator(name="")
        row = self.repo.find("rule", "rule_no = ?", (incoming.rule_no,))
        now = now_iso()
        if row is None:
            rule = incoming.model_copy(update={"version": "0.1", "preset_version": 0})
            diff = "新建"
        else:
            old = Rule.from_row(row)
            diff = rule_diff(old, incoming)
            if not diff:
                return old, []
            self.ensure_version_snapshot(incoming.rule_no)  # 改动之前，先保证旧版本有快照可回看
            newly_confirmed = old.confirmation_status != "已确认" and incoming.confirmation_status == "已确认"
            rule = incoming.model_copy(update={"version": bump_version(old.version, newly_confirmed), "preset_version": old.preset_version})
            self._snapshot(row["id"], rule, "；".join(x for x in (change_note, diff) if x), operator, now)
        payload = {**rule.to_row(), "updated_at": now, "updated_by": operator.name or None, "user_modified": 1}
        if row is None:
            rule_id = self.repo.insert("rule", payload)
            self._snapshot(rule_id, rule, change_note or "新建", operator, now)
        else:
            self.repo.update("rule", row["id"], payload)
        self._store_cases(rule.rule_no, standard_cases(rule, self.dictionary_set()), rule.version, replace_auto=True)
        results = self.run_tests([rule.rule_no])
        self.write_rule_file(rule)
        self.audit.record(
            RULE_CHANGE,
            operator=operator,
            object_type="rule",
            object_id=rule.rule_no,
            detail={"name": rule.name, "version": rule.version, "change": diff, "note": change_note, "tests_failed": sum(1 for r in results if not r.passed)},
        )
        return rule, results

    def _snapshot(self, rule_id: int, rule: Rule, note: str, operator: Operator, now: str) -> None:
        """保存某个版本的完整快照：每改一次存一行，说明写本版本相对上一版改了什么。"""
        self.repo.insert(
            "rule_version",
            {"rule_id": rule_id, "version": rule.version, "snapshot_json": rule.model_dump(mode="json"), "change_note": note, "changed_by": operator.name, "changed_at": now},
        )

    def set_rule_flags(
        self,
        rule_no: str,
        *,
        enabled: bool | None = None,
        draft: bool | None = None,
        confirmation_status: str | None = None,
        owner: str | None = None,
        operator: Operator | None = None,
        note: str = "",
    ) -> Rule:
        """启用/停用、草稿/转正、确认状态、负责人。启停和草稿不递增版本；确认状态与负责人的变化保存版本快照。"""
        rule = self.get_rule(rule_no)
        if rule is None:
            raise KeyError(f"规则不存在：{rule_no}")
        operator = operator or Operator(name="")
        changes: dict[str, Any] = {}
        labels: list[str] = []
        if enabled is not None and enabled != rule.enabled:
            changes["enabled"] = int(enabled)
            labels.append("启用" if enabled else "停用")
        if draft is not None and draft != rule.draft:
            changes["draft"] = int(draft)
            labels.append("转为草稿" if draft else "草稿转正")
        if confirmation_status is not None and confirmation_status != rule.confirmation_status:
            changes["confirmation_status"] = confirmation_status
            labels.append(f"确认状态改为“{confirmation_status}”")
        if owner is not None and owner != rule.owner:
            changes["owner"] = owner
            labels.append(f"负责人改为“{owner}”")
        if not changes:
            return rule
        row = self.repo.find("rule", "rule_no = ?", (rule_no,))
        now = now_iso()
        if "confirmation_status" in changes or "owner" in changes:
            self.ensure_version_snapshot(rule_no)
            changes["version"] = bump_version(rule.version, changes.get("confirmation_status") == "已确认")
            self._snapshot(row["id"], rule.model_copy(update=changes), "；".join(x for x in (*labels, note) if x), operator, now)
        changes.update(updated_at=now, updated_by=operator.name or None, user_modified=1)
        self.repo.update("rule", row["id"], changes)
        self.audit.record(RULE_CHANGE, operator=operator, object_type="rule", object_id=rule_no, detail={"name": rule.name, "changes": labels, "note": note})
        updated = self.get_rule(rule_no)
        self.write_rule_file(updated)
        return updated

    def restore_preset(self, rule_no: str, pack: PresetPack, operator: Operator | None = None) -> Rule | None:
        """放弃用户修改，恢复为预置规则（恢复前的用户版本留作快照）。"""
        preset = pack.rule_by_no(rule_no)
        row = self.repo.find("rule", "rule_no = ?", (rule_no,))
        if preset is None or row is None:
            return None
        operator = operator or Operator(name="")
        now = now_iso()
        self.ensure_version_snapshot(rule_no)
        if row["user_modified"]:
            previous = Rule.from_row(row)
            self._snapshot(row["id"], preset, f"恢复为预置内容（此前为用户版本 {previous.version}）", operator, now)
        self.repo.update("rule", row["id"], {**preset.to_row(), "updated_at": now, "updated_by": None, "user_modified": 0, "preset_version": pack.version})
        self._remove_rule_file(rule_no)
        self._store_cases(rule_no, standard_cases(preset, self.dictionary_set()), preset.version, replace_auto=True)
        self.run_tests([rule_no])
        self.audit.record(RULE_CHANGE, operator=operator, object_type="rule", object_id=rule_no, detail={"name": preset.name, "action": "恢复预置", "version": preset.version})
        return self.get_rule(rule_no)

    def delete_rule(self, rule_no: str, operator: Operator | None = None) -> bool:
        """删除用户新增的规则。预置规则不能删除，只能停用或恢复预置。"""
        row = self.repo.find("rule", "rule_no = ?", (rule_no,))
        if row is None:
            return False
        if row.get("preset_version"):
            raise ValueError("预置规则不能删除；可停用，或恢复为预置内容")
        with self.repo.db.write() as conn:
            conn.execute("DELETE FROM rule_version WHERE rule_id = ?", (row["id"],))
            conn.execute("DELETE FROM rule_test_case WHERE rule_no = ?", (rule_no,))
            conn.execute("DELETE FROM rule WHERE id = ?", (row["id"],))
        self._remove_rule_file(rule_no)
        self.audit.record(RULE_CHANGE, operator=operator, object_type="rule", object_id=rule_no, detail={"action": "删除", "name": row["name"]})
        return True

    # ------------------------------------------------------------------ 规则文件（数据目录）
    def rule_file(self, rule_no: str) -> Path | None:
        return None if self.paths is None else self.paths.user_rules_dir / f"{rule_no}.json"

    def write_rule_file(self, rule: Rule) -> None:
        """用户修改过的规则同时存一份到数据目录（升级、重装时不丢）。"""
        path = self.rule_file(rule.rule_no)
        if path is None:
            return
        row = self.repo.find("rule", "rule_no = ?", (rule.rule_no,)) or {}
        write_json_atomic(
            path,
            {
                "format": RULE_FILE_FORMAT,
                "updated_by": row.get("updated_by"),
                "updated_at": row.get("updated_at"),
                "rule": rule.model_dump(mode="json"),
                "test_cases": [_case_payload(c) for c in self.cases_of(rule.rule_no) if c.get("source") == "manual"],
            },
        )

    def _remove_rule_file(self, rule_no: str) -> None:
        path = self.rule_file(rule_no)
        if path is not None and path.exists():
            path.unlink()

    # ------------------------------------------------------------------ 导入导出
    def export_rules(self, path: str | Path, rule_nos: Iterable[str] | None = None) -> Path:
        """导出规则文件（JSON / YAML，含全部用例），用于备份和迁移。"""
        path = Path(path)
        wanted = set(rule_nos) if rule_nos is not None else None
        payload = {
            "format": "chartproof-rules",
            "exported_at": now_iso(),
            "rules": [{**r.model_dump(mode="json"), "test_cases": [_case_payload(c) for c in self.cases_of(r.rule_no)]} for r in self.rules() if wanted is None or r.rule_no in wanted],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() in (".yaml", ".yml"):
            import yaml

            path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
        else:
            write_json_atomic(path, payload)
        return path

    def import_rules(self, path: str | Path, *, operator: Operator | None = None, overwrite: bool = False) -> dict[str, int]:
        """导入规则文件。overwrite=False 时已存在的规则保持不变。返回 created/updated/skipped/errors。"""
        path = Path(path)
        if path.suffix.lower() in (".yaml", ".yml"):
            import yaml

            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        else:
            data = read_json(path)
        items = data.get("rules") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("规则文件里没有 rules 列表")
        stats = {"created": 0, "updated": 0, "skipped": 0, "errors": 0}
        for item in items:
            label = item.get("rule_no") if isinstance(item, dict) else "?"
            try:
                payload = {k: v for k, v in item.items() if k != "test_cases"}
                exists = self.repo.find("rule", "rule_no = ?", (str(payload.get("rule_no")),)) is not None
                if exists and not overwrite:
                    stats["skipped"] += 1
                    continue
                rule, _ = self.save_rule(payload, operator=operator, change_note="导入规则文件")
                manual = [
                    StdCase(rule.rule_no, c["case_type"], c.get("title") or "人工用例", c.get("spec") or {}, c.get("expected") or "miss", c.get("note") or "", "manual")
                    for c in item.get("test_cases") or []
                    if c.get("source") == "manual"
                ]
                if manual:
                    self._store_cases(rule.rule_no, manual, rule.version)
                stats["updated" if exists else "created"] += 1
            except (ValidationError, ValueError, KeyError, TypeError, AttributeError) as exc:
                stats["errors"] += 1
                log.warning("导入规则失败 %s: %s", label, exc)
        return stats

    # ------------------------------------------------------------------ 问题类型
    def save_problem_type(self, data: dict[str, Any], operator: Operator | None = None) -> int:
        """新增或修改问题类型说明（FR-21）。序号缺省时接着已有最大序号编排。"""
        existing = self.repo.get("problem_type", data["no"]) if data.get("no") is not None else None
        no = data.get("no") if data.get("no") is not None else int(self.repo.scalar("SELECT MAX(no) FROM problem_type") or 0) + 1
        base = existing or {}
        payload = {
            "no": no,
            "doc_type_code": data.get("doc_type_code") or base.get("doc_type_code"),
            "name": data.get("name") or base.get("name"),
            "count": int(data.get("count", base.get("count") or 0)),
            "pct": float(data.get("pct", base.get("pct") or 0)),
            "batches": int(data.get("batches", base.get("batches") or 0)),
            "examples": json_dumps(data.get("examples", json_loads(base.get("examples"), []))),
            "tier": data.get("tier") or base.get("tier") or "L3",
            "confirmation_status": data.get("confirmation_status") or base.get("confirmation_status") or "待科室确认",
            "note": data.get("note", base.get("note")),
            "user_modified": 1,
        }
        if not payload["name"] or not payload["doc_type_code"]:
            raise ValueError("问题类型必须有名称和所属文书类型")
        if existing:
            self.repo.update("problem_type", no, payload)
        else:
            self.repo.insert("problem_type", {**payload, "preset_version": 0})
        self.audit.record(RULE_CHANGE, operator=operator, object_type="problem_type", object_id=no, detail={"name": payload["name"], "tier": payload["tier"]})
        return no

    # ------------------------------------------------------------------ 两层台账
    def quality_standards(self) -> list[dict[str, Any]]:
        """质量评价标准台账（95 项）：原文、分值、处置方式、映射规则与说明。"""
        rules = {r.rule_no: r for r in self.rules()}
        doc_names = self.doc_type_labels()
        out: list[dict[str, Any]] = []
        for row in self.repo.list("quality_standard", "enabled = 1", order="seq"):
            rule_nos = _decoded(row.get("rule_nos_json"), list)
            out.append(
                {
                    "id": row["preset_key"] or row["standard_no"],
                    "seq": int(row["seq"]),
                    "category": row["category"],
                    "text": row["text"],
                    "score": row.get("score"),
                    "deduction": row.get("deduction"),
                    "disposition": row["disposition"],
                    "disposition_label": QUALITY_DISPOSITION_LABELS.get(row["disposition"], row["disposition"]),
                    "doc_type_code": row.get("doc_type_code"),
                    "doc_type_name": doc_names.get(row.get("doc_type_code"), row.get("doc_type_code") or ""),
                    "rule_nos": rule_nos,
                    "rules": [
                        {"rule_no": no, "name": rules[no].name if no in rules else "", "tier": rules[no].tier if no in rules else ""}
                        for no in rule_nos
                    ],
                    "note": row.get("note") or "",
                    "confirmation_status": row.get("confirmation_status") or "待科室确认",
                    "source_row": row.get("source_row"),
                }
            )
        return out

    def ledger(self) -> Ledger:
        rules = self.rules()
        doc_names = self.doc_type_labels()
        stats: dict[str, TestStat] = {}
        for row in self.repo.query("SELECT rule_no, COUNT(*) AS n, SUM(passed = 1) AS ok, SUM(passed = 0) AS bad FROM rule_test_case GROUP BY rule_no"):
            stats[row["rule_no"]] = TestStat(int(row["n"] or 0), int(row["ok"] or 0), int(row["bad"] or 0))
        user_modified = {r["rule_no"] for r in self.repo.list("rule", "user_modified = 1")}
        by_type: dict[int, list[Rule]] = {}
        for rule in rules:
            for no in rule.problem_types:
                by_type.setdefault(no, []).append(rule)
        manual_items: dict[int, list[str]] = {}
        for item in self.repo.list("check_item", "enabled = 1", order="doc_type_code, seq"):
            for no in _decoded(item.get("problem_types_json"), list):
                manual_items.setdefault(no, []).append(f"{item['preset_key']} {item['text']}")
        types: list[LedgerType] = []
        for row in self.repo.list("problem_type", order="no"):
            attached = sorted(by_type.get(row["no"], []), key=lambda r: (r.tier, r.rule_no))
            active = {r.tier for r in attached if r.active}
            coverage, effective = coverage_of(active)
            if attached and not active:
                coverage = COVERAGE_DISABLED
            types.append(
                LedgerType(
                    no=row["no"],
                    doc_type_code=row["doc_type_code"],
                    doc_type_name=doc_names.get(row["doc_type_code"], row["doc_type_code"]),
                    name=row["name"],
                    count=row.get("count") or 0,
                    pct=row.get("pct") or 0,
                    batches=row.get("batches") or 0,
                    tier=row.get("tier") or "L3",
                    effective_tier=effective,
                    coverage=coverage,
                    confirmation_status=row.get("confirmation_status") or "待科室确认",
                    examples=json_loads(row.get("examples"), []),
                    note=row.get("note") or "",
                    rules=attached,
                    manual_items=manual_items.get(row["no"], []),
                )
            )
        for t in types:
            if not t.rules and not t.manual_items:
                # 既无规则也不在现场勾选表里的类型（如“其他记录问题”“错别字”）：按问题类型自动补一条人工检查项
                t.manual_items = [f"{t.doc_type_code}-P{t.no:02d} {t.name}（通读全文人工核对）"]
        return Ledger(types=types, rules=rules, stats=stats, user_modified=user_modified, quality_standards=self.quality_standards())

    def export_ledger(self, path: str | Path, *, fmt: str | None = None) -> Path:
        """导出台账：xlsx（映射表 + 规则台账 + 测试用例 + 说明）、csv / json（映射表与规则）。"""
        path = Path(path)
        fmt = (fmt or path.suffix.lstrip(".")).lower()
        data = self.ledger()
        path.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "json":
            types = [{**asdict(t), "rules": [r.rule_no for r in t.rules]} for t in data.types]
            write_json_atomic(
                path,
                {
                    "format": "chartproof-ledger",
                    "exported_at": now_iso(),
                    "summary": data.summary(),
                    "types": types,
                    "rules": [r.model_dump(mode="json") for r in data.rules],
                    "quality_standards": data.quality_standards,
                },
            )
            return path
        if fmt == "csv":
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(ledger_mapping_rows(data))
            return path
        if fmt in ("xlsx", "xls"):
            write_ledger_xlsx(path, data, self.cases_of)
            return path
        raise ValueError(f"不支持的导出格式：{fmt}")


def _decoded(value: Any, kind: type) -> Any:
    """仓储读出的 _json 列通常已是对象；万一仍是字符串（如手写 SQL 读出）再解码一次。"""
    if isinstance(value, kind):
        return value
    return json_loads(value, kind())


def _case_payload(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "case_no": case.get("case_no"),
        "case_type": case.get("case_type"),
        "title": case.get("title"),
        "spec": case.get("spec"),
        "expected": case.get("expected_result"),
        "actual": case.get("actual_result"),
        "passed": case.get("passed"),
        "note": case.get("note"),
        "source": case.get("source"),
    }


def quality_standard_rows(data: Ledger) -> list[list[Any]]:
    """《质量评价标准（95 项）—规则映射表》的表格行（含表头）。"""
    rows = [["编号", "序号", "类别", "评价标准原文", "分值", "扣分标准", "处置方式", "对应文书", "对应规则编号", "规则名称", "说明/待确认事项", "确认状态", "来源行"]]
    for s in data.quality_standards:
        score = s.get("score")
        deduction = s.get("deduction")
        rows.append(
            [
                s["id"],
                s["seq"],
                s["category"],
                s["text"],
                int(score) if isinstance(score, float) and score.is_integer() else (score if score is not None else "—"),
                int(deduction) if isinstance(deduction, float) and deduction.is_integer() else (deduction if deduction is not None else "—"),
                s["disposition_label"],
                s.get("doc_type_name") or "—",
                "、".join(s.get("rule_nos") or []) or "—",
                "；".join(f"{r['rule_no']} {r['name']}" for r in s.get("rules") or []) or "—",
                s.get("note") or "—",
                s.get("confirmation_status") or "待科室确认",
                s.get("source_row") or "—",
            ]
        )
    return rows


def ledger_mapping_rows(data: Ledger) -> list[list[Any]]:
    """《94 类问题类型—规则映射表》的表格行（含表头）。"""
    rows = [["序号", "文书", "问题类型", "初拟层级", "覆盖情况", "确认状态", "对应规则编号", "规则名称", "规则层级", "规则状态", "规则版本", "规则确认状态", "依据来源", "人工检查条目"]]
    for t in data.types:
        first = t.rules[0] if t.rules else None
        rows.append(
            [
                t.no,
                t.doc_type_name,
                t.name,
                t.tier,
                t.coverage,
                t.confirmation_status,
                "、".join(r.rule_no for r in t.rules) or "—",
                "；".join(r.name for r in t.rules) or "—",
                "、".join(dict.fromkeys(r.tier for r in t.rules)) or "—",
                "、".join(dict.fromkeys(r.status_label for r in t.rules)) or "—",
                first.version if first else "—",
                "、".join(dict.fromkeys(r.confirmation_status for r in t.rules)) or "—",
                "；".join(f"{r.rule_no}：{r.basis}" for r in t.rules if r.basis) or "—",
                "；".join(t.manual_items) or "—",
            ]
        )
    return rows


def _dump(value: Any) -> str:
    """条件、参数等结构化字段的表格写法；空结构留空。"""
    return json_dumps(value) if isinstance(value, (dict, list)) and value else ""


def rule_table_rows(data: Ledger) -> list[list[Any]]:
    """规则台账全字段表（V7 6.1 的元数据）。"""
    doc_names = {t.doc_type_code: t.doc_type_name for t in data.types}
    rows = [[*(RULE_FIELD_LABELS[k] for k in RULE_FIELD_LABELS if k != "draft"), "关联测试用例", "用例通过情况"]]
    for r in sorted(data.rules, key=lambda x: x.rule_no):
        stat = data.stat(r.rule_no)
        docs = "、".join(doc_names.get(d, d) for d in r.doc_types)
        values = {
            "rule_no": r.rule_no,
            "name": r.name,
            "problem_types": "、".join(map(str, r.problem_types)),
            "rule_family": r.rule_family,
            "doc_types": docs,
            "template_versions": "、".join(r.template_versions),
            "tier": TIER_LABELS.get(r.tier, r.tier),
            "output_kind": r.output_kind,
            "severity": r.severity,
            "premise": r.premise,
            "requires_profile": "、".join(r.requires_profile),
            "profile_when": _dump(r.profile_when),
            "required_fields": "、".join(r.required_fields),
            "condition": _dump(r.condition.model_dump(mode="json")),
            "params": _dump(r.params),
            "locator": _dump(r.locator),
            "message": r.message,
            "suggestion": r.suggestion,
            "quality": _dump(r.quality.model_dump(mode="json")),
            "exceptions": _dump([e.model_dump(mode="json") for e in r.exceptions]),
            "ai_assist": "是" if r.ai_assist else "否",
            "ai_instruction": r.ai_instruction,
            "confirmation_status": r.confirmation_status,
            "basis": r.basis,
            "owner": r.owner,
            "enabled": r.status_label,
            "version": r.version,
        }
        state = "未运行" if stat.ok is None else ("全部通过" if stat.ok else f"{stat.failed} 个未通过")
        rows.append([*values.values(), "、".join(r.test_cases), f"{stat.passed}/{stat.total} {state}"])
    return rows


def write_ledger_xlsx(path: Path, data: Ledger, cases_of: Callable[[str], list[dict[str, Any]]]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    def fill_sheet(ws, rows: list[list[Any]], widths: list[int]) -> None:
        for row in rows:
            ws.append(row)
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="DDEBF7")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        for index, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(index)].width = width
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        ws.freeze_panes = "A2"

    wb = Workbook()
    ws = wb.active
    ws.title = "问题类型-规则映射"
    fill_sheet(ws, ledger_mapping_rows(data), [6, 8, 26, 9, 18, 11, 24, 40, 9, 9, 9, 12, 44, 36])
    ws2 = wb.create_sheet("规则台账")
    fill_sheet(ws2, rule_table_rows(data), [12, 22, 10, 10, 14, 10, 12, 8, 8, 28, 12, 14, 14, 36, 14, 26, 30, 22, 14, 8, 30, 11, 30, 10, 8, 28, 14])
    ws3 = wb.create_sheet("测试用例")
    case_rows = [["规则编号", "用例编号", "用例类型", "标题", "期望结果", "实际结果", "是否通过", "差异原因", "说明"]]
    for rule in sorted(data.rules, key=lambda x: x.rule_no):
        for c in cases_of(rule.rule_no):
            case_rows.append([rule.rule_no, c.get("case_no"), c.get("case_type"), c.get("title"), c.get("expected_result"), c.get("actual_result"), "是" if c.get("passed") == 1 else "否", c.get("diff_reason") or "", c.get("note") or ""])
    fill_sheet(ws3, case_rows, [12, 30, 22, 14, 11, 11, 9, 46, 30])
    ws_std = wb.create_sheet("质量评价标准")
    fill_sheet(ws_std, quality_standard_rows(data), [9, 5, 14, 52, 5, 7, 16, 8, 22, 36, 46, 10, 7])
    ws4 = wb.create_sheet("说明")
    summary = data.summary()
    lines = [
        "ChartProof 规则台账（两层：问题类型 → 规则；另附需求方《护理信息（护理文书）质量评价标准》95 项对照）。层级与参数均为初拟，以科室书面确认版为准。",
        f"问题类型 {summary['problem_types']} 类；规则 {summary['rules']} 条（启用 {summary['rules_active']}）；"
        f"可自动查 {summary['types_by_coverage'][COVERAGE_AUTO]} 类、仅辅助提示 {summary['types_by_coverage'][COVERAGE_HINT]} 类、"
        f"仍需人工查 {summary['types_by_coverage'][COVERAGE_MANUAL]} 类、暂无可执行规则 {summary['types_by_coverage'][COVERAGE_NONE]} 类。",
        "覆盖情况按“启用的规则”计算：有 L1 规则＝可自动查；只有 L2 规则＝仅辅助提示；只有 L3 规则＝仍需人工查。",
        "问题类型与规则是多对多关系；一种问题类型可挂多条规则，一条规则也可对应多个问题类型。",
        "标“待科室确认”的规则默认启用，命中时在界面和打印件中带该标记。",
        "“质量评价标准”工作表：95 项评价标准原文、分值/扣分、处置方式（已映射现有规则 / 候选新增规则 / 仅人工检查 / 不适用或超出范围）及映射规则；候选新增规则本次未启用自动判定。",
        f"导出时间：{now_iso()}",
    ]
    for line in lines:
        ws4.append([line])
    ws4.column_dimensions["A"].width = 110
    wb.save(path)


__all__ = [
    "COVERAGE_AUTO",
    "COVERAGE_DISABLED",
    "COVERAGE_HINT",
    "COVERAGE_MANUAL",
    "COVERAGE_NONE",
    "RULE_FIELD_LABELS",
    "CaseResult",
    "Ledger",
    "LedgerType",
    "RuleService",
    "SyncStats",
    "TIER_LABELS",
    "TestStat",
    "bump_version",
    "coverage_of",
    "explain_difference",
    "ledger_mapping_rows",
    "quality_standard_rows",
    "rule_diff",
    "rule_table_rows",
    "write_ledger_xlsx",
]

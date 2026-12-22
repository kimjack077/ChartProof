"""数据层测试：迁移、仓储读写、事务、并发、备份。"""

from __future__ import annotations

import threading

from chartproof.db import Database, Repo, migrate
from chartproof.db.migrations import column_names, current_version, table_names
from chartproof.db.schema import MIGRATIONS


def test_migrate_creates_all_tables(db):
    names = set(table_names(db))
    expected = {
        "schema_version", "staff", "case_group", "case_identity", "case_profile", "doc_type",
        "doc_template", "template_field", "document", "document_source_history", "document_page",
        "ocr_block", "field_value", "dictionary", "problem_type", "rule", "rule_version",
        "rule_test_case", "rule_run", "issue", "review_item", "check_item", "manual_check_record",
        "expected_document", "ai_call", "task", "operation_log", "issue_action_log", "backup_record",
        "app_setting", "quality_standard",
    }
    missing = expected - names
    assert not missing, f"缺少数据表: {missing}"
    assert current_version(db) == len(MIGRATIONS)


def test_migrate_is_idempotent(tmp_path):
    database = Database(tmp_path / "x.db")
    assert migrate(database) == [v for v, _ in MIGRATIONS]
    assert migrate(database) == []
    database.close_all()


def test_rule_table_has_v7_columns(db):
    cols = set(column_names(db, "rule"))
    for required in (
        "rule_no", "problem_types_json", "rule_family", "doc_types_json", "tier", "output_kind",
        "condition_json", "requires_profile_json", "ai_assist", "ai_instruction", "confirmation_status",
        "enabled", "version", "draft", "locator_json", "profile_when_json",
    ):
        assert required in cols, required
    for required in ("case_no", "source", "passed", "diff_reason"):
        assert required in set(column_names(db, "rule_test_case")), required


def test_repo_json_roundtrip(repo):
    rid = repo.insert(
        "app_setting",
        {"key": "k", "value_json": {"a": [1, 2, {"b": "中文"}], "flag": True}, "updated_at": "2026-01-01T00:00:00"},
    )
    row = repo.get("app_setting", rid)
    assert row["value_json"] == {"a": [1, 2, {"b": "中文"}], "flag": True}


def test_repo_update_and_soft_delete(repo):
    rid = repo.insert("staff", {"name": "张三", "staff_no": "N001", "role": "护士", "enabled": True, "updated_at": "t"})
    repo.update("staff", rid, {"enabled": False, "note": "停用"})
    row = repo.get("staff", rid)
    assert row["enabled"] == 0 and row["note"] == "停用" and row["name"] == "张三"
    repo.delete("staff", rid)
    assert repo.get("staff", rid) is None


def test_repo_list_order_limit_count(repo):
    for i in range(5):
        repo.insert("staff", {"name": f"n{i}", "updated_at": "t"})
    assert repo.count("staff") == 5
    page = repo.list("staff", order="name DESC", limit=2, offset=1)
    assert [r["name"] for r in page] == ["n3", "n2"]
    assert repo.find("staff", "name = ?", ("n4",))["name"] == "n4"


def test_nested_transaction_commits_once(repo, db):
    with db.write() as conn:
        repo.insert("staff", {"name": "a", "updated_at": "t"}, conn=conn)
        with db.write() as inner:
            repo.insert("staff", {"name": "b", "updated_at": "t"}, conn=inner)
        repo.insert("staff", {"name": "c", "updated_at": "t"}, conn=conn)
    assert repo.count("staff") == 3


def test_rollback_on_error(repo, db):
    class Boom(Exception):
        pass

    try:
        with db.write() as conn:
            repo.insert("staff", {"name": "x", "updated_at": "t"}, conn=conn)
            raise Boom()
    except Boom:
        pass
    assert repo.count("staff") == 0


def test_foreign_keys_enforced(repo):
    import sqlite3

    try:
        repo.insert("document_page", {"document_id": 99999, "page_index": 1})
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("外键未生效")


def test_concurrent_writes_from_threads(db):
    repo = Repo(db)
    errors: list[BaseException] = []

    def worker(n: int):
        local = Repo(db)
        try:
            for i in range(40):
                local.insert("staff", {"name": f"w{n}-{i}", "updated_at": "t"})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            db.close_current()

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert repo.count("staff") == 240


def test_backup_and_integrity(repo, db, tmp_path):
    repo.insert("staff", {"name": "备份测试", "updated_at": "t"})
    dest = tmp_path / "backup" / "chartproof.db"
    db.backup_to(dest)
    assert dest.exists()
    other = Database(dest)
    try:
        assert other.integrity_ok()
        assert other.conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0] == 1
    finally:
        other.close_all()
    assert db.integrity_ok()

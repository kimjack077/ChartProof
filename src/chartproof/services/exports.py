"""清单打印版式、PDF 导出与结构化结果导出（V7 FR-34～FR-37）。

- render_html：生成问题清单、复核清单、人工检查清单的打印版 HTML（A4 分页，每患者组另起一页）；
- export_pdf：把打印版 HTML 用 Qt 输出为 PDF（不经过系统打印机）；
- export_structured：导出 JSON / Excel / CSV，含患者组汇总、问题清单、复核清单、人工检查记录、规则执行记录；
- 患者姓名、住院号、床号是否包含由调用方控制；导出文件绝不包含大模型接口密钥。
"""

from __future__ import annotations

import csv
import html as html_lib
from pathlib import Path
from typing import Any

from chartproof.core.rules.conclusion import (
    DISCLAIMER,
    NO_ISSUE,
    NOT_CHECKABLE,
)
from chartproof.services.audit import EXPORT, AuditLog
from chartproof.services.queries import (
    CHECK_STATUS_LABELS,
    ISSUE_STATUS_LABELS,
    REVIEW_SOURCE_LABELS,
    SEVERITY_ORDER,
    case_stats,
)
from chartproof.services.results import ManualCheckService
from chartproof.util import now_iso, safe_filename

PRINT_DISCLAIMER = "本清单为护理文书质量检查辅助结果，不替代护理人员的临床判断与责任；“未发现已配置规则问题”不等同于绝对合格。"
SEVERITY_COLORS = {"严重": "#b42318", "警告": "#b54708", "提示": "#175cd3"}

KIND_TITLES = {"issues": "问题清单", "reviews": "复核清单", "checks": "人工检查清单"}
KIND_FILE_LABELS = {"issues": "问题清单", "reviews": "复核清单", "checks": "人工检查清单", "all": "校对清单"}

_NO_ID_KEYS = ("patient_name", "inpatient_no", "bed_no")


def _esc(value: Any) -> str:
    return html_lib.escape("" if value is None else str(value))


def _yes(value: Any) -> bool:
    return bool(value)


class ExportService:
    def __init__(self, repo: Any, paths: Any = None, settings: Any = None, ledger: Any = None):
        self.repo = repo
        self.paths = paths
        self.settings = settings
        self.ledger = ledger
        self.audit = AuditLog(repo)

    # ------------------------------------------------------------------ 基础查询
    def _doc_type_name(self, doc_type_id: int | None) -> str:
        if not doc_type_id:
            return "未分类"
        row = self.repo.get("doc_type", doc_type_id)
        return row["name"] if row else "未分类"

    def _location(self, row: dict[str, Any]) -> dict[str, Any]:
        doc = self.repo.get("document", row["document_id"]) if row.get("document_id") else None
        page = None
        if row.get("page_id"):
            page = self.repo.get("document_page", row["page_id"])
        elif row.get("document_id"):
            # 无 page_id 时尝试从置信度元数据/描述中找页号；无法确定则为空
            page = None
        return {
            "document_id": row.get("document_id"),
            "document_title": doc["title"] if doc else "（与文书无关）",
            "doc_type": self._doc_type_name(doc.get("doc_type_id")) if doc else "",
            "page_index": page["page_index"] if page else None,
            "source_type": doc.get("source_type") if doc else None,
        }

    def _page_label(self, loc: dict[str, Any]) -> str:
        title = loc.get("document_title") or ""
        doc_type = loc.get("doc_type") or ""
        name = f"{doc_type}·{title}" if doc_type and doc_type != "未分类" and title else title
        if loc.get("page_index") is None:
            return name
        unit = "张照片" if loc.get("source_type") == "photo_set" else "页"
        return f"{name} 第{loc['page_index']}{unit}"

    # ------------------------------------------------------------------ 结构化数据
    def summary_rows(self, case_ids: list[int], *, include_identity: bool = True) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for case_id in case_ids:
            case = self.repo.get("case_group", case_id)
            if case is None:
                continue
            stats = case_stats(self.repo, case_id)
            profile = self.repo.find("case_profile", "case_id = ?", (case_id,)) or {}
            issues = stats["issues"]
            reviews = stats["reviews"]
            manual = stats["manual"]
            row = {
                "case_id": case_id,
                "case_code": case["case_code"],
                "patient_name": case.get("patient_name") or "" if include_identity else "",
                "inpatient_no": case.get("inpatient_no") or "" if include_identity else "",
                "department": case.get("department") or "",
                "bed_no": case.get("bed_no") or "" if include_identity else "",
                "admission_date": case.get("admission_date") or "",
                "delivery_mode": profile.get("delivery_mode") or "",
                "conclusion": stats["conclusion"],
                "documents": stats["documents"],
                "issues_total": sum(issues.values()),
                "issues_pending": issues.get("pending", 0),
                "issues_done": issues.get("done", 0),
                "issues_ignored": issues.get("ignored", 0),
                "reviews_total": sum(reviews.values()),
                "reviews_pending": reviews.get("pending", 0),
                "manual_total": sum(manual.values()),
                "manual_checked": manual.get("ok", 0) + manual.get("issue_found", 0),
                "updated_at": stats.get("updated_at") or "",
            }
            out.append(row)
        return out

    def collect(self, case_ids: list[int], *, include_identity: bool = False) -> dict[str, Any]:
        """结构化校对结果（JSON/Excel/CSV 共用）。"""
        case_ids = [int(c) for c in case_ids]
        summary = self.summary_rows(case_ids, include_identity=include_identity)
        code_by_case = {row["case_id"]: row["case_code"] for row in summary}
        issues: list[dict[str, Any]] = []
        reviews: list[dict[str, Any]] = []
        manual: list[dict[str, Any]] = []
        runs: list[dict[str, Any]] = []
        manual_service = ManualCheckService(self.repo, self.ledger)
        for case_id in case_ids:
            code = code_by_case.get(case_id, "")
            for row in sorted(self.repo.list("issue", "case_id = ?", (case_id,)), key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["id"])):
                loc = self._location(row)
                pt = self.repo.get("problem_type", row["problem_type"]) if row.get("problem_type") else None
                issues.append(
                    {
                        "case_code": code,
                        "severity": row["severity"],
                        "rule_no": row.get("rule_no") or "",
                        "rule_version": row.get("rule_version") or "",
                        "problem_type_no": row.get("problem_type"),
                        "problem_type_name": pt["name"] if pt else "",
                        "document_title": loc["document_title"],
                        "doc_type": loc["doc_type"],
                        "page_index": loc["page_index"],
                        "original_text": row.get("original_text") or "",
                        "description": row.get("description") or "",
                        "suggestion": row.get("suggestion") or "",
                        "source": "人工新增" if row.get("source") == "manual" else ("应有文书" if row.get("source") == "expected" else "规则"),
                        "confirmation_status": row.get("confirmation_status") or "",
                        "status": row["status"],
                        "status_label": ISSUE_STATUS_LABELS.get(row["status"], row["status"]),
                        "handled_by": row.get("handled_by") or "",
                        "handled_at": row.get("handled_at") or "",
                        "remark": row.get("remark") or "",
                        "created_at": row.get("created_at") or "",
                    }
                )
            for row in self.repo.list("review_item", "case_id = ?", (case_id,), order="id"):
                loc = self._location(row)
                reviews.append(
                    {
                        "case_code": code,
                        "rule_no": row.get("rule_no") or "",
                        "source": row.get("source") or "",
                        "source_label": REVIEW_SOURCE_LABELS.get(row.get("source") or "", row.get("source") or ""),
                        "reason_type": row.get("reason_type") or "",
                        "document_title": loc["document_title"],
                        "doc_type": loc["doc_type"],
                        "page_index": loc["page_index"],
                        "evidence_text": row.get("evidence_text") or "",
                        "description": row.get("description") or "",
                        "suggested_action": row.get("suggested_action") or "",
                        "status": row["status"],
                        "status_label": "待复核" if row["status"] == "pending" else "已关闭",
                        "resolved_by": row.get("resolved_by") or "",
                        "resolved_at": row.get("resolved_at") or "",
                        "note": row.get("note") or "",
                    }
                )
            for doc in self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,), order="import_time, id"):
                doc_row = dict(doc)
                doc_row["doc_type_code"] = self._doc_type_code(doc.get("doc_type_id"))
                doc_row["doc_type_name"] = self._doc_type_name(doc.get("doc_type_id"))
                for item in manual_service.checklist(doc_row):
                    manual.append(
                        {
                            "case_code": code,
                            "document_title": doc["title"],
                            "doc_type": doc_row["doc_type_name"],
                            "rule_no": item["rule_no"],
                            "kind": item.get("kind") or "",
                            "item_text": item.get("text") or "",
                            "how_to": item.get("how_to") or "",
                            "status": item["status"],
                            "status_label": item.get("status_label") or CHECK_STATUS_LABELS.get(item["status"], item["status"]),
                            "operator": item.get("operator") or "",
                            "checked_at": item.get("checked_at") or "",
                            "note": item.get("note") or "",
                        }
                    )
            for row in self.repo.list("rule_run", "case_id = ?", (case_id,), order="id"):
                loc = self._location(row)
                output = row.get("output_json") or {}
                outs = output.get("outs") if isinstance(output, dict) else []
                runs.append(
                    {
                        "case_code": code,
                        "rule_no": row["rule_no"],
                        "rule_version": row.get("rule_version") or "",
                        "document_title": loc["document_title"],
                        "status": row["status"],
                        "reason": row.get("reason") or "",
                        "hit_count": len(outs or []),
                        "run_at": row.get("run_at") or "",
                        "run_batch_id": row.get("run_batch_id") or "",
                    }
                )
        return {"exported_at": now_iso(), "cases": summary, "issues": issues, "reviews": reviews, "manual_checks": manual, "rule_runs": runs}

    def _doc_type_code(self, doc_type_id: int | None) -> str | None:
        if not doc_type_id:
            return None
        row = self.repo.get("doc_type", doc_type_id)
        return row["code"] if row else None

    # ------------------------------------------------------------------ 结构化导出
    def export_structured(self, case_ids: list[int], target: str | Path, fmt: str, *, include_identity: bool = False, operator: Any = None) -> list[Path]:
        """导出结构化结果。fmt: json / xlsx / csv（CSV 时 target 为目录，生成多个 csv 文件）。返回写出的文件。"""
        fmt = fmt.lower()
        if fmt not in ("json", "xlsx", "csv"):
            raise ValueError(f"不支持的导出格式：{fmt}")
        data = self.collect(case_ids, include_identity=include_identity)
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        if fmt == "json":
            from chartproof.util import write_json_atomic

            write_json_atomic(target, data)
            written.append(target)
        elif fmt == "xlsx":
            sheets = self._xlsx_sheets(data)
            try:
                from openpyxl import Workbook
                from openpyxl.styles import Font, PatternFill
            except ImportError as exc:  # pragma: no cover - 依赖随包
                raise RuntimeError("缺少 openpyxl，无法导出 Excel") from exc
            wb = Workbook()
            wb.remove(wb.active)
            for name, headers, rows in sheets:
                ws = wb.create_sheet(title=name[:31])
                ws.append(headers)
                for cell in ws[1]:
                    cell.font = Font(bold=True)
                    cell.fill = PatternFill("solid", fgColor="DCE6F1")
                for row in rows:
                    ws.append(row)
                for col in ws.columns:
                    width = max(len(str(c.value or "")) for c in col)
                    ws.column_dimensions[col[0].column_letter].width = min(48, max(10, width * 1.8 + 2))
                ws.freeze_panes = "A2"
            wb.save(target)
            written.append(target)
        else:
            target.mkdir(parents=True, exist_ok=True)
            for name, headers, rows in self._xlsx_sheets(data):
                path = target / f"{_sheet_filename(name)}.csv"
                with open(path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(headers)
                    writer.writerows(rows)
                written.append(path)
        self._record_export(case_ids, f"结构化结果（{fmt.upper()}）", [str(p.name) for p in written], operator, include_identity)
        return written

    @staticmethod
    def _xlsx_sheets(data: dict[str, Any]) -> list[tuple[str, list[str], list[list[Any]]]]:
        def table(rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> tuple[list[str], list[list[Any]]]:
            return [title for _, title in columns], [[row.get(key, "") for key, _ in columns] for row in rows]

        sheets: list[tuple[str, list[str], list[list[Any]]]] = []
        headers, rows = table(
            data["cases"],
            [
                ("case_code", "患者代号"), ("patient_name", "姓名"), ("inpatient_no", "住院号"), ("department", "科室"), ("bed_no", "床号"),
                ("admission_date", "入院日期"), ("delivery_mode", "分娩方式"), ("conclusion", "审核结论"), ("documents", "文书数"),
                ("issues_total", "问题总数"), ("issues_pending", "待处理"), ("issues_done", "已处理"), ("issues_ignored", "无需处理"),
                ("reviews_total", "复核总数"), ("reviews_pending", "待复核"), ("manual_total", "人工检查项"), ("manual_checked", "已检查"), ("updated_at", "更新时间"),
            ],
        )
        sheets.append(("患者组汇总", headers, rows))
        headers, rows = table(
            data["issues"],
            [
                ("case_code", "患者代号"), ("severity", "严重程度"), ("rule_no", "规则编号"), ("rule_version", "规则版本"), ("problem_type_no", "问题类型序号"),
                ("problem_type_name", "问题类型"), ("doc_type", "文书类型"), ("document_title", "文书"), ("page_index", "页/图片序号"), ("original_text", "原文摘录"),
                ("description", "问题说明"), ("suggestion", "修改建议"), ("source", "来源"), ("confirmation_status", "确认状态"), ("status_label", "处理状态"),
                ("handled_by", "处理人"), ("handled_at", "处理时间"), ("remark", "备注"), ("created_at", "创建时间"),
            ],
        )
        sheets.append(("问题清单", headers, rows))
        headers, rows = table(
            data["reviews"],
            [
                ("case_code", "患者代号"), ("source_label", "来源"), ("reason_type", "复核原因"), ("rule_no", "规则编号"), ("doc_type", "文书类型"),
                ("document_title", "文书"), ("page_index", "页/图片序号"), ("evidence_text", "原文片段"), ("description", "说明"), ("suggested_action", "建议核对动作"),
                ("status_label", "复核状态"), ("resolved_by", "处理人"), ("resolved_at", "处理时间"), ("note", "备注"),
            ],
        )
        sheets.append(("复核清单", headers, rows))
        headers, rows = table(
            data["manual_checks"],
            [
                ("case_code", "患者代号"), ("doc_type", "文书类型"), ("document_title", "文书"), ("rule_no", "检查项编号"), ("kind", "来源"),
                ("item_text", "检查项"), ("how_to", "核对要点"), ("status_label", "检查结果"), ("operator", "检查人"), ("checked_at", "检查时间"), ("note", "备注"),
            ],
        )
        sheets.append(("人工检查记录", headers, rows))
        headers, rows = table(
            data["rule_runs"],
            [
                ("case_code", "患者代号"), ("rule_no", "规则编号"), ("rule_version", "规则版本"), ("document_title", "文书"), ("status", "执行状态"),
                ("reason", "原因"), ("hit_count", "输出条目"), ("run_batch_id", "批次"), ("run_at", "执行时间"),
            ],
        )
        sheets.append(("规则执行记录", headers, rows))
        return sheets

    def _record_export(self, case_ids: list[int], what: str, files: list[str], operator: Any, include_identity: bool) -> None:
        self.audit.record(EXPORT, operator=operator, object_type="case", object_id=",".join(str(c) for c in case_ids), detail={"kind": what, "files": files, "include_identity": bool(include_identity)})

    # ------------------------------------------------------------------ 打印版式（HTML）
    def _print_options(self) -> dict[str, bool]:
        defaults = {"print.show_name": True, "print.show_inpatient_no": True, "print.show_bed_no": True}
        if self.settings is None:
            return defaults
        return {k: bool(self.settings.get(k, v)) for k, v in defaults.items()}

    def render_html(
        self,
        case_ids: list[int],
        *,
        kinds: tuple[str, ...] | list[str] = ("issues", "reviews", "checks"),
        show_name: bool | None = None,
        show_inpatient_no: bool | None = None,
        show_bed_no: bool | None = None,
        operator_name: str = "",
        printed_at: str | None = None,
        only_with_issues: bool = False,
        orientation: str = "portrait",
        document_ids: list[int] | None = None,
    ) -> str:
        """生成打印版 HTML：每个患者组从新页开始；未发现问题时带“不等同于绝对合格”说明。

        document_ids 给出时只打印这些文书的问题/复核/人工检查项（FR-34 支持单份/多份文书）。
        """
        opts = self._print_options()
        flags = {
            "name": opts["print.show_name"] if show_name is None else bool(show_name),
            "inpatient_no": opts["print.show_inpatient_no"] if show_inpatient_no is None else bool(show_inpatient_no),
            "bed": opts["print.show_bed_no"] if show_bed_no is None else bool(show_bed_no),
        }
        kinds = [k for k in ("issues", "reviews", "checks") if k in set(kinds)]
        printed_at = printed_at or now_iso().replace("T", " ")
        page_size = "A4 landscape" if orientation == "landscape" else "A4 portrait"
        parts: list[str] = [
            "<html><head><meta charset='utf-8'><style>",
            f"@page {{ size: {page_size}; margin: 12mm; }}",
            "body { font-family: 'Microsoft YaHei', 'SimHei', sans-serif; font-size: 9pt; color: #1f2937; }",
            "h1 { font-size: 15pt; text-align: center; margin: 0 0 4pt 0; }",
            "h2 { font-size: 11pt; margin: 10pt 0 4pt 0; padding: 3pt 6pt; background-color: #eef2f7; border-left: 4px solid #475467; }",
            "table { border-collapse: collapse; width: 100%; margin-bottom: 6pt; }",
            "th { background-color: #eef2f7; border: 0.5pt solid #98a2b3; padding: 3pt 4pt; font-weight: bold; text-align: left; }",
            "td { border: 0.5pt solid #b4bcc8; padding: 3pt 4pt; vertical-align: top; }",
            ".meta td { border: none; padding: 1pt 8pt 1pt 0; }",
            ".muted { color: #667085; font-size: 8pt; }",
            ".disclaimer { color: #7a2e0e; font-size: 8.5pt; margin: 4pt 0; }",
            ".box { font-family: 'SimSun', serif; }",
            ".conclusion { font-weight: bold; }",
            "</style></head><body>",
        ]
        first = True
        for case_id in case_ids:
            case = self.repo.get("case_group", case_id)
            if case is None:
                continue
            report = self._case_print_data(case_id, flags, kinds, document_ids)
            if only_with_issues and not report["issues"]:
                continue
            if not first:
                parts.append("<div style=\"page-break-before: always;\"></div>")
            first = False
            parts.append(self._render_case(report, case, kinds, flags, operator_name, printed_at))
        if first:
            parts.append("<p>没有符合条件的患者组。</p>")
        parts.append("</body></html>")
        return "".join(parts)

    def _case_print_data(self, case_id: int, flags: dict[str, bool], kinds: list[str], document_ids: list[int] | None = None) -> dict[str, Any]:
        allowed = {int(d) for d in document_ids} if document_ids else None
        issues = []
        for row in self.repo.list("issue", "case_id = ?", (case_id,)):
            if allowed is not None and row.get("document_id") not in allowed:
                continue
            loc = self._location(row)
            pt = self.repo.get("problem_type", row["problem_type"]) if row.get("problem_type") else None
            issues.append({**row, **loc, "problem_type_name": pt["name"] if pt else "", "status_label": ISSUE_STATUS_LABELS.get(row["status"], row["status"])})
        issues.sort(key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["id"]))
        reviews = []
        for row in self.repo.list("review_item", "case_id = ?", (case_id,), order="id"):
            if allowed is not None and row.get("document_id") not in allowed:
                continue
            loc = self._location(row)
            reviews.append({**row, **loc, "source_label": REVIEW_SOURCE_LABELS.get(row.get("source") or "", row.get("source") or "")})
        checks = []
        if "checks" in kinds:
            service = ManualCheckService(self.repo, self.ledger)
            for doc in self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,), order="import_time, id"):
                if allowed is not None and doc["id"] not in allowed:
                    continue
                doc_row = dict(doc)
                doc_row["doc_type_code"] = self._doc_type_code(doc.get("doc_type_id"))
                doc_row["doc_type_name"] = self._doc_type_name(doc.get("doc_type_id"))
                for item in service.checklist(doc_row):
                    checks.append({**item, "document_title": doc["title"], "doc_type_name": doc_row["doc_type_name"]})
        stats = case_stats(self.repo, case_id)
        if allowed is not None:
            # 单份/多份文书打印：数量与进度按所选文书范围统计，结论仍显示患者组结论并在表头注明范围
            issue_counts = {k: sum(1 for r in issues if r["status"] == k) for k in ("pending", "done", "ignored")}
            review_counts = {"pending": sum(1 for r in reviews if r["status"] == "pending"), "verified": sum(1 for r in reviews if r["status"] == "verified"), "corrected": sum(1 for r in reviews if r["status"] == "corrected")}
            manual_counts = {k: sum(1 for c in checks if c["status"] == k) for k in ("unchecked", "ok", "issue_found", "na")}
            stats = {"conclusion": stats["conclusion"], "issues": issue_counts, "reviews": review_counts, "manual": manual_counts, "documents": len(allowed), "document_conclusions": [], "updated_at": stats.get("updated_at") or ""}
        return {"issues": issues, "reviews": reviews, "checks": checks, "stats": stats, "scoped": allowed is not None}

    def _render_case(self, report: dict[str, Any], case: dict[str, Any], kinds: list[str], flags: dict[str, bool], operator_name: str, printed_at: str) -> str:
        stats = report["stats"]
        conclusion = stats["conclusion"]
        title_word = "、".join(KIND_TITLES[k] for k in kinds) or "校对清单"
        rows: list[str] = []
        rows.append(f"<h1>护理病例校对{today_label(printed_at)} {_esc(title_word)}</h1>")
        meta_pairs: list[tuple[str, Any]] = [("患者代号", case["case_code"])]
        if flags["name"]:
            meta_pairs.append(("姓名", case.get("patient_name") or ""))
        if flags["inpatient_no"]:
            meta_pairs.append(("住院号", case.get("inpatient_no") or ""))
        if flags["bed"]:
            meta_pairs.append(("床号", case.get("bed_no") or ""))
        meta_pairs.append(("科室", case.get("department") or ""))
        meta_pairs.append(("入院日期", case.get("admission_date") or ""))
        cells = "".join(f"<td class='muted'>{_esc(k)}：</td><td>{_esc(v)}</td>" for k, v in meta_pairs)
        rows.append(f"<table class='meta'><tr>{cells}</tr></table>")
        issue_counts = stats["issues"]
        review_counts = stats["reviews"]
        manual_counts = stats["manual"]
        rows.append(
            "<table class='meta'><tr>"
            f"<td class='muted'>审核结论：</td><td class='conclusion'>{_esc(conclusion)}</td>"
            f"<td class='muted'>问题：</td><td>待处理 {issue_counts['pending']} / 已处理 {issue_counts['done']} / 无需处理 {issue_counts['ignored']}</td>"
            f"<td class='muted'>复核：</td><td>待复核 {review_counts['pending']} / 已关闭 {review_counts['verified'] + review_counts['corrected']}</td>"
            f"<td class='muted'>人工检查：</td><td>已查 {manual_counts['ok'] + manual_counts['issue_found']} / 不适用 {manual_counts['na']} / 未查 {manual_counts['unchecked']}</td>"
            "</tr></table>"
        )
        rows.append(f"<div class='muted'>打印时间：{_esc(printed_at)}　　当前操作人：{_esc(operator_name or '未选择')}" + (f"　　打印范围：所选文书（{stats.get('documents', 0)} 份）" if report.get("scoped") else "") + "</div>")
        if conclusion == NO_ISSUE:
            rows.append(f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>")
        elif conclusion == NOT_CHECKABLE:
            rows.append("<div class='disclaimer'>本患者组存在无法校对的文书（识别失败、空白页或类型未知），本清单不代表全部内容已检查。</div>")
        if "issues" in kinds:
            rows.append("<h2>问题清单</h2>")
            if not report["issues"]:
                rows.append(f"<p>本次未发现问题项。<span class='muted'>{_esc(DISCLAIMER)}</span></p>")
            else:
                rows.append(
                    "<table><tr><th>序号</th><th>严重程度</th><th>文书 / 页</th><th>规则编号</th><th>问题类型</th><th>原文摘录</th>"
                    "<th>问题说明</th><th>修改建议</th><th>确认状态</th><th>人工处理勾选</th></tr>"
                )
                for idx, item in enumerate(report["issues"], start=1):
                    color = SEVERITY_COLORS.get(item["severity"], "#1f2937")
                    status_note = f"<div class='muted'>当前：{_esc(item['status_label'])}</div>" if item["status"] != "pending" else ""
                    check = "<span class='box'>□</span> 已处理　<span class='box'>□</span> 无需处理"
                    if item.get("remark"):
                        check += f"<div class='muted'>备注：{_esc(item['remark'])}</div>"
                    source_mark = "" if item.get("source") == "rule" else "<div class='muted'>（人工新增）</div>"
                    rows.append(
                        "<tr>"
                        f"<td>{idx}</td>"
                        f"<td style='color:{color}; font-weight:bold;'>{_esc(item['severity'])}</td>"
                        f"<td>{_esc(self._page_label(item))}</td>"
                        f"<td>{_esc(item.get('rule_no') or '—')}</td>"
                        f"<td>{_esc(item.get('problem_type_name') or '')}</td>"
                        f"<td>{_esc(item.get('original_text') or '')}</td>"
                        f"<td>{_esc(item.get('description') or '')}{source_mark}</td>"
                        f"<td>{_esc(item.get('suggestion') or '')}</td>"
                        f"<td>{_esc(item.get('confirmation_status') or '')}</td>"
                        f"<td>{check}{status_note}</td>"
                        "</tr>"
                    )
                rows.append("</table>")
        if "reviews" in kinds:
            rows.append("<h2>复核清单</h2>")
            if not report["reviews"]:
                rows.append("<p>没有需要人工复核的事项。</p>")
            else:
                rows.append(
                    "<table><tr><th>序号</th><th>来源</th><th>复核原因</th><th>涉及文书 / 页</th><th>原文片段</th><th>说明</th>"
                    "<th>建议核对动作</th><th>复核状态</th><th>备注</th></tr>"
                )
                for idx, item in enumerate(report["reviews"], start=1):
                    source = item["source_label"]
                    if item.get("source") == "ai":
                        source = "AI 提示"
                    status = "待复核" if item["status"] == "pending" else "已核实/已修正"
                    rows.append(
                        "<tr>"
                        f"<td>{idx}</td><td>{_esc(source)}</td><td>{_esc(item.get('reason_type') or '')}</td>"
                        f"<td>{_esc(self._page_label(item))}</td><td>{_esc(item.get('evidence_text') or '')}</td>"
                        f"<td>{_esc(item.get('description') or '')}</td><td>{_esc(item.get('suggested_action') or '')}</td>"
                        f"<td>{_esc(status)}</td><td>{_esc(item.get('note') or '')}</td>"
                        "</tr>"
                    )
                rows.append("</table>")
        if "checks" in kinds:
            rows.append("<h2>人工检查清单</h2>")
            if not report["checks"]:
                rows.append("<p>本患者组没有需要人工逐项检查的条目（或文书尚未指定类型）。</p>")
            else:
                rows.append("<table><tr><th>序号</th><th>文书类型 / 文书</th><th>检查项编号</th><th>检查项</th><th>核对要点</th><th>检查结果（勾选）</th><th>备注</th></tr>")
                for idx, item in enumerate(report["checks"], start=1):
                    rows.append(
                        "<tr>"
                        f"<td>{idx}</td><td>{_esc(item.get('doc_type_name') or '')} / {_esc(item.get('document_title') or '')}</td>"
                        f"<td>{_esc(item.get('rule_no') or '')}</td><td>{_esc(item.get('text') or '')}</td><td>{_esc(item.get('how_to') or '')}</td>"
                        "<td><span class='box'>□</span> 无问题　<span class='box'>□</span> 发现问题　<span class='box'>□</span> 不适用</td>"
                        f"<td>{_esc(item.get('note') or '')}</td>"
                        "</tr>"
                    )
                rows.append("</table>")
        rows.append(f"<div class='muted' style='margin-top:8pt;'>{_esc(PRINT_DISCLAIMER)}</div>")
        return "".join(rows)

    # ------------------------------------------------------------------ PDF 导出
    def export_pdf(
        self,
        case_ids: list[int],
        path: str | Path,
        *,
        kinds: tuple[str, ...] | list[str] = ("issues", "reviews", "checks"),
        show_name: bool | None = None,
        show_inpatient_no: bool | None = None,
        show_bed_no: bool | None = None,
        operator_name: str = "",
        only_with_issues: bool = False,
        orientation: str = "portrait",
        operator: Any = None,
        document_ids: list[int] | None = None,
    ) -> Path:
        html = self.render_html(
            case_ids,
            kinds=kinds,
            show_name=show_name,
            show_inpatient_no=show_inpatient_no,
            show_bed_no=show_bed_no,
            operator_name=operator_name,
            only_with_issues=only_with_issues,
            orientation=orientation,
            document_ids=document_ids,
        )
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        html_to_pdf(html, path, landscape=orientation == "landscape")
        self._record_export(case_ids, "导出 PDF：" + "、".join(KIND_TITLES[k] for k in kinds), [path.name], operator, show_name is not False)
        return path

    # ------------------------------------------------------------------ 文件名
    @staticmethod
    def suggest_pdf_name(case_codes: list[str], kinds: tuple[str, ...] | list[str], *, date: str | None = None, doc_label: str = "") -> str:
        labels = "、".join(KIND_TITLES[k] for k in ("issues", "reviews", "checks") if k in set(kinds))
        if len(kinds) == 3:
            labels = KIND_FILE_LABELS["all"]
        codes = "、".join(case_codes[:3]) + ("等" if len(case_codes) > 3 else "")
        day = (date or now_iso()[:10]).replace("-", "")
        middle = f"{doc_label}_" if doc_label else ""
        return safe_filename(f"{codes}_{middle}{labels}_{day}", max_len=120) + ".pdf"

    @staticmethod
    def suggest_structured_name(case_codes: list[str], fmt: str, *, date: str | None = None) -> str:
        codes = "、".join(case_codes[:3]) + ("等" if len(case_codes) > 3 else "")
        day = (date or now_iso()[:10]).replace("-", "")
        return safe_filename(f"{codes}_校对结果_{day}", max_len=120) + f".{fmt}"


def today_label(printed_at: str) -> str:
    return printed_at[:10] if printed_at else ""


def _sheet_filename(name: str) -> str:
    return {"患者组汇总": "summary", "问题清单": "issues", "复核清单": "reviews", "人工检查记录": "manual_checks", "规则执行记录": "rule_runs"}.get(name, name)


# ---------------------------------------------------------------------- Qt HTML → PDF
def html_to_pdf(html: str, path: str | Path, *, landscape: bool = False) -> Path:
    """用 Qt 把打印版 HTML 输出为 PDF（不依赖系统打印机，不发起网络请求）。"""
    from PySide6.QtCore import QMarginsF, QSizeF
    from PySide6.QtGui import QGuiApplication, QPageLayout, QPageSize, QTextDocument
    from PySide6.QtPrintSupport import QPrinter

    app = QGuiApplication.instance()
    if app is None:  # 命令行/测试环境没有 Qt 应用时创建一个离屏实例
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QGuiApplication([])  # noqa: F841
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(path))
    printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    printer.setPageOrientation(QPageLayout.Orientation.Landscape if landscape else QPageLayout.Orientation.Portrait)
    printer.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.setHtml(html)
    size = printer.pageLayout().paintRectPixels(printer.resolution()).size()
    doc.setPageSize(QSizeF(size))
    doc.print_(printer)
    # 某些 Qt 版本下 setHtml 后页面尺寸需再设一次才按预期分页
    return Path(path)


__all__ = [
    "DISCLAIMER",
    "KIND_TITLES",
    "PRINT_DISCLAIMER",
    "ExportService",
    "html_to_pdf",
]

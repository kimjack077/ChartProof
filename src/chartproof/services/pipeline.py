"""校对流水线（V7 4.1～4.4、FR-06～FR-19）：识别 → 页级质量 → 身份核对 → 模板匹配与字段提取 → 规则执行 → 结论。

- 建议整组校对：跨文书规则（如两份记录的同一指标要一致）需要同组其他文书在场；也支持只重跑一份文书；
- 识别结果（文字块）、页级质量标记、身份核对、模板字段、规则执行记录、问题项、复核项全部落库；
- 重跑时 pending 的自动结果删除，已处理问题项按 loc_key 回填人工处理标记（人工标记不改变自动结论）；
- 结论：不合格 > 待人工复核 > 无法校对 > 未发现已配置规则问题；
- 大模型只在设置里开启且规则勾选了 AI 辅助时使用，只生成“AI 提示”复核项，默认关闭。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from chartproof.config import AppPaths
from chartproof.core import quality
from chartproof.core.rules import conclusion as conclusion_mod
from chartproof.core.rules.context import CaseContext, DocumentContext, PageContext, TextBlock, loc_key
from chartproof.core.rules.engine import ST_HINT, ST_HIT, ST_NEEDS_REVIEW
from chartproof.core.rules.values import FieldValue
from chartproof.core.templates.extract import Line, TemplateExtractor
from chartproof.core.templates.identity import identity_mismatch, recognize_identity
from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.ai import AiError, AiService
from chartproof.services.documents import PAGE_DONE, PDF, DocumentService
from chartproof.services.results import PENDING, reset_case_results
from chartproof.util import json_dumps, json_loads, now_iso

ProgressFn = Callable[[float, str], None]
CancelFn = Callable[[], None]
# 这些标记只是解析路径说明（无文本层已转 OCR、双页已拆分），不代表识别质量不通过，不生成待复核项
INFO_QUALITY_FLAGS = {"text_layer_absent", "text_layer_garbled", "double_page_split"}


def _decoded(value: Any, default: Any) -> Any:
    """库里的 *_json 列已由仓储解码成对象；兼容仍是 JSON 字符串的情况，避免二次解码丢值。"""
    if value is None:
        return default
    if isinstance(value, str):
        return json_loads(value, default)
    return value


class Proofreader:
    def __init__(
        self,
        repo: Repo,
        paths: AppPaths,
        settings: Any,
        *,
        documents: DocumentService,
        templates: Any,
        ledger: Any,
        ai: AiService | None = None,
        recognizer: Any | None = None,
    ):
        self.repo = repo
        self.paths = paths
        self.settings = settings
        self.documents = documents
        self.templates = templates
        self.ledger = ledger
        self.ai = ai or AiService(repo, paths, settings)
        self._recognizer = recognizer
        self._image_cache: dict[tuple[int, int], Any] = {}

    # ------------------------------------------------------------------ 组件
    @property
    def recognizer(self) -> Any:
        if self._recognizer is None:
            from chartproof.services.recognize import Recognizer

            self._recognizer = Recognizer(self.settings)
        return self._recognizer

    def _cancel_and_report(self, progress: ProgressFn | None, check_cancel: CancelFn | None, fraction: float, message: str) -> None:
        if check_cancel:
            check_cancel()
        if progress:
            progress.report(fraction, message)

    def _quality_settings(self) -> dict[str, Any]:
        return self.settings.section("quality") if self.settings is not None else {}

    # ------------------------------------------------------------------ 上下文构建
    def _doc_type_code(self, document_id: int) -> str | None:
        row = self.repo.query("SELECT dt.code FROM document d JOIN doc_type dt ON dt.id = d.doc_type_id WHERE d.id = ?", (document_id,))
        return row[0]["code"] if row else None

    def _page_rows(self, document_id: int) -> list[dict[str, Any]]:
        return self.repo.list("document_page", "document_id = ?", (document_id,), order="page_index")

    def _doc_context(self, doc_row: dict[str, Any]) -> DocumentContext:
        pages: list[PageContext] = []
        for p in self._page_rows(doc_row["id"]):
            blocks = [
                TextBlock(text=row["text"], bbox=_decoded(row.get("bbox_json"), [0, 0, 0, 0]), confidence=row.get("confidence"), source=row.get("source") or "ocr", index=row["block_index"])
                for row in self.repo.list("ocr_block", "page_id = ?", (p["id"],), order="block_index")
            ]
            pages.append(PageContext(page_index=p["page_index"], width=p.get("width"), height=p.get("height"), image_path=(self.paths.abs(p.get("image_path")) and str(self.paths.abs(p.get("image_path")))), blocks=blocks, is_text_pdf=bool(p.get("is_text_pdf")), text_layer_status=p.get("text_layer_status"), pipeline=p.get("pipeline"), mean_confidence=p.get("mean_confidence"), quality_flags=_decoded(p.get("quality_flags_json"), []), page_id=p["id"]))
        fields = [self._field_value(row) for row in self.repo.list("field_value", "document_id = ?", (doc_row["id"],))]
        return DocumentContext(
            id=doc_row["id"],
            title=doc_row["title"],
            doc_type=self._doc_type_code(doc_row["id"]),
            pages=pages,
            fields=fields,
            status=doc_row["status"],
            template_version=doc_row.get("template_version"),
            import_time=doc_row.get("import_time"),
        )

    def _field_value(self, row: dict[str, Any]) -> FieldValue:
        from chartproof.core.rules.values import parse_date, parse_datetime, parse_time

        value = row.get("normalized_value")
        value = json_loads(value, value) if isinstance(value, str) else value
        value_type = row.get("value_type")
        # 库里 normalized_value 是 JSON：日期/时间被序列化成字符串，这里按值类型还原，规则的时间比较才能工作
        if isinstance(value, str):
            if value_type == "datetime":
                value = parse_datetime(value) or value
            elif value_type == "date":
                value = parse_date(value) or value
            elif value_type == "time":
                value = parse_time(value) or value
        page_index = row.get("page_index")
        if page_index is None and row.get("page_id"):
            page_row = self.repo.get("document_page", row["page_id"])
            page_index = page_row["page_index"] if page_row else None
        return FieldValue(
            field_code=row["field_code"],
            raw=row.get("raw_text"),
            value=value,
            value_type=value_type,
            confidence=row.get("confidence"),
            quality_ok=True if row.get("quality_ok") is None else bool(row["quality_ok"]),
            source=row.get("source") or "auto",
            page_index=page_index,
            bbox=_decoded(row.get("bbox_json"), None),
            row_index=row.get("row_index") or 0,
            document_id=row.get("document_id"),
            confirmed=row.get("source") != "ai" or bool(row.get("confirmed_by")),
            note=row.get("note") or "",
            block_ids=_decoded(row.get("block_ids_json"), []),
        )

    def build_case_context(self, case_id: int) -> CaseContext:
        """患者组上下文：病例概况、词典、名册、全部未作废文书（文字与字段用库里已存的）。"""
        case = self.repo.get("case_group", case_id)
        if case is None:
            raise KeyError("患者组不存在")
        profile_row = self.repo.find("case_profile", "case_id = ?", (case_id,))
        profile: dict[str, Any] = {}
        if profile_row:
            keys = ("delivery_mode", "analgesia", "critical", "surgery", "newborn_transfer", "discharged", "fetus_count")
            profile = {k: profile_row.get(k) for k in keys}
            profile.update(_decoded(profile_row.get("extra_json"), {}) or {})
        context = CaseContext(
            case_id=case_id,
            case_code=case["case_code"],
            patient_name=case.get("patient_name"),
            inpatient_no=case.get("inpatient_no"),
            profile=profile,
            dictionaries=self.ledger.dictionary_set(),
            roster=[{"name": r["name"], "role": r["role"]} for r in self.repo.list("staff", "enabled = 1")],
            current_year=int(now_iso()[:4]),
        )
        for doc in self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,)):
            context.documents.append(self._doc_context(doc))
        return context

    # ------------------------------------------------------------------ 单份文书处理
    def _recognize_pdf(self, document: dict[str, Any], progress: ProgressFn | None, check_cancel: CancelFn | None) -> dict[int, Line]:
        """PDF：逐页判定文本层，有效页直接提取，无效页转图片识别；已手动旋转的页按新方向重识别。"""
        from chartproof.core.imaging.preprocess import load_image, rotate, save_jpeg

        source = self.paths.abs(document["source_path"])
        out_dir = self.paths.working_document_dir(document["id"]) / "pages"
        outputs = self.recognizer.pdf_pages(source, out_dir, check_cancel=check_cancel)
        pages_by_index = {p["page_index"]: p for p in self._page_rows(document["id"])}
        lines_by_page: dict[int, list[Line]] = {}
        for k, out in enumerate(outputs):
            page = pages_by_index.get(out.page_index) or pages_by_index.get(out.source_page)
            if page is None:
                continue
            lines = out.lines
            image = None
            rotation = int(page.get("rotation") or 0)
            if rotation and out.image_path:
                image = rotate(load_image(out.image_path), rotation)
                out.image_path = save_jpeg(image, out.image_path, quality=90)
                out.width, out.height = image.shape[1], image.shape[0]
                out.transform["rendered_rotation"] = rotation
                lines = self.recognizer.recognize(image, page_index=out.page_index)
            elif not out.is_text_pdf:
                image = load_image(out.image_path) if out.image_path else None
            row = out.to_row()
            row["image_path"] = self.paths.rel(out.image_path)
            row["page_index"] = page["page_index"]
            row["original_page_no"] = out.source_page
            self.repo.update("document_page", page["id"], row)
            lines_by_page[page["page_index"]] = lines
            if progress:
                stage = "文本层直接提取" if out.is_text_pdf else "OCR 识别"
                progress.report((k + 1) / max(1, len(outputs)), f"{stage} 第 {k + 1}/{len(outputs)} 页（{document['title']}）")
        return lines_by_page

    def _recognize_photos(self, document: dict[str, Any], progress: ProgressFn | None) -> dict[int, Line]:
        lines_by_page: dict[int, list[Line]] = {}
        pages = self._page_rows(document["id"])
        for k, page in enumerate(pages):
            image = self.documents.page_image(document, page)
            lines = self.recognizer.recognize(image, page_index=page["page_index"])
            self.repo.update("document_page", page["id"], {"pipeline": "ocr", "is_text_pdf": 0, "text_layer_status": "na", "ocr_status": PAGE_DONE})
            lines_by_page[page["page_index"]] = lines
            if progress:
                progress.report((k + 1) / max(1, len(pages)), f"识别第 {k + 1}/{len(pages)} 页（{document['title']}）")
        return lines_by_page

    def _persist_blocks(self, document_id: int, lines_by_page: dict[int, list[Line]]) -> None:
        """文字块入库；Line.block_id 填上库里的块 id（字段提取的溯源要用）。"""
        pages = {p["page_index"]: p for p in self._page_rows(document_id)}
        for page_index, lines in lines_by_page.items():
            page = pages.get(page_index)
            if page is None:
                continue
            with self.repo.db.write() as conn:
                for i, line in enumerate(lines):
                    block_id = self.repo.insert(
                        "ocr_block",
                        {"page_id": page["id"], "block_index": i, "text": line.text, "confidence": line.confidence, "bbox_json": line.bbox, "source": line.source},
                        conn=conn,
                    )
                    line.block_id = block_id

    def _page_quality_items(self, document_id: int, lines_by_page: dict[int, list[Line]]) -> int:
        """页级质量检查（FR-10、FR-11）：空页/文字过少/置信度低/模糊/分辨率低/页码不连续 → 复核项。"""
        rows = {p["page_index"]: p for p in self._page_rows(document_id)}
        made = 0
        for page_index, lines in sorted(lines_by_page.items()):
            page = rows.get(page_index)
            if page is None:
                continue
            image = None
            if not (page.get("is_text_pdf") and lines):
                try:
                    image = self.page_image(document_id, page_index)
                except Exception:
                    image = None
            extra = _decoded(page.get("quality_flags_json"), [])
            flags = quality.page_quality(lines, image=image, settings=self._quality_settings(), extra_flags=extra)
            self.repo.update("document_page", page["id"], {"quality_flags_json": flags})
            if [f for f in flags if f not in INFO_QUALITY_FLAGS]:
                texts = [ln.text for ln in lines[:3]]
                made += 1
                self.repo.insert(
                    "review_item",
                    {
                        "case_id": self._case_id_of(document_id),
                        "document_id": document_id,
                        "page_id": page["id"],
                        "source": "quality",
                        "reason_type": "图像质量",
                        "evidence_text": "；".join(texts)[:200],
                        "description": f"第 {page_index} 页：{quality.describe_flags(flags)}",
                        "suggested_action": "重新导出或拍摄该页后重新校对；确有需要时在“设置”里调整质量阈值",
                        "status": PENDING,
                        "loc_key": f"quality:{document_id}:{page_index}",
                    },
                )
        if len(lines_by_page) > 1:
            for problem in quality.page_number_problems({p: lines for p, lines in lines_by_page.items()}):
                made += 1
                self.repo.insert(
                    "review_item",
                    {"case_id": self._case_id_of(document_id), "document_id": document_id, "source": "quality", "reason_type": "页码", "description": problem, "suggested_action": "核对导出/拍摄的页序是否完整", "status": PENDING, "loc_key": f"quality:{document_id}:pageno:{made}"},
                )
        return made

    def _identity_item(self, document_id: int, lines_by_page: dict[int, list[Line]]) -> int:
        """表头身份核对（FR-12）：识别出的姓名/住院号与登记信息不一致 → 复核项。"""
        case_id = self._case_id_of(document_id)
        registered: dict[str, Any] = {}
        identity_id = (self.repo.get("document", document_id) or {}).get("identity_id")
        if identity_id:
            row = self.repo.get("case_identity", identity_id)
            if row:
                registered = {"patient_name": row.get("patient_name"), "inpatient_no": row.get("inpatient_no")}
        if not registered:
            case = self.repo.get("case_group", case_id) or {}
            registered = {"patient_name": case.get("patient_name"), "inpatient_no": case.get("inpatient_no")}
        if not any(registered.values()):
            return 0
        guess = recognize_identity(lines_by_page)
        problems = identity_mismatch(guess, registered)
        if not problems:
            return 0
        detail = "；".join(f"{p['label']}：识别“{p['seen']}”≠登记“{p['registered']}”" for p in problems)
        self.repo.insert(
            "review_item",
            {"case_id": case_id, "document_id": document_id, "source": "identity", "reason_type": "身份核对", "description": f"文书表头与登记的患者信息不一致：{detail}", "suggested_action": "确认文书是否属于该患者；如属归组错误请调整归组", "status": PENDING, "loc_key": f"identity:{document_id}"},
        )
        return 1

    def _extract_fields(self, document: dict[str, Any], lines_by_page: dict[int, list[Line]]) -> tuple[int, bool]:
        """模板匹配与字段提取（FR-18～FR-20）。返回 (写入的字段数, 是否因模板跳过)。"""
        template_id = document.get("template_id")
        if not template_id:
            return 0, bool(document.get("doc_type_id"))  # 已指定类型但没有模板：字段类规则无法执行，不得判“未发现”
        template = self.templates.get(template_id)
        if template is None:
            return 0, False
        page_sizes = {p["page_index"]: (p.get("width") or 0, p.get("height") or 0) for p in self._page_rows(document["id"])}
        extractor = TemplateExtractor(template, page_image_fn=lambda index: self.page_image(document["id"], index), page_sizes=page_sizes)
        match = extractor.match(lines_by_page)
        if not match.ok:
            case_id = self._case_id_of(document["id"])
            self.repo.insert(
                "review_item",
                {
                    "case_id": case_id,
                    "document_id": document["id"],
                    "source": "template",
                    "reason_type": "模板不匹配",
                    "description": f"版式与模板“{template.name} {template.version}”不一致：{match.describe()}",
                    "suggested_action": "确认文书类型与模板；如版式变化请维护模板（模板维护界面可用样本页测试）",
                    "status": PENDING,
                    "loc_key": f"template:{document['id']}:{template.version}",
                },
            )
            return 0, True
        result = extractor.extract(lines_by_page)
        field_ids = {}
        for f in template.fields:
            row = self.repo.find("template_field", "template_id = ? AND field_code = ?", (template_id, f.field_code))
            if row:
                field_ids[f.field_code] = row["id"]
        pages = {p["page_index"]: p for p in self._page_rows(document["id"])}
        count = 0
        with self.repo.db.write() as conn:
            for fv in result.fields:
                page = pages.get(fv.page_index) if fv.page_index is not None else None
                count += 1
                self.repo.insert(
                    "field_value",
                    {
                        "document_id": document["id"],
                        "template_field_id": field_ids.get(fv.field_code),
                        "page_id": page["id"] if page else None,
                        "field_code": fv.field_code,
                        "row_index": fv.row_index or 0,
                        "raw_text": fv.raw,
                        "normalized_value": json_dumps(fv.value),
                        "value_type": fv.value_type,
                        "confidence": fv.confidence,
                        "bbox_json": fv.bbox,
                        "quality_ok": None if fv.quality_ok is None else int(fv.quality_ok),
                        "source": fv.source or "auto",
                        "block_ids_json": list(fv.block_ids or []),
                        "note": fv.note or None,
                    },
                    conn=conn,
                )
        return count, False

    def _save_manual_fields(self, case_id: int) -> list[dict[str, Any]]:
        """重跑前保存人工修改/确认过的字段值（识别校正结果在重跑后保留）。"""
        saved = []
        for doc in self.repo.list("document", "case_id = ?", (case_id,)):
            for row in self.repo.list("field_value", "document_id = ?", (doc["id"],)):
                if row.get("source") == "manual" or row.get("confirmed_by"):
                    saved.append(dict(row))
        return saved

    def _restore_manual_fields(self, saved: list[dict[str, Any]]) -> None:
        for row in saved:
            row = dict(row)
            row.pop("id", None)
            existing = self.repo.find("field_value", "document_id = ? AND field_code = ? AND row_index = ?", (row["document_id"], row["field_code"], row["row_index"]))
            if existing:
                self.repo.delete("field_value", existing["id"])
            self.repo.insert("field_value", row)

    def _case_id_of(self, document_id: int) -> int:
        row = self.repo.get("document", document_id)
        if row is None:
            raise KeyError("文书不存在")
        return int(row["case_id"])

    # ------------------------------------------------------------------ 规则与结论
    def _page_id(self, document_id: int, page_index: int | None) -> int | None:
        if page_index is None:
            return None
        row = self.repo.find("document_page", "document_id = ? AND page_index = ?", (document_id, int(page_index)))
        return row["id"] if row else None

    def _persist_rule_results(self, results: list[Any], markers: dict[str, dict[str, Any]], batch_id: str, operator: Operator | None) -> tuple[int, int, int]:
        """规则结果落库：hit → 问题项（人工标记按 loc_key 回填）；hint/needs_review → 复核项。"""
        issues = reviews = runs = 0
        for result in results:
            document_id = result.document_id
            case_id = result.case_id or (self._case_id_of(document_id) if document_id else None)
            outs = [
                {"message": o.message, "suggestion": o.suggestion, "evidence": [e.to_dict() for e in o.evidence], "loc_key": o.loc_key, "reason_type": o.reason_type, "related_document_id": o.related_document_id}
                for o in result.outs
            ]
            self.repo.insert(
                "rule_run",
                {"document_id": document_id, "case_id": case_id, "rule_no": result.rule_no, "rule_version": result.rule_version, "status": result.status, "reason": result.reason or None, "output_json": {"outs": outs}, "run_batch_id": batch_id, "run_at": now_iso()},
            )
            runs += 1
            if result.status == ST_HIT:
                for o in result.outs:
                    evidence = o.evidence[0] if o.evidence else None
                    ev_doc = evidence.document_id if evidence else None
                    doc_id = ev_doc or document_id
                    bbox = evidence.bbox if evidence else None
                    loc = o.loc_key or loc_key(result.rule_no, doc_id, evidence.page_index if evidence else None, bbox)
                    marker = markers.get(loc)
                    self.repo.insert(
                        "issue",
                        {
                            "case_id": case_id,
                            "document_id": doc_id,
                            "page_id": self._page_id(doc_id, evidence.page_index) if evidence else None,
                            "rule_no": result.rule_no,
                            "rule_version": result.rule_version,
                            "problem_type": result.problem_types[0] if result.problem_types else None,
                            "severity": result.severity,
                            "source": "rule",
                            "related_document_id": o.related_document_id,
                            "bbox_json": bbox,
                            "original_text": evidence.text if evidence else None,
                            "description": o.message,
                            "suggestion": o.suggestion or None,
                            "confirmation_status": result.confirmation_status,
                            "status": (marker or {}).get("status") or PENDING,
                            "loc_key": loc,
                            "confidence_meta_json": {"evidence": [e.to_dict() for e in o.evidence], "reason": result.reason},
                            "created_at": now_iso(),
                            **({} if not marker else {"handled_by": marker.get("handled_by"), "handled_at": marker.get("handled_at"), "remark": marker.get("remark")}),
                        },
                    )
                    issues += 1
            elif result.status in (ST_HINT, ST_NEEDS_REVIEW):
                for o in result.outs:
                    evidence = o.evidence[0] if o.evidence else None
                    doc_id = (evidence.document_id if evidence else None) or document_id
                    self.repo.insert(
                        "review_item",
                        {
                            "case_id": case_id,
                            "document_id": doc_id,
                            "page_id": self._page_id(doc_id, evidence.page_index) if evidence else None,
                            "rule_no": result.rule_no,
                            "source": "rule",
                            "reason_type": o.reason_type or result.reason or "无法自动判定",
                            "evidence_text": evidence.text if evidence else None,
                            "bbox_json": evidence.bbox if evidence else None,
                            "description": o.message,
                            "suggested_action": o.suggestion or "请人工核实",
                            "status": PENDING,
                            "loc_key": o.loc_key or None,
                        },
                    )
                    reviews += 1
        return runs, issues, reviews

    def _auto_multimodal_enabled(self) -> bool:
        return bool(self.settings is not None and self.settings.get("llm.auto_multimodal", False) and self.ai.vision_available())

    def _auto_multimodal_page(self, document: dict[str, Any], lines_by_page: dict[int, list[Line]], operator: Operator | None) -> int:
        """导入/校对时自动做多模态识别（FR-52，默认关闭）：仅对图片型 PDF/照片页（非文本层页）调用。

        成功后该页文字替换为 AI 文字块（source=ai，须人工核对；确认前依赖字段的规则转复核），
        失败或无法定位标识区域时不发送图片/放弃结果并生成 AI 复核项，保留本地识别结果。
        """
        if not self._auto_multimodal_enabled():
            return 0
        case_id = self._case_id_of(document["id"])
        case = self.repo.get("case_group", case_id) or {}
        identities = [{"patient_name": case.get("patient_name"), "inpatient_no": case.get("inpatient_no"), "bed_no": case.get("bed_no")}]
        identities += [{"patient_name": r.get("patient_name"), "inpatient_no": r.get("inpatient_no")} for r in self.repo.list("case_identity", "case_id = ?", (case_id,))]
        pages = {p["page_index"]: p for p in self._page_rows(document["id"])}
        mask_on = bool(self.settings.get("llm.mask", True))
        made = 0
        for page_index, lines in sorted(lines_by_page.items()):
            page_row = pages.get(page_index)
            if page_row is None or page_row.get("pipeline") == "text_pdf":
                continue
            image = self.page_image(document["id"], page_index)
            if image is None:
                continue
            mask_boxes: list[list[float]] = []
            if mask_on:
                guess = recognize_identity({page_index: lines})
                mask_boxes = [box for box in guess.boxes.values() if box]
            try:
                result = self.ai.vision_extract(image, mask_boxes=mask_boxes, identities=identities, case_id=case_id, document_id=document["id"], operator=operator)
            except AiError as exc:
                self.repo.insert(
                    "review_item",
                    {
                        "case_id": case_id,
                        "document_id": document["id"],
                        "page_id": page_row["id"],
                        "source": "ai",
                        "reason_type": "多模态识别",
                        "description": f"第 {page_index} 页自动多模态识别未完成：{exc}（已保留本地识别结果）",
                        "suggested_action": "可在预览工具栏手动重试“AI 多模态识别”，或核对原页后人工处理",
                        "status": PENDING,
                        "loc_key": f"ai_mm:{document['id']}:{page_index}",
                    },
                )
                continue
            ai_lines = [
                Line(text=block["text"], bbox=block["bbox"], page_index=page_index, confidence=block["confidence"], source="ai", index=offset)
                for offset, block in enumerate(result["blocks"])
            ]
            if not ai_lines:
                continue
            lines_by_page[page_index] = ai_lines
            made += len(ai_lines)
            self.repo.insert(
                "review_item",
                {
                    "case_id": case_id,
                    "document_id": document["id"],
                    "page_id": page_row["id"],
                    "source": "ai",
                    "reason_type": "多模态识别",
                    "evidence_text": result["text"][:400],
                    "description": f"第 {page_index} 页 AI 多模态识别新增 {len(ai_lines)} 个文字块（模型 {result['model']}，须人工核对；确认前相关规则转复核）",
                    "suggested_action": "核对紫色 AI 文字块；在“字段值”中确认 AI 字段或修正后重跑本地规则",
                    "status": PENDING,
                    "ai_call_id": result.get("call_id"),
                    "loc_key": f"ai_mm:{document['id']}:{page_index}",
                },
            )
        return made

    def _ai_hints(self, document: dict[str, Any], lines_by_page: dict[int, list[Line]], operator: Operator | None) -> int:
        """大模型“AI 提示”（FR-52）：只对勾选了 AI 辅助的规则生成复核项；默认关闭。"""
        if not self.ai.enabled:
            return 0
        rules = [r for r in self.ledger.rules() if r.ai_assist and r.active and (not r.doc_types or r.doc_types == ["*"] or self._doc_type_code(document["id"]) in {t.upper() for t in r.doc_types})]
        if not rules:
            return 0
        text = "\n".join(ln.text for page in sorted(lines_by_page) for ln in lines_by_page[page])[:6000]
        identities = [{"patient_name": r.get("patient_name"), "inpatient_no": r.get("inpatient_no"), "bed_no": r.get("bed_no")} for r in self.repo.list("case_identity", "case_id = ?", (self._case_id_of(document["id"]),))]
        case = self.repo.get("case_group", self._case_id_of(document["id"])) or {}
        identities.append({"patient_name": case.get("patient_name"), "inpatient_no": case.get("inpatient_no"), "bed_no": case.get("bed_no")})
        made = 0
        for rule in rules[:5]:  # 控制调用次数
            # 返回固定结构并校验引用原文；调用失败已在 ai_call 留痕，不影响本地校对结果
            result = self.ai.semantic_check(rule, text, identities=identities, case_id=self._case_id_of(document["id"]), document_id=document["id"], document_title=document["title"], operator=operator)
            if not result or result["verdict"] == "no_issue":
                continue
            made += 1
            verdict_label = "发现疑似问题" if result["verdict"] == "suspected" else "无法判断"
            reason = result.get("reason") or ""
            self.repo.insert(
                "review_item",
                {
                    "case_id": self._case_id_of(document["id"]),
                    "document_id": document["id"],
                    "rule_no": rule.rule_no,
                    "source": "ai",
                    "reason_type": "AI 提示",
                    "evidence_text": (result.get("evidence") or "")[:400] or None,
                    "description": f"AI 提示（{rule.name}，{verdict_label}）：{reason}"[:400],
                    "suggested_action": (result.get("suggestion") or "AI 仅供参考，请人工核实")[:300],
                    "status": PENDING,
                    "ai_call_id": result.get("call_id"),
                    "loc_key": f"ai:{document['id']}:{rule.rule_no}",
                },
            )
        return made

    def _conclude(self, case_id: int) -> list[dict[str, Any]]:
        """每份文书算结论并落库；返回概要。"""
        summaries: list[dict[str, Any]] = []
        for doc in self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,)):
            document_id = doc["id"]
            blocks = self.repo.scalar("SELECT COUNT(*) FROM ocr_block WHERE page_id IN (SELECT id FROM document_page WHERE document_id = ?)", (document_id,)) or 0
            hits = self.repo.count("issue", "document_id = ?", (document_id,))
            pending = self.repo.count("review_item", "document_id = ? AND status = 'pending'", (document_id,))
            ran = self.repo.count("rule_run", "document_id = ?", (document_id,))
            blocked = bool((_decoded(doc.get("summary_json"), {}) or {}).get("template_blocked"))
            doc_type = self._doc_type_code(document_id)
            value = conclusion_mod.document_conclusion(
                has_text=blocks > 0,
                doc_type_known=bool(doc_type),
                hits=hits,
                pending_reviews=pending,
                ran_any=ran > 0,
                blocked_by_template=blocked > 0,
            )
            reason = {
                conclusion_mod.FAILED: f"发现 {hits} 个问题项",
                conclusion_mod.NEEDS_REVIEW: f"有 {pending} 项待人工复核" + ("；规则因缺模板未执行" if blocked else ""),
                conclusion_mod.NOT_CHECKABLE: "没有可用文字（空白页或识别失败）" if not blocks else ("文书类型未知，无法选择规则" if not doc_type else "没有适用的规则"),
                conclusion_mod.NO_ISSUE: "已配置的规则均未发现问题",
            }[value]
            summary = {"issues": hits, "pending_reviews": pending, "rules_run": ran, "has_text": blocks > 0, "doc_type": doc_type}
            self.repo.update("document", document_id, {"conclusion": value, "conclusion_reason": reason, "summary_json": summary, "status": "done", "updated_at": now_iso()})
            summaries.append({"document_id": document_id, "title": doc["title"], "conclusion": value, "reason": reason, **summary})
        return summaries

    # ------------------------------------------------------------------ 本地重跑（不重新识别）
    def _stored_lines(self, document_id: int) -> dict[int, list[Line]]:
        """库里已保存的文字块（含人工校正）按页组装成文字行。"""
        out: dict[int, list[Line]] = {}
        for page in self._page_rows(document_id):
            lines: list[Line] = []
            for row in self.repo.list("ocr_block", "page_id = ?", (page["id"],), order="block_index"):
                lines.append(
                    Line(
                        text=row["text"],
                        bbox=_decoded(row.get("bbox_json"), [0.0, 0.0, 0.0, 0.0]),
                        page_index=page["page_index"],
                        confidence=row.get("confidence"),
                        source=row.get("source") or "ocr",
                        index=row["block_index"],
                        block_id=row["id"],
                    )
                )
            out[page["page_index"]] = lines
        return out

    def rerun_rules(
        self,
        case_id: int,
        *,
        only_document: int | None = None,
        operator: Operator | None = None,
        progress: Any = None,
        check_cancel: CancelFn | None = None,
    ) -> dict[str, Any]:
        """按库里已有的文字块（含人工校正）重提字段并重跑本地规则；不重新 OCR/不重新读 PDF。"""
        case = self.repo.get("case_group", case_id)
        if case is None:
            raise KeyError("患者组不存在")
        started = time.perf_counter()
        batch_id = f"B-{now_iso().replace('-', '').replace(':', '').replace('.', '')}"
        targets = self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,))
        if only_document is not None:
            targets = [d for d in targets if d["id"] == only_document]
            if not targets:
                raise KeyError("文书不存在或不属于该患者组")
        manual_fields = self._save_manual_fields(case_id)
        markers = reset_case_results(self.repo, case_id)
        for k, doc in enumerate(targets):
            self._cancel_and_report(progress, check_cancel, 0.05 + 0.55 * k / max(1, len(targets)), f"重提字段：{doc['title']}")
            self.repo.update("document", doc["id"], {"status": "processing", "updated_at": now_iso()})
            lines_by_page = self._stored_lines(doc["id"])
            self._page_quality_items(doc["id"], lines_by_page)
            self._identity_item(doc["id"], lines_by_page)
            field_count, blocked = self._extract_fields(doc, lines_by_page)
            self.repo.update("document", doc["id"], {"summary_json": {"fields": field_count, "template_blocked": blocked}, "updated_at": now_iso()})
        self._restore_manual_fields(manual_fields)
        self._cancel_and_report(progress, check_cancel, 0.75, "执行规则…")
        engine = self.ledger.make_engine(page_image_fn=self.page_image)
        results = engine.run_case(self.ledger.rules(), self.build_case_context(case_id))
        runs, issues, reviews = self._persist_rule_results(results, markers, batch_id, operator)
        self._cancel_and_report(progress, check_cancel, 0.9, "计算结论…")
        summaries = self._conclude(case_id)
        if only_document is None:
            self._suggest_expected(case_id)
        elapsed = round(time.perf_counter() - started, 1)
        if progress:
            progress.report(1.0, f"本地重跑完成（{elapsed:.0f} 秒）")
        return {"batch_id": batch_id, "rules_run": runs, "issues": issues, "reviews": reviews, "elapsed": elapsed, "documents": summaries}

    def refresh_expected(self, case_id: int) -> None:
        """按当前病例概况补齐应有文书建议行（已有确认/记录的不动）。"""
        self._suggest_expected(case_id)

    # ------------------------------------------------------------------ 入口
    def proofread_case(
        self,
        case_id: int,
        *,
        only_document: int | None = None,
        operator: Operator | None = None,
        progress: ProgressFn | None = None,
        check_cancel: CancelFn | None = None,
    ) -> dict[str, Any]:
        """校对一个患者组（或只重跑其中一份文书）。返回批号与各文书概要。"""
        case = self.repo.get("case_group", case_id)
        if case is None:
            raise KeyError("患者组不存在")
        started = time.perf_counter()
        batch_id = f"B-{now_iso().replace('-', '').replace(':', '').replace('.', '')}"
        if only_document is not None:
            doc = self.repo.get("document", only_document)
            if doc is None or doc["case_id"] != case_id:
                raise KeyError("文书不存在或不属于该患者组")
            targets = [doc]
        else:
            targets = self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,))
        # 规则按整个患者组执行（跨文书一致性需要其他文书在场），因此结果始终整组重建，避免其他文书重复累积
        manual_fields = self._save_manual_fields(case_id)
        markers = reset_case_results(self.repo, case_id)
        lines_by_doc: dict[int, dict[int, list[Line]]] = {}
        for k, doc in enumerate(targets):
            self._cancel_and_report(progress, check_cancel, 0.02 + 0.05 * k / max(1, len(targets)), f"开始校对：{doc['title']}")
            self.repo.update("document", doc["id"], {"status": "processing", "updated_at": now_iso()})
            self._image_cache.clear()
            with self.repo.db.write() as conn:
                conn.execute("DELETE FROM ocr_block WHERE page_id IN (SELECT id FROM document_page WHERE document_id = ?)", (doc["id"],))
            lines_by_page = self._recognize_pdf(doc, progress, check_cancel) if doc["source_type"] == PDF else self._recognize_photos(doc, progress)
            self._auto_multimodal_page(doc, lines_by_page, operator)
            self._persist_blocks(doc["id"], lines_by_page)
            self._page_quality_items(doc["id"], lines_by_page)
            self._identity_item(doc["id"], lines_by_page)
            field_count, blocked = self._extract_fields(doc, lines_by_page)
            self._ai_hints(doc, lines_by_page, operator)
            lines_by_doc[doc["id"]] = lines_by_page
            self.repo.update("document", doc["id"], {"summary_json": {"fields": field_count, "template_blocked": blocked}, "updated_at": now_iso()})
        self._restore_manual_fields(manual_fields)
        self._cancel_and_report(progress, check_cancel, 0.75, "执行规则…")
        case_context = self.build_case_context(case_id)
        engine = self.ledger.make_engine(page_image_fn=self.page_image)
        results = engine.run_case(self.ledger.rules(), case_context)
        runs, issues, reviews = self._persist_rule_results(results, markers, batch_id, operator)
        if only_document is None and self.ai.enabled:
            self._cancel_and_report(progress, check_cancel, 0.85, "大模型跨文书语义审核中（输出会实时显示）…")
        ai_rag_reviews = self._ai_case_rag_audit(case_id, operator) if only_document is None else 0
        self._cancel_and_report(progress, check_cancel, 0.9, "计算结论…")
        summaries = self._conclude(case_id)
        if only_document is None:
            self._suggest_expected(case_id)
        elapsed = round(time.perf_counter() - started, 1)
        if progress:
            progress.report(1.0, f"校对完成（{elapsed:.0f} 秒）")
        return {"batch_id": batch_id, "rules_run": runs, "issues": issues, "reviews": reviews + ai_rag_reviews, "elapsed": elapsed, "documents": summaries}

    def _ai_case_rag_audit(self, case_id: int, operator: Operator | None) -> int:
        """整组跨文书 + 本地评价标准 RAG 语义审核（默认关闭，仅 llm.enabled=True 时执行）。"""
        if not self.ai.enabled:
            return 0
        from chartproof.services.ai import AiError
        from chartproof.services.kb_rag import KbRagService
        from chartproof.services.timeline import DocPacket, build_case_digest

        docs = self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,))
        if not docs:
            return 0
        packets: list[DocPacket] = []
        doc_id_by_code: dict[str, int] = {}
        doc_codes: list[str] = []
        for doc in docs:
            code = self._doc_type_code(doc["id"]) or "UNKNOWN"
            doc_id_by_code.setdefault(code, doc["id"])
            doc_codes.append(code)
            page_rows = self._page_rows(doc["id"])
            pages: list[tuple[int, str]] = []
            for p in page_rows:
                blocks = self.repo.list("ocr_block", "page_id = ?", (p["id"],), order="block_index")
                page_txt = "\n".join(str(b.get("text") or "") for b in blocks if b.get("text"))
                pages.append((int(p["page_index"]), page_txt))
            packets.append(DocPacket(doc_code=code, title=str(doc.get("title") or code), pages=pages))

        digest = build_case_digest(packets)
        kb = KbRagService()
        std_rows = self.repo.list("quality_standard", "enabled = 1", ())
        if std_rows:
            kb.load_from_quality_standard_rows(std_rows)
        chunks = kb.retrieve(
            query_text=digest.to_prompt_text(max_timeline_lines=40),
            doc_types=doc_codes,
            event_tags=digest.detected_events,
            top_k=12,
        )
        case = self.repo.get("case_group", case_id) or {}
        identities = [
            {"patient_name": r.get("patient_name"), "inpatient_no": r.get("inpatient_no"), "bed_no": r.get("bed_no")}
            for r in self.repo.list("case_identity", "case_id = ?", (case_id,))
        ]
        identities.append({"patient_name": case.get("patient_name"), "inpatient_no": case.get("inpatient_no"), "bed_no": case.get("bed_no")})
        try:
            res = self.ai.semantic_audit_case(
                digest,
                chunks,
                identities=identities,
                staff_names=[str(r.get("name") or "") for r in self.repo.list("staff", "enabled = 1")],
                admission_date=case.get("admission_date"),
                case_id=case_id,
                operator=operator,
            )
        except AiError as exc:
            import logging

            logging.getLogger(__name__).warning("AI 跨文书语义审核调用失败：%s", exc)
            return 0
        made = 0
        for idx, f in enumerate(res.get("findings") or [], start=1):
            evs = f.get("evidences") or []
            primary_doc_id = doc_id_by_code.get(evs[0]["doc_code"]) if evs else doc_id_by_code.get(doc_codes[0])
            primary_page_id = self._page_id(primary_doc_id, evs[0]["page"]) if (evs and primary_doc_id) else None
            ev_text = " | ".join(f"[{e['doc_code']} P{e['page']}] {e['quote']}" for e in evs)[:400]
            rule_ref = f.get("rule_ref") or {}
            self.repo.insert(
                "review_item",
                {
                    "case_id": case_id,
                    "document_id": primary_doc_id,
                    "page_id": primary_page_id,
                    "rule_no": rule_ref.get("chunk_id") or None,
                    "source": "ai",
                    "reason_type": "AI 语义审核提示",
                    "evidence_text": ev_text or None,
                    "description": f"AI 跨文书审核（{f.get('severity', '提示')}，{rule_ref.get('chunk_id', '')}）：{f.get('reason', '')}"[:400],
                    "suggested_action": (f.get("suggestion") or "AI 仅供参考，请人工核实")[:300],
                    "status": PENDING,
                    "ai_call_id": res.get("call_id"),
                    "loc_key": f"ai_rag:{case_id}:{rule_ref.get('chunk_id', 'x')}:{idx}",
                },
            )
            made += 1
        return made

    def _suggest_expected(self, case_id: int) -> None:
        """整组校对后按病例概况补应有文书建议（已有确认记录的不动）。"""
        from chartproof.services.results import ExpectedDocService

        service = ExpectedDocService(self.repo)
        profile_row = self.repo.find("case_profile", "case_id = ?", (case_id,))
        profile: dict[str, Any] = {}
        if profile_row:
            keys = ("delivery_mode", "analgesia", "critical", "surgery", "newborn_transfer", "discharged", "fetus_count")
            profile = {k: profile_row.get(k) for k in keys}
            profile.update(_decoded(profile_row.get("extra_json"), {}) or {})
        for suggestion in service.suggest(profile):
            row = self.repo.find("doc_type", "code = ?", (suggestion["doc_type"],))
            if row and self.repo.find("expected_document", "case_id = ? AND doc_type_id = ?", (case_id, row["id"])) is None:
                self.repo.insert("expected_document", {"case_id": case_id, "doc_type_id": row["id"], "status": "suggested", "note": f"建议依据：{suggestion['reason']}（初拟口径，待科室确认）", "updated_at": now_iso()})

    # ------------------------------------------------------------------ 图像缓存（签名比对等按需取图）
    def page_image(self, document_id: int, page_index: int) -> Any:
        """给规则引擎的 page_image_fn(document_id, page_index)。"""
        key = (document_id, page_index)
        if key in self._image_cache:
            return self._image_cache[key]
        document = self.documents.get(document_id)
        page = self.repo.find("document_page", "document_id = ? AND page_index = ?", (document_id, int(page_index)))
        if document is None or page is None:
            return None
        try:
            image = self.documents.page_image(document, page)
        except Exception:
            return None
        self._image_cache[key] = image
        return image


def register_tasks(queue: Any, proofreader: Proofreader) -> None:
    """把校对任务注册进任务队列：proofread_document / proofread_case。"""

    def handle_document(payload: dict[str, Any], progress: Any) -> None:
        document_id = payload.get("document_id")
        case_id = payload.get("case_id") or proofreader._case_id_of(document_id)
        proofreader.proofread_case(int(case_id), only_document=int(document_id), operator=None, progress=progress, check_cancel=progress.check)

    def handle_case(payload: dict[str, Any], progress: Any) -> None:
        proofreader.proofread_case(int(payload["case_id"]), progress=progress, check_cancel=progress.check)

    queue.register("proofread_document", handle_document)
    queue.register("proofread_case", handle_case)


__all__ = ["Proofreader", "register_tasks"]

"""文书导入与页面管理（V7 FR-01～FR-05、FR-43、4.3）。

- 导入 PDF 与 JPG/JPEG/PNG/HEIC；BMP/TIFF/WebP 提示转换；单个文件失败不影响其他文件；
- 原始文件只读保存在 originals/<患者组>/<文书>/；工作副本（页面图）存入 working/<文书>/pages/；
- 同一批导入的照片默认合并为一份文书（照片组），可改为每张一份；
- 照片组可增删页、调序、旋转、拆分（一图两页）；任何文书都可把部分页拆出去另成一份；
- PDF 的页序固定按文件原顺序，页面图按需渲染；
- 删除默认为作废（回收站可恢复）；再次导入同一份 PDF 时保留历史文件；
- 库里记录的数据目录内文件一律用相对路径，数据目录整体搬迁后仍然可用。
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from PIL import Image

from chartproof.config import AppPaths
from chartproof.core import pdf
from chartproof.core.imaging.preprocess import load_image, rotate, save_jpeg
from chartproof.core.imaging.regions import split_double_page
from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.audit import DELETE, HIS_MODIFIED, HIS_MODIFIED_UNDO, IMPORT, RESTORE, VOID, AuditLog
from chartproof.services.results import reset_document_results
from chartproof.services.templates import TemplateService
from chartproof.util import json_loads, now_iso, safe_filename, sha256_bytes, sha256_file

PDF = "pdf"
PHOTO_SET = "photo_set"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
CONVERT_HINT_EXTS = {".bmp", ".tif", ".tiff", ".webp"}
SUPPORTED_EXTS = IMAGE_EXTS | CONVERT_HINT_EXTS | {".pdf"}

PENDING = "pending"  # 待校对
PROCESSING = "processing"  # 校对中
DONE = "done"  # 待处理（自动校对完成）
FAILED = "failed"  # 校对失败
HANDLED = "handled"  # 已处理（已在 HIS 修改）
STATUS_LABELS = {PENDING: "待校对", PROCESSING: "校对中", DONE: "待处理", FAILED: "校对失败", HANDLED: "已处理", "void": "已作废"}
PAGE_PENDING = "pending"
PAGE_DONE = "done"
PAGE_FAILED = "failed"


class DocumentService:
    def __init__(self, repo: Repo, paths: AppPaths, settings: Any = None, templates: TemplateService | None = None):
        self.repo = repo
        self.paths = paths
        self.settings = settings
        self.templates = templates
        self.audit = AuditLog(repo)

    def _setting(self, key: str, default: Any) -> Any:
        value = self.settings.get(key) if self.settings is not None else None
        return default if value is None else value

    def _rel(self, path: str | Path | None) -> str | None:
        return self.paths.rel(path) if path is not None else None

    def _abs(self, value: str | Path | None) -> Path | None:
        return self.paths.abs(value)

    # ------------------------------------------------------------------ 文件检查（FR-04）
    def check_file(self, path: str | Path) -> dict[str, Any]:
        """校验格式、大小、是否为空、PDF 是否加密或损坏、图片是否可解码、分辨率是否明显不足。"""
        path = Path(path)
        ext = path.suffix.lower()
        out: dict[str, Any] = {"path": str(path), "name": path.name, "ext": ext, "size": 0, "kind": None, "ok": False, "error": "", "suggestion": "", "page_count": 0, "width": 0, "height": 0, "encrypted": False}
        if not path.exists() or not path.is_file():
            out["error"] = "文件不存在"
            return out
        out["size"] = path.stat().st_size
        limit_mb = int(self._setting("import.max_file_mb", 200))
        if out["size"] == 0:
            out["error"] = "空文件（0 字节）"
            return out
        if limit_mb > 0 and out["size"] > limit_mb * 1024 * 1024:
            out["error"] = f"超过单文件大小上限 {limit_mb} MB"
            out["suggestion"] = "压缩或拆分后重新导出，或在设置中调整上限"
            return out
        if ext == ".pdf":
            out["kind"] = PDF
            info = pdf.inspect_pdf(path)
            out["encrypted"] = bool(info.encrypted)
            if not info.ok:
                out["error"] = info.error or "PDF 无法打开"
                out["suggestion"] = "如果是加密文件，请先取消密码再导出；否则请重新导出"
            else:
                out["ok"] = True
                out["page_count"] = info.page_count
            return out
        if ext in SUPPORTED_EXTS:
            out["kind"] = "image"
            hint = "HEIC 解码失败时请转为 JPG/PNG 后再导入" if ext in {".heic", ".heif"} else "文件可能已损坏，请重新导出或换一种格式"
            try:
                load_image(path, max_side=64)  # 解码一次确认文件可用（同时登记 HEIC 解码器）
                with Image.open(path) as probe:  # 只读文件头取原始分辨率（不缩放、不解码）
                    width, height = probe.size
                    if probe.getexif().get(0x0112, 1) in (5, 6, 7, 8):  # EXIF 方向 5～8：显示时宽高互换
                        width, height = height, width
            except ValueError as exc:
                out["error"] = str(exc)
                out["suggestion"] = hint
                return out
            except OSError as exc:
                out["error"] = f"图片无法解码（{exc}）"
                out["suggestion"] = hint
                return out
            out["ok"] = True
            out["width"], out["height"] = width, height
            if ext in CONVERT_HINT_EXTS:
                out["suggestion"] = f"{ext[1:].upper()} 格式建议转为 JPG 或 PNG 后导入"
            minimum = int(self._setting("import.min_short_side", 800))
            if min(width, height) < minimum:
                out["suggestion"] = (out["suggestion"] + "；" if out["suggestion"] else "") + f"图片短边不足 {minimum} 像素，可能影响识别"
            return out
        out["error"] = f"不支持的文件格式：{ext or '无扩展名'}"
        out["suggestion"] = "支持 PDF、JPG、JPEG、PNG、HEIC；BMP、TIFF、WebP 请先转换"
        return out

    # ------------------------------------------------------------------ 导入（FR-01、FR-02、FR-03）
    def import_files(
        self,
        paths: Sequence[str | Path],
        *,
        case_id: int,
        operator: Operator | None = None,
        doc_type: str | None = None,
        separate_images: bool = False,
        title: str | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> list[dict[str, Any]]:
        """导入一批文件，返回与入参一一对应的结果；单个文件失败不影响其他文件。

        同一批里的照片默认合并为一份照片组文书；separate_images=True 时每张一份。
        """
        if self.repo.get("case_group", case_id) is None:
            raise KeyError("患者组不存在")
        if doc_type and self.templates and self.templates.doc_type_id(doc_type) is None:
            raise ValueError(f"文书类型不存在：{doc_type}")
        checks: list[dict[str, Any]] = []
        for raw in paths:
            check = self.check_file(raw)
            if check["ok"]:
                digest = sha256_file(raw)
                check["sha256"] = digest
                duplicate = self.repo.find("document", "case_id = ? AND file_sha256 = ? AND is_void = 0", (case_id, digest))
                if duplicate:
                    check["ok"] = False
                    check["error"] = f"与已导入的“{duplicate['title']}”内容完全相同（重复导入）"
                    check["suggestion"] = "如需确认修改结果，请在该文书上使用“导入新版本”"
            checks.append(check)
        results: list[dict[str, Any]] = [dict() for _ in checks]
        photo_slots: list[int] = []

        def flush_photos() -> None:
            if photo_slots:
                made = self._create_photo_set([checks[i] for i in photo_slots], case_id, operator, doc_type, title)
                for slot, item in zip(photo_slots, made, strict=False):
                    results[slot] = item
                photo_slots.clear()

        for i, check in enumerate(checks):
            if not check["ok"]:
                flush_photos()
                results[i] = check
            elif check["kind"] == PDF:
                flush_photos()
                results[i] = self._create_pdf_document(check, case_id, operator, doc_type, title)
            else:
                photo_slots.append(i)
                if separate_images:
                    flush_photos()
            if progress:
                progress(i + 1, len(checks), check["name"])
        flush_photos()
        return results

    def _copy_original(self, source: Path, case_id: int, document_id: int) -> Path:
        """把原始文件复制到 originals/<患者组>/<文书>/ 并设为只读；原名保留，重名时加序号。"""
        target_dir = self.paths.original_document_dir(case_id, document_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        stem, suffix = safe_filename(source.stem, fallback="file"), source.suffix
        target = target_dir / f"{stem}{suffix}"
        n = 1
        while target.exists():
            n += 1
            target = target_dir / f"{stem}_{n}{suffix}"
        shutil.copy2(source, target)
        os.chmod(target, stat.S_IREAD)
        return target

    def _import_user(self, operator: Operator | None) -> str | None:
        return operator.name if operator and operator.is_set else None

    def _finish(self, document_id: int, check: dict[str, Any], case_id: int, operator: Operator | None, doc_type: str | None, original: Path) -> dict[str, Any]:
        """导入收尾：登记文件位置与文书类型（只有用户指定的才登记，建议留给用户确认），记入操作日志。"""
        doc_type_id = self.templates.doc_type_id(doc_type) if doc_type and self.templates else None
        template_id = None
        template_version = None
        if doc_type_id and self.templates is not None:
            tpl = self.repo.find("doc_template", "doc_type_id = ? AND status = 'enabled' ORDER BY id DESC", (doc_type_id,))
            if tpl:
                template_id = tpl["id"]
                template_version = tpl["version"]
        self.repo.update("document", document_id, {"doc_type_id": doc_type_id, "template_id": template_id, "template_version": template_version, "source_path": self._rel(original)})
        self.audit.record(IMPORT, operator=operator, object_type="document", object_id=document_id, detail={"case_id": case_id, "file": check["name"], "pages": check.get("page_count", 1), "kind": check["kind"]})
        suggestion = self.suggest_type(check["name"])
        return {**check, "ok": True, "document_id": document_id, "suggested_doc_type": suggestion[0].code if suggestion else None, "suggestion_reason": suggestion[0].reason if suggestion else ""}

    def _create_pdf_document(self, check: dict[str, Any], case_id: int, operator: Operator | None, doc_type: str | None, title: str | None) -> dict[str, Any]:
        now = now_iso()
        document_id = self.repo.insert(
            "document",
            {
                "case_id": case_id,
                "title": safe_filename(Path(title or check["name"]).stem, max_len=80) or "文书",
                "source_type": PDF,
                "source_path": self._rel(Path(check["path"])),
                "file_sha256": check["sha256"],
                "file_size": check["size"],
                "page_count": check["page_count"],
                "status": PENDING,
                "import_user": self._import_user(operator),
                "import_time": now,
                "updated_at": now,
            },
        )
        with self.repo.db.write() as conn:
            for index in range(1, check["page_count"] + 1):
                self.repo.insert("document_page", {"document_id": document_id, "page_index": index, "original_page_no": index, "ocr_status": PAGE_PENDING}, conn=conn)
        original = self._copy_original(Path(check["path"]), case_id, document_id)
        return self._finish(document_id, check, case_id, operator, doc_type, original)

    def _create_photo_set(self, checks: list[dict[str, Any]], case_id: int, operator: Operator | None, doc_type: str | None, title: str | None) -> list[dict[str, Any]]:
        """一组照片合并为一份文书：每张照片一页，按导入顺序排列。"""
        now = now_iso()
        first = checks[0]
        digest = first["sha256"] if len(checks) == 1 else sha256_bytes("\n".join(c["sha256"] for c in checks).encode("utf-8"))
        document_id = self.repo.insert(
            "document",
            {
                "case_id": case_id,
                "title": safe_filename(Path(title or first["name"]).stem, max_len=80) or "照片组",
                "source_type": PHOTO_SET,
                "source_path": self._rel(Path(first["path"])),
                "file_sha256": digest,
                "file_size": sum(c["size"] for c in checks),
                "page_count": len(checks),
                "status": PENDING,
                "import_user": self._import_user(operator),
                "import_time": now,
                "updated_at": now,
            },
        )
        originals = []
        page_ids = []
        for index, check in enumerate(checks, start=1):
            original = self._copy_original(Path(check["path"]), case_id, document_id)
            originals.append(original)
            page_ids.append(self._insert_page(document_id, index, Path(check["path"]), self._rel(original)))
        self._renumber(document_id, page_ids)
        finished = self._finish(document_id, {**first, "page_count": len(checks)}, case_id, operator, doc_type, originals[0])
        return [{**finished, "name": check["name"], "path": check["path"]} for check in checks]

    # ------------------------------------------------------------------ 查询
    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        doc_type = self.repo.get("doc_type", row["doc_type_id"]) if row.get("doc_type_id") else None
        row["doc_type_code"] = doc_type["code"] if doc_type else None
        row["doc_type_name"] = doc_type["name"] if doc_type else None
        return row

    def get(self, document_id: int) -> dict[str, Any] | None:
        row = self.repo.get("document", document_id)
        return self._decorate(row) if row else None

    def list_for_case(self, case_id: int, *, include_void: bool = False) -> list[dict[str, Any]]:
        rows = self.repo.list("document", "case_id = ? AND is_void = 0" if not include_void else "case_id = ?", (case_id,), order="import_time, id")
        return [self._decorate(row) for row in rows]

    def pages(self, document_id: int) -> list[dict[str, Any]]:
        return self.repo.list("document_page", "document_id = ?", (document_id,), order="page_index")

    def page(self, document_id: int, page_index: int) -> dict[str, Any] | None:
        return self.repo.find("document_page", "document_id = ? AND page_index = ?", (document_id, page_index))

    def blocks(self, page_id: int) -> list[dict[str, Any]]:
        rows = self.repo.list("ocr_block", "page_id = ?", (page_id,), order="block_index")
        for row in rows:
            row["corrected"] = bool(row.get("corrected_by"))
        return rows

    def search_text(self, keyword: str, *, case_id: int | None = None, document_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """按关键词搜索识别文字，返回命中的文字块及所在文书、页、位置（FR-15）。"""
        keyword = (keyword or "").strip()
        if not keyword:
            return []
        clauses, params = ["b.text LIKE ?"], [f"%{keyword}%"]
        if document_id is not None:
            clauses.append("p.document_id = ?")
            params.append(document_id)
        elif case_id is not None:
            clauses.append("d.case_id = ?")
            params.append(case_id)
        rows = self.repo.query(
            "SELECT b.id AS block_id, b.text, b.bbox_json, b.confidence, p.id AS page_id, p.page_index, p.document_id, d.title, d.case_id "
            "FROM ocr_block b JOIN document_page p ON p.id = b.page_id JOIN document d ON d.id = p.document_id "
            "WHERE " + " AND ".join(clauses) + " ORDER BY d.id, p.page_index, b.block_index LIMIT ?",
            (*params, limit),
        )
        for row in rows:
            row["bbox"] = json_loads(row.pop("bbox_json"), [])
        return rows

    def suggest_type(self, filename: str, pages: dict | None = None) -> list[Any]:
        """按文件名（和页面文字）给出文书类型建议，按可能性排序。"""
        from chartproof.core.templates.identity import suggest_doc_type

        types = {r["code"]: r["name"] for r in self.repo.list("doc_type", "enabled = 1")}
        return suggest_doc_type(filename, pages or {}, types)

    # ------------------------------------------------------------------ 页面图
    def page_image(self, document: dict[str, Any], page: dict[str, Any], *, dpi: int = 150) -> Any:
        """取页面图（预览、识别、规则共用同一坐标系）。

        照片页读工作副本；PDF 页按需从原文件渲染（应用手动旋转角度）后缓存为工作副本。
        """
        if document["source_type"] != PDF:
            path = self._abs(page.get("image_path"))
            if not path or not path.exists():
                raise FileNotFoundError("页面图不存在，请重新导入这份文书")
            return load_image(path)
        cached = self._abs(page.get("image_path"))
        transform = dict(page.get("transform_json") or {})
        rotation = int(page.get("rotation") or 0)
        if cached and cached.exists() and transform.get("rendered_rotation", 0) == rotation and page.get("width"):
            return load_image(cached)
        source = self._abs(document["source_path"])
        if not source or not source.exists():
            raise FileNotFoundError("原始 PDF 不存在，可能已被移动或删除")
        image = pdf.render_page(source, int(page.get("original_page_no") or page["page_index"]), dpi=dpi)
        if rotation:
            image = rotate(image, rotation)
        out = self.paths.working_document_dir(document["id"]) / "pages"
        path = save_jpeg(image, cached or out / f"p{int(page['page_index']):03d}.jpg", quality=90)
        transform["rendered_rotation"] = rotation
        transform["render_dpi"] = dpi
        self.repo.update("document_page", page["id"], {"image_path": self._rel(path), "width": image.shape[1], "height": image.shape[0], "transform_json": transform})
        return image

    def ensure_page_image(self, document: dict[str, Any], page: dict[str, Any], *, dpi: int = 150) -> Path:
        """页面图文件路径（不存在时渲染）。"""
        self.page_image(document, page, dpi=dpi)
        return self._abs(self.repo.get("document_page", page["id"])["image_path"])

    # ------------------------------------------------------------------ 页面管理（FR-03、FR-07）
    def _page_dir(self, document_id: int) -> Path:
        out = self.paths.working_document_dir(document_id) / "pages"
        out.mkdir(parents=True, exist_ok=True)
        return out

    def _insert_page(self, document_id: int, position: int, source: Path, original_rel: str | None) -> int:
        """把一张照片存为工作副本并登记一页（页序号先用负数占位，由 _renumber 统一重排）。"""
        image = load_image(source, max_side=int(self._setting("ocr.max_side", 2600)))
        out = self._page_dir(document_id)
        path = out / f"p{now_iso()[11:19].replace(':', '')}_{position:03d}.jpg"
        n = 1
        while path.exists():
            n += 1
            path = out / f"p{now_iso()[11:19].replace(':', '')}_{position:03d}_{n}.jpg"
        save_jpeg(image, path, quality=92)
        return self.repo.insert(
            "document_page",
            {
                "document_id": document_id,
                "page_index": -position,
                "image_path": self._rel(path),
                "original_page_no": position,
                "width": int(image.shape[1]),
                "height": int(image.shape[0]),
                "pipeline": "ocr",
                "ocr_status": PAGE_PENDING,
                "transform_json": {"source": "photo", "rotation": 0, "file": original_rel},
            },
        )

    def _renumber(self, document_id: int, order: Sequence[int] | None = None) -> None:
        """按给定的页 id 顺序重排页序号（两步更新避开唯一约束）；未给顺序时按现有页序号。"""
        if order is None:
            order = [p["id"] for p in self.repo.list("document_page", "document_id = ?", (document_id,), order="page_index, id")]
        with self.repo.db.write() as conn:
            for index, page_id in enumerate(order, start=1):
                conn.execute("UPDATE document_page SET page_index = ? WHERE id = ?", (-(1_000_000 + index), page_id))
            for index, page_id in enumerate(order, start=1):
                conn.execute("UPDATE document_page SET page_index = ? WHERE id = ?", (index, page_id))
        self.repo.update("document", document_id, {"page_count": len(order)})

    def _delete_page_rows(self, conn: Any, page_ids: Sequence[int]) -> None:
        for page_id in page_ids:
            conn.execute("DELETE FROM ocr_block WHERE page_id = ?", (page_id,))
            conn.execute("DELETE FROM field_value WHERE page_id = ?", (page_id,))
            conn.execute("DELETE FROM document_page WHERE id = ?", (page_id,))

    def _invalidate(self, document_id: int) -> None:
        """页面结构或文书类型变化后：已有校对结果不再可信，回到“待校对”。"""
        reset_document_results(self.repo, document_id)
        self.repo.update("document", document_id, {"status": PENDING, "conclusion": None, "conclusion_reason": None, "summary_json": {}, "updated_at": now_iso()})

    def _require_photo_set(self, document: dict[str, Any], action: str) -> None:
        if document["source_type"] != PHOTO_SET:
            raise ValueError(f"PDF 文书的页序按文件原顺序，不能{action}；如需调整请拆出页面另成文书")

    def add_pages(self, document_id: int, paths: Sequence[str | Path], *, operator: Operator | None = None, position: int | None = None) -> list[int]:
        """往照片组文书里追加页（放在末尾或指定位置）。先逐个校验，全部通过才写入。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        self._require_photo_set(document, "追加照片页")
        checks = [self.check_file(path) for path in paths]
        for path, check in zip(paths, checks, strict=True):
            if not check["ok"] or check["kind"] != "image":
                raise ValueError(f"{Path(path).name}：{check['error'] or '不是图片'}")
        existing = self.pages(document_id)
        at = len(existing) if position is None else max(0, min(int(position) - 1, len(existing)))
        order = [p["id"] for p in existing]
        added: list[int] = []
        for offset, (path, _check) in enumerate(zip(paths, checks, strict=True)):
            original = self._copy_original(Path(path), document["case_id"], document_id)
            added.append(self._insert_page(document_id, len(existing) + offset + 1, Path(path), self._rel(original)))
        order[at:at] = added
        self._renumber(document_id, order)
        self._invalidate(document_id)
        self.audit.record(IMPORT, operator=operator, object_type="document", object_id=document_id, detail={"action": "追加页", "pages": added, "position": at + 1})
        return added

    def remove_page(self, document_id: int, page_index: int, *, operator: Operator | None = None) -> None:
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        self._require_photo_set(document, "删除页")
        page = self.page(document_id, page_index)
        if page is None:
            raise KeyError("页不存在")
        existing = self.pages(document_id)
        if len(existing) <= 1:
            raise ValueError("这是文书的最后一页，不能删除；如整份不要请作废文书")
        self._invalidate(document_id)  # 先清校对结果，再删页行（issue 等表外键引用页面）
        with self.repo.db.write() as conn:
            self._delete_page_rows(conn, [page["id"]])
        self._renumber(document_id, [p["id"] for p in existing if p["id"] != page["id"]])
        self._invalidate(document_id)
        self.audit.record(DELETE, operator=operator, object_type="document", object_id=document_id, detail={"action": "删除页", "page": page_index})

    def reorder_pages(self, document_id: int, order: Sequence[int], *, operator: Operator | None = None) -> None:
        """按给定顺序重排照片组的页序。order[i] 为原页序号，表示它应排到第 i+1 位。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        self._require_photo_set(document, "调整页序")
        current = self.pages(document_id)
        by_index = {p["page_index"]: p["id"] for p in current}
        if sorted(order) != sorted(by_index):
            raise ValueError("页序必须包含且只包含这份文书的全部页")
        self._renumber(document_id, [by_index[i] for i in order])
        self._invalidate(document_id)
        self.audit.record("reorder_pages", operator=operator, object_type="document", object_id=document_id, detail={"order": [int(i) for i in order]})

    def rotate_page(self, document_id: int, page_index: int, degrees: int, *, operator: Operator | None = None) -> int:
        """手动旋转 90/180/270 度：只改工作副本并记录累计角度，下次校对按新方向识别。返回累计角度。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        page = self.page(document_id, page_index)
        if page is None:
            raise KeyError("页不存在")
        degrees = int(degrees) % 360
        if degrees % 90:
            raise ValueError("只能旋转 90° 的整数倍")
        if degrees == 0:
            return int(page.get("rotation") or 0)
        image = self.page_image(document, page)
        image = rotate(image, degrees)
        path = self._abs(page.get("image_path")) or self._page_dir(document_id) / f"p{page_index:03d}.jpg"
        save_jpeg(image, path, quality=92)
        rotation = (int(page.get("rotation") or 0) + degrees) % 360
        transform = dict(page.get("transform_json") or {})
        transform["rotation"] = rotation
        transform["rendered_rotation"] = rotation
        with self.repo.db.write() as conn:
            conn.execute("DELETE FROM ocr_block WHERE page_id = ?", (page["id"],))
            conn.execute("DELETE FROM field_value WHERE page_id = ?", (page["id"],))
            self.repo.update(
                "document_page",
                page["id"],
                {"rotation": rotation, "image_path": self._rel(path), "width": int(image.shape[1]), "height": int(image.shape[0]), "is_text_pdf": 0, "text_layer_status": None, "pipeline": None, "mean_confidence": None, "quality_flags_json": [], "transform_json": transform, "ocr_status": PAGE_PENDING},
                conn=conn,
            )
        self._invalidate(document_id)
        self.audit.record("rotate_page", operator=operator, object_type="document", object_id=document_id, detail={"page": page_index, "degrees": degrees})
        return rotation

    def split_page(self, document_id: int, page_index: int, *, gutter_x: float | None = None, operator: Operator | None = None) -> list[int]:
        """一张照片含两页并排时拆成两页：自动检测中缝，或按给定的归一化横坐标手动切分。返回 [左页 id, 右页 id]。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        page = self.page(document_id, page_index)
        if page is None:
            raise KeyError("页不存在")
        image = self.page_image(document, page)
        height, width = image.shape[:2]
        if gutter_x is None:
            left, right, info = split_double_page(image)
            if left is None or right is None:
                raise ValueError(f"没有检测到中缝（{info.get('reason') or '原因未知'}），请在页面上手动指定切分位置")
            gutter = list(info["gutter"])
        else:
            x = max(1, min(width - 1, round(float(gutter_x) * width)))
            left, right = image[:, :x], image[:, x:]
            gutter = [x / width, x / width]
        out = self._page_dir(document_id)
        left_path = save_jpeg(left, out / f"split_{page['id']:05d}_left.jpg", quality=92)
        right_path = save_jpeg(right, out / f"split_{page['id']:05d}_right.jpg", quality=92)
        existing = self.pages(document_id)
        with self.repo.db.write() as conn:
            conn.execute("DELETE FROM ocr_block WHERE page_id = ?", (page["id"],))
            conn.execute("DELETE FROM field_value WHERE page_id = ?", (page["id"],))
            for sheet, path, piece in (("left", left_path, left), ("right", right_path, right)):
                transform = {**(page.get("transform_json") or {}), "split": {"sheet": sheet, "gutter": gutter}}
                data = {"sheet_index": sheet, "image_path": self._rel(path), "width": int(piece.shape[1]), "height": int(piece.shape[0]), "is_text_pdf": 0, "text_layer_status": None, "pipeline": "ocr", "mean_confidence": None, "quality_flags_json": [], "transform_json": transform, "ocr_status": PAGE_PENDING}
                if sheet == "left":
                    self.repo.update("document_page", page["id"], data, conn=conn)
                else:
                    right_id = self.repo.insert("document_page", {"document_id": document_id, "page_index": -page_index, "original_page_no": page.get("original_page_no"), "rotation": page.get("rotation") or 0, **data}, conn=conn)
        order = []
        for item in existing:
            order.append(item["id"])
            if item["id"] == page["id"]:
                order.append(right_id)
        self._renumber(document_id, order)
        self._invalidate(document_id)
        self.audit.record("split_page", operator=operator, object_type="document", object_id=document_id, detail={"page": page_index, "gutter": gutter})
        return [page["id"], right_id]

    def split_document(self, document_id: int, page_indexes: Sequence[int], *, operator: Operator | None = None, target_case_id: int | None = None, title: str = "") -> int:
        """把指定页拆出去另成一份文书（可放入另一个患者组）。"""
        document = self.get(document_id)
        if document is None or not page_indexes:
            raise ValueError("请选择要拆出的页")
        pages = {p["page_index"]: p for p in self.pages(document_id)}
        if not set(page_indexes) <= set(pages):
            raise KeyError("页不存在")
        if len(page_indexes) == len(pages):
            raise ValueError("不能拆出全部页；如需调整归组请使用“调整到其他患者组”")
        target_case = target_case_id or document["case_id"]
        if self.repo.get("case_group", target_case) is None:
            raise KeyError("目标患者组不存在")
        is_pdf = document["source_type"] == PDF
        now = now_iso()
        new_id = self.repo.insert(
            "document",
            {
                "case_id": target_case,
                "identity_id": document.get("identity_id"),
                "doc_type_id": document.get("doc_type_id") if is_pdf else None,
                "title": safe_filename(title, max_len=80) or f"{document['title']}（拆出）",
                "source_type": document["source_type"],
                "source_path": document["source_path"],
                "file_sha256": document.get("file_sha256") if is_pdf else None,
                "file_size": document.get("file_size") if is_pdf else None,
                "status": PENDING,
                "import_user": self._import_user(operator),
                "import_time": now,
                "updated_at": now,
            },
        )
        selected = sorted((pages[i] for i in page_indexes), key=lambda p: p["page_index"])
        self._invalidate(document_id)  # 先清两份文书的校对结果，再删页行
        self._invalidate(new_id)
        out = self._page_dir(new_id)
        for position, page in enumerate(selected, start=1):
            if is_pdf:
                self.repo.insert("document_page", {"document_id": new_id, "page_index": -position, "original_page_no": page.get("original_page_no") or page["page_index"], "rotation": page.get("rotation") or 0, "ocr_status": PAGE_PENDING})
            else:
                src_image = self._abs(page.get("image_path"))
                dest = out / f"p{page['id']:05d}.jpg"
                if src_image and src_image.exists():
                    shutil.copy2(src_image, dest)
                self.repo.insert(
                    "document_page",
                    {
                        "document_id": new_id,
                        "page_index": -position,
                        "original_page_no": position,
                        "sheet_index": page.get("sheet_index"),
                        "rotation": page.get("rotation") or 0,
                        "image_path": self._rel(dest) if dest.exists() else None,
                        "width": page.get("width"),
                        "height": page.get("height"),
                        "pipeline": "ocr",
                        "ocr_status": PAGE_PENDING,
                        "transform_json": dict(page.get("transform_json") or {}),
                    },
                )
        with self.repo.db.write() as conn:
            self._delete_page_rows(conn, [p["id"] for p in selected])
        self._renumber(new_id)
        self._renumber(document_id)
        self.audit.record("split_document", operator=operator, object_type="document", object_id=new_id, detail={"from": document_id, "pages": [int(i) for i in page_indexes], "case_id": target_case})
        return new_id

    def merge_documents(self, document_ids: Sequence[int], *, target_id: int | None = None, operator: Operator | None = None) -> int:
        """合并多份照片组文书（FR-03）：源文书的页面按顺序复制追加到目标文书末尾，源文书作废（原始文件保留）。"""
        ids = [int(i) for i in dict.fromkeys(document_ids)]
        if len(ids) < 2:
            raise ValueError("合并至少需要两份照片组文书")
        target_id = int(target_id if target_id is not None else ids[0])
        if target_id not in ids:
            raise KeyError("目标文书不在合并列表里")
        docs = {doc_id: self.get(doc_id) for doc_id in ids}
        if any(doc is None for doc in docs.values()):
            raise KeyError("文书不存在")
        if any(doc["source_type"] != PHOTO_SET for doc in docs.values() if doc):
            raise ValueError("只有照片组文书可以合并；PDF 文书按文件原顺序成页")
        if len({doc["case_id"] for doc in docs.values() if doc}) > 1:
            raise ValueError("只能合并同一患者组内的文书；跨组请使用“调整到其他患者组”")
        target = docs[target_id]
        assert target is not None
        self._invalidate(target_id)  # 先清结果，再改页面结构
        out = self._page_dir(target_id)
        existing = self.pages(target_id)
        next_no = max((p.get("original_page_no") or 0 for p in existing), default=0)
        new_ids: list[int] = []
        for source_id in ids:
            if source_id == target_id:
                continue
            self._invalidate(source_id)
            for page in self.pages(source_id):
                next_no += 1
                src = self._abs(page.get("image_path"))
                dest = out / f"merge_{source_id}_{page['id']}.jpg"
                if src and src.exists():
                    shutil.copy2(src, dest)
                new_id = self.repo.insert(
                    "document_page",
                    {
                        "document_id": target_id,
                        "page_index": -(len(existing) + len(new_ids) + 1),
                        "original_page_no": next_no,
                        "sheet_index": page.get("sheet_index"),
                        "rotation": page.get("rotation") or 0,
                        "image_path": self._rel(dest) if dest.exists() else None,
                        "width": page.get("width"),
                        "height": page.get("height"),
                        "pipeline": "ocr",
                        "ocr_status": PAGE_PENDING,
                        "transform_json": dict(page.get("transform_json") or {}),
                    },
                )
                new_ids.append(new_id)
            self.repo.update("document", source_id, {"is_void": 1, "status": PENDING, "conclusion": None, "conclusion_reason": None, "summary_json": {}, "updated_at": now_iso()})
        self._renumber(target_id, [p["id"] for p in existing] + new_ids)
        self._invalidate(target_id)
        self.audit.record(IMPORT, operator=operator, object_type="document", object_id=target_id, detail={"action": "合并照片组文书", "sources": [i for i in ids if i != target_id], "added_pages": len(new_ids)})
        return target_id

    # ------------------------------------------------------------------ 文书类型、模板（FR-05、FR-20）
    def set_doc_type(self, document_id: int, doc_type_code: str | None, *, operator: Operator | None = None, template_id: int | None = None) -> None:
        """指定文书类型和模板（最终由用户确认或修改）。未指定模板时取该类型当前启用的版本。"""
        if self.templates is None:
            raise RuntimeError("未配置模板服务")
        code = doc_type_code.strip().upper() if doc_type_code else None
        doc_type_id = self.templates.doc_type_id(code) if code else None
        if code and doc_type_id is None:
            raise ValueError(f"文书类型不存在：{code}")
        if template_id is not None:
            template = self.templates.get(template_id)
            if template is None:
                raise KeyError("模板不存在")
            if template.doc_type_code != code:
                raise ValueError(f"模板“{template.name}”属于{template.doc_type_code}，不能用于{code or '未分类'}文书")
            version = template.version
        else:
            row = self.repo.find("doc_template", "doc_type_id = ? AND status = 'enabled' ORDER BY id DESC", (doc_type_id,)) if doc_type_id else None
            template_id = row["id"] if row else None
            version = row["version"] if row else None
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        self.repo.update("document", document_id, {"doc_type_id": doc_type_id, "template_id": template_id, "template_version": version, "updated_at": now_iso()})
        if (document.get("doc_type_id"), document.get("template_id")) != (doc_type_id, template_id):
            self._invalidate(document_id)
        self.audit.record("set_doc_type", operator=operator, object_type="document", object_id=document_id, detail={"doc_type": code, "template_version": version})

    # ------------------------------------------------------------------ 状态流转（4.3）、再次导入（4.5）
    def set_status(self, document_id: int, status: str, *, reason: str | None = None, summary: dict[str, Any] | None = None, conclusion: str | None = None) -> None:
        data: dict[str, Any] = {"status": status, "updated_at": now_iso()}
        if reason is not None:
            data["conclusion_reason"] = reason
        if summary is not None:
            data["summary_json"] = summary
        if conclusion is not None:
            data["conclusion"] = conclusion
        self.repo.update("document", document_id, data)

    def set_void(self, document_id: int, void: bool, *, operator: Operator | None = None) -> None:
        self.repo.update("document", document_id, {"is_void": int(void), "updated_at": now_iso()})
        title = (self.get(document_id) or {}).get("title")
        self.audit.record(VOID if void else RESTORE, operator=operator, object_type="document", object_id=document_id, detail={"action": "作废" if void else "恢复", "title": title})

    def mark_his_modified(self, document_id: int, done: bool, *, operator: Operator | None = None, remark: str | None = None) -> str:
        """标记“已在 HIS 修改（已处理）”，或撤销回到待处理。记录当前操作人、时间与留痕。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        status = HANDLED if done else DONE
        self.repo.update("document", document_id, {"status": status, "updated_at": now_iso()})
        self.audit.trace("his_modified" if done else "his_modified_undo", document_id=document_id, remark=remark, operator=operator)
        self.audit.record(HIS_MODIFIED if done else HIS_MODIFIED_UNDO, operator=operator, object_type="document", object_id=document_id, detail={"remark": remark})
        return status

    def reimport(self, document_id: int, path: str | Path, *, operator: Operator | None = None, note: str | None = None) -> int:
        """再次导入同一份 PDF 文书的新版本：旧文件进入历史，页面重建，校对结果清空待重跑。"""
        document = self.get(document_id)
        if document is None:
            raise KeyError("文书不存在")
        if document["source_type"] != PDF:
            raise ValueError("只有 PDF 文书可以导入新版本；照片组请直接追加页")
        check = self.check_file(path)
        if not check["ok"]:
            raise ValueError(check["error"])
        if check["kind"] != PDF:
            raise ValueError("当前文书是 PDF，新版本也应为 PDF")
        digest = sha256_file(path)
        if digest == document.get("file_sha256"):
            raise ValueError("新文件与当前文件内容完全相同")
        version_no = self.repo.count("document_source_history", "document_id = ?", (document_id,)) + 1
        self.repo.insert(
            "document_source_history",
            {"document_id": document_id, "version_no": version_no, "source_path": document["source_path"], "file_sha256": document.get("file_sha256"), "import_user": document.get("import_user"), "import_time": document.get("import_time") or now_iso(), "note": note or "再次导入前的版本"},
        )
        original = self._copy_original(Path(path), document["case_id"], document_id)
        reset_document_results(self.repo, document_id)  # 先清校对结果，再删页行
        with self.repo.db.write() as conn:
            self._delete_page_rows(conn, [p["id"] for p in self.pages(document_id)])
            conn.execute("DELETE FROM field_value WHERE document_id = ?", (document_id,))
            for index in range(1, check["page_count"] + 1):
                self.repo.insert("document_page", {"document_id": document_id, "page_index": index, "original_page_no": index, "ocr_status": PAGE_PENDING}, conn=conn)
        self.repo.update(
            "document",
            document_id,
            {"source_path": self._rel(original), "file_sha256": digest, "file_size": check["size"], "page_count": check["page_count"], "status": PENDING, "conclusion": None, "conclusion_reason": None, "summary_json": {}, "import_time": now_iso(), "updated_at": now_iso()},
        )
        self.audit.record(IMPORT, operator=operator, object_type="document", object_id=document_id, detail={"action": "导入新版本", "version_no": version_no, "file": check["name"]})
        return version_no

    def source_history(self, document_id: int) -> list[dict[str, Any]]:
        return self.repo.list("document_source_history", "document_id = ?", (document_id,), order="version_no DESC")


__all__ = [
    "CONVERT_HINT_EXTS",
    "DONE",
    "FAILED",
    "HANDLED",
    "IMAGE_EXTS",
    "PAGE_DONE",
    "PAGE_FAILED",
    "PAGE_PENDING",
    "PDF",
    "PENDING",
    "PHOTO_SET",
    "PROCESSING",
    "STATUS_LABELS",
    "DocumentService",
]

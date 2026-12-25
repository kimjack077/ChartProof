"""V8 智能审核与反馈纠偏：PDF 文字提取、跨文书摘要、技能+RAG+大模型审核、证据核验、反馈草稿。"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from .config import V8Paths
from .llm import LlmCancelled, LlmClient
from .log import log_error, log_info, log_warning
from .store import V8Store, guess_doc_type
from .util import now_iso, safe_filename

ALLOWED_CATEGORIES = ("跨文书矛盾", "记录缺失", "临床逻辑", "时间错误", "术语规范", "其他")
ALLOWED_SEVERITIES = ("高", "中", "低")
MARKDOWN_FORMAT_MARK = "解析增强版v2"  # 解析格式标记：缺少该标记的旧文书在下次审核时按新版解析重建 Markdown
# 超大病例保护：云端模型上下文约 1M tokens（中文约 1 字≈1 token）；摘要包超过阈值时按文书轮流压缩表格原文，避免整包超限
MAX_DIGEST_CHARS = 800_000
MAX_TABLE_CHARS_WHEN_LARGE = 500_000


# ------------------------------------------------------------------ PDF 导入与预览

def _parse_pdf_file(file_path: Path, original_name: str) -> dict[str, Any]:
    """解析 PDF 文件：文字层直接提取（不默认 OCR），返回页面文本/坐标与解析摘要。"""
    from . import pdf

    info = pdf.inspect_pdf(file_path)
    if not info.ok:
        raise ValueError(info.error or "PDF 无法解析")
    texts = pdf.extract_text(file_path, info)
    # 文字较少但仍有文字的页（low）也直接提取，避免只有几行文字的页面被误判为无文字层
    low_pages = [p.index for p in info.pages if p.status == "low"]
    if low_pages:
        import pdfplumber

        from .pdf import _display_box

        with pdfplumber.open(file_path) as pp:
            for idx in low_pages:
                if idx - 1 >= len(pp.pages):
                    continue
                try:
                    page_obj = pp.pages[idx - 1]
                    texts[idx - 1] = pdf.lines_from_chars(page_obj.chars, _display_box(page_obj))
                except Exception:  # noqa: BLE001
                    continue
    md_texts, table_count = pdf.pages_to_markdown(file_path, texts)
    pages: list[dict[str, Any]] = []
    ok_pages = 0
    for page in info.pages:
        lines = texts[page.index - 1] if page.index - 1 < len(texts) else []
        blocks = [
            {"text": line.text, "bbox": list(line.bbox), "index": line.index}
            for line in lines
            if str(line.text or "").strip()
        ]
        page_pipeline = page.pipeline
        status = page.status
        reason = page.reason if page.status != "ok" else ""
        if page_pipeline != "text_pdf" and page.status == "low" and blocks:
            page_pipeline = "text_pdf"
            status = "ok"
            reason = ""
        if page_pipeline == "text_pdf":
            ok_pages += 1
            page_text = md_texts[page.index - 1] if page.index - 1 < len(md_texts) and md_texts[page.index - 1].strip() else "\n".join(b["text"] for b in blocks)
        else:
            page_text = ""
        pages.append(
            {
                "page_index": page.index,
                "text": page_text,
                "blocks": blocks,
                "pipeline": page_pipeline,
                "text_layer_status": status,
                "reason": reason,
            }
        )
    title = Path(original_name).stem.strip() or "未命名文书"
    # 文书类别优先看 PDF 正文标题/表头（医院导出文件名常是患者姓名或随机编号），再用文件名兜底
    head_text = "\n".join(
        "\n".join(str(b.get("text") or "") for b in page.get("blocks") or []) + "\n" + str(page.get("text") or "")[:400]
        for page in pages[:2]
    )
    doc_type = guess_doc_type(title)
    type_basis = "文件名" if doc_type else ""
    if doc_type is None:
        doc_type = guess_doc_type(head_text)
        type_basis = "正文标题" if doc_type else ""
    note = f"共 {info.page_count} 页：{ok_pages} 页文字层直接提取"
    if ok_pages < info.page_count:
        note += f"，{info.page_count - ok_pages} 页无有效文字层（MVP 暂不 OCR）"
    if ok_pages:
        note += f"，已生成 Markdown 表格（{table_count} 个）" if table_count else "，已生成 Markdown 文本"
        note += f"，{MARKDOWN_FORMAT_MARK}"
    if type_basis:
        note += f"，类别识别依据：{type_basis}"
    return {
        "title": title,
        "doc_type": doc_type,
        "page_count": info.page_count,
        "parse_note": note,
        "pages": pages,
    }


_LABEL_WORD_SET = {
    "性别", "年龄", "科室", "科别", "床号", "住院号", "病案号", "入院日期", "出院日期", "姓名",
    "孕产次", "预产期", "胎位", "诊断", "备注", "日期", "时间",
}
_NEXT_IDENTITY_LABEL = r"(?:性\s*别|年\s*龄|病\s*案\s*号|住\s*院\s*号|科\s*室|科\s*别|床\s*号|入\s*院\s*日\s*期|孕\s*产\s*次|预\s*产\s*期|胎\s*位|诊\s*断)"
_DATE_LIKE_RE = re.compile(r"^\s*(?:19|20)\d{2}\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2})?")


def _clean_identity_text(text: str) -> str:
    """把 Markdown 表格管道符与常见分隔符统一为空白，兼容“| 姓名 | 李小明 |”形式。"""
    return re.sub(r"[|｜]", " ", str(text or ""))


def _parse_identity_text(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    raw = _clean_identity_text(text)

    def _next_label_boundary(rest: str) -> str:
        # 取标签后到下一个已知标签/换行/标点之间的值
        stop = re.search(rf"(?=\s*(?:{_NEXT_IDENTITY_LABEL})|\n|[;；,，])", rest)
        return rest[: stop.start()] if stop else rest

    m = re.search(r"姓\s*名\s*[:：]?\s*", raw)
    if m:
        value = _next_label_boundary(raw[m.end():])
        name = re.sub(r"\s+", "", value).strip("·")
        if (
            2 <= len(name) <= 12
            and re.fullmatch(r"[\u4e00-\u9fff·]+", name)
            and name not in _LABEL_WORD_SET
            and not re.search(r"日期|性别|年龄|科室|住院|病案|床号", name)
        ):
            info["patient_name"] = name
    m = re.search(r"(?:病\s*案\s*号|住\s*院\s*号)\s*[:：]?\s*", raw)
    if m:
        value = _next_label_boundary(raw[m.end():]).strip()
        token = re.match(r"[A-Za-z0-9][A-Za-z0-9_\-]{2,29}", value)
        if token:
            candidate = token.group(0).strip()
            if candidate not in _LABEL_WORD_SET and not _DATE_LIKE_RE.match(candidate):
                info["inpatient_no"] = candidate
    m = re.search(r"床\s*号\s*[:：]?\s*", raw)
    if m:
        value = _next_label_boundary(raw[m.end():]).strip()
        token = re.match(r"[A-Za-z0-9\u4e00-\u9fff]{1,8}", value)
        if token:
            candidate = token.group(0).strip()
            if candidate not in _LABEL_WORD_SET and not _DATE_LIKE_RE.match(candidate) and not candidate.startswith(("住院", "病案", "性别", "年龄", "科室")):
                info["bed_no"] = candidate
    m = re.search(r"入\s*院\s*日\s*期\s*[:：]?\s*(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?", raw)
    if m:
        info["admission_date"] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    # HIS 打印文本中“科室 产房/科别 产房”不一定带冒号
    m = re.search(r"(?:科\s*室|科\s*别)\s*[:：]?\s*", raw)
    if m:
        value = _next_label_boundary(raw[m.end():]).strip()
        token = re.match(r"[\u4e00-\u9fff]{2,10}", value)
        if token:
            candidate = token.group(0)
            if candidate not in _LABEL_WORD_SET and not _DATE_LIKE_RE.match(candidate):
                info["department"] = candidate
    return info


def _extract_identity(pages: list[dict[str, Any]]) -> dict[str, str]:
    """从 PDF 文字层自动识别患者基本信息（姓名/住院号/床号/入院日期/科室）。

    优先使用原始坐标文字行 blocks（不受表格转 Markdown 排版影响）；每个字段分别向后页补齐，
    避免前两页只找到病案号就停止扫描导致姓名/入院日期漏识别。
    """
    page_texts: list[str] = []
    for page in pages:
        blocks = page.get("blocks") or []
        block_text = "\n".join(str(b.get("text") or "") for b in blocks if str(b.get("text") or "").strip())
        text = str(page.get("text") or "")
        page_texts.append(block_text if block_text.strip() else text)
    info: dict[str, str] = {}
    wanted = ("patient_name", "inpatient_no", "bed_no", "admission_date", "department")
    for text in page_texts:
        if not text.strip():
            continue
        parsed = _parse_identity_text(text)
        for key in wanted:
            if key not in info and parsed.get(key):
                info[key] = parsed[key]
        if all(k in info for k in wanted):
            break
    return info


_NEWBORN_NAME_SUFFIX_RE = re.compile(r"(?:之子|之女)$")


def _main_inpatient_no(value: Any) -> str:
    """剥离病案号尾部的下划线分支（如 1008833_1、1008833_2、1008833_12），得到完整初始建档主号。

    不处理连字符，避免误伤 ZY2026-001 这类本身含连字符的住院号。
    """
    text = str(value or "").strip()
    return re.sub(r"(?:_\d+)+$", "", text)


def _has_branch_suffix(value: Any) -> bool:
    return bool(re.search(r"(?:_\d+)+$", str(value or "").strip()))


def _normalize_patient_name(value: Any) -> str:
    """姓名归一：去掉空格，并把“某某之子/某某之女”还原为孕妇姓名“某某”。"""
    text = re.sub(r"\s+", "", str(value or "").strip())
    return _NEWBORN_NAME_SUFFIX_RE.sub("", text)


def _find_import_case(store: V8Store, identity: dict[str, str]) -> dict[str, Any] | None:
    """匹配已有病例：以病案号主号为最关键依据，其次按归一后的姓名匹配。

    归类规则：
    1. 病案号去掉尾部下划线分支（_1/_2/...）后主号一致即为同一患者病例，不因入院日期或“某某之子/女”姓名差异拆分；
    2. “某某之子/某某之女”代表孕妇“某某”，姓名比较前统一去掉“之子/之女”后缀；
    3. 双方都有病案号且主号不同视为不同患者，不再按姓名归并；
    4. 一方缺病案号时可按归一姓名匹配；同名候选唯一才归并，多个同名病例不静默选择。
    """
    inpatient = _main_inpatient_no(identity.get("inpatient_no"))
    raw_inpatient = str(identity.get("inpatient_no") or "").strip()
    name_key = _normalize_patient_name(identity.get("patient_name"))
    name_candidates: list[dict[str, Any]] = []
    for case in store.list_cases():
        case_raw_inpatient = str(case.get("inpatient_no") or "").strip()
        case_inpatient = _main_inpatient_no(case_raw_inpatient)
        if inpatient and case_inpatient:
            if inpatient == case_inpatient:
                return case
            continue
        # 双方都有病案号但主号不同（或无法提取主号）：视为不同患者，不能按姓名归并
        if raw_inpatient and case_raw_inpatient:
            continue
        case_name_key = _normalize_patient_name(case.get("patient_name"))
        if name_key and case_name_key and name_key == case_name_key:
            name_candidates.append(case)
    if len(name_candidates) == 1:
        return name_candidates[0]
    return None


def _resolve_identity_case(store: V8Store, identity: dict[str, str]) -> tuple[dict[str, Any], bool]:
    """按识别出的患者身份匹配已有病例，匹配不到则新建；返回 (病例, 是否新建)。"""
    case = _find_import_case(store, identity)
    if case is None:
        return store.create_case(identity), True
    changes: dict[str, Any] = {}
    for key in ("patient_name", "inpatient_no", "department", "bed_no", "admission_date"):
        incoming = str(identity.get(key) or "").strip()
        existing = str(case.get(key) or "").strip()
        if incoming and not existing:
            changes[key] = incoming
    incoming_name = re.sub(r"\s+", "", str(identity.get("patient_name") or "").strip())
    existing_name = re.sub(r"\s+", "", str(case.get("patient_name") or "").strip())
    incoming_no = str(identity.get("inpatient_no") or "").strip()
    existing_no = str(case.get("inpatient_no") or "").strip()
    main_incoming = _main_inpatient_no(incoming_no)
    main_existing = _main_inpatient_no(existing_no)
    same_person = bool(
        (main_incoming and main_existing and main_incoming == main_existing)
        or (_normalize_patient_name(incoming_name) and _normalize_patient_name(incoming_name) == _normalize_patient_name(existing_name))
    )
    if same_person:
        # 优先保留主患者（不带 之子/之女）的姓名，避免病例长期显示为“某某之子/女”
        if incoming_name and not _NEWBORN_NAME_SUFFIX_RE.search(incoming_name) and (not existing_name or _NEWBORN_NAME_SUFFIX_RE.search(existing_name)):
            changes["patient_name"] = incoming_name
        # 同一主号下优先使用无下划线的完整初始建档病案号，替代 _1/_2 分支号
        if incoming_no and not _has_branch_suffix(incoming_no) and _has_branch_suffix(existing_no) and main_incoming and main_incoming == main_existing:
            changes["inpatient_no"] = incoming_no
    if changes:
        store.update_case(case["id"], changes)
        case = store.get_case(case["id"]) or case
    return case, False


def import_pdf_bytes(paths: V8Paths, store: V8Store, case_id: int, filename: str, data: bytes) -> dict[str, Any]:
    """保存并解析一份 PDF，归入指定病例（用于病例详情内继续上传）。"""
    if not data:
        raise ValueError("文件内容为空")
    original_name = Path(str(filename).replace("\\", "/")).name or "document.pdf"
    if not original_name.lower().endswith(".pdf"):
        raise ValueError("V8 MVP 目前仅支持 PDF 文档")
    safe = safe_filename(original_name, max_len=80, fallback=f"{uuid.uuid4().hex[:8]}.pdf")
    if not safe.lower().endswith(".pdf"):
        safe += ".pdf"
    case_dir = paths.originals_dir / str(case_id)
    case_dir.mkdir(parents=True, exist_ok=True)
    stored_path = case_dir / f"{uuid.uuid4().hex[:8]}_{safe}"
    stored_path.write_bytes(data)
    try:
        parsed = _parse_pdf_file(stored_path, original_name)
        rel_path = str(stored_path.relative_to(paths.data_dir)).replace("\\", "/")
        doc_id = store.add_document(
            case_id,
            title=parsed["title"],
            doc_type=parsed["doc_type"],
            original_name=original_name,
            stored_path=rel_path,
            page_count=parsed["page_count"],
            parse_note=parsed["parse_note"],
            pages=parsed["pages"],
        )
        doc = store.get_document(doc_id)
        if doc is None:
            raise RuntimeError("文书保存失败")
        return doc
    except Exception:
        try:
            stored_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _prepare_pdf_upload(paths: V8Paths, filename: str, data: bytes) -> dict[str, Any]:
    """校验并解析上传的 PDF 到临时文件，返回稍后可落库的预备记录。"""
    if not data:
        raise ValueError("文件内容为空")
    original_name = Path(str(filename).replace("\\", "/")).name or "document.pdf"
    if not original_name.lower().endswith(".pdf"):
        raise ValueError("V8 MVP 目前仅支持 PDF 文档")
    safe = safe_filename(original_name, max_len=80, fallback=f"{uuid.uuid4().hex[:8]}.pdf")
    if not safe.lower().endswith(".pdf"):
        safe += ".pdf"
    upload_dir = paths.working_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    temp_path = upload_dir / f"{uuid.uuid4().hex[:10]}.pdf"
    temp_path.write_bytes(data)
    try:
        parsed = _parse_pdf_file(temp_path, original_name)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    identity = _extract_identity(parsed["pages"])
    has_identity = bool(identity.get("patient_name") or identity.get("inpatient_no"))
    weak_identity = bool(has_identity and not identity.get("inpatient_no"))
    return {
        "filename": filename,
        "original_name": original_name,
        "safe": safe,
        "temp_path": temp_path,
        "parsed": parsed,
        "identity": identity,
        "has_identity": has_identity,
        "weak_identity": weak_identity,
        "file_hash": hashlib.sha256(data).hexdigest(),
    }


def _store_prepared_pdf(paths: V8Paths, store: V8Store, prep: dict[str, Any], case: dict[str, Any], *, created_case: bool = False, reassigned: bool = False) -> dict[str, Any]:
    """把已解析预备记录保存到指定病例；相同内容重复时返回 duplicate 标记并跳过。"""
    case_id = int(case["id"])
    existing = store.find_duplicate_document(case_id, prep["file_hash"])
    if existing is not None:
        try:
            prep["temp_path"].unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "case": store.get_case(case_id) or case,
            "document": existing,
            "identity": prep["identity"],
            "created_case": created_case,
            "reassigned": reassigned,
            "identity_unverified": not prep["has_identity"],
            "weak_identity": bool(prep.get("weak_identity")),
            "duplicate": True,
        }
    case_dir = paths.originals_dir / str(case_id)
    case_dir.mkdir(parents=True, exist_ok=True)
    stored_path: Path | None = None
    try:
        stored_path = case_dir / f"{uuid.uuid4().hex[:8]}_{prep['safe']}"
        prep["temp_path"].replace(stored_path)
        rel_path = str(stored_path.relative_to(paths.data_dir)).replace("\\", "/")
        parsed = prep["parsed"]
        doc_id = store.add_document(
            case_id,
            title=parsed["title"],
            doc_type=parsed["doc_type"],
            original_name=prep["original_name"],
            stored_path=rel_path,
            page_count=parsed["page_count"],
            parse_note=parsed["parse_note"],
            pages=parsed["pages"],
            file_hash=prep["file_hash"],
        )
        doc = store.get_document(doc_id)
        if doc is None:
            raise RuntimeError("文书保存失败")
        return {
            "case": store.get_case(case_id) or case,
            "document": doc,
            "identity": prep["identity"],
            "created_case": created_case,
            "reassigned": reassigned,
            "identity_unverified": not prep["has_identity"],
            "weak_identity": bool(prep.get("weak_identity")),
            "duplicate": False,
        }
    except Exception:
        try:
            if stored_path is not None and stored_path.exists():
                stored_path.unlink()
        except OSError:
            pass
        raise


def auto_import_pdf(paths: V8Paths, store: V8Store, filename: str, data: bytes, *, fallback_case_id: int | None = None) -> dict[str, Any]:
    """直接导入 PDF：自动识别患者身份、自动建立/归并病例并保存文书。

    fallback_case_id 用于病例详情内上传：未识别出姓名/病案号时归入该病例；
    识别出的姓名/病案号与当前病例不一致时，归入或新建到对应患者病例并标记 reassigned=True。
    """
    prep = _prepare_pdf_upload(paths, filename, data)
    try:
        identity = prep["identity"]
        has_identity = prep["has_identity"]
        # 全库查重优先于建病例：避免未识别身份的 PDF 每次重复导入都新建空白病例
        existing = store.find_document_by_hash(prep["file_hash"])
        if existing is not None:
            try:
                prep["temp_path"].unlink(missing_ok=True)
            except OSError:
                pass
            existing_case = store.get_case(int(existing.get("case_id") or 0)) if existing.get("case_id") else None
            return {
                "case": existing_case or {"id": existing.get("case_id"), "case_code": existing.get("case_code") or ""},
                "document": existing,
                "identity": identity,
                "created_case": False,
                "reassigned": False,
                "identity_unverified": not has_identity,
                "weak_identity": bool(prep.get("weak_identity")),
                "duplicate": True,
            }
        if has_identity:
            case, created_case = _resolve_identity_case(store, identity)
        elif fallback_case_id is not None:
            case = store.get_case(int(fallback_case_id))
            if case is None:
                raise ValueError("病例不存在")
            created_case = False
        else:
            case, created_case = _resolve_identity_case(store, identity)
        reassigned = fallback_case_id is not None and int(case["id"]) != int(fallback_case_id)
        return _store_prepared_pdf(paths, store, prep, case, created_case=created_case, reassigned=reassigned)
    except Exception:
        try:
            prep["temp_path"].unlink(missing_ok=True)
        except OSError:
            pass
        raise


def auto_import_pdf_batch(paths: V8Paths, store: V8Store, files: list[tuple[str, bytes]], on_progress: Any = None) -> dict[str, Any]:
    """首页批量导入：先解析全部 PDF，再统一归属病例；未识别身份的文件优先归入本批唯一已识别病例并提示。"""
    prepared: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    total_files = len(files)
    for idx, (filename, data) in enumerate(files, start=1):
        if callable(on_progress):
            try:
                on_progress({"stage": "import", "current": idx, "total": total_files, "name": filename, "message": f"正在解析并导入第 {idx}/{total_files} 份 PDF：{filename}"})
            except Exception:  # noqa: BLE001
                pass
        try:
            prepared.append(_prepare_pdf_upload(paths, filename, data))
        except Exception as exc:  # noqa: BLE001
            log_warning(paths, f"导入 PDF 失败 {filename}: {type(exc).__name__}: {exc}")
            errors.append({"name": filename, "error": str(exc)})
    cases_map: dict[int, dict[str, Any]] = {}
    warnings: list[dict[str, str]] = []
    unverified: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    try:
        def record_duplicate(prep: dict[str, Any], existing: dict[str, Any], target_case: dict[str, Any] | None = None) -> None:
            title = existing.get("title") or "未命名文书"
            existing_case_code = str(existing.get("case_code") or (target_case or {}).get("case_code") or "")
            existing_case_id = existing.get("case_id") or (target_case or {}).get("id")
            if existing_case_code:
                msg = f"该 PDF 与病例 {existing_case_code} 的文书《{title}》内容相同，已跳过重复导入"
            else:
                msg = f"该 PDF 与已有文书《{title}》内容相同，已跳过重复导入"
            warnings.append({"name": prep["original_name"], "message": msg})
            duplicates.append(
                {
                    "name": prep["original_name"],
                    "existing_document_id": existing.get("id"),
                    "case_id": existing_case_id,
                    "case_code": existing_case_code,
                    "existing_case_id": existing_case_id,
                    "existing_case_code": existing_case_code,
                }
            )

        # 全库查重优先：命中已有病例/文书时直接跳过，不再为未识别身份 PDF 新建空白病例
        for prep in prepared:
            existing = store.find_document_by_hash(prep["file_hash"])
            if existing is not None:
                prep["_global_dup"] = existing
        verified_ids: set[int] = set()
        for prep in prepared:
            if prep.get("_global_dup") is not None or not prep["has_identity"]:
                continue
            case, created = _resolve_identity_case(store, prep["identity"])
            prep["_case"] = case
            prep["_created"] = created
            verified_ids.add(int(case["id"]))
        primary_case_id = next(iter(verified_ids)) if len(verified_ids) == 1 else None
        for prep in prepared:
            if prep.get("_global_dup") is not None or prep["has_identity"]:
                continue
            if primary_case_id is not None:
                case = store.get_case(primary_case_id)
                if case is not None:
                    prep["_case"] = case
                    prep["_created"] = False
                    prep["_merged_batch"] = True
        for prep in prepared:
            if prep.get("_global_dup") is not None:
                record_duplicate(prep, prep["_global_dup"])
                continue
            if prep["has_identity"] or prep.get("_merged_batch"):
                case = prep["_case"]
                created = bool(prep.get("_created"))
            else:
                # 同批中前面刚保存的未识别文书也要能拦住：创建空白病例前再次全库查重
                existing = store.find_document_by_hash(prep["file_hash"])
                if existing is not None:
                    record_duplicate(prep, existing)
                    continue
                case, created = _resolve_identity_case(store, {})
                prep["_case"] = case
                prep["_created"] = created
                prep["_merged_batch"] = False
            result = _store_prepared_pdf(paths, store, prep, case, created_case=created)
            if result.get("duplicate"):
                existing = result["document"]
                existing_full = store.find_document_by_hash(prep["file_hash"]) or {}
                record_duplicate(prep, {**existing, "case_id": existing_full.get("case_id", case["id"]), "case_code": existing_full.get("case_code", case.get("case_code") or "")}, case)
                if created and not store.list_documents(int(case["id"])):
                    store.delete_case(int(case["id"]))
                continue
            doc = result["document"]
            entry = cases_map.setdefault(int(case["id"]), {"case": case, "documents": [], "created_case": created})
            entry["documents"].append(doc)
            if created:
                entry["created_case"] = True
            if not prep["has_identity"]:
                merged = bool(prep.get("_merged_batch"))
                msg = (
                    f"未识别到姓名或病案号，已归入本批已识别病例 {case.get('case_code') or ''}，请核对文书归属"
                    if merged
                    else "未识别到姓名或病案号，已单独建立“未填姓名”病例，请核对文书归属"
                )
                warnings.append({"name": prep["original_name"], "message": msg})
                unverified.append(
                    {
                        "name": prep["original_name"],
                        "document_id": doc["id"],
                        "case_id": case["id"],
                        "case_code": case.get("case_code") or "",
                        "merged_to_batch_case": merged,
                    }
                )
            elif prep.get("weak_identity"):
                warnings.append(
                    {
                        "name": prep["original_name"],
                        "message": f"仅识别到姓名（未识别到住院号/病案号），已归入病例 {case.get('case_code') or ''}，请核对文书归属",
                    }
                )
        for entry in cases_map.values():
            entry["case"] = store.get_case(entry["case"]["id"]) or entry["case"]
        return {
            "ok": bool(cases_map) or bool(warnings),
            "cases": list(cases_map.values()),
            "case_ids": list(cases_map.keys()),
            "documents": [doc for entry in cases_map.values() for doc in entry["documents"]],
            "errors": errors,
            "warnings": warnings,
            "duplicates": duplicates,
            "unverified": unverified,
        }
    finally:
        for prep in prepared:
            try:
                if prep["temp_path"].exists():
                    prep["temp_path"].unlink()
            except OSError:
                pass


def ensure_page_image(paths: V8Paths, store: V8Store, document_id: int, page_index: int) -> Path:
    """按需渲染单页 JPEG 预览并缓存。

    缓存文件名带渲染器版本号：v1 为旧的 pdfium 渲染结果（遇到未内嵌宋体的 HIS 文书会缺字/乱码），
    v2 为 PyMuPDF 回退字体渲染，v3 为内嵌楷体（KaiTi）渲染，v4 起统一将未内嵌中文字体替换为内嵌仿宋（FangSong）渲染；
    升级渲染方式后换用新文件名，旧缓存自然失效、按需重新渲染。
    """
    doc = store.get_document(document_id)
    if doc is None:
        raise KeyError("文书不存在")
    if not (1 <= page_index <= int(doc.get("page_count") or 0)):
        raise KeyError("页码超出范围")
    cache = paths.pages_dir / f"doc_{document_id}_p{page_index:03d}_d170_v4.jpg"
    if cache.is_file() and cache.stat().st_size > 0:
        return cache
    source = Path(doc["stored_path"])
    if not source.is_absolute():
        source = paths.data_dir / source
    if not source.is_file():
        raise ValueError("原始 PDF 文件不存在（可能已被删除或移动），无法预览该页")
    from PIL import Image

    from . import pdf

    image = pdf.render_page(source, page_index, dpi=170)
    paths.pages_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(image[:, :, ::-1]).save(cache, "JPEG", quality=86)
    return cache


# ------------------------------------------------------------------ 文本工具

def _strip_punct_ws(text: str) -> str:
    return re.sub(r"[\s，。；：、（）()【】\[\],.;:!?！？\"'“”‘’|]", "", str(text or ""))


def _json_from_answer(answer: str) -> Any:
    text = (answer or "").strip().lstrip("\ufeff")
    if not text:
        return None
    candidates = [text]
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.IGNORECASE)
    if fence:
        candidates.insert(0, fence.group(1).strip())
    for cand in candidates:
        try:
            return json.loads(cand)
        except ValueError:
            continue
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[i:])
        except ValueError:
            continue
        if isinstance(obj, dict) and {"findings", "target", "content"} & set(obj.keys()):
            return obj
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except ValueError:
            return None
    return None


def _normalize_severity(value: Any) -> str:
    text = str(value or "").strip()
    if text in ("高", "严重", "重要"):
        return "高"
    if text in ("中", "警告", "一般"):
        return "中"
    return "低"


def _normalize_category(value: Any) -> str:
    text = str(value or "").strip()
    if text in ALLOWED_CATEGORIES:
        return text
    mapping = {
        "跨文书": "跨文书矛盾",
        "一致性": "跨文书矛盾",
        "缺失": "记录缺失",
        "漏项": "记录缺失",
        "逻辑": "临床逻辑",
        "时间": "时间错误",
        "术语": "术语规范",
        "错别字": "术语规范",
        "书写规范": "术语规范",
    }
    for key, label in mapping.items():
        if key in text:
            return label
    return "其他"


# ------------------------------------------------------------------ RAG 与审核

def retrieve_kb(store: V8Store, query_text: str, doc_codes: list[str], event_tags: list[str], top_k: int = 12) -> list[Any]:
    from .kb_rag import KbChunk, KbRagService, detect_event_tags

    entries = store.knowledge.list(enabled_only=True)
    if not entries:
        return []
    chunks: list[KbChunk] = []
    for e in entries:
        text = e["body"]
        manual_tags = [str(t).strip() for t in (e.get("tags") or []) if str(t).strip()]
        chunks.append(
            KbChunk(
                chunk_id=e["id"],
                source_name=e["title"],
                category=e.get("category") or "知识库",
                text=text,
                doc_types=list(e.get("doc_types") or ["*"]),
                tags=sorted(set(detect_event_tags(f"{e['title']} {e.get('category') or ''} {text}")) | set(manual_tags)),
                version=str(e.get("version") or 1),
            )
        )
    kb = KbRagService()
    try:
        kb.upsert_chunks(chunks)
        hits = kb.retrieve(query_text=query_text, doc_types=doc_codes, event_tags=event_tags, top_k=top_k)
        if not hits:
            wanted = {str(c).strip().upper() for c in doc_codes if str(c or "").strip() and str(c).strip().upper() != "*"}
            if wanted:
                def _rank(chunk: Any) -> int:
                    types = {str(d).strip().upper() for d in (chunk.doc_types or []) if str(d or "").strip()}
                    if (types - {"*"}) & wanted:
                        return 0
                    if "*" in types:
                        return 1
                    return 2

                ordered = sorted(chunks, key=_rank)
                preferred = [c for c in ordered if _rank(c) < 2] or ordered
            else:
                preferred = list(chunks)
            hits = preferred[:top_k]
        return hits
    finally:
        kb.close()


def _build_kb_query(digest: Any, packets: list[Any]) -> tuple[str, list[str]]:
    """在本地基于完整文书构建检索词：包含全部事件标签、各文书首尾中采样及高风险关键词上下文，避免后段事件丢失。"""
    from .kb_rag import detect_event_tags

    full_text = "\n".join(str(text or "") for p in packets for _, text in p.pages if text)
    all_tags = sorted(set(digest.detected_events) | set(detect_event_tags(full_text)))
    parts: list[str] = [str(digest.header_summary or ""), " ".join(all_tags)]
    parts.extend(str(s) for s in (digest.key_event_snippets or [])[:40])
    for packet in packets:
        joined = "\n".join(str(text) for _, text in packet.pages if text)
        if not joined:
            continue
        if len(joined) <= 2500:
            parts.append(joined)
        else:
            mid = len(joined) // 2
            parts.extend([joined[:1200], joined[max(0, mid - 600): mid + 600], joined[-1200:]])
            for kw in ("跌倒", "压力性损伤", "压疮", "坠床", "非计划拔管", "VTE", "窒息", "大出血"):
                pos = joined.find(kw)
                if pos >= 0:
                    parts.append(joined[max(0, pos - 120): pos + 200])
    query = "\n".join(x for x in parts if x)
    return query[:30000], all_tags


def _select_skills(store: V8Store, doc_codes: list[str]) -> list[dict[str, Any]]:
    codes = {str(c).upper() for c in doc_codes if c}
    selected = []
    for entry in store.skills.list(enabled_only=True):
        if not entry.get("enabled", True):
            continue
        targets = {str(x).upper() for x in entry.get("doc_types") or []}
        if "*" in targets or targets & codes:
            selected.append(entry)
    selected.sort(key=lambda e: (0 if "*" in (e.get("doc_types") or []) else 1, e["id"]))
    return selected


def _build_audit_prompt(
    case: dict[str, Any],
    docs: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    kb_chunks: list[Any],
    masked_digest: str,
    *,
    scope_doc: dict[str, Any] | None = None,
    date_shifted: bool = False,
) -> tuple[str, str]:
    focus = scope_doc is not None
    if focus:
        scope_title = str(scope_doc.get("title") or "")
        system = (
            "你是三甲医院资深护理文书质控专家。请严格依据给定的【审核技能】与【本地知识库条款】，"
            f"聚焦审查本次指定的单份护理文书《{scope_title}》摘要（含 Markdown 表格原文与带列名时间线），找出该文书中有原文依据的问题（记录缺失、临床逻辑、时间错误、术语规范等）。"
            "务必按表格列名与数值的对应关系逐列核对，只报告有原文依据的问题，禁止编造；必须只输出严格 JSON。"
        )
    else:
        system = (
            "你是三甲医院资深护理文书质控专家。请严格依据给定的【审核技能】与【本地知识库条款】，"
            "审查整份病例的护理文书摘要（含 Markdown 表格原文与带列名时间线），找出所有有原文依据的问题（跨文书矛盾、记录缺失、临床逻辑、时间错误、术语规范等）。"
            "务必按表格列名与数值的对应关系逐列核对，只报告有原文依据的问题，禁止编造；必须只输出严格 JSON。"
        )
    scope_line = (
        f"本次审核范围：仅聚焦审核文书《{scope_doc.get('title') or ''}》（{scope_doc.get('doc_type') or 'UNK'}），不检查跨文书矛盾，所有问题均应归属该文书；本次只展示该文书的原文，其他文书的记录不在审核范围内，不要因其他文书记录未展示而判定本文书缺失。\n"
        if focus
        else ""
    )
    doc_lines = "\n".join(
        f"- [{d.get('prompt_tag') or d.get('doc_type') or 'UNK'}] {d.get('title')}（{d.get('page_count') or 0} 页）"
        for d in docs
    )
    skill_block = "\n\n".join(f"### {s['name']}（{s['id']} v{s['version']}）\n{s['body']}" for s in skills) or "（无匹配技能，按通用护理质控原则审核）"
    kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) or "（本次未检索到相关知识条目，请依据技能与专业常识审核）"
    focus_rule = (
        f"4. 本次为单文书聚焦审核：document_title 固定填写《{scope_doc.get('title') or ''}》，不要输出“跨文书矛盾”类问题；\n"
        if focus
        else ""
    )
    missing_no = 5 if focus else 4
    thorough_no = missing_no + 1
    dedupe_no = thorough_no + 1
    freq_no = dedupe_no + 1
    delivery_no = freq_no + 1
    tw_rule = (
        "电子体温单（TW）属于图形曲线表：文本层中的坐标刻度、图例、●/✘/▲ 符号及曲线区单列数字（如住院天数、刻度数字）不构成完整逐日记录，"
        "不得据此报告住院天数、血压/疼痛评分频次等图形推断类问题；但体温单上的文字字段（入院生命体征、体重与评估、大便记录、事件时间、表头身份信息）应按表格列名正常核对，明确缺失时应报告；"
        "体重栏写“卧床”属于科室认可的合规写法，不得作为问题报告；"
        if any(str(d.get("doc_type") or "").upper() == "TW" for d in docs)
        else ""
    )
    date_rule = (
        "注意：摘要包中的日期已脱敏平移为【D0】【D1】…等相对日期占位符（【D0】为入院当日），请按相对日期理解；不要检查或报告“日期写法不统一/日期格式不一致”。\n"
        if date_shifted
        else ""
    )
    if focus:
        cross_rule = ""
        strategy_no = delivery_no + 1
    else:
        cross_no = delivery_no + 1
        cross_rule = (
            f"{cross_no}. 仅当同一事实在两份文书中明确给出不一致的数值/时间/结论时才报“跨文书矛盾”；"
            "单份文书的字段范围不包含另一文书的项目（如催产引产记录没有分娩时间/分娩方式、催产记录止于分娩前）不属于缺失或矛盾；"
            "破膜晚于宫口开全属于常见正常过程，不得据此判矛盾；\n"
        )
        strategy_no = cross_no + 1
    confirmed_no = strategy_no + 1
    no_finding_no = confirmed_no + 1
    prompt = f"""## 一、患者病例与文书清单
{scope_line}病例编号：{case.get('case_code') or ''}；患者：{case.get('patient_name') or '（未填）'}；住院号：{case.get('inpatient_no') or '（未填）'}；床号：{case.get('bed_no') or '（未填）'}；入院日期：{case.get('admission_date') or '（未填）'}
文书清单：
{doc_lines}

## 二、审核技能（请严格遵循其中的检查重点、可忽略项与重点检查项）
{skill_block}

## 三、本地知识库条款（RAG 检索；rule_ref 只能引用下方方括号内实际给出的条目 ID）
{kb_block}

## 四、患者跨文书摘要包（已脱敏；日期可能平移为【D0】【D1】…等占位符，请按相对日期理解）
{date_rule}摘要包中同时包含：带列名的跨文书时间线（每行格式为“列名=值”）、以及按文书逐页整理的 Markdown 原文（含表格上下的页眉字段、备注、诊断等页面文字；表格每行对应原 PDF 的同一行，列名与数值一一对应；请优先按表格列名对应关系理解数据）。同类型有多份文书时，方括号标签带 #编号 后缀（如 HL#12），用于区分具体文书。
{masked_digest}

## 五、输出要求
只输出以下结构的严格 JSON（不要 Markdown 代码块、不要解释）：
{{"findings":[{{"severity":"高|中|低","category":"跨文书矛盾|记录缺失|临床逻辑|时间错误|术语规范|其他","title":"简短问题标题","document_title":"对应文书标题或方括号标签（同类型多份时保留 #编号，需与文书清单/摘要一致）或“跨文书”","page":1,"evidence":"逐字引用摘要包/原文中的证据","reason":"为什么是问题","suggestion":"回 HIS 修改或核实建议","rule_ref":"仅限第二、三节实际列出的技能或知识条目 ID，无依据则留空"}}]}}

要求：
1. 只报告确实存在、临床质控需要核实或修改的问题，最多 50 条，按严重程度从高到低排序；
2. evidence 必须逐字来自上面的摘要包或对应文书，不得改写、编造，也不得自加“[TW] 2pdf 第1页：”“[时间 | 文书 P1]”等文书标签/页码引用前缀；表格类证据必须引用**包含具体数值或文字的实际数据行/单元格内容**（如某日某时的数值行），不得仅抄 Markdown 表头行（如 |日期|时间|胎心|宫缩|胎动|备注|）充当 evidence；记录缺失、不完整、频次不足类问题必须引用相关列已有的实际单元格值或相邻数据行作为依据；
3. rule_ref 只能填写上方第二节技能（如方括号/标题后列出的 skill- 开头 ID）或第三节知识条目方括号中**实际列出**的 ID，原样照抄，严禁编造未列出的编号；没有明确引用依据时必须留空字符串 ""。document_title 在同类型多份文书时请带上对应 #编号 标签或确保 evidence 能唯一定位该文书；
{focus_rule}{missing_no}. 判断某信息“未记录/缺失/未见”前，必须核对该文书全部字段与全部列，不得只看备注列就判定缺失：①逐列核对表格中独立的剂量、滴数/滴速、血压、胎位、检查者/签名、备注等列（例如“遵医嘱静滴缩宫素”所在行的剂量列、滴数列已有数值时，不得判为“未记录剂量、滴速”）；②核对页首/页眉与其他字段（出生时间、性别、病案号、清宫术过程与效果、镇痛效果等常记录在开头或备注中）；③核对前后相邻时间行的复查与转归（处理后下一行已记录胎心恢复、NST 反应型或效果评价时，不得判为“无复查/无处理闭环”；异常所在行或相邻行已记录吸氧、停滴/调速缩宫素、改变体位、汇报医师等任一措施时即视为已处理，不得因“仅吸氧”“未停滴”判“处理措施不完整”；确需提示时只指出具体哪次异常后缺少处理或评价）；④分娩记录已写“分娩镇痛：椎管内麻醉”时不得称“未记录给药/镇痛方式”（只可指出具体药物、疼痛评分或效果评价缺失）；备注已记述清宫术过程与清出组织量、产后观察记录已列阴道出血量时，不得称“清宫/出血量缺失”；
⑤含大量“是/否”勾选项的核查类表单（如安全核查记录）的勾选状态通常不体现在 PDF 文字层：文字层同时出现“是…否”时，不得推断为已勾选，不得作为跨文书矛盾的证据；确需提示只能列为低严重级别并注明“需人工核对原图勾选”；
⑥所有文书类型的手写签名、手写勾选痕迹、手写日期通常不体现在 PDF 文字层：不得因文字层看不到就判定“签名空白/记录者签名缺失/未勾选/核查结果缺失”，确需提示只能列为低严重级别并注明“需人工核对原图签名”，且 evidence 不得仅引用签名栏标签；只有全文所有相关位置均无该信息时才可报告，并在 reason 中写明已核对的列/位置；
{thorough_no}. evidence 必须逐字引用摘要包或原文中包含关键数值/字段的片段（表格行请带列名或整行关键字段及具体值），不得改写或编造，不得带文书标签/页码前缀，不得仅引用表头行；evidence 无法在原文核实的条目不要输出；
{dedupe_no}. 同一问题只输出一条：同一缺失项、同一异常事件或同一句话的不同表述必须合并（例如“无疼痛评分”与“缺复评记录”合并为一条），保留信息最全的表述，禁止换一种说法重复列出；
{freq_no}. 报告“记录频次不足/间隔不连续/长时间空档”前，必须逐日逐时段核对原文中的记录时间点，并在 reason 中写明缺失的具体日期或时段；未逐条核实不得凭印象报告（例如原文每日实际记录多次体温时，不得称“仅1-2次/日”）；
{delivery_no}. 核对产程时限时按 24 小时制仔细计算：若第一、第二、第三产程时长之和等于总产程，且各产程时长与宫缩规律、宫口开全、胎儿娩出、胎盘娩出时间点相符，不得报告“产程时限不自洽”；破膜晚于宫口开全属于常见正常过程，不得判为时间颠倒或矛盾；核对出血量/出入量等合计时须逐项相加（“未测量”项不参与求和），相加结果与合计一致时不得报告“合计与逐次之和不符”；
{cross_rule}{strategy_no}. 审核策略：先看本地确定性统计指标、异常数值、关键事件，定位可疑点后再按需查阅相关文书/表格行；**不要逐行复述表格，不要对所有正常记录逐条枚举或两两交叉核对，思考过程从简**，直接输出最终 JSON（最多 50 条）；对“记录不详细/未量化/未说明原因”等弱提示，同一事项合并为一条；对确已记录或属于正常临床过程的不予报告（正常过程白名单：临产/破膜/规律宫缩早于入院登记属于常见就诊过程，不得判为时间倒置；同一记录行合并书写产后结局概要，或记录行末患者已分娩，不得判为时间矛盾或要求后续复查；患者转床换床、短时多次调泵属于正常时序推进，不得仅凭此判矛盾）；不得把 PDF 解析/排版产生的空格或断行当作术语/书写问题（例如“高血 压”），仅报告原文中确实存在的错别字、不规范缩写或语句残缺；只报告本类文书按规范应记录的事项，不得要求本文书记录其他文书专属内容（如分娩记录不要求 Apgar 评分——Apgar 在出生记录中；催产引产记录不要求记录分娩时间/方式）；生命体征每 4 小时记录频次仅适用于危重/病重患者，非危重患者不得套用病重频次标准；入院表头/首页诊断中的孕周为入院时点，病程记录中的孕周为动态值，两者相差≤1周不判矛盾，≥2周或方向相反才提示；确定临产时间以安全核查表“确定临产”阶段为准，不要用分娩记录的“宫缩规律时间”反推；产程记录异常事件处理后下一行已记录 NST 反应型、胎心恢复或效果好转时，不得判为无复查/无处理闭环（例如 22:15 NST 反应欠佳→22:24 静推二联→22:40 NST 反应型属于已闭环）；催产/待产/产程记录中异常胎心后，只要后续任一时间行再次记录了胎心（含恢复正常的数值）即视为已复查，不得判“无复查”；末次异常胎心距分娩<10分钟时，也不判“无复查”；{tw_rule}
{confirmed_no}. findings 只允许输出经核实**确实成立**的问题；如果核实后不成立、予以撤回或无需修改，必须直接从 findings 数组中删除，严禁输出“此条不成立/予以撤回/无需修改”这类对象；
{no_finding_no}. 没有发现问题时输出 {{"findings":[]}}。"""
    return system, prompt


def _real_page_text(text: str) -> str:
    """剔除旧版本解析器合成的“本页全空列”提示行，证据核验只针对真实原文。"""
    lines = [ln for ln in str(text or "").splitlines() if not ln.strip().startswith("本页全空列")]
    return "\n".join(lines)


def _verify_evidence(
    evidence: str,
    document_id: Any,
    page: int | None,
    masked_pages: dict[tuple[Any, int], str],
    masked_digest_norm: str,
    docs: list[dict[str, Any]] | None = None,
    masked_digest: str = "",
) -> bool:
    """逐段核验证据。

    摘要包证据常写成 ``[BZ P60] 01:00 …；[BZ P60] 04:00 …``，整条字符串不可能在页文本中连续出现；
    这里按“；/换行”切段、去掉 [TAG P#] 前缀后逐段核验，跨文书证据按 TAG 映射到对应文书。
    """
    if "本页全空列" in str(evidence or ""):
        return False
    doc_list = docs or []
    segments = _split_evidence_segments(evidence, known_tags=set(_doc_tag_map(doc_list)))
    if not segments:
        return False

    def _segment_ok(tag: str, seg_page: int | None, segment: str) -> bool:
        candidates_text = _segment_text_candidates(segment, doc_list)
        if not candidates_text:
            return True
        # 词覆盖兜底需要保留原始分隔符，不能用已去标点的候选文本
        raw_for_tokens = _EVID_ELLIPSIS_RE.sub("", _EVID_LABEL_PREFIX_RE.sub("", _strip_evidence_prefixes(segment, doc_list))).strip()
        target_ids: list[Any] = []
        if document_id is not None:
            target_ids = [document_id]
        elif tag:
            target_ids = _doc_ids_for_tag(tag, doc_list)
        if target_ids:
            # 已归属到具体文书（或证据段自带 TAG）：只在该文书内核验，不能借用其他文书的同名片段蒙混过关
            for target_id in target_ids:
                exact = [
                    text
                    for (did, pno), text in masked_pages.items()
                    if did == target_id and seg_page is not None and pno == seg_page
                ]
                page_norms = [
                    _strip_punct_ws(_real_page_text(text))
                    for text in (exact or [text for (did, _pno), text in masked_pages.items() if did == target_id])
                ]
                for q in candidates_text:
                    if any(q in page_norm for page_norm in page_norms):
                        return True
                    # 跨文书时间线行由页面原文合成（“[BZ P22] 列名=值 | …”），带 TAG 命中同样有依据
                    if document_id is None and _digest_tagged_line_hit(q, tag, masked_digest):
                        return True
                    # 同一页内按词覆盖兜底：模型常把一行多列合并书写，整句不连续但每个词都在该页
                    if any(_tokens_covered(raw_for_tokens, page_norm) for page_norm in page_norms):
                        return True
            return False
        # 跨文书且无标签：先查摘要包，再查全部页文本（同页词覆盖兜底）
        for q in candidates_text:
            if q in masked_digest_norm:
                return True
        for text in masked_pages.values():
            page_norm = _strip_punct_ws(_real_page_text(text))
            if any(q in page_norm for q in candidates_text) or _tokens_covered(raw_for_tokens, page_norm):
                return True
        return False

    return all(_segment_ok(tag, seg_page, segment) for tag, seg_page, segment in segments)


def _locate_evidence_page(masked_pages: dict[tuple[Any, int], str], document_id: Any, preferred_page: int | None, q: str, docs: list[dict[str, Any]] | None = None) -> int | None:
    """证据在指定页未命中时，按同文书实际命中页自动修正页码；多段证据以第一段定位。"""
    segments = _split_evidence_segments(q, known_tags=set(_doc_tag_map(docs or [])))
    if not segments:
        return preferred_page
    _, seg_page, segment = segments[0]
    candidates_text = _segment_text_candidates(segment, docs or [])
    if not candidates_text:
        return seg_page or preferred_page
    pages = sorted(pno for (did, pno) in masked_pages if did == document_id)
    page_norm = {pno: _strip_punct_ws(_real_page_text(masked_pages.get((document_id, pno), ""))) for pno in pages}
    if preferred_page is not None and preferred_page in pages:
        if any(cand in page_norm[preferred_page] for cand in candidates_text):
            return preferred_page
    for pno in pages:
        if any(cand in page_norm[pno] for cand in candidates_text):
            return pno
    return seg_page or preferred_page


def _related_evidence_docs(docs: list[dict[str, Any]], masked_pages: dict[tuple[Any, int], str], q: str, text_hint: str, matched_doc: dict[str, Any] | None) -> list[dict[str, Any]]:
    """跨文书问题关联的实际证据文书与页码列表（用于前端跨文书筛选、定位、删除依赖）。"""
    related: list[dict[str, Any]] = []
    seen: set[Any] = set()
    by_id = {d.get("id"): d for d in docs if d.get("id") is not None}
    for tag, seg_page, segment in _split_evidence_segments(q, known_tags=set(_doc_tag_map(docs))):
        candidates_text = _segment_text_candidates(segment, docs)
        qq = candidates_text[0] if candidates_text else ""
        targets: list[dict[str, Any]] = []
        if tag:
            targets = [by_id[i] for i in _doc_ids_for_tag(tag, docs) if i in by_id]
        if not targets:
            # 无标签的跨文书证据段：标题出现在 document_title/evidence/reason 中的文书全部纳入（矛盾至少涉及两份文书）
            title_targets = [d for d in docs if str(d.get("title") or "") and str(d.get("title") or "") in text_hint]
            if title_targets:
                targets = title_targets
            elif matched_doc is not None:
                targets = [matched_doc]
            elif candidates_text:
                # 标题也无法定位时，按“哪份文书的页面包含该段证据”兜底
                for d in docs:
                    did0 = d.get("id")
                    if did0 is None:
                        continue
                    if any(
                        key == did0 and any(cand in _strip_punct_ws(_real_page_text(text)) for cand in candidates_text)
                        for key, text in masked_pages.items()
                    ):
                        targets.append(d)
        for target in targets:
            did = target.get("id")
            if did is None or did in seen:
                continue
            hit_page = seg_page
            if candidates_text:
                for (key, pno), text in sorted(masked_pages.items(), key=lambda item: item[0][1]):
                    if key == did and any(cand in _strip_punct_ws(_real_page_text(text)) for cand in candidates_text):
                        hit_page = int(pno)
                        break
            if hit_page is None:
                hit_page = 1
            seen.add(did)
            related.append({"document_id": did, "title": str(target.get("title") or ""), "page": hit_page})
    return related


_CODE_TAG_RE = re.compile(r"[\[【(（]\s*([A-Za-z]{2,5})\s*[\]】)）]")
_HASH_ID_RE = re.compile(r"#(\d+)")
_MISSING_CLAIM_RE = re.compile(r"空白|缺失|未记录|漏记|未填|未签名|未勾选|空缺|无签名|无记录")


def _match_document(
    doc_title: str,
    docs: list[dict[str, Any]],
    *,
    evidence: str = "",
    page: int | None = None,
    masked_pages: dict[tuple[Any, int], str] | None = None,
) -> dict[str, Any] | None:
    raw = str(doc_title or "").strip()
    if not raw or not docs:
        return None
    # 0. 摘要标签中的显式 #doc_id（如 HL#102）优先精确归到对应文书
    id_m = _HASH_ID_RE.search(raw)
    if id_m:
        wanted_id = int(id_m.group(1))
        for d in docs:
            if d.get("id") is not None and int(d["id"]) == wanted_id:
                return d

    known_codes = {str(d.get("doc_type") or "").upper() for d in docs if d.get("doc_type")}
    code_hint = ""
    tag_m = _CODE_TAG_RE.search(raw)
    if tag_m:
        code_hint = tag_m.group(1).upper()
    elif raw.upper() in known_codes:
        code_hint = raw.upper()

    clean_title = _CODE_TAG_RE.sub("", raw)
    clean_title = _HASH_ID_RE.sub("", clean_title)
    clean_title = re.sub(rf"^\s*({'|'.join(re.escape(c) for c in sorted(known_codes, key=len, reverse=True))})\s*[-—:：]\s*", "", clean_title, flags=re.I) if known_codes else clean_title
    clean_title = re.sub(r"^[\s\-—:：_]+|[\s\-—:：_]+$", "", clean_title)
    clean_low = clean_title.lower()
    raw_low = raw.lower()

    ranked: list[tuple[float, int, dict[str, Any]]] = []
    for idx, d in enumerate(docs):
        dt = str(d.get("title") or "").strip()
        dt_low = dt.lower()
        code = str(d.get("doc_type") or "").upper()
        score = 0.0
        if clean_title:
            if dt_low and dt_low == clean_low:
                score = 120.0
            elif dt_low and dt in clean_title:
                score = 70.0 + len(dt)
            elif dt_low and clean_low in dt_low:
                score = 50.0 + len(clean_title)
        if code_hint:
            if code != code_hint:
                continue
            score += 25.0
            if score <= 25.0 and clean_title:
                score = 10.0  # 有代码但标题不完全吻合时，留待证据在候选内消歧
        elif code and (raw_low == code.lower() or f"[{code.lower()}]" in raw_low):
            score = max(score, 30.0)
        if score > 0:
            ranked.append((score, idx, d))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    candidates = [d for _, _, d in ranked]

    # 同一标题/多个候选时用证据实际出现的文书消歧，避免同名文书永远落到第一份
    q = _strip_punct_ws(evidence)
    if len(q) >= 4 and masked_pages:
        evidence_matched: list[dict[str, Any]] = []
        for d in candidates:
            did = d.get("id")
            exact = [t for (k, pno), t in masked_pages.items() if k == did and page is not None and pno == page]
            all_pages = [t for (k, _pno), t in masked_pages.items() if k == did]
            pool = exact or all_pages
            if any(q in _strip_punct_ws(t) for t in pool):
                evidence_matched.append(d)
        if evidence_matched:
            return evidence_matched[0]
    return candidates[0] if candidates else None


_RETRACT_TEXT_RE = re.compile(
    r"(?:此条|本条|该条|这(?:一)?条|该问题|本问题|上述问题|该项|该发现|此发现)[^。；\n]{0,20}(?:不成立|予以撤回|予以撤销|已撤回|建议撤回|作废|撤回|撤销|无需修改)"
)
_NO_CHANGE_SUGGESTION_RE = re.compile(r"^(?:无需|无须|不需要|不用)(?:修改|处理|调整)[。.!！\s]*$")
_RETRACT_ONLY_RE = re.compile(r"^(?:予以撤回|予以撤销|已撤回|建议撤回|作废处理|撤回|撤销)[。.!！\s]*$")


def _is_retracted_finding(title: str, reason: str, suggestion: str) -> bool:
    """仅识别明确指代“本条/该问题不成立/撤回”的表述，避免误删“医嘱已撤回但未补记”等真实问题。"""
    title_text = str(title or "").strip()
    reason_text = str(reason or "").strip()
    combined = f"{title_text} {reason_text}".strip()
    if _RETRACT_TEXT_RE.search(combined):
        return True
    if _RETRACT_ONLY_RE.match(title_text) or _RETRACT_ONLY_RE.match(reason_text):
        return True
    if _NO_CHANGE_SUGGESTION_RE.match(str(suggestion or "").strip()):
        return True
    return False


_RULE_ID_SEARCH_RE = re.compile(
    r"(?:QS-\d+|KB-[A-Z0-9][A-Z0-9_-]*|STD-[A-Z0-9][A-Z0-9_-]*|skill-[A-Za-z0-9][A-Za-z0-9_-]*|R-[A-Za-z]+-\d+)",
    re.IGNORECASE,
)


def _filter_rule_ref(rule_ref: str, valid_rule_refs: set[str] | None) -> str:
    ref = str(rule_ref or "").strip()
    if not ref or valid_rule_refs is None:
        return ref
    valid_low = {str(r).strip().lower(): str(r).strip() for r in valid_rule_refs if str(r).strip()}
    kept: list[str] = []

    def add_unique(val: str) -> None:
        if val and val not in kept:
            kept.append(val)

    def canon_for(raw_id: str) -> str | None:
        if re.match(r"^R-", raw_id, re.IGNORECASE):
            # V7 旧规则号（R-TW-01 等）在 V8 没有可执行规则，禁止出现在依据中
            return None
        return valid_low.get(raw_id.lower()) or valid_low.get(re.sub(r"-v\d+$", "", raw_id, flags=re.I).lower())

    # 只按明确枚举分隔符切分，保留标准号中的 / 与普通说明文字中的空格
    for part in re.split(r"[,，;；、\n]+", ref):
        seg = part.strip().strip("`'\"").strip()
        if not seg:
            continue
        whole = valid_low.get(seg.lower())
        if whole:
            add_unique(whole)
            continue
        # 严格白名单：白名单外的 QS-/KB-/STD-/skill-/R- 编号一律丢弃；纯标准名称（不含规则编号）可保留
        matches = list(_RULE_ID_SEARCH_RE.finditer(seg))
        if not matches:
            if not re.search(r"[Rr]-[A-Za-z]+-\d+", seg):
                add_unique(seg)
            continue
        for m in matches:
            canon = canon_for(m.group(0))
            if canon:
                add_unique(canon)
    return "、".join(kept)


_FREQ_KEYWORDS = ("记录频次", "频次不足", "记录空档", "空档", "记录间隔", "长时间无记录", "间隔过长", "未按频次")
_EVID_PREFIX_RE = re.compile(r"^\s*[\[【]\s*([A-Za-z]{2,5}(?:#\d+)?)\s*(?:P\s*(\d+))?\s*[\]】]\s*")
# 无括号的“BZ P22：…”“DC：…”写法；仅当标签命中已知文书类型/标题时才当作前缀，避免把 NST/GPAL 等正文误当标签
_BARE_EVID_PREFIX_RE = re.compile(r"^\s*([A-Za-z]{2,5}(?:#\d+)?)\s*(?:P\s*(\d+))?\s*[:：]\s*")
_TRAILING_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]\s*$")
# 模型给表格列名/表头加的说明性前缀，核验时去掉；末尾省略号同理
_EVID_LABEL_PREFIX_RE = re.compile(r"^\s*(?:表格列名|表头字段|表格列|表列|表头|列名|表格栏目|字段)\s*[:：]\s*")
_EVID_ELLIPSIS_RE = re.compile(r"(?:……|\.\.\.|…)\s*$")
# 标题之后的页码标记：“危重单 P22：…”“P5：…”；以及“同页08:00 …”“本页 …”
_EVID_PAGE_PREFIX_RE = re.compile(r"^\s*(?:P\s*\d+|第\s*\d+\s*页)\s*[:：]?\s*")
_EVID_SAME_PAGE_RE = re.compile(r"^\s*(?:同页|本页)\s*(?:\d{1,2}:\d{2})?\s*[:：]?\s*")
_EVID_TOKEN_SPLIT_RE = re.compile(r"[\s|｜,，、;；=\-—]+")


def _doc_ids_for_tag(tag: str, docs: list[dict[str, Any]]) -> list[Any]:
    """按 TAG（文书类型/标题/#编号）找出全部匹配文书 ID；同类型多份时可能不止一个。"""
    raw = str(tag or "").strip().upper()
    if not raw:
        return []
    ids: list[Any] = []
    for d in docs or []:
        doc_id = d.get("id")
        if doc_id is None:
            continue
        code = str(d.get("doc_type") or "").strip().upper()
        title = str(d.get("title") or "").strip()
        hash_id = f"{code}#{doc_id}"
        if raw in (code, title.upper(), hash_id):
            ids.append(doc_id)
    return ids


def _tokens_covered(candidate: str, page_norm: str) -> bool:
    """表格行证据常被模型合并多列书写（“17:00 安宝8d/分静滴顺利”），整句不连续但每个词都在同一页。

    作为整句匹配失败后的兜底：按空白/分隔符切词，长度≥2 的词必须全部出现在同一页文本中。
    """
    tokens = [_strip_punct_ws(t) for t in _EVID_TOKEN_SPLIT_RE.split(str(candidate or "")) if len(t.strip()) >= 2]
    tokens = [t for t in tokens if t]
    if not tokens:
        return False
    return all(t in page_norm for t in tokens)


def _digest_tagged_line_hit(candidate: str, tag: str, masked_digest: str) -> bool:
    """跨文书时间线行（“[BZ P22] 列名=值 | …”）由页面原文合成，带 TAG 的时间线行命中同样视为有原文依据。"""
    if not masked_digest or not tag:
        return False
    prefix_re = re.compile(r"^\s*[\[【]\s*" + re.escape(tag) + r"\s*(?:P\s*\d+)?\s*[\]】]")

    def _norm(value: str) -> str:
        # 时间线行含“列名=值 | …”等分隔符，比对时两侧都去掉全部标点
        return re.sub(r"[\W_]+", "", str(value or ""))

    target = _norm(candidate)
    if not target:
        return False
    for line in str(masked_digest).splitlines():
        if prefix_re.match(line) and target in _norm(line):
            return True
    return False


def _strip_evidence_prefixes(segment: str, docs: list[dict[str, Any]]) -> str:
    """去掉证据段开头的文书标题与页码标记（“危重单 P22：…”“同页08:00 …”“P5：…”），保留原始分隔符。"""
    text = str(segment or "").strip()
    changed = True
    while changed:
        changed = False
        for d in docs or []:
            title = str(d.get("title") or "").strip()
            if title and text.startswith(title):
                rest = text[len(title):].lstrip("：:—- ")
                if rest and rest != text:
                    text = rest
                    changed = True
                    break
        page_stripped = _EVID_PAGE_PREFIX_RE.sub("", text)
        if page_stripped != text and page_stripped.strip():
            text = page_stripped.strip()
            changed = True
        same_page_stripped = _EVID_SAME_PAGE_RE.sub("", text)
        if same_page_stripped != text and same_page_stripped.strip():
            text = same_page_stripped.strip()
            changed = True
    return text


def _segment_text_candidates(segment: str, docs: list[dict[str, Any]]) -> list[str]:
    """证据段的可核验文本候选：去掉紧跟 TAG 的文书标题前缀与尾部括号注释后逐级尝试。

    模型常把“（全单仅此1条）”“（全表未见…列）”这类说明写进 evidence，或写成“待产记录：生育史…”，
    直接整段匹配会永远失败；这里生成“原文 → 去标题前缀 → 去尾注 → 两者都去”的候选序列。
    """
    text = _strip_evidence_prefixes(segment, docs)
    bases: list[str] = [text]
    # 去掉模型自加的“表格列名：”“表头：”说明前缀与末尾省略号
    labeled = _EVID_LABEL_PREFIX_RE.sub("", text).strip()
    if labeled and labeled != text:
        bases.append(labeled)
    variants: list[str] = []
    for base in bases:
        variants.append(base)
        trimmed = _EVID_ELLIPSIS_RE.sub("", base).strip()
        if trimmed and trimmed != base:
            variants.append(trimmed)
        # 对每个基础变体逐级去掉尾部括号注释（“（全表未见…列）”）
        current = base
        while True:
            match = _TRAILING_PAREN_RE.search(current)
            if not match:
                break
            current = current[: match.start()].strip()
            if current:
                variants.append(current)
        first_paren = re.search(r"[（(]", base)
        if first_paren and first_paren.start() >= 4:
            variants.append(base[: first_paren.start()].strip())
    out: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        q = _strip_punct_ws(variant)
        if len(q) >= 4 and q not in seen:
            seen.add(q)
            out.append(q)
    return out


def _normalize_finding_title(title: str) -> str:
    """归一化问题标题：去掉模型编造的 D 日期标签、具体时间段与页码，用于同一问题去重。"""
    text = str(title or "")
    text = re.sub(r"(?<![A-Za-z])D\d+", "", text)
    text = re.sub(r"\d{1,2}:\d{2}", "HH:MM", text)
    text = re.sub(r"第?\s*\d+\s*页", "", text)
    text = re.sub(r"[\s：:，,。.；;、（）()【】\[\]]+", "", text)
    return text.strip()


def _is_frequency_finding(title: str, reason: str) -> bool:
    """识别“记录频次不足/空档/间隔过长”类问题，后端按文书聚合，避免逐日重复。"""
    text = f"{title or ''} {reason or ''}"
    return any(keyword in text for keyword in _FREQ_KEYWORDS)


def _restore_title_dates(title: str, session: Any) -> str:
    """把标题里的裸 D 标签还原为真实日期；超出会话范围的标签改为“某日”，避免 D50 这类幻觉日期直接展示。"""
    text = str(title or "")
    reverse = getattr(session, "reverse", {}) or {}
    date_by_delta: dict[int, str] = {}
    for token, raw in reverse.items():
        match = re.fullmatch(r"【D(\d+)(?:_\d+)?】", str(token))
        if match:
            date_by_delta[int(match.group(1))] = str(raw)

    def repl(match: re.Match[str]) -> str:
        return date_by_delta.get(int(match.group(1)), "某日")

    return re.sub(r"(?<![A-Za-z])D(\d+)", repl, text)


def _split_evidence_segments(evidence: str, known_tags: set[str] | None = None) -> list[tuple[str, int | None, str]]:
    """把多段证据拆成 (文书标签, 页码, 纯文本)；兼容 [BZ P60] / 【DC】 / BZ P22： 等摘要包前缀。"""
    segments: list[tuple[str, int | None, str]] = []
    tags = {str(t).strip().upper() for t in (known_tags or set()) if str(t or "").strip()}
    for raw in re.split(r"[；;\n]+", str(evidence or "")):
        segment = raw.strip()
        if not segment:
            continue
        tag = ""
        page: int | None = None
        match = _EVID_PREFIX_RE.match(segment)
        if match:
            tag = match.group(1).upper()
            page = int(match.group(2)) if match.group(2) else None
            segment = segment[match.end():].strip()
        else:
            bare = _BARE_EVID_PREFIX_RE.match(segment)
            if bare and (not tags or bare.group(1).upper() in tags):
                tag = bare.group(1).upper()
                page = int(bare.group(2)) if bare.group(2) else None
                segment = segment[bare.end():].strip()
        if segment:
            segments.append((tag, page, segment))
    return segments


def _doc_tag_map(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """文书类型/标题 -> 文书 ID，用于跨文书证据按 TAG 定位。"""
    mapping: dict[str, Any] = {}
    for doc in docs or []:
        doc_id = doc.get("id")
        if doc_id is None:
            continue
        tag = str(doc.get("doc_type") or "").upper()
        if tag:
            mapping[tag] = doc_id
        title = str(doc.get("title") or "").strip()
        if title:
            mapping[title] = doc_id
    return mapping


def _parse_findings(
    answer: str,
    *,
    docs: list[dict[str, Any]],
    masked_digest: str,
    masked_pages: dict[tuple[Any, int], str],
    session: Any,
    scope_doc: dict[str, Any] | None = None,
    valid_rule_refs: set[str] | None = None,
) -> list[dict[str, Any]]:
    data = _json_from_answer(answer)
    raw = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError("模型返回格式不正确：缺少 findings 数组")
    digest_norm = _strip_punct_ws(masked_digest)
    parsed: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("issue") or "").strip()
        reason = str(item.get("reason") or item.get("description") or "").strip()
        evidence = str(item.get("evidence") or item.get("quote") or "").strip()
        if not title or not (reason or evidence):
            continue
        severity = _normalize_severity(item.get("severity"))
        category = _normalize_category(item.get("category"))
        doc_title_raw = str(item.get("document_title") or item.get("document") or "").strip()
        page: int | None = None
        try:
            if item.get("page") not in (None, ""):
                page = int(item.get("page"))
        except (TypeError, ValueError):
            page = None
        doc = _match_document(doc_title_raw, docs, evidence=evidence, page=page, masked_pages=masked_pages)
        if doc is None and scope_doc is not None:
            # 单文书聚焦审核时所有问题都归属被审核的那份文书
            doc = scope_doc
        is_cross = category == "跨文书矛盾" and scope_doc is None
        related_docs: list[dict[str, Any]] = []
        if doc is not None:
            if page is not None and not (1 <= page <= int(doc.get("page_count") or 1)):
                page = 1
            if page is None:
                page = 1
        q = _strip_punct_ws(evidence)
        if is_cross:
            related_docs = _related_evidence_docs(docs, masked_pages, evidence, f"{doc_title_raw} {evidence} {reason}", doc)
            # 跨文书矛盾统一不挂单一 document_id，前端按跨文书筛选/定位/删除依赖处理
            doc = None
            page = None
        elif doc is not None and q:
            page = _locate_evidence_page(masked_pages, doc.get("id"), page, evidence, docs)
        verified = _verify_evidence(evidence, doc.get("id") if doc else None, page, masked_pages, digest_norm, docs=docs, masked_digest=masked_digest)
        suggestion = str(item.get("suggestion") or "").strip()
        rule_ref = str(item.get("rule_ref") or item.get("kb_ref") or item.get("skill_ref") or "").strip()
        title = _restore_title_dates(session.restore(title), session)
        evidence = session.restore(evidence)
        reason = session.restore(reason)
        suggestion = session.restore(suggestion)
        rule_ref = _filter_rule_ref(session.restore(rule_ref), valid_rule_refs)
        if _is_retracted_finding(title, reason, suggestion):
            # 模型已核实“此条不成立/予以撤回/无需修改”，不能仍写入问题清单
            continue
        if verified and _MISSING_CLAIM_RE.search(f"{title} {reason}") and not re.search(r"\d", evidence) and len(q) <= 14:
            # “缺失/空白/未签名”类结论不能靠签名栏标签本身的子串匹配证明成立
            verified = False
        parsed.append(
            {
                "severity": severity,
                "category": category,
                "title": title[:120],
                "document_id": doc["id"] if doc else None,
                "document_title": doc["title"] if doc else (doc_title_raw or "跨文书"),
                "page": page,
                "evidence": evidence,
                "reason": reason,
                "suggestion": suggestion,
                "rule_ref": rule_ref,
                "evidence_verified": bool(verified),
                "related_docs": related_docs,
            }
        )

    # 1) 频次类问题按文书聚合：模型常把每个夜间空档逐日列成一条，后端合并为一条并列出时段。
    frequency_groups: dict[tuple[Any, str], list[dict[str, Any]]] = {}
    normal: list[dict[str, Any]] = []
    for finding in parsed:
        if _is_frequency_finding(str(finding.get("title") or ""), str(finding.get("reason") or "")):
            frequency_groups.setdefault((finding.get("document_id"), str(finding.get("category") or "")), []).append(finding)
        else:
            normal.append(finding)

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, Any, str, str]] = set()
    for finding in normal:
        key = (
            str(finding.get("category") or ""),
            finding.get("document_id"),
            _normalize_finding_title(str(finding.get("title") or "")),
            _strip_punct_ws(str(finding.get("evidence") or "")),
        )
        if key in seen:
            continue
        seen.add(key)
        findings.append(finding)

    for (_doc_id, _category), items in frequency_groups.items():
        severity_order = {"高": 0, "中": 1, "低": 2}
        items.sort(key=lambda f: (severity_order.get(str(f.get("severity")), 3), str(f.get("title") or "")))
        base = dict(items[0])
        if len(items) > 1:
            spans: list[str] = []
            for item in items:
                match = re.search(
                    r"(?:D\d+\s*)?\d{1,2}:\d{2}\s*(?:至|到|-|—)\s*(?:D\d+\s*)?\d{1,2}:\d{2}",
                    str(item.get("title") or ""),
                )
                span = match.group(0) if match else str(item.get("title") or "")
                if span and span not in spans:
                    spans.append(span)
            base["title"] = f"{base.get('document_title') or '文书'}记录频次不足（{len(items)}处）"
            base["reason"] = (
                f"同一文书共 {len(items)} 处记录间隔超过标准："
                + "；".join(spans[:12])
                + (f" 等 {len(spans)} 处" if len(spans) > 12 else "")
                + "。"
                + str(base.get("reason") or "")
            )
            base["suggestion"] = "按病重/病危记录频次要求补全上述时段的记录，或在护理记录中说明未测原因。"
            # 频次类引用对齐：QS-52 只支持“每班至少 1 次”，每 4 小时要求应引用 skill-BZ 或 QS-106。
            if "每4小时" in str(base.get("reason") or "") and str(base.get("rule_ref") or "") == "QS-52":
                base["rule_ref"] = "QS-106" if (valid_rule_refs and "QS-106" in valid_rule_refs) else "skill-BZ"
        findings.append(base)

    # 2) 按严重程度排序并强制不超过 50 条（提示词要求 max 50，后端兜底）。
    severity_rank = {"高": 0, "中": 1, "低": 2}
    findings.sort(key=lambda f: severity_rank.get(str(f.get("severity")), 3))
    if len(findings) > 50:
        findings = findings[:50]
    return findings


def _purge_retracted_findings(store: V8Store, case_id: int, document_id: int | None = None) -> int:
    """清理范围限定在本次审核范围（全量审核为整个病例，单文书聚焦仅该文书）。"""
    removed = 0
    for f in store.list_findings(case_id):
        if document_id is not None and int(f.get("document_id") or 0) != int(document_id):
            continue
        if _is_retracted_finding(str(f.get("title") or ""), str(f.get("reason") or ""), str(f.get("suggestion") or "")):
            store.delete_finding(int(f["id"]))
            removed += 1
    return removed


def _document_pages_for_audit(paths: V8Paths, store: V8Store, doc: dict[str, Any]) -> list[tuple[int, str]]:
    """读取文书页文本；旧格式已入库文书在此按新版解析重建 Markdown，避免必须重新上传。"""
    doc_id = int(doc["id"])
    rows = store.document_pages_full(doc_id)
    pages = [(int(r["page_index"]), str(r.get("text") or "")) for r in rows]
    full_doc = store.get_document(doc_id) or doc
    note = str(full_doc.get("parse_note") or "")
    if not rows or MARKDOWN_FORMAT_MARK in note:
        return pages
    if not any(str(r.get("pipeline") or "") == "text_pdf" for r in rows):
        return pages
    source = Path(str(full_doc.get("stored_path") or ""))
    if not source.is_absolute():
        source = paths.data_dir / source
    if not source.is_file():
        return pages
    try:
        from . import pdf

        info = pdf.inspect_pdf(source)
        if not info.ok:
            return pages
        texts = pdf.extract_text(source, info)
        low_pages = [p.index for p in info.pages if p.status == "low"]
        if low_pages:
            import pdfplumber

            from .pdf import _display_box

            with pdfplumber.open(source) as pp:
                for idx in low_pages:
                    if idx - 1 >= len(pp.pages):
                        continue
                    try:
                        page_obj = pp.pages[idx - 1]
                        texts[idx - 1] = pdf.lines_from_chars(page_obj.chars, _display_box(page_obj))
                    except Exception:  # noqa: BLE001
                        continue
        md_texts, table_count = pdf.pages_to_markdown(source, texts)
        updated: list[tuple[int, str]] = []
        for row in rows:
            page_no = int(row["page_index"])
            if str(row.get("pipeline") or "") != "text_pdf":
                updated.append((page_no, str(row.get("text") or "")))
                continue
            md = md_texts[page_no - 1] if 0 < page_no <= len(md_texts) else ""
            updated.append((page_no, md if md.strip() else str(row.get("text") or "")))
        if "已生成 Markdown" in note:
            new_note = f"{note}，{MARKDOWN_FORMAT_MARK}"
        else:
            suffix = f"已生成 Markdown 表格（{table_count} 个）" if table_count else "已生成 Markdown 文本"
            new_note = f"{note}，{suffix}，{MARKDOWN_FORMAT_MARK}" if note else f"{suffix}，{MARKDOWN_FORMAT_MARK}"
        store.update_document_pages_and_note(doc_id, updated, new_note)
        return updated
    except Exception:  # noqa: BLE001
        return pages


def run_audit(paths: V8Paths, store: V8Store, client: LlmClient, case_id: int, document_id: int | None = None, cancel_event: Any = None) -> dict[str, Any]:
    """执行智能审核：全量审核整份病例，或指定 document_id 仅聚焦审核单份文书。"""
    from .deidentify import Deidentifier
    from .timeline import DocPacket, build_case_digest

    case = store.get_case(case_id)
    if case is None:
        raise KeyError("病例不存在")
    all_docs = store.list_documents(case_id)
    if not all_docs:
        raise ValueError("该病例还没有上传任何文书")
    scope_doc: dict[str, Any] | None = None
    if document_id is not None:
        scope_doc = store.get_document(int(document_id))
        if scope_doc is None or int(scope_doc.get("case_id") or 0) != int(case_id):
            raise ValueError("文书不存在或不属于该病例")
        docs = [scope_doc]
    else:
        docs = all_docs
    packets: list[DocPacket] = []
    doc_codes: list[str] = []
    pages_total = 0
    for doc in docs:
        pages = _document_pages_for_audit(paths, store, doc)
        first_text = str(pages[0][1] or "")[:600] if pages else ""
        code = str(doc.get("doc_type") or guess_doc_type(doc.get("title") or "") or guess_doc_type(first_text) or "UNK").upper()
        doc_codes.append(code)
        pages_total += max(int(doc.get("page_count") or 0), len(pages))
        packets.append(DocPacket(doc_code=code, title=str(doc.get("title") or code), pages=pages, doc_id=doc.get("id")))
    pages_included = sum(1 for packet in packets for _, text in packet.pages if str(text or "").strip())
    digest = build_case_digest(packets, admission_date=case.get("admission_date"))
    settings = client.settings
    mask_on = bool(settings.get("mask", True))
    shift_dates = bool(settings.get("shift_dates", True))
    identities = [
        {
            "patient_name": case.get("patient_name"),
            "inpatient_no": case.get("inpatient_no"),
            "bed_no": case.get("bed_no"),
        }
    ]
    session = Deidentifier(enabled=mask_on, shift_dates=shift_dates).create_session(identities=identities, admission_date=case.get("admission_date"))
    # 当前云端模型支持 1M 上下文：全量/聚焦审核都纳入完整时间线与全部页面原文；超大病例超过阈值时按文书轮流压缩表格原文
    raw_digest = digest.to_prompt_text(max_timeline_lines=0, max_snippets=0, max_table_chars=0)
    if len(raw_digest) > MAX_DIGEST_CHARS:
        raw_digest = digest.to_prompt_text(max_timeline_lines=0, max_snippets=0, max_table_chars=MAX_TABLE_CHARS_WHEN_LARGE)
        log_warning(
            paths,
            f"病例 case_id={case_id} 摘要包超过 {MAX_DIGEST_CHARS} 字符，已按文书轮流压缩表格原文至 {MAX_TABLE_CHARS_WHEN_LARGE} 字符预算",
        )
    masked_digest = session.mask(raw_digest)
    masked_pages: dict[tuple[int, int], str] = {}
    for doc, packet in zip(docs, packets, strict=True):
        did = int(doc["id"])
        for pno, text in packet.pages:
            masked_pages[(did, int(pno))] = session.mask(text)

    skills = _select_skills(store, doc_codes)
    # 知识库检索只在本机进行；检索词覆盖全部文书与全部事件标签，避免长病例后段风险事件丢失
    kb_query, kb_event_tags = _build_kb_query(digest, packets)
    kb_chunks = retrieve_kb(store, kb_query, doc_codes, kb_event_tags, top_k=12)
    masked_case = {
        **case,
        "patient_name": session.mask(str(case.get("patient_name") or "")),
        "inpatient_no": session.mask(str(case.get("inpatient_no") or "")),
        "bed_no": session.mask_bed_value(case.get("bed_no")),
        "admission_date": session.mask(str(case.get("admission_date") or "")),
    }
    code_counts = Counter(str(d.get("doc_type") or "UNK").upper() for d in docs)
    masked_docs: list[dict[str, Any]] = []
    for d in docs:
        code = str(d.get("doc_type") or "UNK").upper()
        prompt_tag = code if code_counts[code] == 1 else f"{code}#{d.get('id')}"
        masked_docs.append({**d, "title": session.mask(str(d.get("title") or "")), "prompt_tag": prompt_tag})
    masked_scope = masked_docs[0] if scope_doc is not None else None
    system, prompt = _build_audit_prompt(masked_case, masked_docs, skills, kb_chunks, masked_digest, scope_doc=masked_scope, date_shifted=shift_dates)

    run_id = store.create_audit_run(case_id, document_id=int(scope_doc["id"]) if scope_doc is not None else None)
    scope_desc = f"单文书聚焦 doc_id={scope_doc['id']} title={scope_doc.get('title')}" if scope_doc is not None else "全量审核"
    if pages_included == 0:
        # 纯图片/无有效文字层 PDF 不能当作“审完没问题”，单独标记 no_text 并提示需要人工核对或 OCR
        message = "所选文书均无有效文字层（MVP 暂不 OCR），未进行有效审核"
        store.finish_audit_run(run_id, status="no_text", error=message, pages_total=pages_total, pages_included=0)
        log_warning(paths, f"智能审核未执行 case_id={case_id} run_id={run_id}：{message}")
        return {
            "run_id": run_id,
            "scope": "document" if scope_doc is not None else "full",
            "scope_document_id": int(scope_doc["id"]) if scope_doc is not None else None,
            "scope_document_title": str(scope_doc.get("title") or "") if scope_doc is not None else "",
            "model": "",
            "usage": {},
            "call_id": None,
            "findings": store.list_findings(case_id),
            "findings_count": len(store.list_findings(case_id)),
            "run_findings_count": 0,
            "new_findings_count": 0,
            "matched_findings_count": 0,
            "retained_findings_count": 0,
            "removed_findings_count": 0,
            "pages_total": pages_total,
            "pages_included": 0,
            "prompt_chars": 0,
            "skills": [{"id": s["id"], "name": s["name"], "version": s["version"]} for s in skills],
            "kb_ids": [c.chunk_id for c in kb_chunks],
            "mask_summary": {},
            "no_text": True,
            "message": message,
        }
    log_info(paths, f"开始智能审核 case_id={case_id} run_id={run_id} scope={scope_desc} docs={len(docs)} doc_codes={','.join(doc_codes)}")
    label_prefix = f"智能审核（单文书聚焦：{masked_scope['title']}）" if masked_scope is not None else "智能审核（文书技能包 + 本地知识库 RAG）"
    try:
        answer = client.complete(
            prompt,
            system=system,
            call_type="audit",
            case_id=case_id,
            label=label_prefix,
            max_tokens=int(settings.get("max_tokens") or 131072),
            cancel_event=cancel_event,
        )
        valid_rule_refs = (
            {str(c.chunk_id) for c in kb_chunks if getattr(c, "chunk_id", None)}
            | {str(s["id"]) for s in skills if s.get("id")}
            | {str(s["name"]) for s in skills if s.get("name")}
        )
        try:
            findings = _parse_findings(answer["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session, scope_doc=scope_doc, valid_rule_refs=valid_rule_refs)
        except ValueError:
            retry_prompt = prompt + "\n\n注意：上一次输出无法解析为合法 JSON。本次只允许输出一个 JSON 对象，以 {\"findings\": 开头，不要代码块或解释。"
            retry = client.complete(
                retry_prompt,
                system=system,
                call_type="audit",
                case_id=case_id,
                label="智能审核（格式重试）",
                max_tokens=int(settings.get("max_tokens") or 131072),
                cancel_event=cancel_event,
            )
            findings = _parse_findings(retry["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session, scope_doc=scope_doc, valid_rule_refs=valid_rule_refs)
            answer = retry
        purged = _purge_retracted_findings(store, case_id, int(scope_doc["id"]) if scope_doc is not None else None)
        merged = store.merge_findings(case_id, run_id, findings, scope_document_id=int(scope_doc["id"]) if scope_doc is not None else None)
        stored = merged["findings"]
        usage = answer.get("usage") or {}
        store.finish_audit_run(
            run_id,
            status="ok",
            model=answer.get("model") or "",
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
            skills=[s["id"] for s in skills],
            kb_ids=[c.chunk_id for c in kb_chunks],
            findings_count=len(findings),
            pages_total=pages_total,
            pages_included=pages_included,
        )
        result = {
            "run_id": run_id,
            "scope": "document" if scope_doc is not None else "full",
            "scope_document_id": int(scope_doc["id"]) if scope_doc is not None else None,
            "scope_document_title": str(scope_doc.get("title") or "") if scope_doc is not None else "",
            "model": answer.get("model") or "",
            "usage": usage,
            "call_id": answer.get("call_id"),
            "findings": stored,
            "findings_count": len(stored),
            "run_findings_count": len(findings),
            "new_findings_count": merged["added"],
            "matched_findings_count": merged["matched"],
            "retained_findings_count": merged["retained"],
            "removed_findings_count": merged.get("removed", 0),
            "suppressed_findings_count": merged.get("suppressed", 0),
            "pages_total": pages_total,
            "pages_included": pages_included,
            "prompt_chars": len(prompt),
            "skills": [{"id": s["id"], "name": s["name"], "version": s["version"]} for s in skills],
            "kb_ids": [c.chunk_id for c in kb_chunks],
            "mask_summary": session.mapping_summary(),
        }
        log_info(paths, f"智能审核完成 case_id={case_id} run_id={run_id} pages_included={pages_included}/{pages_total} prompt_chars={len(prompt)} findings_total={len(stored)} matched={merged['matched']} new={merged['added']} retained={merged['retained']} purged_retracted={purged} model={result['model']} tokens={usage.get('total_tokens')}")
        return result
    except LlmCancelled as exc:
        store.finish_audit_run(run_id, status="cancelled", error=str(exc))
        log_warning(paths, f"智能审核已取消 case_id={case_id} run_id={run_id}")
        raise
    except Exception as exc:  # noqa: BLE001  # 任何异常（含解析/正则等意外错误）都必须结束 running 状态
        store.finish_audit_run(run_id, status="failed", error=str(exc))
        log_error(paths, f"智能审核失败 case_id={case_id} run_id={run_id}", exc)
        raise


# ------------------------------------------------------------------ 反馈纠偏草稿

_DATE_TOKEN_RE = re.compile(r"^【D-?\d+(?:_\d+)?】$", re.I)
_PLACEHOLDER_BRACKET_RE = re.compile(r"【([^】\n]{1,40})】")


def _placeholder_replacement(token: str) -> str | None:
    inner = token[1:-1] if token.startswith("【") and token.endswith("】") else token
    if _DATE_TOKEN_RE.match(token) or re.fullmatch(r"D-?\d+(?:_\d+)?", inner, re.I):
        return "相关日期"
    if any(k in inner for k in ("住院号", "病案号", "身份证号", "身份证", "手机号", "联系电话")):
        if "身份证" in inner:
            return "证件号码"
        if "手机号" in inner or "电话" in inner:
            return "联系电话"
        return "住院号"
    if "床号" in inner:
        return "床位号"
    if "病例编号" in inner or "病案编号" in inner:
        return "病例"
    if "姓名" in inner or inner.startswith(("患者", "医护", "医师", "护士")) or inner.endswith("姓名"):
        return "医护人员" if any(k in inner for k in ("医护", "医师", "护士")) else "患者"
    return None


def _generalize_feedback_text(value: Any, session: Any = None) -> str:
    """把反馈草稿中的脱敏占位符泛化为通用医学表述，避免把个案标识或占位符写入共享规则库。"""
    text = str(value or "")
    for token in sorted(list(getattr(session, "reverse", {}).keys() or []), key=len, reverse=True):
        if token and token in text:
            rep = _placeholder_replacement(token) or "相关信息"
            text = text.replace(token, rep)

    def repl_bracket(match: re.Match[str]) -> str:
        raw = match.group(0)
        rep = _placeholder_replacement(raw)
        return rep if rep is not None else raw

    return _PLACEHOLDER_BRACKET_RE.sub(repl_bracket, text)


def generate_feedback_draft(paths: V8Paths, store: V8Store, client: LlmClient, feedback_id: int) -> dict[str, Any]:
    fb = store.get_feedback(feedback_id)
    if fb is None:
        raise KeyError("反馈不存在")
    case = store.get_case(fb["case_id"]) if fb.get("case_id") else None
    finding = store.get_finding(fb["finding_id"]) if fb.get("finding_id") else None
    doc_type = str(fb.get("doc_type") or "").upper()
    if not doc_type and finding:
        doc = store.get_document(finding["document_id"]) if finding.get("document_id") else None
        doc_type = str((doc or {}).get("doc_type") or "")
    all_skills = store.skills.list(enabled_only=True)
    related_skills = [s for s in all_skills if "*" in (s.get("doc_types") or []) or (doc_type and doc_type in [str(x).upper() for x in s.get("doc_types") or []])]
    if not related_skills:
        related_skills = all_skills[:6]
    skill_inventory = "\n".join(f"- {s['id']}：{s['name']}（适用 {','.join(s.get('doc_types') or [])}，v{s['version']}）" for s in all_skills)
    current_skill_block = "\n\n".join(f"### {s['id']} {s['name']}（当前版本 v{s['version']}）\n{s['body']}" for s in related_skills)
    # 反馈草稿同样遵守“发送前脱敏患者标识”设置，避免病例号/姓名/证据原文外发
    from .deidentify import Deidentifier

    settings = getattr(client, "settings", {}) or {}
    mask_on = bool(settings.get("mask", True))
    shift_dates = bool(settings.get("shift_dates", True))
    identity = {
        "patient_name": (case or {}).get("patient_name"),
        "inpatient_no": (case or {}).get("inpatient_no"),
        "bed_no": (case or {}).get("bed_no"),
    }
    session = Deidentifier(enabled=mask_on, shift_dates=shift_dates).create_session(
        identities=[identity] if case else [],
        admission_date=(case or {}).get("admission_date"),
    )

    def mask_text(value: Any) -> str:
        return session.mask(str(value or ""))

    feedback_content = mask_text(fb.get("content"))
    feedback_expected = mask_text(fb.get("expected"))
    masked_finding_title = mask_text((finding or {}).get("title"))
    masked_finding_reason = mask_text((finding or {}).get("reason"))
    masked_finding_evidence = mask_text((finding or {}).get("evidence"))
    # 本地知识库检索不外发到模型，使用未脱敏原始文本以避免【D0】等占位符降低召回精度
    raw_query = " ".join([
        str(fb.get("content") or ""),
        str(fb.get("expected") or ""),
        str((finding or {}).get("title") or ""),
        str((finding or {}).get("reason") or ""),
        str((finding or {}).get("evidence") or ""),
    ])
    kb_chunks = retrieve_kb(store, raw_query, [doc_type] if doc_type else ["*"], [], top_k=6)
    kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) or "（暂无相关条目）"
    finding_block = "（无关联具体问题）"
    if finding:
        finding_block = (
            f"问题标题：{masked_finding_title}\n严重级别：{finding.get('severity') or ''}\n类别：{finding.get('category') or ''}\n"
            f"对应文书：{mask_text(finding.get('document_title'))} 第{finding.get('page') or '?'}页\n"
            f"证据：{masked_finding_evidence}\n原因：{masked_finding_reason}\n建议：{mask_text(finding.get('suggestion'))}"
        )
    if case:
        masked_case_code = "【病例编号】" if (mask_on and case.get("case_code")) else str(case.get("case_code") or "")
        case_line = f"{masked_case_code} {mask_text(case.get('patient_name'))}".strip()
    else:
        case_line = "（未关联病例）"
    system = "你是护理文书质控知识工程师，负责根据护士长反馈修订审核技能或本地知识库。只输出严格 JSON。"
    prompt = f"""请根据下面的护士长反馈，给出应写入本地知识库或文书审核技能的修改草稿。

## 一、反馈信息
反馈编号：{fb.get('code')}
病例：{case_line}
文书类型：{doc_type or '未指定'}
反馈类型：{fb.get('feedback_type') or '其他'}
护士长反馈：{feedback_content}
期望结果：{feedback_expected or '（未填写）'}
关联问题：
{finding_block}

## 二、当前相关技能（可更新，返回修改后的完整正文；也可新建技能）
技能清单：
{skill_inventory}
相关技能原文：
{current_skill_block or '（无）'}

## 三、相关本地知识条目（可更新已有条目，也可新增条目）
{kb_block}

## 四、输出 JSON（只输出 JSON，不要代码块与解释）
{{"target":"skill|knowledge","target_id":"更新时填现有条目ID；新增留空","title":"标题或技能名称","category":"知识条目分类（知识条目用）","doc_types":["BZ"],"tags":["标签（可选）"],"content":"完整 Markdown 正文（更新时为修改后的完整正文，不含 frontmatter）","summary":"一句话说明本次修改要点"}}

要求：
1. 若反馈是误报/口径问题，优先更新对应文书技能（target=skill）的“可以忽略/检查重点”；若是新增标准/规则/科室经验，新增知识条目（target=knowledge，target_id 留空）；若是对现有条款的补充，target=knowledge 且 target_id 填对应条目 ID；
2. content 必须是可直接投入使用的完整 Markdown 正文（不是片段）；更新既有条目时要保留原有有效内容并融入反馈；
3. doc_types 用文书代码（如 BZ、CC、FM、TW），通用填 ["*"]；
4. 草稿写入后供所有病例长期使用：title、content、summary、tags 中严禁出现任何【…】形式的脱敏占位符（如【D0】【D1】【患者1姓名】【病例编号】等），也不得写入个案真实姓名、住院号、具体日期；请统一改写为“患者”“相关日期”“入院当日”“次日”等通用表述。"""
    answer = client.complete(prompt, system=system, call_type="feedback_draft", case_id=fb.get("case_id"), label=f"反馈纠偏草稿 #{fb['code']}")
    data = _json_from_answer(answer["text"])
    if not isinstance(data, dict):
        raise ValueError("模型返回格式不正确，无法解析纠偏草稿")
    target = str(data.get("target") or "").strip().lower()
    if target in ("kb", "knowledge", "知识", "知识库"):
        target = "knowledge"
    elif target in ("skill", "技能"):
        target = "skill"
    else:
        target = "skill" if data.get("target_id") in [s["id"] for s in all_skills] else "knowledge"
    doc_types = data.get("doc_types") or ([] if not doc_type else [doc_type])
    if isinstance(doc_types, str):
        doc_types = [x.strip() for x in doc_types.split(",") if x.strip()]
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [x.strip() for x in tags.split(",") if x.strip()]
    content = _generalize_feedback_text(data.get("content"), session).strip()
    if not content:
        raise ValueError("模型未返回有效草稿内容")
    target_id = str(data.get("target_id") or "").strip()
    if target == "skill" and not target_id:
        matched_skill = _unique_matching_skill(store, doc_types)
        if matched_skill is not None:
            target_id = matched_skill["id"]
    clean_tags = [_generalize_feedback_text(t, session).strip() for t in tags]
    return {
        "target": target,
        "target_id": target_id,
        "title": _generalize_feedback_text(data.get("title"), session).strip() or "未命名草稿",
        "category": _generalize_feedback_text(data.get("category"), session).strip() or "专科经验",
        "doc_types": doc_types,
        "tags": [t for t in clean_tags if t],
        "content": content,
        "summary": _generalize_feedback_text(data.get("summary"), session).strip(),
        "model": answer.get("model"),
        "call_id": answer.get("call_id"),
        "usage": answer.get("usage"),
    }


def _unique_matching_skill(store: V8Store, doc_types: list[Any]) -> dict[str, Any] | None:
    targets = {str(x).strip().upper() for x in (doc_types or []) if str(x).strip()}
    if not targets:
        return None
    matches = [
        s
        for s in store.skills.list(enabled_only=True)
        if {str(x).strip().upper() for x in (s.get("doc_types") or [])} == targets
    ]
    return matches[0] if len(matches) == 1 else None


def apply_feedback_draft(store: V8Store, feedback_id: int, draft: dict[str, Any]) -> dict[str, Any]:
    fb = store.get_feedback(feedback_id)
    if fb is None:
        raise KeyError("反馈不存在")
    target = str(draft.get("target") or "knowledge").strip().lower()
    if target not in ("skill", "knowledge"):
        target = "knowledge"
    collection = store.skills if target == "skill" else store.knowledge
    content = _generalize_feedback_text(draft.get("content")).strip()
    if not content:
        raise ValueError("草稿内容不能为空")
    doc_types = draft.get("doc_types") or ["*"] if target == "skill" else draft.get("doc_types") or ["*"]
    if isinstance(doc_types, str):
        doc_types = [x.strip() for x in doc_types.split(",") if x.strip()]
    target_id = str(draft.get("target_id") or "").strip()
    if target == "skill" and not target_id:
        matched_skill = _unique_matching_skill(store, doc_types)
        if matched_skill is not None:
            # 同类文书已有唯一技能时默认更新它，避免误新建 skill-BZ-2 造成同类型技能口径冲突
            target_id = matched_skill["id"]
    existing = collection.get(target_id) if target_id else None
    warning = ""
    if target == "skill" and existing is not None and not existing.get("enabled", True):
        warning = "该技能当前处于停用状态，新规则保存后暂不参与审核，请到“技能包”页启用该技能"
    meta: dict[str, Any] = {"doc_types": doc_types}
    if target == "skill":
        meta["name"] = _generalize_feedback_text(draft.get("title")).strip() or (existing or {}).get("name") or "审核技能"
    else:
        meta["title"] = _generalize_feedback_text(draft.get("title")).strip() or (existing or {}).get("title") or "知识条目"
        meta["category"] = str(draft.get("category") or (existing or {}).get("category") or "专科经验")
        if draft.get("tags") is not None:
            tags = draft.get("tags")
            if isinstance(tags, str):
                tags = [x.strip() for x in tags.split(",") if x.strip()]
            meta["tags"] = tags
    entry = collection.save(target_id if existing else None, meta=meta, body=content, actor="本机操作人", note=f"反馈 {fb.get('code') or feedback_id} 纠偏")
    summary = str(draft.get("summary") or "").strip()
    note_text = f"由反馈 #{fb.get('code') or feedback_id} 生成" + (f"；{warning}" if warning else "")
    updated = store.update_feedback(
        feedback_id,
        {
            "status": "processed",
            "resolution_target": target,
            "resolution_id": entry["id"],
            "resolution_version": entry["version"],
            "resolution_summary": summary or f"已更新{'技能' if target == 'skill' else '知识'} {entry['id']}",
            "resolution_note": note_text,
            "processed_at": now_iso(),
        },
    )
    return {
        "target": target,
        "id": entry["id"],
        "version": entry["version"],
        "entry": entry,
        "feedback": updated,
        "warning": warning,
    }

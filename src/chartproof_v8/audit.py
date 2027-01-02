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
from .evidence import contains_quote, normalize_quote
from .identity import parse_identity_text as _parse_identity_text
from .llm import LlmCancelled, LlmClient
from .log import log_error, log_info, log_warning
from .precheck import drop_repeated, run_prechecks
from .ward_rules import drop_by_ward_rules, ward_rules_prompt
from .store import DOC_TYPE_NAMES, V8Store, coerce_finding_id, finding_text_key, guess_doc_type
from .util import now_iso, safe_filename

ALLOWED_CATEGORIES = ("跨文书矛盾", "记录缺失", "临床逻辑", "时间错误", "术语规范", "其他")
ALLOWED_SEVERITIES = ("高", "中", "低")
MARKDOWN_FORMAT_MARK = "解析增强版v4"  # 解析格式标记：缺少该标记的旧文书在下次审核时按新版解析重建 Markdown


# ------------------------------------------------------------------ PDF 导入与预览

_DOC_HEADING_PREFIX_RE = re.compile(r"^(?:文书名称|文书标题|标题)\s*[:：]\s*")
_DOC_HEADING_SUFFIX_RE = re.compile(r"(?:单|记录|记录单|核查表|核查单|评估表|评估单|同意书|告知书|医嘱)$")
_IDENTITY_LINE_RE = re.compile(r"^(?:姓名|性别|年龄|科室|科别|床号|住院号|病案号|入院日期|出院日期|孕产次|预产期|胎位|诊断|第\d+页)")


def _formal_doc_type_from_pages(pages: list[dict[str, Any]]) -> tuple[str | None, str]:
    """从首页表头区域的独立短行识别正式文书标题（如“待产记录”“一般护理记录单”）。

    只检查不含数字/冒号/标点的短中文行且要求行尾具备文书名称特征，避免把正文里的
    “体温36.5”“生命体征”等普通字段误当作文书标题；正文数据行不参与类别判定。
    """
    for page in pages[:2]:
        text = str(page.get("text") or "")
        lines = [line.strip() for line in text.splitlines()]
        if not any(lines):
            lines = [str(b.get("text") or "").strip() for b in (page.get("blocks") or [])]
        for line in lines[:24]:
            if not line or "|" in line:
                continue
            cleaned = line
            prefix = _DOC_HEADING_PREFIX_RE.match(cleaned)
            if prefix:
                cleaned = cleaned[prefix.end():].strip()
            if re.fullmatch(r"[-:：\s|]+", cleaned):
                continue
            cleaned = re.sub(r"\s+", "", cleaned)
            if not cleaned or not (2 <= len(cleaned) <= 18):
                continue
            if re.search(r"[\d，。；,;:：]", cleaned):
                continue
            if _IDENTITY_LINE_RE.match(cleaned):
                continue
            if not re.fullmatch(r"[\u4e00-\u9fff（）()·]+", cleaned):
                continue
            # 允许“待产记录（一）”这类带中文序号后缀的正式标题，仍要求主体是文书名称
            heading_probe = re.sub(r"[（(][^()（）]{1,8}[）)]$", "", cleaned)
            if not _DOC_HEADING_SUFFIX_RE.search(heading_probe):
                continue
            code = guess_doc_type(heading_probe) or guess_doc_type(cleaned)
            if code:
                return code, cleaned
    return None, ""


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
                    texts[idx - 1] = pdf.lines_from_chars(pdf.page_chars(page_obj), _display_box(page_obj))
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
    # 文书类别优先看 PDF 首页正式标题；文件名仅在正文无明确标题时兜底；正文关键词最后兜底。
    # 正文出现“体温”“生命体征”等普通词不能压过“待产记录”“危重护理记录单”等正式标题。
    head_text = "\n".join(
        "\n".join(str(b.get("text") or "") for b in page.get("blocks") or []) + "\n" + str(page.get("text") or "")[:400]
        for page in pages[:2]
    )
    heading_type, heading_text = _formal_doc_type_from_pages(pages)
    filename_type = guess_doc_type(title)
    doc_type_warning = ""
    if heading_type:
        doc_type = heading_type
        type_basis = "正文标题"
        if filename_type and filename_type != heading_type:
            doc_type_warning = (
                f"文件名类别为{DOC_TYPE_NAMES.get(filename_type, filename_type)}，"
                f"与正文标题“{heading_text}”识别的{DOC_TYPE_NAMES.get(heading_type, heading_type)}不一致，"
                "已按正文标题归类，请核对文书类别"
            )
    elif filename_type:
        doc_type = filename_type
        type_basis = "文件名"
    else:
        fallback_type = guess_doc_type(head_text)
        doc_type = fallback_type
        type_basis = "正文关键词" if fallback_type else ""
    note = f"共 {info.page_count} 页：{ok_pages} 页文字层直接提取"
    if ok_pages < info.page_count:
        note += f"，{info.page_count - ok_pages} 页无有效文字层，未纳入自动审核"
    if ok_pages:
        note += f"，已生成 Markdown 表格（{table_count} 个）" if table_count else "，已生成 Markdown 文本"
        note += f"，{MARKDOWN_FORMAT_MARK}"
    if type_basis:
        note += f"，类别识别依据：{type_basis}"
    if doc_type_warning:
        note += f"，{doc_type_warning}"
    return {
        "title": title,
        "doc_type": doc_type,
        "doc_type_warning": doc_type_warning,
        "page_count": info.page_count,
        "parse_note": note,
        "pages": pages,
    }


def _iter_page_identities(pages: list[dict[str, Any]]) -> list[tuple[int, dict[str, str]]]:
    out: list[tuple[int, dict[str, str]]] = []
    for index, page in enumerate(pages, start=1):
        blocks = page.get("blocks") or []
        block_text = "\n".join(str(b.get("text") or "") for b in blocks if str(b.get("text") or "").strip())
        text = str(page.get("text") or "")
        raw = block_text if block_text.strip() else text
        if raw.strip():
            out.append((index, _parse_identity_text(raw)))
    return out


def _extract_identity(pages: list[dict[str, Any]]) -> dict[str, str]:
    """从 PDF 文字层自动识别患者基本信息（姓名/住院号/床号/入院日期/科室）。

    优先使用原始坐标文字行 blocks（不受表格转 Markdown 排版影响）；每个字段分别向后页补齐，
    避免前两页只找到病案号就停止扫描导致姓名/入院日期漏识别。
    同时检查不同页明确指向不同患者（不同病案主号或不同姓名）的混合 PDF，阻止静默归到第一人名下。
    """
    parsed_pages = _iter_page_identities(pages)
    main_numbers: dict[str, tuple[int, str]] = {}
    names: dict[str, tuple[int, str]] = {}
    for index, parsed in parsed_pages:
        main_no = _main_inpatient_no(parsed.get("inpatient_no"))
        if main_no and main_no not in main_numbers:
            main_numbers[main_no] = (index, str(parsed.get("inpatient_no") or "").strip())
        name_key = _normalize_patient_name(parsed.get("patient_name"))
        if name_key and name_key not in names:
            names[name_key] = (index, str(parsed.get("patient_name") or "").strip())
    if len(main_numbers) > 1:
        detail = "、".join(f"第 {idx} 页 {raw}" for idx, raw in main_numbers.values())
        raise ValueError(f"该 PDF 不同页面识别到不同病案主号（{detail}），疑似混合了多位患者的文书，请拆分为单人 PDF 后分别导入")
    # 有主号时以主号为准（同一主号的母婴分支可合法出现新生儿姓名）；
    # 完全没有主号可核对时，不同页出现不同患者姓名同样需要拦住，避免静默归到第一人。
    if not main_numbers and len(names) > 1:
        detail = "、".join(f"第 {idx} 页 {raw}" for idx, raw in names.values())
        raise ValueError(f"该 PDF 不同页面识别到不同患者姓名（{detail}），疑似混合了多位患者的文书，请拆分为单人 PDF 后分别导入")
    info: dict[str, str] = {}
    wanted = ("patient_name", "inpatient_no", "bed_no", "admission_date", "department")
    for _index, parsed in parsed_pages:
        for key in wanted:
            if key not in info and parsed.get(key):
                info[key] = parsed[key]
        if all(k in info for k in wanted):
            break
    return info


_NEWBORN_NAME_SUFFIX_RE = re.compile(r"(?:之子|之女)$")
_NUMERIC_HYPHEN_BRANCH_RE = re.compile(r"^(\d{5,})-\d{1,2}$")


def _main_inpatient_no(value: Any) -> str:
    """剥离病案号尾部的分支副号，得到完整初始建档主号。

    支持下划线分支（如 1008833_1、1008833_2、1008833_12）以及纯数字主号的连字符分支
    （如 1009857-1、1009857-2）；不处理 ZY2026-001 这类含字母的主号，避免误伤本身含连字符的住院号。
    """
    text = str(value or "").strip()
    m = _NUMERIC_HYPHEN_BRANCH_RE.match(text)
    if m:
        return m.group(1)
    return re.sub(r"(?:_\d+)+$", "", text)


def _has_branch_suffix(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(re.search(r"(?:_\d+)+$", text) or _NUMERIC_HYPHEN_BRANCH_RE.match(text))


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


def _adopt_blank_case(store: V8Store, case_id: int | None, identity: dict[str, str]) -> dict[str, Any] | None:
    """病例详情内上传：当前病例姓名和住院号都没填时，用文书识别出的身份补全它，而不是另建病例。

    该患者已有其他病例时仍归到原病例（返回 None），避免同一患者拆成两份。
    """
    if not case_id:
        return None
    case = store.get_case(int(case_id))
    if case is None or str(case.get("patient_name") or "").strip() or str(case.get("inpatient_no") or "").strip():
        return None
    if _find_import_case(store, identity) is not None:
        return None
    changes = {
        k: str(identity.get(k) or "").strip()
        for k in ("patient_name", "inpatient_no", "department", "bed_no", "admission_date")
        if str(identity.get(k) or "").strip() and not str(case.get(k) or "").strip()
    }
    store.update_case(int(case_id), changes)
    return store.get_case(int(case_id))


def import_pdf_bytes(paths: V8Paths, store: V8Store, case_id: int, filename: str, data: bytes) -> dict[str, Any]:
    """保存并解析一份 PDF，归入指定病例（用于病例详情内继续上传）。"""
    if not data:
        raise ValueError("文件内容为空")
    original_name = Path(str(filename).replace("\\", "/")).name or "document.pdf"
    if not original_name.lower().endswith(".pdf"):
        raise ValueError("仅支持上传 PDF 文档")
    safe = safe_filename(original_name, max_len=80, fallback=f"{uuid.uuid4().hex[:8]}.pdf")
    if not safe.lower().endswith(".pdf"):
        safe += ".pdf"
    case_dir = paths.originals_dir / str(case_id)
    case_dir.mkdir(parents=True, exist_ok=True)
    stored_path = case_dir / f"{uuid.uuid4().hex[:8]}_{safe}"
    stored_path.write_bytes(data)
    try:
        parsed = _parse_pdf_file(stored_path, original_name)
        _extract_identity(parsed.get("pages") or [])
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
            file_hash=hashlib.sha256(data).hexdigest(),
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
        raise ValueError("仅支持上传 PDF 文档")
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
            restored = store.restore_missing_pdf(existing["id"], prep["temp_path"])
            try:
                prep["temp_path"].unlink(missing_ok=True)
            except OSError:
                pass
            existing_case = store.get_case(int(existing.get("case_id") or 0)) if existing.get("case_id") else None
            return {
                "restored": restored,
                "case": existing_case or {"id": existing.get("case_id"), "case_code": existing.get("case_code") or ""},
                "document": existing,
                "identity": identity,
                "created_case": False,
                "reassigned": False,
                "identity_unverified": not has_identity,
                "weak_identity": bool(prep.get("weak_identity")),
                "duplicate": True,
            }
        adopted = _adopt_blank_case(store, fallback_case_id, identity) if has_identity else None
        if adopted is not None:
            case, created_case = adopted, False
        elif has_identity:
            case, created_case = _resolve_identity_case(store, identity)
        elif fallback_case_id is not None:
            case = store.get_case(int(fallback_case_id))
            if case is None:
                raise ValueError("病例不存在")
            created_case = False
        else:
            case, created_case = _resolve_identity_case(store, identity)
        reassigned = fallback_case_id is not None and int(case["id"]) != int(fallback_case_id)
        stored = _store_prepared_pdf(paths, store, prep, case, created_case=created_case, reassigned=reassigned)
        warning = str((prep.get("parsed") or {}).get("doc_type_warning") or "")
        if warning:
            stored["warning"] = warning
        return stored
    except Exception:
        try:
            prep["temp_path"].unlink(missing_ok=True)
        except OSError:
            pass
        raise


def auto_import_pdf_batch(
    paths: V8Paths, store: V8Store, files: list[tuple[str, bytes]], on_progress: Any = None, *, fallback_case_id: int | None = None,
) -> dict[str, Any]:
    """首页和病例详情共用同一批量归属逻辑；详情上传的匿名文书优先归到用户指定病例。"""
    prepared: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    total_files = len(files)
    for idx, (filename, data) in enumerate(files, start=1):
        def _emit_import(phase: str, processed: int, message: str, *, _idx: int = idx, _name: str = filename) -> None:
            if not callable(on_progress):
                return
            try:
                on_progress(
                    {
                        "stage": "import",
                        "phase": phase,
                        "index": _idx,
                        "current": _idx,
                        "processed": processed,
                        "total": total_files,
                        "name": _name,
                        "message": message,
                    }
                )
            except Exception:  # noqa: BLE001
                pass

        # 解析中按“已解析份数”计数：正在解析第 2/2 份时已处理仍是 1/2，不能提前显示 100%。
        _emit_import("parsing", idx - 1, f"正在解析第 {idx}/{total_files} 份 PDF：{filename}（已解析 {idx-1}/{total_files}）")
        try:
            prepared.append(_prepare_pdf_upload(paths, filename, data))
        except Exception as exc:  # noqa: BLE001
            log_warning(paths, f"导入 PDF 失败 {filename}: {type(exc).__name__}: {exc}")
            errors.append({"name": filename, "error": str(exc)})
        _emit_import("parsed", idx, f"已解析第 {idx}/{total_files} 份 PDF（已解析 {idx}/{total_files}）")
    cases_map: dict[int, dict[str, Any]] = {}
    warnings: list[dict[str, str]] = []
    unverified: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    reassigned: list[dict[str, Any]] = []
    try:
        def record_duplicate(prep: dict[str, Any], existing: dict[str, Any], target_case: dict[str, Any] | None = None) -> None:
            title = existing.get("title") or "未命名文书"
            existing_case_code = str(existing.get("case_code") or (target_case or {}).get("case_code") or "")
            existing_case_id = existing.get("case_id") or (target_case or {}).get("id")
            if existing_case_code:
                msg = f"该 PDF 与病例 {existing_case_code} 的文书《{title}》内容相同，已跳过重复导入"
            else:
                msg = f"该 PDF 与已有文书《{title}》内容相同，已跳过重复导入"
            if prep["temp_path"].is_file() and store.restore_missing_pdf(existing["id"], prep["temp_path"]):
                msg = f"已为病例 {existing_case_code} 的文书《{title}》补回缺失原件，保留原审核记录"
            warnings.append({"document_id": existing["id"], "name": prep["original_name"], "message": msg})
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

        # 在创建任何病例之前排除同批重复文件，避免同名歧义导致空病例或重复文书。
        unique: dict[str, dict[str, Any]] = {}
        for prep in prepared:
            file_hash = prep["file_hash"]
            if file_hash in unique:
                prep["_repeat"] = True
                continue
            unique[file_hash] = prep
            existing = store.find_document_by_hash(file_hash)
            if existing is not None:
                prep["_global_dup"] = existing
        # 重复件也提供本批患者身份；先处理所有明确主号，再决定弱身份能否唯一归属。
        # 匿名重复件可阻止误归给另一个患者，但不能独自成为新匿名件的患者身份依据。
        verified_ids = {int(p["_global_dup"]["case_id"]) for p in unique.values() if p.get("_global_dup")}
        identified = [p for p in unique.values() if not p.get("_global_dup") and p["has_identity"]]
        numbers_by_name: dict[str, set[str]] = {}
        for identity in [*store.list_cases(), *(p["identity"] for p in identified)]:
            name = _normalize_patient_name(identity.get("patient_name"))
            number = _main_inpatient_no(identity.get("inpatient_no"))
            if name and number:
                numbers_by_name.setdefault(name, set()).add(number)
        for prep in sorted(identified, key=lambda item: item["weak_identity"]):
            identity = prep["identity"]
            name = _normalize_patient_name(identity.get("patient_name"))
            adopted = _adopt_blank_case(store, fallback_case_id, identity)
            if adopted is not None:
                case, created = adopted, False
            elif not prep["weak_identity"] and len(numbers_by_name.get(name, ())) > 1 and not _find_import_case(store, {"inpatient_no": identity["inpatient_no"]}):
                # 同名多主号时，不能将已有的无号病例补成批次中恰好排首位的主号。
                case, created = store.create_case(identity), True
            else:
                case, created = _resolve_identity_case(store, identity)
            prep["_case"] = case
            prep["_created"] = created
            verified_ids.add(int(case["id"]))
        primary_case_id = fallback_case_id
        if not primary_case_id and len(verified_ids) == 1 and any(p["has_identity"] for p in unique.values()):
            primary_case_id = next(iter(verified_ids))
        for prep in unique.values():
            if prep.get("_global_dup") is not None or prep["has_identity"]:
                continue
            if primary_case_id is not None:
                case = store.get_case(primary_case_id)
                if case is not None:
                    prep["_case"] = case
                    prep["_created"] = False
                    prep["_merged_batch"] = True
        for prep in prepared:
            if prep.get("_repeat"):
                prep["_global_dup"] = store.find_document_by_hash(prep["file_hash"])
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
            if fallback_case_id and int(case["id"]) != fallback_case_id:
                reassigned.append({"document": doc, "case": result["case"], "identity": result["identity"], "created_case": created})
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
                if fallback_case_id:
                    msg = "未识别到姓名或病案号，已按当前病例保存，请人工核对文书归属"
                warnings.append({"document_id": doc["id"], "name": prep["original_name"], "message": msg})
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
                        "document_id": doc["id"],
                        "name": prep["original_name"],
                        "message": f"仅识别到姓名（未识别到住院号/病案号），已归入病例 {case.get('case_code') or ''}，请核对文书归属",
                    }
                )
            doc_type_warning = str((prep.get("parsed") or {}).get("doc_type_warning") or "")
            if doc_type_warning:
                warnings.append({"document_id": doc["id"], "name": prep["original_name"], "message": doc_type_warning})
        for entry in cases_map.values():
            entry["case"] = store.get_case(entry["case"]["id"]) or entry["case"]
        if fallback_case_id:
            return {
                "ok": bool(cases_map) or bool(warnings),
                "documents": cases_map.get(fallback_case_id, {}).get("documents", []),
                "reassigned": reassigned,
                "warnings": warnings,
                "errors": errors,
            }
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
    v2 为 PyMuPDF 回退字体渲染，v3 为内嵌楷体（KaiTi）渲染，v4 起统一将未内嵌中文字体替换为内嵌仿宋（FangSong）渲染，v5 补上仿宋缺少的体温符号 ✘；
    升级渲染方式后换用新文件名，旧缓存自然失效、按需重新渲染。
    """
    doc = store.get_document(document_id)
    if doc is None:
        raise KeyError("文书不存在")
    if not (1 <= page_index <= int(doc.get("page_count") or 0)):
        raise KeyError("页码超出范围")
    cache = paths.pages_dir / f"doc_{document_id}_p{page_index:03d}_d170_v5.jpg"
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
    low = text.lower()
    if text in ("高", "严重", "重要", "高风险", "高危", "高度", "高严重度", "紧急") or low in ("high", "critical"):
        return "高"
    if text in ("中", "警告", "一般", "中风险", "中度", "中等", "中等风险", "中严重度") or low in ("medium", "moderate", "warning"):
        return "中"
    if text in ("低", "低风险", "低危", "轻微", "提示", "轻微风险") or low in ("low", "info"):
        return "低"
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
    from .store import builtin_knowledge_ids

    entries = store.knowledge.list(enabled_only=True)
    if not entries:
        return []
    chunks: list[KbChunk] = []
    scope = {str(code).strip().upper() for code in doc_codes if code}
    for e in entries:
        targets = {str(code).strip().upper() for code in e.get("doc_types") or ["*"]}
        if scope and "*" not in scope and "*" not in targets and not targets.intersection(scope):
            continue  # 适用范围是审核的硬约束，关键词/事件分数不得越界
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
        ranked = kb.retrieve_scored(
            query_text=query_text,
            doc_types=doc_codes,
            event_tags=event_tags,
            fts_limit=max(top_k * 3, 40),
        )
        if len(ranked) <= top_k or top_k < 3:
            return [c for _, c, _ in ranked[:top_k]]

        builtin_ids = builtin_knowledge_ids()
        selected: dict[str, tuple[float, KbChunk]] = {}

        def _pick(score: float, chunk: KbChunk) -> bool:
            if len(selected) >= top_k or chunk.chunk_id in selected:
                return False
            selected[chunk.chunk_id] = (score, chunk)
            return True

        # 1. 始终保留总分第一条目
        _pick(ranked[0][0], ranked[0][1])

        # 2. 为有实际检索信号（关键词/FTS/标签命中）的科室自定义/反馈衍生知识保留配额，避免被内置标准挤出
        custom_quota = min(3, max(1, top_k // 4))
        custom_picked = sum(1 for cid in selected if cid not in builtin_ids)
        for score, chunk, has_signal in ranked:
            if custom_picked >= custom_quota or len(selected) >= top_k:
                break
            if chunk.chunk_id not in builtin_ids and has_signal:
                if _pick(score, chunk):
                    custom_picked += 1

        # 3. 多文书审核时，为本次涉及的每类文书保留至少 1 条专属条款，避免长病例下部分文书被挤出
        specific_scope = [c for c in dict.fromkeys(str(x).strip().upper() for x in doc_codes if x) if c != "*"]
        if specific_scope and "*" not in scope:
            best_by_code: dict[str, tuple[float, KbChunk]] = {}
            for code in specific_scope:
                best_signal: tuple[float, KbChunk] | None = None
                best_any: tuple[float, KbChunk] | None = None
                for score, chunk, has_signal in ranked:
                    c_types = {str(d).strip().upper() for d in (chunk.doc_types or []) if str(d).strip()} - {"*"}
                    if code not in c_types:
                        continue
                    if best_any is None:
                        best_any = (score, chunk)
                    if has_signal and best_signal is None:
                        best_signal = (score, chunk)
                        break
                chosen = best_signal or best_any
                if chosen is not None:
                    best_by_code[code] = chosen
            for _code, (score, chunk) in sorted(best_by_code.items(), key=lambda kv: (-kv[1][0], kv[1][1].chunk_id)):
                if len(selected) >= top_k:
                    break
                _pick(score, chunk)

        # 4. 其余名额按总分顺位补齐
        for score, chunk, _has_signal in ranked:
            if len(selected) >= top_k:
                break
            _pick(score, chunk)

        ordered = sorted(selected.values(), key=lambda item: (-item[0], item[1].chunk_id))
        return [c for _, c in ordered]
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


def _skill_prompt_block(skill: dict[str, Any]) -> str:
    return f"### {skill['name']}（{skill['id']} v{skill['version']}）\n{skill['body']}"


def _build_audit_prompt(
    case: dict[str, Any],
    docs: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    kb_chunks: list[Any],
    masked_digest: str,
    *,
    scope_doc: dict[str, Any] | None = None,
    date_shifted: bool = False,
    masked: bool = True,
    prior_findings: list[dict[str, Any]] | None = None,
    day_zero_is_admission: bool = True,
    program_findings: list[str] | None = None,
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
    skill_block = "\n\n".join(_skill_prompt_block(s) for s in skills) or "（无匹配技能，按通用护理质控原则审核）"
    kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) or "（本次未检索到相关知识条目，请依据技能与专业常识审核）"
    kb_block += ward_rules_prompt([str(d.get("doc_type") or "") for d in docs])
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
    has_tw = any(str(d.get("doc_type") or "").upper() == "TW" for d in docs)
    tw_restored = "|体温℃|" in masked_digest
    checkbox_restored = "√" in masked_digest and "□" in masked_digest
    tw_rule = (
        "电子体温单（TW）已由程序按坐标还原为“每日一行”的表格：“15时36.5”表示当日 15 时记录 36.5，空格表示该日该项没有记录，"
        "时点是约 4 小时的时段（15时代表 13～17 时测量），不是精确钟点，不得与入院等事件的具体时刻比较；表中只列到有数据的最后一天；最后一行通常是导出当日，可能尚未录完，不得据此报告漏记。"
        "入院当日缺项、手术/分娩当日体重与疼痛缺项、大便与体温漏记已由程序核对，不要重复报告；"
        "请重点核对：体温≥37.5℃后的复测与降温处理、疼痛评分≥4 分后的止痛与复评、血压脉压差、出入量，以及与危重单/待产记录等同日同时点数值和事件时间是否矛盾；"
        "体重栏写“卧床”属于科室认可的合规写法，不得作为问题报告；"
        if has_tw and tw_restored
        else "电子体温单（TW）属于图形曲线表：文本层中的坐标刻度、图例、●/✘/▲ 符号及曲线区单列数字（如住院天数、刻度数字）不构成完整逐日记录，"
        "不得据此报告住院天数、血压/疼痛评分频次等图形推断类问题；但体温单上的文字字段（入院生命体征、体重与评估、大便记录、事件时间、表头身份信息）应按表格列名正常核对，明确缺失时应报告；"
        "体重栏写“卧床”属于科室认可的合规写法，不得作为问题报告；"
        if has_tw
        else ""
    )
    checkbox_rule = (
        "⑤核查类表单的勾选框已还原为文字：“√”表示紧随其后的选项已勾选，“□”表示未勾选。请据此核对勾选内容与诊断、用药、产程、分娩及新生儿记录是否一致"
        "（例如诊断有妊娠合并症却勾“否”、已用抗菌药物却勾“否”、初/经产妇与产次不符）；漏勾、同时勾选是和否、清点物品与纱布数量已由程序核对，不要重复报告；\n"
        if checkbox_restored
        else "⑤含大量“是/否”勾选项的核查类表单（如安全核查记录）未能取得勾选状态：文字层同时出现“是…否”时，不得推断为已勾选，不得作为跨文书矛盾的证据，也不要仅因看不到勾选而报告；\n"
    )
    multi_fetal_rule = (
        "多胎妊娠（双胎/三胎等）程序判定口径："
        "①同一病例存在多份出生记录且病案号主号相同、仅尾部副号不同（如 _1/_2/_3 或 -1/-2/-3，例：同一主号_1 与 同一主号_2）时，"
        "属于双胎/多胎新生儿各自的病案号副号，同母多胎新生儿姓名均为“某某之子/之女”亦属正常，"
        "不得报告“病案号不一致/矛盾/副号填写错误”或“重复记录”；"
        "②待产/产程/催产记录胎心（次/分）列同一格记录两个数值（如 142/153、153/160）时，"
        "为双胎/多胎各胎儿胎心率分别记录，两个数值谁高谁低均属正常，不得当作血压/收缩压/舒张压/脉压，"
        "不得报告“舒张压高于收缩压/脉压为负/数值异常/误录”；"
        "③本地确定性统计指标给出“多胎妊娠程序判定”时直接采信该结论，不得对上述两类情况输出问题；"
    )
    reconcile_block = ""
    reconcile_hint = ""
    if prior_findings:
        prior_lines = "\n".join(
            f"F{p['id']} [{p['status_label']}] {p['location']} | 类别：{p['category']} | 标题：{p['title']} | 证据：{p['evidence']} | 原因：{p['reason']}"
            for p in prior_findings
        )
        reconcile_hint = "（matched_finding_id 默认 null；仅当本条疑似与下方“历史人工结论对账”中的某条重复时填写其编号数字，仅供人工核对提示）"
        reconcile_block = (
            "\n\n### 历史人工结论对账（仅用于标注疑似重复候选，不要省略或隐藏任何问题）\n"
            "下列问题已由质控人员人工处理（已确认/已忽略）。对本次输出的每一条问题：只有当它与下列某一条疑似为**完全相同的具体问题**"
            "（同一检查项、同一阶段/部位/时间点、同一原文位置）时，才在 matched_finding_id 中填写该条的编号数字（如 F12 填 12），仅供人工核对提示；"
            "只要检查项、前/后阶段、左/右、部位、数量/剂量/途径等属性、时间点或原文位置有任何一处不同，或你不确定，一律填 null。"
            "不要因为某历史问题已被忽略就省略与它不同的新问题。\n"
            f"{prior_lines}\n"
        )
    effective_date_shifted = bool(masked and date_shifted)
    day_zero = (
        "【D0】为入院当日"
        if day_zero_is_admission
        else "病例未填写入院日期，【D0】只是本次文书中最早的记录日期，不代表入院日，不得据此推断入院时间"
    )
    date_rule = (
        f"注意：摘要包中的日期已脱敏平移为【D0】【D1】…等相对日期占位符（{day_zero}；【D3_2】与【D3】是同一天的不同书写格式），请按相对日期理解；"
        "输出中提到日期时必须原样写完整占位符（含【】），不得写成“D3”或“第3天”；不要检查或报告“日期写法不统一/日期格式不一致”。\n"
        if effective_date_shifted
        else ""
    )
    digest_heading_note = (
        "（已脱敏；日期已平移为【D0】【D1】…等占位符，请按相对日期理解）"
        if effective_date_shifted
        else ("（已脱敏；日期保持原文未平移）" if masked else "（未开启脱敏，展示原始文本）")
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
    program_block = ""
    if program_findings:
        program_block = "\n\n### 程序已核对出的问题（会直接列入问题清单，不要重复报告）\n" + "\n".join(f"- {t}" for t in program_findings) + "\n"
    confirmed_no = strategy_no + 1
    no_finding_no = confirmed_no + 1
    prompt = f"""## 一、患者病例与文书清单
{scope_line}病例编号：{case.get('case_code') or ''}；患者：{case.get('patient_name') or '（未填）'}；住院号：{case.get('inpatient_no') or '（未填）'}；床号：{case.get('bed_no') or '（未填）'}；入院日期：{case.get('admission_date') or '（未填）'}
文书清单：
{doc_lines}

## 二、审核技能（请严格遵循其中的检查重点、可忽略项与重点检查项）
{skill_block}

## 三、本地知识库条款（仅用于各条款列明的适用文书，* 通用；RAG 检索；rule_ref 只能引用下方方括号内实际给出的条目 ID）
{kb_block}

## 四、患者跨文书摘要包{digest_heading_note}
{date_rule}摘要包中同时包含：带列名的跨文书时间线（每行格式为“列名=值”）、以及按文书逐页整理的 Markdown 原文（含表格上下的页眉字段、备注、诊断等页面文字；表格每行对应原 PDF 的同一行，列名与数值一一对应；请优先按表格列名对应关系理解数据）。同类型有多份文书时，方括号标签带 #编号 后缀（如 HL#12），用于区分具体文书。
{masked_digest}

## 五、输出要求
只输出以下结构的严格 JSON（不要 Markdown 代码块、不要解释）：
{{"findings":[{{"severity":"高|中|低","category":"跨文书矛盾|记录缺失|临床逻辑|时间错误|术语规范|其他","title":"简短问题标题","document_title":"对应文书标题或方括号标签（同类型多份时保留 #编号，需与文书清单/摘要一致）或“跨文书”","page":1,"evidence":"逐字引用摘要包/原文中的证据","reason":"为什么是问题","suggestion":"回 HIS 修改或核实建议","rule_ref":"仅限第二、三节实际列出的技能或知识条目 ID，无依据则留空","matched_finding_id":null}}]}}{reconcile_hint}{program_block}{reconcile_block}

要求：
1. 只报告确实存在、临床质控需要核实或修改的问题，按严重程度从高到低排序；
2. evidence 必须逐字来自上面的摘要包或对应文书，不得改写、编造，也不得自加“[TW] 2pdf 第1页：”“[时间 | 文书 P1]”等文书标签/页码引用前缀；表格类证据必须引用**包含具体数值或文字的实际数据行/单元格内容**（如某日某时的数值行），不得仅抄 Markdown 表头行（如 |日期|时间|胎心|宫缩|胎动|备注|）充当 evidence；记录缺失、不完整、频次不足类问题必须引用相关列已有的实际单元格值或相邻数据行作为依据；
3. rule_ref 只能填写上方第二节技能（如方括号/标题后列出的 skill- 开头 ID）或第三节知识条目方括号中**实际列出**的 ID，原样照抄，严禁编造未列出的编号；没有明确引用依据时必须留空字符串 ""。document_title 在同类型多份文书时请带上对应 #编号 标签或确保 evidence 能唯一定位该文书；
{focus_rule}{missing_no}. 判断某信息“未记录/缺失/未见”前，必须核对该文书全部字段与全部列，不得只看备注列就判定缺失：①逐列核对表格中独立的剂量、滴数/滴速、血压、胎位、检查者/签名、备注等列（例如“遵医嘱静滴缩宫素”所在行的剂量列、滴数列已有数值时，不得判为“未记录剂量、滴速”）；②核对页首/页眉与其他字段（出生时间、性别、病案号、清宫术过程与效果、镇痛效果等常记录在开头或备注中）；③核对前后相邻时间行的复查与转归（处理后下一行已记录胎心恢复、NST 反应型或效果评价时，不得判为“无复查/无处理闭环”；异常所在行或相邻行已记录吸氧、停滴/调速缩宫素、改变体位、汇报医师等任一措施时即视为已处理，不得因“仅吸氧”“未停滴”判“处理措施不完整”；确需提示时只指出具体哪次异常后缺少处理或评价）；④分娩记录已写“分娩镇痛：椎管内麻醉”时不得称“未记录给药/镇痛方式”（只可指出具体药物、疼痛评分或效果评价缺失）；备注已记述清宫术过程与清出组织量、产后观察记录已列阴道出血量时，不得称“清宫/出血量缺失”；
{checkbox_rule}⑥所有文书类型的手写签名是图片，不在文字层：不得报告“签名空白/记录者签名缺失/需人工核对签名”；
⑦以该文书实际印有的栏目为准：表单没有对应栏目的项目，即使知识条款中列出，也不得以“未记录/缺失”报告（如出生记录没有脐带胎盘栏）；反之，表单**印有**的常规栏目整列空白或全程填“/”应当报告，同一列合并为一条（第三节“本院判定口径”写明不报告的除外）；但只在特定情况下才填的专用栏（瞳孔、神志、血氧、Apgar 10 分钟，以及没有出量时的出量颜色/性状）为空不算缺失；产程记录印有的血压、胎位列本院通常不填，整列空白不报告；
⑧未实施的项目不得要求其后续记录：写明“分娩镇痛：无”或全文没有实施镇痛时，不得报告缺少镇痛疼痛评分或复评；
⑨只有全文所有相关位置均无该信息时才可报告缺失，并在 reason 中写明已核对的列/位置；
{thorough_no}. evidence 必须逐字引用摘要包或原文中包含关键数值/字段的片段（表格行请带列名或整行关键字段及具体值），不得改写或编造，不得带文书标签/页码前缀，不得仅引用表头行；evidence 无法在原文核实的条目不要输出；
{dedupe_no}. 同一问题只输出一条：同一缺失项、同一异常事件或同一句话的不同表述必须合并（例如“无疼痛评分”与“缺复评记录”合并为一条），保留信息最全的表述，禁止换一种说法重复列出；
{freq_no}. 报告“记录频次不足/间隔不连续/长时间空档”前，必须逐日逐时段核对原文中的记录时间点，并在 reason 中写明缺失的具体日期或时段；不同指标、记录行、时段或责任人不得合并；未逐条核实不得凭印象报告（例如原文每日实际记录多次体温时，不得称“仅1-2次/日”）；
{delivery_no}. 核对产程时限时按 24 小时制仔细计算：若第一、第二、第三产程时长之和等于总产程，且各产程时长与宫缩规律、宫口开全、胎儿娩出、胎盘娩出时间点相符，不得报告“产程时限不自洽”；破膜晚于宫口开全属于常见正常过程，不得判为时间颠倒或矛盾；核对出血量/出入量等合计时须逐项相加（“未测量”项不参与求和），相加结果与合计一致时不得报告“合计与逐次之和不符”；
{cross_rule}{strategy_no}. 审核策略：先看本地确定性统计指标、异常数值、关键事件，定位可疑点后再按需查阅相关文书/表格行；**不要逐行复述表格，不要对所有正常记录逐条枚举或两两交叉核对，思考过程从简**，直接输出最终 JSON，不要因数量省略已核实问题；对“记录不详细/未量化/未说明原因”等弱提示，同一事项合并为一条；对确已记录或属于正常临床过程的不予报告（正常过程白名单：临产/破膜/规律宫缩早于入院登记属于常见就诊过程，不得判为时间倒置；同一记录行合并书写产后结局概要，或记录行末患者已分娩，不得判为时间矛盾或要求后续复查；患者转床换床、短时多次调泵属于正常时序推进，不得仅凭此判矛盾）；不得把 PDF 解析/排版产生的空格或断行当作术语/书写问题（例如“高血 压”），仅报告原文中确实存在的错别字、不规范缩写或语句残缺；只报告本类文书按规范应记录的事项，不得要求本文书记录其他文书专属内容（如分娩记录不要求 Apgar 评分——Apgar 在出生记录中；催产引产记录不要求记录分娩时间/方式）；生命体征每 4 小时记录频次仅适用于危重/病重患者，非危重患者不得套用病重频次标准；入院表头/首页诊断中的孕周为入院时点，病程记录中的孕周为动态值，比较前先加上两次记录相隔的天数（入院孕周＋相隔天数≈后来的孕周，相差≤1周即为一致，例如入院孕30周、32天后记录34+4周属正常），换算后仍相差≥2周、或后来的孕周反而更小时才提示；确定临产时间以安全核查表“确定临产”阶段为准，不要用分娩记录的“宫缩规律时间”反推；产程记录异常事件处理后下一行已记录 NST 反应型、胎心恢复或效果好转时，不得判为无复查/无处理闭环（例如 22:15 NST 反应欠佳→22:24 静推二联→22:40 NST 反应型属于已闭环）；催产/待产/产程记录中异常胎心后，只要后续任一时间行再次记录了胎心（含恢复正常的数值）即视为已复查，不得判“无复查”；末次异常胎心距分娩<10分钟时，也不判“无复查”；{tw_rule}{multi_fetal_rule}
{confirmed_no}. findings 只允许输出经核实**确实成立**的问题；如果核实后不成立、予以撤回或无需修改，必须直接从 findings 数组中删除，严禁输出“此条不成立/予以撤回/无需修改”这类对象；
{no_finding_no}. 没有发现问题时输出 {{"findings":[]}}。"""
    return system, prompt


def _real_page_text(text: str) -> str:
    """剔除旧版本解析器合成的“本页全空列”提示行，证据核验只针对真实原文。"""
    lines = [ln for ln in str(text or "").splitlines() if not ln.strip().startswith("本页全空列")]
    return "\n".join(lines)


def _page_matches_segment(segment: str, text: str, docs: list[dict[str, Any]]) -> bool:
    """连续引文和多列词覆盖都必须在一条原文记录内成立，不能跨行拼接。"""
    candidates = _segment_text_candidates(segment, docs)
    if not candidates:
        return False
    raw = _EVID_ELLIPSIS_RE.sub("", _EVID_LABEL_PREFIX_RE.sub("", _strip_evidence_prefixes(segment, docs))).strip()
    for line in _real_page_text(text).splitlines():
        row = normalize_quote(line)
        if any(contains_quote(row, q) for q in candidates) or _tokens_covered(raw, row):
            return True
    return False


def _allowed_tags_for_doc(document_id: Any, doc_list: list[dict[str, Any]]) -> set[str] | None:
    """返回指定文书允许匹配的时间线 TAG；同类型多份文书时仅限带 #id 的精确标签，防止跨文书串页。"""
    if document_id is None:
        return None
    doc_obj = next((d for d in doc_list if d.get("id") == document_id), None)
    if doc_obj is None:
        return None
    code = str(doc_obj.get("doc_type") or "").upper()
    if not code:
        return None
    same_type_count = sum(1 for d in doc_list if str(d.get("doc_type") or "").upper() == code)
    if same_type_count > 1:
        return {f"{code}#{document_id}"}
    return {code, f"{code}#{document_id}"}


def _verify_evidence(
    evidence: str,
    document_id: Any,
    page: int | None,
    masked_pages: dict[tuple[Any, int], str],
    masked_digest_norm: str,
    docs: list[dict[str, Any]] | None = None,
    masked_digest: str = "",
) -> bool:
    """逐段独立核验，不能用去掉换行的整份摘要或空候选证明引用成立。"""
    if "本页全空列" in str(evidence or ""):
        return False
    doc_list = docs or []
    segments = _split_evidence_segments(evidence, known_tags=set(_doc_tag_map(doc_list)))
    for tag, seg_page, segment in segments:
        targets = _doc_ids_for_tag(tag, doc_list) if tag else []
        if tag and (not targets or (document_id is not None and document_id not in targets)):
            return False
        # 证据前缀里的页码可能写错：优先核对标注页，未命中再在同范围其余页查找（与 _locate_evidence_page 的页码纠偏一致）
        candidates = [
            (pno, text) for (did, pno), text in masked_pages.items()
            if (document_id is None or did == document_id) and (not tag or did in targets)
        ]
        if seg_page is not None:
            candidates.sort(key=lambda item: item[0] != seg_page)
        if any(_page_matches_segment(segment, text, doc_list) for _pno, text in candidates):
            continue
        # 摘要包中的统一时间线（“[时间 | TAG P页] 列名=值 | …”）和关键事件切片（“[TAG P页] …”）：
        # 模型按提示词要求不写 [TAG] 前缀时，同样允许在限定文书范围内的单条摘要行中核验。
        if tag:
            allowed_tags: set[str] | None = {tag}
        else:
            allowed_tags = _allowed_tags_for_doc(document_id, doc_list)
        digest_pages = [seg_page, None] if seg_page is not None else [None]
        if any(
            _digest_tagged_line_hit(q, allowed_tags, masked_digest, digest_page)
            for digest_page in digest_pages
            for q in _segment_text_candidates(segment, doc_list)
        ):
            continue
        return False
    return bool(segments)


def _locate_evidence_page(
    masked_pages: dict[tuple[Any, int], str],
    document_id: Any,
    preferred_page: int | None,
    q: str,
    docs: list[dict[str, Any]] | None = None,
    masked_digest: str = "",
) -> int | None:
    """证据在指定页未命中时，按同文书实际命中页自动修正页码；多段证据以第一段定位。"""
    doc_list = docs or []
    segments = _split_evidence_segments(q, known_tags=set(_doc_tag_map(doc_list)))
    if not segments:
        return preferred_page
    tag, seg_page, segment = segments[0]
    pages = [pno for did, pno in masked_pages if did == document_id]
    pages.sort(key=lambda n: (n != (seg_page or preferred_page), n))
    for pno in pages:
        if _page_matches_segment(segment, masked_pages[document_id, pno], doc_list):
            return pno
    if masked_digest:
        allowed_tags = {tag} if tag else _allowed_tags_for_doc(document_id, doc_list)
        for cand in _segment_text_candidates(segment, doc_list):
            hit_pages = [p for _t, p in _digest_line_sources(cand, masked_digest, allowed_tags=allowed_tags) if p is not None]
            if hit_pages:
                if seg_page in hit_pages:
                    return seg_page
                if preferred_page in hit_pages:
                    return preferred_page
                return hit_pages[0]
    return preferred_page


def _doc_title_variants(doc: dict[str, Any]) -> list[str]:
    """文书的真实标题与提示词中给模型看的脱敏标题（model 只回显脱敏标题时也要能匹配/去前缀）。"""
    out: list[str] = []
    for key in ("title", "masked_title"):
        value = str(doc.get(key) or "").strip()
        if value and value not in out:
            out.append(value)
    return out


def _related_evidence_docs(
    docs: list[dict[str, Any]],
    masked_pages: dict[tuple[Any, int], str],
    q: str,
    text_hint: str,
    matched_doc: dict[str, Any] | None,
    preferred_page: int | None = None,
    masked_digest: str = "",
) -> list[dict[str, Any]]:
    """逐段查实际证据页；标题只表示依赖，不用第 1 页占位抢走后续段的定位。

    同一段证据命中同一文书多页（如每页重复的页眉）时只记一条：优先证据段自带的页码，
    其次模型标注的页码，再其次最先命中的页；不同证据段命中同一文书的不同页时必须全部保留，
    否则后续签名核对和整改 PDF 位置会漏掉其中一页。
    """
    hinted = [d for d in docs if any(title in text_hint for title in _doc_title_variants(d))]
    related: dict[tuple[Any, Any], dict[str, Any]] = {}
    explicit_pages: set[tuple[Any, int]] = set()
    dependencies: dict[Any, dict[str, Any]] = {}
    for tag, seg_page, segment in _split_evidence_segments(q, known_tags=set(_doc_tag_map(docs))):
        ids = _doc_ids_for_tag(tag, docs) if tag else []
        targets = [d for d in docs if d["id"] in ids] if tag else docs
        hits: list[tuple[dict[str, Any], int]] = []
        for d in targets:
            did = d["id"]
            pages = sorted(pno for (key, pno), text in masked_pages.items() if key == did and _page_matches_segment(segment, text, docs))
            if not pages:
                continue
            if seg_page in pages:
                pages = [seg_page]
            elif preferred_page is not None and preferred_page in pages:
                pages = [int(preferred_page)]
            else:
                pages = [pages[0]]
            hits.extend((d, pno) for pno in pages)
        if not hits and masked_digest:
            # 模型按提示词省略 [TAG] 并引用时间线“列名=值”行时，从摘要时间线/切片前缀反查对应文书与页码
            target_ids = {d["id"] for d in targets}
            for cand in _segment_text_candidates(segment, docs):
                for d_tag, d_page in _digest_line_sources(cand, masked_digest, allowed_tags={tag} if tag else None):
                    for did in _doc_ids_for_tag(d_tag, docs):
                        if did not in target_ids:
                            continue
                        doc_obj = next((d for d in targets if d["id"] == did), None)
                        if doc_obj is not None and d_page is not None:
                            hits.append((doc_obj, d_page))
                if hits:
                    break
        if not tag and hinted and any(d in hinted for d, _ in hits):
            hits = [(d, pno) for d, pno in hits if d in hinted]
        for doc, pno in hits:
            did = doc["id"]
            key = (did, pno)
            explicit = seg_page is not None and pno == seg_page
            if key not in related:
                related[key] = {"document_id": did, "title": doc.get("title") or "", "page": pno}
                if explicit:
                    explicit_pages.add(key)
            elif explicit and key not in explicit_pages:
                related[key]["page"] = pno
                explicit_pages.add(key)
        # 同类型多份文书时，已通过证据区分来源，不能把其他同类型文书也列成依赖。
        if not tag or not hits:
            for d in (targets if tag else hinted):
                dependencies[d["id"]] = d
    if not related and not dependencies and matched_doc:
        dependencies[matched_doc["id"]] = matched_doc
    related_doc_ids = {key[0] for key in related}
    for did, doc in dependencies.items():
        if did not in related_doc_ids:
            related[(did, None)] = {"document_id": did, "title": doc.get("title") or "", "page": None}
    return list(related.values())


_CODE_TAG_RE = re.compile(r"[\[【(（]\s*([A-Za-z]{2,5})\s*[\]】)）]")
_HASH_ID_RE = re.compile(r"#(\d+)")
_MISSING_CLAIM_RE = re.compile(r"空白|缺失|未记录|漏记|未填|未签名|未勾选|空缺|无签名|无记录")
_DATE_CITATION_PREFIX_RE = re.compile(r"^\s*\[\s*\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}[^\]]*\]\s*")


def _missing_claim_evidence_text(evidence: str, docs: list[dict[str, Any]] | None = None) -> str:
    """缺失类校验只看证据正文，不把 [TAG P1] 页码或日期引用前缀里的数字当作引文数据。"""
    pieces: list[str] = []
    segments = _split_evidence_segments(evidence, known_tags=set(_doc_tag_map(docs or [])))
    for _tag, _page, segment in segments or [("", None, str(evidence or ""))]:
        cleaned = _DATE_CITATION_PREFIX_RE.sub("", str(segment or ""))
        cleaned = _strip_evidence_prefixes(cleaned, docs or [])
        cleaned = _EVID_LABEL_PREFIX_RE.sub("", cleaned).strip()
        if cleaned:
            pieces.append(cleaned)
    return " ".join(pieces)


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
        code = str(d.get("doc_type") or "").upper()
        score = 0.0
        if clean_title:
            # 标题与脱敏标题都参与比对：模型只看得到脱敏标题，回显时可能不带方括号代码标签
            for dt in _doc_title_variants(d):
                dt_low = dt.lower()
                if dt_low == clean_low:
                    score = max(score, 120.0)
                elif dt in clean_title:
                    score = max(score, 70.0 + len(dt))
                elif clean_low in dt_low:
                    score = max(score, 50.0 + len(clean_title))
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
    score_by_idx = {idx: score for score, idx, _d in ranked}
    if len(candidates) <= 1:
        return candidates[0] if candidates else None

    def evidence_pages_for(doc: dict[str, Any], segments: list[tuple[str, int | None, str]]) -> list[int]:
        did = doc.get("id")
        pages_out: list[int] = []
        for tag, seg_page, segment in segments:
            if tag:
                ids = _doc_ids_for_tag(tag, docs)
                if not ids or did not in ids:
                    return []
            hits = sorted(pno for (k, pno), text in masked_pages.items() if k == did and _page_matches_segment(segment, text, docs))
            if not hits:
                return []
            pages_out.append(seg_page if seg_page in hits else hits[0])
        return pages_out

    # 同一标题/多个候选时用证据实际出现的文书消歧，避免同名文书永远落到第一份。
    q = _strip_punct_ws(evidence)
    if len(q) >= 4 and masked_pages and str(evidence or "").strip():
        segments = _split_evidence_segments(evidence, known_tags=set(_doc_tag_map(docs)) | {f"{str(d.get('doc_type') or '').upper()}#{d.get('id')}" for d in docs if d.get("doc_type") and d.get("id") is not None})
        if not segments:
            segments = [("", None, str(evidence or ""))]
        matched = [d for d in candidates if evidence_pages_for(d, segments)]
        if len(matched) == 1:
            return matched[0]
        if len(matched) > 1:
            matched_scores = sorted((score_by_idx.get(idx, 0.0) for idx, d in enumerate(docs) if d in matched), reverse=True)
            top_matched = [d for d in matched if score_by_idx.get(docs.index(d), 0.0) == matched_scores[0]]
            if len(top_matched) == 1 and matched_scores[0] > matched_scores[1]:
                return top_matched[0]
            return None  # 多个同名候选都命中证据，无法确定归属：待人工核对，不默认第一份
        # 判不出唯一命中时，只有标题匹配度明显更高才落到该候选；同名同分则明确待核
        top_score = ranked[0][0]
        same_top = [d for score, _idx, d in ranked if abs(score - top_score) <= 1e-9]
        if len(same_top) == 1:
            return same_top[0]
        return None
    return candidates[0] if candidates else None


_RETRACT_TEXT_RE = re.compile(
    r"(?:此条|本条|该条|这(?:一)?条|该问题|本问题|上述问题|该项|该发现|此发现)"
    r"(?:问题|发现|提示|判断|结论|质疑|审核意见)?[，,、：:\s]*(?:经(?:复核|核实|核对)[，,\s]*)?"
    r"(?:不成立|予以撤回|予以撤销|已撤回|建议撤回|作废|撤回|撤销|无需修改)"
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


_SIGNATURE_TEXT_RE = re.compile(r"签名|签字")
_TEXT_LAYER_RE = re.compile(r"文字层|文本层|核对原图|人工核对.{0,6}(?:原图|签名)|手写签名")


def _is_unreadable_signature_finding(title: str, reason: str) -> bool:
    """签名是图片，模型只能说“文字层看不到、请核对原图”。这类条目没有信息量，历史上全部被忽略。"""
    return bool(_SIGNATURE_TEXT_RE.search(title) and _TEXT_LAYER_RE.search(f"{title} {reason}"))


_BP_ANOMALY_TEXT_RE = re.compile(r"脉压|舒张压|收缩压|血压")
_FETAL_HEART_TEXT_RE = re.compile(r"胎心|胎心率|FHR", re.IGNORECASE)
_INPATIENT_LABEL_RE = re.compile(r"病案号|住院号")
_MISMATCH_TEXT_RE = re.compile(r"不一致|不相同|不同|矛盾|不符|不相符|对不上|差异|错误|异常|误录|填错")
_INPATIENT_VALUE_RE = re.compile(r"(?:病案号|住院号)\s*(?:为|是)?\s*[:：|｜]?\s*([A-Za-z0-9][A-Za-z0-9_\-]{2,29})")
_PAIR_VALUE_RE = re.compile(r"(?<!\d)(\d{2,3})\s*[/／]\s*(\d{2,3})(?!\d)")


def _finding_pair_values(text: str) -> set[str]:
    out: set[str] = set()
    for a, b in _PAIR_VALUE_RE.findall(str(text or "")):
        out.add(f"{int(a)}/{int(b)}")
    return out


def _is_multi_fetal_false_positive(finding: dict[str, Any], multi_fetal: dict[str, Any] | None) -> bool:
    """双胎/多胎场景下的程序化误报拦截：

    1) 胎心列双值记录（如 142/153）被当成血压/脉压差异常；
    2) 同一主号下多份出生记录仅副号（_1/_2 或 -1/-2）不同，被当成病案号不一致。
    """
    ctx = multi_fetal or {}
    if not ctx:
        return False
    title = str(finding.get("title") or "")
    reason = str(finding.get("reason") or "")
    evidence = str(finding.get("evidence") or "")
    suggestion = str(finding.get("suggestion") or "")
    text = f"{title} {reason}"
    combined = f"{text} {evidence} {suggestion}"
    # 1) 胎心双值被误判为血压/脉压异常
    fhr_values = {str(v).strip() for v in (ctx.get("twin_fetal_heart_values") or []) if str(v or "").strip()}
    reversed_values = {
        "/".join(reversed(v.split("/"))) for v in fhr_values if "/" in v
    }
    fhr_values |= reversed_values
    if fhr_values and _BP_ANOMALY_TEXT_RE.search(text):
        bp_pairs = {str(v).strip() for v in (ctx.get("bp_pair_values") or []) if str(v or "").strip()}
        # 只看标题/原因真正质疑的数值对，避免引用了含双胎胎心和真实血压的同一时间线行
        # （如“胎心=138/150 | 血压=110/98”）时误杀真正的血压脉压差异常问题。
        text_pairs = _finding_pair_values(text)
        if text_pairs:
            if (text_pairs & fhr_values) - bp_pairs:
                return True
        else:
            ev_pairs = _finding_pair_values(evidence)
            if _FETAL_HEART_TEXT_RE.search(text) and (ev_pairs & fhr_values):
                return True
            if ev_pairs and ev_pairs <= fhr_values and not (ev_pairs & bp_pairs):
                return True
    # 2) 出生记录病案号副号不同被误判为病案号不一致
    birth_numbers = {str(n).strip() for n in (ctx.get("birth_record_numbers") or []) if str(n or "").strip()}
    birth_bases = {str(b).strip() for b in (ctx.get("birth_record_bases") or []) if str(b or "").strip()}
    if birth_numbers and birth_bases and _INPATIENT_LABEL_RE.search(combined) and _MISMATCH_TEXT_RE.search(text):
        labelled = [m for m in _INPATIENT_VALUE_RE.findall(combined) if m]
        labelled_bases = {_main_inpatient_no(m) for m in labelled}
        if labelled_bases and not (labelled_bases - birth_bases):
            return True
        if not labelled_bases and any(n in combined for n in birth_numbers):
            if "出生记录" in combined or "副号" in combined or "XSE" in combined.upper():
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


_EVID_PREFIX_RE = re.compile(r"^\s*[\[【]\s*([A-Za-z]{2,5}(?:#\d+)?)\s*(?:P\s*(\d+))?\s*[\]】]\s*")
# 无括号的“BZ P22：…”“DC：…”写法；仅当标签命中已知文书类型/标题时才当作前缀，避免把 NST/GPAL 等正文误当标签
_BARE_EVID_PREFIX_RE = re.compile(r"^\s*([A-Za-z]{2,5}(?:#\d+)?)\s*(?:P\s*(\d+))?\s*[:：]\s*")
_TRAILING_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]\s*$")
# 模型给表格列名/表头加的说明性前缀，核验时去掉；末尾省略号同理
_EVID_LABEL_PREFIX_RE = re.compile(r"^\s*(?:表格列名|表头字段|表格列|表列|表头|列名|表格栏目|字段)\s*[:：]\s*")
_EVID_ELLIPSIS_RE = re.compile(r"(?:……|\.\.\.|…)\s*$")
# 标题之后的页码标记：“危重单 P22：…”“P5：…”；以及“同页08:00 …”“本页 …”
_EVID_PAGE_PREFIX_RE = re.compile(r"^\s*(?:P\s*\d+|第\s*\d+\s*页)\s*[:：]?\s*")
_EVID_SAME_PAGE_RE = re.compile(r"^\s*(?:同页|本页)\s*[:：]?\s*")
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
        hash_id = f"{code}#{doc_id}"
        titles = {t.upper() for t in _doc_title_variants(d)}
        if raw in (code, hash_id) or raw in titles:
            ids.append(doc_id)
    return ids


_NEGATION_TAIL_RE = re.compile(r"(?:没有|否认|未见|未行|未用|未予|未作|无|未|不|否)$")


def _preceded_by_negation(text: str, pos: int) -> bool:
    if pos <= 0:
        return False
    return bool(_NEGATION_TAIL_RE.search(text[max(0, pos - 4):pos]))


def _find_quote_occurrence(text: str, quote: str, start: int) -> int:
    """在 text 中从 start 起查找满足数字边界的完整 quote 出现位置；找不到返回 -1。"""
    if not quote:
        return -1
    pos = text.find(quote, start)
    while pos >= 0:
        end = pos + len(quote)
        if not (
            (quote[0].isdigit() and pos and (text[pos - 1].isdigit() or text[pos - 1] == "·"))
            or (quote[-1].isdigit() and end < len(text) and (text[end].isdigit() or text[end] == "·"))
        ):
            return pos
        pos = text.find(quote, pos + 1)
    return -1


def _tokens_covered(candidate: str, page_norm: str) -> bool:
    """表格行证据常被模型合并多列书写（“17:00 安宝8d/分静滴顺利”），整句不连续但每个词都在同一行。

    作为整句匹配失败后的兜底：按空白/分隔符切词，要求所有词在同一条记录中按原文顺序出现，
    且否定词边界一致，禁止字段数值对调或把“无胸痛，未吸氧”当作“胸痛 吸氧”。
    """
    candidate_norm = normalize_quote(str(candidate or ""))
    tokens = [normalize_quote(t) for t in _EVID_TOKEN_SPLIT_RE.split(str(candidate or "")) if normalize_quote(t)]
    if len(tokens) < 2 or not any(len(t) >= 2 for t in tokens) or not candidate_norm:
        return False
    page_cursor = 0
    cand_cursor = 0
    for token in tokens:
        page_pos = _find_quote_occurrence(page_norm, token, page_cursor)
        cand_pos = _find_quote_occurrence(candidate_norm, token, cand_cursor)
        if page_pos < 0 or cand_pos < 0:
            return False
        if _preceded_by_negation(page_norm, page_pos) != _preceded_by_negation(candidate_norm, cand_pos):
            return False
        page_cursor = page_pos + len(token)
        cand_cursor = cand_pos + len(token)
    return True


_DIGEST_LINE_HEADER_RE = re.compile(
    r"^\s*(?:\[\s*(?:([^\]|｜]+?)[|｜]\s*)?([A-Za-z]{2,6}(?:#\d+)?)(?:\s+P\s*(\d+))?\s*\]"
    r"|【\s*(?:([^】|｜]+?)[|｜]\s*)?([A-Za-z]{2,6}(?:#\d+)?)(?:\s+P\s*(\d+))?\s*】)"
)


def _digest_line_sources(
    candidate: str,
    masked_digest: str,
    allowed_tags: set[str] | None = None,
    page: int | None = None,
) -> list[tuple[str, int | None]]:
    """在摘要包的时间线（[时间 | TAG P页]）或关键事件切片（[TAG P页]）单行中查找命中的 (TAG, 页码)。"""
    if not masked_digest:
        return []

    def _norm(value: str) -> str:
        # 时间线行含“列名=值 | …”等分隔符，比对时两侧都去掉全部标点与等号
        return normalize_quote(str(value or "")).replace("=", "")

    target = _norm(candidate)
    if not target:
        return []
    allowed_upper = {str(t).strip().upper() for t in allowed_tags if str(t or "").strip()} if allowed_tags is not None else None
    out: list[tuple[str, int | None]] = []
    for line in str(masked_digest).splitlines():
        m = _DIGEST_LINE_HEADER_RE.match(line)
        if not m:
            continue
        ts_part = (m.group(1) or m.group(4) or "").strip()
        raw_tag = m.group(2) or m.group(5) or ""
        raw_page = m.group(3) or m.group(6)
        line_tag = raw_tag.upper()
        line_page = int(raw_page) if raw_page else None
        if allowed_upper is not None:
            base_tag = line_tag.split("#", 1)[0]
            if line_tag not in allowed_upper and base_tag not in allowed_upper:
                continue
        if page is not None and line_page != page:
            continue
        body = line[m.end():]
        # 同时支持不含时间戳的正文引用（“胎心=140 | 宫缩=规律”）与含时间戳的自然引用（“【D0】 08:00 胎心=140 | 宫缩=规律”）
        if contains_quote(_norm(body), target) or (ts_part and contains_quote(_norm(f"{ts_part} {body}"), target)):
            out.append((line_tag, line_page))
    return out


def _digest_tagged_line_hit(
    candidate: str,
    tag: str | set[str] | None,
    masked_digest: str,
    page: int | None = None,
) -> bool:
    """跨文书时间线行（“[时间 | BZ P22] 列名=值 | …”或“[BZ P22] …”）单行命中视为有原文依据。"""
    if not masked_digest:
        return False
    allowed: set[str] | None
    if isinstance(tag, str):
        allowed = {tag} if tag else None
    else:
        allowed = tag
    return bool(_digest_line_sources(candidate, masked_digest, allowed_tags=allowed, page=page))


def _strip_evidence_prefixes(segment: str, docs: list[dict[str, Any]]) -> str:
    """去掉证据段开头的文书标题与页码标记（“危重单 P22：…”“同页08:00 …”“P5：…”），保留原始分隔符。"""
    text = str(segment or "").strip()
    changed = True
    while changed:
        changed = False
        for d in docs or []:
            for title in _doc_title_variants(d):
                if title and text.startswith(title):
                    rest = text[len(title):].lstrip("：:—- ")
                    if rest and rest != text:
                        text = rest
                        changed = True
                        break
            if changed:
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
            if not match or not re.search(r"全单|全表|全页|仅此|未见|仅有|仅有此|此处|共\d+条|注[:：]", match.group(0)):
                break
            current = current[: match.start()].strip()
            if current:
                variants.append(current)
    out: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        q = normalize_quote(variant)
        if len(q) >= 4 and q not in seen:
            seen.add(q)
            out.append(q)
    return out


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
        for title in _doc_title_variants(doc):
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
    multi_fetal: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    data = _json_from_answer(answer)
    raw = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError("模型返回格式不正确：缺少 findings 数组")
    # 提示词中给模型的是脱敏标题；解析时保留“真实标题 + 脱敏标题”两份，保证模型回显脱敏标题也能归属和去前缀
    work_docs: list[dict[str, Any]] = []
    for d in docs or []:
        title_value = str(d.get("title") or "")
        masked_title = str(session.mask(title_value)) if session is not None else title_value
        work_docs.append({**d, "masked_title": masked_title} if masked_title and masked_title != title_value else d)
    work_scope: dict[str, Any] | None = None
    if scope_doc is not None:
        work_scope = next((d for d in work_docs if d.get("id") == scope_doc.get("id")), None)
        if work_scope is None:
            title_value = str(scope_doc.get("title") or "")
            masked_title = str(session.mask(title_value)) if session is not None else title_value
            work_scope = {**scope_doc, "masked_title": masked_title}
    parsed: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("模型返回了无效问题条目，请重新审核")
        for key in ("title", "issue", "evidence", "quote", "reason", "description"):
            if item.get(key) is not None and not isinstance(item[key], str):
                raise ValueError(f"模型返回的问题字段 {key} 不是文本，本次不清理旧问题")
        title = str(item.get("title") or item.get("issue") or "").strip()
        reason = str(item.get("reason") or item.get("description") or "").strip()
        evidence = str(item.get("evidence") or item.get("quote") or "").strip()
        if not title or not (reason or evidence):
            raise ValueError("模型返回的问题缺少标题、证据或原因，本次不清理旧问题")
        severity = _normalize_severity(item.get("severity"))
        category = _normalize_category(item.get("category"))
        doc_title_raw = str(item.get("document_title") or item.get("document") or "").strip()
        doc_title = session.restore(doc_title_raw) if doc_title_raw else ""
        page: int | None = None
        try:
            if item.get("page") not in (None, ""):
                page = int(item.get("page"))
        except (TypeError, ValueError):
            page = None
        doc = _match_document(doc_title, work_docs, evidence=evidence, page=page, masked_pages=masked_pages)
        if doc is None and doc_title != doc_title_raw:
            # 真实标题与脱敏标题都匹配不到时再退回模型原始输出（如模型把脱敏标题写得不完整）
            doc = _match_document(doc_title_raw, work_docs, evidence=evidence, page=page, masked_pages=masked_pages)
        if doc is None and work_scope is not None:
            # 单文书聚焦审核时所有问题都归属被审核的那份文书
            doc = work_scope
        if work_scope is not None and category == "跨文书矛盾":
            category = "其他"  # 仍归本次文书，不让前端将其隐藏到跨文书筛选中
        is_cross = category == "跨文书矛盾"
        related_docs: list[dict[str, Any]] = []
        if doc is not None:
            if page is not None and not (1 <= page <= int(doc.get("page_count") or 1)):
                page = 1
            if page is None:
                page = 1
        q = _strip_punct_ws(evidence)
        if is_cross:
            text_hint = f"{doc_title} {session.restore(evidence)} {session.restore(reason)}"
            related_docs = _related_evidence_docs(
                work_docs,
                masked_pages,
                evidence,
                text_hint,
                doc,
                preferred_page=page,
                masked_digest=masked_digest,
            )
            # 跨文书矛盾统一不挂单一 document_id，前端按跨文书筛选/定位/删除依赖处理
            doc = None
            page = None
        elif doc is not None and q:
            page = _locate_evidence_page(masked_pages, doc.get("id"), page, evidence, work_docs, masked_digest=masked_digest)
        verified = _verify_evidence(evidence, doc.get("id") if doc else None, page, masked_pages, "", docs=work_docs, masked_digest=masked_digest)
        if doc is None and not is_cross and work_scope is None and doc_title and doc_title not in ("跨文书",):
            # 同名多份文书无法消歧或证据无法归属：不能凭“证据在某页出现过”标为已匹配，明确待人工核对。
            verified = False
        suggestion = str(item.get("suggestion") or "").strip()
        rule_ref = str(item.get("rule_ref") or item.get("kb_ref") or item.get("skill_ref") or "").strip()
        title = session.restore_prose(title)  # 漏写括号的 D24 也还原；维生素D3 等药名不受影响
        evidence = session.restore(evidence)
        reason = session.restore_prose(reason)
        suggestion = session.restore_prose(suggestion)
        rule_ref = _filter_rule_ref(session.restore(rule_ref), valid_rule_refs)
        if _is_retracted_finding(title, reason, suggestion):
            # 模型已核实“此条不成立/予以撤回/无需修改”，不能仍写入问题清单
            continue
        if _is_unreadable_signature_finding(title, reason):
            continue
        if _is_multi_fetal_false_positive(
            {"title": title, "reason": reason, "evidence": evidence, "suggestion": suggestion},
            multi_fetal,
        ):
            # 双胎/多胎程序判定已确认属于正常编号/双值胎心记录，不写入问题清单
            continue
        missing_text = _missing_claim_evidence_text(evidence, work_docs)
        if (
            verified
            and _MISSING_CLAIM_RE.search(f"{title} {reason}")
            and not re.search(r"\d", missing_text)
            and len(_strip_punct_ws(missing_text)) <= 14
        ):
            # “缺失/空白/未签名”类结论不能靠签名栏标签本身的子串匹配证明成立。
            # 只看去掉标签/页码/日期前缀后的证据正文，且必须用还原后的证据长度判断：
            # 脱敏占位符（如【患者1姓名】）会人为拉长原文。
            verified = False
        parsed.append(
            {
                "severity": severity,
                "category": category,
                "title": title[:120],
                "document_id": doc["id"] if doc else None,
                "document_title": doc["title"] if doc else (doc_title or "跨文书"),
                "page": page,
                "evidence": evidence,
                "reason": reason,
                "suggestion": suggestion,
                "rule_ref": rule_ref,
                "evidence_verified": bool(verified),
                "related_docs": related_docs,
                # 模型与历史人工结论的显式对账编号；是否采信由 store.merge_findings 校验（范围、状态、客观冲突）
                "matched_finding_id": coerce_finding_id(item.get("matched_finding_id")),
            }
        )

    # 同次响应只删除“逐项完全相同”的重复条目（类别、文书、页码、标题、证据、原因全部一致，仅无损格式归一）。
    # 模型既然输出了原因不同的两条，就默认是两个独立问题，代码不替模型做“语义合并”，不再用词表/相似度猜测。
    findings: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for finding in parsed:
        key = (
            finding["category"], finding["document_id"], finding["page"],
            tuple((d["document_id"], d.get("page")) for d in finding["related_docs"]),
            finding_text_key(finding["title"]), finding_text_key(finding["evidence"]), finding_text_key(finding["reason"]),
        )
        kept = seen.get(key)
        if kept is None:
            seen[key] = finding
            findings.append(finding)
        elif kept.get("matched_finding_id") is None and finding.get("matched_finding_id") is not None:
            kept["matched_finding_id"] = finding["matched_finding_id"]
    severity_rank = {"高": 0, "中": 1, "低": 2}
    findings.sort(key=lambda f: severity_rank.get(f["severity"], 3))
    return findings


def _purge_retracted_findings(store: V8Store, case_id: int, document_id: int | None = None) -> int:
    """清理范围限定在本次审核范围（全量审核为整个病例，单文书聚焦仅该文书）。"""
    removed = 0
    for f in store.list_findings(case_id):
        if f.get("status") != "pending":
            continue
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
                        texts[idx - 1] = pdf.lines_from_chars(pdf.page_chars(page_obj), _display_box(page_obj))
                    except Exception:  # noqa: BLE001
                        continue
        md_texts, table_count = pdf.pages_to_markdown(source, texts)
        updated: list[tuple[int, str]] = []
        new_blocks: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            page_no = int(row["page_index"])
            if str(row.get("pipeline") or "") != "text_pdf":
                updated.append((page_no, str(row.get("text") or "")))
                continue
            md = md_texts[page_no - 1] if 0 < page_no <= len(md_texts) else ""
            updated.append((page_no, md if md.strip() else str(row.get("text") or "")))
            lines = texts[page_no - 1] if 0 < page_no <= len(texts) else []
            if lines:
                # 坐标文字块与页面文本同步更新，否则还原出的勾选框无法在原图上定位
                new_blocks[page_no] = [
                    {"text": ln.text, "bbox": list(ln.bbox), "index": ln.index} for ln in lines if str(ln.text or "").strip()
                ]
        if re.search(r"解析增强版v\d+", note):
            new_note = re.sub(r"解析增强版v\d+", MARKDOWN_FORMAT_MARK, note)
        elif "已生成 Markdown" in note:
            new_note = f"{note}，{MARKDOWN_FORMAT_MARK}"
        else:
            suffix = f"已生成 Markdown 表格（{table_count} 个）" if table_count else "已生成 Markdown 文本"
            new_note = f"{note}，{suffix}，{MARKDOWN_FORMAT_MARK}" if note else f"{suffix}，{MARKDOWN_FORMAT_MARK}"
        store.update_document_pages_and_note(doc_id, updated, new_note, blocks=new_blocks)
        return updated
    except Exception:  # noqa: BLE001
        return pages


KB_PROMPT_CHAR_BUDGET = 60000  # 知识条款总字数上限；内置 103 条全部启用也只有约 7000 字，正常不会触发
PRIOR_FINDINGS_PROMPT_LIMIT = 80  # 对账清单最多列出的历史人工结论条数（超出部分只能走严格相同匹配，不会被模型认领）


def _prior_findings_for_prompt(
    store: V8Store,
    case_id: int,
    session: Any,
    masked_docs: list[dict[str, Any]],
    *,
    scope_doc_id: int | None,
) -> tuple[list[dict[str, Any]], set[int]]:
    """整理范围内已确认/已忽略的历史问题，脱敏后交给模型做显式对账；返回 (提示词条目, 可被模型认领的编号集合)。"""
    labels = {"accepted": "已确认", "dismissed": "已忽略"}
    doc_titles = {int(d["id"]): str(d.get("title") or "") for d in masked_docs if d.get("id") is not None}
    rows = [
        r for r in store.list_findings(case_id)
        if str(r.get("status") or "pending") in labels
        and (scope_doc_id is None or r.get("document_id") == scope_doc_id)
    ]
    rows.sort(key=lambda r: int(r["id"]))
    rows = rows[-PRIOR_FINDINGS_PROMPT_LIMIT:]
    items: list[dict[str, Any]] = []
    for r in rows:
        doc_id = r.get("document_id")
        doc_label = f"《{doc_titles.get(int(doc_id), session.mask(str(r.get('document_title') or '')))}》" if doc_id else "跨文书"
        page_no = r.get("page_index")
        location = f"{doc_label} 第{page_no}页" if doc_id and page_no else doc_label
        items.append(
            {
                "id": int(r["id"]),
                "status_label": labels[str(r["status"])],
                "location": location,
                "category": session.mask(str(r.get("category") or "")),
                "title": session.mask(str(r.get("title") or "")),
                "evidence": session.mask(re.sub(r"\s+", " ", str(r.get("evidence") or "")))[:160],
                "reason": session.mask(re.sub(r"\s+", " ", str(r.get("reason") or "")))[:160],
            }
        )
    return items, {p["id"] for p in items}


def run_audit(paths: V8Paths, store: V8Store, client: LlmClient, case_id: int, document_id: int | None = None, cancel_event: Any = None) -> dict[str, Any]:
    """执行智能审核：全量审核整份病例，或指定 document_id 仅聚焦审核单份文书。"""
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
        if scope_doc.get("superseded_by"):
            raise ValueError("该文书已被新版替换，请审核新版文书")
        docs = [scope_doc]
    else:
        docs = all_docs
    packets: list[DocPacket] = []
    doc_codes: list[str] = []
    pages_total = 0
    effective_docs: list[dict[str, Any]] = []
    effective_scope: dict[str, Any] | None = None
    for doc in docs:
        pages = _document_pages_for_audit(paths, store, doc)
        first_text = str(pages[0][1] or "")[:600] if pages else ""
        code = str(doc.get("doc_type") or guess_doc_type(doc.get("title") or "") or guess_doc_type(first_text) or "UNK").upper()
        doc_codes.append(code)
        pages_total += max(int(doc.get("page_count") or 0), len(pages))
        # 提示词 TAG、摘要包 TAG 与解析归属必须使用同一个“本次实际生效类别”，
        # 否则未分类旧文书收到 [UNK] 标签的问题无法回绑到具体文书。
        effective = {**doc, "doc_type": code}
        effective_docs.append(effective)
        if scope_doc is not None and doc.get("id") == scope_doc.get("id"):
            effective_scope = effective
        packets.append(DocPacket(doc_code=code, title=str(doc.get("title") or code), pages=pages, doc_id=doc.get("id")))
    stored_docs_for_stamp = docs
    docs = effective_docs
    if scope_doc is not None:
        scope_doc = effective_scope or (effective_docs[0] if effective_docs else scope_doc)
    pages_included = sum(1 for packet in packets for _, text in packet.pages if str(text or "").strip())
    digest = build_case_digest(packets, admission_date=case.get("admission_date"))
    settings = client.settings
    mask_on = bool(settings.get("mask", True))
    shift_dates = bool(settings.get("shift_dates", True))
    effective_date_shifted = bool(mask_on and shift_dates)
    # 病例没有入院日期时以最早一条记录为 D0，避免出现“入院前 2 天”这类错误语境
    earliest = next((m.group(0) for m in (re.search(r"\d{4}-\d{2}-\d{2}", ln) for ln in digest.timeline_lines) if m), None)
    day_zero_is_admission = bool(re.search(r"(?:19|20)\d{2}", str(case.get("admission_date") or "")))
    session = store.case_mask_session(case, enabled=mask_on, shift_dates=effective_date_shifted, fallback_base_date=earliest)
    # 绝不静默抽页（max_table_chars=0 保证全部逐页原文完整送审）；但限制时间线与切片索引上限，避免长病例同一记录重复 2-3 遍。
    raw_digest = digest.to_prompt_text(
        max_timeline_lines=80 if scope_doc is not None else 180,
        max_snippets=25 if scope_doc is not None else 40,
        max_table_chars=0,
    )
    masked_digest = session.mask(raw_digest)
    session.check_patient_text(masked_digest)
    masked_pages: dict[tuple[int, int], str] = {}
    for doc, packet in zip(docs, packets, strict=True):
        did = int(doc["id"])
        for pno, text in packet.pages:
            masked_pages[(did, int(pno))] = session.mask(text)

    skills = _select_skills(store, doc_codes)
    # 知识库检索只在本机进行；检索词覆盖全部文书与全部事件标签，避免长病例后段风险事件丢失
    kb_query, kb_event_tags = _build_kb_query(digest, packets)
    # 已启用且适用的条款全部送审：启用即生效，不再按名额静默丢弃；检索只决定先后顺序
    kb_ranked = retrieve_kb(store, kb_query, doc_codes, kb_event_tags, top_k=max(1, len(store.knowledge.list(enabled_only=True))))
    kb_chunks: list[Any] = []
    kb_omitted: list[str] = []
    kb_chars = 0
    for chunk in kb_ranked:
        size = len(chunk.to_prompt_line())
        if kb_chunks and kb_chars + size > KB_PROMPT_CHAR_BUDGET:
            kb_omitted.append(str(chunk.chunk_id))
            continue
        kb_chunks.append(chunk)
        kb_chars += size
    if kb_omitted:
        log_warning(paths, f"知识条款总字数超过 {KB_PROMPT_CHAR_BUDGET}，case_id={case_id} 未送审：{','.join(kb_omitted)}")
    masked_case = {
        **case,
        "case_code": "【病例编号】" if mask_on else case.get("case_code"),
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
    program_findings = run_prechecks(
        docs, {packet.doc_id: packet.pages for packet in packets}, skills,
        {str(c.chunk_id) for c in kb_chunks} | {str(s["id"]) for s in skills},
    )
    prior_for_prompt, claimable_ids = _prior_findings_for_prompt(
        store, case_id, session, masked_docs, scope_doc_id=int(scope_doc["id"]) if scope_doc is not None else None
    )
    session.check_patient_text(f"姓名：{masked_case['patient_name']}\n住院号：{masked_case['inpatient_no']}")
    for doc in masked_docs:
        session.check_patient_text(doc["title"])
    for prior in prior_for_prompt:
        session.check_patient_text("\n".join(str(value) for value in prior.values()))
    system, prompt = _build_audit_prompt(
        masked_case,
        masked_docs,
        skills,
        kb_chunks,
        masked_digest,
        scope_doc=masked_scope,
        date_shifted=effective_date_shifted,
        masked=mask_on,
        prior_findings=prior_for_prompt,
        day_zero_is_admission=day_zero_is_admission,
        program_findings=[session.mask(f["title"]) for f in program_findings],
    )

    content_stamp = store.audit_content_stamp(case_id)
    run_id = store.create_audit_run(
        case_id, document_id=int(scope_doc["id"]) if scope_doc is not None else None,
        input_stamp=store.audit_input_stamp(case, stored_docs_for_stamp),
        # 直接记录构造提示词所用的版本，不在模型返回后重新读取可能已更新的条目。
        rule_versions=[
            *({"kind": "skill", "id": s["id"], "name": s["name"], "version": s["version"], "content": _skill_prompt_block(s)} for s in skills),
            *({"kind": "kb", "id": c.chunk_id, "name": c.source_name, "version": c.version, "content": c.to_prompt_line()} for c in kb_chunks),
        ] if pages_included else [],
    )
    scope_desc = f"单文书聚焦 doc_id={scope_doc['id']}" if scope_doc is not None else "全量审核"
    if pages_included == 0:
        # 纯图片/无有效文字层 PDF 不能当作“审完没问题”，单独标记 no_text 并提示需要人工核对或 OCR
        message = "所选文书均无有效文字层，未纳入自动审核，请人工核对原图。"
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
            mask_enabled=mask_on,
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
            findings = _parse_findings(answer["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session, scope_doc=scope_doc, valid_rule_refs=valid_rule_refs, multi_fetal=digest.multi_fetal)
        except ValueError:
            retry_prompt = prompt + "\n\n注意：上一次输出格式不完整，每条必须有非空标题及证据或原因。本次只允许输出一个 JSON 对象，以 {\"findings\": 开头，不要代码块或解释。"
            retry = client.complete(
                retry_prompt,
                system=system,
                call_type="audit",
                mask_enabled=mask_on,
                case_id=case_id,
                label="智能审核（格式重试）",
                max_tokens=int(settings.get("max_tokens") or 131072),
                cancel_event=cancel_event,
            )
            findings = _parse_findings(retry["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session, scope_doc=scope_doc, valid_rule_refs=valid_rule_refs, multi_fetal=digest.multi_fetal)
            answer = retry
        findings, repeated = drop_repeated(findings, program_findings, docs, {packet.doc_id: packet.pages for packet in packets})
        if repeated:
            log_info(paths, f"模型重复报告已由程序核对的问题，已合并 case_id={case_id} run_id={run_id}：{len(repeated)} 条")
        findings, by_rule = drop_by_ward_rules(findings, docs, {packet.doc_id: packet.pages for packet in packets})
        if by_rule:
            log_info(paths, f"按本院口径不报告 case_id={case_id} run_id={run_id}：{'；'.join(session.mask(t) for t in by_rule)}")
        findings = [*program_findings, *findings]
        merged = store.merge_findings(
            case_id,
            run_id,
            findings,
            scope_document_id=int(scope_doc["id"]) if scope_doc is not None else None,
            expected_content_stamp=content_stamp,
            claimable_ids=claimable_ids,
            retract_predicate=lambda f: (
                _is_retracted_finding(str(f.get("title") or ""), str(f.get("reason") or ""), str(f.get("suggestion") or ""))
                or _is_multi_fetal_false_positive(f, digest.multi_fetal)
            ),
        )
        purged = int(merged.get("purged_retracted") or 0)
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
            "kb_omitted": kb_omitted,
            "program_findings_count": len(program_findings),
            "ward_rule_dropped_count": len(by_rule),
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
    # 纠偏针对提交反馈时的判断，不能换成重审后的新问题。旧库仅有三个快照字段。
    if fb.get("finding_snapshot"):
        finding = json.loads(fb["finding_snapshot"])
    elif any(fb.get(f"finding_{key}") for key in ("title", "reason", "evidence")):
        finding = {key: fb.get(f"finding_{key}") for key in ("title", "reason", "evidence")}
    else:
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
    settings = client.settings
    mask_on = bool(settings.get("mask", True))
    if mask_on:
        # 不从可能已经变更或删除的病例反推旧身份，也不回退到原始反馈或问题快照。
        context = store.masked_feedback_text(feedback_id, has_case=case is not None)
        case_line = "【病例编号】" if case or fb.get("case_code") else "（未关联病例）"
    else:
        if not case and (fb.get("case_id") or fb.get("case_code") or fb.get("finding_id")):
            raise ValueError("原病例已删除，无法发送未脱敏的历史反馈。请开启脱敏或使用“手动转技能/知识”处理。")
        context = store.feedback_context(fb, finding)
        case_line = f"{case.get('case_code') or ''} {case.get('patient_name') or ''}".strip() if case else "（未关联病例）"
    session = store.case_mask_session(case, enabled=mask_on, shift_dates=mask_on and bool(settings.get("shift_dates", True)))
    context = session.mask(context)
    session.check_patient_text(context)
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
    system = "你是护理文书质控知识工程师，负责根据护士长反馈修订审核技能或本地知识库。只输出严格 JSON。"
    prompt = f"""请根据下面的护士长反馈，给出应写入本地知识库或文书审核技能的修改草稿。

## 一、反馈信息
反馈编号：{fb.get('code')}
病例：{case_line}
{context}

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
    answer = client.complete(
        prompt, system=system, call_type="feedback_draft", mask_enabled=mask_on,
        case_id=fb.get("case_id"), label=f"反馈纠偏草稿 #{fb['code']}",
    )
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
    from .store import normalize_doc_types

    doc_types = normalize_doc_types(data.get("doc_types"), strict=False, default=[])
    target_id = str(data.get("target_id") or "").strip()
    collection = store.skills if target == "skill" else store.knowledge
    existing = collection.get(target_id) if target_id else None
    # 更新已有条目时，模型未返回的适用文书类型/标签/分类/标题沿用原条目，不能用反馈单文书类型或空值覆盖
    if not doc_types and existing is not None:
        doc_types = [str(x).strip() for x in (existing.get("doc_types") or []) if str(x).strip()]
    if not doc_types:
        doc_types = [doc_type] if doc_type else []
    if target == "skill" and not target_id:
        matched_skill = _unique_matching_skill(store, doc_types)
        if matched_skill is not None:
            target_id = matched_skill["id"]
            existing = existing or matched_skill
    raw_tags = data.get("tags")
    if isinstance(raw_tags, str):
        raw_tags = [x.strip() for x in raw_tags.split(",") if x.strip()]
    tags = [str(x).strip() for x in (raw_tags if isinstance(raw_tags, list) else []) if str(x).strip()]
    if not tags and existing is not None:
        tags = [str(x).strip() for x in (existing.get("tags") or []) if str(x).strip()]
    content = _generalize_feedback_text(data.get("content"), session).strip()
    if not content:
        raise ValueError("模型未返回有效草稿内容")
    existing_title = str((existing or {}).get("name" if target == "skill" else "title") or "").strip()
    existing_category = str((existing or {}).get("category") or "").strip()
    clean_tags = [_generalize_feedback_text(t, session).strip() for t in tags]
    return {
        "target": target,
        "target_id": target_id,
        "title": _generalize_feedback_text(data.get("title"), session).strip() or existing_title or "未命名草稿",
        "category": _generalize_feedback_text(data.get("category"), session).strip() or existing_category or "专科经验",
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
    from .store import normalize_doc_types

    raw_doc_types = draft.get("doc_types")
    doc_types = normalize_doc_types(raw_doc_types, strict=True, default=[]) if raw_doc_types not in (None, "", []) else []
    target_id = str(draft.get("target_id") or "").strip()
    # AI 建议更新的 ID 已在草稿中展示；用户清空 ID 或手动留空始终表示新建。
    existing = collection.get(target_id) if target_id else None
    if target_id and not existing:
        raise ValueError("目标条目不存在，请重新选择；如需新建，请清空目标条目 ID")
    if not doc_types:
        # 草稿未给适用文书类型时沿用原条目，避免把通用条目误改成其他类型
        doc_types = [str(x).strip() for x in ((existing or {}).get("doc_types") or []) if str(x).strip()] or ["*"]
    if target == "skill":
        warning = ""
        if existing is not None and not existing.get("enabled", True):
            warning = "该技能当前处于停用状态，新规则保存后暂不参与审核，请到“技能包”页启用该技能"
    else:
        warning = ""
        if existing is not None and not existing.get("enabled", True):
            warning = "该知识条目当前处于停用状态，新规则保存后暂不参与审核，请到“知识库”页启用该条目"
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

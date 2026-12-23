"""V8 智能审核与反馈纠偏：PDF 文字提取、跨文书摘要、技能+RAG+大模型审核、证据核验、反馈草稿。"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from chartproof.util import now_iso, safe_filename

from .config import V8Paths
from .llm import LlmClient, LlmError
from .log import log_error, log_info
from .store import DOC_TYPE_NAMES, V8Store, guess_doc_type

ALLOWED_CATEGORIES = ("跨文书矛盾", "记录缺失", "临床逻辑", "时间错误", "术语规范", "其他")
ALLOWED_SEVERITIES = ("高", "中", "低")


# ------------------------------------------------------------------ PDF 导入与预览

def _parse_pdf_file(file_path: Path, original_name: str) -> dict[str, Any]:
    """解析 PDF 文件：文字层直接提取（不默认 OCR），返回页面文本/坐标与解析摘要。"""
    from chartproof.core import pdf

    info = pdf.inspect_pdf(file_path)
    if not info.ok:
        raise ValueError(info.error or "PDF 无法解析")
    texts = pdf.extract_text(file_path, info)
    # 文字较少但仍有文字的页（low）也直接提取，避免只有几行文字的页面被误判为无文字层
    low_pages = [p.index for p in info.pages if p.status == "low"]
    if low_pages:
        import pdfplumber

        from chartproof.core.pdf import _display_box

        with pdfplumber.open(file_path) as pp:
            for idx in low_pages:
                if idx - 1 >= len(pp.pages):
                    continue
                try:
                    page_obj = pp.pages[idx - 1]
                    texts[idx - 1] = pdf.lines_from_chars(page_obj.chars, _display_box(page_obj))
                except Exception:  # noqa: BLE001
                    continue
    pages: list[dict[str, Any]] = []
    ok_pages = 0
    for page in info.pages:
        lines = texts[page.index - 1] if page.index - 1 < len(texts) else []
        blocks = [
            {"text": line.text, "bbox": list(line.bbox), "index": line.index}
            for line in lines
            if str(line.text or "").strip()
        ]
        page_text = "\n".join(b["text"] for b in blocks)
        page_pipeline = page.pipeline
        status = page.status
        reason = page.reason if page.status != "ok" else ""
        if page_pipeline != "text_pdf" and page.status == "low" and blocks:
            page_pipeline = "text_pdf"
            status = "ok"
            reason = ""
        if page_pipeline == "text_pdf":
            ok_pages += 1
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
    note = f"共 {info.page_count} 页：{ok_pages} 页文字层直接提取"
    if ok_pages < info.page_count:
        note += f"，{info.page_count - ok_pages} 页无有效文字层（MVP 暂不 OCR）"
    return {
        "title": title,
        "doc_type": guess_doc_type(title),
        "page_count": info.page_count,
        "parse_note": note,
        "pages": pages,
    }


def _extract_identity(pages: list[dict[str, Any]]) -> dict[str, str]:
    """从 PDF 文字层自动识别患者基本信息（姓名/住院号/床号/入院日期/科室）。"""
    text = "\n".join(str(p.get("text") or "") for p in pages[:2])
    info: dict[str, str] = {}
    m = re.search(r"姓\s*名\s*[:：]?\s*([\u4e00-\u9fff·]{2,10}?(?:之[子女])?)(?=\s|$|性\s*别|年\s*龄|病\s*案|住\s*院|科\s*室|床\s*号)", text)
    if m:
        info["patient_name"] = m.group(1).strip()
    if "patient_name" not in info:
        m = re.search(r"姓\s*名\s*[:：]\s*([\u4e00-\u9fff·]{2,10})", text)
        if m:
            info["patient_name"] = m.group(1).strip()
    m = re.search(r"(?:病\s*案\s*号|住\s*院\s*号)\s*[:：]?\s*([A-Za-z0-9_\-]{3,30})", text)
    if m:
        info["inpatient_no"] = m.group(1).strip()
    m = re.search(r"床\s*号\s*[:：]?\s*([A-Za-z0-9\u4e00-\u9fff]{1,8})", text)
    if m:
        info["bed_no"] = m.group(1).strip()
    m = re.search(r"入\s*院\s*日\s*期\s*[:：]?\s*(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?", text)
    if m:
        info["admission_date"] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"科\s*室\s*[:：]\s*([\u4e00-\u9fff]{2,10})", text)
    if m:
        info["department"] = m.group(1).strip()
    return info


def _main_inpatient_no(value: Any) -> str:
    return re.sub(r"[_\-]\d+$", "", str(value or "").strip())


def _find_import_case(store: V8Store, identity: dict[str, str]) -> dict[str, Any] | None:
    inpatient = _main_inpatient_no(identity.get("inpatient_no"))
    name = str(identity.get("patient_name") or "").strip()
    for case in store.list_cases():
        case_inpatient = _main_inpatient_no(case.get("inpatient_no"))
        if inpatient and case_inpatient and inpatient == case_inpatient:
            return case
        if name and str(case.get("patient_name") or "").strip() == name:
            return case
    return None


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


def auto_import_pdf(paths: V8Paths, store: V8Store, filename: str, data: bytes) -> dict[str, Any]:
    """直接导入 PDF：自动识别患者身份、自动建立/归并病例并保存文书。"""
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
    stored_path: Path | None = None
    try:
        parsed = _parse_pdf_file(temp_path, original_name)
        identity = _extract_identity(parsed["pages"])
        case = _find_import_case(store, identity)
        created_case = False
        if case is None:
            case = store.create_case(identity)
            created_case = True
        else:
            changes: dict[str, Any] = {}
            for key in ("patient_name", "inpatient_no", "department", "bed_no", "admission_date"):
                incoming = str(identity.get(key) or "").strip()
                existing = str(case.get(key) or "").strip()
                if incoming and not existing:
                    changes[key] = incoming
            incoming_name = str(identity.get("patient_name") or "").strip()
            existing_name = str(case.get("patient_name") or "").strip()
            if (
                incoming_name
                and not incoming_name.endswith(("之女", "之子"))
                and existing_name.endswith(("之女", "之子"))
                and _main_inpatient_no(identity.get("inpatient_no")) == _main_inpatient_no(case.get("inpatient_no"))
            ):
                changes["patient_name"] = incoming_name
                if identity.get("inpatient_no"):
                    changes["inpatient_no"] = identity["inpatient_no"]
            if changes:
                store.update_case(case["id"], changes)
                case = store.get_case(case["id"]) or case
        case_dir = paths.originals_dir / str(case["id"])
        case_dir.mkdir(parents=True, exist_ok=True)
        stored_path = case_dir / f"{uuid.uuid4().hex[:8]}_{safe}"
        temp_path.replace(stored_path)
        rel_path = str(stored_path.relative_to(paths.data_dir)).replace("\\", "/")
        doc_id = store.add_document(
            case["id"],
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
        return {"case": store.get_case(case["id"]) or case, "document": doc, "identity": identity, "created_case": created_case}
    except Exception:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
        try:
            if stored_path is not None and stored_path.exists():
                stored_path.unlink()
        except OSError:
            pass
        raise


def ensure_page_image(paths: V8Paths, store: V8Store, document_id: int, page_index: int) -> Path:
    """按需渲染单页 JPEG 预览并缓存。"""
    doc = store.get_document(document_id)
    if doc is None:
        raise KeyError("文书不存在")
    if not (1 <= page_index <= int(doc.get("page_count") or 0)):
        raise KeyError("页码超出范围")
    cache = paths.pages_dir / f"doc_{document_id}_p{page_index:03d}_d170.jpg"
    if cache.is_file() and cache.stat().st_size > 0:
        return cache
    source = Path(doc["stored_path"])
    if not source.is_absolute():
        source = paths.data_dir / source
    if not source.is_file():
        raise ValueError("原始 PDF 文件不存在（可能已被删除或移动），无法预览该页")
    from PIL import Image

    from chartproof.core import pdf

    image = pdf.render_page(source, page_index, dpi=170)
    paths.pages_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(image[:, :, ::-1]).save(cache, "JPEG", quality=86)
    return cache


# ------------------------------------------------------------------ 文本工具

def _strip_punct_ws(text: str) -> str:
    return re.sub(r"[\s，。；：、（）()【】\[\],.;:!?！？\"'“”‘’]", "", str(text or ""))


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
    from chartproof.services.kb_rag import KbChunk, KbRagService, detect_event_tags

    entries = store.knowledge.list(enabled_only=True)
    if not entries:
        return []
    chunks: list[KbChunk] = []
    for e in entries:
        text = e["body"]
        chunks.append(
            KbChunk(
                chunk_id=e["id"],
                source_name=e["title"],
                category=e.get("category") or "知识库",
                text=text,
                doc_types=list(e.get("doc_types") or ["*"]),
                tags=detect_event_tags(f"{e['title']} {e.get('category') or ''} {text}"),
                version=str(e.get("version") or 1),
            )
        )
    kb = KbRagService()
    kb.upsert_chunks(chunks)
    hits = kb.retrieve(query_text=query_text, doc_types=doc_codes, event_tags=event_tags, top_k=top_k)
    if not hits:
        hits = chunks[:top_k]
    return hits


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


def _build_audit_prompt(case: dict[str, Any], docs: list[dict[str, Any]], skills: list[dict[str, Any]], kb_chunks: list[Any], masked_digest: str) -> tuple[str, str]:
    system = (
        "你是三甲医院资深护理文书质控专家。请严格依据给定的【审核技能】与【本地知识库条款】，"
        "审查整份病例的护理文书摘要，找出所有有原文依据的问题（跨文书矛盾、记录缺失、临床逻辑、时间错误、术语规范等）。"
        "只报告有原文依据的问题，禁止编造；必须只输出严格 JSON。"
    )
    doc_lines = "\n".join(f"- [{d.get('doc_type') or 'UNK'}] {d.get('title')}（{d.get('page_count') or 0} 页）" for d in docs)
    skill_block = "\n\n".join(f"### {s['name']}（{s['id']} v{s['version']}）\n{s['body']}" for s in skills) or "（无匹配技能，按通用护理质控原则审核）"
    kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) or "（本次未检索到相关知识条目，请依据技能与专业常识审核）"
    prompt = f"""## 一、患者病例与文书清单
病例编号：{case.get('case_code') or ''}；患者：{case.get('patient_name') or '（未填）'}；住院号：{case.get('inpatient_no') or '（未填）'}；床号：{case.get('bed_no') or '（未填）'}；入院日期：{case.get('admission_date') or '（未填）'}
文书清单：
{doc_lines}

## 二、审核技能（请严格遵循其中的检查重点、可忽略项与重点检查项）
{skill_block}

## 三、本地知识库条款（RAG 检索；引用时请在 rule_ref 填写条目 ID，如 QS-51）
{kb_block}

## 四、患者跨文书摘要包（已脱敏；日期可能平移为 D0/D1…，请按相对日期理解）
{masked_digest}

## 五、输出要求
只输出以下结构的严格 JSON（不要 Markdown 代码块、不要解释）：
{{"findings":[{{"severity":"高|中|低","category":"跨文书矛盾|记录缺失|临床逻辑|时间错误|术语规范|其他","title":"简短问题标题","document_title":"对应文书标题（需与文书清单一致）或“跨文书”","page":1,"evidence":"逐字引用摘要包/原文中的证据","reason":"为什么是问题","suggestion":"回 HIS 修改或核实建议","rule_ref":"引用的知识条目 ID 或技能名，可为空"}}]}}

要求：
1. 只报告确实存在、临床质控需要核实或修改的问题，最多 12 条，按严重程度从高到低排序；
2. evidence 必须逐字来自上面的摘要包或对应文书，不得改写、编造；
3. 若引用了本地知识库条款，rule_ref 写对应条目 ID（如 QS-51）；技能条款可写技能 ID（如 skill-BZ）；
4. 没有发现问题时输出 {{"findings":[]}}。"""
    return system, prompt


def _verify_evidence(evidence: str, doc_code: str | None, page: int | None, masked_pages: dict[tuple[str, int], str], masked_digest_norm: str, doc_codes_by_title: dict[str, str]) -> bool:
    q = _strip_punct_ws(evidence)
    if not q:
        return False
    if doc_code:
        candidates = [
            text
            for (code, pno), text in masked_pages.items()
            if str(code).upper() == str(doc_code).upper() and (page is None or pno == page)
        ]
        if not candidates and page is not None:
            candidates = [text for (code, pno), text in masked_pages.items() if str(code).upper() == str(doc_code).upper()]
        if any(q in _strip_punct_ws(t) for t in candidates):
            return True
    if q in masked_digest_norm:
        return True
    return any(q in _strip_punct_ws(text) for text in masked_pages.values())


def _match_document(doc_title: str, docs: list[dict[str, Any]]) -> dict[str, Any] | None:
    title = str(doc_title or "").strip()
    if not title:
        return None
    low = title.lower()
    for d in docs:
        dt = str(d.get("title") or "")
        if dt and (dt == title or dt in title or title in dt):
            return d
    for d in docs:
        code = str(d.get("doc_type") or "").upper()
        if code and (title.upper() == code or f"[{code}]" in title.upper()):
            return d
    for d in docs:
        dt = str(d.get("title") or "")
        if dt and (dt.lower() in low or low in dt.lower()):
            return d
    return None


def _parse_findings(answer: str, *, docs: list[dict[str, Any]], masked_digest: str, masked_pages: dict[tuple[str, int], str], session: Any) -> list[dict[str, Any]]:
    data = _json_from_answer(answer)
    raw = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError("模型返回格式不正确：缺少 findings 数组")
    digest_norm = _strip_punct_ws(masked_digest)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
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
        doc = _match_document(doc_title_raw, docs)
        page: int | None = None
        try:
            if item.get("page") not in (None, ""):
                page = int(item.get("page"))
        except (TypeError, ValueError):
            page = None
        if doc is not None:
            if page is not None and not (1 <= page <= int(doc.get("page_count") or 1)):
                page = 1
            if page is None:
                page = 1
        verified = _verify_evidence(evidence, doc.get("doc_type") if doc else None, page, masked_pages, digest_norm, {})
        suggestion = str(item.get("suggestion") or "").strip()
        rule_ref = str(item.get("rule_ref") or item.get("kb_ref") or item.get("skill_ref") or "").strip()
        title = session.restore(title)
        evidence = session.restore(evidence)
        reason = session.restore(reason)
        suggestion = session.restore(suggestion)
        rule_ref = session.restore(rule_ref)
        key = (category, title, _strip_punct_ws(evidence))
        if key in seen:
            continue
        seen.add(key)
        findings.append(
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
            }
        )
    return findings


def run_audit(paths: V8Paths, store: V8Store, client: LlmClient, case_id: int) -> dict[str, Any]:
    """对整份病例执行：摘要 → 技能 + RAG → 大模型语义审核 → 证据核验 → 保存问题。"""
    from chartproof.services.deidentify import Deidentifier
    from chartproof.services.timeline import DocPacket, build_case_digest

    case = store.get_case(case_id)
    if case is None:
        raise KeyError("病例不存在")
    docs = store.list_documents(case_id)
    if not docs:
        raise ValueError("该病例还没有上传任何文书")
    packets: list[DocPacket] = []
    doc_codes: list[str] = []
    for doc in docs:
        code = str(doc.get("doc_type") or guess_doc_type(doc.get("title") or "") or "UNK").upper()
        doc_codes.append(code)
        pages = store.document_page_texts(doc["id"])
        packets.append(DocPacket(doc_code=code, title=str(doc.get("title") or code), pages=pages))
    digest = build_case_digest(packets)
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
    raw_digest = digest.to_prompt_text(max_timeline_lines=100, max_snippets=20)
    masked_digest = session.mask(raw_digest)
    masked_pages = {key: session.mask(text) for key, text in digest.doc_page_texts.items()}

    skills = _select_skills(store, doc_codes)
    kb_chunks = retrieve_kb(store, raw_digest, doc_codes, list(digest.detected_events), top_k=12)
    masked_case = {
        **case,
        "patient_name": session.mask(str(case.get("patient_name") or "")),
        "inpatient_no": session.mask(str(case.get("inpatient_no") or "")),
        "bed_no": session.mask(str(case.get("bed_no") or "")),
        "admission_date": session.mask(str(case.get("admission_date") or "")),
    }
    masked_docs = [{**d, "title": session.mask(str(d.get("title") or ""))} for d in docs]
    system, prompt = _build_audit_prompt(masked_case, masked_docs, skills, kb_chunks, masked_digest)

    run_id = store.create_audit_run(case_id)
    log_info(paths, f"开始智能审核 case_id={case_id} run_id={run_id} docs={len(docs)} doc_codes={','.join(doc_codes)}")
    try:
        answer = client.complete(
            prompt,
            system=system,
            call_type="audit",
            case_id=case_id,
            label="智能审核（文书技能包 + 本地知识库 RAG）",
            max_tokens=int(settings.get("max_tokens") or 6000),
        )
        try:
            findings = _parse_findings(answer["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session)
        except ValueError:
            retry_prompt = prompt + "\n\n注意：上一次输出无法解析为合法 JSON。本次只允许输出一个 JSON 对象，以 {\"findings\": 开头，不要代码块或解释。"
            retry = client.complete(
                retry_prompt,
                system=system,
                call_type="audit",
                case_id=case_id,
                label="智能审核（格式重试）",
                max_tokens=int(settings.get("max_tokens") or 6000),
            )
            findings = _parse_findings(retry["text"], docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session)
            answer = retry
        merged = store.merge_findings(case_id, run_id, findings)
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
        )
        result = {
            "run_id": run_id,
            "model": answer.get("model") or "",
            "usage": usage,
            "call_id": answer.get("call_id"),
            "findings": stored,
            "findings_count": len(stored),
            "run_findings_count": len(findings),
            "new_findings_count": merged["added"],
            "matched_findings_count": merged["matched"],
            "retained_findings_count": merged["retained"],
            "skills": [{"id": s["id"], "name": s["name"], "version": s["version"]} for s in skills],
            "kb_ids": [c.chunk_id for c in kb_chunks],
            "mask_summary": session.mapping_summary(),
        }
        log_info(paths, f"智能审核完成 case_id={case_id} run_id={run_id} findings_total={len(stored)} matched={merged['matched']} new={merged['added']} retained={merged['retained']} model={result['model']} tokens={usage.get('total_tokens')}")
        return result
    except (LlmError, ValueError) as exc:
        store.finish_audit_run(run_id, status="failed", error=str(exc))
        log_error(paths, f"智能审核失败 case_id={case_id} run_id={run_id}", exc)
        raise


# ------------------------------------------------------------------ 反馈纠偏草稿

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
    query = " ".join([str(fb.get("content") or ""), str(fb.get("expected") or ""), str((finding or {}).get("title") or ""), str((finding or {}).get("reason") or ""), str((finding or {}).get("evidence") or "")])
    kb_chunks = retrieve_kb(store, query, [doc_type] if doc_type else ["*"], [], top_k=6)
    kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) or "（暂无相关条目）"
    finding_block = "（无关联具体问题）"
    if finding:
        finding_block = (
            f"问题标题：{finding.get('title') or ''}\n严重级别：{finding.get('severity') or ''}\n类别：{finding.get('category') or ''}\n"
            f"对应文书：{finding.get('document_title') or ''} 第{finding.get('page') or '?'}页\n"
            f"证据：{finding.get('evidence') or ''}\n原因：{finding.get('reason') or ''}\n建议：{finding.get('suggestion') or ''}"
        )
    case_line = f"{case.get('case_code') or ''} {case.get('patient_name') or ''}".strip() if case else "（未关联病例）"
    system = "你是护理文书质控知识工程师，负责根据护士长反馈修订审核技能或本地知识库。只输出严格 JSON。"
    prompt = f"""请根据下面的护士长反馈，给出应写入本地知识库或文书审核技能的修改草稿。

## 一、反馈信息
反馈编号：{fb.get('code')}
病例：{case_line}
文书类型：{doc_type or '未指定'}
反馈类型：{fb.get('feedback_type') or '其他'}
护士长反馈：{fb.get('content') or ''}
期望结果：{fb.get('expected') or '（未填写）'}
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
3. doc_types 用文书代码（如 BZ、CC、FM、TW），通用填 ["*"]。"""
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
    content = str(data.get("content") or "").strip()
    if not content:
        raise ValueError("模型未返回有效草稿内容")
    return {
        "target": target,
        "target_id": str(data.get("target_id") or "").strip(),
        "title": str(data.get("title") or "").strip() or "未命名草稿",
        "category": str(data.get("category") or "").strip() or "专科经验",
        "doc_types": doc_types,
        "tags": tags,
        "content": content,
        "summary": str(data.get("summary") or "").strip(),
        "model": answer.get("model"),
        "call_id": answer.get("call_id"),
        "usage": answer.get("usage"),
    }


def apply_feedback_draft(store: V8Store, feedback_id: int, draft: dict[str, Any]) -> dict[str, Any]:
    fb = store.get_feedback(feedback_id)
    if fb is None:
        raise KeyError("反馈不存在")
    target = str(draft.get("target") or "knowledge").strip().lower()
    if target not in ("skill", "knowledge"):
        target = "knowledge"
    collection = store.skills if target == "skill" else store.knowledge
    content = str(draft.get("content") or "").strip()
    if not content:
        raise ValueError("草稿内容不能为空")
    target_id = str(draft.get("target_id") or "").strip()
    existing = collection.get(target_id) if target_id else None
    doc_types = draft.get("doc_types") or ["*"] if target == "skill" else draft.get("doc_types") or ["*"]
    if isinstance(doc_types, str):
        doc_types = [x.strip() for x in doc_types.split(",") if x.strip()]
    meta: dict[str, Any] = {"doc_types": doc_types}
    if target == "skill":
        meta["name"] = str(draft.get("title") or (existing or {}).get("name") or "审核技能")
    else:
        meta["title"] = str(draft.get("title") or (existing or {}).get("title") or "知识条目")
        meta["category"] = str(draft.get("category") or (existing or {}).get("category") or "专科经验")
        if draft.get("tags") is not None:
            tags = draft.get("tags")
            if isinstance(tags, str):
                tags = [x.strip() for x in tags.split(",") if x.strip()]
            meta["tags"] = tags
    entry = collection.save(target_id if existing else None, meta=meta, body=content, actor="本机操作人", note=f"反馈 {fb.get('code') or feedback_id} 纠偏")
    summary = str(draft.get("summary") or "").strip()
    updated = store.update_feedback(
        feedback_id,
        {
            "status": "processed",
            "resolution_target": target,
            "resolution_id": entry["id"],
            "resolution_version": entry["version"],
            "resolution_summary": summary or f"已更新{'技能' if target == 'skill' else '知识'} {entry['id']}",
            "resolution_note": f"由反馈 #{fb.get('code') or feedback_id} 生成",
            "processed_at": now_iso(),
        },
    )
    return {
        "target": target,
        "id": entry["id"],
        "version": entry["version"],
        "entry": entry,
        "feedback": updated,
    }

"""整改文档：OCR 识别文书签名责任人，将已处理问题按责任人分组并导出可打印 PDF/ZIP。

实现要点：
- 以文书签名人为责任人：表格每行最右侧签名列（如 待产记录“签名”、产程/催产记录“检查者”、危重单“签字”）
  与页面底部签名（如 出生记录“记录者签名”、分娩记录“接生者”等）均通过 OCR 识别；
- 同一份 PDF 只包含一个责任人，每页页眉固定显示该责任人，避免一页出现两个责任人无法分发；
- 签名识别结果按文书+页码缓存于数据目录 working/signatures/，原始 PDF 变更后自动失效；
- 已处理问题默认只纳入“已确认问题（accepted）”，可选纳入待确认问题，已忽略误报默认不纳入。
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import threading
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import V8Paths
from .evidence import contains_quote, find_quote, normalize_quote
from .pdf import fangsong_font_path
from .store import DOC_TYPE_NAMES, V8Store
from .util import now_iso

UNKNOWN_SIGNER = "未识别签名"
PENDING_SIGNER = "待确认责任人"
SOURCE_UNLOCATED = "unlocated"
SOURCE_MANUAL = "manual"
ALLOWED_STATUSES = ("accepted", "pending", "dismissed")
DEFAULT_STATUSES = ("accepted",)
SIGNATURE_CACHE_VERSION = 4
OCR_DPI = 250

_NAME_RE = re.compile(r"^[\u4e00-\u9fff·]{2,6}$")
_LABEL_TEXTS = {
    "签名", "签字", "检查者", "检查", "记录者", "医师", "助产士", "护士", "日期", "时间", "备注", "姓名",
    "出生时间", "操作者", "清点者", "核对者", "执行者", "录入者",
}
_ROW_HEADER_TEXTS = ("签名", "签字", "检查者", "检查者签名", "执行者签名", "护士签名", "核对者", "操作者", "记录者", "录入者", "签名/日期")
_TIME_MARKER_RE = re.compile(r"^\d{1,2}[:：]\d{2}$")
_DURATION_MARKER_RE = re.compile(r"^(?:\d+(?:小时|时|分钟|分))+$")
_LEADING_DATE_RE = re.compile(r"^((?:19|20)\d{2})[.\-/年](\d{1,2})[.\-/月](\d{1,2})日?$")
_SHORT_DATE_MARKER_RE = re.compile(r"^(\d{1,2})([.\-/月])(\d{1,2})日?$")
_GLUED_DATETIME_MARKER_RE = re.compile(r"^(?:(?:19|20)\d{2}[.\-/年])?(\d{1,2})[.\-/月](\d{1,2})日?(\d{1,2})[:：](\d{2})$")


def _is_valid_glued_datetime_marker(text: str) -> bool:
    m = _GLUED_DATETIME_MARKER_RE.match(text)
    if not m:
        return False
    mo, d, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return 1 <= mo <= 12 and 1 <= d <= 31 and 0 <= hh <= 23 and 0 <= mm <= 59


def _is_valid_date_marker(text: str) -> bool:
    if m := _LEADING_DATE_RE.match(text):
        mo, d = int(m.group(2)), int(m.group(3))
        return 1 <= mo <= 12 and 1 <= d <= 31
    if m := _SHORT_DATE_MARKER_RE.match(text):
        mo_s, sep, d_s = m.group(1), m.group(2), m.group(3)
        mo, d = int(mo_s), int(d_s)
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            return False
        # 点号分隔的短日期必须两位日（如 12.20 / 01.05），防止 36.5 / 10.5 等小数误当日期边界
        if sep == "." and len(d_s) < 2:
            return False
        return True
    return False
_GLUED_DATETIME_RE = re.compile(r"^(\d{4}[-./年]\d{1,2}[-./月])(\d{2,4})[:：](\d{2})(?!\d)(.*)$", re.S)
_DATETIME_PREFIX_RE = re.compile(
    r"^("
    r"\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?\s+\d{1,2}[:：]\d{2}"
    r"|\d{1,2}[-./月]\d{1,2}日?\s+\d{1,2}[:：]\d{2}"
    r"|\d{1,2}[:：]\d{2}"
    r")\s+(\S.*)$",
    re.S,
)
_MARKER_X_RATIO = 0.32
_TABLE_HEADER_WORDS = ("日期", "时间", "备注", "签名", "项目", "内容", "单位", "宫缩", "胎心", "胎动", "血压", "体温", "脉搏", "呼吸", "入量", "出量", "尿量", "姓名", "床号", "性别", "年龄")
_BOTTOM_ROLE_PRIORITY = {"记录者签名": 0, "接生者": 1, "操作者/清点者": 2, "助产士": 3, "医师": 4, "巡回者": 5, "督导者": 6, "清宫者": 7}

MATCH_EXACT = "exact"
MATCH_ALIAS = "alias"
MATCH_FUZZY = "fuzzy"
MATCH_MANUAL = "manual"
MATCH_AMBIGUOUS = "ambiguous"
MATCH_UNMATCHED = "unmatched"
MATCH_UNKNOWN = "unknown"
MATCH_UNLOCATED = "unlocated"
_ROSTER_STATUS_RANK = {"matched": 0, "ambiguous": 1, "unmatched": 2, "unknown": 3, "unlocated": 3}

_OCR_LOCK = threading.Lock()
_OCR_ENGINE: Any = None
_OCR_INIT_FAILED = False
_SIGNATURE_CACHE_LOCK = threading.Lock()
_FONT_LOCK = threading.Lock()
_PDF_FONT_NAME: str | None = None


# ------------------------------------------------------------------ 工具

def _norm_text(value: Any) -> str:
    return re.sub(r"[\s，。；：、（）()\[\],.;:!?！？\"'“”‘’|｜]", "", str(value or ""))


def _clean_ocr_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip("：:，,。.、")


_LABEL_TEXTS.update({"接生者", "巡回者", "清宫者", "督导者", "产士", "核查时间"})


def _is_name_text(value: str, *, allow_combined: bool = False) -> bool:
    """判断 OCR 文本是否像姓名；底部签名允许 5 字双签名连写候选，拆分后再逐个校验。"""
    text = _clean_ocr_text(value)
    if text in _LABEL_TEXTS or not _NAME_RE.match(text):
        return False
    if any(k in text for k in ("签名", "签字", "医师", "助产士", "产士", "检查者", "记录者", "接生者", "巡回者", "清宫者", "督导者", "操作者", "清点者", "核查时间", "护士")):
        return False
    if text.endswith("士"):
        return False
    max_len = 5 if allow_combined else 4
    return len(text) <= max_len


def _combined_name_cuts(name: str) -> list[tuple[str, str, float]]:
    """返回 5 字连写签名所有格式合法的 2+3 / 3+2 拆法，不替调用方猜哪一种是对的名字。"""
    out: list[tuple[str, str, float]] = []
    if len(name) != 5:
        return out
    for cut, ratio in ((2, 0.4), (3, 0.6)):
        left, right = name[:cut], name[cut:]
        if _is_name_text(left) and _is_name_text(right):
            out.append((left, right, ratio))
    return out


def _split_combined_name(
    name: str,
    bbox: list[float],
    roster_names: list[str] | None = None,
) -> list[tuple[str, list[float]]]:
    """把 OCR 连成一行的 5 字双签名（如“张士明王芳”）拆成两个姓名及各自 bbox。

    没有名单时只有唯一合法拆法才拆；提供名单时要求两种拆法的两边都能命中名单中的真实姓名，
    且唯一一种拆法完全命中名单才拆分；存在歧义或不符时返回 []，由匹配阶段转人工确认。
    """
    bx0, by0, bx1, by1 = bbox
    cuts = _combined_name_cuts(name)
    if roster_names is not None:
        norm_roster = {_norm_text(x) for x in roster_names if _norm_text(x)}
        cuts = [(left, right, ratio) for left, right, ratio in cuts if _norm_text(left) in norm_roster and _norm_text(right) in norm_roster]
    if len(cuts) != 1:
        return []
    left, right, ratio = cuts[0]
    mid_x = bx0 + (bx1 - bx0) * ratio
    return [(left, [bx0, by0, mid_x, by1]), (right, [mid_x, by0, bx1, by1])]


def _strip_evidence_citations(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^\[\s*\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}[^\]]*\]\s*", "", text)
    text = re.sub(r"^[\[【]\s*[A-Za-z0-9_#]+\s*(?:P\s*\d+)?\s*[\]】]\s*", "", text)
    text = re.sub(r"^[^|；;\n：:]{1,60}?\s*(?:P\s*\d+|第\s*\d+\s*页)\s*[：:]\s*", "", text)
    return text.strip()


def _document_pdf_path(paths: V8Paths, doc: dict[str, Any]) -> Path | None:
    raw = str(doc.get("stored_path") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = paths.data_dir / path
    if not path.is_file():
        return None
    return path


def _safe_component(value: str, fallback: str = "整改通知单") -> str:
    text = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(value or "").strip()).strip(" .")
    return text[:60] or fallback


# ------------------------------------------------------------------ OCR 引擎与签名区域

def ocr_available() -> bool:
    try:
        import rapidocr  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _get_ocr_engine() -> Any:
    global _OCR_ENGINE, _OCR_INIT_FAILED
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_INIT_FAILED:
        return None
    try:
        from rapidocr import RapidOCR

        _OCR_ENGINE = RapidOCR()
    except Exception:  # noqa: BLE001
        _OCR_INIT_FAILED = True
        return None
    return _OCR_ENGINE


def _render_page_image(pdf_path: Path, page_index: int, dpi: int = OCR_DPI) -> tuple[Any, float, float]:
    import pymupdf
    from PIL import Image

    doc = pymupdf.open(str(pdf_path))
    try:
        if not (1 <= page_index <= len(doc)):
            raise ValueError(f"页码超出范围：{page_index}（共 {len(doc)} 页）")
        page = doc[page_index - 1]
        pix = page.get_pixmap(dpi=dpi)
        image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return image, float(page.rect.width), float(page.rect.height)
    finally:
        doc.close()


def _ocr_image_lines(engine: Any, image: Any) -> list[dict[str, Any]]:
    """OCR 图片中的文字行：先检测框，再裁紧放大做单行识别，提升手写签名识别率。"""
    from PIL import Image, ImageOps

    # RapidOCR 的 use_det/use_cls/use_rec 参数会在实例上保持为上次调用值，每次都必须显式传入
    res = engine(image, use_det=True, use_cls=True, use_rec=True)
    txts = getattr(res, "txts", None) or ()
    boxes = getattr(res, "boxes", None)
    scores = getattr(res, "scores", None) or ()
    if not txts:
        return []
    if boxes is None:
        return [
            {
                "text": _clean_ocr_text(text),
                "score": float(scores[i]) if i < len(scores) else 0.0,
                "bbox": [0.0, 0.0, float(image.width), float(image.height)],
            }
            for i, text in enumerate(txts)
            if _clean_ocr_text(text)
        ]
    out: list[dict[str, Any]] = []
    for i, text in enumerate(txts):
        box = boxes[i]
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        x0, y0 = max(0, int(min(xs)) - 4), max(0, int(min(ys)) - 3)
        x1, y1 = min(image.width, int(max(xs)) + 4), min(image.height, int(max(ys)) + 3)
        final_text = _clean_ocr_text(text)
        score = float(scores[i]) if i < len(scores) else 0.0
        if x1 > x0 and y1 > y0:
            crop = image.crop((x0, y0, x1, y1))
            crop2 = ImageOps.autocontrast(
                ImageOps.grayscale(crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)),
                cutoff=1,
            ).convert("RGB")
            try:
                res2 = engine(crop2, use_det=False, use_cls=False, use_rec=True)
                txts2 = getattr(res2, "txts", None) or ()
                scores2 = getattr(res2, "scores", None) or ()
                if txts2:
                    cleaned = _clean_ocr_text(txts2[0])
                    if cleaned:
                        final_text = cleaned
                        score = float(scores2[0]) if scores2 else score
            except Exception:  # noqa: BLE001
                pass
        out.append({"text": final_text, "score": score, "bbox": [float(x0), float(y0), float(x1), float(y1)]})
    return out


def _dedupe_words(words: list[Any]) -> list[Any]:
    out: list[Any] = []
    for word in sorted(words, key=lambda w: (w[1], w[0])):
        if any(abs(word[0] - item[0]) < 8 and abs(word[1] - item[1]) < 6 for item in out):
            continue
        out.append(word)
    return out


def _dedupe_signers(signers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for signer in sorted(signers, key=lambda item: (-item["score"], item["bbox"][1], item["bbox"][0])):
        box = signer["bbox"]
        cy = (box[1] + box[3]) / 2
        duplicate = False
        for existing in out:
            ebox = existing["bbox"]
            ecy = (ebox[1] + ebox[3]) / 2
            if abs(cy - ecy) <= 8 and min(box[2], ebox[2]) > max(box[0], ebox[0]):
                duplicate = True
                break
        if not duplicate:
            out.append(signer)
    out.sort(key=lambda item: ((item["bbox"][1] + item["bbox"][3]) / 2, item["bbox"][0]))
    return out


def _ocr_region_names(
    engine: Any,
    image: Any,
    scale: float,
    box_pt: tuple[float, float, float, float],
    *,
    allow_combined: bool = False,
) -> list[dict[str, Any]]:
    """对 PDF 坐标区域做 OCR，返回识别出的姓名字段（PDF 坐标 bbox）。"""
    if image is None or scale <= 0:
        return []
    x0, y0, x1, y1 = box_pt
    px0 = max(0, int(x0 * scale))
    py0 = max(0, int(y0 * scale))
    px1 = min(image.width, int(x1 * scale))
    py1 = min(image.height, int(y1 * scale))
    if px1 - px0 < 8 or py1 - py0 < 6:
        return []
    crop = image.crop((px0, py0, px1, py1))
    out: list[dict[str, Any]] = []
    for line in _ocr_image_lines(engine, crop):
        name = _clean_ocr_text(line["text"])
        if not _is_name_text(name, allow_combined=allow_combined) or line["score"] < 0.35:
            continue
        bx0, by0, bx1, by1 = line["bbox"]
        out.append(
            {
                "name": name,
                "score": round(float(line["score"]), 3),
                "bbox": [
                    round((px0 + bx0) / scale, 2),
                    round((py0 + by0) / scale, 2),
                    round((px0 + bx1) / scale, 2),
                    round((py0 + by1) / scale, 2),
                ],
            }
        )
    return out


def _bottom_role_for_text(text: str) -> str | None:
    if "记录者签名" in text:
        return "记录者签名"
    if "操作者" in text and "清点者" in text:
        return "操作者/清点者"
    for role in ("接生者", "巡回者", "清宫者", "督导者"):
        if role in text:
            return role
    if text in ("助产士",):
        return "助产士"
    if text in ("医师",):
        return "医师"
    return None


def _extract_bottom_signers(
    engine: Any,
    image: Any,
    scale: float,
    words: list[Any],
    page_width: float,
    page_height: float,
) -> list[dict[str, Any]]:
    """对页面底部签名区域整体 OCR，再按空间位置把姓名归属到最近的底部签名标签。"""
    labels: list[tuple[float, float, float, float, str]] = []
    seen_label: set[tuple[str, float, float]] = set()
    for word in words:
        text = re.sub(r"\s+", "", str(word[4] or ""))
        role = _bottom_role_for_text(text)
        if not role:
            continue
        x0, y0, x1, y1 = float(word[0]), float(word[1]), float(word[2]), float(word[3])
        if role in ("医师", "助产士") and y0 < page_height * 0.72:
            continue
        if role not in ("医师", "助产士") and y0 < page_height * 0.45:
            continue
        key = (role, round(x0, 1), round(y0, 1))
        if key in seen_label:
            continue
        seen_label.add(key)
        labels.append((x0, y0, x1, y1, role))
    if not labels or image is None:
        return []
    band_x0 = max(0.0, min(item[0] for item in labels) - 10.0)
    band_y0 = max(0.0, min(item[1] for item in labels) - 20.0)
    band_x1 = page_width - 4.0
    band_y1 = min(page_height - 4.0, max(item[3] for item in labels) + 48.0)
    if band_x1 - band_x0 < 20 or band_y1 - band_y0 < 12:
        return []
    items = _ocr_region_names(engine, image, scale, (band_x0, band_y0, band_x1, band_y1), allow_combined=True)
    signers: list[dict[str, Any]] = []
    for item in items:
        name = item["name"]
        if len(name) == 5:
            # 双签字常见的两个 2/3 字姓名被检测成一行，如“王小明李芳”。
            # OCR 阶段不凭字位硬拆，保留整段交名单按两种拆法核对，避免拆错后精确匹配到另一名护士。
            parts = [{**item, "combined": True}]
        else:
            parts = [item]
        for part in parts:
            px0, py0, px1, py1 = part["bbox"]
            pcx, pcy = (px0 + px1) / 2, (py0 + py1) / 2
            best_role = None
            best_score = 1e9
            for lx0, ly0, lx1, ly1, role in labels:
                lcy = (ly0 + ly1) / 2
                if role == "操作者/清点者" and py0 >= ly1 - 8:
                    # 标签下方（如“操作者/清点者双签字”下方的两个签名）
                    hdist = 0.0
                    if px1 < lx0:
                        hdist = lx0 - px1
                    elif px0 > lx1:
                        hdist = px0 - lx1
                    score = (py0 - ly1) + hdist * 0.8 + abs(pcx - (lx0 + lx1) / 2) * 0.15
                elif lx1 - 12 <= px0 and abs(pcy - lcy) <= 20:
                    # 标签右侧同一行（如 记录者签名、接生者、医师、助产士）
                    score = max(0.0, px0 - lx1) + abs(pcy - lcy) * 2.5
                else:
                    continue
                if score < best_score:
                    best_score = score
                    best_role = role
            if best_role and best_score <= 120:
                signers.append({**part, "role": best_role, "source": "bottom"})
    return _dedupe_signers(signers)


def _marker_center_tolerance(markers: list[float]) -> float:
    """签名行/文字行归属记录时允许高于记录时间标记的距离（记录内首行可能略高于时间文字）。"""
    pitches = sorted(b - a for a, b in zip(markers, markers[1:], strict=False) if b - a > 1.0)
    if not pitches:
        return 12.0
    median = pitches[len(pitches) // 2]
    return min(12.0, max(6.0, median * 0.6))


def _pick_record_signer(members: list[dict[str, Any]]) -> dict[str, Any] | None:
    """同一条记录内可能有多行签名（OCR 写法略有差异），按累计置信度选一个代表姓名。"""
    totals: dict[str, dict[str, Any]] = {}
    for signer in members:
        name = str(signer.get("name") or "")
        box = signer.get("bbox")
        if not name or not box or len(box) != 4:
            continue
        score = float(signer.get("score") or 0.0)
        cy = (float(box[1]) + float(box[3])) / 2
        item = totals.get(name)
        if item is None:
            item = {"name": name, "total": 0.0, "best_score": -1.0, "earliest": cy, "best": signer}
            totals[name] = item
        item["total"] += score
        if score > item["best_score"]:
            item["best_score"] = score
            item["best"] = signer
        if cy < item["earliest"]:
            item["earliest"] = cy
    if not totals:
        return None
    best = max(totals.values(), key=lambda it: (round(it["total"], 4), it["best_score"], -it["earliest"]))
    return {"name": best["name"], "score": round(best["best_score"], 3)}


def _extract_record_signers(
    words: list[Any],
    row_signers: list[dict[str, Any]],
    header_bottom: float,
    page_width: float,
    page_height: float,
) -> list[dict[str, Any]]:
    """按左侧时间列（或产后观察的“15分钟/1小时”）把页面切成记录，每条记录只保留一个代表签名。

    待产记录、产程观察、危重单等常把一条记录的内容分成多行，每行都签同一个护士（OCR 写法略有差异）；
    一条记录从左侧时间标记开始，直到下一条记录的时间标记。记录签名覆盖该记录全部纵向范围，
    证据命中记录内任意一行都能归属到这条记录的护士。
    """
    if not row_signers:
        return []
    centers: list[float] = []
    date_centers: list[float] = []
    for word in words:
        text = re.sub(r"\s+", "", str(word[4] or ""))
        x0, y0, x1, y1 = float(word[0]), float(word[1]), float(word[2]), float(word[3])
        if (x0 + x1) / 2 > page_width * _MARKER_X_RATIO:
            continue
        if y0 < header_bottom - 1.0 or y1 > page_height - 18.0:
            continue
        if _TIME_MARKER_RE.match(text) or _DURATION_MARKER_RE.match(text) or _is_valid_glued_datetime_marker(text):
            centers.append((y0 + y1) / 2)
        elif _is_valid_date_marker(text):
            date_centers.append((y0 + y1) / 2)
    # 仅有日期列而无时分列的评估单/护理单，回退按日期行划分多行记录范围
    if not centers and date_centers:
        centers = date_centers
    centers.sort()
    markers: list[float] = []
    for cy in centers:
        if markers and abs(cy - markers[-1]) <= 6.0:
            continue
        markers.append(cy)
    if not markers:
        return []
    tol = _marker_center_tolerance(markers)
    boundaries = [cy - tol for cy in markers]
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for signer in row_signers:
        box = signer.get("bbox")
        if not box or len(box) != 4:
            continue
        cy = (float(box[1]) + float(box[3])) / 2
        idx = -1
        for i, boundary in enumerate(boundaries):
            if cy >= boundary:
                idx = i
            else:
                break
        groups[idx].append(signer)
    records: list[dict[str, Any]] = []
    for idx in sorted(groups):
        members = groups[idx]
        rep = _pick_record_signer(members)
        if not rep:
            continue
        if idx < 0:
            # 第一处时间标记之前：上一条记录跨页延续到本页的部分
            start = header_bottom
            end = boundaries[0]
        else:
            start = max(header_bottom, boundaries[idx])
            end = boundaries[idx + 1] if idx + 1 < len(boundaries) else page_height
        if end <= start:
            continue
        x0 = min(float(s["bbox"][0]) for s in members)
        x1 = max(float(s["bbox"][2]) for s in members)
        records.append(
            {
                "name": rep["name"],
                "score": rep["score"],
                "bbox": [round(x0, 2), round(start, 2), round(x1, 2), round(end, 2)],
                "role": "row",
                "source": "row",
                "record": True,
            }
        )
    return records


def _extract_page_signers(pdf_path: Path, page_index: int, engine: Any) -> dict[str, Any]:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    try:
        if not (1 <= page_index <= len(doc)):
            return {"row_signers": [], "record_signers": [], "bottom_signers": []}
        page = doc[page_index - 1]
        words = page.get_text("words")
        page_width, page_height = float(page.rect.width), float(page.rect.height)
    finally:
        doc.close()
    row_headers: list[Any] = []
    for word in words:
        text = re.sub(r"\s+", "", str(word[4] or ""))
        if text not in _ROW_HEADER_TEXTS:
            continue
        if float(word[0]) < page_width * 0.5 or float(word[1]) > page_height * 0.88:
            continue
        y_center = (float(word[1]) + float(word[3])) / 2
        peers = [
            other
            for other in words
            if re.sub(r"\s+", "", str(other[4] or ""))
            and abs((float(other[1]) + float(other[3])) / 2 - y_center) < 9
            and float(other[0]) < float(word[0]) - 5
        ]
        if peers:
            row_headers.append(word)
    row_headers = _dedupe_words(row_headers)
    header_bottom = max((float(word[3]) for word in row_headers), default=0.0)

    row_signers: list[dict[str, Any]] = []
    image = None
    scale = 1.0
    if row_headers:
        image, _pw, _ph = _render_page_image(pdf_path, page_index)
        scale = image.width / max(page_width, 1.0)
        for header in row_headers:
            crop_x0 = max(0.0, float(header[0]) - 15.0)
            crop_x1 = min(page_width, float(header[2]) + 25.0)
            crop_y0 = min(page_height, float(header[3]) + 1.0)
            crop_y1 = max(crop_y0 + 1.0, page_height - 18.0)
            px0, py0 = int(crop_x0 * scale), int(crop_y0 * scale)
            px1, py1 = min(image.width, int(crop_x1 * scale)), min(image.height, int(crop_y1 * scale))
            if px1 - px0 < 8 or py1 - py0 < 8:
                continue
            strip = image.crop((px0, py0, px1, py1))
            for line in _ocr_image_lines(engine, strip):
                name = line["text"]
                if not _is_name_text(name) or line["score"] < 0.35:
                    continue
                bx0, by0, bx1, by1 = line["bbox"]
                abs_x0, abs_x1 = (px0 + bx0) / scale, (px0 + bx1) / scale
                abs_center_x = (abs_x0 + abs_x1) / 2
                # 只接受落在签名列范围内的文字，排除裁剪带到的相邻列文字
                if not (float(header[0]) - 12.0 <= abs_center_x <= float(header[2]) + 32.0):
                    continue
                row_signers.append(
                    {
                        "name": name,
                        "score": round(float(line["score"]), 3),
                        "bbox": [
                            round(abs_x0, 2),
                            round((py0 + by0) / scale, 2),
                            round(abs_x1, 2),
                            round((py0 + by1) / scale, 2),
                        ],
                        "role": "row",
                        "source": "row",
                    }
                )
        row_signers = _dedupe_signers(row_signers)
    record_signers = _extract_record_signers(words, row_signers, header_bottom, page_width, page_height)
    if image is None:
        image, _pw, _ph = _render_page_image(pdf_path, page_index)
        scale = image.width / max(page_width, 1.0)
    bottom_signers = _extract_bottom_signers(engine, image, scale, words, page_width, page_height)
    return {
        "row_signers": row_signers,
        "record_signers": record_signers,
        "bottom_signers": bottom_signers,
        "page_width": page_width,
        "page_height": page_height,
    }


def _signature_cache_file(paths: V8Paths, document_id: int) -> Path:
    return paths.working_dir / "signatures" / f"doc_{document_id}.json"


def _load_signature_cache(paths: V8Paths, document_id: int, pdf_path: Path) -> dict[str, Any]:
    stat = pdf_path.stat()
    path = _signature_cache_file(paths, document_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and data.get("version") == SIGNATURE_CACHE_VERSION
            and int(data.get("source_mtime_ns") or 0) == stat.st_mtime_ns
            and int(data.get("source_size") or 0) == stat.st_size
        ):
            data.setdefault("pages", {})
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {
        "version": SIGNATURE_CACHE_VERSION,
        "document_id": document_id,
        "source_mtime_ns": stat.st_mtime_ns,
        "source_size": stat.st_size,
        "pages": {},
    }


def _save_signature_cache(paths: V8Paths, document_id: int, data: dict[str, Any]) -> None:
    path = _signature_cache_file(paths, document_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def get_page_signers(
    paths: V8Paths,
    store: V8Store,
    document_id: int,
    page_index: int,
    *,
    refresh: bool = False,
    memory: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """获取文书指定页的签名责任人（行签名列 + 底部签名），带磁盘缓存与单次请求内存缓存。"""
    page_index = max(1, int(page_index or 1))
    key = (int(document_id), page_index)
    if memory is not None and key in memory and not refresh:
        return memory[key]
    doc = store.get_document(int(document_id))
    if doc is None:
        result = {"row_signers": [], "bottom_signers": [], "ocr_error": "文书不存在"}
        if memory is not None:
            memory[key] = result
        return result
    pdf_path = _document_pdf_path(paths, doc)
    if pdf_path is None:
        result = {"row_signers": [], "bottom_signers": [], "ocr_error": "原始 PDF 不存在"}
        if memory is not None:
            memory[key] = result
        return result
    page_key = str(page_index)
    with _SIGNATURE_CACHE_LOCK:
        cache = _load_signature_cache(paths, int(document_id), pdf_path)
        # 识别失败（引擎未就绪、单次异常）不是识别结论：旧版曾把失败结果写进缓存，这里一律忽略并重新识别
        if not refresh and page_key in cache.get("pages", {}) and not cache["pages"][page_key].get("ocr_error"):
            result = cache["pages"][page_key]
            if "page_height" not in result or "page_width" not in result:
                try:
                    _img, pw, ph = _render_page_image(pdf_path, page_index)
                    result["page_width"], result["page_height"] = pw, ph
                except Exception:  # noqa: BLE001
                    result["page_width"], result["page_height"] = 0.0, 0.0
            if memory is not None:
                memory[key] = result
            return result
        engine = _get_ocr_engine()
        if engine is None:
            result = {"row_signers": [], "bottom_signers": [], "ocr_error": "未安装或无法初始化 RapidOCR"}
        else:
            try:
                with _OCR_LOCK:
                    result = _extract_page_signers(pdf_path, page_index, engine)
            except Exception as exc:  # noqa: BLE001
                result = {"row_signers": [], "bottom_signers": [], "ocr_error": f"签名 OCR 失败：{type(exc).__name__}: {exc}"}
        if not result.get("ocr_error"):
            cache.setdefault("pages", {})[page_key] = result
            _save_signature_cache(paths, int(document_id), cache)
    if memory is not None:
        memory[key] = result
    return result


# ------------------------------------------------------------------ 证据命中与签名匹配

def _row_group_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in items:
        box = item.get("bbox")
        if not box or len(box) != 4:
            continue
        mid = (float(box[1]) + float(box[3])) / 2
        height = max(float(box[3]) - float(box[1]), 0.004)
        row = next((r for r in rows if abs(r["mid"] - mid) <= max(height, r["h"]) * 0.6), None)
        if row is None:
            row = {"mid": mid, "h": height, "items": []}
            rows.append(row)
        row["items"].append(item)
        row["h"] = max(row["h"], height)
    return rows


def _header_only_tokens(tokens: list[str], core: str) -> bool:
    if not tokens or re.search(r"\d", core):
        return False
    has_label = any(any(word == tk or word in tk for word in _TABLE_HEADER_WORDS) for tk in tokens)
    return has_label and all(len(tk) <= 14 for tk in tokens)


def _table_row_group_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把同一表格行内上下略错位的文字块（如日期列略高于时间列）合并为一行，用于跨列证据匹配。"""
    rows: list[dict[str, Any]] = []
    ordered = sorted(items, key=lambda it: ((float(it["bbox"][1]) + float(it["bbox"][3])) / 2, float(it["bbox"][0])))
    for item in ordered:
        box = item["bbox"]
        mid = (float(box[1]) + float(box[3])) / 2
        height = max(float(box[3]) - float(box[1]), 0.004)
        row = next((r for r in rows if abs(r["mid"] - mid) <= max(height, r["h"]) * 1.15), None)
        if row is None:
            row = {"mid": mid, "h": height, "items": [], "mid_sum": 0.0}
            rows.append(row)
        row["items"].append(item)
        row["mid_sum"] += mid
        row["mid"] = row["mid_sum"] / len(row["items"])
        row["h"] = max(row["h"], height)
    return rows


def _row_reading_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按表格列从左到右、同一列内从上到下排序，尽量还原表格单元格原文顺序。"""
    ordered = sorted(items, key=lambda it: (float(it["bbox"][0]), float(it["bbox"][1])))
    columns: list[list[dict[str, Any]]] = []
    for item in ordered:
        x0 = float(item["bbox"][0])
        if columns and x0 - float(columns[-1][0]["bbox"][0]) <= 0.03:
            columns[-1].append(item)
        else:
            columns.append([item])
    out: list[dict[str, Any]] = []
    for column in columns:
        out.extend(sorted(column, key=lambda it: (float(it["bbox"][1]), float(it["bbox"][0]))))
    return out


def _strip_leading_date(core: str) -> str:
    """去掉证据开头只印在首行的日期（如“2026.1 2.23 08:00 ...”中跨行的日期单元格）。"""
    parts = core.split()
    for count in (1, 2):
        if len(parts) <= count:
            break
        if _LEADING_DATE_RE.match("".join(parts[:count])):
            return " ".join(parts[count:])
    return core


def _split_glued_datetime(core: str) -> list[str]:
    """拆开粘连的“日期+时间”（如 2026-12-0113:04），还原表格相邻单元格之间的空格边界。"""
    match = _GLUED_DATETIME_RE.match(core)
    if not match:
        return []
    head, digits, minutes, tail = match.groups()
    out: list[str] = []
    for day_len in (2, 1):
        hour = digits[day_len:]
        if day_len > len(digits) or len(hour) not in (1, 2):
            continue
        if not 1 <= int(digits[:day_len]) <= 31 or int(hour) > 23:
            continue
        out.append(f"{head}{digits[:day_len]} {hour}:{minutes}{tail}")
    return out


def _evidence_variants(core: str) -> list[str]:
    """证据的排版容错变体：跨行日期只印在首行、日期与时间粘连等文字提取差异。"""
    variants: list[str] = []

    def add(value: str) -> None:
        if value and value != core and value not in variants:
            variants.append(value)

    stripped = _strip_leading_date(core)
    add(stripped)
    for base in (core, stripped):
        if not base:
            continue
        for alt in _split_glued_datetime(base):
            add(alt)
            add(_strip_leading_date(alt))
        parts = re.split(r"([|｜])", base)
        for i, part in enumerate(parts):
            if not part or part in ("|", "｜"):
                continue
            split = _split_glued_datetime(part)
            if split:
                add("".join(parts[:i] + [split[0]] + parts[i + 1 :]))
    # 证据“日期时间 + 备注”连写、但表格中二者之间还隔着胎心/宫缩等数值列时，按单元格分别匹配。
    for base in list(variants) + [core]:
        match = _DATETIME_PREFIX_RE.match(base)
        if match:
            add(f"{match.group(1)}|{match.group(2)}")
    return variants


def _finding_hit_blocks(blocks: list[dict[str, Any]], finding: dict[str, Any]) -> list[dict[str, Any]]:
    """按问题证据匹配页面文字块，返回命中块（用于把问题定位到具体记录行）。

    优先沿用严格规则：整段证据必须落在同一行且命中行唯一。找不到时再按表格行（允许同一行各列
    上下错位、单元格多行）和相邻行拼接匹配，支持跨多行的备注/护理记录，以及被拆到两行的日期。
    重复出现或存在多种匹配时不猜测，返回空。
    """
    out: list[dict[str, Any]] = []
    if not blocks:
        return out
    raw = str(finding.get("evidence") or "").strip()
    if not raw:
        return out
    indexed: list[tuple[int, dict[str, Any], str, list[float]]] = []
    for idx, block in enumerate(blocks):
        text = str(block.get("text") or "")
        bbox = block.get("bbox")
        if not text or not isinstance(bbox, list) or len(bbox) != 4:
            continue
        try:
            box = [float(v) for v in bbox]
        except (TypeError, ValueError):
            continue
        indexed.append((idx, block, normalize_quote(text), box))
    if not indexed:
        return out
    items = [{"idx": idx, "block": block, "norm": norm, "bbox": box} for idx, block, norm, box in indexed if norm]
    if not items:
        return out

    def build_rows(grouped: list[dict[str, Any]], *, reading: bool) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for row in grouped:
            row_items = _row_reading_items(row["items"]) if reading else sorted(row["items"], key=lambda it: it["bbox"][0])
            joined = normalize_quote("|".join(it["norm"] for it in row_items))
            if joined:
                rows.append({"mid": row["mid"], "items": row_items, "joined": joined})
        rows.sort(key=lambda r: r["mid"])
        return rows

    strict_rows = build_rows(_row_group_items(items), reading=False)
    table_rows = build_rows(_table_row_group_items(items), reading=True)

    def anchor_tier(span_rows: list[dict[str, Any]], tokens: list[str], quote: str, *, pipe: bool) -> int:
        """证据开头在候选首行中的锚定程度：2=位于首行开头，1=位于首行内，0=不在首行。"""
        if not span_rows:
            return 0
        first = span_rows[0]["joined"]
        if pipe:
            if not tokens:
                return 0
            if first.startswith(tokens[0]):
                return 2
            return 1 if contains_quote(first, tokens[0]) else 0
        if first.startswith(quote) or (len(first) >= 2 and quote.startswith(first)):
            return 2
        return 1 if find_quote(first, quote[: min(len(quote), 8)]) >= 0 else 0

    def match_rows(rows: list[dict[str, Any]], tokens: list[str], quote: str, *, pipe: bool) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        if pipe:
            return [([r], r["items"]) for r in rows if all(contains_quote(r["joined"], tk) for tk in tokens)]
        return [([r], r["items"]) for r in rows if contains_quote(r["joined"], quote)]

    def match_spans(rows: list[dict[str, Any]], tokens: list[str], quote: str, *, pipe: bool) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        def ok(text: str) -> bool:
            if pipe:
                return all(contains_quote(text, tk) for tk in tokens)
            return contains_quote(text, quote)

        spans: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        n = len(rows)
        for i in range(n):
            for j in range(i + 1, n):
                joined = normalize_quote("|".join(r["joined"] for r in rows[i : j + 1]))
                if not ok(joined):
                    continue
                if j - i >= 2:
                    left = normalize_quote("|".join(r["joined"] for r in rows[i:j]))
                    right = normalize_quote("|".join(r["joined"] for r in rows[i + 1 : j + 1]))
                    if ok(left) or ok(right):
                        continue
                spans.append((rows[i : j + 1], [it for r in rows[i : j + 1] for it in r["items"]]))
        return spans

    def judge(cands: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]], tokens: list[str], quote: str, *, pipe: bool) -> tuple[str, list[dict[str, Any]]]:
        """唯一命中 / 多种匹配（不猜测）/ 未找到；重复文本被证据开头锚定到唯一候选时仍可区分。"""
        if not cands:
            return "none", []
        if len(cands) == 1:
            return "hit", cands[0][1]
        tiers = [anchor_tier(span_rows, tokens, quote, pipe=pipe) for span_rows, _ in cands]
        best = max(tiers)
        if best > 0:
            kept = [items for (_, items), tier in zip(cands, tiers, strict=False) if tier == best]
            if len(kept) == 1:
                return "hit", kept[0]
        return "ambiguous", []

    def search(tokens: list[str], quote: str, *, pipe: bool) -> tuple[str, list[dict[str, Any]]]:
        for cands in (
            match_rows(strict_rows, tokens, quote, pipe=pipe),
            match_rows(table_rows, tokens, quote, pipe=pipe),
            match_spans(table_rows, tokens, quote, pipe=pipe),
        ):
            state, items = judge(cands, tokens, quote, pipe=pipe)
            if state != "none":
                return state, items
        return "none", []

    def locate_quote(tokens: list[str], core: str, *, pipe: bool) -> list[list[dict[str, Any]]] | None:
        """返回命中候选（每个候选是一组文字块）；None 表示本段证据在页面中找不到。"""
        quote = tokens[0] if tokens else normalize_quote(core)
        if not quote:
            return None
        state, items = search(tokens, quote, pipe=pipe)
        if state == "hit":
            return [items]
        if state == "ambiguous":
            return []
        for alt in _evidence_variants(core):
            alt_tokens = [normalize_quote(t) for t in re.split(r"[|｜]", alt) if normalize_quote(t)]
            alt_pipe = len(alt_tokens) >= 2
            alt_quote = alt_tokens[0] if alt_tokens else normalize_quote(alt)
            if not alt_quote or alt_quote == quote:
                continue
            state, items = search(alt_tokens, alt_quote, pipe=alt_pipe)
            if state == "hit":
                return [items]
            if state == "ambiguous":
                return []
        return None

    seen: set[int] = set()
    for raw_seg in re.split(r"[；;\n]+", raw):
        core = _strip_evidence_citations(raw_seg)
        if not core:
            continue
        tokens = [normalize_quote(t) for t in re.split(r"[|｜]", core) if normalize_quote(t)]
        if _header_only_tokens(tokens, core) or len(_norm_text(core)) < 2:
            return []
        hits = locate_quote(tokens, core, pipe=len(tokens) >= 2)
        if hits is None:
            if not finding.get("document_id"):
                continue  # 跨文书的另一段证据可来自其他页
            return []
        if not hits:
            return []
        for row_items in hits:
            for it in row_items:
                if it["idx"] in seen:
                    continue
                seen.add(it["idx"])
                out.append(it["block"])
    return out


def _primary_bottom_signer(bottom_signers: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not bottom_signers:
        return None
    ordered = sorted(
        bottom_signers,
        key=lambda s: (
            _BOTTOM_ROLE_PRIORITY.get(str(s.get("role") or ""), 99),
            float(s["bbox"][1]) if s.get("bbox") else 0.0,
            float(s["bbox"][0]) if s.get("bbox") else 0.0,
        ),
    )
    return ordered[0]


def _signer_from_row_hits(row_signers: list[dict[str, Any]], hit_blocks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """按证据命中的文字块匹配记录签名；定位不到记录或跨多个不同签名时返回 None，不猜测责任人。"""
    if not row_signers or not hit_blocks:
        return None
    confirmed: dict[str, dict[str, Any]] = {}
    for hit in hit_blocks:
        box = hit["bbox"]
        mid = (box[1] + box[3]) / 2
        # 记录级签名覆盖整条记录（多行内容同一护士）；逐行签名要求中心在同一行附近。
        candidates = []
        for signer in row_signers:
            sb = signer["bbox"]
            if signer.get("record"):
                if sb[1] - 0.5 <= mid <= sb[3] + 0.5:
                    candidates.append(signer)
            else:
                tolerance = max(8.0, min(14.0, 0.75 * max(box[3] - box[1], sb[3] - sb[1])))
                if abs((sb[1] + sb[3]) / 2 - mid) <= tolerance:
                    candidates.append(signer)
        if not candidates:
            return None
        for signer in candidates:
            confirmed[signer["name"]] = signer
    return next(iter(confirmed.values())) if len(confirmed) == 1 else None


def _pending_signer_info() -> dict[str, Any]:
    """证据无法定位到记录行时的结果：保留为待人工确认，不猜测具体护士。"""
    return {"name": PENDING_SIGNER, "score": 0.0, "source": SOURCE_UNLOCATED, "role": ""}


def _hit_blocks_in_page_points(hit_blocks: list[dict[str, Any]], page_signers: dict[str, Any]) -> list[dict[str, Any]]:
    """把数据库中的 blocks.bbox（0~1 归一化坐标）换算为签名 bbox 使用的 PDF 点坐标。"""
    if not hit_blocks:
        return []
    page_width = float(page_signers.get("page_width") or 0.0)
    page_height = float(page_signers.get("page_height") or 0.0)
    if page_width <= 0 or page_height <= 0:
        return []
    converted: list[dict[str, Any]] = []
    for block in hit_blocks:
        box = block.get("bbox")
        if isinstance(box, list) and len(box) == 4:
            try:
                nums = [float(v) for v in box]
            except (TypeError, ValueError):
                nums = []
            if len(nums) == 4 and max(abs(v) for v in nums) <= 1.5:
                box = [nums[0] * page_width, nums[1] * page_height, nums[2] * page_width, nums[3] * page_height]
        converted.append({**block, "bbox": box})
    return converted


def _locate_row_signer(
    store: V8Store,
    page_signers: dict[str, Any],
    document_id: int,
    page_index: int,
    finding: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any] | None:
    page = store.get_page(int(document_id), int(page_index))
    blocks = page.get("blocks") if page else []
    hit_blocks = _hit_blocks_in_page_points(_finding_hit_blocks(blocks or [], finding), page_signers)
    signers = page_signers.get("record_signers") or page_signers.get("row_signers") or []
    row = _signer_from_row_hits(signers, hit_blocks)
    if not row:
        return None
    return {"name": row["name"], "score": row.get("score", 0.0), "source": source, "role": row.get("role") or "row"}


def _header_first_record_signer(
    paths: V8Paths, store: V8Store, doc: dict[str, Any], finding: dict[str, Any], page_memory: dict[tuple[int, int], dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """待产记录表头（诊断、生育史、入院生命体征等）由下方第一条胎心记录的签名者填写（护士长确认的口径）。"""
    evidence = normalize_quote(str(finding.get("evidence") or ""))
    if str(doc.get("doc_type") or "").upper() != "DC" or len(evidence) < 4:
        return None
    lines = str((store.get_page(int(doc["id"]), 1) or {}).get("text") or "").splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith("|")), None)
    if start is None or not contains_quote(normalize_quote(" ".join(lines[:start])), evidence):
        return None
    headers = [c.strip() for c in lines[start].strip()[1:-1].split("|")]
    column = next((i for i, h in enumerate(headers) if "胎心" in h), None)
    if column is None:
        return None
    for line in lines[start + 1:]:
        cells = [c.strip() for c in line.strip()[1:-1].split("|")] if line.startswith("|") else []
        if column < len(cells) and re.search(r"\d{2,3}", cells[column]):
            signers = get_page_signers(paths, store, int(doc["id"]), 1, memory=page_memory)
            return _locate_row_signer(store, signers, int(doc["id"]), 1, {"evidence": line}, source="header_first_record")
    return None


def resolve_finding_signer(
    paths: V8Paths,
    store: V8Store,
    finding: dict[str, Any],
    *,
    page_memory: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """识别一个问题对应的责任人签名。返回 name/score/source/role/confidence 等。"""
    document_id = finding.get("document_id")
    if not document_id:
        related = finding.get("related_docs")
        if not isinstance(related, list):
            try:
                related = json.loads(str(finding.get("related_docs_json") or "[]"))
            except ValueError:
                related = []
        had_signers = False
        matches: dict[str, dict[str, Any]] = {}
        unresolved = False
        for item in related:
            doc_id = item.get("document_id") if isinstance(item, dict) else None
            if not doc_id:
                continue
            if not item.get("page"):
                unresolved = True
                continue
            page_no = int(item["page"])
            signers = get_page_signers(paths, store, int(doc_id), page_no, memory=page_memory)
            row_signers = signers.get("row_signers") or []
            bottom_signers = signers.get("bottom_signers") or []
            if not row_signers and not bottom_signers:
                continue
            had_signers = True
            if row_signers:
                row_info = _locate_row_signer(store, signers, int(doc_id), page_no, finding, source="cross_doc_row")
                if row_info:
                    matches[row_info["name"]] = row_info
                else:
                    unresolved = True
                # 有行签名但证据未命中具体记录行：不猜测，继续核对其他相关文书
                continue
            bottom = _primary_bottom_signer(bottom_signers)
            if bottom:
                page = store.get_page(int(doc_id), page_no)
                blocks = page.get("blocks") if page else []
                if not _finding_hit_blocks(blocks or [], finding):
                    # 跨文书无法确认证据出自该文书时，不直接采用该文书的底部签名
                    unresolved = True
                    continue
                matches[bottom["name"]] = {"name": bottom["name"], "score": bottom.get("score", 0.0), "source": "cross_doc_bottom", "role": bottom.get("role") or "bottom"}
        if len(matches) == 1 and not unresolved:
            return next(iter(matches.values()))
        if had_signers:
            return _pending_signer_info()
        return {"name": UNKNOWN_SIGNER, "score": 0.0, "source": "unknown", "role": ""}

    doc = store.get_document(int(document_id))
    if doc is None:
        return {"name": UNKNOWN_SIGNER, "score": 0.0, "source": "unknown", "role": ""}
    page_index = max(1, int(finding.get("page_index") or 1))
    page_signers = get_page_signers(paths, store, int(document_id), page_index, memory=page_memory)
    row_signers = page_signers.get("row_signers") or []
    bottom_signers = page_signers.get("bottom_signers") or []
    if row_signers:
        row_info = _locate_row_signer(store, page_signers, int(document_id), page_index, finding, source="row")
        if row_info:
            return row_info
        header_info = _header_first_record_signer(paths, store, doc, finding, page_memory)
        if header_info:
            return header_info
        # 页面按行签名，但证据定位不到具体记录行：保留为待人工确认，不再按出现次数/底部签名兜底猜测
        return _pending_signer_info()
    bottom = _primary_bottom_signer(bottom_signers)
    if bottom:
        return {"name": bottom["name"], "score": bottom.get("score", 0.0), "source": "bottom", "role": bottom.get("role") or "bottom"}
    return {"name": UNKNOWN_SIGNER, "score": 0.0, "source": "unknown", "role": ""}


# ------------------------------------------------------------------ 护士名单匹配

def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[lb]


def _roster_nurse_for(raw_name: str, nurses: list[dict[str, Any]]) -> dict[str, Any] | None:
    key = _norm_text(raw_name)
    if not key:
        return None
    for nurse in nurses:
        name = str(nurse.get("name") or "").strip()
        if name and _norm_text(name) == key:
            return nurse
    for nurse in nurses:
        name = str(nurse.get("name") or "").strip()
        if not name:
            continue
        if any(_norm_text(alias) == key for alias in (nurse.get("aliases") or [])):
            return nurse
    return None


def _resolve_combined_roster_splits(ocr: str, nurses: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any], str, str]]:
    """识别可拆分为名单中两位不同护士的连写/分隔双人签名。"""
    key = _norm_text(ocr)
    if not key:
        return []
    resolved: list[tuple[dict[str, Any], dict[str, Any], str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    sep_parts = [p.strip() for p in re.split(r"[\s、,/／+＋&＆]+", ocr) if p.strip()]
    candidate_splits: list[tuple[str, str]] = []
    if len(sep_parts) == 2:
        candidate_splits.append((sep_parts[0], sep_parts[1]))
    elif len(key) == 5 and _is_name_text(ocr, allow_combined=True):
        candidate_splits.extend((left, right) for left, right, _ratio in _combined_name_cuts(ocr))
    elif 4 <= len(key) <= 8:
        for cut in range(2, len(key) - 1):
            left, right = key[:cut], key[cut:]
            if _is_name_text(left) and _is_name_text(right):
                candidate_splits.append((left, right))
    for left, right in candidate_splits:
        left_nurse = _roster_nurse_for(left, nurses)
        right_nurse = _roster_nurse_for(right, nurses)
        if not left_nurse or not right_nurse:
            continue
        left_key = _norm_text(left_nurse.get("name"))
        right_key = _norm_text(right_nurse.get("name"))
        if not left_key or not right_key or left_key == right_key:
            continue
        pair_key = (left_key, right_key)
        if pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)
        resolved.append((left_nurse, right_nurse, left, right))
    return resolved


def match_signer_to_roster(raw_name: str, nurses: list[dict[str, Any]]) -> dict[str, Any]:
    """把 OCR 识别出的签名姓名与护士名单比对。

    匹配优先级：名单姓名精确匹配 > 连写/分隔双签名人工确认（即使历史误存为单人别名也不得自动归人） > 已确认别名匹配 > 3 字及以上唯一相近姓名（1 字之差）自动模糊匹配；
    2 字短姓名 1 字之差（相似度仅 0.5，易误配为不同护士如“李敏/张伟”→“张敏”）不自动归人，返回 ambiguous 供护士长确认；
    连写双签名必须两边都能命中名单且拆法唯一才给出两位候选人供人工确认，不能直接精确导出；
    若存在多个相近姓名则返回 ambiguous 由护士长选择；无相近姓名返回 unmatched。
    返回字段：status / signer（最终责任人姓名）/ nurse_id / ocr_name / candidates / match_note。
    """
    ocr = str(raw_name or "").strip() or UNKNOWN_SIGNER
    base = {"status": MATCH_UNKNOWN, "signer": ocr, "nurse_id": None, "ocr_name": ocr, "candidates": [], "match_note": "", "combined_signer": False}
    if ocr == PENDING_SIGNER:
        return {**base, "status": MATCH_UNLOCATED, "signer": PENDING_SIGNER}
    if ocr == UNKNOWN_SIGNER:
        return base
    key = _norm_text(ocr)
    if not key:
        return {**base, "status": MATCH_UNMATCHED}
    for nurse in nurses:
        name = str(nurse.get("name") or "").strip()
        if name and _norm_text(name) == key:
            return {**base, "status": MATCH_EXACT, "signer": name, "nurse_id": int(nurse.get("id") or 0) or None}
    combined_resolved = _resolve_combined_roster_splits(ocr, nurses)
    if len(combined_resolved) == 1:
        left_nurse, right_nurse, _left, _right = combined_resolved[0]
        names = [str(left_nurse.get("name") or ""), str(right_nurse.get("name") or "")]
        candidates = [
            {"id": int(n.get("id") or 0), "name": str(n.get("name") or ""), "distance": 0, "score": 1.0}
            for n in (left_nurse, right_nurse)
        ]
        return {
            **base,
            "status": MATCH_AMBIGUOUS,
            "combined_signer": True,
            "candidates": candidates,
            "match_note": f"OCR 识别为“{ocr}”，疑似连写双签名（{'、'.join(names)}），请确认本条问题实际责任人",
        }
    if len(combined_resolved) > 1:
        seen_ids: set[tuple[str, str]] = set()
        candidates = []
        split_labels = []
        for left_nurse, right_nurse, left, right in combined_resolved:
            split_labels.append(f"{left}+{right}")
            for nurse in (left_nurse, right_nurse):
                marker = (str(nurse.get("id") or ""), str(nurse.get("name") or ""))
                if marker in seen_ids:
                    continue
                seen_ids.add(marker)
                candidates.append(
                    {"id": int(nurse.get("id") or 0), "name": str(nurse.get("name") or ""), "distance": 0, "score": 1.0}
                )
        return {
            **base,
            "status": MATCH_AMBIGUOUS,
            "combined_signer": True,
            "candidates": candidates,
            "match_note": f"OCR 识别为“{ocr}”，存在多种名单拆分可能（{'、'.join(split_labels)}），请确认对应护士",
        }
    for nurse in nurses:
        name = str(nurse.get("name") or "").strip()
        if not name:
            continue
        if any(_norm_text(alias) == key for alias in (nurse.get("aliases") or [])):
            return {
                **base,
                "status": MATCH_ALIAS,
                "signer": name,
                "nurse_id": int(nurse.get("id") or 0) or None,
                "match_note": f"OCR 识别为“{ocr}”，已按确认过的对应关系匹配到名单“{name}”",
            }
    if len(key) == 5 and _is_name_text(ocr, allow_combined=True):
        return {
            **base,
            "status": MATCH_UNMATCHED,
            "combined_signer": True,
            "match_note": f"OCR 识别为“{ocr}”，未能可靠拆分为名单中的两位签名护士，请人工确认责任人",
        }
    scored: list[dict[str, Any]] = []
    for nurse in nurses:
        name = str(nurse.get("name") or "").strip()
        if not name:
            continue
        nurse_key = _norm_text(name)
        if len(key) > 4 or len(nurse_key) > 4:
            continue
        max_len = max(len(key), len(nurse_key))
        if max_len < 2:
            continue
        dist = _edit_distance(key, nurse_key)
        if dist <= 1:
            scored.append(
                {
                    "id": int(nurse.get("id") or 0),
                    "name": name,
                    "distance": dist,
                    "score": round(1 - dist / max_len, 3),
                }
            )
    scored.sort(key=lambda c: (c["distance"], -c["score"], c["id"]))
    if len(scored) == 1:
        cand = scored[0]
        if min(len(key), len(_norm_text(cand["name"]))) < 3:
            return {
                **base,
                "status": MATCH_AMBIGUOUS,
                "candidates": scored,
                "match_note": f"OCR 识别为“{ocr}”，与名单“{cand['name']}”为短姓名 1 字之差，需人工确认对应护士",
            }
        return {
            **base,
            "status": MATCH_FUZZY,
            "signer": cand["name"],
            "nurse_id": cand["id"] or None,
            "candidates": scored,
            "match_note": f"OCR 识别为“{ocr}”，与名单“{cand['name']}”仅 1 字之差，已按相近姓名匹配",
        }
    if len(scored) > 1:
        return {
            **base,
            "status": MATCH_AMBIGUOUS,
            "candidates": scored,
            "match_note": f"OCR 识别为“{ocr}”，名单中有 {len(scored)} 个相近姓名，请确认对应护士",
        }
    return {**base, "status": MATCH_UNMATCHED}


# ------------------------------------------------------------------ 预览与归组

_STATUS_TIME_LABELS = {"accepted": "确认时间", "dismissed": "忽略时间", "pending": "生成时间"}


def _finding_status_time(finding: dict[str, Any]) -> str:
    """问题状态最近一次变更时间（已确认问题即确认时间）；旧库无该字段时退回创建时间。"""
    return str(finding.get("status_updated_at") or finding.get("created_at") or "")


def _status_time_label(status: Any) -> str:
    return _STATUS_TIME_LABELS.get(str(status or "pending"), "状态时间")


def _format_status_time(value: Any) -> str:
    return str(value or "").replace("T", " ").strip()[:19]


def _finding_dto(store: V8Store, finding: dict[str, Any], signer_info: dict[str, Any] | None = None) -> dict[str, Any]:
    case_id = int(finding.get("case_id") or 0)
    case = store.get_case(case_id) if case_id else None
    doc_id = finding.get("document_id")
    doc = store.get_document(int(doc_id)) if doc_id else None
    doc_type = str((doc or {}).get("doc_type") or "")
    # 文书改名后，问题正文和关联位置都应跟随当前文书名称，而不是历史快照
    current_doc_title = str((doc or {}).get("title") or "").strip()
    related_docs: list[dict[str, Any]] = []
    for raw_rel in finding.get("related_docs") or []:
        if not isinstance(raw_rel, dict):
            continue
        rel = dict(raw_rel)
        rel_id = rel.get("document_id")
        if rel_id:
            current_rel = store.get_document(int(rel_id))
            if current_rel and current_rel.get("title"):
                rel["title"] = current_rel["title"]
        related_docs.append(rel)
    dto: dict[str, Any] = {
        "id": int(finding["id"]),
        "case_id": case_id,
        "case_code": str((case or {}).get("case_code") or ""),
        "patient_name": str((case or {}).get("patient_name") or ""),
        "inpatient_no": str((case or {}).get("inpatient_no") or ""),
        "department": str((case or {}).get("department") or ""),
        "bed_no": str((case or {}).get("bed_no") or ""),
        "admission_date": str((case or {}).get("admission_date") or ""),
        "document_id": int(doc_id) if doc_id else None,
        "document_title": current_doc_title or str(finding.get("document_title") or ""),
        "doc_type": doc_type,
        "doc_type_name": DOC_TYPE_NAMES.get(doc_type, doc_type or "跨文书"),
        "page_index": int(finding.get("page_index") or 1) if doc_id else None,
        "related_docs": related_docs,
        "severity": str(finding.get("severity") or "低"),
        "category": str(finding.get("category") or "其他"),
        "title": str(finding.get("title") or ""),
        "reason": str(finding.get("reason") or ""),
        "suggestion": str(finding.get("suggestion") or ""),
        "evidence": str(finding.get("evidence") or ""),
        "evidence_verified": bool(finding.get("evidence_verified")),
        "status": str(finding.get("status") or "pending"),
        "status_updated_at": str(finding.get("status_updated_at") or ""),
        "created_at": str(finding.get("created_at") or ""),
    }
    if doc_id:
        dto["location"] = f"{dto['document_title']} 第 {dto['page_index']} 页"
    else:
        locations: list[str] = []
        seen_locations: set[tuple[Any, Any]] = set()
        for d in related_docs:
            # 同一文书同一页重复出现才去重；同一文书的第 1、2 页必须全部保留
            key = (d.get("document_id"), d.get("page"))
            if d.get("document_id") is not None:
                if key in seen_locations:
                    continue
                seen_locations.add(key)
            locations.append(f"{d.get('title') or '文书'}" + (f" 第 {d['page']} 页" if d.get("page") else "（页码待核）"))
        dto["location"] = "；".join(locations) or f"{dto['document_title'] or '跨文书'}（页码待核）"
    # 指纹不含可人工调整的责任人；状态、原文、患者和审核批次必须与预览一致。
    # 未再次命中的已确认问题会保留旧 run_id，仍须让上次预览在重审后失效。
    latest = store.last_audit_run(case_id) or {}
    snapshot = json.dumps([finding.get("run_id"), latest.get("id"), latest.get("status"), dto], sort_keys=True, ensure_ascii=False)
    dto["stamp"] = hashlib.sha256(snapshot.encode()).hexdigest()
    assigned_id = finding.get("assigned_nurse_id")
    dto["assigned_nurse_id"] = int(assigned_id) if assigned_id is not None else None
    # 导出时间放在指纹之后，避免单责任人逐份导出或重复打印时让当前预览失效。
    dto["rectification_exported_at"] = str(finding.get("rectification_exported_at") or "")
    if signer_info is not None:
        dto["signer"] = str(signer_info.get("name") or UNKNOWN_SIGNER)
        dto["signer_score"] = float(signer_info.get("score") or 0.0)
        dto["signer_source"] = str(signer_info.get("source") or "unknown")
        dto["signer_role"] = str(signer_info.get("role") or "")
    return dto


def _normalize_statuses(statuses: Any) -> list[str]:
    if not statuses:
        return list(DEFAULT_STATUSES)
    if isinstance(statuses, str):
        statuses = [statuses]
    out: list[str] = []
    for item in statuses:
        value = str(item or "").strip()
        if value in ALLOWED_STATUSES and value not in out:
            out.append(value)
    return out or list(DEFAULT_STATUSES)


def _resolve_finding_match(
    paths: V8Paths,
    store: V8Store,
    finding: dict[str, Any],
    nurses: list[dict[str, Any]],
    nurses_by_id: dict[int, dict[str, Any]],
    *,
    page_memory: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any], str]:
    """解析单条问题当前的责任人归属（持久化手动指定优先，否则按自动识别 + 护士名单匹配）。"""
    assigned_id = finding.get("assigned_nurse_id")
    assigned_nurse = nurses_by_id.get(int(assigned_id)) if assigned_id is not None else None
    if assigned_nurse is not None:
        final_name = str(assigned_nurse.get("name") or "").strip() or UNKNOWN_SIGNER
        signer_info = {"name": final_name, "score": 0.0, "source": SOURCE_MANUAL, "role": "manual"}
        raw_name = ""
        match = {
            "status": MATCH_MANUAL,
            "signer": final_name,
            "nurse_id": int(assigned_nurse["id"]),
            "ocr_name": "",
            "candidates": [],
            "match_note": "",
            "combined_signer": False,
        }
        return signer_info, raw_name, match, final_name
    signer_info = resolve_finding_signer(paths, store, finding, page_memory=page_memory)
    raw_name = str(signer_info.get("name") or UNKNOWN_SIGNER).strip() or UNKNOWN_SIGNER
    match = match_signer_to_roster(raw_name, nurses)
    final_name = str(match.get("signer") or raw_name).strip() or UNKNOWN_SIGNER
    return signer_info, raw_name, match, final_name


def _page_signer_suggestions(
    paths: V8Paths, store: V8Store, finding: dict[str, Any], nurses: list[dict[str, Any]], page_memory: dict[tuple[int, int], dict[str, Any]],
) -> list[tuple[int, str]]:
    """相关页面上能对应到名单的签名护士，按出现次数从多到少。只作候选，不自动归属。"""
    if finding.get("document_id"):
        pages = [(int(finding["document_id"]), int(finding.get("page_index") or 1))]
    else:
        pages = [
            (int(d["document_id"]), int(d["page"])) for d in finding.get("related_docs") or []
            if isinstance(d, dict) and d.get("document_id") and d.get("page")
        ]
    counts: Counter[tuple[int, str]] = Counter()
    for doc_id, page_no in pages:
        signers = get_page_signers(paths, store, doc_id, page_no, memory=page_memory)
        for item in signers.get("record_signers") or signers.get("row_signers") or signers.get("bottom_signers") or []:
            match = match_signer_to_roster(str(item.get("name") or ""), nurses)
            if match.get("nurse_id") is not None:
                counts[(int(match["nurse_id"]), str(match["signer"]))] += 1
    return [key for key, _n in counts.most_common(6)]


def build_rectification_preview(
    paths: V8Paths,
    store: V8Store,
    case_ids: Any,
    statuses: Any = None,
    *,
    unexported_only: bool = False,
) -> dict[str, Any]:
    """按选择的病例与问题状态生成按责任人分组的预览数据；unexported_only=True 时跳过已导出问题。"""
    ids: list[int] = []
    for raw in case_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in ids:
            ids.append(value)
    if not ids:
        raise ValueError("请选择至少一个病例")
    selected_statuses = _normalize_statuses(statuses)
    skip_exported = bool(unexported_only)
    skipped_exported_findings = 0
    nurses = store.list_nurses()
    nurses_by_id = {int(n["id"]): n for n in nurses if n.get("id")}
    page_memory: dict[tuple[int, int], dict[str, Any]] = {}
    buckets: dict[str, dict[str, Any]] = {}
    ocr_errors: set[str] = set()
    for case_id in ids:
        for finding in store.list_findings(case_id):
            if str(finding.get("status") or "pending") not in selected_statuses:
                continue
            if skip_exported and str(finding.get("rectification_exported_at") or "").strip():
                skipped_exported_findings += 1
                continue
            signer_info, raw_name, match, final_name = _resolve_finding_match(
                paths,
                store,
                finding,
                nurses,
                nurses_by_id,
                page_memory=page_memory,
            )
            dto = _finding_dto(store, finding, {**signer_info, "name": final_name})
            dto["ocr_signer"] = raw_name
            match_status = str(match["status"])
            doc_id = finding.get("document_id")
            if match_status == MATCH_UNKNOWN:
                # 未识别签名按病例 + 文书拆分，避免多个病例/文书被合成一组只能整组指定
                key = f"unknown:{case_id}:{doc_id or 0}"
            elif match_status == MATCH_UNLOCATED:
                # 证据定位不到记录行的待确认项同样按病例 + 文书拆分
                key = f"unlocated:{case_id}:{doc_id or 0}"
            elif match.get("nurse_id") is not None:
                key = f"nurse:{match['nurse_id']}"
            else:
                key = f"ocr:{_norm_text(raw_name)}"
            bucket = buckets.get(key)
            if bucket is None:
                if match_status == MATCH_UNKNOWN:
                    roster_status = "unknown"
                elif match_status == MATCH_UNLOCATED:
                    roster_status = "unlocated"
                elif match.get("nurse_id") is not None:
                    roster_status = "matched"
                else:
                    roster_status = match_status
                bucket = {
                    "group_key": key,
                    "signer": final_name,
                    "unknown": match_status == MATCH_UNKNOWN,
                    "roster_status": roster_status,
                    "roster_id": match.get("nurse_id"),
                    "match_types": set(),
                    "ocr_names": set(),
                    "combined_signer": False,
                    "candidates": list(match.get("candidates") or []),
                    "match_notes": [],
                    "findings": [],
                    "sources": set(),
                    "page_signers": {},
                }
                if match_status in (MATCH_UNKNOWN, MATCH_UNLOCATED):
                    context = " · ".join(
                        part
                        for part in (
                            str(dto.get("patient_name") or "（未填姓名）"),
                            str(dto.get("case_code") or ""),
                            str(dto.get("document_title") or dto.get("doc_type_name") or "（未知文书）"),
                        )
                        if part
                    )
                    if match_status == MATCH_UNKNOWN:
                        bucket["match_notes"].append(f"{context}：未识别到责任人签名，请指定本条文书的责任人")
                    else:
                        bucket["match_notes"].append(f"{context}：证据无法定位到具体记录行，未自动判定责任人，请逐项确认")
                buckets[key] = bucket
            bucket["findings"].append(dto)
            if match_status == MATCH_UNLOCATED:
                for nurse_id, name in _page_signer_suggestions(paths, store, finding, nurses, page_memory):
                    bucket["page_signers"][nurse_id] = name
            bucket["sources"].add(str(signer_info.get("source") or "unknown"))
            if raw_name and raw_name not in (UNKNOWN_SIGNER, PENDING_SIGNER):
                bucket["ocr_names"].add(raw_name)
            if match.get("combined_signer"):
                bucket["combined_signer"] = True
            if match_status in (MATCH_EXACT, MATCH_ALIAS, MATCH_FUZZY, MATCH_MANUAL):
                bucket["match_types"].add(match_status)
            note = str(match.get("match_note") or "").strip()
            if note and note not in bucket["match_notes"]:
                bucket["match_notes"].append(note)
            if not bucket["candidates"] and match.get("candidates"):
                bucket["candidates"] = list(match["candidates"])
            if match_status == MATCH_UNKNOWN:
                if doc_id:
                    page = get_page_signers(paths, store, int(doc_id), int(finding.get("page_index") or 1), memory=page_memory)
                    if page.get("ocr_error"):
                        ocr_errors.add(str(page["ocr_error"]))
    severity_rank = {"高": 0, "中": 1, "低": 2}
    group_items: list[dict[str, Any]] = []
    for bucket in buckets.values():
        findings = bucket["findings"]
        findings.sort(key=lambda f: (severity_rank.get(f["severity"], 9), f["document_id"] or 0, f["page_index"] or 0, f["id"]))
        # 与导入后的病例列表排序保持一致（最新导入的病例在前），同一病例内按严重度/文书/页码/问题 ID；确认时间不影响顺序
        findings.sort(key=lambda f: -f["case_id"])
        cases = {f["case_id"] for f in findings}
        scores = [
            float(f.get("signer_score") or 0.0)
            for f in findings
            if f.get("signer_source") not in ("unknown", "unlocated", SOURCE_MANUAL, "row_fallback", "bottom_fallback")
        ]
        notes = list(bucket["match_notes"])
        if bucket["match_types"] == {MATCH_MANUAL}:
            manual_note = f"已由护士长指定责任人为“{bucket['signer']}”"
            if manual_note not in notes:
                notes.append(manual_note)
        elif MATCH_MANUAL in bucket["match_types"]:
            manual_note = "含人工指定责任人的问题"
            if manual_note not in notes:
                notes.append(manual_note)
        if len(notes) <= 2:
            match_note = "；".join(notes)
        else:
            match_note = "；".join(notes[:2]) + f" 等 {len(notes)} 种写法"
        roster_status = str(bucket["roster_status"])
        group_items.append(
            {
                "group_key": bucket["group_key"],
                "signer": bucket["signer"],
                "unknown": bool(bucket["unknown"]),
                "roster_status": roster_status,
                "roster_id": bucket["roster_id"],
                "match_types": sorted(bucket["match_types"]),
                "ocr_names": sorted(bucket["ocr_names"]),
                "combined_signer": bool(bucket.get("combined_signer")),
                "candidates": bucket["candidates"] if roster_status in (MATCH_AMBIGUOUS, MATCH_UNMATCHED) else [],
                "match_note": match_note,
                # 整列未填、全程用词等问题不对应某一行：列出相关页面上的签名护士供一键选择，仍由护士长决定
                "page_signers": [{"id": k, "name": v} for k, v in bucket["page_signers"].items()],
                "finding_count": len(findings),
                "case_count": len(cases),
                "confidence": round(sum(scores) / len(scores), 3) if scores else 0.0,
                "sources": sorted(bucket["sources"]),
                "findings": findings,
            }
        )
    group_items.sort(key=lambda g: (_ROSTER_STATUS_RANK.get(g["roster_status"], 9), -g["finding_count"], g["signer"]))
    total_findings = sum(g["finding_count"] for g in group_items)
    unknown_findings = sum(g["finding_count"] for g in group_items if g["unknown"])
    unlocated_findings = sum(g["finding_count"] for g in group_items if g["roster_status"] == MATCH_UNLOCATED)
    unmatched_findings = sum(g["finding_count"] for g in group_items if g["roster_status"] in (MATCH_AMBIGUOUS, MATCH_UNMATCHED))
    warnings: list[str] = []
    if ocr_errors:
        warnings.append("部分签名识别失败，请对照原图核对责任人。")
    elif not ocr_available():
        warnings.append("当前环境未安装 RapidOCR，无法识别签名，问题已归入“未识别签名”，可在分组中指定责任人。")
    if not nurses:
        warnings.append("尚未维护护士名单：OCR 识别出的姓名暂未对应到名单。请点击右上角“护士名单”添加护士姓名，或在分组中直接新建/指定护士。")
    else:
        unresolved_names: list[str] = []
        for g in group_items:
            if g["roster_status"] in (MATCH_AMBIGUOUS, MATCH_UNMATCHED):
                for name in g["ocr_names"] or [g["signer"]]:
                    if name not in unresolved_names:
                        unresolved_names.append(name)
        if unresolved_names:
            shown = "、".join(unresolved_names[:5]) + ("…" if len(unresolved_names) > 5 else "")
            warnings.append(f"有 {unmatched_findings} 条问题暂未对应到护士名单（OCR 识别为：{shown}），请在分组卡片中对应到名单中的护士或新建护士。")
    if any(g["unknown"] for g in group_items):
        warnings.append("部分文书未识别到责任人签名（如电子体温单无签名栏或 OCR 未识别），已按病例/文书拆分归入“未识别签名”，请分别指定责任人。")
    if unlocated_findings:
        warnings.append(f"有 {unlocated_findings} 条问题因证据无法定位到具体记录行，未自动判定责任人，已按病例/文书拆分归入“{PENDING_SIGNER}”，请逐项确认责任人后再导出。")
    return {
        "ok": True,
        "generated_at": now_iso(),
        "selected_case_ids": ids,
        "statuses": selected_statuses,
        "unexported_only": skip_exported,
        "summary": {
            "case_count": len({f["case_id"] for g in group_items for f in g["findings"]}),
            "finding_count": total_findings,
            "skipped_exported_findings": skipped_exported_findings,
            "group_count": len(group_items),
            "unknown_findings": unknown_findings,
            "unlocated_findings": unlocated_findings,
            "unmatched_findings": unmatched_findings,
            "roster_count": len(nurses),
            "ocr_available": ocr_available(),
        },
        "warnings": warnings,
        "ocr_errors": sorted(ocr_errors),
        "groups": group_items,
    }


# ------------------------------------------------------------------ PDF / ZIP 导出

def _register_font() -> str:
    global _PDF_FONT_NAME
    if _PDF_FONT_NAME:
        return _PDF_FONT_NAME
    with _FONT_LOCK:
        if _PDF_FONT_NAME:
            return _PDF_FONT_NAME
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfbase.ttfonts import TTFont

        font_path = fangsong_font_path()
        if font_path is not None:
            try:
                pdfmetrics.registerFont(TTFont("FangSong", str(font_path)))
                pdfmetrics.registerFontFamily("FangSong", normal="FangSong", bold="FangSong", italic="FangSong", boldItalic="FangSong")
                _PDF_FONT_NAME = "FangSong"
                return _PDF_FONT_NAME
            except Exception:  # noqa: BLE001
                pass
        try:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            _PDF_FONT_NAME = "STSong-Light"
        except Exception:  # noqa: BLE001
            _PDF_FONT_NAME = "Helvetica"
        return _PDF_FONT_NAME


def _pdf_paragraph(text: Any, style: Any) -> Any:
    from reportlab.platypus import Paragraph

    safe = html.escape(str(text if text is not None else ""))
    safe = safe.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
    return Paragraph(safe.replace("  ", "&nbsp;&nbsp;"), style)


def _render_group_pdf(signer_name: str, findings: list[dict[str, Any]], generated_at: str) -> bytes:
    """生成单个责任人的整改通知单 PDF（只包含这一个责任人）。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer

    font = _register_font()
    signer = str(signer_name or UNKNOWN_SIGNER).strip() or UNKNOWN_SIGNER
    severity_rank = {"高": 0, "中": 1, "低": 2}
    ordered = sorted(
        findings,
        key=lambda f: (
            -int(f.get("case_id") or 0),
            severity_rank.get(str(f.get("severity") or "低"), 9),
            int(f.get("document_id") or 0),
            int(f.get("page_index") or 0),
            int(f.get("id") or 0),
        ),
    )
    # 整份通知单的排序与病例列表保持一致：最新导入的病例在前，同一病例内按严重度/文书/页码/问题 ID；确认时间不影响顺序
    case_count = len({int(f.get("case_id") or 0) for f in ordered})
    generated_text = str(generated_at or "").replace("T", " ")[:19]

    title_style = ParagraphStyle("title", fontName=font, fontSize=18, leading=24, alignment=1, spaceAfter=6, textColor=colors.HexColor("#0f172a"), wordWrap="CJK", keepWithNext=True)
    signer_style = ParagraphStyle("signer", fontName=font, fontSize=13, leading=20, textColor=colors.HexColor("#9f1239"), wordWrap="CJK", keepWithNext=True)
    meta_style = ParagraphStyle("meta", fontName=font, fontSize=8.5, leading=13, textColor=colors.HexColor("#64748b"), wordWrap="CJK")
    hint_style = ParagraphStyle("hint", fontName=font, fontSize=9, leading=14, textColor=colors.HexColor("#334155"), wordWrap="CJK")
    case_style = ParagraphStyle("case", fontName=font, fontSize=10.5, leading=16, textColor=colors.HexColor("#0f172a"), backColor=colors.HexColor("#eef2f7"), borderPadding=5, spaceBefore=10, spaceAfter=7, wordWrap="CJK", keepWithNext=True)
    finding_title_style = ParagraphStyle("finding_title", fontName=font, fontSize=10.5, leading=16, textColor=colors.HexColor("#0f172a"), spaceBefore=5, spaceAfter=2, wordWrap="CJK", keepWithNext=True)
    body_style = ParagraphStyle("body", fontName=font, fontSize=9.3, leading=14.5, textColor=colors.HexColor("#1f2937"), leftIndent=2, spaceAfter=1.5, wordWrap="CJK")
    sub_style = ParagraphStyle("sub", fontName=font, fontSize=8.8, leading=13.5, textColor=colors.HexColor("#475569"), leftIndent=2, spaceAfter=1.5, wordWrap="CJK")
    confirm_style = ParagraphStyle("confirm", fontName=font, fontSize=9.5, leading=18, textColor=colors.HexColor("#0f172a"), spaceBefore=10, wordWrap="CJK")

    story: list[Any] = [
        _pdf_paragraph("护理文书整改通知单", title_style),
        _pdf_paragraph(f"责任人（签名）：{signer}", signer_style),
        _pdf_paragraph(f"生成时间：{generated_text or '—'}　｜　涉及病例：{case_count} 例　｜　问题：{len(ordered)} 条", meta_style),
        Spacer(1, 3),
        _pdf_paragraph("请对照 HIS 系统内原始记录逐项核对以下问题并按整改建议修改；完成后在文末签字确认。", hint_style),
        HRFlowable(width="100%", thickness=0.8, color=colors.HexColor("#cbd5e1"), spaceBefore=5, spaceAfter=2),
    ]

    seq = 0
    prev_case_id: int | None = None
    for f in ordered:
        case_id = int(f.get("case_id") or 0)
        # 同一病例的问题连续排列，按病例切换输出病例抬头
        if case_id != prev_case_id:
            case_parts = [f"病例：{f.get('patient_name') or '（未填姓名）'}"]
            if f.get("case_code"):
                case_parts.append(f"病例编号：{f['case_code']}")
            if f.get("inpatient_no"):
                case_parts.append(f"住院号/病案号：{f['inpatient_no']}")
            if f.get("department"):
                case_parts.append(f"科室：{f['department']}")
            if f.get("bed_no"):
                case_parts.append(f"床号：{f['bed_no']}")
            story.append(_pdf_paragraph("　｜　".join(case_parts), case_style))
            prev_case_id = case_id
        seq += 1
        severity = str(f.get("severity") or "低")
        color = "#b91c1c" if severity == "高" else ("#b45309" if severity == "中" else "#1d4ed8")
        safe_title = html.escape(str(f.get("title") or "未命名问题"))
        header_html = f"<font color='{color}'>【{html.escape(severity)} · {html.escape(str(f.get('category') or '其他'))}】</font> {seq}. {safe_title}"
        story.append(Paragraph(header_html, finding_title_style))
        doc_line = f"所属文书：{f['location']}　（{f.get('doc_type_name') or '—'}）"
        story.append(_pdf_paragraph(doc_line, sub_style))
        status_time = _format_status_time(_finding_status_time(f))
        if status_time:
            story.append(_pdf_paragraph(f"{_status_time_label(f.get('status'))}：{status_time}", sub_style))
        story.append(_pdf_paragraph(f"问题说明：{f.get('reason') or '—'}", body_style))
        story.append(_pdf_paragraph(f"整改建议：{f.get('suggestion') or '请核对 HIS 原始记录并按规范修改。'}", body_style))
        evidence = str(f.get("evidence") or "").strip()
        if len(evidence) > 600:
            evidence = evidence[:600] + "…"
        story.append(_pdf_paragraph(f"原文依据：{evidence or '—'}", sub_style))
        story.append(Spacer(1, 2.5))
    story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#cbd5e1"), spaceBefore=9, spaceAfter=3))
    story.append(_pdf_paragraph("整改确认：责任人签字：____________________　　日期：________年____月____日", confirm_style))
    story.append(_pdf_paragraph("（本单由护士长按责任人分别下发，整改完成后请签字交回）", meta_style))

    buf = io.BytesIO()

    def draw_header_footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(font, 8.3)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(16 * mm, A4[1] - 12 * mm, "护理文书整改通知单")
        canvas.drawRightString(A4[0] - 16 * mm, A4[1] - 12 * mm, f"责任人：{signer}")
        canvas.setStrokeColor(colors.HexColor("#cbd5e1"))
        canvas.setLineWidth(0.5)
        canvas.line(16 * mm, A4[1] - 14.5 * mm, A4[0] - 16 * mm, A4[1] - 14.5 * mm)
        canvas.drawString(16 * mm, 9.5 * mm, "请对照 HIS 原始记录逐项核对整改，完成后签字确认")
        canvas.drawRightString(A4[0] - 16 * mm, 9.5 * mm, f"第 {doc.page} 页")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=23 * mm,
        bottomMargin=18 * mm,
        title=f"护理文书整改通知单-{signer}",
        author="ChartProof V8",
        subject="护理文书整改通知单",
    )
    doc.build(story, onFirstPage=draw_header_footer, onLaterPages=draw_header_footer)
    return buf.getvalue()


def _load_export_groups(
    paths: V8Paths,
    store: V8Store,
    groups: Any,
    statuses: Any = None,
) -> list[dict[str, Any]]:
    if not isinstance(groups, list) or not groups:
        raise ValueError("请先生成整改文档预览并确认责任人分组")
    selected = _normalize_statuses(statuses)
    nurses = store.list_nurses()
    nurses_by_id = {int(n["id"]): n for n in nurses if n.get("id")}
    page_memory: dict[tuple[int, int], dict[str, Any]] = {}
    merged: dict[int, dict[str, Any]] = {}
    assigned: dict[int, int] = {}
    for raw in groups:
        if not isinstance(raw, dict):
            raise ValueError("责任人分组不完整，请重新生成预览")
        name = str(raw.get("name") or raw.get("signer") or "").strip()
        try:
            nurse_id = int(raw.get("roster_id") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"分组“{name}”尚未确认责任人或名单已变更，请重新指定名单护士后再导出") from exc
        nurse = nurses_by_id.get(nurse_id)
        if not nurse or name != nurse["name"] or name in (UNKNOWN_SIGNER, PENDING_SIGNER):
            raise ValueError(f"分组“{name}”尚未确认责任人或名单已变更，请重新指定名单护士后再导出")
        stamps = raw.get("stamps") or {}
        finding_ids = raw.get("finding_ids") or []
        if not isinstance(finding_ids, list):
            raise ValueError("责任人分组的问题列表格式无效，请重新生成预览")
        for raw_id in finding_ids:
            try:
                fid = int(raw_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("责任人分组中包含无效问题编号，请重新生成预览") from exc
            if fid in assigned:
                if assigned[fid] != nurse_id:
                    raise ValueError(f"问题 #{fid} 被重复分配，请重新确认责任人")
                continue
            row = store.get_finding(fid)
            if row is None:
                raise ValueError(f"问题 #{fid} 不存在或已被删除，请重新生成预览")
            dto = _finding_dto(store, row)
            if dto["status"] not in selected or not isinstance(stamps, dict) or stamps.get(str(fid)) != dto["stamp"]:
                raise ValueError(f"问题 #{fid} 的状态、内容或审核批次已变化，请重新生成预览并核对责任人")
            _signer_info, _raw_name, match, _final_name = _resolve_finding_match(
                paths,
                store,
                row,
                nurses,
                nurses_by_id,
                page_memory=page_memory,
            )
            expected_nurse_id = match.get("nurse_id")
            if expected_nurse_id is None or int(expected_nurse_id) != nurse_id:
                raise ValueError(f"问题 #{fid} 的责任人归属已变化或尚未确认，请重新生成预览并核对责任人")
            assigned[fid] = nurse_id
            merged.setdefault(nurse_id, {"name": name, "findings": []})["findings"].append(dto)
    if not merged:
        raise ValueError("没有可导出的问题")
    return list(merged.values())


def export_rectification(
    paths: V8Paths,
    store: V8Store,
    mode: str,
    groups: Any,
    statuses: Any = None,
) -> tuple[bytes, str, str]:
    """导出整改文档：mode=pdf（单个责任人）、zip（每个责任人一个 PDF）或 combined（合并 PDF，责任人另起一页）。"""
    mode = str(mode or "zip").strip().lower()
    if mode not in ("pdf", "zip", "combined"):
        raise ValueError("不支持的导出方式")
    loaded = _load_export_groups(paths, store, groups, statuses)
    if mode == "pdf" and len(loaded) != 1:
        raise ValueError("单份 PDF 只能选择一名责任人")
    generated_at = now_iso()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    pdf_items: list[tuple[str, bytes]] = []
    used_names: Counter[str] = Counter()
    for group in loaded:
        signer = str(group["name"] or UNKNOWN_SIGNER).strip() or UNKNOWN_SIGNER
        pdf_bytes = _render_group_pdf(signer, group["findings"], generated_at)
        base = _safe_component(f"整改通知单_{signer}")
        used_names[base] += 1
        filename = f"{base}.pdf" if used_names[base] == 1 else f"{base}_{used_names[base]}.pdf"
        pdf_items.append((filename, pdf_bytes))

    exported_ids = [int(f["id"]) for group in loaded for f in group["findings"] if f.get("id")]
    if mode == "pdf":
        filename, pdf_bytes = pdf_items[0]
        store.mark_findings_exported(exported_ids, exported_at=generated_at)
        return pdf_bytes, "application/pdf", filename
    if mode == "combined":
        import pymupdf

        merged = pymupdf.open()
        try:
            for _filename, pdf_bytes in pdf_items:
                src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    merged.insert_pdf(src)
                finally:
                    src.close()
            data = merged.tobytes(garbage=3, deflate=True)
        finally:
            merged.close()
        store.mark_findings_exported(exported_ids, exported_at=generated_at)
        return data, "application/pdf", f"整改通知单_合并_{timestamp}.pdf"
    zio = io.BytesIO()
    with zipfile.ZipFile(zio, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for filename, pdf_bytes in pdf_items:
            zf.writestr(filename, pdf_bytes)
    data = zio.getvalue()
    store.mark_findings_exported(exported_ids, exported_at=generated_at)
    return data, "application/zip", f"整改通知单_{timestamp}.zip"

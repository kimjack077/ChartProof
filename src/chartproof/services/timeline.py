"""跨文书统一时间线与统计摘要拼装器（CaseDigest）。

解决原有 ai.py `semantic_check()` 只看单份文书 `text[:6000]` 的两个硬伤：
1. 无法发现跨文书矛盾（如《分娩记录》13:06 vs《催产引产》15:20；《危重单》G2P1 vs《待产记录》G3P1）；
2. 无法可靠核验“缺失类问题”（如 62 页危重单 0 条交班小结、分娩镇痛前后无疼痛评分）。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date as date_cls
from typing import Any

# 常见临床时间写法：2026-12-20 13:06 / 2026-12-2013:06 / 2026.12.20 13:06 / 12-20 13:06
_TS_FULL_RE = re.compile(
    r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s*(\d{1,2})[:：时](\d{2})(?::\d{2})?"
)
_TS_MD_RE = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})(?!\d)")
# 行首时间（PDF 按列拆行时常见：'2026-12-19 容指' / '18:30 松' / '17:30 体温...'）
_LEAD_FULL_DATE_RE = re.compile(r"^\s*(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:\s*(\d{1,2})[:：](\d{2}))?")
_LEAD_MD_DT_RE = re.compile(r"^\s*(\d{1,2})[.](\d{1,2})\s+(\d{1,2})[:：](\d{2})(?!\d)")
_LEAD_MD_ONLY_RE = re.compile(r"^\s*(\d{1,2})-(\d{1,2})\s*$")
_LEAD_TIME_RE = re.compile(r"^\s*(\d{1,2})[:：](\d{2})(?!\d)")
# 日期列被窄列拆成两行的 HIS 版面：'2026.1' + '1.28' → 2026-11-28
_SPLIT_DATE_HEAD_RE = re.compile(r"^\s*(20\d{2})\.(\d)\s*$")
_SPLIT_DATE_TAIL_RE = re.compile(r"^\s*(\d)\.(\d{1,2})\s*$")
_DOC_TAG_RE = re.compile(r"\|\s*([A-Za-z0-9_]+)\s*P\d+\]")
_HEADER_NOISE = (
    "姓名：", "病案号", "山东大学", "时间 血压", "日期 时间", "先露", "位置 韧度", "第1页", "第2页", "第3页",
    "入量（ml）", "(次/分)", "（次/分）", "入院日期", "入院方式", "婚姻状况", "诊断：", "生命体征：", "床位",
)
_BP_RE = re.compile(r"(?<!\d)(\d{2,3})/(\d{2,3})(?!\d)")
_GPAL_RE = re.compile(r"G\s*(\d+)\s*P\s*(\d+)\s*A\s*(\d+)\s*L\s*(\d+)", re.IGNORECASE)
_WEEK_RE = re.compile(r"孕\s*(\d+\s*周(?:\s*\+\s*\d+\s*天?)?|\d+\s*\+\s*\d+\s*周)")
_BED_RE = re.compile(r"床号[:：]\s*([A-Za-z0-9\u4e00-\u9fff]+)")
_DIAG_RE = re.compile(r"诊断[:：]\s*([^\n]{2,100})")
_TYPO_MAP = {
    "辅料": "敷料",
    "d/分": "滴/分",
    "大夫": "医师/医生",
}
_METRIC_LABELS = {
    "bz_shift_summary_count": "危重单交班小结数",
    "typo_counts": "不规范用词统计",
    "gpal_by_doc": "各文书GPAL",
    "gpal_conflict": "GPAL是否跨文书冲突",
    "bed_changes_by_doc": "同一文书内床号变化",
    "narrow_pulse_pressure_bp": "窄脉压差血压记录(脉压<20mmHg)",
    "duplicate_timestamps_count": "重复时间戳数量",
    "analgesia_mentions": "分娩镇痛提及次数",
    "pain_score_mentions": "疼痛评分提及次数",
}


@dataclass
class DocPacket:
    doc_code: str
    title: str
    pages: list[tuple[int, str]]  # [(page_no, text), ...]


@dataclass
class CaseDigest:
    header_summary: str
    timeline_lines: list[str]
    key_event_snippets: list[str]
    metrics: dict[str, Any] = field(default_factory=dict)
    doc_page_texts: dict[tuple[str, int], str] = field(default_factory=dict)
    detected_events: list[str] = field(default_factory=list)

    def to_prompt_text(self, *, max_timeline_lines: int = 80, max_snippets: int = 20) -> str:
        """生成紧凑、结构化、可直接脱敏发给大模型的患者摘要包。"""
        parts: list[str] = []
        parts.append("## 一、跨文书表头对照")
        parts.append(self.header_summary or "（无表头信息）")

        parts.append("\n## 二、本地确定性统计指标（用于核验缺失类/数值类问题）")
        for k, v in self.metrics.items():
            label = _METRIC_LABELS.get(k)
            parts.append(f"- {label}（{k}）: {v}" if label else f"- {k}: {v}")

        parts.append("\n## 三、跨文书统一时间线（按时间排序，关键节点切片）")
        if self.timeline_lines:
            parts.extend(_balanced_timeline(self.timeline_lines, max_timeline_lines))
        else:
            parts.append("（未提取到带时间戳记录）")

        if self.key_event_snippets:
            parts.append("\n## 四、关键事件原文切片")
            parts.extend(self.key_event_snippets[:max_snippets])

        return "\n".join(parts)

    def combined_source_text(self) -> str:
        """合并所有传入模型的文本，供防幻觉回验。"""
        return self.to_prompt_text()


def _extract_header_fields(doc_code: str, title: str, first_page: str) -> dict[str, str]:
    compact_lines = [ln.strip() for ln in (first_page or "").splitlines() if ln.strip()][:20]
    head_text = "\n".join(compact_lines)
    info: dict[str, str] = {"doc_code": doc_code, "title": title}
    if m := _GPAL_RE.search(head_text):
        info["GPAL"] = f"G{m.group(1)}P{m.group(2)}A{m.group(3)}L{m.group(4)}"
    if m := _WEEK_RE.search(head_text):
        info["孕周"] = re.sub(r"\s+", "", m.group(1))
    if m := _BED_RE.search(head_text):
        info["床号"] = m.group(1)
    if m := _DIAG_RE.search(head_text):
        info["诊断"] = m.group(1).strip()
    # 分娩记录里的关键时间锚点
    for label in ("宫缩规律时间", "破膜时间", "宫口开全时间", "胎儿娩出时间", "胎盘娩出时间"):
        lm = re.search(rf"{label}[:：]\s*(20\d{{2}}-\d{{2}}-\d{{2}}\s+\d{{2}}:\d{{2}})", first_page or "")
        if lm:
            info[label] = lm.group(1)
    return info


def _valid_date(y: int, m: int, d: int) -> tuple[int, int, int] | None:
    try:
        date_cls(y, m, d)
        return y, m, d
    except ValueError:
        return None


def _is_header_noise(line: str) -> bool:
    return any(tag in line for tag in _HEADER_NOISE) or len(line) <= 1


def _page_records(page_text: str, default_year: int = 2026) -> list[tuple[str, str]]:
    """把 PDF 文本还原为 (时间戳, 记录正文) 列表，兼容 HIS 表格按列拆行/日期列折行的版面。"""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (page_text or "").splitlines() if ln.strip()]
    if not lines:
        return []

    # 先解析“2026.1”+“1.28”这类被窄日期列拆开的日期
    resolved: dict[int, tuple[int, int, int]] = {}
    skip: set[int] = set()
    for i, ln in enumerate(lines):
        m = _SPLIT_DATE_HEAD_RE.match(ln)
        if not m:
            continue
        for j in range(i + 1, min(i + 5, len(lines))):
            b = _SPLIT_DATE_TAIL_RE.match(lines[j])
            if b:
                md = _valid_date(int(m.group(1)), int(m.group(2) + b.group(1)), int(b.group(2)))
                if md:
                    resolved[i] = md
                    skip.add(i)
                    skip.add(j)
                break

    # 默认日期：本页第一个完整日期，减少缺日期页的丢失
    current_date: tuple[int, int, int] | None = None
    for ln in lines:
        m0 = _TS_FULL_RE.search(ln)
        if m0:
            current_date = _valid_date(int(m0.group(1)), int(m0.group(2)), int(m0.group(3)))
            if current_date:
                break

    records: list[tuple[str, str]] = []
    pending: list[str] = []
    current_ts: str | None = None
    current_parts: list[str] = []

    def flush() -> None:
        nonlocal current_ts, current_parts
        if current_ts and current_parts:
            body = re.sub(r"\s+", " ", " ".join(current_parts)).strip()
            if body:
                records.append((current_ts, body[:260]))
        current_ts = None
        current_parts = []

    def start(ts: str, rest: str) -> None:
        nonlocal current_ts, current_parts, pending
        flush()
        current_ts = ts
        current_parts = [*pending, *([rest] if rest else [])]
        pending = []

    for i, ln in enumerate(lines):
        if i in resolved:
            current_date = resolved[i]
            if current_ts:
                flush()
            continue
        if i in skip:
            continue
        mf = _LEAD_FULL_DATE_RE.match(ln)
        if mf:
            md = _valid_date(int(mf.group(1)), int(mf.group(2)), int(mf.group(3))) or current_date
            if mf.group(4) is not None and md:
                hh, mm = int(mf.group(4)), int(mf.group(5))
                current_date = md
                rest = ln[mf.end():].strip()
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {hh:02d}:{mm:02d}", rest)
            else:
                # 纯日期行（本行可能还带本行备注）：结束上一条记录，日期与备注挂到下一条时间记录
                if md:
                    current_date = md
                if current_ts:
                    flush()
                rest = ln[mf.end():].strip()
                pending = [rest] if (rest and not _is_header_noise(rest)) else []
            continue
        mmd = _LEAD_MD_DT_RE.match(ln)
        if mmd:
            md = _valid_date(default_year, int(mmd.group(1)), int(mmd.group(2)))
            if md:
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(mmd.group(3)):02d}:{int(mmd.group(4)):02d}", ln[mmd.end():].strip())
                continue
        mdo = _LEAD_MD_ONLY_RE.match(ln)
        if mdo:
            md = _valid_date(default_year, int(mdo.group(1)), int(mdo.group(2)))
            if md:
                current_date = md
                if current_ts:
                    flush()
                pending = []
                continue
        mt = _LEAD_TIME_RE.match(ln)
        if mt and current_date:
            ts = f"{current_date[0]:04d}-{current_date[1]:02d}-{current_date[2]:02d} {int(mt.group(1)):02d}:{int(mt.group(2)):02d}"
            start(ts, ln[mt.end():].strip())
            continue
        # 非行首时间戳：兼容“宫缩规律时间：2026-12-20 13:06”等写法
        mfull = _TS_FULL_RE.search(ln)
        if mfull:
            y, mo, d, hh, mm = mfull.groups()
            md = _valid_date(int(y), int(mo), int(d))
            if md:
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}", ln)
                continue
        mmd2 = _TS_MD_RE.search(ln)
        if mmd2:
            mo, d, hh, mm = mmd2.groups()
            md = _valid_date(default_year, int(mo), int(d))
            if md:
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}", ln)
                continue
        if _is_header_noise(ln):
            continue
        if current_ts:
            current_parts.append(ln)
        elif len(pending) < 3:
            pending.append(ln)
    flush()
    return records


def _balanced_timeline(lines: list[str], max_lines: int) -> list[str]:
    """时间线过长时按文书代码均衡抽样，避免早期一份文书占满上下文、后面关键文书被截掉。"""
    if len(lines) <= max_lines or max_lines <= 0:
        return lines
    groups: dict[str, list[int]] = {}
    for idx, line in enumerate(lines):
        m = _DOC_TAG_RE.search(line)
        code = m.group(1) if m else "_"
        groups.setdefault(code, []).append(idx)
    selected: set[int] = set()
    quota = max(1, max_lines // max(1, len(groups)))
    for idxs in groups.values():
        k = min(len(idxs), quota)
        if k == len(idxs):
            selected.update(idxs)
        elif k == 1:
            selected.add(idxs[len(idxs) // 2])
        else:
            step = (len(idxs) - 1) / (k - 1)
            selected.update(idxs[round(j * step)] for j in range(k))
    remaining = [idx for g in groups.values() for idx in g if idx not in selected]
    remaining.sort()
    for idx in remaining:
        if len(selected) >= max_lines:
            break
        selected.add(idx)
    return [lines[i] for i in sorted(selected)]


def _parse_timeline_events(doc_code: str, page_no: int, text: str, default_year: str = "2026") -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for ts_key, body in _page_records(text, default_year=int(default_year)):
        # 仅保留含临床观察、用药、事件或异常指标的行，避免把空白常规行塞爆上下文
        is_key = any(
            kw in body
            for kw in (
                "缩宫素", "催产素", "停滴", "镇痛", "疼痛", "破膜", "胎心", "宫缩",
                "流血", "出血", "胸闷", "吸氧", "病重", "病危", "小结",
                "评估", "转入", "转科", "安宝", "阿托西班", "二联", "核查",
                "辅料", "敷料", "NST", "阴检", "医嘱", "分娩", "/", "未测量",
            )
        )
        if is_key or len(body) > 18:
            events.append((ts_key, f"[{ts_key} | {doc_code} P{page_no}] {body[:180]}"))
    return events


def build_case_digest(docs: list[DocPacket]) -> CaseDigest:
    """将同一患者的全部文书拼装为 CaseDigest（表头对比 + 时间线 + 确定性指标）。"""
    header_rows: list[str] = []
    all_events: list[tuple[str, str]] = []
    key_snippets: list[str] = []
    doc_page_texts: dict[tuple[str, int], str] = {}
    metrics: dict[str, Any] = {}
    detected_events: set[str] = set()

    typo_counts: Counter[str] = Counter()
    narrow_bp_events: list[str] = []
    dup_ts_rows: list[str] = []
    shift_summary_count = 0
    analgesia_count = 0
    pain_score_count = 0
    bed_values_by_doc: dict[str, set[str]] = {}
    gpal_values_by_doc: dict[str, str] = {}
    seen_doc_ts: dict[tuple[str, str], int] = {}

    for doc in docs:
        if not doc.pages:
            continue
        # 表头摘要
        first_page_text = doc.pages[0][1]
        h = _extract_header_fields(doc.doc_code, doc.title, first_page_text)
        row_parts = [f"{k}={v}" for k, v in h.items() if k not in ("doc_code", "title")]
        header_rows.append(f"- [{doc.doc_code}] {doc.title}（{len(doc.pages)}页）：" + ("；".join(row_parts) if row_parts else "未提取到关键表头"))
        if "GPAL" in h:
            gpal_values_by_doc[doc.doc_code] = h["GPAL"]

        # 分娩记录关键时间锚点注入时间线
        for label in ("宫缩规律时间", "破膜时间", "宫口开全时间", "胎儿娩出时间", "胎盘娩出时间"):
            if label in h:
                all_events.append((h[label], f"[{h[label]} | {doc.doc_code} P1] 事件={label}"))

        full_doc_text_parts: list[str] = []
        for page_no, page_text in doc.pages:
            doc_page_texts[(doc.doc_code, page_no)] = page_text
            full_doc_text_parts.append(page_text)

            # 床号跨页变化检查
            for bm in _BED_RE.findall(page_text):
                bed_values_by_doc.setdefault(doc.doc_code, set()).add(bm)

            # 时间线事件抽取
            all_events.extend(_parse_timeline_events(doc.doc_code, page_no, page_text))

            # 统计错别字 / 不规范缩写
            for bad in _TYPO_MAP:
                cnt = page_text.count(bad)
                if cnt:
                    typo_counts[f"{doc.doc_code}:{bad}"] += cnt

            # 血压脉压差异常（< 20 mmHg）
            for sbp_s, dbp_s in _BP_RE.findall(page_text):
                sbp, dbp = int(sbp_s), int(dbp_s)
                if 70 <= sbp <= 260 and 30 <= dbp <= 160 and (sbp - dbp) < 20:
                    narrow_bp_events.append(f"{doc.doc_code} P{page_no}: {sbp}/{dbp} (脉压={sbp-dbp})")

            # 重复时间戳检测（生命体征记录单等）
            for m in _TS_FULL_RE.finditer(page_text):
                ts = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {int(m.group(4)):02d}:{int(m.group(5)):02d}"
                key = (doc.doc_code, ts)
                seen_doc_ts[key] = seen_doc_ts.get(key, 0) + 1
                if seen_doc_ts[key] == 2:
                    dup_ts_rows.append(f"{doc.doc_code}: {ts}")

        full_text = "\n".join(full_doc_text_parts)
        if doc.doc_code == "BZ":
            shift_summary_count += len(re.findall(r"(?:本班小结|交班小结|工作小结)", full_text))
        if "分娩镇痛" in full_text:
            analgesia_count += full_text.count("分娩镇痛")
            detected_events.add("疼痛评估")
        if re.search(r"疼痛(?:评分|等级)\s*\d", full_text):
            pain_score_count += len(re.findall(r"疼痛(?:评分|等级)\s*\d", full_text))
        if "缩宫素" in full_text or "催产素" in full_text:
            detected_events.add("缩宫素催产")
        if re.search(r"(?:1[6-9]\d|2\d\d)\s*[-~]\s*\d+|10\d\s*[-~]\s*1[4-5]\d", full_text):
            detected_events.add("胎心异常")

    # 按时间排序并去重
    all_events.sort(key=lambda item: item[0])
    seen_lines: set[str] = set()
    timeline_lines: list[str] = []
    for _, line in all_events:
        if line not in seen_lines:
            seen_lines.add(line)
            timeline_lines.append(line)

    # 确定性指标汇总（供防幻觉缺失类校验使用）
    if any(d.doc_code == "BZ" for d in docs):
        metrics["bz_shift_summary_count"] = shift_summary_count
    metrics["typo_counts"] = dict(typo_counts)
    metrics["gpal_by_doc"] = gpal_values_by_doc
    metrics["gpal_conflict"] = len(set(gpal_values_by_doc.values())) > 1
    metrics["bed_changes_by_doc"] = {k: sorted(v) for k, v in bed_values_by_doc.items() if len(v) > 1}
    if narrow_bp_events:
        metrics["narrow_pulse_pressure_bp"] = narrow_bp_events[:10]
    if dup_ts_rows:
        metrics["duplicate_timestamps_count"] = len(dup_ts_rows)
    if analgesia_count:
        metrics["analgesia_mentions"] = analgesia_count
        metrics["pain_score_mentions"] = pain_score_count

    return CaseDigest(
        header_summary="\n".join(header_rows),
        timeline_lines=timeline_lines,
        key_event_snippets=key_snippets,
        metrics=metrics,
        doc_page_texts=doc_page_texts,
        detected_events=sorted(detected_events),
    )


__all__ = ["CaseDigest", "DocPacket", "build_case_digest"]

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

from .pdf import join_wrapped_date

# 常见临床时间写法：2026-12-20 13:06 / 2026-12-2013:06 / 2026.12.20 13:06 / 12-20 13:06
_TS_FULL_RE = re.compile(
    r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s*(\d{1,2})[:：时](\d{2})(?::\d{2})?"
)
_TS_MD_RE = re.compile(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})\s+(\d{1,2}):(\d{2})(?!\d)")
# 行首时间（PDF 按列拆行时常见：'2026-12-19 容指' / '18:30 松' / '17:30 体温...'）
_LEAD_FULL_DATE_RE = re.compile(r"^\s*(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:\s*(\d{1,2})[:：](\d{2}))?")
_LEAD_MD_DT_RE = re.compile(r"^\s*(\d{1,2})[.](\d{1,2})\s+(\d{1,2})[:：](\d{2})(?!\d)")
_LEAD_CN_MD_DT_RE = re.compile(r"^\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*(\d{1,2})[:：](\d{2})(?!\d)")
_LEAD_MD_ONLY_RE = re.compile(r"^\s*(\d{1,2})-(\d{1,2})\s*$")
# 点号/斜杠分隔的纯日期行（“12.20”“12/20”）；仅当下一行是时间行时才当日期行，避免把“5.8”之类数值误当日期
_LEAD_MD_ONLY_LOOSE_RE = re.compile(r"^\s*(\d{1,2})[/.](\d{1,2})\s*$")
_LEAD_CN_MD_ONLY_RE = re.compile(r"^\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*$")
_LEAD_TIME_RE = re.compile(r"^\s*(\d{1,2})[:：](\d{2})(?!\d)")
_TS_CN_MD_RE = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*(\d{1,2})[:：](\d{2})(?!\d)")
# 日期列被窄列拆成两行的 HIS 版面：'2026.1' + '1.28' → 2026-11-28
_SPLIT_DATE_HEAD_RE = re.compile(r"^\s*(20\d{2})\.(\d)\s*$")
_SPLIT_DATE_TAIL_RE = re.compile(r"^\s*(\d)\.(\d{1,2})\s*$")
_DOC_TAG_RE = re.compile(r"\|\s*([A-Za-z0-9_#]+)\s*P\d+\]")
_FULL_DATE_ANY_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)")
_HEADER_NOISE = (
    "姓名：", "姓名:", "年龄:", "胎次:", "孕次:", "产次:", "预产期:", "病案号", "住院号:", "山东大学",
    "时间 血压", "日期 时间", "先露", "位置 韧度", "第1页", "第2页", "第3页",
    "入量（ml）", "(次/分)", "（次/分）", "入院日期", "入院方式", "婚姻状况", "诊断：", "生命体征：", "床位",
)
_BP_RE = re.compile(r"(?<!\d)(\d{2,3})/(\d{2,3})(?!\d)")
_BP_LABEL_RE = re.compile(r"血压|收缩压|舒张压|脉压|生命体征|(?<![A-Za-z])BP(?![A-Za-z])", re.IGNORECASE)
_BP_CONTEXT_RE = re.compile(r"血压|收缩压|舒张压|脉压|生命体征|mmHg|(?<![A-Za-z])BP(?![A-Za-z])", re.IGNORECASE)
_BP_PAGE_CONTEXT_RE = re.compile(r"血压|收缩压|舒张压|脉压|mmHg|(?<![A-Za-z])BP(?![A-Za-z])", re.IGNORECASE)
# 与血压同行的其他生理指标标签：数值前最近出现的是胎心/脉搏等标签时，不能把后面的“血压”标签套到前一个数值上
_NON_BP_LABEL_RE = re.compile(r"胎心(?:率)?|FHR|宫缩|脉搏|心率|呼吸|体温|血糖|胎动", re.IGNORECASE)
_FETAL_RANGE_RE = re.compile(r"(?<!\d)(?:1[6-9]\d|2\d\d)\s*[-~～]\s*\d+|(?<!\d)10\d\s*[-~～]\s*1[4-5]\d(?!\d)")
_FETAL_BEFORE_RE = re.compile(r"(?:胎心(?:率|基线|监护)?|FHR)\s*[:：]?\s*$", re.IGNORECASE)
_FETAL_UNIT_AFTER_RE = re.compile(r"^\s*(?:次/分|次/min|bpm)\b", re.IGNORECASE)
# 多胎妊娠程序判定：出生记录病案号副号（_1/_2/_3 或纯数字主号的 -1/-2/-3）
_BRANCH_SUFFIX_UNDERSCORE_RE = re.compile(r"^(?P<base>.+?)(?P<suffix>(?:_\d+)+)$")
_BRANCH_SUFFIX_HYPHEN_RE = re.compile(r"^(?P<base>\d{5,})(?P<suffix>-\d{1,2})$")
_MULTI_GESTATION_DIAG_RE = re.compile(r"双胎|双胞胎|多胎|多胞胎|三胎|四胎")
# 双胎/多胎胎心列同一格记录两个胎心率：142/153、153/160
_TWIN_FHR_CELL_RE = re.compile(r"^\s*(\d{2,3})\s*[/／]\s*(\d{2,3})\s*(?:次/分|次/min|bpm)?\s*$", re.IGNORECASE)
_TWIN_FHR_TEXT_RE = re.compile(r"(?:胎心(?:率)?|FHR)\s*[:：=]?\s*(\d{2,3})\s*[/／]\s*(\d{2,3})(?!\d)", re.IGNORECASE)
_KEY_EVENT_SNIPPET_RE = re.compile(
    r"跌倒|坠床|压疮|压力性损伤|非计划拔管|VTE|窒息|大出血|产后出血|抢救|输血|过敏|病危|病重|转科|转入|出院|死亡|Apgar|胎儿娩出|胎盘娩出|破膜|减速|NST"
)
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
    "typo_counts": "不规范用词统计",
    "gpal_by_doc": "各文书GPAL",
    "gpal_conflict": "GPAL是否跨文书冲突",
    "multiple_gestation": "多胎妊娠程序判定（双胎/三胎/多胎）",
    "narrow_pulse_pressure_bp": "窄脉压差血压记录(脉压<20mmHg)",
    "duplicate_timestamps_count": "重复时间戳数量",
    "duplicate_timestamps": "重复时间戳明细",
    "analgesia_mentions": "分娩镇痛提及次数",
    "pain_score_mentions": "疼痛评分提及次数",
}


@dataclass
class DocPacket:
    doc_code: str
    title: str
    pages: list[tuple[int, str]]  # [(page_no, text), ...]
    doc_id: int | str | None = None


@dataclass
class CaseDigest:
    header_summary: str
    timeline_lines: list[str]
    key_event_snippets: list[str]
    metrics: dict[str, Any] = field(default_factory=dict)
    doc_page_texts: dict[tuple[str, int], str] = field(default_factory=dict)
    detected_events: list[str] = field(default_factory=list)
    markdown_tables: list[tuple[str, str, int, str]] = field(default_factory=list)  # (doc_code, title, page_no, markdown)
    multi_fetal: dict[str, Any] = field(default_factory=dict)

    def _table_prompt_lines(self, max_chars: int) -> list[str]:
        entries = self.markdown_tables
        if not entries:
            return []

        def render(entry: tuple[str, str, int, str]) -> str:
            code, title, page_no, md = entry
            return f"[{code}] {title} 第{page_no}页（Markdown 原文）\n{md}"

        rendered = [render(e) for e in entries]
        if max_chars <= 0 or sum(len(x) + 1 for x in rendered) <= max_chars:
            return rendered
        # 超出预算时按文书轮流选页，尽量让每份文书都保留表格原文
        groups: dict[tuple[str, str], list[int]] = {}
        for idx, (code, title, _page, _md) in enumerate(entries):
            groups.setdefault((code, title), []).append(idx)
        selected: dict[int, str] = {}
        cursors = {key: 0 for key in groups}
        remaining = max_chars
        progressed = True
        while progressed and remaining > 300:
            progressed = False
            for key, idxs in groups.items():
                pos = cursors[key]
                if pos >= len(idxs):
                    continue
                text = rendered[idxs[pos]]
                if len(text) + 1 <= remaining:
                    selected[idxs[pos]] = text
                    remaining -= len(text) + 1
                    cursors[key] += 1
                    progressed = True
                else:
                    clipped = _clip_markdown_table(entries[idxs[pos]], remaining)
                    if clipped:
                        selected[idxs[pos]] = clipped
                        remaining -= len(clipped) + 1
                    cursors[key] = len(idxs)
                    progressed = True
        out = [selected[i] for i in sorted(selected)]
        omitted = len(entries) - len(selected)
        if omitted > 0:
            out.append(f"（其余 {omitted} 个表格页因篇幅限制省略；上方时间线已保留各文书关键记录及列名与数值）")
        return out

    def to_prompt_text(self, *, max_timeline_lines: int = 80, max_snippets: int = 20, max_table_chars: int = 22000) -> str:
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
            parts.extend(self.key_event_snippets if max_snippets <= 0 else self.key_event_snippets[:max_snippets])

        if self.markdown_tables:
            section_no = "五" if self.key_event_snippets else "四"
            parts.append(f"\n## {section_no}、文书原文（Markdown 表格与页面文字；表格列名与数值一一对应，仅用于按需核对可疑记录，不要逐行复述）")
            parts.extend(self._table_prompt_lines(max_table_chars))

        return "\n".join(parts)

    def combined_source_text(self) -> str:
        """合并所有传入模型的文本，供防幻觉回验。"""
        return self.to_prompt_text()


_HEADER_LABEL_WORDS = {
    "姓名", "性别", "年龄", "病案号", "住院号", "科室", "科别", "床号", "入院日期",
    "孕产次", "预产期", "胎位", "诊断", "备注", "日期", "时间",
}
_NEXT_HEADER_LABEL_RE = (
    r"(?:姓\s*名|性\s*别|年\s*龄|病\s*案\s*号|住\s*院\s*号|科\s*室|科\s*别|"
    r"床\s*号|入\s*院\s*日\s*期|孕\s*产\s*次|预\s*产\s*期|胎\s*位|诊\s*断|日\s*期|时\s*间)"
)


def _extract_header_fields(doc_code: str, title: str, first_page: str) -> dict[str, str]:
    compact_lines = [ln.strip() for ln in (first_page or "").splitlines() if ln.strip()][:20]
    head_text = "\n".join(compact_lines)
    # 兼容 HIS 无冒号表头与 Markdown 管道表头（如“| 姓名 | 张三 | 病案号 | 1009857_1 |”），与 audit._parse_identity_text 口径一致
    norm_head = re.sub(r"[|｜]", " ", head_text)

    def _until_next_label(rest: str) -> str:
        stop = re.search(rf"(?=\s*(?:{_NEXT_HEADER_LABEL_RE})|\n|[;；,，])", rest)
        return rest[: stop.start()] if stop else rest

    info: dict[str, str] = {"doc_code": doc_code, "title": title}
    if m := re.search(r"姓[ \t]*名[ \t]*[:：]?[ \t]*", norm_head):
        raw_name = _until_next_label(norm_head[m.end():]).strip()
        parts = [p for p in raw_name.split() if p]
        if parts:
            # 兼容 HIS 逐字空格姓名（如“唐 晓 岚”），同时避免吞入后续无标签列（如“张三 32岁”）
            if len(parts) >= 2 and all(len(p) == 1 and "\u4e00" <= p <= "\u9fff" for p in parts[:4]):
                cand_name = "".join(parts[:4])
            else:
                cand_name = parts[0]
            cand_name = cand_name.strip("·-_")
            if (
                2 <= len(cand_name) <= 12
                and re.fullmatch(r"[\u4e00-\u9fff·]+", cand_name)
                and cand_name not in _HEADER_LABEL_WORDS
            ):
                info["姓名"] = cand_name
    if m := re.search(r"(?:病[ \t]*案[ \t]*号|住[ \t]*院[ \t]*号)[ \t]*[:：]?[ \t]*", norm_head):
        raw_no = _until_next_label(norm_head[m.end():]).strip()
        tok = re.match(r"([A-Za-z0-9][A-Za-z0-9_\-]{2,29})", raw_no)
        if tok and tok.group(1) not in _HEADER_LABEL_WORDS and not re.match(r"^(?:19|20)\d{2}[-/.]\d{1,2}", tok.group(1)):
            info["病案号"] = tok.group(1).strip()
    if m := _GPAL_RE.search(norm_head):
        info["GPAL"] = f"G{m.group(1)}P{m.group(2)}A{m.group(3)}L{m.group(4)}"
    if m := _WEEK_RE.search(norm_head):
        info["孕周"] = re.sub(r"\s+", "", m.group(1))
    if m := re.search(r"床[ \t]*号[ \t]*[:：]?[ \t]*", norm_head):
        raw_bed = _until_next_label(norm_head[m.end():]).strip()
        tok = re.match(r"([A-Za-z0-9\u4e00-\u9fff]{1,10})", raw_bed)
        if (
            tok
            and tok.group(1) not in _HEADER_LABEL_WORDS
            and not re.match(r"^(?:19|20)\d{2}(?:$|[-/.])", tok.group(1))
            and not tok.group(1).startswith(("住院", "病案", "性别", "年龄", "科室"))
        ):
            info["床号"] = tok.group(1)
    if m := _DIAG_RE.search(head_text):
        info["诊断"] = m.group(1).strip()
    elif m := re.search(r"诊[ \t]*断[ \t]*[:：]?[ \t]*", norm_head):
        raw_diag = _until_next_label(norm_head[m.end():]).strip()
        if len(raw_diag) >= 2 and raw_diag not in _HEADER_LABEL_WORDS and not re.match(r"^[-_]+$", raw_diag):
            info["诊断"] = raw_diag[:100]
    # 分娩记录里的关键时间锚点
    norm_full = re.sub(r"[|｜]", " ", first_page or "")
    for label in ("宫缩规律时间", "破膜时间", "宫口开全时间", "胎儿娩出时间", "胎盘娩出时间"):
        lm = re.search(rf"{label}\s*[:：]?\s*(20\d{{2}}-\d{{2}}-\d{{2}}\s+\d{{2}}:\d{{2}})", norm_full)
        if lm:
            info[label] = lm.group(1)
    return info


def _valid_date(y: int, m: int, d: int) -> tuple[int, int, int] | None:
    try:
        date_cls(y, m, d)
        return y, m, d
    except ValueError:
        return None


def _valid_time(h: int, m: int) -> bool:
    return 0 <= int(h) <= 23 and 0 <= int(m) <= 59


def _is_header_noise(line: str) -> bool:
    return any(tag in line for tag in _HEADER_NOISE) or len(line) <= 1


_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")


def _split_md_table_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells = re.split(r"(?<!\\)\|", text)
    return [c.strip().replace("\\|", "|").replace("\\\\", "\\") for c in cells]


def _compact_markdown_table(lines: list[str]) -> str:
    """把表格块重排为紧凑管道格式（去掉单元格两侧空格），已有旧格式页文本也能在提示词层压缩。"""
    prefix: list[str] = []
    idx = 0
    while idx < len(lines) and not lines[idx].strip().startswith("|"):
        text_line = lines[idx].strip()
        # 兼容清理旧版本已入库的合成提示行，避免进入提示词与证据核验
        if text_line and not text_line.startswith("本页全空列"):
            prefix.append(text_line)
        idx += 1
    table = lines[idx:]
    if len(table) < 3:
        return ""
    headers = _split_md_table_row(table[0])
    width = len(headers)
    if width < 2:
        return ""
    raw_rows = []
    for ln in table[2:]:
        cells = _split_md_table_row(ln)
        raw_rows.append((cells + [""] * width)[:width])
    # 整页全空列直接不输出（不再合成“本页全空列”句子写入文本层）
    keep_cols = [j for j in range(width) if any(r[j].strip() for r in raw_rows)]
    if len(keep_cols) < 2:
        keep_cols = list(range(width))
    headers = [headers[j] for j in keep_cols]
    width = len(keep_cols)
    out = prefix + ["|" + "|".join(c or " " for c in headers) + "|", "|" + "|".join("---" for _ in range(width)) + "|"]
    for cells in raw_rows:
        out.append("|" + "|".join((cells[j] or " ") for j in keep_cols) + "|")
    return "\n".join(out)


def _extract_markdown_table_blocks(page_text: str) -> list[str]:
    """提取页面文本中的 GFM 管道表格块（统一输出紧凑格式，减少提示词字符量）。"""
    lines = (page_text or "").splitlines()
    blocks: list[str] = []
    i = 0
    while i < len(lines) - 1:
        if "|" in lines[i] and _MD_TABLE_SEP_RE.match(lines[i + 1] or ""):
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                j += 1
            block = _compact_markdown_table(lines[i:j])
            if block:
                blocks.append(block)
            i = j
        else:
            i += 1
    return blocks


def _remove_markdown_table_lines(page_text: str) -> str:
    lines = (page_text or "").splitlines()
    kept: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip().startswith("本页全空列"):
            i += 1
            continue
        if i + 1 < len(lines) and "|" in lines[i] and _MD_TABLE_SEP_RE.match(lines[i + 1] or ""):
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                i += 1
            continue
        kept.append(lines[i])
        i += 1
    return "\n".join(kept)


def _markdown_tables(page_text: str) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[tuple[list[str], list[list[str]]]] = []
    for block in _extract_markdown_table_blocks(page_text):
        lines = block.splitlines()
        start = next((k for k, ln in enumerate(lines) if ln.strip().startswith("|")), None)
        if start is None or len(lines) - start < 3:
            continue
        headers = [re.sub(r"\s+", "", c) for c in _split_md_table_row(lines[start])]
        rows = [_split_md_table_row(ln) for ln in lines[start + 2:] if ln.strip()]
        if headers and rows:
            tables.append((headers, rows))
    return tables


def _default_year() -> int:
    return date_cls.today().year


def _infer_year_from_texts(texts: list[str], fallback: int | None = None) -> int:
    """统计真实合法的完整日期年份（过滤 99 月等伪日期），用于兜底锚点。"""
    counts: Counter[int] = Counter()
    for t in texts:
        for m in _FULL_DATE_ANY_RE.finditer(str(t or "")):
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if _valid_date(y, mo, d):
                counts[y] += 1
    if counts:
        return counts.most_common(1)[0][0]
    return int(fallback) if fallback else _default_year()


def _resolve_yearless_years(
    items: list[tuple[int, int, int]],
    full_marks: list[tuple[int, tuple[int, int, int]]],
    anchor_year: int,
) -> dict[int, int]:
    """为无年份 (月, 日) 记录按相邻完整日期与前后顺序推断年份，支持跨年/跨月回绕。"""
    full_by_pos = {pos: d for pos, d in full_marks}
    items_by_pos: dict[int, list[tuple[int, int]]] = {}
    for pos, mo, d in items:
        items_by_pos.setdefault(pos, []).append((mo, d))
    positions = sorted(set(full_by_pos) | set(items_by_pos))
    full_positions = sorted(full_by_pos)
    prev_date: tuple[int, int, int] | None = None
    result: dict[int, int] = {}
    for pos in positions:
        if pos in full_by_pos and pos not in items_by_pos:
            prev_date = full_by_pos[pos]
            continue
        next_dates = [full_by_pos[p] for p in full_positions if p > pos]
        next_date = next_dates[0] if next_dates else None
        for mo, d in items_by_pos.get(pos, []):
            cand_years = {int(anchor_year) + off for off in range(-2, 3)}
            if prev_date is not None:
                cand_years.update((prev_date[0] - 1, prev_date[0], prev_date[0] + 1))
            if next_date is not None:
                cand_years.update((next_date[0] - 1, next_date[0], next_date[0] + 1))
            best_date: tuple[int, int, int] | None = None
            best_key: tuple[float, ...] | None = None
            for y in cand_years:
                yd = _valid_date(y, mo, d)
                if not yd:
                    continue
                cd = date_cls(*yd)
                if prev_date is not None and next_date is not None:
                    lo = date_cls(*prev_date).toordinal()
                    hi = date_cls(*next_date).toordinal()
                    co = cd.toordinal()
                    if lo <= co <= hi:
                        key = (0.0, float(max(0, co - lo)), float(abs(y - anchor_year)))
                    else:
                        outside = max(lo - co, co - hi, 0)
                        key = (1.0, float(outside), float(abs(y - anchor_year)))
                elif prev_date is not None:
                    delta = (cd - date_cls(*prev_date)).days
                    key = (0.0, float(abs(delta)) + (0.0 if delta >= 0 else 0.5), float(abs(y - anchor_year)))
                elif next_date is not None:
                    delta = (cd - date_cls(*next_date)).days
                    key = (0.0, float(abs(delta)) + (0.0 if delta <= 0 else 0.5), float(abs(y - anchor_year)))
                else:
                    key = (0.0, float(abs(y - anchor_year)), float(y))
                if best_key is None or key < best_key:
                    best_key = key
                    best_date = yd
            if best_date is not None:
                result[pos] = best_date[0]
                prev_date = best_date
        if pos in full_by_pos:
            prev_date = full_by_pos[pos]
    return result


def _markdown_row_timestamp(headers: list[str], row: list[str], default_year: int | None = None) -> str:
    default_year = int(default_year) if default_year else _default_year()
    def cell(idx: int) -> str:
        return row[idx].strip() if idx < len(row) else ""

    date_idx = next((i for i, h in enumerate(headers) if "日期" in h), None)
    time_idx = next((i for i, h in enumerate(headers) if "时间" in h and "日期" not in h), None)
    date_text = join_wrapped_date(cell(date_idx)) if date_idx is not None else ""
    time_text = cell(time_idx) if time_idx is not None else ""
    combined = f"{date_text} {time_text}".strip()
    m = _TS_FULL_RE.search(combined)
    if m:
        y, mo, d, hh, mm = m.groups()
        md = _valid_date(int(y), int(mo), int(d))
        if md and _valid_time(int(hh), int(mm)):
            return f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}"
    m2 = _TS_MD_RE.search(combined)
    if m2:
        mo, d, hh, mm = m2.groups()
        md = _valid_date(int(default_year), int(mo), int(d))
        if md and _valid_time(int(hh), int(mm)):
            return f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}"
    m3 = _TS_CN_MD_RE.search(combined)
    if m3:
        mo, d, hh, mm = m3.groups()
        md = _valid_date(int(default_year), int(mo), int(d))
        if md and _valid_time(int(hh), int(mm)):
            return f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}"
    date_val = None
    for candidate in (re.sub(r"\s+", "", date_text), re.sub(r"\s+", "", combined[:40])):
        md_date = _FULL_DATE_ANY_RE.search(candidate)
        if md_date:
            date_val = _valid_date(int(md_date.group(1)), int(md_date.group(2)), int(md_date.group(3)))
            if date_val:
                break
    # 中文无年份日期（如 12月31日 23:55）也要能进入表格时间线
    if date_val is None:
        cn_date = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?", date_text)
        if cn_date:
            date_val = _valid_date(int(default_year), int(cn_date.group(1)), int(cn_date.group(2)))
    mt = re.search(r"(\d{1,2})[:：](\d{2})", time_text) or re.search(r"(\d{1,2})[:：](\d{2})", date_text)
    if date_val and mt:
        hh, mm = int(mt.group(1)), int(mt.group(2))
        if _valid_time(hh, mm):
            return f"{date_val[0]:04d}-{date_val[1]:02d}-{date_val[2]:02d} {hh:02d}:{mm:02d}"
        return ""
    if not mt:
        # 只有日期列、没有时间列的表格（各类评估单）：保留日期级时间戳，避免整表进不了时间线
        if date_val:
            return f"{date_val[0]:04d}-{date_val[1]:02d}-{date_val[2]:02d}"
        md_only = re.search(r"(?<!\d)(\d{1,2})[-/.月](\d{1,2})日?(?!\d)", date_text)
        if md_only:
            md = _valid_date(int(default_year), int(md_only.group(1)), int(md_only.group(2)))
            if md:
                return f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d}"
    return ""


def _extract_cell_date_part(cell_value: str) -> str:
    """从日期/日期时间单元格中提取日期片段（不含时分），未含日期返回空串。"""
    raw = (cell_value or "").strip()
    if not raw:
        return ""
    m_ts = _TS_FULL_RE.search(raw)
    if m_ts:
        yd = _valid_date(int(m_ts.group(1)), int(m_ts.group(2)), int(m_ts.group(3)))
        if yd:
            return f"{yd[0]:04d}-{yd[1]:02d}-{yd[2]:02d}"
    fm = _FULL_DATE_ANY_RE.search(re.sub(r"\s+", "", raw))
    if fm:
        yd = _valid_date(int(fm.group(1)), int(fm.group(2)), int(fm.group(3)))
        if yd:
            return f"{yd[0]:04d}-{yd[1]:02d}-{yd[2]:02d}"
    m_cn = _TS_CN_MD_RE.search(raw) or re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?", raw)
    if m_cn and _valid_date(2000, int(m_cn.group(1)), int(m_cn.group(2))):
        return f"{int(m_cn.group(1))}月{int(m_cn.group(2))}日"
    m_md = _TS_MD_RE.search(raw) or re.search(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})(?!\d)", raw)
    if m_md and _valid_date(2000, int(m_md.group(1)), int(m_md.group(2))):
        return f"{int(m_md.group(1)):02d}-{int(m_md.group(2)):02d}"
    return ""


def _markdown_table_record_lines(headers: list[str], rows: list[list[str]], default_year: int | None = None, previous: tuple[int, int, int] | None = None) -> list[str]:
    """把 Markdown 表格的每行还原为“时间戳 + 列名=值”，避免只有数值而丢失列名。"""
    date_idx = next((i for i, h in enumerate(headers) if "日期" in h), None)
    time_idx = next((i for i, h in enumerate(headers) if "时间" in h and "日期" not in h), None)
    skip_idx = {i for i in (date_idx, time_idx) if i is not None}
    base_year = int(default_year) if default_year else _default_year()
    # 合并日期单元格在 Markdown 文本中表现为后续行日期列为空，或在合并“日期时间”列中仅写了时分（如 09:00）：
    # 向下继承同组日期，避免覆盖上一行日期导致同日后续时间行被丢弃。
    effective_rows = [list(row) for row in rows]
    if date_idx is not None:
        last_date = ""
        last_date_part = ""
        for row in effective_rows:
            cell_value = join_wrapped_date(row[date_idx]) if date_idx < len(row) else ""
            if date_idx < len(row):
                row[date_idx] = cell_value
            if cell_value:
                date_part = _extract_cell_date_part(cell_value)
                if date_part:
                    last_date = cell_value
                    last_date_part = date_part
                elif last_date_part and re.search(r"\d{1,2}[:：]\d{2}", cell_value):
                    while len(row) <= date_idx:
                        row.append("")
                    row[date_idx] = f"{last_date_part} {cell_value}"
                    last_date = row[date_idx]
            elif last_date:
                while len(row) <= date_idx:
                    row.append("")
                row[date_idx] = last_date_part if (time_idx is not None and last_date_part) else last_date
    full_marks: list[tuple[int, tuple[int, int, int]]] = []
    yearless_items: list[tuple[int, int, int]] = []
    if date_idx is not None:
        for r_idx, row in enumerate(effective_rows):
            date_cell = re.sub(r"\s+", "", row[date_idx] if r_idx < len(effective_rows) and date_idx < len(row) else "")
            if not date_cell:
                continue
            fm = _FULL_DATE_ANY_RE.search(date_cell)
            if fm:
                yd = _valid_date(int(fm.group(1)), int(fm.group(2)), int(fm.group(3)))
                if yd:
                    full_marks.append((r_idx, yd))
                continue
            ym = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?", date_cell) or re.search(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})(?!\d)", date_cell)
            if ym:
                yearless_items.append((r_idx, int(ym.group(1)), int(ym.group(2))))
    if previous:
        full_marks.insert(0, (-1, previous))
    row_years = _resolve_yearless_years(yearless_items, full_marks, base_year)
    out: list[str] = []
    for row_idx, row in enumerate(effective_rows):
        ts = _markdown_row_timestamp(headers, row, row_years.get(row_idx, base_year))
        if not ts:
            continue
        parts: list[str] = []
        for idx, h in enumerate(headers):
            if idx in skip_idx:
                continue
            value = row[idx].strip() if idx < len(row) else ""
            if not value:
                continue
            parts.append(f"{h or f'列{idx + 1}'}={value}")
        if parts:
            out.append(f"{ts} " + " ".join(parts))
    return out


def _clip_markdown_table(entry: tuple[str, str, int, str], max_chars: int) -> str:
    """预算不足时裁剪页面原文：保留表格前的页面文字以及表头、分隔行与能容纳的数据行。"""
    code, title, page_no, md = entry
    header = f"[{code}] {title} 第{page_no}页（Markdown 原文）"
    lines = md.splitlines()
    if not lines or len(header) + 2 >= max_chars:
        return ""
    table_start: int | None = None
    for idx in range(len(lines) - 1):
        if "|" in lines[idx] and _MD_TABLE_SEP_RE.match(lines[idx + 1] or ""):
            table_start = idx
            break
    kept = [header]
    used = len(header) + 1
    if table_start is None:
        for ln in lines:
            if used + len(ln) + 1 > max_chars:
                break
            kept.append(ln)
            used += len(ln) + 1
        return "\n".join(kept) if len(kept) > 1 else ""
    prefix = lines[:table_start]
    for ln in prefix:
        if used + len(ln) + 1 > max_chars:
            break
        kept.append(ln)
        used += len(ln) + 1
    for ln in lines[table_start:table_start + 2]:
        if used + len(ln) + 1 > max_chars:
            break
        kept.append(ln)
        used += len(ln) + 1
    data_rows = 0
    for ln in lines[table_start + 2:]:
        if used + len(ln) + 1 > max_chars:
            break
        kept.append(ln)
        used += len(ln) + 1
        data_rows += 1
    if len(kept) <= 1 or (not prefix and data_rows == 0):
        return ""
    return "\n".join(kept)


def _page_records(page_text: str, default_year: int | None = None, previous: tuple[int, int, int] | None = None) -> list[tuple[str, str]]:
    """把页面文本还原为 (时间戳, 记录正文)；Markdown 表格行按列名还原为“列名=值”。"""
    tables = _markdown_tables(page_text or "")
    if not tables:
        return _parse_plain_page_records(page_text, default_year, previous)
    records: list[tuple[str, str]] = []
    for headers, rows in tables:
        synthetic = _markdown_table_record_lines(headers, rows, default_year, previous)
        # 合成行已是“时间戳 列名=值”的确定格式，直接拆成记录；只有日期没有时间的行也保留日期级时间戳
        for line in synthetic:
            m = re.match(r"^(\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?) (.+)$", line)
            if m:
                records.append((m.group(1), m.group(2).strip()))
        if synthetic:
            previous = _record_date(synthetic[-1])
    plain = _remove_markdown_table_lines(page_text)
    if plain.strip():
        records.extend(_parse_plain_page_records(plain, default_year, previous))
    return records


def _parse_plain_page_records(page_text: str, default_year: int | None = None, previous: tuple[int, int, int] | None = None) -> list[tuple[str, str]]:
    """把纯文本 PDF 文本还原为 (时间戳, 记录正文) 列表，兼容 HIS 表格按列拆行/日期列折行的版面。"""
    default_year = int(default_year) if default_year else _default_year()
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

    # 默认日期：本页第一个完整日期，减少缺日期页的丢失；无年份日期按相邻完整日期顺序解析（支持跨年）
    current_date: tuple[int, int, int] | None = None
    full_marks: list[tuple[int, tuple[int, int, int]]] = []
    for i, ln in enumerate(lines):
        if previous and _is_header_noise(ln) and not _LEAD_FULL_DATE_RE.match(ln):
            continue  # 重复入院日期不是下一页的记录日期
        md_full = None
        if i in resolved:
            md_full = resolved[i]
        else:
            m0 = _FULL_DATE_ANY_RE.search(ln)
            if m0:
                md_full = _valid_date(int(m0.group(1)), int(m0.group(2)), int(m0.group(3)))
        if md_full:
            full_marks.append((i, md_full))
            if current_date is None:
                current_date = md_full
    def _date_only_match(idx: int) -> re.Match[str] | None:
        m = _LEAD_MD_ONLY_RE.match(lines[idx]) or _LEAD_CN_MD_ONLY_RE.match(lines[idx])
        if m:
            return m
        m = _LEAD_MD_ONLY_LOOSE_RE.match(lines[idx])
        if m:
            # “5.8”这类独立小数既可能是血糖值也可能是点号日期：仅当月份/日期至少一个为两位数，
            # 且下一行是合法时间行时才按日期处理，避免把后续记录改写到错误日期。
            if len(m.group(1)) == 1 and len(m.group(2)) == 1:
                return None
            if idx + 1 < len(lines):
                nt = _LEAD_TIME_RE.match(lines[idx + 1])
                if nt and _valid_time(int(nt.group(1)), int(nt.group(2))):
                    return m
        return None

    yearless_items: list[tuple[int, int, int]] = []
    for i, ln in enumerate(lines):
        if _FULL_DATE_ANY_RE.search(ln):
            continue
        ym = _LEAD_MD_DT_RE.match(ln) or _LEAD_CN_MD_DT_RE.match(ln) or _date_only_match(i) or _TS_MD_RE.search(ln) or _TS_CN_MD_RE.search(ln)
        if ym:
            yearless_items.append((i, int(ym.group(1)), int(ym.group(2))))
    if previous:
        full_marks.insert(0, (-1, previous))
        current_date = previous
    line_years = _resolve_yearless_years(yearless_items, full_marks, default_year)

    records: list[tuple[str, str]] = []
    pending: list[str] = []
    current_ts: str | None = None
    current_parts: list[str] = []

    def flush() -> None:
        nonlocal current_ts, current_parts
        if current_ts and current_parts:
            body = re.sub(r"\s+", " ", " ".join(current_parts)).strip()
            if body:
                records.append((current_ts, body))
        current_ts = None
        current_parts = []

    def start(ts: str, rest: str) -> None:
        nonlocal current_ts, current_parts, pending
        flush()
        current_ts = ts
        current_parts = [*pending, *([rest] if rest else [])]
        pending = []

    def keep_raw(ln: str) -> None:
        # 无效时刻不得生成时间点，但原始异常文本不能丢：挂到上一条记录正文或待下一条记录。
        if current_ts:
            current_parts.append(ln)
        elif len(pending) < 3:
            pending.append(ln)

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
            if mf.group(4) is not None:
                hh, mm = int(mf.group(4)), int(mf.group(5))
                if not (md and _valid_time(hh, mm)):
                    keep_raw(ln)
                    continue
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
            hh, mm = int(mmd.group(3)), int(mmd.group(4))
            md = _valid_date(line_years.get(i, default_year), int(mmd.group(1)), int(mmd.group(2)))
            if md and _valid_time(hh, mm):
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {hh:02d}:{mm:02d}", ln[mmd.end():].strip())
            else:
                keep_raw(ln)
            continue
        mcn = _LEAD_CN_MD_DT_RE.match(ln)
        if mcn:
            hh, mm = int(mcn.group(3)), int(mcn.group(4))
            md = _valid_date(line_years.get(i, default_year), int(mcn.group(1)), int(mcn.group(2)))
            if md and _valid_time(hh, mm):
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {hh:02d}:{mm:02d}", ln[mcn.end():].strip())
            else:
                keep_raw(ln)
            continue
        mdo = _date_only_match(i)
        if mdo:
            md = _valid_date(line_years.get(i, default_year), int(mdo.group(1)), int(mdo.group(2)))
            if md:
                current_date = md
                if current_ts:
                    flush()
                pending = []
                continue
        mt = _LEAD_TIME_RE.match(ln)
        if mt:
            hh, mm = int(mt.group(1)), int(mt.group(2))
            if current_date and _valid_time(hh, mm):
                ts = f"{current_date[0]:04d}-{current_date[1]:02d}-{current_date[2]:02d} {hh:02d}:{mm:02d}"
                start(ts, ln[mt.end():].strip())
            else:
                keep_raw(ln)
            continue
        # 非行首时间戳：兼容“宫缩规律时间：2026-12-20 13:06”等写法
        mfull = _TS_FULL_RE.search(ln)
        if mfull:
            y, mo, d, hh, mm = mfull.groups()
            md = _valid_date(int(y), int(mo), int(d))
            if md and _valid_time(int(hh), int(mm)):
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}", ln)
            else:
                keep_raw(ln)
            continue
        mmd2 = _TS_MD_RE.search(ln)
        if mmd2:
            mo, d, hh, mm = mmd2.groups()
            md = _valid_date(line_years.get(i, default_year), int(mo), int(d))
            if md and _valid_time(int(hh), int(mm)):
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}", ln)
            else:
                keep_raw(ln)
            continue
        mcn2 = _TS_CN_MD_RE.search(ln)
        if mcn2:
            mo, d, hh, mm = mcn2.groups()
            md = _valid_date(line_years.get(i, default_year), int(mo), int(d))
            if md and _valid_time(int(hh), int(mm)):
                current_date = md
                start(f"{md[0]:04d}-{md[1]:02d}-{md[2]:02d} {int(hh):02d}:{int(mm):02d}", ln)
            else:
                keep_raw(ln)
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


def _record_date(timestamp: str) -> tuple[int, int, int]:
    value = date_cls.fromisoformat(timestamp[:10])
    return value.year, value.month, value.day


def _parse_timeline_events(doc_code: str, page_no: int, records: list[tuple[str, str]]) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for ts_key, body in records:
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
        if is_key or len(body) > 18 or "=" in body:
            events.append((ts_key, f"[{ts_key} | {doc_code} P{page_no}] {body}"))
    return events


def _pain_metrics(text: str) -> tuple[int, int]:
    """同时支持正文、单列/多列评分表及连续无空行的表格；表头本身不算一次记录。"""
    analgesia = scores = 0
    score_cols: list[int] = []
    analgesia_cols: list[int] = []
    width = 0
    lines = text.splitlines()
    for i, line in enumerate(lines):
        handled_scores = handled_analgesia = False
        if "|" in line:
            cells = _split_md_table_row(line)
            if _MD_TABLE_SEP_RE.match(line):
                continue
            score_headers = [j for j, cell in enumerate(cells) if re.fullmatch(r"疼痛(?:评分|等级)(?:[（(].*?[）)])?", cell)]
            pain_headers = [j for j, cell in enumerate(cells) if cell == "分娩镇痛"]
            is_header = i + 1 < len(lines) and _MD_TABLE_SEP_RE.match(lines[i + 1])
            if is_header or (len(cells) == 1 and (score_headers or pain_headers)):
                score_cols, analgesia_cols, width = score_headers, pain_headers, len(cells)
                continue
            if width == len(cells):
                if score_cols:
                    scores += sum(bool(re.fullmatch(r"(?:10|[0-9])\s*分?", cells[j])) for j in score_cols)
                    handled_scores = True
                if analgesia_cols:
                    analgesia += sum(cells[j] in ("是", "有", "已行", "已实施", "√") for j in analgesia_cols)
                    handled_analgesia = True
        else:
            width = 0
        # 已按表格列计数的评分/镇痛不再从同一行文字里重复计数（如备注列写着“分娩镇痛后缓解”）
        if not handled_scores:
            scores += len(re.findall(r"疼痛(?:评分|等级)[\s|｜:：=]{0,8}(?:10|[0-9])(?!\d|\s*[-~～]\s*\d)", line))
        if not handled_analgesia:
            for m in re.finditer("分娩镇痛", line):
                before = line[:m.start()].rstrip()
                after = line[m.end():].lstrip(" ：:|｜=")
                if re.search(r"(?:无|未|未行|未用|未采用|未实施|未进行|未予|未接受|拒绝|不行|不予)$", before):
                    continue
                if re.match(r"(?:否|无|未|不|拒绝|是\s*[/、|｜ ]+\s*否)", after):
                    continue
                if not after and not before.strip("|｜ "):
                    continue
                analgesia += 1
    return analgesia, scores


def _has_abnormal_fetal_range(text: str) -> bool:
    """只在胎心/胎心率/FHR 明确语境下判定异常胎心数值范围，单位本身不能决定指标来源。"""
    for match in _FETAL_RANGE_RE.finditer(text):
        before = text[max(0, match.start() - 18): match.start()]
        if _FETAL_BEFORE_RE.search(before):
            return True
    return False


def _bp_context_ok(page_text: str, start: int, end: int) -> bool:
    """血压语境必须与数值在同一行（表格中则要求同列列为血压），不能用整页出现过一次血压兜底。"""
    line_start = page_text.rfind("\n", 0, start) + 1
    line_end = page_text.find("\n", end)
    if line_end < 0:
        line_end = len(page_text)
    line = page_text[line_start:line_end]
    local_start = max(0, start - line_start)
    local_end = min(len(line), end - line_start)
    before = line[:local_start]
    after = line[local_end:]
    # 同一行内必须由明确的血压/生命体征标签直接引出该数值；标签与数值之间不能夹着
    # 另一个斜线数值（如“血压 120/80 配比 110/98”中的第二个数值不是血压），
    # 也不能把前一个数值的单位“mmHg”误当成下一个数值的标签。
    last_bp_end = -1
    for label_match in _BP_LABEL_RE.finditer(before):
        if local_start - label_match.end() <= 24:
            last_bp_end = max(last_bp_end, label_match.end())
    last_non_bp_end = -1
    for label_match in _NON_BP_LABEL_RE.finditer(before):
        if local_start - label_match.end() <= 24:
            last_non_bp_end = max(last_non_bp_end, label_match.end())
    # “胎心 142/153 血压 110/98”中 142/153 之前最近的是胎心标签，不能被后面的血压标签误抓
    if last_non_bp_end > last_bp_end:
        return False
    last_label = None
    for label_match in _BP_LABEL_RE.finditer(before):
        if local_start - label_match.end() <= 24:
            last_label = label_match
    if last_label is not None and not _BP_RE.search(before[last_label.end():]):
        return True
    tail_context = _BP_CONTEXT_RE.search(after[:24])
    if tail_context is not None and not _BP_RE.search(after[: tail_context.start()]):
        return True
    # Markdown 表格：数值行的同列列名若为“血压/收缩压/舒张压/BP”等，仍按血压记录处理
    if "|" not in line:
        return False
    lines_before = page_text[:line_start].splitlines()
    line_idx = len(lines_before)
    all_lines = page_text.splitlines()
    header: str | None = None
    cursor = line_idx - 1
    while cursor >= 1:
        if _MD_TABLE_SEP_RE.match(all_lines[cursor] or ""):
            header = all_lines[cursor - 1]
            break
        if "|" not in (all_lines[cursor] or ""):
            break
        cursor -= 1
    if not header:
        return False
    prefix = line[:local_start]
    pipe_count = len(re.findall(r"(?<!\\)\|", prefix))
    col = pipe_count - 1 if line.lstrip().startswith("|") else pipe_count
    cells = _split_md_table_row(header)
    return 0 <= col < len(cells) and bool(_BP_LABEL_RE.search(cells[col]))


def _split_branch_no(value: Any) -> tuple[str, str]:
    """拆分病案号/住院号主号与副号后缀：1009857_1 → (1009857, _1)，1009857-2 → (1009857, -2)。"""
    text = str(value or "").strip()
    if not text:
        return "", ""
    m = _BRANCH_SUFFIX_UNDERSCORE_RE.match(text)
    if m and m.group("base").strip("_-"):
        return m.group("base"), m.group("suffix")
    m = _BRANCH_SUFFIX_HYPHEN_RE.match(text)
    if m:
        return m.group("base"), m.group("suffix")
    return text, ""


def _branch_index(suffix: str) -> str:
    nums = re.findall(r"\d+", str(suffix or ""))
    return nums[-1] if nums else str(suffix or "")


def _multi_birth_label(count: int) -> str:
    return {2: "双胎", 3: "三胎"}.get(count, f"多胎（{count}胎）")


def _valid_twin_fhr_pair(a: Any, b: Any) -> str | None:
    try:
        va, vb = int(a), int(b)
    except (TypeError, ValueError):
        return None
    if 60 <= va <= 240 and 60 <= vb <= 240:
        return f"{va}/{vb}"
    return None


def _twin_fhr_pairs(page_text: str) -> list[str]:
    """识别胎心列/胎心标签后的双值记录（双胎/多胎两个胎儿胎心率，如 142/153）。"""
    text = str(page_text or "")
    pairs: list[str] = []
    for headers, rows in _markdown_tables(text):
        fhr_cols = [i for i, h in enumerate(headers) if "胎心" in h]
        if not fhr_cols:
            continue
        for row in rows:
            for idx in fhr_cols:
                cell = row[idx].strip() if idx < len(row) else ""
                m = _TWIN_FHR_CELL_RE.match(cell)
                if m:
                    pair = _valid_twin_fhr_pair(m.group(1), m.group(2))
                    if pair:
                        pairs.append(pair)
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            continue  # 表格行已按列名处理，避免重复计数
        for m in _TWIN_FHR_TEXT_RE.finditer(line):
            pair = _valid_twin_fhr_pair(m.group(1), m.group(2))
            if pair:
                pairs.append(pair)
    return pairs


def build_case_digest(docs: list[DocPacket], admission_date: str | None = None) -> CaseDigest:
    """将同一患者的全部文书拼装为 CaseDigest（表头对比 + 时间线 + 确定性指标）。"""
    header_rows: list[str] = []
    all_events: list[tuple[str, str]] = []
    key_snippets: list[str] = []
    seen_key_snippets: set[str] = set()
    doc_page_texts: dict[tuple[str, int], str] = {}
    markdown_tables: list[tuple[str, str, int, str]] = []
    metrics: dict[str, Any] = {}
    detected_events: set[str] = set()

    typo_counts: Counter[str] = Counter()
    narrow_bp_events: list[str] = []
    bp_pair_values: list[str] = []
    dup_ts_rows: list[str] = []
    key_outcome_parts: list[str] = []
    birth_record_entries: list[tuple[str, str]] = []
    twin_fhr_values: list[str] = []
    twin_fhr_pages: list[str] = []
    multi_diag_mentions: list[str] = []
    analgesia_count = 0
    pain_score_count = 0
    gpal_values_by_doc: dict[str, str] = {}
    seen_doc_ts: dict[tuple[str, str], int] = {}
    anchor_year: int | None = None
    adm_m = re.match(r"^\s*((?:19|20)\d{2})", str(admission_date or ""))
    if adm_m:
        anchor_year = int(adm_m.group(1))
    case_default_year = anchor_year or _infer_year_from_texts([text for d in docs for _, text in d.pages])

    code_counts = Counter(d.doc_code for d in docs if d.pages)
    base_labels: dict[int, str] = {}
    for idx, d in enumerate(docs):
        base_labels[idx] = d.doc_code if code_counts[d.doc_code] == 1 else f"{d.doc_code}({d.title})"
    label_counts = Counter(base_labels.values())

    for doc_idx, doc in enumerate(docs):
        if not doc.pages:
            continue
        unique_tag = str(doc.doc_id) if doc.doc_id is not None else str(doc_idx)
        doc_key = f"{doc.doc_code}#{unique_tag}"
        # line_code 保持单份代码文书原样；同代码多份文书追加 #doc_id/序号，在摘要与标题匹配中均可区分
        line_code = doc.doc_code if code_counts[doc.doc_code] == 1 else f"{doc.doc_code}#{unique_tag}"
        base_label = base_labels[doc_idx]
        doc_label = f"{base_label}#{unique_tag}" if label_counts[base_label] > 1 else base_label
        # 表头摘要
        first_page_text = doc.pages[0][1]
        h = _extract_header_fields(doc.doc_code, doc.title, first_page_text)
        row_parts = [f"{k}={v}" for k, v in h.items() if k not in ("doc_code", "title")]
        header_rows.append(
            f"- [{line_code}] {doc.title}（{len(doc.pages)}页）："
            + ("；".join(row_parts) if row_parts else "（表头字段未自动提取）")
        )
        if "GPAL" in h:
            gpal_values_by_doc[doc_label] = h["GPAL"]
        if str(doc.doc_code or "").upper() == "XSE" or "出生记录" in str(doc.title or ""):
            birth_no = str(h.get("病案号") or "").strip()
            if birth_no:
                birth_record_entries.append((line_code, birth_no))
        diag_hit = _MULTI_GESTATION_DIAG_RE.search(str(h.get("诊断") or ""))
        if diag_hit:
            multi_diag_mentions.append(f"{line_code} 诊断含“{diag_hit.group(0)}”")

        # 分娩记录关键时间锚点注入时间线
        for label in ("宫缩规律时间", "破膜时间", "宫口开全时间", "胎儿娩出时间", "胎盘娩出时间"):
            if label in h:
                all_events.append((h[label], f"[{h[label]} | {line_code} P1] 事件={label}"))

        full_doc_text_parts: list[str] = []
        previous_date = None  # 只在同一文书内延续上页末条记录日期
        for page_no, page_text in doc.pages:
            doc_page_texts[(line_code, int(page_no))] = page_text
            full_doc_text_parts.append(page_text)
            # 整页 Markdown 原文（含表格上下的页眉字段、备注、诊断等页面文字）都要交给模型核对，
            # 只放表格块会让“出生时间/羊水情况/复苏方法”等非表格字段在摘要包中丢失。
            if str(page_text or "").strip():
                markdown_tables.append((line_code, doc.title, int(page_no), str(page_text).strip()))

            # 关键事件原文切片（供知识库检索与摘要包“关键事件原文切片”段使用）
            for raw_line in str(page_text or "").splitlines():
                line = re.sub(r"\s+", " ", raw_line).strip()
                if not line or len(line) < 2 or _MD_TABLE_SEP_RE.match(line):
                    continue
                if _KEY_EVENT_SNIPPET_RE.search(line):
                    snippet = f"[{line_code} P{page_no}] {line[:240]}"
                    if snippet not in seen_key_snippets:
                        seen_key_snippets.add(snippet)
                        key_snippets.append(snippet)

            # 时间线事件抽取
            records = _page_records(page_text, case_default_year, previous_date)
            if records:
                previous_date = _record_date(records[-1][0])
            all_events.extend(_parse_timeline_events(line_code, page_no, records))

            # 统计错别字 / 不规范缩写
            for bad in _TYPO_MAP:
                cnt = page_text.count(bad)
                if cnt:
                    typo_counts[f"{doc.doc_code}:{bad}"] += cnt

            # 双胎/多胎胎心列双值记录（如 胎心 142/153）
            page_twin_fhr = _twin_fhr_pairs(page_text)
            if page_twin_fhr:
                twin_fhr_values.extend(page_twin_fhr)
                twin_fhr_pages.append(f"{line_code} P{page_no}")

            # 血压脉压差异常（< 20 mmHg）；要求同一行/表格同列存在血压语境，避免误抓普通比值/配比
            for bp_match in _BP_RE.finditer(page_text):
                sbp, dbp = int(bp_match.group(1)), int(bp_match.group(2))
                if not (70 <= sbp <= 260 and 30 <= dbp <= 160):
                    continue
                if not _bp_context_ok(page_text, bp_match.start(), bp_match.end()):
                    continue
                bp_pair_values.append(f"{sbp}/{dbp}")
                if (sbp - dbp) < 20:
                    narrow_bp_events.append(f"{line_code} P{page_no}: {sbp}/{dbp} (脉压={sbp-dbp})")

            # 重复时间戳检测（按文书解析出的记录行统计，避免页眉/汇总中的同一时间被重复计入）
            for ts_key, _body in records:
                if len(ts_key) <= 10:  # 仅统计带具体时分的完整时间戳
                    continue
                key = (doc_key, ts_key)
                seen_doc_ts[key] = seen_doc_ts.get(key, 0) + 1
                if seen_doc_ts[key] == 2:
                    dup_ts_rows.append(f"{doc_label}: {ts_key}")

        full_text = "\n".join(full_doc_text_parts)
        # 关键结局（分娩时间/Apgar/出生体重）单独注入指标区，帮助模型闭合“异常→分娩”链条
        for outcome_pattern in (r"胎儿娩出时间[^\n]{0,60}", r"胎盘娩出时间[^\n]{0,60}", r"Apgar[^\n]{0,80}"):
            outcome_match = re.search(outcome_pattern, full_text)
            if outcome_match:
                outcome_text = outcome_match.group(0).strip()
                if outcome_text and outcome_text not in key_outcome_parts:
                    key_outcome_parts.append(outcome_text)
        for page_text in full_doc_text_parts:
            analgesia, scores = _pain_metrics(page_text)
            analgesia_count += analgesia
            pain_score_count += scores
            if analgesia or scores:
                detected_events.add("疼痛评估")
        if "缩宫素" in full_text or "催产素" in full_text:
            detected_events.add("缩宫素催产")
        if _has_abnormal_fetal_range(full_text):
            detected_events.add("胎心异常")

    # 双胎/多胎（双胞胎/三胎等）程序判定：多份出生记录病案号副号不同、胎心列双值、诊断提及
    birth_groups: dict[str, list[tuple[str, str, str]]] = {}
    for code, number in birth_record_entries:
        base, suffix = _split_branch_no(number)
        if suffix:
            birth_groups.setdefault(base, []).append((code, number, suffix))
    multi_evidence: list[str] = []
    multi_type = ""
    birth_record_numbers: list[str] = []
    birth_record_bases: list[str] = []
    birth_fetus_count = 0
    for base, items in birth_groups.items():
        indexes = {_branch_index(suffix) for _code, _number, suffix in items}
        if len(indexes) < 2:
            continue
        ordered_indexes = sorted(indexes, key=lambda x: (int(x) if x.isdigit() else 999, x))
        count = len(ordered_indexes)
        label = _multi_birth_label(count)
        detail = "、".join(f"{code} 病案号 {number}" for code, number, _suffix in items)
        suffix_display = "/".join(sorted({suffix for _c, _n, suffix in items}, key=_branch_index))
        multi_evidence.append(
            f"出生记录病案号副号：{detail}（主号 {base} 相同，副号 {suffix_display} 不同）→ {label}"
        )
        birth_record_numbers.extend(number for _code, number, _suffix in items)
        birth_record_bases.append(base)
        if count > birth_fetus_count:
            birth_fetus_count = count
            multi_type = label
    if len(twin_fhr_values) >= 2:
        unique_fhr = list(dict.fromkeys(twin_fhr_values))
        locations = "、".join(dict.fromkeys(twin_fhr_pages[:6]))
        multi_evidence.append(
            f"胎心列双值：{locations} 的胎心列共 {len(twin_fhr_values)} 行记录两个数值（如 {'、'.join(unique_fhr[:4])}），"
            "为双胎/多胎两个胎儿的胎心率分别记录，两值高低顺序均属正常"
        )
        if not multi_type:
            multi_type = "双胎/多胎"
    if multi_diag_mentions:
        multi_evidence.append("诊断提及：" + "、".join(dict.fromkeys(multi_diag_mentions)))
        if not multi_type:
            first_mention = multi_diag_mentions[0]
            m = re.search(r"含“(.+?)”", first_mention)
            multi_type = m.group(1) if m else "双胎/多胎"
    multi_detected = bool(multi_evidence)
    if multi_detected:
        detected_events.add("多胎妊娠")
    multi_fetal_info = {
        "detected": multi_detected,
        "type": multi_type,
        "evidence": multi_evidence,
        "birth_record_numbers": sorted(set(birth_record_numbers)),
        "birth_record_bases": sorted(set(birth_record_bases)),
        "birth_fetus_count": birth_fetus_count,
        "twin_fetal_heart_values": list(dict.fromkeys(twin_fhr_values)),
        "twin_fetal_heart_pages": list(dict.fromkeys(twin_fhr_pages)),
        "twin_fetal_heart_count": len(twin_fhr_values),
        "bp_pair_values": list(dict.fromkeys(bp_pair_values)),
        "diagnosis_mentions": list(dict.fromkeys(multi_diag_mentions)),
    }

    # 按时间排序并去重
    all_events.sort(key=lambda item: item[0])
    seen_lines: set[str] = set()
    timeline_lines: list[str] = []
    for _, line in all_events:
        if line not in seen_lines:
            seen_lines.add(line)
            timeline_lines.append(line)

    # 确定性指标汇总（供防幻觉缺失类校验使用）
    metrics["typo_counts"] = dict(typo_counts)
    metrics["gpal_by_doc"] = gpal_values_by_doc
    metrics["gpal_conflict"] = len(set(gpal_values_by_doc.values())) > 1
    if key_outcome_parts:
        metrics["key_outcomes"] = "；".join(key_outcome_parts[:6])
    if multi_detected:
        metrics["multiple_gestation"] = f"{multi_type}。依据：" + "；".join(multi_evidence)
    if narrow_bp_events:
        metrics["narrow_pulse_pressure_bp"] = narrow_bp_events[:10]
    if dup_ts_rows:
        metrics["duplicate_timestamps_count"] = len(dup_ts_rows)
        metrics["duplicate_timestamps"] = dup_ts_rows[:10]
    if analgesia_count:
        metrics["analgesia_mentions"] = analgesia_count
        metrics["pain_score_mentions"] = pain_score_count
    elif pain_score_count:
        metrics["pain_score_mentions"] = pain_score_count

    return CaseDigest(
        header_summary="\n".join(header_rows),
        timeline_lines=timeline_lines,
        key_event_snippets=key_snippets,
        metrics=metrics,
        doc_page_texts=doc_page_texts,
        detected_events=sorted(detected_events),
        markdown_tables=markdown_tables,
        multi_fetal=multi_fetal_info,
    )


__all__ = ["CaseDigest", "DocPacket", "build_case_digest"]

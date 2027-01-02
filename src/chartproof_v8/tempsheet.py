"""电子体温单：按坐标把图形表还原为“每日一行”的表格。

HIS 导出的体温单没有单元格文字表，体温（✘）、脉搏（●）、心率（○）、疼痛（▲/△）是画在网格上的符号，
血压、大便、体重等数字也只靠横向位置对应日期。逐行压平成文本后数值与日期脱钩，既无法核对也容易误判，
因此在解析阶段就用网格线与符号坐标还原数值。无法确认网格时返回 None，由调用方保留原文本。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

SLOT_HOURS = (3, 7, 11, 15, 19, 23)
DAYS_PER_PAGE = 7
# 符号墨迹中心相对字符框中心的上移量（以字号为单位）；按同一患者危重单/生命体征单同时点数值校准
_SYMBOL_OFFSET = {"✘": 0.34, "●": 0.05, "○": 0.05, "▲": 0.34, "△": 0.34}

# (字段, 表头, 左侧标签正则)
_ROW_LABELS: tuple[tuple[str, str], ...] = (
    ("resp", r"^呼吸"),
    ("stool", r"^大便"),
    ("urine", r"^尿量"),
    ("sputum", r"^痰量"),
    ("vomit", r"^呕吐量"),
    ("drain", r"引流量"),
    ("out_total", r"^总量"),
    ("intake", r"^入量"),
    ("bp", r"^血压"),
    ("weight", r"^体重"),
    ("height", r"^身高"),
    ("postop", r"^手术后"),
    ("stay", r"^住院天数"),
)

COLUMNS: tuple[tuple[str, str], ...] = (
    ("date", "日期"),
    ("stay", "住院天数"),
    ("temp", "体温℃"),
    ("pulse", "脉搏(次/分)"),
    ("heart", "心率(次/分)"),
    ("resp", "呼吸(次/分)"),
    ("pain", "疼痛评分"),
    ("bp", "血压(mmHg)"),
    ("stool", "大便(次/日)"),
    ("urine", "尿量(ml)"),
    ("drain", "引流量(ml)"),
    ("out_total", "总出量(ml)"),
    ("intake", "入量(ml)"),
    ("weight", "体重(Kg)"),
    ("height", "身高(cm)"),
    ("postop", "手术后天数"),
    ("event", "事件"),
)
# 没有任何数据时不必输出的次要列；体温、血压、大便等必查项即使整列为空也要保留列名
_OPTIONAL_COLUMNS = {"heart", "drain", "postop"}


@dataclass
class SheetDay:
    index: int
    values: dict[str, str] = field(default_factory=dict)


@dataclass
class TemperatureSheet:
    header_lines: list[str]
    days: list[SheetDay]

    def to_markdown(self) -> str:
        used = [(k, h) for k, h in COLUMNS if k not in _OPTIONAL_COLUMNS or any(d.values.get(k) for d in self.days)]
        lines = [*self.header_lines, ""] if self.header_lines else []
        lines.append("|" + "|".join(h for _k, h in used) + "|")
        lines.append("|" + "|".join("---" for _ in used) + "|")
        for day in self.days:
            lines.append("|" + "|".join(day.values.get(k) or " " for k, _h in used) + "|")
        return "\n".join(lines)


def _center(c: dict[str, Any]) -> tuple[float, float]:
    return (float(c["x0"]) + float(c["x1"])) / 2, (float(c["top"]) + float(c["bottom"])) / 2


def _merge(values: list[float], tol: float = 2.0) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _even(values: Sequence[float], tolerance: float = 0.12) -> bool:
    gaps = [b - a for a, b in zip(values, values[1:], strict=False)]
    if not gaps:
        return False
    mean = sum(gaps) / len(gaps)
    return mean > 0 and all(abs(g - mean) <= mean * tolerance for g in gaps)


def _rows_by_y(chars: list[dict[str, Any]], tol: float = 3.5) -> list[list[dict[str, Any]]]:
    rows: list[list[dict[str, Any]]] = []
    for c in sorted(chars, key=lambda c: _center(c)[1]):
        if rows and abs(_center(c)[1] - _center(rows[-1][-1])[1]) <= tol:
            rows[-1].append(c)
        else:
            rows.append([c])
    return [sorted(r, key=lambda c: float(c["x0"])) for r in rows]


def _grid(page: Any) -> tuple[list[float], list[float]] | None:
    """返回 (8 条日界竖线 x, 42℃…34℃ 共 9 条横线 y)。"""
    shapes = [*page.lines, *page.rects]
    xs = _merge([float(s["x0"]) for s in shapes if float(s["height"]) > page.height * 0.25 and float(s["width"]) < 3 and float(s["x0"]) > 5])
    day_x: list[float] = []
    for i in range(len(xs) - DAYS_PER_PAGE):
        window = xs[i: i + DAYS_PER_PAGE + 1]
        if window[1] - window[0] > page.width * 0.06 and _even(window):
            day_x = window
            break
    if not day_x:
        return None
    full = [
        s for s in shapes
        if float(s["width"]) > (day_x[-1] - day_x[0]) * 0.9 and float(s["height"]) < 3 and float(s["top"]) > 5
    ]
    ys = _merge([float(s["top"]) for s in full])
    for i in range(len(ys) - 8):
        window = ys[i: i + 9]
        if window[1] - window[0] > page.height * 0.03 and _even(window):
            return day_x, window
    return None


def _num(value: float, digits: int = 0) -> str:
    return f"{value:.{digits}f}" if digits else str(int(round(value)))


def extract_temperature_sheet(page: Any, *, admission: date | None = None) -> TemperatureSheet | None:
    """识别并还原一页体温单；不是体温单或网格无法确认时返回 None。"""
    chars = [c for c in page.chars if str(c.get("text") or "").strip()]
    compact = "".join(str(c["text"]) for c in chars)
    if "体温记录单" not in compact and not ("住院天数" in compact and "大便" in compact):
        return None
    grid = _grid(page)
    if grid is None:
        return None
    day_x, temp_y = grid
    if admission is None and (m := re.search(r"入院日期[:：]?(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", compact)):
        try:
            # 旧版导出的日期行是图片：用表头入院日期加住院天数推算
            admission = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            admission = None
    left, right = day_x[0], day_x[-1]
    day_width = (right - left) / DAYS_PER_PAGE
    slot_width = day_width / len(SLOT_HOURS)
    degree = (temp_y[-1] - temp_y[0]) / 8

    def day_of(x: float) -> int:
        return min(DAYS_PER_PAGE - 1, max(0, int((x - left) / day_width)))

    def slot_of(x: float) -> int:
        rel = (x - left) - day_of(x) * day_width
        return min(len(SLOT_HOURS) - 1, max(0, int(rel / slot_width)))

    # 左侧标签列决定下半部分每一行的含义
    label_rows = _rows_by_y([c for c in chars if _center(c)[0] < left and _center(c)[1] > temp_y[-1] - 2])
    row_y: dict[str, float] = {}
    for row in label_rows:
        text = re.sub(r"\s+", "", "".join(str(c["text"]) for c in row))
        text = re.sub(r"^[出量](?=(?:尿|痰|呕|引|总))", "", text)
        for key, pattern in _ROW_LABELS:
            if key not in row_y and re.search(pattern, text):
                row_y[key] = sum(_center(c)[1] for c in row) / len(row)
                break
    if "stay" not in row_y or "bp" not in row_y or "stool" not in row_y:
        return None

    body = [c for c in chars if left <= _center(c)[0] <= right]
    cells: dict[tuple[int, str], list[dict[str, Any]]] = {}
    resp_top = temp_y[-1] - 4
    resp_bottom = (row_y.get("resp", temp_y[-1]) + row_y["stool"]) / 2 + 2
    legend_y = row_y["stay"] + 9
    lower = {k: y for k, y in row_y.items() if k != "resp"}
    symbols: dict[str, dict[tuple[int, int], list[float]]] = {"✘": {}, "●": {}, "○": {}, "▲": {}, "△": {}}
    resp: dict[tuple[int, int], list[dict[str, Any]]] = {}
    events: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for c in body:
        x, y = _center(c)
        text = str(c["text"])
        if text in symbols:
            if y < resp_bottom:
                symbols[text].setdefault((day_of(x), slot_of(x)), []).append(y - float(c.get("size") or 8.0) * _SYMBOL_OFFSET[text])
            continue
        if temp_y[0] - 6 <= y < resp_top:
            if re.match(r"[\u4e00-\u9fff]", text):
                events.setdefault((day_of(x), slot_of(x)), []).append(c)
        elif resp_top <= y <= resp_bottom:
            if text.isdigit():
                resp.setdefault((day_of(x), slot_of(x)), []).append(c)
        elif resp_bottom < y < legend_y:
            key = min(lower, key=lambda k: abs(lower[k] - y))
            cells.setdefault((day_of(x), key), []).append(c)

    def join_cell(items: list[dict[str, Any]]) -> str:
        out: list[str] = []
        for row in _rows_by_y(items):
            text, prev = "", None
            for c in row:
                if prev is not None and float(c["x0"]) - float(prev["x1"]) > float(c.get("size") or 8.0) * 0.3:
                    text += " "
                text += str(c["text"])
                prev = c
            out.append(text)
        return " ".join(out).strip()

    def series(mark: str, convert: Any) -> dict[int, list[tuple[int, str]]]:
        out: dict[int, list[tuple[int, str]]] = {}
        for (day, slot), ys in sorted(symbols[mark].items()):
            # 同一符号会被重复描画几十次；同一时点真正的不同数值（降温后复测等）分别保留
            for y in _merge(ys, tol=1.5):
                out.setdefault(day, []).append((SLOT_HOURS[slot], convert(y)))
        return out

    base_y = temp_y[-1]
    temp = series("✘", lambda y: _num(34 + (base_y - y) / degree, 1))
    pulse = series("●", lambda y: _num(20 + (base_y - y) / degree * 20))
    heart = series("○", lambda y: _num(20 + (base_y - y) / degree * 20))

    def pain_score(y: float) -> str:
        # 疼痛标尺：35℃ 线为 10 分、34℃ 线为 0 分
        return str(min(10, max(0, int(round((base_y - y) / degree * 10)))))

    # ▲ 字形墨迹居中，不适用 ✘/● 的偏移：按最靠近 0 分线的符号归零
    pain_raw = [y for group in symbols["▲"].values() for y in group]
    shift = 0.0
    if pain_raw:
        lowest = max(pain_raw)
        if abs(base_y - lowest) < degree * 0.12:
            shift = base_y - lowest
    pain = series("▲", lambda y: pain_score(y + shift))
    relief = series("△", lambda y: pain_score(y + shift))

    def resp_values(day: int) -> list[tuple[int, str]]:
        out: list[tuple[int, str]] = []
        for (d, slot), items in sorted(resp.items()):
            if d != day:
                continue
            for row in _rows_by_y(items):
                value = "".join(str(c["text"]) for c in row)
                if value:
                    out.append((SLOT_HOURS[slot], value))
        return out

    def fmt(items: list[tuple[int, str]] | None) -> str:
        return " ".join(f"{hour}时{value}" for hour, value in items or [])

    dates = _header_dates(chars, temp_y[0], left, day_of)
    days: list[SheetDay] = []
    for d in range(DAYS_PER_PAGE):
        values = {key: join_cell(items) for (day, key), items in cells.items() if day == d}
        values["temp"] = fmt(temp.get(d))
        values["pulse"] = fmt(pulse.get(d))
        values["heart"] = fmt(heart.get(d))
        values["resp"] = fmt(resp_values(d))
        pain_text = fmt(pain.get(d))
        if relief.get(d):
            pain_text = f"{pain_text} 止痛后{fmt(relief[d])}".strip()
        values["pain"] = pain_text
        event_texts = [
            "".join(str(c["text"]) for c in sorted(items, key=lambda c: float(c["top"])))
            for (day, _slot), items in sorted(events.items()) if day == d
        ]
        values["event"] = " ".join(event_texts)
        stay = re.sub(r"\D", "", values.get("stay") or "")
        day_date = dates.get(d)
        if day_date is None and admission is not None and stay:
            day_date = admission + timedelta(days=int(stay) - 1)
        values["date"] = day_date.isoformat() if day_date else ""
        values["stay"] = stay
        days.append(SheetDay(d, values))

    data_keys = [k for k, _h in COLUMNS if k not in ("date", "stay", "postop")]
    filled = [d.index for d in days if any(d.values.get(k) for k in data_keys)]
    if not filled or not any(d.values["date"] for d in days):
        return None
    days = days[: max(filled) + 1]  # 之后是尚未到来的日期，不能当作漏记
    for day in days:
        day.values = {k: re.sub(r"\s+", " ", v).replace("|", "/").strip() for k, v in day.values.items()}
    return TemperatureSheet(_header_lines(chars, temp_y[0]), days)


def _header_dates(chars: list[dict[str, Any]], grid_top: float, left: float, day_of: Any) -> dict[int, date]:
    """表头日期行：首日写全“2026.12.20”，其后只写日（跨月/跨年时可能写“1.1”或“2027.1.1”）。"""
    rows = _rows_by_y([c for c in chars if _center(c)[1] < grid_top and _center(c)[0] > left])
    for row in rows:
        by_day: dict[int, str] = {}
        for c in row:
            d = day_of(_center(c)[0])
            by_day[d] = by_day.get(d, "") + str(c["text"])
        first = re.fullmatch(r"(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})", by_day.get(0, ""))
        if not first:
            continue
        try:
            start = date(int(first.group(1)), int(first.group(2)), int(first.group(3)))
        except ValueError:
            return {}
        out = {0: start}
        for d in range(1, DAYS_PER_PAGE):
            expected = start + timedelta(days=d)
            tail = re.search(r"(\d{1,2})$", by_day.get(d, ""))
            if tail and int(tail.group(1)) == expected.day:
                out[d] = expected
        return out
    return {}


def _header_lines(chars: list[dict[str, Any]], grid_top: float) -> list[str]:
    """标题与身份栏；日期行、时刻行已进入表格，不再重复输出。"""
    out: list[str] = []
    for row in _rows_by_y([c for c in chars if _center(c)[1] < grid_top], tol=2.5):
        text, prev = "", None
        for c in row:
            if prev is not None and float(c["x0"]) - float(prev["x1"]) > float(c.get("size") or 9.0) * 0.45:
                text += "  "
            text += str(c["text"])
            prev = c
        squeezed = re.sub(r"\s+", "", text)
        if squeezed.startswith(("日期", "脉搏", "(次/分)")) or re.fullmatch(r"[\d.\-/]+", squeezed):
            continue
        if re.fullmatch(r"(?:[\u4e00-\u9fff]\s+)+[\u4e00-\u9fff]", text.strip()):
            text = squeezed  # “体 温 记 录 单”
        out.append(text.strip())
    return [x for x in out if x]


__all__ = ["COLUMNS", "TemperatureSheet", "extract_temperature_sheet"]

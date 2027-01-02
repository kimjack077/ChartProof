"""审核核验与整改定位共用的原文匹配规则。"""

from __future__ import annotations

import re

# 日期与时间粘连（2026-12-2014:20）：两位日后紧跟 HH:MM 时补出边界，与“2026-12-20 14:20”视为同一引文
GLUED_DATETIME_RE = re.compile(r"(?<!\d)((?:19|20)\d{2}[-/.年]\d{1,2}[-/.月]\d{2})(?=\d{2}[:：]\d{2}(?!\d))")
_CALENDAR_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)")


def _norm_calendar_date(match: re.Match[str]) -> str:
    y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if 1 <= m <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{m:02d}-{d:02d}"
    return match.group(0)


def normalize_quote(value: str) -> str:
    """忽略排版符号，但不能把 36.5 变成 365 或将相邻两列数字拼成新值。"""
    # 同一相对日期不同写法（【D0】与【D0_2】）在核验时视为同一天，避免时间线与原文格式差异误判未匹配
    value = re.sub(r"【D(-?\d+)_\d+】", r"【D\1】", str(value or ""))
    value = GLUED_DATETIME_RE.sub(r"\1 ", value)
    # 同一日历日期不同分隔符（2026-12-20 / 2026.12.20 / 2026/12/20 / 2026年12月20日）统一为 YYYY-MM-DD
    value = _CALENDAR_DATE_RE.sub(_norm_calendar_date, value)
    # 【D0】【患者1姓名】等脱敏占位符整体是一个独立字段：保留边界，避免去掉括号后
    # 占位符末尾数字与紧随其后的时间/数值粘成新数字（如 D0 + 08:00 -> 008:00）。
    value = re.sub(r"【([^】\n]{1,80})】", r"¦\1¦", value)
    value = re.sub(r"(?<=\d)\.(?=\d)", "·", value)
    value = re.sub(r"(?<=\d)[\s|｜，,、;；]+(?=\d)", "¦", value)
    return re.sub(r"[\s，。；：、（）()【】\[\],.;:!?！？\"'“”‘’|｜]", "", value)


def find_quote(text: str, quote: str) -> int:
    """返回 quote 在 text 中满足数值边界要求的首次起始位置；找不到返回 -1。"""
    if not quote:
        return -1
    start = 0
    while (pos := text.find(quote, start)) >= 0:
        end = pos + len(quote)
        if not (
            (quote[0].isdigit() and pos and (text[pos - 1].isdigit() or text[pos - 1] == "·"))
            or (quote[-1].isdigit() and end < len(text) and (text[end].isdigit() or text[end] == "·"))
        ):
            return pos
        start = pos + 1
    return -1


def contains_quote(text: str, quote: str) -> bool:
    """参数均已规范化。临床数值必须完整，不能用 14 命中 140 或用 5 命中 36.5。"""
    return find_quote(text, quote) >= 0


_FREQ_KEYWORDS = ("记录频次", "频次不足", "记录空档", "空档", "记录间隔", "长时间无记录", "间隔过长", "未按频次")


def is_frequency_finding(title: str, reason: str) -> bool:
    """识别“记录频次不足/空档/间隔过长”类问题，去重时保留日期、时段不同的原因。"""
    text = f"{title or ''} {reason or ''}"
    return any(keyword in text for keyword in _FREQ_KEYWORDS)

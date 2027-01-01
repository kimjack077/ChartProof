"""导入归属判断与发送前脱敏共用的文书身份解析。"""

from __future__ import annotations

import re
from collections.abc import Iterator

_LABEL_WORD_SET = {
    "性别", "年龄", "科室", "科别", "床号", "住院号", "病案号", "入院日期", "出院日期", "姓名",
    "孕产次", "预产期", "胎位", "诊断", "备注", "日期", "时间",
}
_NEXT_IDENTITY_LABEL = r"(?:性\s*别|年\s*龄|病\s*案\s*号|住\s*院\s*号|科\s*室|科\s*别|床\s*号|入\s*院\s*日\s*期|孕\s*产\s*次|预\s*产\s*期|胎\s*位|诊\s*断)"
_DATE_LIKE_RE = re.compile(r"^\s*(?:19|20)\d{2}\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2})?")


def _clean_identity_text(text: str) -> str:
    """把 Markdown 表格管道符与常见分隔符统一为空白，兼容“| 姓名 | 李小明 |”形式。"""
    return re.sub(r"[|｜]", " ", str(text or ""))


def parse_identity_text(text: str) -> dict[str, str]:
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


_MASK_LABEL = re.compile(r"姓\s*名|住\s*院\s*号|病\s*案\s*号|床\s*号")


def mask_identities(text: str) -> Iterator[tuple[str, str]]:
    """脱敏不能只取归档用的首个身份；同页重复表头、母婴分支也要逐一处理。"""
    raw = _clean_identity_text(text)
    for match in _MASK_LABEL.finditer(raw):
        # 按标签扫描短片段，保留标签与值分属两行的 HIS 格式。
        label = re.sub(r"\s+", "", match.group())
        field = {"姓名": "patient_name", "床号": "bed_no"}.get(label, "inpatient_no")
        fragment = raw[match.start():match.end() + 100].replace("=", ":")
        value = parse_identity_text(fragment).get(field)
        if value:
            yield field, value

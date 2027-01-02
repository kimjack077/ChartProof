"""本院判定口径：由护士长反馈确认、对所有病例统一生效的规则。

同一口径用在两处：写进审核提示词（声明优先于技能和知识条款，科室改过的技能也不会使其失效），
并对模型结果做程序过滤兜底。过滤只针对标题明确属于该类的问题；涉及其他项目或异常事件的一律保留。
"""

from __future__ import annotations

import re
from typing import Any

FHR_LOW, FHR_HIGH = 110, 160  # 正好 110、160 属于正常

_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("DC", "CC", "CY"), "胎心正常范围为 110～160 次/分（含 110 和 160）：低于 110 或高于 160 才是异常，范围内的数值不得报告“胎心下降/偏快/达上限”，也不要求处理和复查；"
                         "区间写法（如 105-134）按最低、最高值判断；备注写明减速、基线异常、NST 反应欠佳等事件的，仍按异常事件核对处理与复查"),
    (("DC",), "待产记录胎心每 4 小时记录一次即符合要求，夜间产妇入睡后可停测，不得据此报告胎心记录频次不足或缺失"),
    (("DC",), "待产记录的宫缩写“无”是正常记录，不要求补充间隔和持续时间"),
    (("DC",), "待产记录不要求记录身高、体重、疼痛评分（体温单中记录）和宫口扩张（产程记录中记录）；血压、先露部栏整列空白不报告"),
    (("CY",), "催产引产记录的血压栏整列空白或全程填“/”不报告，“压疮高危因素”栏空白不报告"),
    (("FM",), "急产指总产程不足 3 小时，初产妇、经产妇标准相同；总产程不足 3 小时而诊断“急产”是正确的"),
    (("FM",), "产后观察 1 小时内每 15 分钟一次（15、30、45 分钟、1 小时），1～2 小时每 30 分钟一次（1 小时 30 分钟、2 小时）；"
              "1 小时 15 分钟、1 小时 45 分钟填“/”或“未测量”属正常。应测时点漏测已由程序核对，不要重复报告"),
    (("FM",), "会阴“缝合：内”（内缝）无需拆线，针数填“/”或空白不报告"),
    (("XSE",), "“产后1小时内母婴皮肤接触、吸吮”为“未做”，但“转新生儿科：有”时，原因已经说明，不报告；Apgar 10 分钟栏空白不报告"),
    (("HC",), "核查表“产后出血史”“急产史”是既往史，不是本次分娩情况，不得与本次出血量、产程或诊断比较后报告不一致"),
)


def ward_rules_prompt(doc_types: list[str]) -> str:
    """本次送审文书适用的口径；没有适用项时返回空字符串。"""
    codes = {str(c or "").upper() for c in doc_types}
    lines = [text for applies, text in _RULES if codes & set(applies)]
    if not lines:
        return ""
    return "\n\n### 本院判定口径（护士长反馈确认；与上面的技能、条款或通用标准冲突时，以这里为准）\n" + "\n".join(f"- {t}；" for t in lines)


# ------------------------------------------------------------------ 程序过滤

_MISSING_RE = re.compile(r"未记录|未见|未填|未测|漏记|漏测|缺|空白|为空|均为|全程为|不完整|未写|[“\"]/")
_MISMATCH_RE = re.compile(r"不一致|不符|矛盾|不相符|差异|不同")
# 标题里出现这些词，说明在讲某次事件之后的处理或复评，不是“栏目没填”
_EVENT_RE = re.compile(r"镇痛|腹痛|处理后|[后时]未|[后时]无|复评|复测|复查|下降|升高|骤|异常|监测期间|监护期间")
_ITEMS = (
    "血压", "先露", "宫口", "疼痛", "身高", "体重", "胎位", "胎心", "宫缩", "胎动", "胎膜", "体温", "脉搏", "心率", "呼吸", "血氧", "血糖",
    "剂量", "滴", "用药", "出血", "尿量", "羊水", "大便", "诊断", "过敏",
)
_SIGNER_RE = re.compile(r"签名|签字|检查者|评分者|评估者|接生者|巡回者|清宫者|督导者|记录者|操作者|核对者")
_SIGNER_BLANK_RE = re.compile(r"空白|未填|未见|未记录|未签|漏签|缺|为空|人工核对")
_WAITING_BED_RE = re.compile(r"(?<!\w)待\s*\d{1,3}|床号\s*[:：]?\s*[“\"]?待")
_IDENTITY_WORDS = ("年龄", "姓名", "病案号", "住院号", "诊断", "孕周", "性别", "入院日期", "孕产", "生育史", "GPAL")
_FHR_CLAIM_RE = re.compile(r"下降|降至|降低|异常|偏快|偏慢|偏低|偏高|上限|下限|过缓|过速|低于|高于|减慢|增快")
_FHR_EVENT_RE = re.compile(r"减速|加速|下降|偏快|偏慢|偏高|偏低|基线|变异|NST|监护|汇报|报告|吸氧|体位|停", re.IGNORECASE)
_FHR_TITLE_RE = re.compile(r"(\d{2,3})(?:\s*[-~～/／]\s*(\d{2,3}))?\s*余?次")

POSTPARTUM_REQUIRED = {15: "15分钟", 30: "30分钟", 45: "45分钟", 60: "1小时", 90: "1小时30分钟", 120: "2小时"}
_POINT_RE = re.compile(r"(?:(\d)\s*小时)?\s*(\d{2})\s*分钟|(\d)\s*小时")


def postpartum_minutes(label: str) -> int | None:
    """“1小时30分钟”→90；不是观察时点时返回 None。"""
    m = _POINT_RE.fullmatch(re.sub(r"\s+", "", str(label or "")))
    if not m:
        return None
    return int(m.group(3)) * 60 if m.group(3) else int(m.group(1) or 0) * 60 + int(m.group(2))


def has_value(cell: str) -> bool:
    """单元格是否有实际内容；“/”“///”“未测量”都不算。"""
    return not re.fullmatch(r"[\s/／\\\-—－]*(?:未测量?)?[\s/／]*", str(cell or ""))


def postpartum_rows(pages: list[tuple[int, str]]) -> list[tuple[int, int, str, bool]]:
    """产后观察表逐行：(分钟, 页码, 原行, 是否有测量值)。血压、心率、出血量都没有值才算未测。"""
    out: list[tuple[int, int, str, bool]] = []
    for page_no, text in pages:
        headers: list[str] = []
        for line in str(text or "").splitlines():
            if not line.startswith("|"):
                headers = []
                continue
            cells = [c.strip() for c in line.strip()[1:-1].split("|")]
            if not headers:
                headers = cells
                continue
            minute = postpartum_minutes(cells[0]) if "产后时间" in headers[0] else None
            if minute is None:
                continue
            measured = [c for h, c in zip(headers, cells, strict=False) if h.startswith(("血压", "心率", "阴道出血"))]
            if measured:
                out.append((minute, page_no, line, any(has_value(c) for c in measured)))
    return out


def _named(title: str) -> set[str]:
    return {w for w in _ITEMS if w in title}


def _squash(value: Any) -> str:
    return re.sub(r"[\s|｜]", "", str(value or ""))


def _fhr_within_range(title: str, evidence: str, pages: list[tuple[int, str]]) -> bool:
    """问题所指的胎心值是否全部在正常范围内，且所在行没有写明异常事件。取不到数值时返回 False。"""
    values = [int(v) for m in _FHR_TITLE_RE.finditer(title) for v in m.groups() if v]
    quoted = _squash(evidence)
    segments = [s for s in (_squash(x) for x in re.split(r"[\n；;]", evidence)) if len(s) >= 8]
    matched = False
    for _page_no, text in pages:
        column: int | None = None
        in_table = False
        for line in str(text or "").splitlines():
            if not line.startswith("|"):
                in_table, column = False, None
                continue
            cells = [c.strip() for c in line.strip()[1:-1].split("|")]
            if not in_table:
                in_table = True
                column = next((i for i, c in enumerate(cells) if "胎心" in c), None)
                continue
            key = _squash(line)
            if column is None or column >= len(cells) or len(key) < 6 or set(key) <= set("-:"):
                continue
            if key not in quoted and not any(s in key for s in segments):
                continue
            matched = True
            if _FHR_EVENT_RE.search(" ".join(c for i, c in enumerate(cells) if i != column)):
                return False
            values.extend(int(v) for v in re.findall(r"(?<!\d)\d{2,3}(?!\d)", cells[column]))
    if not values or (not matched and _FHR_EVENT_RE.search(evidence)):
        return False
    return all(FHR_LOW <= v <= FHR_HIGH for v in values)


def _violates(finding: dict[str, Any], code: str, text: str, pages: list[tuple[int, str]]) -> bool:
    """单份文书的问题是否与本院口径相反。text 为该文书全文。"""
    title, evidence = str(finding.get("title") or ""), str(finding.get("evidence") or "")
    everything = f"{title} {evidence} {finding.get('reason') or ''}"
    named = _named(title)
    missing = bool(_MISSING_RE.search(title))
    event = bool(_EVENT_RE.search(title))

    if code in ("DC", "CC", "CY") and "胎心" in title and _FHR_CLAIM_RE.search(title) and _fhr_within_range(title, evidence, pages):
        return True
    if code == "DC":
        if named == {"宫缩"} and re.search(r"不完整|未描述|未量化|不详细", title) and re.search(r"[“\"]无[”\"]|\|无\|", everything):
            return True
        admission_vitals = "血压" in named and re.search(r"入院|生命体征", title)
        if missing and not admission_vitals and named and named <= {"血压", "先露", "宫口", "疼痛", "身高", "体重", "胎位"}:
            # “入院时未记录疼痛评分”是栏目类问题；“腹痛处理后未记录疼痛评分”是事件后的复评
            return not _EVENT_RE.search(title.replace("入院时未", "入院未").replace("入院时无", "入院无"))
    if code in ("CY", "CC") and missing and not event and named and named <= {"血压", "胎位"}:
        return True
    if code == "CY" and "压疮高危" in title and missing:
        return True
    if code == "FM":
        if "针数" in title and missing and re.search(r"缝合\s*[:：]\s*内", text):
            return True
        if "急产" in title and not re.search(r"漏|未写|未诊断|缺", title):
            total = re.search(r"总产程\s*[:：]\s*(\d+)\s*(?:小)?时", text)
            if total and int(total.group(1)) < 3:
                return True
        if re.search(r"产后\s*(?:观察|[2２两]\s*小时)", title) and missing and "合计" not in title:
            scope = re.sub(r"产后\s*[12两]\s*小时", "", f"{title} {evidence}")
            points = {
                int(m.group(3)) * 60 if m.group(3) else int(m.group(1) or 0) * 60 + int(m.group(2)) for m in _POINT_RE.finditer(scope)
            }
            gaps = {minute for minute, _p, _l, measured in postpartum_rows(pages) if not measured}
            # 只涉及按规定不用测的时点，或应测而漏测的时点已由程序报告
            if points and points <= gaps:
                return True
    if code == "XSE" and re.search(r"apgar|阿氏", title, re.IGNORECASE) and re.search(r"10\s*(?:分钟|′|')", title) and missing:
        return not re.search(r"(?<!\d)[15]\s*(?:分钟|′|')", title)
    if code == "XSE" and re.search(r"皮肤接触|早开奶|吸吮", title) and "未做" in everything:
        return bool(re.search(r"转新生儿科?\s*[:：]\s*有", text))
    return False


def drop_by_ward_rules(
    findings: list[dict[str, Any]], docs: list[dict[str, Any]], pages_by_doc: dict[Any, list[tuple[int, str]]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """去掉与本院口径相反的模型问题，返回 (保留的问题, 被去掉的标题)。"""
    codes = {d.get("id"): str(d.get("doc_type") or "").upper() for d in docs}
    texts = {k: "\n".join(str(t or "") for _n, t in v) for k, v in pages_by_doc.items()}
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    for f in findings:
        doc_id, title = f.get("document_id"), str(f.get("title") or "")
        code = codes.get(doc_id, "")
        everything = f"{title} {f.get('evidence') or ''} {f.get('reason') or ''}"
        related = [d.get("document_id") for d in f.get("related_docs") or [] if isinstance(d, dict) and d.get("document_id")]
        involved = [doc_id] if doc_id else related
        drop = False
        # 签名是图片，读不出来；医嘱单的执行/核对签名可能是文字，不在此列
        if _SIGNER_RE.search(title) and _SIGNER_BLANK_RE.search(title) and not _named(title):
            drop = code != "YZ" and not any(codes.get(i) == "YZ" for i in related)
        # 产房待产床（待01…）与病房床号不同是转床，不是身份错误
        if not drop and "床号" in title and _MISMATCH_RE.search(title) and not any(w in title for w in _IDENTITY_WORDS):
            drop = bool(_WAITING_BED_RE.search(everything)) or any(
                re.search(r"床号\s*[:：]?\s*待", texts.get(i, "")) for i in involved
            )
        if not drop and re.search(r"产后出血史|急产史", title) and _MISMATCH_RE.search(title):
            drop = bool(re.search(r"本次|产后观察|出血量|总产程|分娩记录", everything))
        if not drop and doc_id:
            drop = _violates(f, code, texts.get(doc_id, ""), pages_by_doc.get(doc_id) or [])
        if drop:
            dropped.append(title)
        else:
            kept.append(f)
    return kept, dropped


__all__ = ["POSTPARTUM_REQUIRED", "drop_by_ward_rules", "has_value", "postpartum_minutes", "postpartum_rows", "ward_rules_prompt"]

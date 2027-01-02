"""可逆分级脱敏器（为大模型语义审核服务）。

功能：
- 将患者姓名（含“之女/之子”等新生儿衍生称谓）、住院号/病案号（含“_1”子号）、
  床号、18 位身份证号、11 位手机号、以及医护名册姓名替换为稳定占位符；
- 可选保序日期平移（以最早/入院日期为 D0，保留全部时间先后与间隔信息，去除真实就诊日期）；
- 保存本次调用的双向映射（仅内存及本机脱敏日志使用，不随请求外发），
  支持校验通过后把引用的占位符还原回真实原文展示给质控人员。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

# 注意：不能用 \b —— Python 中汉字属于 \w，身份证号/日期紧挨汉字（如“身份证110101...”）时 \b 不成立
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_STAFF_NAME_TOKEN = re.compile(r"【医护姓名[1-9][0-9]*】")
_UNMASKED_LABEL = re.compile(
    r"(?:姓\s*名|病\s*案\s*号|住\s*院\s*号)(?:[ \t]*[:：=|｜][ \t]*|[ \t]+|(?=[A-Za-z0-9]))"
    r"(?!性\s*别|年\s*龄|床\s*号|科\s*[室别]|住\s*院\s*号|病\s*案\s*号|未填|不详|未知)"
    r"[A-Za-z0-9\u4e00-\u9fff]"
)
# 年份兼容 19xx（如出生日期 1978-05-03）与 20xx，避免历史日期明文外发
# 日后面允许紧跟粘连的 HH:MM（HIS 正文常见“2026.12.2210:57”），否则这类日期既不脱敏也无法与【Dn】对应
_DATE_YMD_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{2}(?=\d{2}[:：]\d{2}(?!\d))|\d{1,2}(?!\d)日?)"
)
# 模型转述时常把【D24】写成不带括号的“D24”。只还原本次会话确实出现过的相对日，
# 并排除“维生素D3 / 碳酸钙D3片”这类药名。
_BARE_DAY_RE = re.compile(r"(?<![A-Za-z0-9_【素钙维\-])D(-?\d{1,3})(?:_\d{1,2})?(?![A-Za-z0-9_】%％])(?!\s*(?:片|胶囊|软胶囊|滴剂|颗粒|缺乏))")


def _edge_is_word(ch: str) -> bool:
    return ch == "_" or (ch.isascii() and ch.isalnum())


_NUMERIC_HYPHEN_BRANCH_RE = re.compile(r"^(\d{5,})-\d{1,2}$")


def _inpatient_branch_base(value: str) -> str:
    """住院号/病案号主号：剥离尾部 _1/_2/_12 副号，以及纯数字主号的 -1/-2 副号。"""
    text = str(value or "").strip()
    m = _NUMERIC_HYPHEN_BRANCH_RE.match(text)
    if m:
        return m.group(1)
    return re.sub(r"(?:_\d+)+$", "", text)


def _bounded_replace(text: str, raw: str, token: str) -> str:
    """按 ASCII 字母/数字边界替换，避免住院号/床号/日期作为更长数字或编号的一部分被截断替换。"""
    if not raw or raw not in text:
        return text
    prefix = r"(?<![0-9A-Za-z_])" if _edge_is_word(raw[0]) else ""
    suffix = r"(?![0-9A-Za-z_])" if _edge_is_word(raw[-1]) else ""
    if not prefix and not suffix:
        return text.replace(raw, token)
    return re.sub(prefix + re.escape(raw) + suffix, lambda _m: token, text)


@dataclass
class MaskSession:
    """单次脱敏会话：保存正/反向映射与日期基准。"""

    enabled: bool = True
    shift_dates: bool = True
    base_date: date | None = None
    forward: dict[str, str] = field(default_factory=dict)
    reverse: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)
    # 姓名逐字间允许空白的变体（HIS 打印文本常见“唐 晓 岚”）
    _spaced_patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)
    # 新生儿/分支住院号（主号 + _1/_2/_12 等任意数字后缀）
    _derived_inpatient_patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)
    # 上下文脱敏规则（如纯数字床号仅在“床号”或“XX床”语境下替换，避免误伤日期与生命体征）
    _context_patterns: list[tuple[re.Pattern[str], Any]] = field(default_factory=list)
    _bed_tokens_by_base: dict[str, str] = field(default_factory=dict)
    # 同一相对日期出现多种写法时，记录 (delta, raw) -> token，还原时保持原格式
    _date_raw_to_token: dict[tuple[int, str], str] = field(default_factory=dict)
    _date_delta_counts: dict[int, int] = field(default_factory=dict)
    changed: bool = False

    def _register(self, raw: str, category: str) -> str:
        raw = str(raw or "").strip()
        if not raw:
            return raw
        if raw in self.forward:
            return self.forward[raw]
        idx = self._counters.get(category, 0) + 1
        self._counters[category] = idx
        token = f"【{category}{idx}】"
        self.forward[raw] = token
        self.reverse[token] = raw
        return token

    def _register_date(self, match: re.Match[str]) -> str:
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3).rstrip("日"))
        try:
            cur = date(y, m, d)
        except ValueError:
            return match.group(0)
        if self.base_date is None:
            self.base_date = cur
        delta = (cur - self.base_date).days
        raw = match.group(0)
        key = (delta, raw)
        existing_label = self._date_raw_to_token.get(key)
        if existing_label:
            self.changed = True
            return existing_label
        variant_idx = self._date_delta_counts.get(delta, 0) + 1
        self._date_delta_counts[delta] = variant_idx
        # 同一天首次出现的写法用【D{delta}】，不同写法用【D{delta}_{n}】，还原时精确保留原文格式（利于证据高亮）
        label = f"【D{delta}】" if variant_idx == 1 else f"【D{delta}_{variant_idx}】"
        self._date_raw_to_token[key] = label
        self.forward.setdefault(raw, label)
        self.reverse[label] = raw
        if variant_idx == 1:
            self._counters["日期"] = self._counters.get("日期", 0) + 1
        self.changed = True
        return label

    def mask(self, text: str) -> str:
        """对任意文本应用本会话的脱敏规则。"""
        if not self.enabled or not text:
            return text or ""
        out = str(text)
        before = out

        # 0. 姓名逐字空格变体（如“唐 晓 岚”），长姓名优先；还原时保留原文带空格写法以便证据高亮匹配
        for pattern, token in sorted(self._spaced_patterns, key=lambda item: len(item[0].pattern), reverse=True):
            out = pattern.sub(lambda m, tok=token: self._register_spaced_match(m.group(0), tok), out)

        # 0.5 分支住院号（如 1008213_2、1008213_12）：先整体替换，避免主号边界匹配漏掉非 _1 后缀
        for pattern, label in self._derived_inpatient_patterns:
            out = pattern.sub(self._derived_inpatient_repl(label), out)

        # 1. 先按长度降序替换已登记的实体（确保长串先于短串被替换）
        for raw in sorted(self.forward.keys(), key=len, reverse=True):
            if raw in out:
                token = self.forward[raw]
                if raw != token:
                    out = _bounded_replace(out, raw, token)

        # 1.5 上下文脱敏（如短数字床号，仅在“床号：XX”或“XX床”语境下脱敏）
        for pattern, repl in self._context_patterns:
            out = pattern.sub(repl, out)

        # 2. 身份证号与手机号一律遮蔽
        out = _ID_CARD_RE.sub(lambda m: self._register(m.group(0), "身份证号"), out)
        out = _PHONE_RE.sub(lambda m: self._register(m.group(0), "手机号"), out)

        # 3. 保序日期平移（保留先后与间隔，去掉真实日历日期）
        if self.shift_dates:
            out = _DATE_YMD_RE.sub(self._register_date, out)

        if out != before:
            self.changed = True
        return out

    def _derived_inpatient_repl(self, label: str) -> Any:
        def _replace(match: re.Match[str]) -> str:
            suffix = match.group(1)
            token = f"【{label}】{suffix}"
            self.reverse[token] = match.group(0)
            return token
        return _replace

    def _register_spaced_match(self, raw: str, token: str) -> str:
        """若命中了 HIS 逐字空格姓名，则让该占位符还原为带空格写法（与原 PDF 证据保持一致）。"""
        raw_text = str(raw or "")
        if raw_text and re.search(r"\s", raw_text):
            current = str(self.reverse.get(token) or "")
            if current and not re.search(r"\s", current) and re.sub(r"\s+", "", current) == re.sub(r"\s+", "", raw_text):
                self.reverse[token] = raw_text
        return token

    def mask_bed_value(self, value: Any) -> str:
        """脱敏结构化病例表头中的裸床号（不带“床号：”上下文）。"""
        raw = str(value or "").strip()
        if not self.enabled or not raw:
            return raw
        base = raw[:-1].strip() if raw.endswith("床") else raw
        token = self._bed_tokens_by_base.get(base) or self._bed_tokens_by_base.get(raw)
        return token if token is not None else raw

    def check_patient_text(self, text: str) -> None:
        """只检查已脱敏的病例来源文本，不把技能说明中的字段示例误判为患者资料。"""
        if not self.enabled:
            return
        # 仅在检查时跳过完整医护占位符内的“姓名1”等字样，保留括号以免前后字段拼接。
        text = _STAFF_NAME_TOKEN.sub("【】", text)
        # 未解析的显式身份栏、ASCII 边界或 PDF 字间空格造成的编号漏替换都不能外发。
        compact = re.sub(r"\s+", "", text)
        if _UNMASKED_LABEL.search(text) or any(
            re.sub(r"\s+", "", raw) in compact
            for raw, token in self.forward.items()
            if "住院号" in token and len(raw) >= 4
        ):
            raise ValueError("无法可靠脱敏患者身份信息，已停止发送。请核对文书中的姓名、住院号和病例资料。")

    def restore(self, text: str) -> str:
        """把占位符/日期占位符还原为真实文本（用于本机展示给质控人员）。"""
        if not text:
            return text or ""
        out = str(text)
        # 只替换本会话实际使用过的完整占位符（含【Dn】日期占位符），不做裸 D3 全局正则替换
        for token in sorted(self.reverse.keys(), key=len, reverse=True):
            if token in out:
                raw = self.reverse[token]
                if token.startswith("【D") and raw[-1:].isdigit():
                    # 模型写“【D2】14:20”时补出空格，避免还原成无法阅读的“2026-12-2014:20”
                    out = re.sub(re.escape(token) + r"(?=\d)", lambda _m, v=raw: v + " ", out)
                out = out.replace(token, raw)
        return out

    def restore_prose(self, text: str) -> str:
        """还原标题/原因/建议：除完整占位符外，把模型漏写括号的 D24 也换回真实日期。证据引文不走这里。"""
        # 模型连写多个日期（【D2】【D3】）时补出顿号，避免还原成“2026-12-222026-12-23”
        out = self.restore(re.sub(r"(【D-?\d+(?:_\d+)?】)(?=【D)", r"\1、", str(text or "")))
        if not self.enabled or not self.shift_dates or self.base_date is None:
            return out

        def _bare(match: re.Match[str]) -> str:
            delta = int(match.group(1))
            if delta not in self._date_delta_counts:
                return match.group(0)
            value = (self.base_date + timedelta(days=delta)).isoformat()
            return value + (" " if match.string[match.end():match.end() + 1].isdigit() else "")

        return _BARE_DAY_RE.sub(_bare, out)

    def mapping_summary(self) -> dict[str, Any]:
        """脱敏汇总（不含真实敏感值，可用于日志与审计）。"""
        return {
            "enabled": self.enabled,
            "shift_dates": self.shift_dates,
            "changed": self.changed,
            "masked_entities": len(self.forward),
            "categories": dict(self._counters),
        }


class Deidentifier:
    """构建带患者/名册/日期基准的 MaskSession。"""

    def __init__(self, *, enabled: bool = True, shift_dates: bool = True):
        self.enabled = enabled
        self.shift_dates = shift_dates

    def create_session(
        self,
        identities: list[dict[str, Any]] | None = None,
        staff_names: list[str] | None = None,
        admission_date: str | date | datetime | None = None,
    ) -> MaskSession:
        base_dt: date | None = None
        if isinstance(admission_date, datetime):
            base_dt = admission_date.date()
        elif isinstance(admission_date, date):
            base_dt = admission_date
        elif isinstance(admission_date, str) and admission_date.strip():
            m = _DATE_YMD_RE.search(admission_date.strip())
            if m:
                try:
                    base_dt = date(int(m.group(1)), int(m.group(2)), int(m.group(3).rstrip("日")))
                except ValueError:
                    base_dt = None

        session = MaskSession(
            enabled=self.enabled,
            shift_dates=self.shift_dates,
            base_date=base_dt,
        )
        if not self.enabled:
            return session

        # 登记患者标识（支持姓名、住院号、床号）
        for idx, ident in enumerate(identities or [], start=1):
            for field_name, label in (
                ("patient_name", f"患者{idx}姓名"),
                ("inpatient_no", f"患者{idx}住院号"),
                ("mrn", f"患者{idx}住院号"),
                ("bed_no", f"患者{idx}床号"),
            ):
                val = str(ident.get(field_name) or "").strip()
                # 床号常为短数字（如 01、02、12），全局子串替换会误伤日期与生命体征：
                # 带文字前缀的床号（产01/待09 等）保留完整实体脱敏；纯数字床号仅按语境脱敏。
                if field_name == "bed_no":
                    if not val:
                        continue
                    base = val[:-1].strip() if val.endswith("床") else val
                    if not base:
                        continue
                    token = f"【{label}】"
                    session.reverse[token] = base
                    session._bed_tokens_by_base[base] = token
                    session._counters["患者床号"] = max(session._counters.get("患者床号", 0), idx)
                    esc_base = re.escape(base)
                    if not base.isdigit() and len(base) >= 2:
                        session.forward[base] = token
                    else:
                        label_pat = re.compile(rf"(床\s*号\s*[:：=]?\s*)({esc_base})(\s*床)?(?![0-9A-Za-z])")
                        session._context_patterns.append(
                            (label_pat, lambda m, tok=token: f"{m.group(1)}{tok}{m.group(3) or ''}")
                        )
                        suffix_pat = re.compile(rf"(?<![0-9A-Za-z]){esc_base}(\s*床)(?![0-9A-Za-z])")
                        session._context_patterns.append(
                            (suffix_pat, lambda m, tok=token: f"{tok}{m.group(1)}")
                        )
                    continue
                if not val or len(val) < 2:
                    continue
                token = f"【{label}】"
                session.forward[val] = token
                session.reverse[token] = val
                # 若是姓名/住院号，额外确保无空格变体也能匹配；姓名还支持逐字空格（如 HIS 逐字空格“唐 晓 岚”）
                compact_val = re.sub(r"\s+", "", val)
                if len(compact_val) >= 2 and compact_val != val:
                    session.forward.setdefault(compact_val, token)
                if field_name == "patient_name" and len(compact_val) >= 2:
                    spaced = re.compile(r"\s*".join(re.escape(ch) for ch in compact_val))
                    session._spaced_patterns.append((spaced, token))
                # 新生儿/分支衍生住院号如 1008213_1、1008213_2、1008213_12（以及纯数字主号的 -1/-2）：
                # 即使登记的住院号本身带副号 _1，也要把同主号主号与其他副号（_2/-2）一并脱敏，避免泄漏。
                if "住院号" in label:
                    branch_base = _inpatient_branch_base(val) or val
                    if branch_base != val:
                        # 登记的住院号带副号时，单独出现的主号也要遮蔽；占位符还原为主号本身
                        session.forward.setdefault(branch_base, token)
                        session.reverse[token] = branch_base
                    hyphen_alt = r"|-\d{1,2}" if branch_base.isdigit() and len(branch_base) >= 5 else ""
                    derived_pat = re.compile(
                        rf"(?<![0-9A-Za-z_]){re.escape(branch_base)}((?:_\d+)+{hyphen_alt})(?![0-9A-Za-z_])"
                    )
                    session._derived_inpatient_patterns.append((derived_pat, label))
                category = "患者姓名" if "姓名" in label else "患者住院号"
                session._counters[category] = max(session._counters.get(category, 0), idx)

        # 登记医护人员姓名
        for name in staff_names or []:
            val = str(name or "").strip()
            if len(val) >= 2 and val not in session.forward:
                session._register(val, "医护姓名")

        return session


__all__ = ["Deidentifier", "MaskSession"]

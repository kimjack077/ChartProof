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
from datetime import date, datetime
from typing import Any

# 注意：不能用 \b —— Python 中汉字属于 \w，身份证号/日期紧挨汉字（如“身份证110101...”）时 \b 不成立
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_DATE_YMD_RE = re.compile(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)")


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
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            cur = date(y, m, d)
        except ValueError:
            return match.group(0)
        if self.base_date is None:
            self.base_date = cur
        delta = (cur - self.base_date).days
        raw = match.group(0)
        # 使用带括号的独立占位符，避免还原时把“维生素D3”等医学写法误当作日期 D3
        label = f"【D{delta}】"
        self.forward.setdefault(raw, label)
        # 按 (原始写法, 占位符) 双向映射，还原时保留原始日期写法（如 2026年11月29日）
        if label not in self.reverse:
            self.reverse[label] = raw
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

        # 1. 先按长度降序替换已登记的实体（确保长串先于短串被替换）
        for raw in sorted(self.forward.keys(), key=len, reverse=True):
            if raw in out:
                token = self.forward[raw]
                if raw != token:
                    out = out.replace(raw, token)

        # 2. 身份证号与手机号一律遮蔽
        out = _ID_CARD_RE.sub(lambda m: self._register(m.group(0), "身份证号"), out)
        out = _PHONE_RE.sub(lambda m: self._register(m.group(0), "手机号"), out)

        # 3. 保序日期平移（保留先后与间隔，去掉真实日历日期）
        if self.shift_dates:
            out = _DATE_YMD_RE.sub(self._register_date, out)

        if out != before:
            self.changed = True
        return out

    def _register_spaced_match(self, raw: str, token: str) -> str:
        """若命中了 HIS 逐字空格姓名，则让该占位符还原为带空格写法（与原 PDF 证据保持一致）。"""
        raw_text = str(raw or "")
        if raw_text and re.search(r"\s", raw_text):
            current = str(self.reverse.get(token) or "")
            if current and not re.search(r"\s", current) and re.sub(r"\s+", "", current) == re.sub(r"\s+", "", raw_text):
                self.reverse[token] = raw_text
        return token

    def restore(self, text: str) -> str:
        """把占位符/日期占位符还原为真实文本（用于本机展示给质控人员）。"""
        if not text:
            return text or ""
        out = str(text)
        # 只替换本会话实际使用过的完整占位符（含【Dn】日期占位符），不做裸 D3 全局正则替换
        for token in sorted(self.reverse.keys(), key=len, reverse=True):
            if token in out:
                out = out.replace(token, self.reverse[token])
        return out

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
                    base_dt = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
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
                # 新生儿衍生住院号如 1008213_1
                if "住院号" in label:
                    session.forward[f"{val}_1"] = f"【{label}】_1"
                    session.reverse[f"【{label}】_1"] = f"{val}_1"
                category = "患者姓名" if "姓名" in label else ("患者住院号" if "住院号" in label else "患者床号")
                session._counters[category] = max(session._counters.get(category, 0), idx)

        # 登记医护人员姓名
        for name in staff_names or []:
            val = str(name or "").strip()
            if len(val) >= 2 and val not in session.forward:
                session._register(val, "医护姓名")

        return session


__all__ = ["Deidentifier", "MaskSession"]

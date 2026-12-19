r"""从正则表达式抽样匹配串（标准测试用例用）。

支持字面量、\d \w \s 及反义、字符类、分组与多选、量词、前后视；抽出的串一律用 re.search 复核，
不通过就换一组随机选择重试。用于给全文检索类规则自动生成“应命中 / 相近但不命中”的样例。
"""

from __future__ import annotations

import random
import re


class _Unsupported(Exception):
    pass


class _RegexSampler:
    """从正则表达式抽一个匹配串：支持字面量、\\d \\w \\s 及反义、字符类、分组与多选、量词、前后视。
    抽出的串一律用 re.search 复核，不通过就换一组随机选择重试。"""

    POOL = "aAzZ09 甲乙-_/.年月日"

    def __init__(self, pattern: str, rng: random.Random):
        self.p = pattern
        self.i = 0
        self.rng = rng

    def peek(self) -> str:
        return self.p[self.i] if self.i < len(self.p) else ""

    def sample(self) -> str:
        alts = [self.seq("|")]
        while self.peek() == "|":
            self.i += 1
            alts.append(self.seq("|"))
        if self.i < len(self.p):
            raise _Unsupported
        return self.rng.choice(alts)

    def seq(self, stop: str) -> str:
        out: list[str] = []
        while self.peek() and self.peek() not in stop:
            out.append(self.piece())
        return "".join(out)

    def piece(self) -> str:
        ch = self.peek()
        if ch in "^$":
            self.i += 1
            return ""
        if ch == "(":
            return self.group()
        if ch == "[":
            atom = self.char_class()
        elif ch == "\\":
            atom = self.escape()
        else:
            self.i += 1
            atom = ch
        return self.quantified(atom)

    def quantified(self, atom: str) -> str:
        ch = self.peek()
        if ch in "*+?":
            self.i += 1
            count = self.rng.choice((1, 1, 0)) if ch in "*?" else self.rng.choice((1, 2))
        elif ch == "{":
            end = self.p.find("}", self.i)
            if end < 0:
                raise _Unsupported
            parts = self.p[self.i + 1 : end].split(",")
            if not all(x.isdigit() for x in parts if x):
                raise _Unsupported
            low = int(parts[0]) if parts[0] else 0
            high = int(parts[1]) if len(parts) > 1 and parts[1] else low + 2
            self.i = end + 1
            count = self.rng.randint(low, min(high, low + 2))
        else:
            return atom
        if self.peek() == "?":  # 惰性量词
            self.i += 1
        return atom * count

    def group(self) -> str:
        j = self.i + 1
        p = self.p
        if p.startswith("?:", j):
            self.i = j + 2
        elif p.startswith("?=", j):
            inner, self.i = self._inner(j + 3)
            return _RegexSampler(inner, self.rng).sample()  # 前瞻内容紧随其后
        elif p.startswith("?!", j):
            _, self.i = self._inner(j + 3)
            return ""  # 负向前瞻：交给复核
        elif p.startswith("?<=", j):
            inner, self.i = self._inner(j + 4)
            return _RegexSampler(inner, self.rng).sample()  # 后瞻内容位于前方
        elif p.startswith("?<!", j):
            inner, self.i = self._inner(j + 4)
            return next(x for x in " 甲x" if re.match(inner, x) is None)
        elif p.startswith("?", j):
            raise _Unsupported
        else:
            self.i = j
        alts = [self.seq("|)")]
        while self.peek() == "|":
            self.i += 1
            alts.append(self.seq("|)"))
        if self.peek() != ")":
            raise _Unsupported
        self.i += 1
        return self.rng.choice(alts)

    def _inner(self, start: int) -> tuple[str, int]:
        depth, k = 1, start
        while k < len(self.p) and depth:
            depth += {"(": 1, ")": -1}.get(self.p[k], 0)
            k += 1
        if depth:
            raise _Unsupported
        return self.p[start : k - 1], k

    def escape(self) -> str:
        self.i += 1
        if self.i >= len(self.p):
            raise _Unsupported
        c = self.p[self.i]
        self.i += 1
        if c == "d":
            return self.rng.choice(("0", "5", "9"))
        if c == "u":
            code = self.p[self.i : self.i + 4]
            self.i += 4
            return chr(int(code, 16))
        return {"D": "a", "w": "a", "W": " ", "s": " ", "S": "甲", "b": "", "B": "", "n": "\n", "t": "\t"}.get(c, c)

    def char_class(self) -> str:
        end = self.i + 1
        while end < len(self.p) and (self.p[end] != "]" or self.p[end - 1] == "\\"):
            end += 1
        body = self.p[self.i + 1 : end]
        self.i = end + 1
        negated = body.startswith("^")
        body = body[1:] if negated else body
        choices: list[tuple[str, str]] = []
        k = 0
        while k < len(body):
            low = _RegexSampler(body[k : k + 2], self.rng).escape() if body[k] == "\\" else body[k]
            k += 2 if body[k] == "\\" else 1
            if body[k : k + 1] == "-" and k + 1 < len(body):
                high = _RegexSampler(body[k + 1 : k + 3], self.rng).escape() if body[k + 1] == "\\" else body[k + 1]
                k += 3 if body[k + 1] == "\\" else 2
            else:
                high = low
            choices.append((low, high))
        if negated:
            excluded = {chr(x) for lo, hi in choices for x in range(ord(lo), ord(hi) + 1)}
            return next(x for x in self.POOL if x not in excluded)
        lo, hi = self.rng.choice(choices)
        return chr(self.rng.randint(ord(lo), ord(hi)))


def regex_sample(pattern: str, tries: int = 60) -> str | None:
    """从正则表达式抽一个匹配串；无法生成返回 None。"""
    if not pattern:
        return None
    try:
        re.compile(pattern)
    except re.error:
        return None
    for seed in range(tries):
        try:
            s = _RegexSampler(pattern, random.Random(seed)).sample()
        except (_Unsupported, StopIteration, ValueError):
            continue
        if s is not None and re.search(pattern, s):
            return s
    return None


def regex_near(pattern: str, text: str) -> str | None:
    """与匹配串相近、但不匹配的串（删一个字符 / 数字换成字母 / 中间插空格）。"""
    try:
        rx = re.compile(pattern)
    except re.error:
        return None
    variants: list[str] = []
    for k in range(len(text)):
        ch = text[k]
        variants.append(text[:k] + text[k + 1 :])
        if ch.isalnum():
            variants.append(text[:k] + ("x" if ch.isdigit() else "0") + text[k + 1 :])
        else:
            variants.append(text[:k] + " " + text[k + 1 :])
    cut = max(1, len(text) // 2)
    variants.append(text[:cut] + " " + text[cut:])
    return next((v for v in variants if v.strip() and rx.search(v) is None), None)


__all__ = ["regex_near", "regex_sample"]

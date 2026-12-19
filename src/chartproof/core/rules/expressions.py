"""类 JSON Logic 的小表达式语言：让台账里的组合条件和例外不必写新代码。

用法示例（为真即命中 / 作为例外时为真即例外成立）：
    {"and": [{"var": ["weight"]}, {">=": [{"var": ["weight"]}, 4000]}]}
    {"any": ["pain_score", ">=", 4]}
    {"text_has": "患者拒绝"}
取值：var 返回单个值（多值时返回列表）；字段缺失返回 None。借鉴 JSON Logic 的设计（MIT）。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from chartproof.core.rules.conditions import EvalContext, op_compare

# 直接以字段名为参数的运算符
_FIELD_OPS = {"count", "max", "min", "sum", "any", "all"}


def _scalar(values: list) -> Any:
    if not values:
        return None
    if len(values) == 1:
        v = values[0]
        return getattr(v, "value", v)
    return [getattr(v, "value", v) for v in values]


def _field_values(ctx: EvalContext, name: Any) -> list:
    return ctx.vals(name) if isinstance(name, str) else []


def _compare(fn: Callable[[Any, Any], bool]):
    def handler(ctx: EvalContext, args: list) -> bool:
        a = evaluate(args[0], ctx)
        b = evaluate(args[1], ctx)
        if a is None or b is None:
            return False
        try:
            return fn(a, b)
        except TypeError:
            return False

    return handler


def evaluate(expr: Any, ctx: EvalContext) -> Any:
    if isinstance(expr, list):
        return [evaluate(e, ctx) for e in expr]
    if not isinstance(expr, dict) or len(expr) != 1:
        return expr
    op, raw_args = next(iter(expr.items()))
    args = raw_args if isinstance(raw_args, list) else [raw_args]

    if op == "var":
        return _var(ctx, args[0], args[1] if len(args) > 1 else None)
    if op == "missing":
        v = evaluate(args[0], ctx)
        return v is None or v == "" or v == []
    if op == "not":
        return not bool(evaluate(args[0], ctx))
    if op == "and":
        return all(bool(evaluate(a, ctx)) for a in args)
    if op == "or":
        return any(bool(evaluate(a, ctx)) for a in args)
    if op == "if":
        for i in range(0, len(args) - 1, 2):
            if bool(evaluate(args[i], ctx)):
                return evaluate(args[i + 1], ctx)
        return evaluate(args[-1], ctx) if len(args) % 2 == 1 else None
    if op == "in":
        needle = evaluate(args[0], ctx)
        haystack = evaluate(args[1], ctx)
        return needle in haystack if haystack is not None and needle is not None else False
    if op in ("==", "!=", "<", "<=", ">", ">="):
        return _compare(
            {
                "==": lambda a, b: a == b,
                "!=": lambda a, b: a != b,
                "<": lambda a, b: a < b,
                "<=": lambda a, b: a <= b,
                ">": lambda a, b: a > b,
                ">=": lambda a, b: a >= b,
            }[op]
        )(ctx, args)
    if op == "count":
        return sum(1 for f in _field_values(ctx, args[0]) if not f.empty)
    if op in ("max", "min", "sum"):
        nums = [f.value for f in _field_values(ctx, args[0]) if _is_number(f.value)]
        if not nums:
            return None
        return {"max": max, "min": min, "sum": sum}[op](nums)
    if op == "contains":
        haystack = evaluate(args[0], ctx)
        needle = evaluate(args[1], ctx)
        return str(needle) in str(haystack) if haystack is not None else False
    if op == "regex":
        text = evaluate(args[0], ctx)
        pattern = evaluate(args[1], ctx)
        if text is None or not isinstance(pattern, str):
            return False
        try:
            return re.search(pattern, str(text)) is not None
        except re.error:
            return False
    if op == "text_has":
        # 文书全文（各页文字块）是否匹配正则
        pattern = evaluate(args[0], ctx)
        if ctx.doc is None or not isinstance(pattern, str):
            return False
        try:
            return re.search(pattern, ctx.doc.text, re.IGNORECASE) is not None
        except re.error:
            return False
    if op == "doc_type":
        return ctx.doc is not None and (ctx.doc.doc_type or "").upper() == str(evaluate(args[0], ctx)).upper()
    if op == "any":
        return any(_is_number(f.value) and op_compare(f.value, args[1], float(args[2])) for f in _field_values(ctx, args[0]) if not f.empty)
    if op == "all":
        vals = [f for f in _field_values(ctx, args[0]) if not f.empty]
        if not vals:
            return False
        return all(_is_number(f.value) and op_compare(f.value, args[1], float(args[2])) for f in vals)
    raise ValueError(f"不支持的运算符: {op}")


def _var(ctx: EvalContext, name: Any, default: Any) -> Any:
    if not isinstance(name, str):
        return name
    values = ctx.vals(name)
    return _scalar(values) if values else default


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def referenced_fields(expr: Any) -> list[str]:
    """表达式引用的字段编码（去重，保持出现顺序）。"""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for e in node:
                walk(e)
            return
        if not isinstance(node, dict) or len(node) != 1:
            return
        op, raw_args = next(iter(node.items()))
        items = raw_args if isinstance(raw_args, list) else [raw_args]
        if op == "var" or op in _FIELD_OPS:
            if items and isinstance(items[0], str):
                if items[0] not in found:
                    found.append(items[0])
                if op == "var":
                    return
        for e in items:
            walk(e)

    walk(expr)
    return found


SUPPORTED_OPS = {
    "var", "missing", "not", "and", "or", "if", "in", "==", "!=", "<", "<=", ">", ">=",
    "count", "max", "min", "sum", "contains", "regex", "text_has", "doc_type", "any", "all",
}

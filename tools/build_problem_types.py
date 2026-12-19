"""从历年汇总表生成 94 类问题类型预置数据。

用法：
    .venv/Scripts/python tools/build_problem_types.py [汇总表.xlsx] [输出.json]

- 读取“2-问题分类汇总”工作表；
- 附加初拟的自动化层级（全部“待科室确认”，由科室最终确定）；
- 典型原文里带姓名的片段做匿名化：去掉括号内的姓名，丢弃过长、可能夹带姓名的分句。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_XLSX = ROOT / "护理文书问题" / "产房护理文书问题历年汇总（2023.11-2026.01）.xlsx"
DEFAULT_OUT = ROOT / "src" / "chartproof" / "presets" / "problem_types.json"

DOC_CODES = {
    "体温单": "TW",
    "医嘱单": "YZ",
    "分娩单": "FM",
    "产程单": "CC",
    "催产单": "CY",
    "新生儿单": "XSE",
    "待产单": "DC",
    "核查单": "HC",
    "护理单": "HL",
    "体征单": "TZ",
    "血糖单": "XT",
    "病重单": "BZ",
}

# 初拟层级（序号 → L1/L2/L3）。依据：条件是否明确、字段能否结构化、是否依赖签名/勾选/语义判断；
# 与现有预置规则的实际能力保持一致（标 L1 的必须已有 L1 规则），全部待科室确认。
INITIAL_TIERS = {
    1: "L1", 2: "L1", 3: "L1", 4: "L1", 5: "L3", 6: "L1", 7: "L2", 8: "L2", 9: "L2", 10: "L2", 11: "L1",
    12: "L1", 13: "L1", 14: "L2", 15: "L1", 16: "L2", 17: "L3", 18: "L3",
    19: "L3", 20: "L1", 21: "L1", 22: "L1", 23: "L1", 24: "L2", 25: "L3", 26: "L3", 27: "L1", 28: "L1", 29: "L3",
    30: "L1", 31: "L3", 32: "L1", 33: "L1", 34: "L1", 35: "L1", 36: "L1", 37: "L3", 38: "L3", 39: "L2", 40: "L1", 41: "L3",
    42: "L1", 43: "L1", 44: "L3", 45: "L1", 46: "L1", 47: "L1", 48: "L1", 49: "L3",
    50: "L1", 51: "L1", 52: "L2", 53: "L1", 54: "L3", 55: "L2",
    56: "L1", 57: "L1", 58: "L3", 59: "L1", 60: "L1", 61: "L3", 62: "L1", 63: "L2",
    64: "L1", 65: "L2", 66: "L2", 67: "L3", 68: "L1", 69: "L3", 70: "L1", 71: "L1", 72: "L2",
    73: "L1", 74: "L1", 75: "L3", 76: "L3",
    77: "L1", 78: "L1", 79: "L2", 80: "L1", 81: "L1", 82: "L2", 83: "L3", 84: "L3",
    85: "L1", 86: "L2", 87: "L2", 88: "L3", 89: "L1",
    90: "L1", 91: "L1", 92: "L2", 93: "L3", 94: "L1",
}

TIER_NOTES = {
    "L1": "条件明确、可结构化，初拟自动判定",
    "L2": "依赖勾选、签名、曲线或复杂表格，初拟辅助提示",
    "L3": "需要临床经验或语义理解，初拟人工检查",
}

_BRACKETED = re.compile(r"[（(][^（）()]{0,8}[）)]")
_MAX_KEEP = 24


def anonymize(example: str) -> str:
    text = _BRACKETED.sub("", example).strip()
    return text


def build(xlsx_path: Path) -> dict:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)  # 该文件缺少尺寸信息，只读模式读不出行
    ws = wb["2-问题分类汇总"]
    rows = list(ws.iter_rows(min_row=2, values_only=True))
    out = []
    # 工作表没有序号列：序号按行序编排，与需求文档附录 A 一致
    for no, row in enumerate(rows, start=1):
        doc_name, name = row[0], row[1]
        if doc_name is None or name is None:
            continue
        raw_examples = str(row[5] or "")
        examples = []
        for part in re.split(r"[；;]", raw_examples):
            cleaned = anonymize(part)
            # 过长的分句可能夹带未加括号的姓名，不保留
            if cleaned and len(cleaned) <= _MAX_KEEP:
                examples.append(cleaned)
        out.append(
            {
                "no": no,
                "doc_type_code": DOC_CODES[str(doc_name).strip()],
                "doc_type_name": str(doc_name).strip(),
                "name": str(name).strip(),
                "count": int(row[2] or 0),
                "pct": float(row[3] or 0),
                "batches": int(row[4] or 0),
                "examples": examples,
                "tier": INITIAL_TIERS[no],
                "tier_note": TIER_NOTES[INITIAL_TIERS[no]],
                "confirmation_status": "待科室确认",
            }
        )
    out.sort(key=lambda x: x["no"])
    assert [x["no"] for x in out] == list(range(1, 95)), "问题类型序号不连续"
    return {
        "pack_version": 1,
        "source": xlsx_path.name,
        "note": "94 种问题类型取自历年汇总“2-问题分类汇总”；层级为初拟，全部待科室确认；示例已做匿名化。",
        "problem_types": out,
    }


def main(argv: list[str]) -> int:
    xlsx = Path(argv[1]) if len(argv) > 1 else DEFAULT_XLSX
    dest = Path(argv[2]) if len(argv) > 2 else DEFAULT_OUT
    data = build(xlsx)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    total = sum(x["count"] for x in data["problem_types"])
    tiers = {t: sum(1 for x in data["problem_types"] if x["tier"] == t) for t in ("L1", "L2", "L3")}
    print(f"已生成 {dest}（{len(data['problem_types'])} 类，合计 {total} 条；层级 L1={tiers['L1']} L2={tiers['L2']} L3={tiers['L3']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

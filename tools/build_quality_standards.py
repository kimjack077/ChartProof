"""生成院级护理文书质量评价标准预置台账（95 项）。

需求方补充资料：《山东大学第二医院护理信息（护理文书）质量评价标准 10.14.xlsx》（工作表“修改后”）。
本脚本读取该 Excel，把 95 条评价标准原文与逐条处置口径合并，输出到
`src/chartproof/presets/quality_standards.json`。

处置方式（disposition）：
- mapped       已映射现有规则（自动判定 / 提示复核；部分为部分覆盖，详见 note）
- candidate    候选新增自动规则（需扩充模板字段或参数待科室确认；本次不新增自动规则）
- manual       仅人工检查（进入人工检查清单）
- out_of_scope 不适用 / 超出当前 12 类产房文书范围（管理类、缺文书类型等）

用法（项目根目录）：
    .venv/Scripts/python tools/build_quality_standards.py
    .venv/Scripts/python tools/build_quality_standards.py --source "某路径.xlsx"
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "chartproof" / "presets" / "quality_standards.json"
DEFAULT_SOURCE = ROOT / "文档" / "最新版山东大学第二医院护理信息（护理文书）质量评价标准10.14.xlsx"

DISPOSITIONS = ("mapped", "candidate", "manual", "out_of_scope")
DISPOSITION_LABELS = {
    "mapped": "已映射现有规则",
    "candidate": "候选新增规则（待确认）",
    "manual": "仅人工检查",
    "out_of_scope": "不适用/超出范围",
}

# 逐条处置口径（键为 Excel 顺序条目序号 1～95）
MAPPING: dict[int, dict] = {
    # ---------------- 电子体温单（1～27）
    1: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-ALL-01", "R-X-01", "R-X-03", "R-X-06"],
        "note": "已覆盖日期时间明显错误及破膜/分娩/临产时间跨文书一致性；转入、出院、死亡事件时间及与医嘱执行时间一致性暂无字段与规则，仍需人工核对。",
    },
    2: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-01", "R-TW-03", "R-TW-06"],
        "note": "R-TW-01 覆盖入院 T/P/R/Bp，R-TW-03 覆盖疼痛评估，R-TW-06 覆盖体重；身高无对应字段，转入时监测需人工核对。",
    },
    3: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需先扩充 v2 体温单模板逐时点 T/P/R 提取字段（当前仅体温曲线、呼吸等少量字段），并确认 15:00 常规测量口径。",
    },
    4: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：可基于体温曲线判定；体温≥37.5℃每 4 小时 1 次、正常后连测 3 次的口径待科室确认。",
    },
    5: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-07", "R-TW-08"],
        "note": "R-TW-07 覆盖分娩/手术当日 T/P/R/Bp，R-TW-08 覆盖术后 3 天 7 点体温；手术当日 7:00 加试需结合 v2 逐时点字段核对。",
    },
    6: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-08", "R-TW-12"],
        "note": "R-TW-08 覆盖术后 3 天 7:00 体温，R-TW-12 覆盖术后每 2 小时体温；每日两次（7:00、15:00）常规测试口径需科室确认。",
    },
    7: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "流程性要求，需人工核对未按时测量的原因与顺延记录。",
    },
    8: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "复试标号“√”属于图形符号判读，当前模板未覆盖，需人工核对。",
    },
    9: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "降温符号及降温 30 分钟后体温需人工对照体温单曲线核对。",
    },
    10: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：可基于体温曲线/文本判定“35℃以下写不升”，需扩充字段并确认写法。",
    },
    11: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需扩充 v2 体温单脉搏/心率字段后判定脉搏短绌者是否同时记录脉率与心率。",
    },
    12: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需扩充脉搏字段，并确认脉搏>180 次/分时写“过快”的口径。",
    },
    13: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "呼吸机患者呼吸以“○R”表示，符号判读需人工核对。",
    },
    14: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增跨文书规则：需结合医嘱频次与体温单/生命体征记录单的血压测量记录字段判定分流是否正确。",
    },
    15: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需手术日期与术前当日血压时点字段。",
    },
    16: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-09", "R-TZ-02"],
        "note": "R-TW-09 覆盖 tid 血压勾选“心电显示”，R-TZ-02 覆盖心电监护勾选；体温单每日 07:00/15:00 两次血压记录尚无自动规则。",
    },
    17: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "是否标注下肢血压需人工核对。",
    },
    18: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：血压、体重每周 1 次的周频次校验，需扩充逐日血压/体重字段并按住院天数判定。",
    },
    19: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需医嘱中的出入量记录与体温单出入量字段配套。",
    },
    20: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需体温单出入量、大便量逐日记录字段。",
    },
    21: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：需体温单出入量记录与“xx小时”注记字段。",
    },
    22: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-02"],
        "note": "R-TW-02 覆盖大便次数与量成对记录；失禁“*”与人工肛门符号标记未覆盖，需人工核对。",
    },
    23: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "需对照医嘱/护理记录人工核对导泻剂、灌肠后大便次数记录。",
    },
    24: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-03"],
        "note": "R-TW-03 覆盖入院/术前/分娩/开全/产后 2h 疼痛评估时点；无痛时记录“0分”后可免常规评估的口径需人工核对。",
    },
    25: {
        "disposition": "candidate",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "候选新增规则：疼痛评分 1-3 分每日 1 次、≥4 分每 4 小时 1 次至<4 分的频次校验，分级参数待科室确认。",
    },
    26: {
        "disposition": "manual",
        "doc_type_code": "TW",
        "rule_nos": [],
        "note": "事件触发型实时疼痛评估，语义判断为主，需人工核对（可结合大模型辅助提示）。",
    },
    27: {
        "disposition": "mapped",
        "doc_type_code": "TW",
        "rule_nos": ["R-TW-04"],
        "note": "R-TW-04 覆盖疼痛评分≥4 分后有止痛措施/复评；皮下 30min、静滴 15min、口服 1h、贴剂 4h 的复评时间窗与复评符号未覆盖，参数待科室确认。",
    },
    # ---------------- 医嘱执行（28～33）
    28: {
        "disposition": "mapped",
        "doc_type_code": "YZ",
        "rule_nos": ["R-YZ-01", "R-YZ-03", "R-YZ-04", "R-YZ-08"],
        "note": "R-YZ-01 覆盖临时医嘱执行签名，R-YZ-03/04/08 覆盖医嘱未接/未执行；长期医嘱处理签名及所有医嘱逐条签名需人工核对。",
    },
    29: {
        "disposition": "mapped",
        "doc_type_code": "YZ",
        "rule_nos": ["R-YZ-01", "R-YZ-02"],
        "note": "R-YZ-01 覆盖执行护士签名，R-YZ-02 覆盖执行时间。",
    },
    30: {
        "disposition": "candidate",
        "doc_type_code": "YZ",
        "rule_nos": [],
        "note": "候选新增跨文书规则：需医嘱执行时间与护理记录时间字段（医嘱单、一般护理单尚缺真实 HIS 样本）。",
    },
    31: {
        "disposition": "manual",
        "doc_type_code": "YZ",
        "rule_nos": [],
        "note": "“护士知晓给药时间管理细则”为现场访谈/管理类，需人工检查；执行时间记录可参考 R-YZ-02。",
    },
    32: {
        "disposition": "mapped",
        "doc_type_code": "YZ",
        "rule_nos": ["R-YZ-06"],
        "note": "R-YZ-06（L2）对答医嘱签名与执行签名一致性做提示；核对流程本身需人工检查。",
    },
    33: {
        "disposition": "manual",
        "doc_type_code": "YZ",
        "rule_nos": [],
        "note": "输液闭环依赖扫码/执行系统记录，导出文书无法完整判定，需人工检查。",
    },
    # ---------------- 护理记录单（34～47）
    34: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "总体原则（客观、真实、准确、及时、完整、规范），需人工/语义判断。",
    },
    35: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "表述质量需人工判断，可结合大模型辅助提示及词典/错别字规则（如 R-FM-08）。",
    },
    36: {
        "disposition": "candidate",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "候选新增规则：需一般护理记录单真实 HIS 模板与字段（现为模拟版式 v1）。",
    },
    37: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "病情观察、护理措施与效果的整体性描述，需人工/语义核对。",
    },
    38: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "是否体现病情变化与治疗护理动态过程，需人工/语义核对。",
    },
    39: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "专科护理特点与专业内涵，需人工核对。",
    },
    40: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "入院、术前、术日、术后、出院等特殊时点的记录内容，需人工/语义核对。",
    },
    41: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "需需求方提供医院《病情评估制度》原文后确定记录时间和频次口径。",
    },
    42: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "护理记录模板建设属管理类，需人工检查。",
    },
    43: {
        "disposition": "candidate",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "候选新增规则：可做跨记录/跨患者文本重复检测（L2 提示）；是否与患者实际相符仍需人工核对。",
    },
    44: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "护理计划单不在当前 12 类产房文书范围内。",
    },
    45: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "护理计划单不在当前 12 类产房文书范围内。",
    },
    46: {
        "disposition": "manual",
        "doc_type_code": "HL",
        "rule_nos": [],
        "note": "涉及危急值报告单与医院制度原文，需人工核对；“知晓查询处理方式”属访谈项。",
    },
    47: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "出院记录/《护理日夜交接班报告汇总单》不在当前 12 类产房文书范围内。",
    },
    # ---------------- 危重护理记录单（48～56）
    48: {
        "disposition": "mapped",
        "doc_type_code": "BZ",
        "rule_nos": ["R-BZ-01"],
        "note": "R-BZ-01 覆盖首次记录生命体征与首次评估非空；是否写明病情进展及下达危重原因需人工/AI 语义核对。",
    },
    49: {
        "disposition": "candidate",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "候选新增规则：可对首次评估文本做“腕带”关键词校验；需扩充 v2 病重单首次评估字段并确认写法。",
    },
    50: {
        "disposition": "candidate",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "候选新增规则：需扩充 v2 病重单逐条生命体征记录提取字段后判定每 4 小时 1 次、体温每日至少 4 次。",
    },
    51: {
        "disposition": "manual",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "病情观察、护理措施及效果、手术/介入/内镜相关记录属语义完整性判断，需人工核对（可结合大模型辅助提示）。",
    },
    52: {
        "disposition": "mapped",
        "doc_type_code": "BZ",
        "rule_nos": ["R-BZ-02"],
        "note": "R-BZ-02 覆盖每班接班评估频次；病情变化随时记录需人工核对。",
    },
    53: {
        "disposition": "manual",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "每班交班小结及接班确认内容需人工核对。",
    },
    54: {
        "disposition": "candidate",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "候选新增规则：需扩充 v2 病重单出入量、饮水量、食物含水量字段。",
    },
    55: {
        "disposition": "candidate",
        "doc_type_code": "BZ",
        "rule_nos": [],
        "note": "候选新增规则：需扩充 v2 病重单口入量/饮食种类字段。",
    },
    56: {
        "disposition": "mapped",
        "doc_type_code": "BZ",
        "rule_nos": ["R-BZ-03", "R-BZ-04"],
        "note": "R-BZ-03 覆盖大便性状颜色，R-BZ-04 覆盖小便性状颜色。",
    },
    # ---------------- 手术安全核查记录（57～59）
    57: {
        "disposition": "mapped",
        "doc_type_code": "HC",
        "rule_nos": ["R-HC-02"],
        "note": "R-HC-02 覆盖核查单表头/临产/接产/产后 2h/特殊情况无空项；“不允许提前或延后填写”需人工核对时间。",
    },
    58: {
        "disposition": "manual",
        "doc_type_code": "HC",
        "rule_nos": [],
        "note": "手术过程中更换医师/护士及据实签名需人工核对（v2 核查单无签名区域字段）。",
    },
    59: {
        "disposition": "mapped",
        "doc_type_code": "HC",
        "rule_nos": ["R-HC-04"],
        "note": "R-HC-04 覆盖医师签名区域；麻醉医师、手术室护士签名及三方确认需人工核对。",
    },
    # ---------------- 手术清点记录（60～64）
    60: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术清点记录单不在当前 12 类产房文书范围内，无模板与真实样本。",
    },
    61: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术清点记录单不在当前 12 类产房文书范围内。",
    },
    62: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术清点记录单不在当前 12 类产房文书范围内。",
    },
    63: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术清点记录单不在当前 12 类产房文书范围内（原表扣分列为空）。",
    },
    64: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术清点记录单不在当前 12 类产房文书范围内。",
    },
    # ---------------- 其他（65～85）
    65: {
        "disposition": "manual",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "错字规范修改与电子病历修改留痕需人工/系统核对；可结合错别字规则（R-FM-08）与全文检索（R-ALL-01）。",
    },
    66: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "电子病历系统身份识别、修改痕迹与归档管理属信息系统功能，非导出文书可判定范围。",
    },
    67: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "病历车存放、上锁属现场管理类，不适用本系统自动校对。",
    },
    68: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "运行病历排序、整洁属现场管理类，不适用本系统自动校对。",
    },
    69: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "手术交接单、转科交接单、危重患者转运交接单不在当前 12 类产房文书范围内。",
    },
    70: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "输血护理记录单不在当前 12 类产房文书范围内。",
    },
    71: {
        "disposition": "mapped",
        "doc_type_code": "XT",
        "rule_nos": ["R-XT-01", "R-XT-02"],
        "note": "R-XT-01 覆盖血糖时点齐全（含“未进食”例外），R-XT-02 覆盖血糖监测符合医嘱频次；“未测有原因说明”需人工核对。",
    },
    72: {
        "disposition": "mapped",
        "doc_type_code": "TZ",
        "rule_nos": ["R-TZ-01", "R-TZ-03", "R-TZ-05"],
        "note": "R-TZ-03 覆盖血压记录符合医嘱频次，R-TZ-01 覆盖 tid 血压时点，R-TZ-05 覆盖固定时点；其余监测项目及频次需人工核对。",
    },
    73: {
        "disposition": "candidate",
        "doc_type_code": "TZ",
        "rule_nos": [],
        "note": "候选新增跨文书规则：需医嘱/监护开始时间与体征单首次记录时间字段。",
    },
    74: {
        "disposition": "mapped",
        "doc_type_code": "TZ",
        "rule_nos": ["R-TZ-05"],
        "note": "R-TZ-05 覆盖固定时点（00/07/15/21）漏记；“至少每 4 小时”与按病情调整的口径需科室确认。",
    },
    75: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "压力性损伤风险评估单不在当前 12 类产房文书范围内。",
    },
    76: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "跌倒风险评估单不在当前 12 类产房文书范围内。",
    },
    77: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "VTE 风险评估单不在当前 12 类产房文书范围内。",
    },
    78: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "非计划拔管风险评估单不在当前 12 类产房文书范围内。",
    },
    79: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "自理能力评估单不在当前 12 类产房文书范围内（原表扣分列为空）。",
    },
    80: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "其他评估单不在当前 12 类产房文书范围内。",
    },
    81: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "护理交接班报告不在当前 12 类产房文书范围内。",
    },
    82: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "知情同意书不在当前 12 类产房文书范围内。",
    },
    83: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "病历首页不在当前 12 类产房文书范围内。",
    },
    84: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "中医适宜技术治疗单及闭环流程不在当前范围内。",
    },
    85: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "应急文书备用（网瘫表格）属现场应急管理类，不适用本系统自动校对。",
    },
    # ---------------- PDA 管理（86～91）
    **{
        seq: {
            "disposition": "out_of_scope",
            "doc_type_code": None,
            "rule_nos": [],
            "note": "PDA 管理/现场操作类，不适用本系统自动校对。",
        }
        for seq in range(86, 92)
    },
    # ---------------- 信息系统功能（92～94）
    **{
        seq: {
            "disposition": "out_of_scope",
            "doc_type_code": None,
            "rule_nos": [],
            "note": "信息系统操作/管理类，不适用本系统自动校对。",
        }
        for seq in range(92, 95)
    },
    # ---------------- 总原则（95）
    95: {
        "disposition": "out_of_scope",
        "doc_type_code": None,
        "rule_nos": [],
        "note": "总原则，作为规则依据来源引用，不单独转规则；需需求方提供《山东省护理文书书写规范（2026年版）》原文。",
    },
}


def _resolve_merged(ws):
    merged = {}
    for rng in ws.merged_cells.ranges:
        top_left = ws.cell(rng.min_row, rng.min_col).value
        for row in ws.iter_rows(min_row=rng.min_row, max_row=rng.max_row, min_col=rng.min_col, max_col=rng.max_col):
            for cell in row:
                merged[(cell.row, cell.column)] = top_left
    return merged


def extract_standards(source: Path) -> list[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(source, data_only=True)
    ws = wb["修改后"]
    merged = _resolve_merged(ws)

    def value(row: int, col: int):
        v = merged.get((row, col))
        if v is None:
            v = ws.cell(row, col).value
        return v

    standards: list[dict] = []
    category = ""
    for row in range(4, ws.max_row + 1):
        a = value(row, 1)
        c = value(row, 3)
        if a and str(a).strip():
            category = str(a).strip()
        if not c or not str(c).strip():
            continue
        text = str(c).strip()
        if text.startswith("参考资料") or category.startswith("参考资料"):
            continue
        seq = len(standards) + 1
        mapping = MAPPING.get(seq)
        if mapping is None:
            raise SystemExit(f"第 {seq} 条（Excel 第 {row} 行）缺少处置口径：{text}")
        score = value(row, 7)
        deduction = value(row, 8)
        standards.append(
            {
                "id": f"QS-{seq:02d}",
                "seq": seq,
                "category": category,
                "text": text,
                "score": float(score) if isinstance(score, (int, float)) else None,
                "deduction": float(deduction) if isinstance(deduction, (int, float)) else None,
                "disposition": mapping["disposition"],
                "doc_type_code": mapping.get("doc_type_code"),
                "rule_nos": list(mapping.get("rule_nos") or []),
                "note": mapping.get("note") or "",
                "confirmation_status": "待科室确认",
                "source_row": row,
            }
        )
    return standards


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成质量评价标准预置台账 JSON")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="质量评价标准 Excel 路径")
    args = parser.parse_args(argv)
    source = Path(args.source)
    if not source.is_file():
        print(f"未找到质量评价标准 Excel：{source}", file=sys.stderr)
        return 1
    standards = extract_standards(source)
    if len(standards) != 95:
        print(f"条目数量应为 95，实际 {len(standards)}", file=sys.stderr)
        return 1
    if set(MAPPING) != set(range(1, 96)):
        print("处置口径序号不完整或超出 1～95", file=sys.stderr)
        return 1
    bad = [s["id"] for s in standards if s["disposition"] not in DISPOSITIONS]
    if bad:
        print(f"处置方式无效：{bad}", file=sys.stderr)
        return 1
    payload = {
        "pack_version": 1,
        "source": source.name,
        "note": "需求方《护理信息（护理文书）质量评价标准》（2026-10-14 版，工作表“修改后”）95 项评价标准台账。"
        "处置方式：mapped=已映射现有规则（部分为部分覆盖，详见说明）；candidate=候选新增自动规则（本次不新增，参数待科室确认）；"
        "manual=仅人工检查（进入相应文书人工检查清单）；out_of_scope=不适用/超出当前 12 类产房文书范围。全部条目确认状态为待科室确认。",
        "standards": standards,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = Counter(s["disposition"] for s in standards)
    cats = Counter(s["category"] for s in standards)
    print(f"已生成 {OUT}（{len(standards)} 项）")
    print("处置分布：" + "，".join(f"{DISPOSITION_LABELS[d]} {counts.get(d, 0)}" for d in DISPOSITIONS))
    print("类别分布：" + "，".join(f"{k} {v}" for k, v in cats.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

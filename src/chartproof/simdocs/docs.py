"""开发自造的 12 类模拟护理文书（V7 10.1）：同一套版式同时生成页面与预置模板。

- 所有姓名、住院号、日期均为自造示例数据（测试患者甲、T000001 等），不含任何真实患者信息；
- 页面上的每个取值格、勾选框、签名位、体温曲线都登记了 Tag，模板字段区域由这些 Tag 自动推导，
  因此模板区域和 PDF 文字坐标严格对应（提取、规则、定位可以端到端回归）；
- 通过 values 覆盖可以注入已知缺陷（漏填、时间不一致、错误用法等），并写入答案卡。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chartproof.core.templates.model import DocTemplate, Extractor, MatchHints, TemplateField
from chartproof.simdocs.layout import (
    BODY,
    LANDSCAPE,
    MARGIN,
    PORTRAIT,
    Cell,
    Page,
    bbox_union,
    curve_grid,
    register_font,
)
from chartproof.util import now_iso, write_json_atomic

# ---------------------------------------------------------------------- 自造示例数据
DEFAULT_IDENTITY: dict[str, str] = {
    "patient_name": "测试患者甲",
    "sex": "女",
    "age": "28",
    "department": "产科",
    "bed_no": "12",
    "inpatient_no": "T000001",
    "admission_datetime": "2026-11-28 08:00",
}

# 统一口径的“标准病例”取值（与规则字段编码对齐；日期都设在 2026 年）
STANDARD_VALUES: dict[str, dict[str, Any]] = {
    "TW": {
        "admission_date": "2026-11-28", "delivery_time": "2026-11-28 16:30", "birth_weight": "3400",
        "adm_T": "36.7", "adm_P": "82", "adm_R": "19", "adm_Bp": "118/76",
        "dlv_T": "36.9", "dlv_P": "86", "dlv_R": "20", "dlv_Bp": "120/78",
        "weight_admission": "62", "weight_delivery": "61", "weight_surgery_day": "",
        "pain_admission": "2分", "pain_delivery": "3分", "pain_full": "4分", "pain_post2h": "2分",
        "pain_preop": "", "pain_analgesia_30m": "", "pain_score": "3", "pain_measure": "舒适体位", "pain_time": "2026-11-28 17:00",
        "temperature_times": ["2026-11-28 08:00", "2026-11-28 10:00", "2026-11-28 12:00"],
        "analgesia_start": "", "surgery_end": "",
        "vte_assessment": "低危", "selfcare_assessment": "自理能力轻度依赖",
        "newborn_transfer_time": "",
        "stool_count": ["1", "0"], "stool_amount": ["少量", "0"],
        "bp_tid_ecg_check": True,
    },
    "YZ": {
        "order_content": ["会阴擦洗", "健康宣教"], "order_frequency": ["bid", "qd"], "order_status": ["已执行", "已执行"],
        "order_start": ["2026-11-28 09:00", "2026-11-28 09:30"], "order_stop": ["2026-11-30 09:00", "2026-11-28 10:00"],
        "exec_datetime": ["2026-11-28 09:10", "2026-11-28 09:40"], "nurse_sign": ["李护士", "王护士"],
        "order_nurse_sign": "", "accoucheur_sign": "", "baby_nurse_sign": "", "newborn_transfer_time": "",
        "order_category": ["临时", "临时"],
    },
    "FM": {
        "edc": "2026-12-05", "rom_time": "2026-11-28 06:30", "delivery_time": "2026-11-28 16:30",
        "labor_onset_time": "2026-11-28 02:00", "fetal_position": "LOA", "gestational_weeks": "39+2周",
        "birth_weight": "3400", "drug_name": "卡孕栓", "drug_route": "舌下含服",
        "operation_names": "会阴侧切缝合术", "bladder_assessment_post2h": "已自解小便",
        "accoucheur_sign": "张医生", "baby_nurse_sign": "刘护士",
    },
    "CC": {
        "gravida_para": "G1P0", "edc": "2026-12-05", "rom_time": "2026-11-28 06:30",
        "transfer_labor_room_time": "2026-11-28 07:00", "to_or_time": "2026-11-28 15:50",
        "bladder_assessment": "已自解小便", "labor_onset_time": "2026-11-28 02:00", "delivery_time": "2026-11-28 16:30",
        "fetal_position": "LOA",
        "exam_time": ["2026-11-28 08:00", "2026-11-28 12:00"],
        "fetal_station": ["-2", "-1"], "exam_method": ["阴道检查", "阴道检查"],
    },
    "CY": {
        "edc": "2026-12-05", "rom_time": "2026-11-28 06:30", "oxytocin_start": "2026-11-28 09:00",
        "oxytocin_status": "滴注中", "stop_time": "",
        "voiding_time": ["2026-11-28 09:00", "2026-11-28 11:00", "2026-11-28 13:00"],
    },
    "XSE": {
        "delivery_time": "2026-11-28 16:30", "birth_weight": "3400", "fetal_position": "LOA",
        "gestational_weeks": "39+2周", "apgar1": "9", "apgar5": "10", "apgar10": "10",
        "newborn_transfer_time": "", "transfer_time": "", "transfer_reason": "", "transfer_order": "",
        "baby_nurse_sign": "刘护士",
    },
    "DC": {
        "edc": "2026-12-05", "rom_time": "2026-11-28 06:30", "gestational_weeks": "39+2周",
        "fh_admission": "142", "gravida_para": "G1P0", "transfer_labor_room_time": "2026-11-28 07:00",
        "bladder_assessment": "已自解小便", "gpa": "G1P0", "past_history": "无特殊", "allergy_history": "无",
        "fh_time": ["2026-11-28 08:00", "2026-11-28 12:00", "2026-11-28 16:00", "2026-11-28 20:00"],
    },
    "HC": {
        "labor_onset_time": "2026-11-28 02:00", "delivery_time": "2026-11-28 16:30",
        "hc_header": "产妇信息核对无误", "hc_labor": "临产交接核对完成", "hc_delivery": "接产物品核对完成",
        "hc_post2h": "产后2小时观察完成", "hc_special": "无特殊情况",
        "doctor_no": "D001", "doctor_name": "张医生", "doctor_sign": "张医生",
        "operator_sign": "王护士", "counter_sign": "李护士",
    },
    "HL": {
        "record_time": "2026-11-28 15:44",
        "nursing_note": "患者神志清楚，生命体征平稳，准确记录24小时出入量。",
        "pain_admission": "2分", "pain_delivery": "3分", "pain_full": "4分", "pain_post2h": "2分",
        "pain_score": "3", "pain_measure": "舒适体位", "pain_time": "2026-11-28 17:00",
    },
    "TZ": {
        "record_start": "2026-11-28 07:00", "record_end": "2026-11-28 21:00",
        "bp_time": ["2026-11-28 07:00", "2026-11-28 15:00", "2026-11-28 21:00"],
        "bp_value": ["118/76", "116/74", "120/78"],
        "vital_time": ["2026-11-28 07:00", "2026-11-28 15:00", "2026-11-28 21:00"],
        "spo2": "98", "ecg_monitor_check": True,
    },
    "XT": {
        "glu_fasting": "4.8", "glu_post_breakfast": "6.5", "glu_post_lunch": "6.8",
        "glu_post_dinner": "7.0", "glu_bedtime": "5.6",
    },
    "BZ": {
        "critical_start": "2026-11-28 09:00", "last_record_time": "2026-11-28 21:00",
        "postpartum_transfer_time": "2026-11-29 09:00",
        "vs_T": "36.8", "vs_P": "84", "vs_R": "20", "vs_Bp": "118/76", "first_assessment": "神志清楚，病情稳定",
        "shift_assessment_time": ["2026-11-28 09:00", "2026-11-28 15:00", "2026-11-28 21:00"],
        "stool_amount": "0", "stool_character": "未解", "urine_amount": "200ml", "urine_character": "淡黄清亮",
    },
}

DOC_NAMES = {
    "TW": "体温单", "YZ": "医嘱单", "FM": "分娩单", "CC": "产程单", "CY": "催产单", "XSE": "新生儿单",
    "DC": "待产单", "HC": "核查单", "HL": "护理单", "TZ": "体征单", "XT": "血糖单", "BZ": "病重单",
}
DOC_CODES = tuple(DOC_NAMES)

DATETIME_FIELDS = {
    "admission_datetime", "delivery_time", "rom_time", "labor_onset_time", "transfer_labor_room_time", "to_or_time",
    "oxytocin_start", "stop_time", "order_start", "order_stop", "exec_datetime", "analgesia_start", "surgery_end",
    "critical_start", "last_record_time", "postpartum_transfer_time", "transfer_time", "record_start", "record_end",
    "newborn_transfer_time", "pain_time", "record_time", "admission_date", "edc", "voiding_time", "temperature_times",
    "bp_time", "vital_time", "fh_time", "shift_assessment_time", "exam_time",
}
NUMBER_FIELDS = {
    "adm_T", "adm_P", "adm_R", "dlv_T", "dlv_P", "dlv_R", "weight_admission", "weight_delivery",
    "weight_surgery_day", "pain_score", "apgar1", "apgar5", "apgar10", "birth_weight", "spo2", "vs_T", "vs_P", "vs_R",
    "fh_admission", "glu_fasting", "glu_post_breakfast", "glu_post_lunch", "glu_post_dinner", "glu_bedtime",
}
LABELS = {
    "patient_name": "姓名", "sex": "性别", "age": "年龄", "department": "科室", "bed_no": "床号", "inpatient_no": "住院号",
    "admission_date": "入院日期", "admission_datetime": "入院时间",
    "adm_T": "入院体温", "adm_P": "入院脉搏", "adm_R": "入院呼吸", "adm_Bp": "入院血压",
    "dlv_T": "分娩体温", "dlv_P": "分娩脉搏", "dlv_R": "分娩呼吸", "dlv_Bp": "分娩血压",
    "weight_admission": "入院体重", "weight_delivery": "分娩当日体重", "weight_surgery_day": "手术当日体重",
    "pain_admission": "入院疼痛评估", "pain_delivery": "分娩疼痛评估", "pain_full": "开全疼痛评估",
    "pain_post2h": "产后2h疼痛评估", "pain_preop": "术前疼痛评估", "pain_analgesia_30m": "无痛后30min评估",
    "pain_score": "疼痛评分", "pain_measure": "止痛措施", "pain_time": "疼痛复评时间",
    "temperature_times": "体温测量时间", "analgesia_start": "无痛开始时间", "surgery_end": "手术结束时间",
    "vte_assessment": "VTE评估", "selfcare_assessment": "自理能力评估", "newborn_transfer_time": "新生儿转科时间",
    "stool_count": "大便次数", "stool_amount": "大便量", "bp_tid_ecg_check": "心电显示",
    "delivery_time": "分娩时间", "birth_weight": "新生儿体重", "rom_time": "破膜时间", "edc": "预产期",
    "labor_onset_time": "规律宫缩时间", "fetal_position": "胎位", "gestational_weeks": "孕周",
    "order_content": "医嘱内容", "order_frequency": "频次", "order_status": "医嘱状态", "order_start": "开始时间",
    "order_stop": "停止时间", "exec_datetime": "执行时间", "nurse_sign": "护士签名", "order_nurse_sign": "开嘱护士",
    "accoucheur_sign": "接生者签名", "baby_nurse_sign": "护婴者签名", "order_category": "类别",
    "drug_name": "药名", "drug_route": "给药途径", "operation_names": "手术操作名称",
    "bladder_assessment_post2h": "产后2h膀胱评估",
    "gravida_para": "孕产次", "transfer_labor_room_time": "转产房时间", "to_or_time": "转手术室时间",
    "bladder_assessment": "膀胱评估", "exam_time": "检查时间", "fetal_station": "先露位置", "exam_method": "检查方式",
    "gpa": "孕产史", "past_history": "既往史", "allergy_history": "过敏史",
    "oxytocin_start": "催产素开始时间", "oxytocin_status": "催产素状态", "stop_time": "停止时间",
    "voiding_time": "排尿时间",
    "apgar1": "Apgar 1分钟", "apgar5": "Apgar 5分钟", "apgar10": "Apgar 10分钟",
    "transfer_time": "转科时间", "transfer_reason": "转科原因", "transfer_order": "转科医嘱",
    "fh_admission": "入院胎心", "fh_time": "胎心时间",
    "hc_header": "表头段", "hc_labor": "临产段", "hc_delivery": "接产段", "hc_post2h": "产后2h段", "hc_special": "特殊段",
    "doctor_no": "医师工号", "doctor_name": "医师姓名", "doctor_sign": "医师签名",
    "operator_sign": "操作者签名", "counter_sign": "核对者签名",
    "record_time": "记录时间", "nursing_note": "护理记录内容",
    "record_start": "记录起始时间", "record_end": "记录结束时间", "bp_time": "血压测量时间", "bp_value": "血压值",
    "vital_time": "生命体征时间", "spo2": "血氧饱和度", "ecg_monitor_check": "心电显示",
    "glu_fasting": "空腹血糖", "glu_post_breakfast": "早餐后2h血糖", "glu_post_lunch": "午餐后2h血糖",
    "glu_post_dinner": "晚餐后2h血糖", "glu_bedtime": "睡前血糖",
    "critical_start": "下病重时间", "last_record_time": "最后记录时间", "postpartum_transfer_time": "产后转出时间",
    "vs_T": "体温", "vs_P": "脉搏", "vs_R": "呼吸", "vs_Bp": "血压", "first_assessment": "首次评估",
    "shift_assessment_time": "班次评估时间", "stool_character": "大便性状", "urine_amount": "尿量", "urine_character": "尿液性状",
}


@dataclass
class BuiltDoc:
    code: str
    name: str
    identity: dict[str, str]
    values: dict[str, Any]
    pages: list[Page] = field(default_factory=list)
    template: DocTemplate | None = None

    @property
    def defects(self) -> list[dict[str, Any]]:
        out = []
        for page in self.pages:
            for mark in page.defects:
                out.append({"defect": mark.defect, "page": mark.page, "bbox": mark.bbox, "note": mark.note})
        return out


def _ident(identity: dict[str, str] | None) -> dict[str, str]:
    return {**DEFAULT_IDENTITY, **(identity or {})}


def _vals(code: str, values: dict[str, Any] | None) -> dict[str, Any]:
    return {**STANDARD_VALUES.get(code, {}), **(values or {})}


def _list(value: Any, count: int = 1) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value) + [""] * (count - len(value))
    return [value] * count


def _begin(code: str, identities: dict[str, str], *, landscape: bool = False) -> tuple[Page, float]:
    page = Page(1, size=LANDSCAPE if landscape else PORTRAIT)
    y = page.header(identities)
    y = page.title(DOC_NAMES[code], y + 4)
    return page, y


def _kv(page: Page, y: float, pairs: list[tuple[str, Any, float, str | None]], *, h: float = 16.0) -> float:
    """一行“标签｜取值格”，取值可空；返回下沿 y。"""
    cur = MARGIN
    from chartproof.simdocs.layout import LABEL_GAP, SMALL, text_width

    for label, value, width, code in pairs:
        lw = text_width(label, SMALL) + 10
        page.label(cur, y, lw, h, label)
        page.cell(cur + lw + LABEL_GAP, y, width, h, "" if value is None else str(value), size=BODY, align="left", field=code)
        cur += lw + LABEL_GAP + width
    return y + h


# ---------------------------------------------------------------------- 各文书版式
def _build_tw(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("TW", ident, landscape=True)
    w = page.width - 2 * MARGIN
    y = page.section(MARGIN, y, w, "入院生命体征")
    y = _kv(page, y, [("体温(℃)", v["adm_T"], 70, "adm_T"), ("脉搏", v["adm_P"], 60, "adm_P"), ("呼吸", v["adm_R"], 60, "adm_R"), ("血压(mmHg)", v["adm_Bp"], 95, "adm_Bp")])
    y = page.section(MARGIN, y + 2, w, "分娩当日生命体征")
    y = _kv(page, y, [("体温(℃)", v["dlv_T"], 70, "dlv_T"), ("脉搏", v["dlv_P"], 60, "dlv_P"), ("呼吸", v["dlv_R"], 60, "dlv_R"), ("血压(mmHg)", v["dlv_Bp"], 95, "dlv_Bp")])
    y = page.section(MARGIN, y + 2, w, "体重与评估")
    y = _kv(page, y, [("入院体重", v["weight_admission"], 60, "weight_admission"), ("分娩日体重", v["weight_delivery"], 60, "weight_delivery"), ("手术日体重", v["weight_surgery_day"], 60, "weight_surgery_day"), ("疼痛评分", v["pain_score"], 50, "pain_score")])
    y = _kv(page, y, [("入院疼痛", v["pain_admission"], 75, "pain_admission"), ("分娩疼痛", v["pain_delivery"], 75, "pain_delivery"), ("开全疼痛", v["pain_full"], 75, "pain_full"), ("产后2h疼痛", v["pain_post2h"], 75, "pain_post2h")])
    y = _kv(page, y, [("术前疼痛", v["pain_preop"], 75, "pain_preop"), ("无痛后30min", v["pain_analgesia_30m"], 75, "pain_analgesia_30m"), ("止痛措施", v["pain_measure"], 95, "pain_measure"), ("复评时间", v["pain_time"], 120, "pain_time")])
    y = _kv(page, y, [("无痛开始", v["analgesia_start"], 120, "analgesia_start"), ("手术结束", v["surgery_end"], 120, "surgery_end"), ("分娩时间", v["delivery_time"], 120, "delivery_time"), ("新生儿体重", v["birth_weight"], 70, "birth_weight")])
    # 大便记录表（重复记录）
    y = page.section(MARGIN, y + 2, w, "大便记录")
    page.header_cells(MARGIN, y, [150, 120, 120, 133], 16, ["日期", "大便次数", "大便量", "备注"], size=9)
    y += 16
    counts = _list(v["stool_count"], 2)
    amounts = _list(v["stool_amount"], 2)
    dates = ["2026-11-28", "2026-11-29"]
    for i in range(2):
        page.data_cells(MARGIN, y, [150, 120, 120, 133], 16, [dates[i], counts[i], amounts[i], ""], [None, "stool_count", "stool_amount", None], group="stool", repeating=True)
        y += 16
    # 体温曲线 + 心电显示勾选框 + 出院评估
    grid_x = MARGIN
    curve_grid(page, grid_x, y + 12, 330, 85, [36.7, 36.9, 37.1, 36.8, 36.6, 36.9], field="temp_curve", labels=["08", "10", "12", "14", "16", "18"])
    cx = grid_x + 360
    from chartproof.simdocs.layout import LABEL_GAP

    label_cell = page.cell(cx, y + 12, 80, 16, "心电显示", size=BODY, border=False, align="left", tag=False)
    page.check_cell(label_cell, bool(v["bp_tid_ecg_check"]), "bp_tid_ecg_check")
    cy = y + 34
    page.label(cx, cy, 76, 16, "VTE评估")
    page.cell(cx + 76 + LABEL_GAP, cy, 100, 16, str(v["vte_assessment"]), size=BODY, align="left", field="vte_assessment")
    cy += 16
    page.label(cx, cy, 76, 16, "自理能力")
    page.cell(cx + 76 + LABEL_GAP, cy, 110, 16, str(v["selfcare_assessment"]), size=BODY, align="left", field="selfcare_assessment")
    cy += 16
    page.label(cx, cy, 90, 16, "新生儿转科时间")
    page.cell(cx + 90 + LABEL_GAP, cy, 100, 16, str(v.get("newborn_transfer_time", "")), size=BODY, align="left", field="newborn_transfer_time")
    page.footer()
    return [page], ["体温单", "入院生命体征", "大便记录", "分娩当日生命体征"]


def _build_yz(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("YZ", ident)
    headers = ["类别", "医嘱内容", "频次", "状态", "开始时间", "停止时间", "执行时间", "护士签名"]
    widths = [42, 82, 42, 44, 84, 84, 84, 61]
    page.header_cells(MARGIN, y, widths, 16, headers, size=8.5)
    y += 16
    rows = len(_list(v["order_content"], 2))
    contents = _list(v["order_content"], 2)
    freqs = _list(v["order_frequency"], 2)
    statuses = _list(v["order_status"], 2)
    starts = _list(v["order_start"], 2)
    stops = _list(v["order_stop"], 2)
    execs = _list(v["exec_datetime"], 2)
    signs = _list(v["nurse_sign"], 2)
    cats = _list(v["order_category"], 2) or ["临时"] * 2
    for i in range(rows):
        values = [cats[i], contents[i], freqs[i], statuses[i], starts[i], stops[i], execs[i], ""]
        cells = page.data_cells(
            MARGIN, y, widths, 18, values,
            [None, "order_content", "order_frequency", "order_status", "order_start", "order_stop", "exec_datetime", None],
            group="yz", repeating=True, size=8.5,
        )
        anchor: Cell = cells[0]  # 类别列作为锚点（“临时”每行相同，逐行取签名区域）
        page.sign_cell(MARGIN + sum(widths[:-1]), y, widths[-1], 18, signs[i] or None, "nurse_sign", anchor=anchor, group="yz", repeating=True)
        if not signs[i]:
            page.mark("nurse_sign_missing", page.norm(MARGIN + sum(widths[:-1]), y, MARGIN + sum(widths), y + 18), f"第 {i + 1} 行临时医嘱无护士签名")
        y += 18
    y += 10
    y = _kv(page, y, [("新生儿转科时间", v.get("newborn_transfer_time", ""), 120, "newborn_transfer_time")])
    page.footer()
    return [page], ["医嘱单", "医嘱内容", "护士签名"]


def _sign_block(page: Page, x: float, y: float, label: str, person: str | None, field_code: str) -> None:
    label_cell = page.cell(x, y, 74, 26, label, size=BODY, border=False, align="right", tag=False)
    page.sign_cell(x + 78, y, 96, 26, person, field_code, anchor=label_cell)


def _build_fm(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("FM", ident)
    y = _kv(page, y, [("预产期", v["edc"], 100, "edc"), ("破膜时间", v["rom_time"], 115, "rom_time"), ("分娩时间", v["delivery_time"], 115, "delivery_time")])
    y = _kv(page, y, [("规律宫缩时间", v["labor_onset_time"], 110, "labor_onset_time"), ("胎位", v["fetal_position"], 55, "fetal_position"), ("孕周", v["gestational_weeks"], 65, "gestational_weeks")])
    y = _kv(page, y, [("新生儿体重(g)", v["birth_weight"], 80, "birth_weight"), ("药名", v["drug_name"], 85, "drug_name"), ("给药途径", v["drug_route"], 80, "drug_route")])
    y = _kv(page, y, [("手术操作名称", v["operation_names"], 330, "operation_names")])
    y = _kv(page, y, [("产后2h膀胱评估", v["bladder_assessment_post2h"], 300, "bladder_assessment_post2h")])
    y += 12
    _sign_block(page, MARGIN, y, "接生者", v.get("accoucheur_sign") or None, "accoucheur_sign")
    _sign_block(page, MARGIN + 200, y, "护婴者", v.get("baby_nurse_sign") or None, "baby_nurse_sign")
    page.footer()
    return [page], ["分娩单", "破膜时间", "接生者"]


def _build_cc(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("CC", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("孕产次", v["gravida_para"], 75, "gravida_para"), ("预产期", v["edc"], 85, "edc"), ("破膜时间", v["rom_time"], 105, "rom_time"), ("胎位", v["fetal_position"], 45, "fetal_position")])
    y = _kv(page, y, [("规律宫缩时间", v["labor_onset_time"], 100, "labor_onset_time"), ("分娩时间", v["delivery_time"], 105, "delivery_time"), ("转产房时间", v["transfer_labor_room_time"], 105, "transfer_labor_room_time")])
    y = _kv(page, y, [("转手术室时间", v["to_or_time"], 105, "to_or_time"), ("膀胱评估", v["bladder_assessment"], 120, "bladder_assessment")])
    y += 6
    y = page.section(MARGIN, y, w, "查体记录")
    widths = [130, 130, 130, 133]
    page.header_cells(MARGIN, y, widths, 16, ["检查时间", "先露位置", "检查方式", "备注"], size=9)
    y += 16
    times = _list(v["exam_time"], 2)
    stations = _list(v["fetal_station"], 2)
    methods = _list(v["exam_method"], 2)
    for i in range(2):
        page.data_cells(MARGIN, y, widths, 17, [times[i], stations[i], methods[i], ""], ["exam_time", "fetal_station", "exam_method", None], group="exam", repeating=True)
        y += 17
    page.footer()
    return [page], ["产程单", "查体记录", "先露位置"]


def _build_cy(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("CY", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("预产期", v["edc"], 105, "edc"), ("破膜时间", v["rom_time"], 120, "rom_time")])
    y = _kv(page, y, [("催产素开始时间", v["oxytocin_start"], 120, "oxytocin_start"), ("催产素状态", v["oxytocin_status"], 90, "oxytocin_status"), ("停止时间", v["stop_time"], 120, "stop_time")])
    y += 6
    y = page.section(MARGIN, y, w, "排尿记录")
    page.header_cells(MARGIN, y, [240, 283], 16, ["排尿时间", "备注"], size=9)
    y += 16
    for value in _list(v["voiding_time"], 3)[:3]:
        page.data_cells(MARGIN, y, [240, 283], 17, [value, ""], ["voiding_time", None], group="voiding", repeating=True)
        y += 17
    page.footer()
    return [page], ["催产单", "催产素开始时间", "排尿记录"]


def _build_xse(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("XSE", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("分娩时间", v["delivery_time"], 130, "delivery_time"), ("新生儿体重(g)", v["birth_weight"], 85, "birth_weight"), ("胎位", v["fetal_position"], 60, "fetal_position")])
    y = _kv(page, y, [("孕周", v["gestational_weeks"], 75, "gestational_weeks"), ("Apgar 1分钟", v["apgar1"], 58, "apgar1"), ("Apgar 5分钟", v["apgar5"], 58, "apgar5"), ("Apgar 10分钟", v["apgar10"], 58, "apgar10")])
    y += 6
    y = page.section(MARGIN, y, w, "转科情况")
    y = _kv(page, y, [("转科时间", v["transfer_time"], 130, "transfer_time"), ("转科原因", v["transfer_reason"], 150, "transfer_reason")])
    y = _kv(page, y, [("转科医嘱", v["transfer_order"], 130, "transfer_order"), ("新生儿转科时间", v.get("newborn_transfer_time", ""), 130, "newborn_transfer_time")])
    y += 10
    _sign_block(page, MARGIN, y, "护婴者", v.get("baby_nurse_sign") or None, "baby_nurse_sign")
    page.footer()
    return [page], ["新生儿单", "Apgar", "护婴者"]


def _build_dc(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("DC", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("预产期", v["edc"], 95, "edc"), ("破膜时间", v["rom_time"], 110, "rom_time"), ("孕周", v["gestational_weeks"], 70, "gestational_weeks")])
    y = _kv(page, y, [("孕产次", v["gravida_para"], 75, "gravida_para"), ("转产房时间", v["transfer_labor_room_time"], 110, "transfer_labor_room_time"), ("入院胎心", v["fh_admission"], 60, "fh_admission")])
    y = _kv(page, y, [("膀胱评估", v["bladder_assessment"], 120, "bladder_assessment"), ("既往史", v["past_history"], 90, "past_history"), ("过敏史", v["allergy_history"], 70, "allergy_history")])
    y = _kv(page, y, [("孕产史", v["gpa"], 110, "gpa")])
    y += 6
    y = page.section(MARGIN, y, w, "胎心记录")
    page.header_cells(MARGIN, y, [220, 150, 153], 16, ["胎心时间", "胎心(次/分)", "备注"], size=9)
    y += 16
    times = _list(v["fh_time"], 4)
    for i, value in enumerate(times):
        if not value and i >= 4:
            continue
        page.data_cells(MARGIN, y, [220, 150, 153], 17, [value, "142", ""], ["fh_time", None, None], group="fh", repeating=True)
        y += 17
    page.footer()
    return [page], ["待产单", "胎心记录", "入院胎心"]


def _build_hc(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("HC", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("规律宫缩时间", v["labor_onset_time"], 115, "labor_onset_time"), ("分娩时间", v["delivery_time"], 115, "delivery_time")])
    y += 6
    y = page.section(MARGIN, y, w, "核查内容")
    y = _kv(page, y, [("表头段", v["hc_header"], 300, "hc_header")])
    y = _kv(page, y, [("临产段", v["hc_labor"], 300, "hc_labor")])
    y = _kv(page, y, [("接产段", v["hc_delivery"], 300, "hc_delivery")])
    y = _kv(page, y, [("产后2h段", v["hc_post2h"], 300, "hc_post2h")])
    y = _kv(page, y, [("特殊段", v["hc_special"], 300, "hc_special")])
    y += 8
    y = _kv(page, y, [("医师工号", v["doctor_no"], 85, "doctor_no"), ("医师姓名", v["doctor_name"], 85, "doctor_name")])
    y += 8
    _sign_block(page, MARGIN, y, "医师", v.get("doctor_sign") or None, "doctor_sign")
    _sign_block(page, MARGIN, y + 32, "操作者", v.get("operator_sign") or None, "operator_sign")
    _sign_block(page, MARGIN + 210, y + 32, "核对者", v.get("counter_sign") or None, "counter_sign")
    page.footer()
    return [page], ["核查单", "核查内容", "操作者"]


def _build_hl(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("HL", ident)
    w = page.width - 2 * MARGIN
    y = page.section(MARGIN, y, w, "一般护理记录")
    y += 6
    y = _kv(page, y, [("记录时间", v["record_time"], 160, "record_time")])
    # 护理记录正文：用较宽的自动折行单元格（区域提取按行拼回）
    page.cell(MARGIN, y, w, 36, str(v["nursing_note"]), size=BODY, align="left", wrap=True, field="nursing_note")
    y += 42
    y = _kv(page, y, [("入院疼痛", v["pain_admission"], 80, "pain_admission"), ("分娩疼痛", v["pain_delivery"], 80, "pain_delivery"), ("开全疼痛", v["pain_full"], 80, "pain_full"), ("产后2h疼痛", v["pain_post2h"], 80, "pain_post2h")])
    y = _kv(page, y, [("疼痛评分", v["pain_score"], 70, "pain_score"), ("止痛措施", v["pain_measure"], 100, "pain_measure"), ("复评时间", v["pain_time"], 130, "pain_time")])
    page.footer()
    return [page], ["护理单", "一般护理记录", "记录时间"]


def _build_tz(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("TZ", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("记录起始时间", v["record_start"], 125, "record_start"), ("记录结束时间", v["record_end"], 125, "record_end"), ("血氧饱和度", v["spo2"], 65, "spo2")])
    y += 6
    y = page.section(MARGIN, y, w, "生命体征记录")
    widths = [150, 150, 223]
    page.header_cells(MARGIN, y, widths, 16, ["时间", "血压(mmHg)", "备注"], size=9)
    y += 16
    bp_times = _list(v["bp_time"], 3)
    bp_values = _list(v["bp_value"], 3)
    vital_times = _list(v["vital_time"], 3)
    # 每一行放生命体征时间（vital_time）和血压时间/值（bp_time、bp_value）；为保持列稳定，把两列时间合并在一格不现实，
    # 这里用两张小表：上表血压，下表生命体征时间。
    for i in range(3):
        page.data_cells(MARGIN, y, widths, 17, [bp_times[i], bp_values[i], ""], ["bp_time", "bp_value", None], group="bp", repeating=True)
        y += 17
    y += 6
    y = page.section(MARGIN, y, w, "生命体征监测")
    page.header_cells(MARGIN, y, [150, 150, 223], 16, ["监测时间", "血氧饱和度", "备注"], size=9)
    y += 16
    for i in range(3):
        page.data_cells(MARGIN, y, widths, 17, [vital_times[i], str(v["spo2"]), ""], ["vital_time", None, None], group="vital", repeating=True)
        y += 17
    y += 8
    label_cell = page.cell(MARGIN, y, 90, 20, "心电显示", size=BODY, border=False, align="left", tag=False)
    page.check_cell(label_cell, bool(v["ecg_monitor_check"]), "ecg_monitor_check")
    # 同一勾选框同时登记为 bp_tid_ecg_check（R-TW-09 在体征单上核对 tid 血压时看这一项）
    page.check_cell(label_cell, bool(v["ecg_monitor_check"]), "bp_tid_ecg_check")
    page.footer()
    return [page], ["生命体征记录", "心电显示", "生命体征监测"]


def _build_xt(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("XT", ident)
    w = page.width - 2 * MARGIN
    y = page.section(MARGIN, y, w, "血糖监测记录")
    y = _kv(page, y, [("空腹血糖", v["glu_fasting"], 70, "glu_fasting"), ("早餐后2h", v["glu_post_breakfast"], 70, "glu_post_breakfast"), ("午餐后2h", v["glu_post_lunch"], 70, "glu_post_lunch")])
    y = _kv(page, y, [("晚餐后2h", v["glu_post_dinner"], 70, "glu_post_dinner"), ("睡前血糖", v["glu_bedtime"], 70, "glu_bedtime")])
    page.footer()
    return [page], ["血糖监测", "空腹血糖", "睡前血糖"]


def _build_bz(v: dict[str, Any], ident: dict[str, str]) -> tuple[list[Page], list[str]]:
    page, y = _begin("BZ", ident)
    w = page.width - 2 * MARGIN
    y = _kv(page, y, [("下病重时间", v["critical_start"], 110, "critical_start"), ("最后记录时间", v["last_record_time"], 110, "last_record_time"), ("产后转出时间", v["postpartum_transfer_time"], 110, "postpartum_transfer_time")])
    y += 6
    y = page.section(MARGIN, y, w, "即刻生命体征与首次评估")
    y = _kv(page, y, [("体温", v["vs_T"], 60, "vs_T"), ("脉搏", v["vs_P"], 60, "vs_P"), ("呼吸", v["vs_R"], 60, "vs_R"), ("血压", v["vs_Bp"], 90, "vs_Bp")])
    y = _kv(page, y, [("首次评估", v["first_assessment"], 320, "first_assessment")])
    y += 6
    y = page.section(MARGIN, y, w, "班次评估与出入量")
    page.header_cells(MARGIN, y, [170, 170, 183], 16, ["班次评估时间", "大便量/性状", "尿量/性状"], size=9)
    y += 16
    times = _list(v["shift_assessment_time"], 3)
    for i in range(min(3, len(times))):
        page.data_cells(
            MARGIN, y, [170, 170, 183], 17,
            [times[i], f"{v['stool_amount']} {v['stool_character']}".strip(), f"{v['urine_amount']} {v['urine_character']}".strip()],
            ["shift_assessment_time", None, None], group="shift", repeating=True,
        )
        y += 17
    y = _kv(page, y + 2, [("大便量", v["stool_amount"], 70, "stool_amount"), ("大便性状", v["stool_character"], 90, "stool_character"), ("尿量", v["urine_amount"], 80, "urine_amount"), ("尿液性状", v["urine_character"], 110, "urine_character")])
    page.footer()
    return [page], ["病重单", "班次评估", "首次评估"]


_BUILDERS = {
    "TW": _build_tw, "YZ": _build_yz, "FM": _build_fm, "CC": _build_cc, "CY": _build_cy, "XSE": _build_xse,
    "DC": _build_dc, "HC": _build_hc, "HL": _build_hl, "TZ": _build_tz, "XT": _build_xt, "BZ": _build_bz,
}


# ---------------------------------------------------------------------- 模板推导
def _field_data_type(code: str) -> str:
    if code in DATETIME_FIELDS:
        return "datetime"
    if code in NUMBER_FIELDS:
        return "number"
    return "text"


def template_from_pages(code: str, pages: list[Page], *, hints: list[str], version: str = "v1") -> DocTemplate:
    """由页面上的 Tag 自动推导模板：文字区域、重复列、勾选/签名锚点、曲线刻度。"""
    order: list[str] = []
    tags_by_field: dict[str, list[tuple[int, Any]]] = {}
    for page in pages:
        for tag in page.tags:
            if tag.field not in tags_by_field:
                order.append(tag.field)
                tags_by_field[tag.field] = []
            tags_by_field[tag.field].append((page.index, tag))
    fields: list[TemplateField] = []
    for order_no, code_field in enumerate(order):
        entries = tags_by_field[code_field]
        page_index, tag = entries[0]
        label = LABELS.get(code_field, code_field)
        if tag.kind == "text":
            if tag.repeating or len(entries) > 1:
                bbox = bbox_union([t.bbox for _, t in entries])
                field = TemplateField(
                    field_code=code_field, name=label, data_type=_field_data_type(code_field), page_index=page_index, bbox=bbox,
                    extractors=[Extractor(kind="region", bbox=bbox, occurrence=-1)], repeating=True, group=tag.group or code_field,
                    min_rows=len(entries), sort_order=order_no,
                )
            else:
                field = TemplateField(
                    field_code=code_field, name=label, data_type=_field_data_type(code_field), page_index=page_index, bbox=tag.bbox,
                    extractors=[Extractor(kind="region", bbox=tag.bbox)], sort_order=order_no,
                )
        elif tag.kind in ("checkbox", "signature"):
            repeating = bool(tag.repeating or len(entries) > 1)
            if tag.anchor and tag.offset:
                extractor = Extractor(kind=tag.kind, anchor=tag.anchor, offset=tag.offset, occurrence=-1 if repeating else 0)
            else:
                extractor = Extractor(kind=tag.kind, bbox=tag.bbox)
            field = TemplateField(
                field_code=code_field, name=label, data_type="bool", region_type=tag.kind, page_index=page_index, bbox=tag.bbox,
                extractors=[extractor], repeating=repeating, group=tag.group or "", sort_order=order_no,
            )
        elif tag.kind == "curve":
            field = TemplateField(
                field_code=code_field, name=label, data_type="number", region_type="curve", page_index=page_index, bbox=tag.bbox,
                extractors=[Extractor(kind="curve_points", bbox=tag.bbox, options=dict(tag.options or {}))],
                repeating=True, group=tag.group or code_field, sort_order=order_no,
            )
        else:  # pragma: no cover - 未知类型不生成字段
            continue
        fields.append(field)
    match = MatchHints(required_texts=list(hints), title_text=hints[0] if hints else None, min_match_ratio=0.7)
    return DocTemplate(
        doc_type_code=code, name=f"{DOC_NAMES.get(code, code)}（模拟样本模板）", version=version, status="enabled",
        page_count_hint=len(pages), note="开发自造模拟样本配套模板；真实 HIS 导出 PDF 到位后替换或另建模板",
        sample_page_size=[pages[0].width, pages[0].height], match=match, fields=fields,
        preset_key=None, preset_version=1,
    )


def build_document(code: str, values: dict[str, Any] | None = None, *, identity: dict[str, str] | None = None, version: str = "v1") -> BuiltDoc:
    """生成一份模拟文书（页面 + 模板）。values 覆盖标准取值即可注入缺陷。"""
    code = code.upper()
    if code not in _BUILDERS:
        raise KeyError(f"未知文书类型：{code}")
    register_font()  # 排版时要用字体宽度量文字
    ident = _ident(identity)
    vals = _vals(code, values)
    pages, hints = _BUILDERS[code](vals, ident)
    template = template_from_pages(code, pages, hints=hints, version=version)
    return BuiltDoc(code=code, name=DOC_NAMES[code], identity=ident, values=vals, pages=pages, template=template)


# ---------------------------------------------------------------------- 渲染与样例外发
def render_pdf(pages: list[Page], path: str | Path, *, title: str = "") -> Path:
    """把页面回放成文本层有效的 PDF（reportlab + simhei）。"""
    from reportlab.pdfgen import canvas as rl_canvas

    register_font()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    first = pages[0]
    c = rl_canvas.Canvas(str(path), pagesize=(first.width, first.height))
    if title:
        c.setTitle(title)
    c.setAuthor("ChartProof 模拟样本生成器")
    for page in pages:
        if (page.width, page.height) != (first.width, first.height):
            c.setPageSize((page.width, page.height))
        page.render(c)
        c.showPage()
    c.save()
    return path


def render_image_pdf(pdf_path: str | Path, out_pdf: str | Path) -> Path:
    """把文本层 PDF 栅格化成图片型 PDF（无文本层，验证 OCR 路径）。"""
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(pdf_path))
    images = []
    for page in document:
        bitmap = page.render(scale=2.0)
        images.append(bitmap.to_pil().convert("RGB"))
    document.close()
    out_pdf = Path(out_pdf)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if not images:
        raise ValueError("PDF 没有页面")
    images[0].save(out_pdf, save_all=True, append_images=images[1:], resolution=150.0)
    return out_pdf


def render_photo(pdf_path: str | Path, out_dir: str | Path, *, name: str = "photo", fmt: str = "png") -> list[Path]:
    """把每页渲染成照片（默认 PNG），用于照片导入、图片型 PDF 与 OCR 冒烟测试。"""
    import pypdfium2 as pdfium

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    document = pdfium.PdfDocument(str(pdf_path))
    paths: list[Path] = []
    for i, page in enumerate(document, start=1):
        image = page.render(scale=2.2).to_pil().convert("RGB")
        target = out_dir / (f"{name}_{i}.{fmt}" if fmt != "jpg" else f"{name}_{i}.jpg")
        image.save(target, format="JPEG" if fmt in ("jpg", "jpeg") else None, quality=90)
        paths.append(target)
    document.close()
    return paths


# 缺陷病例（顺产）相对标准值的覆盖：每个覆盖都对应已知应命中的规则
DEFECT_OVERRIDES: dict[str, dict[str, Any]] = {
    "TW": {"adm_T": "", "weight_delivery": "", "stool_amount": ["少量", ""]},
    "FM": {"drug_route": "肠线", "rom_time": "2026-11-28 07:10"},
    "XSE": {"apgar5": ""},
    "DC": {"fh_time": ["2026-11-28 08:00", "2026-11-28 14:00", "2026-11-28 16:00"]},
}
DEFECT_EXPECTED_ISSUES = ["R-TW-01", "R-TW-02", "R-TW-06", "R-FM-01", "R-XSE-01", "R-DC-01", "R-X-01"]

STANDARD_PROFILE = {"delivery_mode": "顺产", "analgesia": False, "critical": False, "surgery": False, "newborn_transfer": False, "discharged": False, "fetus_count": 1}
DEFECT_PROFILE = dict(STANDARD_PROFILE)


def write_preset_templates(directory: str | Path) -> list[Path]:
    """生成全部 12 类模拟文书模板到指定目录（每个类型一个 JSON 文件）。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for code in DOC_CODES:
        doc = build_document(code)
        path = directory / f"{code}.json"
        write_json_atomic(path, {"format": "chartproof-template", "template": doc.template.model_dump(mode="json")})
        written.append(path)
    return written


def generate_samples(
    out_dir: str | Path, *, with_defects: bool = True, write_templates: bool = True, defects_only: bool = False
) -> dict[str, Any]:
    """生成整套模拟样本：标准病例、缺陷病例（含答案卡）、图片型 PDF 与照片、配套模板 JSON。

    defects_only=True 时只生成缺陷病例（供“载入演示病例”快速体验）。
    返回 {dir, standard, defects, files, templates, answer_cards}。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    case_code = "SIM-P20261128-0001"
    result: dict[str, Any] = {"dir": str(out), "files": [], "standard": {}, "defects": {}, "images": [], "templates": []}
    # 标准病例：12 类文书齐全
    if not defects_only:
        std_dir = out / "standard"
        standard_files = []
        cards = []
        for code in DOC_CODES:
            doc = build_document(code)
            file_name = f"{case_code}_测试患者甲_{doc.name}.pdf"
            path = render_pdf(doc.pages, std_dir / file_name, title=doc.name)
            result["files"].append(str(path))
            standard_files.append(file_name)
            cards.append({"file": file_name, "doc_type": code, "doc_type_name": doc.name, "template_version": doc.template.version, "pages": len(doc.pages), "expected_issues": []})
        result["standard"] = {"dir": str(std_dir), "case_code": case_code, "identity": dict(DEFAULT_IDENTITY), "profile": dict(STANDARD_PROFILE), "documents": standard_files}
        write_json_atomic(std_dir / "answer_card.json", {"case_code": case_code, "identity": DEFAULT_IDENTITY, "profile": STANDARD_PROFILE, "documents": cards, "expected_issues": [], "note": "标准病例（开发自造模拟样本）：所有文书齐全、字段完整，预期不命中已配置的 L1 规则"})
    # 缺陷病例：顺产，12 类文书齐全，但植入已知缺陷
    if with_defects:
        def_dir = out / "defects"
        defect_card = []
        for code in DOC_CODES:
            override = DEFECT_OVERRIDES.get(code, {})
            doc = build_document(code, override)
            file_name = f"{case_code}-D_{doc.name}.pdf"
            path = render_pdf(doc.pages, def_dir / file_name, title=f"{doc.name}（缺陷样本）")
            result["files"].append(str(path))
            card = {"file": file_name, "doc_type": code, "doc_type_name": doc.name, "injected": override, "defects": doc.defects, "expected_issues": [r for r in DEFECT_EXPECTED_ISSUES if _expected_for(code, r)]}
            defect_card.append(card)
        result["defects"] = {"dir": str(def_dir), "case_code": f"{case_code}-D", "identity": dict(DEFAULT_IDENTITY), "profile": dict(DEFECT_PROFILE), "documents": [c["file"] for c in defect_card], "expected_issues": list(DEFECT_EXPECTED_ISSUES)}
        write_json_atomic(def_dir / "answer_card.json", {"case_code": f"{case_code}-D", "identity": DEFAULT_IDENTITY, "profile": DEFECT_PROFILE, "documents": defect_card, "expected_issues": list(DEFECT_EXPECTED_ISSUES), "note": "缺陷病例：注入已知错误（入院体温漏填、大便只填一项、分娩日体重漏填、卡孕栓途径写成肠线、Apgar 5分钟漏填、胎心间隔超过4小时、破膜时间与产程单等不一致），用于端到端回归"})
    # 图片型 PDF 与照片（验证 OCR 路径与照片页序）
    if not defects_only:
        tw_pdf = out / "standard" / f"{case_code}_测试患者甲_体温单.pdf"
        if tw_pdf.exists():
            img_pdf = render_image_pdf(tw_pdf, out / "ocr" / "体温单_图片型.pdf")
            result["images"].append(str(img_pdf))
            photos = render_photo(tw_pdf, out / "photos", name="体温单")
            result["images"].extend(str(p) for p in photos)
    if write_templates:
        result["templates"] = [str(p) for p in write_preset_templates(out / "templates")]
    write_json_atomic(out / "manifest.json", {"format": "chartproof-sim-samples", "generated_at": now_iso(), "dir": str(out), "standard": result["standard"], "defects": result["defects"], "images": result["images"], "templates": result["templates"]})
    return result


def _expected_for(code: str, rule_no: str) -> bool:
    """粗分每条预期命中属于哪份文书（仅供答案卡分组；最终以端到端实测为准）。"""
    mapping = {
        "R-TW-01": {"TW"}, "R-TW-02": {"TW"}, "R-TW-06": {"TW"}, "R-FM-01": {"FM"},
        "R-XSE-01": {"XSE"}, "R-DC-01": {"DC"}, "R-X-01": {"DC", "FM", "CC", "CY"},
    }
    return code in mapping.get(rule_no, set())


__all__ = [
    "DATETIME_FIELDS",
    "DEFECT_EXPECTED_ISSUES",
    "DEFECT_OVERRIDES",
    "DEFAULT_IDENTITY",
    "DOC_CODES",
    "DOC_NAMES",
    "BuiltDoc",
    "STANDARD_VALUES",
    "build_document",
    "generate_samples",
    "render_image_pdf",
    "render_pdf",
    "render_photo",
    "template_from_pages",
    "write_preset_templates",
]

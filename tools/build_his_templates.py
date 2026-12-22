"""按业务方提供的真实 HIS 导出 PDF 校准预置模板（v2）。

覆盖 10 类已有 HIS 样本的文书：TW、FM、CC、CY、XSE、DC、HC、TZ、XT、BZ。
旧的自造模拟样本配套模板（v1）保留为“已停用”，供历史文书与模拟样本回归使用；
没有真实样本的 YZ（医嘱单）、HL（护理单）仍使用 v1 预置模板。

脚本只写入版式标签、坐标与提取规则，不包含任何患者信息。
用法（项目根目录）：.venv/Scripts/python tools/build_his_templates.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartproof.core.templates.model import DocTemplate, Extractor, MatchHints, TemplateField  # noqa: E402

OUT_DIR = SRC / "chartproof" / "presets" / "templates"
HIS_CODES = ("TW", "FM", "CC", "CY", "XSE", "DC", "HC", "TZ", "XT", "BZ")
NOTE = "按业务方提供的真实 HIS 导出 PDF 校准的版式模板（2026-12-22）；不含患者信息"


def anchor_field(
    field_code: str,
    name: str,
    anchor: str,
    regex: str | None = None,
    *,
    data_type: str = "text",
    page: int | str = "*",
    occurrence: int = 0,
    repeating: bool = False,
    group: str = "",
    semantic_role: str | None = None,
    direction: str = "right",
    max_distance: float = 0.12,
    unit: str | None = None,
    enum_options: list[str] | None = None,
    fallbacks: list[tuple[str, str]] | None = None,
) -> TemplateField:
    extractors = [
        Extractor(
            kind="anchor",
            anchor=anchor,
            direction=direction,
            max_distance=max_distance,
            regex=regex,
            value_group=1 if regex else 0,
            occurrence=occurrence,
            page_index=page,
        )
    ]
    for extra_anchor, extra_regex in fallbacks or []:
        extractors.append(
            Extractor(
                kind="anchor",
                anchor=extra_anchor,
                direction=direction,
                max_distance=max_distance,
                regex=extra_regex,
                value_group=1 if extra_regex else 0,
                occurrence=occurrence,
                page_index=page,
            )
        )
    return TemplateField(
        field_code=field_code,
        name=name,
        data_type=data_type,  # type: ignore[arg-type]
        unit=unit,
        page_index=page,  # type: ignore[arg-type]
        extractors=extractors,
        semantic_role=semantic_role,
        options=enum_options or [],
        repeating=repeating,
        group=group,
    )


def region_field(
    field_code: str,
    name: str,
    bbox: list[float],
    *,
    data_type: str = "text",
    region_type: str = "text",
    kind: str = "region",
    page: int | str = 1,
    occurrence: int = 0,
    repeating: bool = False,
    group: str = "",
    regex: str | None = None,
    semantic_role: str | None = None,
    unit: str | None = None,
    ex_options: dict[str, Any] | None = None,
    value_range: list[float] | None = None,
    enum_options: list[str] | None = None,
) -> TemplateField:
    extractor = Extractor(
        kind=kind,  # type: ignore[arg-type]
        bbox=bbox,
        page_index=page,  # type: ignore[arg-type]
        regex=regex,
        value_group=1 if regex else 0,
        occurrence=occurrence,
        options=ex_options or {},
    )
    return TemplateField(
        field_code=field_code,
        name=name,
        data_type=data_type,  # type: ignore[arg-type]
        region_type=region_type,  # type: ignore[arg-type]
        unit=unit,
        page_index=page,  # type: ignore[arg-type]
        bbox=bbox,
        extractors=[extractor],
        semantic_role=semantic_role,
        repeating=repeating,
        group=group,
        options=enum_options or [],
        value_range=value_range,
    )


# ---- 各文书通用表头字段 ----
def f_name() -> TemplateField:
    return anchor_field("patient_name", "姓名", "姓名", r"([\u4e00-\u9fa5·]{2,12})", semantic_role="patient_name")


def f_sex() -> TemplateField:
    return anchor_field("sex", "性别", "性别", r"([男女])", semantic_role="sex")


def f_age() -> TemplateField:
    return anchor_field("age", "年龄", "年龄", r"(\d(?:\s*\d){0,2})\s*岁", data_type="number", semantic_role="age")


def f_inpatient_no() -> TemplateField:
    return anchor_field("inpatient_no", "住院号", "病案号", r"([A-Za-z0-9_\-]{4,20})", semantic_role="inpatient_no")


def f_bed_no() -> TemplateField:
    return anchor_field("bed_no", "床号", "床号", r"([A-Za-z0-9\u4e00-\u9fa5]{1,8})", semantic_role="bed_no")


def fmt_time_range() -> str:
    return r"(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2})"


def build_fm() -> DocTemplate:
    return DocTemplate(
        doc_type_code="FM",
        name="分娩记录（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=1,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["宫缩规律时间", "破膜时间", "胎儿娩出时间", "产后观察记录"], min_match_ratio=0.7),
        fields=[
            f_name(), f_age(), f_inpatient_no(),
            anchor_field("department", "科室", "科室", r"([^\s]+)", semantic_role="department"),
            anchor_field("labor_onset_time", "规律宫缩时间", "宫缩规律时间", fmt_time_range(), data_type="datetime", semantic_role="labor_onset_time"),
            anchor_field("rom_time", "破膜时间", "破膜时间", fmt_time_range(), data_type="datetime", semantic_role="rom_time"),
            anchor_field("delivery_time", "分娩时间", "胎儿娩出时间", fmt_time_range(), data_type="datetime", semantic_role="delivery_time"),
            anchor_field("delivery_mode", "分娩方式", "胎儿娩出产式", r"([^\s]+)", semantic_role="delivery_mode"),
            anchor_field("fetal_position", "胎位", "胎方位", r"([A-Za-z]+)", semantic_role="fetal_position"),
            anchor_field("gestational_weeks", "孕周", "诊断", r"((?:\d{1,2}\s*\+\s*\d|\d{1,2}))\s*周", semantic_role="gestational_weeks"),
            anchor_field("birth_weight", "出生体重", "体重", r"(\d(?:\s*\d){2,4})", data_type="number", unit="g", semantic_role="birth_weight"),
            anchor_field("operation_names", "手术/操作名称", "手术名称", r"(\S+)"),
            anchor_field("drug_name", "药名", "产后用药", r"([\u4e00-\u9fa5]+(?:注射液|栓|片|胶囊)?)"),
            anchor_field("drug_route", "给药途径", "产后用药", r"[(\（]([^)）]+)[)\）]"),
            region_field(
                "accoucheur_sign", "接生者签名", [0.135, 0.538, 0.285, 0.578],
                data_type="bool", region_type="signature", kind="signature", page=1,
            ),
            anchor_field("bladder_assessment_post2h", "产后2小时膀胱评估", "膀胱", r"([^\s，。]+)"),
        ],
    )


def build_cc() -> DocTemplate:
    return DocTemplate(
        doc_type_code="CC",
        name="产程记录（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["姓名", "预产期", "先露", "胎心", "检查者"], min_match_ratio=0.7),
        fields=[
            f_name(), f_age(), f_inpatient_no(),
            anchor_field("gravida_para", "孕产次", "胎次", r"(\d+)"),
            anchor_field("edc", "预产期", "预产期", r"(\d{4}年\d{1,2}月\d{1,2}日)", data_type="date", semantic_role="edc"),
            region_field("fetal_station", "先露位置", [0.446, 0.16, 0.485, 0.88], page="*", occurrence=0, regex=r"^(\S+)"),
            region_field("exam_method", "检查方式", [0.635, 0.16, 0.676, 0.88], page="*", occurrence=0, regex=r"^(\S+)"),
            anchor_field("bladder_assessment", "膀胱/小便评估", "小便", r"(.+)", page="*", fallbacks=[("膀胱", r"(.+)")]),
            region_field("fh_value", "胎心率", [0.232, 0.16, 0.275, 0.88], data_type="number", page="*", occurrence=-1, repeating=True),
        ],
    )


def build_cy() -> DocTemplate:
    return DocTemplate(
        doc_type_code="CY",
        name="催产引产记录（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[841.89, 595.28],
        match=MatchHints(required_texts=["用药后", "剂量", "滴数", "胎心", "检查者"], min_match_ratio=0.7),
        fields=[
            f_name(), f_age(), f_inpatient_no(),
            anchor_field("gravida_para", "孕产次", "胎次", r"(\d+)"),
            anchor_field("edc", "预产期", "预产期", r"(\d{4}-\d{1,2}-\d{1,2})", data_type="date", semantic_role="edc"),
            region_field(
                "oxytocin_start", "催产开始时间", [0.03, 0.20, 0.145, 0.90],
                data_type="datetime", page="*", occurrence=0,
                regex=r"^(\d{4}-\d{1,2}-\d{1,2}\s*\d{1,2}:\d{2})",
            ),
            region_field(
                "stop_time", "停止时间", [0.03, 0.20, 0.145, 0.90],
                data_type="datetime", page="*", occurrence=-1, repeating=True, group="oxytocin_rows",
            ),
            anchor_field(
                "oxytocin_status", "滴注状态", "停滴", r"(停滴)", page="*", occurrence=-1, repeating=True, group="oxytocin_rows",
            ),
            anchor_field("bladder_assessment", "膀胱/小便评估", "小便", r"(.+)", page="*", fallbacks=[("膀胱", r"(.+)")]),
            region_field(
                "oxytocin_dose", "缩宫素剂量", [0.145, 0.20, 0.185, 0.90],
                data_type="number", page="*", occurrence=-1, repeating=True, regex=r"^(\d+(?:\.\d+)?)",
            ),
            region_field(
                "oxytocin_drops", "滴数", [0.198, 0.20, 0.225, 0.90],
                data_type="number", page="*", occurrence=-1, repeating=True, regex=r"^(\d+(?:\.\d+)?)",
            ),
            region_field("fh_value", "胎心率", [0.385, 0.20, 0.44, 0.90], data_type="number", page="*", occurrence=-1, repeating=True),
        ],
    )


def build_xse() -> DocTemplate:
    return DocTemplate(
        doc_type_code="XSE",
        name="出生记录（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=1,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["出生时间", "分娩方式", "妊娠周数", "出生状况", "阿氏积分共计"], min_match_ratio=0.7),
        fields=[
            f_name(), f_inpatient_no(),
            anchor_field("birth_time", "出生时间", "出生时间", None, data_type="datetime", semantic_role="birth_time"),
            anchor_field("delivery_mode", "分娩方式", "分娩方式", r"([\u4e00-\u9fa5](?:\s*[\u4e00-\u9fa5])*)", semantic_role="delivery_mode"),
            region_field(
                "fetal_position", "胎位", [0.49, 0.12, 0.525, 0.14],
                data_type="enum", enum_options=["LOA", "ROA", "LOT", "ROT", "LOP", "ROP"], semantic_role="fetal_position",
            ),
            f_sex(),
            anchor_field("gravida_para", "孕产次", "孕/产", r"(\d+\s*/\s*\d+)"),
            anchor_field("gestational_weeks", "孕周", "妊娠周数", r"(\d(?:\s*\d)?(?:\s*\+\s*\d)?)", semantic_role="gestational_weeks"),
            anchor_field("birth_weight", "出生体重", "体重", r"(\d(?:\s*\d){2,4})", data_type="number", unit="g", semantic_role="birth_weight", occurrence=1),
            region_field("apgar1", "Apgar 1分钟评分", [0.46, 0.695, 0.492, 0.716], data_type="number", page=1),
            region_field("apgar5", "Apgar 5分钟评分", [0.563, 0.695, 0.593, 0.716], data_type="number", page=1),
            region_field("apgar10", "Apgar 10分钟评分", [0.698, 0.695, 0.745, 0.716], data_type="number", page=1),
            anchor_field("transfer_reason", "转科原因", "转新生儿科", r"(.+)"),
        ],
    )


def build_dc() -> DocTemplate:
    return DocTemplate(
        doc_type_code="DC",
        name="待产记录（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["入院日期", "生育史", "胎心", "宫缩", "备注", "签名"], min_match_ratio=0.7),
        fields=[
            f_name(), f_age(), f_bed_no(), f_inpatient_no(),
            anchor_field("admission_datetime", "入院时间", "入院日期", None, data_type="datetime", semantic_role="admission_datetime"),
            anchor_field("admission_date", "入院日期", "入院日期", None, data_type="date", semantic_role="admission_date"),
            anchor_field("diagnosis", "诊断", "诊断", r"(.+)", semantic_role="diagnosis"),
            anchor_field("gestational_weeks", "孕周", "诊断", r"孕\s*(\d{1,2}(?:\s*\+\s*\d{1,2})?)", semantic_role="gestational_weeks"),
            anchor_field("gpa", "孕产史（GPAL）", "生育史", r"(G\s*\d+\s*P\s*\d+\s*A\s*\d+\s*L\s*\d+)", semantic_role="gpa"),
            anchor_field("past_history", "既往史", "既往史", r"(.+)", semantic_role="past_history"),
            region_field("allergy_history", "过敏史", [0.299, 0.218, 0.332, 0.239], page=1, semantic_role="allergy_history"),
            region_field("fh_admission", "入院胎心", [0.348, 0.275, 0.388, 0.94], data_type="number", page="*", occurrence=0, regex=r"^(\d{1,3})"),
            region_field("fh_value", "胎心率", [0.348, 0.275, 0.388, 0.94], data_type="number", page="*", occurrence=-1, repeating=True),
            region_field(
                "fh_time", "胎心记录时间", [0.052, 0.275, 0.14, 0.94],
                data_type="datetime", page="*", occurrence=-1, repeating=True,
                ex_options={
                    "merge_bboxes": [[0.162, 0.275, 0.212, 0.94]],
                    "merge_sep": " ",
                    "require_bboxes": [[0.348, 0.275, 0.388, 0.94]],
                },
            ),
        ],
    )


def build_hc() -> DocTemplate:
    return DocTemplate(
        doc_type_code="HC",
        name="安全核查（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=1,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["确定临产", "准备接产", "分娩后2小时", "核查时间"], min_match_ratio=0.7),
        fields=[
            region_field("hc_header", "核查单表头", [0.15, 0.072, 0.86, 0.112], page=1),
            region_field("hc_labor", "临产段", [0.065, 0.112, 0.33, 0.72], page=1),
            region_field("hc_delivery", "接产段", [0.33, 0.112, 0.61, 0.72], page=1),
            region_field("hc_post2h", "产后2小时段", [0.61, 0.112, 0.88, 0.72], page=1),
            region_field("hc_special", "特殊情况段", [0.065, 0.265, 0.33, 0.33], page=1),
        ],
    )


def build_tz() -> DocTemplate:
    return DocTemplate(
        doc_type_code="TZ",
        name="生命体征观察单（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[515.9, 728.5],
        match=MatchHints(required_texts=["生命体征", "瞳孔变化", "体温", "脉搏", "血压", "血氧"], min_match_ratio=0.7),
        fields=[
            f_name(),
            anchor_field("department", "科别", "科别", r"([^\s]+)", semantic_role="department"),
            f_bed_no(), f_inpatient_no(),
            region_field("temperature", "体温", [0.180, 0.258, 0.227, 0.945], data_type="number", page="*", occurrence=-1, repeating=True),
            region_field("pulse", "脉搏", [0.247, 0.258, 0.285, 0.945], data_type="number", page="*", occurrence=-1, repeating=True),
            region_field("resp_rate", "呼吸", [0.313, 0.258, 0.343, 0.945], data_type="number", page="*", occurrence=-1, repeating=True),
            region_field("blood_pressure", "血压", [0.371, 0.258, 0.437, 0.945], page="*", occurrence=-1, repeating=True),
            region_field("spo2", "血氧饱和度", [0.527, 0.258, 0.558, 0.945], data_type="number", page="*", occurrence=-1, repeating=True),
        ],
    )


def build_xt() -> DocTemplate:
    return DocTemplate(
        doc_type_code="XT",
        name="血糖记录单（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=1,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["姓名", "病案号", "单位", "科室"], min_match_ratio=0.7),
        fields=[
            f_name(), f_inpatient_no(), f_sex(), f_age(), f_bed_no(),
            anchor_field("department", "科室", "科室", r"([^\s]+)", semantic_role="department", fallbacks=[("病区", r"([^\s]+)")]),
            region_field("glu_date", "日期", [0.075, 0.168, 0.17, 0.88], data_type="date", page=1, occurrence=-1, repeating=True, group="glucose_rows"),
            region_field(
                "glucose_time", "血糖测量时间", [0.075, 0.168, 0.17, 0.88],
                data_type="datetime", page=1, occurrence=-1, repeating=True, group="glucose_rows",
                ex_options={"merge_bboxes": [[0.215, 0.168, 0.30, 0.88]], "merge_sep": " "},
            ),
            anchor_field("glu_fasting", "空腹血糖", "空腹", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
            anchor_field("glu_post_breakfast", "早餐后2小时血糖", "早餐后2小时", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
            anchor_field("glu_post_lunch", "午餐后2小时血糖", "午餐后2小时", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
            anchor_field("glu_post_dinner", "晚餐后2小时血糖", "晚餐后2小时", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
            anchor_field("glu_bedtime", "睡前血糖", "睡前", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
            anchor_field("glu_random", "随机血糖", "随机", r"(\d+(?:\.\d+)?)", data_type="number", max_distance=0.2),
        ],
    )


def build_bz() -> DocTemplate:
    return DocTemplate(
        doc_type_code="BZ",
        name="病重（病危）护理记录单（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[841.89, 595.28],
        match=MatchHints(required_texts=["姓名", "病案号", "入量（ml）", "出量（ml）", "病情变化及护理记录"], min_match_ratio=0.7),
        fields=[
            f_name(), f_inpatient_no(), f_age(), f_sex(), f_bed_no(),
            anchor_field("department", "科室", "科室", r"([^\s]+)", semantic_role="department"),
            region_field("vs_T", "体温", [0.483, 0.205, 0.512, 0.228], data_type="number", page=1),
            region_field("vs_P", "脉搏", [0.519, 0.205, 0.543, 0.228], data_type="number", page=1),
            region_field("vs_R", "呼吸", [0.589, 0.205, 0.655, 0.228], data_type="number", page=1, regex=r"^(\d{1,2}?)(?=\d{2,3}/\d{2,3})"),
            region_field("vs_Bp", "血压", [0.589, 0.205, 0.655, 0.228], page=1, regex=r"(\d{2,3}/\d{2,3})$"),
            region_field("first_assessment", "首次评估", [0.715, 0.205, 0.925, 0.228], page=1),
        ],
    )


def build_tw() -> DocTemplate:
    y_values = [42.0, 41.0, 40.0, 39.0, 38.0, 37.0, 36.0, 35.0, 34.0]
    curve_bbox = [0.19, 0.13, 0.91, 0.50]
    # 体温单网格刻度线的页面归一化 y（由真实 HIS 体温单样本量取），换算成曲线区域内的相对位置
    page_ticks = [0.1218, 0.1768, 0.2317, 0.2867, 0.3416, 0.3965, 0.4515, 0.5064, 0.5611]
    y_pixels = [round((v - curve_bbox[1]) / (curve_bbox[3] - curve_bbox[1]), 4) for v in page_ticks]
    return DocTemplate(
        doc_type_code="TW",
        name="体温单（HIS 真实版式）",
        version="v2",
        status="enabled",
        layout="single",
        page_count_hint=None,
        note=NOTE,
        sample_page_size=[595.28, 841.89],
        match=MatchHints(required_texts=["姓名", "入院日期", "体温", "脉搏", "体重", "血压"], min_match_ratio=0.7),
        fields=[
            f_name(), f_sex(), f_age(),
            anchor_field("department", "科室", "病房", r"([\u4e00-\u9fa5]{2,6})", semantic_role="department"),
            f_bed_no(), f_inpatient_no(),
            anchor_field("admission_date", "入院日期", "入院日期", r"(\d{4}-\d{1,2}-\d{1,2})", data_type="date", semantic_role="admission_date"),
            anchor_field("weight_admission", "体重", "体重(Kg)", None, data_type="text"),
            region_field(
                "blood_pressure", "血压", [0.20, 0.790, 0.60, 0.815],
                page=1, occurrence=-1, repeating=True, regex=r"^(\d{2,3}/\d{2,3})",
            ),
            region_field("stool_count", "大便次数", [0.22, 0.594, 0.52, 0.615], page=1, occurrence=-1, repeating=True),
            region_field("resp_rate", "呼吸", [0.22, 0.583, 0.58, 0.596], data_type="number", page=1, occurrence=-1, repeating=True),
            region_field(
                "temp_curve", "体温曲线", curve_bbox,
                data_type="number", region_type="curve", kind="curve_points", page=1,
                occurrence=-1, repeating=True, value_range=[34.0, 42.0],
                ex_options={"y_values": y_values, "y_pixels": y_pixels, "color": "red", "join_lines": True},
            ),
        ],
    )


BUILDERS = {
    "FM": build_fm,
    "CC": build_cc,
    "CY": build_cy,
    "XSE": build_xse,
    "DC": build_dc,
    "HC": build_hc,
    "TZ": build_tz,
    "XT": build_xt,
    "BZ": build_bz,
    "TW": build_tw,
}


def main() -> int:
    written: list[Path] = []
    for code in HIS_CODES:
        template = BUILDERS[code]()
        data = {"format": "chartproof-template", "template": template.model_dump(mode="json")}
        path = OUT_DIR / f"{code}_his.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(path)
        print(f"写入 {path.name}：{len(template.fields)} 个字段")
    # 旧的自造模拟样本模板保留为已停用；没有真实样本的 YZ、HL 仍启用 v1
    for code in HIS_CODES:
        path = OUT_DIR / f"{code}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("template", {}).get("version") == "v1":
            data["template"]["status"] = "retired"
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"旧模拟模板 {path.name} 标记为已停用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

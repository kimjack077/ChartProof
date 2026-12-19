"""文书模板：模型校验、按模板提取字段（区域/锚点/表格/勾选/签名）、行对齐、版式匹配、表头身份识别、文书类型建议。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from chartproof.core.templates import (
    DocTemplate,
    Extractor,
    Line,
    TemplateExtractor,
    TemplateField,
    TemplateMatch,
    adapt,
    identity_mismatch,
    recognize_identity,
    suggest_doc_type,
)


def line(text: str, x1: float, y1: float, x2: float | None = None, y2: float | None = None, page: int = 1, conf: float | None = 0.95, source: str = "ocr") -> Line:
    """造一行文字：不给右下角时按每字 0.012 宽、行高 0.018 估算。"""
    width = x2 if x2 is not None else x1 + 0.012 * max(1, len(text))
    height = y2 if y2 is not None else y1 + 0.018
    return Line(text, [x1, y1, width, height], page, conf, source)


def field(code: str, **kw) -> TemplateField:
    return TemplateField(field_code=code, **kw)


# ------------------------------------------------------------------ 模型
def test_template_model_defaults_and_validation():
    tpl = DocTemplate(doc_type_code="tw", name="体温单模板", fields=[field("adm_T", name="入院体温", bbox=[0.1, 0.1, 0.2, 0.12], data_type="number")])
    assert tpl.doc_type_code == "TW"
    assert tpl.fields[0].extractors[0].kind == "region" and tpl.fields[0].extractors[0].bbox == [0.1, 0.1, 0.2, 0.12]
    with pytest.raises(ValidationError, match="重复"):
        DocTemplate(doc_type_code="TW", name="x", fields=[field("a"), field("a")])
    with pytest.raises(ValidationError, match="锚点"):
        field("a", extractors=[Extractor(kind="anchor")])
    with pytest.raises(ValidationError, match="表头文字"):
        field("a", extractors=[Extractor(kind="table_cells", bbox=[0, 0, 1, 1])])
    with pytest.raises(ValidationError, match="x1<x2"):
        field("a", bbox=[0.5, 0.1, 0.2, 0.2])
    with pytest.raises(ValidationError, match="可选值"):
        field("a", data_type="enum")
    with pytest.raises(ValidationError, match="曲线读数需要区域"):
        field("a", region_type="curve", data_type="number", extractors=[Extractor(kind="curve_points")])
    with pytest.raises(ValidationError):
        field("a", unknown_option=1)  # 未知字段不静默接受


# ------------------------------------------------------------------ 区域与锚点
def test_region_extracts_and_normalizes():
    tpl = DocTemplate(
        doc_type_code="DC",
        name="待产单",
        fields=[
            field("fh_admission", name="入院胎心", bbox=[0.6, 0.2, 0.75, 0.23], data_type="number"),
            field("edc", name="预产期", bbox=[0.6, 0.25, 0.8, 0.28], data_type="date"),
            field("past_history", name="既往史", bbox=[0.05, 0.4, 0.95, 0.44]),
        ],
    )
    pages = {1: [line("入院胎心", 0.5, 0.2), line("140", 0.62, 0.2), line("预产期 2026-02-20", 0.6, 0.25), line("既往体健", 0.05, 0.405), line("无手术史", 0.05, 0.423)]}
    result = TemplateExtractor(tpl).extract(pages)
    fh = result.by_code("fh_admission")[0]
    assert fh.value == 140.0 and fh.value_type == "number" and fh.raw == "140" and fh.quality_ok
    assert fh.page_index == 1 and fh.bbox and fh.confidence == 0.95 and fh.name == "入院胎心"
    assert result.by_code("edc")[0].value.strftime("%Y-%m-%d") == "2026-02-20"
    assert result.by_code("past_history")[0].raw == "既往体健 无手术史"


def test_anchor_directions_and_inline_value():
    tpl = DocTemplate(
        doc_type_code="TW",
        name="体温单",
        fields=[
            field("patient_name", extractors=[Extractor(kind="anchor", anchor="姓名", direction="right")]),
            field("bed_no", extractors=[Extractor(kind="anchor", anchor="床号", direction="right")]),
            field("weight", name="体重", data_type="number", extractors=[Extractor(kind="anchor", anchor="体重", direction="below")]),
            field("missing", extractors=[Extractor(kind="anchor", anchor="不存在的标签", direction="right")]),
        ],
    )
    pages = {1: [line("姓名", 0.05, 0.03), line("测试患者甲", 0.11, 0.03), line("床号：12", 0.4, 0.03), line("体重", 0.05, 0.2), line("65.0", 0.05, 0.222)]}
    result = TemplateExtractor(tpl).extract(pages)
    assert result.by_code("patient_name")[0].raw == "测试患者甲"
    assert result.by_code("bed_no")[0].raw == "12", "标签与取值在同一行时，取标签后面的文字"
    assert result.by_code("weight")[0].value == 65.0
    lost = result.by_code("missing")[0]
    assert lost.empty and "没有找到" in result.notes["missing"]


def test_anchor_blank_neighbor_is_an_empty_value_not_a_missing_field():
    tpl = DocTemplate(doc_type_code="FM", name="分娩单", fields=[field("operation_names", required=True, extractors=[Extractor(kind="anchor", anchor="手术/操作名称")])])
    pages = {1: [line("手术/操作名称", 0.05, 0.3), line("接生者", 0.05, 0.4)]}
    value = TemplateExtractor(tpl).extract(pages).by_code("operation_names")[0]
    assert value.empty and value.bbox == [0.05, 0.3, 0.05 + 0.012 * 7, 0.318]


def test_fallback_extractor_used_when_primary_finds_nothing():
    tpl = DocTemplate(
        doc_type_code="XSE",
        name="新生儿单",
        fields=[
            field(
                "apgar1",
                data_type="number",
                extractors=[Extractor(kind="anchor", anchor="Apgar评分(1分钟)", direction="right"), Extractor(kind="anchor", anchor="1分钟", direction="right")],
            )
        ],
    )
    pages = {1: [line("1分钟", 0.3, 0.5), line("9", 0.36, 0.5)]}
    result = TemplateExtractor(tpl).extract(pages)
    assert result.by_code("apgar1")[0].value == 9.0 and "关键词锚点" in result.notes["apgar1"]


# ------------------------------------------------------------------ 表格与行对齐
def test_table_cells_column_anchor_and_row_alignment():
    tpl = DocTemplate(
        doc_type_code="YZ",
        name="医嘱单",
        fields=[
            field("order_content", repeating=True, group="orders", extractors=[Extractor(kind="table_cells", bbox=[0.05, 0.15, 0.95, 0.6], column_anchor="医嘱内容")]),
            field("order_frequency", repeating=True, group="orders", extractors=[Extractor(kind="table_cells", bbox=[0.05, 0.15, 0.95, 0.6], column_anchor="频次")]),
            field("exec_datetime", data_type="datetime", repeating=True, group="orders", extractors=[Extractor(kind="table_cells", bbox=[0.05, 0.15, 0.95, 0.6], column_anchor="执行时间")]),
        ],
    )
    rows = [
        ("医嘱时间", "医嘱内容", "频次", "执行时间"),
        ("01-05 08:10", "0.9%氯化钠静滴", "qd", "2026-01-05 09:10"),
        ("01-05 08:20", "会诊", "st", None),  # 执行时间空白：页面上没有这一格文字
        ("01-05 09:00", "吸氧 30分钟", "prn", "2026-01-05 09:30"),
    ]
    xs = [0.05, 0.2, 0.6, 0.72]
    pages = {1: [line(text, xs[k], 0.15 + 0.1 * i, conf=0.9 + 0.02 * i) for i, row in enumerate(rows) for k, text in enumerate(row) if text]}
    # 让同一行里各列的纵向位置略有偏差，模拟识别结果的错位
    for ln in pages[1]:
        if ln.bbox[0] == 0.72:
            ln.bbox[1] += 0.003
            ln.bbox[3] += 0.003
    result = TemplateExtractor(tpl).extract(pages)
    contents = {v.row_index: v.raw for v in result.by_code("order_content")}
    freqs = {v.row_index: v.raw for v in result.by_code("order_frequency")}
    times = {v.row_index: v.raw for v in result.by_code("exec_datetime")}
    assert contents == {0: "0.9%氯化钠静滴", 1: "会诊", 2: "吸氧 30分钟"}, "表头行不计入数据"
    assert freqs == {0: "qd", 1: "st", 2: "prn"} and times == {0: "2026-01-05 09:10", 2: "2026-01-05 09:30"}
    assert times[0].startswith("2026") and result.by_code("exec_datetime")[0].value_type == "datetime"
    assert sorted({round(v.confidence, 2) for v in result.by_code("order_content")}) == [0.92, 0.94, 0.96]


def test_table_row_anchor_yields_one_value_per_row():
    tpl = DocTemplate(doc_type_code="BZ", name="病重单", fields=[field("urine_amount", data_type="number", repeating=True, extractors=[Extractor(kind="table_cells", bbox=[0.05, 0.2, 0.95, 0.8], row_anchor="尿量")])])
    pages = {1: [line("尿量", 0.1, 0.3), line("1200ml", 0.2, 0.3), line("尿量", 0.1, 0.5), line("尿量：800ml", 0.1, 0.7)]}
    values = TemplateExtractor(tpl).extract(pages).by_code("urine_amount")
    assert [v.value for v in values] == [1200.0, None, 800.0] and [v.row_index for v in values] == [0, 1, 2]


def test_empty_repeating_group_gives_one_blank_row():
    tpl = DocTemplate(doc_type_code="DC", name="待产单", fields=[field("fh_time", data_type="datetime", repeating=True, extractors=[Extractor(kind="anchor", anchor="胎心", occurrence=-1, direction="right")])])
    result = TemplateExtractor(tpl).extract({1: [line("待产记录", 0.05, 0.05)]})
    values = result.by_code("fh_time")
    assert len(values) == 1 and values[0].empty, "一行都没有时仍产出一行空值，让必填/频次规则能判定为空而不是跳过"


def test_quality_flags_for_unparseable_enum_and_range():
    tpl = DocTemplate(
        doc_type_code="TW",
        name="体温单",
        fields=[
            field("adm_T", data_type="number", bbox=[0.1, 0.1, 0.2, 0.13], value_range=[30, 45]),
            field("rom_status", data_type="enum", options=["已破", "未破"], bbox=[0.1, 0.2, 0.3, 0.23]),
        ],
    )
    pages = {1: [line("高热", 0.11, 0.102), line("胎膜已破", 0.11, 0.202)]}
    result = TemplateExtractor(tpl).extract(pages)
    temp, rom = result.by_code("adm_T")[0], result.by_code("rom_status")[0]
    assert temp.value is None and not temp.quality_ok and "无法解析为数值" in temp.note
    assert rom.value == "已破" and rom.quality_ok, "包含在单元格文字里的枚举值应能识别"
    pages = {1: [line("58", 0.11, 0.102)]}
    temp = TemplateExtractor(tpl).extract(pages).by_code("adm_T")[0]
    assert temp.value == 58.0 and not temp.quality_ok and "超出合法范围" in temp.note


def test_regex_extractor_and_text_pdf_confidence():
    tpl = DocTemplate(doc_type_code="HC", name="核查单", fields=[field("doctor_no", extractors=[Extractor(kind="anchor", anchor="医师", direction="right", regex=r"([A-Z]\d{3,6})")])])
    pages = {1: [line("医师 D0102 张医生", 0.05, 0.1, source="text_pdf", conf=None)]}
    value = TemplateExtractor(tpl).extract(pages).by_code("doctor_no")[0]
    assert value.raw == "D0102" and value.confidence == 1.0 and value.source == "auto"


# ------------------------------------------------------------------ 版式匹配
def test_template_match_reports_missing_header_texts_and_aspect():
    tpl = DocTemplate(
        doc_type_code="FM",
        name="分娩单",
        sample_page_size=[595, 842],
        match={"required_texts": ["分娩记录", "出院诊断"], "min_match_ratio": 0.8},
        fields=[field("delivery_time")],
    )
    pages = {1: [line("分 娩 记 录", 0.4, 0.02)]}
    match = TemplateExtractor(tpl).match(pages)
    assert isinstance(match, TemplateMatch) and not match.ok and match.missing == ["出院诊断"] and match.score == 0.5
    assert "出院诊断" in match.describe()
    assert TemplateExtractor(tpl, page_sizes={1: (595, 842)}).match({1: [line("分娩记录", 0.4, 0.02), line("出院诊断", 0.05, 0.5)]}).ok
    odd = TemplateExtractor(tpl, page_sizes={1: (1000, 500)}).match({1: [line("分娩记录", 0.4, 0.02), line("出院诊断", 0.05, 0.5)]})
    assert not odd.ok and odd.aspect_ok is False
    assert TemplateExtractor(tpl).extract({}).match.ok is False


def test_page_markers_map_template_pages_to_document_pages():
    tpl = DocTemplate(
        doc_type_code="TW",
        name="两页体温单",
        match={"page_markers": {2: "术后记录"}},
        fields=[field("note", page_index=2, bbox=[0, 0, 1, 1])],
    )
    pages = {1: [line("入院记录", 0.05, 0.05)], 2: [line("一般记录", 0.05, 0.05)], 3: [line("术后记录", 0.05, 0.05), line("内容甲", 0.05, 0.5)]}
    result = TemplateExtractor(tpl).extract(pages)
    assert result.match.page_map == {2: 3} and result.by_code("note")[0].raw == "术后记录 内容甲"


# ------------------------------------------------------------------ 勾选与签名（需要页面图像）
def _page_image(boxes: list[tuple[float, float, float, float, str]], width: int = 1000, height: int = 1400):
    import numpy as np
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    for x1, y1, x2, y2, kind in boxes:
        px = [int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height)]
        draw.rectangle(px, outline="black", width=2)
        if kind == "tick":
            draw.line([(px[0] + 8, px[3] - 14), (px[0] + 18, px[3] - 6), (px[2] - 6, px[1] + 6)], fill="black", width=3)
        elif kind == "cross":
            draw.line([(px[0] + 6, px[1] + 6), (px[2] - 6, px[3] - 6)], fill="black", width=3)
            draw.line([(px[0] + 6, px[3] - 6), (px[2] - 6, px[1] + 6)], fill="black", width=3)
        elif kind == "sign":
            pts = [(px[0] + 5, (px[1] + px[3]) // 2)]
            for k in range(1, 9):
                pts.append((px[0] + 5 + k * (px[2] - px[0] - 10) // 8, (px[1] + px[3]) // 2 + (-1) ** k * (12 if k % 2 else 4)))
            draw.line(pts, fill="black", width=3)
    return np.asarray(img)[:, :, ::-1].copy()


def test_checkbox_and_signature_region_reading():
    image = _page_image([(0.80, 0.10, 0.83, 0.122, "tick"), (0.80, 0.14, 0.83, 0.162, "empty"), (0.10, 0.30, 0.30, 0.34, "sign"), (0.10, 0.40, 0.30, 0.44, "empty")])
    tpl = DocTemplate(
        doc_type_code="TZ",
        name="体征单",
        fields=[
            field("ecg_monitor_check", region_type="checkbox", data_type="bool", bbox=[0.80, 0.10, 0.83, 0.122]),
            field("ecg_blank", region_type="checkbox", data_type="bool", bbox=[0.80, 0.14, 0.83, 0.162]),
            field("nurse_sign", region_type="signature", data_type="bool", bbox=[0.10, 0.30, 0.30, 0.34]),
            field("nurse_sign_blank", region_type="signature", data_type="bool", bbox=[0.10, 0.40, 0.30, 0.44]),
        ],
    )
    extractor = TemplateExtractor(tpl, page_image_fn=lambda page: image)
    result = extractor.extract({1: []})
    values = {code: result.by_code(code)[0].value for code in ("ecg_monitor_check", "ecg_blank", "nurse_sign", "nurse_sign_blank")}
    assert values == {"ecg_monitor_check": True, "ecg_blank": False, "nurse_sign": True, "nurse_sign_blank": False}
    assert result.by_code("ecg_monitor_check")[0].raw == "√"
    # 没有页面图像时：无法判读（值记为 None，交给复核），不猜
    result = TemplateExtractor(tpl).extract({1: []})
    assert all(v.value is None and not v.quality_ok for v in result.fields)
    assert "缺少页面图像" in result.notes["ecg_monitor_check"]


def test_checkbox_following_anchor_text_on_each_row():
    image = _page_image([(0.94, 0.2, 0.965, 0.222, "cross"), (0.94, 0.25, 0.965, 0.272, "empty"), (0.94, 0.3, 0.965, 0.322, "cross")])
    tpl = DocTemplate(
        doc_type_code="TZ",
        name="体征单",
        fields=[
            field(
                "bp_tid_ecg_check",
                region_type="checkbox",
                data_type="bool",
                repeating=True,
                extractors=[Extractor(kind="checkbox", anchor="心电显示", occurrence=-1, offset=[0.08, -0.002, 0.105, 0.002])],
            )
        ],
    )
    pages = {1: [line("心电显示", 0.86, 0.202), line("心电显示", 0.86, 0.252), line("心电显示", 0.86, 0.302)]}
    values = TemplateExtractor(tpl, page_image_fn=lambda page: image).extract(pages).by_code("bp_tid_ecg_check")
    assert [v.value for v in values] == [True, False, True] and [v.row_index for v in values] == [0, 1, 2]


def test_adapt_accepts_pdf_and_ocr_line_objects():
    class Fake:
        def __init__(self, text, bbox, index, source="ocr"):
            self.text, self.bbox, self.index, self.source, self.confidence = text, bbox, index, source, 0.8

    pages = adapt({1: [Fake("甲", [0, 0, 0.1, 0.1], 0, "text_pdf"), Fake("乙", [0, 0.1, 0.1, 0.2], 1)]}, block_ids={(1, 1): 42})
    assert [ln.text for ln in pages[1]] == ["甲", "乙"] and pages[1][1].block_id == 42 and pages[1][0].block_id is None


# ------------------------------------------------------------------ 表头身份识别与文书类型建议
def test_recognize_identity_from_header_variants():
    pages = {1: [line("姓名", 0.05, 0.03), line("测试患者甲", 0.11, 0.03), line("性别 女", 0.25, 0.03), line("年龄 28岁", 0.35, 0.03), line("科别 产房", 0.05, 0.05), line("住院号 T000001", 0.25, 0.05), line("床 号 12", 0.5, 0.05)]}
    guess = recognize_identity(pages)
    assert guess.values["patient_name"] == "测试患者甲"
    assert guess.values["inpatient_no"] == "T000001" and guess.values["bed_no"] == "12"
    assert guess.values["sex"] == "女" and guess.values["age"] == "28" and guess.values["department"] == "产房"
    assert guess.boxes["patient_name"] and guess.confidences["patient_name"] == 0.95 and bool(guess)
    pages = {1: [line("入院日期：2026年1月5日 08:30", 0.05, 0.02)]}
    assert recognize_identity(pages).values["admission_datetime"].startswith("2026")
    assert not recognize_identity({})


def test_identity_mismatch_only_when_both_sides_known():
    guess = recognize_identity({1: [line("姓名 李患者", 0.05, 0.03), line("住院号 T000002", 0.3, 0.03)]})
    assert identity_mismatch(guess, {"patient_name": "李患者", "inpatient_no": "T000002"}) == []
    diff = identity_mismatch(guess, {"patient_name": "李患者", "inpatient_no": "T000009"})
    assert [(d["key"], d["seen"], d["registered"]) for d in diff] == [("inpatient_no", "T000002", "T000009")]
    assert identity_mismatch(guess, {"patient_name": "李患者"}) == [], "登记信息缺项时不比对"
    assert identity_mismatch(None, {"patient_name": "x"}) == []


def test_suggest_doc_type_prefers_specific_title_over_generic():
    types = {"TW": "体温单", "HL": "护理单", "BZ": "病重单", "YZ": "医嘱单"}
    head = [line("病重（病危）患者护理记录单", 0.3, 0.02)]
    ranked = suggest_doc_type("某患者_护理记录.pdf", {1: head}, types)
    assert ranked[0].code == "BZ" and ranked[0].confidence == "高"
    ranked = suggest_doc_type("张三_体温单_20260105.pdf", {1: [line("体温记录单", 0.4, 0.02)]}, types)
    assert ranked[0].code == "TW" and "文件名" in ranked[0].reason
    assert suggest_doc_type("扫描件.pdf", {1: [line("无标题文字", 0.4, 0.02)]}, types) == []
    only_name = suggest_doc_type("血糖.pdf", {1: []}, {"XT": "血糖单"})
    assert [(s.code, s.confidence) for s in only_name] == [("XT", "低")], "只有文件名线索时给低置信度建议，由用户确认"


# ------------------------------------------------------------------ 文本层 PDF → 提取（端到端的小样本）
def test_text_pdf_lines_feed_template_extractor(tmp_path):
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    font = Path("C:/Windows/Fonts/simhei.ttf")
    if not font.exists():
        pytest.skip("本机没有中文字体")
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    from chartproof.core import pdf

    pdfmetrics.registerFont(TTFont("SimHeiTest", str(font)))
    path = tmp_path / "样本" / "待产单.pdf"
    path.parent.mkdir(parents=True)
    canvas = reportlab.Canvas(str(path), pagesize=(595, 842))
    canvas.setFont("SimHeiTest", 11)
    canvas.drawString(50, 790, "待产记录单")
    canvas.drawString(50, 760, "姓名：测试患者甲")
    canvas.drawString(300, 760, "住院号：T000001")
    canvas.drawString(50, 720, "预产期：2026-02-20")
    canvas.drawString(50, 680, "入院胎心：140")
    canvas.save()

    info = pdf.inspect_pdf(path)
    assert info.ok and info.pages[0].status == "ok"
    lines = pdf.extract_text(path, info)
    tpl = DocTemplate(
        doc_type_code="DC",
        name="待产单",
        match={"title_text": "待产记录单"},
        fields=[
            field("patient_name", semantic_role="patient_name", extractors=[Extractor(kind="anchor", anchor="姓名", direction="right", regex=r"(\S+)")]),
            field("inpatient_no", semantic_role="inpatient_no", extractors=[Extractor(kind="anchor", anchor="住院号", direction="right", regex=r"(\S+)")]),
            field("edc", data_type="date", semantic_role="edc", extractors=[Extractor(kind="anchor", anchor="预产期", direction="right", regex=r"(\d{4}-\d{1,2}-\d{1,2})")]),
            field("fh_admission", data_type="number", extractors=[Extractor(kind="anchor", anchor="入院胎心", direction="right", regex=r"(\d+)")]),
        ],
    )
    result = TemplateExtractor(tpl).extract(adapt({i + 1: page for i, page in enumerate(lines)}))
    values = {code: result.by_code(code)[0].value for code in ("patient_name", "inpatient_no", "edc", "fh_admission")}
    assert values["patient_name"] == "测试患者甲" and values["inpatient_no"] == "T000001"
    assert values["edc"].strftime("%Y-%m-%d") == "2026-02-20" and values["fh_admission"] == 140.0
    guess = recognize_identity(adapt({1: lines[0]}))
    assert guess.values["patient_name"] == "测试患者甲"

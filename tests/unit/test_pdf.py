"""PDF 解析测试：文字层判定、文字行提取、加密/损坏、旋转页、中文路径、渲染、抽样比对。全部用临时生成的 PDF。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pdfplumber
import pypdfium2 as pdfium
import pytest
from PIL import Image
from reportlab.lib import pdfencrypt
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from chartproof_v8 import pdf

FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
CN_FONT = ""
if FONT_PATH.is_file():
    try:
        pdfmetrics.registerFont(TTFont("SimHei", str(FONT_PATH)))
        CN_FONT = "SimHei"
    except Exception:  # 字体损坏等情况：退回纯英文内容
        CN_FONT = ""

needs_cn_font = pytest.mark.skipif(not CN_FONT, reason="本机没有 simhei.ttf，无法生成中文 PDF")
CN_PAGE = [
    "护理记录单",
    "患者姓名：张三    性别：女    年龄：45岁",  # 字段间 4 个空格（2 em），应拆成 3 行
    "入院日期：2026-11-28    科室：心内科    床号：12",
    "体温 36.8℃    脉搏 78次/分    呼吸 18次/分    血压 120/80mmHg",
    "2026-11-28 15:44    患者神志清楚，生命体征平稳，遵医嘱给予一级护理。",
]
EN_PAGE = [
    "Nursing Record Sheet",
    "Vital signs recorded at 2026-11-28 15:44, temperature 36.8, pulse 78, respiration 18.",
]


def _has_cjk(text: str) -> bool:
    return any(pdf.is_cjk_char(ch) for ch in text)


def _text_pdf(path: Path, pages: list[list[str]], *, top: float = 100.0, step: float = 28.0, size: float = 12) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    for texts in pages:
        for i, text in enumerate(texts):
            c.setFont(CN_FONT if _has_cjk(text) and CN_FONT else "Helvetica", size)
            c.drawString(72, A4[1] - top - i * step, text)
        c.showPage()
    c.save()


def _image_pdf(path: Path) -> None:
    noise = np.random.default_rng(1).integers(0, 256, (600, 800, 3), dtype=np.uint8)
    noise[100:400, 150:650] = (30, 60, 200)  # 一个纯色块，便于判断通道顺序
    png = path.with_name("noise.png")
    Image.fromarray(noise).save(png)
    try:
        c = canvas.Canvas(str(path), pagesize=A4)
        c.drawImage(str(png), 50, 300, width=500, height=375)
        c.showPage()
        c.save()
    finally:
        png.unlink()


def _encrypted_pdf(path: Path, user: str, owner: str) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("Helvetica", 12)
    c.drawString(72, 700, "Secret nursing record, not readable without the password")
    encrypt = getattr(c, "encrypt", None)  # reportlab 4；5.x 改名 setEncrypt
    if callable(encrypt):
        encrypt(user, owner)
    else:
        c.setEncrypt(pdfencrypt.StandardEncryption(user, owner))
    c.showPage()
    c.save()


def _rotated_copy(src: Path, dst: Path, degrees: int) -> None:
    with pdfium.PdfDocument(src) as doc:
        doc[0].set_rotation(degrees)
        doc.save(dst)


def _minimal_pdf(path: Path, differences: str, codes: bytes) -> None:
    """手写最小 PDF：Helvetica 字体，一行字符编码为 codes；可指定 /Differences 字形名映射。"""
    stream = b"BT /F1 12 Tf 72 700 Td <" + codes.hex().encode() + b"> Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        (
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding "
            f"<< /Type /Encoding /BaseEncoding /WinAnsiEncoding /Differences [{differences}] >> >>"
        ).encode(),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))


def _pdfium_size(path: Path) -> tuple[float, float]:
    with pdfium.PdfDocument(path) as doc:
        return doc[0].get_size()


class _FakeBackend:
    """按构造时给定的行返回结果的假 OCR 后端。"""

    name = "fake"

    def __init__(self, lines: list[Any]) -> None:
        self.lines = lines
        self.calls = 0

    def recognize(self, image: np.ndarray) -> list[Any]:
        self.calls += 1
        return self.lines


# ---- 文字层判定 ----


@needs_cn_font
def test_text_pdf_pages_ok_and_extract_lines(tmp_path):
    path = tmp_path / "record.pdf"
    _text_pdf(path, [CN_PAGE, CN_PAGE[:3]])
    info = pdf.inspect_pdf(path)
    assert info.ok and not info.encrypted and info.error == ""
    assert info.page_count == 2 and [p.index for p in info.pages] == [1, 2]
    for page in info.pages:
        assert page.status == "ok" and page.pipeline == "text_pdf" and page.reason == ""
        assert page.page_type == "text_pdf"
        assert page.width == pytest.approx(A4[0], abs=0.5) and page.height == pytest.approx(A4[1], abs=0.5)
        assert page.char_count > 30 and page.cjk_ratio > 0.3 and page.garbled_ratio == 0
    assert _pdfium_size(path) == pytest.approx((info.pages[0].width, info.pages[0].height), abs=0.01)

    pages = pdf.extract_text(path, info)
    assert len(pages) == 2
    first = pages[0]
    assert [line.index for line in first] == list(range(len(first)))
    joined = "".join(line.text for line in first)
    for expected in ("护理记录单", "患者姓名：张三", "性别：女", "年龄：45岁", "2026-11-28", "120/80mmHg"):
        assert expected in joined
    for line in first:
        assert line.source == "text_pdf" and line.confidence is None
        x1, y1, x2, y2 = line.bbox
        assert 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1
    # 阅读顺序：自上而下；同一行的两段（大空格分开）从左到右
    ys = [line.bbox[1] for line in first]
    assert ys == sorted(ys)
    row2 = [line.text for line in first if abs(line.bbox[1] - first[1].bbox[1]) < 0.01]
    assert row2 == ["患者姓名：张三", "性别：女", "年龄：45岁"]
    assert joined.index("护理记录单") < joined.index("患者姓名") < joined.index("入院日期")

    text = pdf.diagnose(info)
    assert "共 2 页" in text and "2 页文字层有效、直接提取" in text and "0 页转 OCR" in text


def test_extract_text_normalizes_bbox(tmp_path):
    path = tmp_path / "pos.pdf"
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("Helvetica", 12)
    c.drawString(72, 700, "Hello")
    c.showPage()
    c.save()
    with pdfplumber.open(path) as doc:
        lines = pdf.lines_from_chars(doc.pages[0].chars, (0, 0, doc.pages[0].width, doc.pages[0].height))
    assert [line.text for line in lines] == ["Hello"]
    x1, y1, x2, y2 = lines[0].bbox
    assert x1 == pytest.approx(72 / A4[0], abs=0.002)  # 左边距 72pt
    assert y1 == pytest.approx((A4[1] - 709.5) / A4[1], abs=0.01)  # 基线 700pt；字框上沿略高于基线（随字体度量）
    assert x2 > x1 and y2 - y1 == pytest.approx(12 / A4[1], abs=0.002)  # 字框高 12pt（字号）


def test_extract_text_passing_info_skips_inspection(tmp_path, monkeypatch):
    path = tmp_path / "x.pdf"
    _text_pdf(path, [["Short note " * 6]])
    info = pdf.inspect_pdf(path)
    monkeypatch.setattr(pdf, "inspect_pdf", lambda *a, **k: pytest.fail("不应重新检查"))
    assert pdf.extract_text(path, info) == [[]]  # 纯英文页不直接提取


def test_image_only_pdf_goes_to_ocr(tmp_path):
    path = tmp_path / "scan.pdf"
    _image_pdf(path)
    info = pdf.inspect_pdf(path)
    assert info.ok and info.page_count == 1
    page = info.pages[0]
    assert page.status == "none" and page.pipeline == "ocr" and page.page_type == "image"
    assert page.char_count == 0 and page.cjk_ratio == 0 and page.garbled_ratio == 0
    assert "OCR" in page.reason
    assert pdf.extract_text(path, info) == [[]]
    assert "1 页转 OCR" in pdf.diagnose(info) and "第 1 页" in pdf.diagnose(info)


@needs_cn_font
def test_mixed_document_is_judged_per_page(tmp_path):
    path = tmp_path / "mixed.pdf"
    text_pdf, image_pdf = tmp_path / "t.pdf", tmp_path / "i.pdf"
    _text_pdf(text_pdf, [CN_PAGE])
    _image_pdf(image_pdf)
    with pdfium.PdfDocument(text_pdf) as doc:
        doc.import_pages(pdfium.PdfDocument(image_pdf))
        doc.save(path)
    info = pdf.inspect_pdf(path)
    assert [(p.status, p.pipeline) for p in info.pages] == [("ok", "text_pdf"), ("none", "ocr")]
    pages = pdf.extract_text(path, info)
    assert pages[0] and pages[1] == []
    text = pdf.diagnose(info)
    assert "共 2 页" in text and "直接提取：第 1 页" in text and "第 2 页" in text


def test_short_text_page_is_low(tmp_path):
    path = tmp_path / "short.pdf"
    _text_pdf(path, [["2026-11-28 15:44"]])
    page = pdf.inspect_pdf(path).pages[0]
    assert page.char_count == 15
    assert page.status == "low" and page.pipeline == "ocr" and "文字过少" in page.reason


def test_garbled_text_layer_is_detected(tmp_path):
    path = tmp_path / "garbled.pdf"
    pua = "65 " + " ".join("/uFFFD" if i % 3 == 0 else f"/uE{i:03X}" for i in range(1, 40))
    _minimal_pdf(path, pua, bytes(range(65, 65 + 40)))  # 显示为 A..H，文字层却是替换符/私用区字符
    with pdfplumber.open(path) as doc:
        raw = doc.pages[0].chars[0]["text"]
    assert raw in ("\ufffd", "\ue001")
    page = pdf.inspect_pdf(path).pages[0]
    assert page.garbled_ratio > 0.9 and page.status == "garbled" and page.pipeline == "ocr"
    assert "乱码" in page.reason and "乱码" in pdf.diagnose(pdf.PdfInfo(path=str(path), ok=True, page_count=1, pages=[page]))


def test_latin_gibberish_without_chinese_is_suspect(tmp_path):
    path = tmp_path / "mojibake.pdf"
    _minimal_pdf(path, "", bytes(range(0xC0, 0xC0 + 40)))  # 全是 Latin-1 重音字母：GBK 字节被当成 Latin-1 的典型样子
    page = pdf.inspect_pdf(path).pages[0]
    assert page.char_count == 40 and page.cjk_ratio == 0 and page.garbled_ratio == 0
    assert page.status == "garbled" and page.pipeline == "ocr" and "中文仅占" in page.reason


def test_judge_text_layer_thresholds():
    ok = ("ok", "")
    assert pdf.judge_text_layer(0, 0.0, 0.0)[0] == "none"
    assert pdf.judge_text_layer(9, 0.9, 0.0)[0] == "none"
    assert pdf.judge_text_layer(15, 0.9, 0.0)[0] == "low"  # 10 ≤ 字数 < 30：文字过少
    assert pdf.judge_text_layer(15, 0.9, 0.05)[0] == "garbled"
    assert pdf.judge_text_layer(200, 0.6, 0.30)[0] == "garbled"
    assert pdf.judge_text_layer(200, 0.6, 0.049) == ok
    assert pdf.judge_text_layer(30, 0.6, 0.0) == ok
    assert pdf.judge_text_layer(200, 0.6, 0.05)[0] == "low"  # 乱码偏高但未到乱码线
    assert pdf.judge_text_layer(200, 0.0, 0.0, letters=0.8)[0] == "garbled"  # 几乎没有中文且全是字母
    assert pdf.judge_text_layer(200, 0.0, 0.0, letters=0.2)[0] == "ok"  # 纯数字/符号表格不算


def test_garbled_ratio_helper():
    assert pdf.garbled_ratio("") == 0.0
    clean = "患者姓名：张三，体温 36.8℃。\n\t2026-11-28"
    assert pdf.garbled_ratio(clean) == 0.0
    assert pdf.cjk_ratio(clean) == pytest.approx(11 / 26)  # 汉字 + 中文标点；℃ 不算
    assert pdf.cjk_ratio("") == 0.0
    assert pdf.garbled_ratio("\ufffd\ue001\U0002f800\x00") == 1.0  # 替换符、私用区、BMP 之外、C0 控制字符
    assert pdf.garbled_ratio("\x7f\x80\x9f") == 1.0  # DEL 与 C1 控制字符
    assert pdf.garbled_ratio(" \t\n") == 0.0  # 全是空白：分母为 0
    mixed = "护理记录\uE000\ufffd"
    assert pdf.garbled_ratio(mixed) == pytest.approx(2 / 6)
    assert pdf.garbled_ratio(mixed * 10 + "床号12") == pytest.approx(20 / 64)
    assert pdf.garbled_ratio("姓名(cid:123)年龄") == pytest.approx(9 / 13)  # pdfminer 的未映射字形占位串
    assert pdf.garbled_ratio("姓名(cid:12)(cid:345)年龄") == pytest.approx(17 / 21)
    count, cjk, garbled, letters = pdf.text_stats("姓名 abc\n")
    assert (count, cjk, garbled, letters) == (5, pytest.approx(2 / 5), 0.0, pytest.approx(3 / 5))


# ---- 加密 / 损坏 ----


def test_encrypted_pdf_reports_password(tmp_path):
    path = tmp_path / "enc.pdf"
    _encrypted_pdf(path, "userpw", "ownerpw")
    info = pdf.inspect_pdf(path)
    assert info.ok is False and info.encrypted is True and info.page_count == 0 and info.pages == []
    assert "密码" in info.error and "加密" in info.error
    assert pdf.diagnose(info).startswith("无法读取 PDF：") and "密码" in pdf.diagnose(info)
    assert pdf.extract_text(path, info) == []


def test_owner_password_only_pdf_is_readable(tmp_path):
    path = tmp_path / "owner.pdf"
    _encrypted_pdf(path, "", "ownerpw")
    info = pdf.inspect_pdf(path)
    assert info.ok is True and info.encrypted is True and info.page_count == 1
    assert info.pages[0].char_count > 30


@pytest.mark.parametrize(
    ("name", "data", "fragment"),
    [
        ("empty.pdf", b"", "空文件"),
        ("note.txt", b"this is not a pdf file at all " * 20, "不是 PDF"),
        ("broken.pdf", b"%PDF-1.4\ntrashed content without xref or objects\n" * 5, "损坏"),
    ],
)
def test_invalid_files_fail_clearly(tmp_path, name, data, fragment):
    path = tmp_path / name
    path.write_bytes(data)
    info = pdf.inspect_pdf(path)
    assert info.ok is False and info.page_count == 0 and info.encrypted is False
    assert fragment in info.error and info.error.strip()
    assert "无法读取 PDF" in pdf.diagnose(info)


def test_truncated_pdf_fails(tmp_path):
    path = tmp_path / "full.pdf"
    _text_pdf(path, [EN_PAGE, EN_PAGE, EN_PAGE])
    data = path.read_bytes()
    path.write_bytes(data[: len(data) * 3 // 10])  # 只留文件头和半页内容：没有交叉引用表和目录
    info = pdf.inspect_pdf(path)
    assert info.ok is False and "损坏" in info.error


def test_missing_file_fails():
    info = pdf.inspect_pdf("Z:/不存在的目录/none.pdf")
    assert info.ok is False and "不存在" in info.error


# ---- 旋转 ----


def test_rotated_page_size_matches_display(tmp_path):
    plain, rotated = tmp_path / "plain.pdf", tmp_path / "rot90.pdf"
    _text_pdf(plain, [EN_PAGE])
    _rotated_copy(plain, rotated, 90)
    before = pdf.inspect_pdf(plain).pages[0]
    page = pdf.inspect_pdf(rotated).pages[0]
    assert before.width == pytest.approx(A4[0], abs=0.5) and before.height == pytest.approx(A4[1], abs=0.5)
    assert page.width == pytest.approx(A4[1], abs=0.5) and page.height == pytest.approx(A4[0], abs=0.5)  # 宽高互换
    assert _pdfium_size(rotated) == pytest.approx((page.width, page.height), abs=0.01)
    img = pdf.render_page(rotated, 1, dpi=72)
    assert (img.shape[1], img.shape[0]) == pytest.approx((page.width, page.height), abs=1)


def test_sideways_text_on_rotated_page_forms_lines(tmp_path):
    plain, rotated = tmp_path / "plain.pdf", tmp_path / "rot90.pdf"
    _text_pdf(plain, [["Nursing Record Sheet", "Second sideways line"]])
    _rotated_copy(plain, rotated, 90)
    with pdfplumber.open(rotated) as doc:
        page = doc.pages[0]
        assert not page.chars[0]["upright"]  # 文字随页面旋转后是侧躺的
        lines = pdf.lines_from_chars(page.chars, (0, 0, page.width, page.height))
    assert [line.text for line in lines] == ["Nursing Record Sheet", "Second sideways line"]  # 每列合成一行，顺序不变
    for line in lines:
        x1, y1, x2, y2 = line.bbox
        assert 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1 and (x2 - x1) * page.width < (y2 - y1) * page.height  # 竖长条
    assert lines[0].bbox[0] > lines[1].bbox[0]  # 顺时针转 90° 后原来靠上的那行在最右侧；转正来读仍排第一


# ---- 中文路径 / 渲染 ----


def test_chinese_directory_and_file_name(tmp_path):
    folder = tmp_path / "护理文书 测试" / "第 1 份"
    folder.mkdir(parents=True)
    path = folder / "体温单（第1页） copy.pdf"
    _text_pdf(path, [EN_PAGE, EN_PAGE])
    info = pdf.inspect_pdf(path)
    assert info.ok and info.page_count == 2 and str(path) == info.path
    out = folder / "页面 图"
    paths = pdf.render_pages(path, out, dpi=100, indices=[2], prefix="页")
    assert paths == [out / "页_002.jpg"] and paths[0].is_file()
    with Image.open(paths[0]) as im:
        assert im.format == "JPEG" and im.size == (827, 1170)
    assert pdf.render_page(path, 2, dpi=100).shape == (1170, 827, 3)


def test_render_page_returns_bgr_array(tmp_path):
    path = tmp_path / "color.pdf"
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFillColorRGB(1, 0, 0)
    c.rect(100, 600, 200, 100, fill=1, stroke=0)  # 纯红块，距页面顶部 141.9–241.9pt
    c.showPage()
    c.save()
    img = pdf.render_page(path, 1, dpi=200)
    assert img.dtype == np.uint8 and img.shape == (2339, 1654, 3) and img.flags["C_CONTIGUOUS"]
    red = img[int(191.9 * 200 / 72), int(200 * 200 / 72)]
    white = img[10, 10]
    assert red[0] < 40 and red[1] < 40 and red[2] > 200  # BGR 顺序
    assert white.min() > 240


def test_render_page_falls_back_to_pdfium_when_pymupdf_unavailable(tmp_path, monkeypatch):
    """未安装 PyMuPDF 时渲染应回退到 pypdfium2，接口与形状约定不变。"""
    import sys

    path = tmp_path / "plain.pdf"
    _text_pdf(path, [EN_PAGE])
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    img = pdf.render_page(path, 1, dpi=72)
    assert img.dtype == np.uint8 and img.ndim == 3 and img.shape[2] == 3 and img.shape[0] > 0
    out = pdf.render_pages(path, tmp_path / "pages", dpi=72)
    assert len(out) == 1 and out[0].is_file()


def test_fangsong_helpers_parse_cmap_and_metrics():
    cmap_text = (
        "/CIDInit /ProcSet findresource begin\n"
        "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        "2 beginbfchar\n<082A> <51FA>\n<0014> <0031>\nendbfchar\n"
        "1 beginbfrange\n<0100> <0101> <0041>\nendbfrange\n"
        "endcmap"
    )
    parsed = pdf._parse_tounicode_cmap(cmap_text)
    assert parsed[0x082A] == "出" and parsed[0x0014] == "1"
    assert parsed[0x0100] == "A" and parsed[0x0101] == "B"

    font_path = pdf.fangsong_font_path()
    if font_path is None:
        pytest.skip("本机无仿宋字体文件")
    gid_map, metrics = pdf._parse_ttf_font(font_path.read_bytes())
    assert all(gid_map.get(ord(ch), 0) > 0 for ch in "出生时间LOA剖宫产")
    assert metrics["ascent"] > 0 and metrics["descent"] < 0 and len(metrics["bbox"]) == 4


def test_render_nonembedded_simsun_substitutes_fangsong_and_falls_back(tmp_path, monkeypatch):
    """未内嵌 SimSun 的文书预览应统一临时内嵌仿宋渲染（不改原 PDF），无仿宋字体时安全回退。"""
    import pymupdf

    font_path = pdf.fangsong_font_path()
    if font_path is None:
        pytest.skip("本机无仿宋字体文件")
    base = tmp_path / "synth.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "出生时间 2026-12-22 LOA 剖宫产", fontsize=14, fontname="F0", fontfile=str(font_path))
    doc.save(base)
    doc.close()
    # 去掉内嵌字体流并改名为 SimSun，模拟 HIS 导出的未内嵌宋体 PDF
    d = pymupdf.open(base)
    for info in d[0].get_fonts(full=True):
        xref = info[0]
        desc_m = re.search(r"(\d+) 0 R", d.xref_get_key(xref, "DescendantFonts")[1])
        assert desc_m
        desc_xref = int(desc_m.group(1))
        fd_m = re.search(r"(\d+) 0 R", d.xref_get_key(desc_xref, "FontDescriptor")[1])
        assert fd_m
        fd_xref = int(fd_m.group(1))
        for key in ("FontFile", "FontFile2", "FontFile3"):
            d.xref_set_key(fd_xref, key, "null")
        d.xref_set_key(fd_xref, "FontName", "/SimSun")
        d.xref_set_key(xref, "BaseFont", "/SimSun")
        d.xref_set_key(desc_xref, "BaseFont", "/SimSun")
    stripped = tmp_path / "simsun_noembed.pdf"
    d.save(stripped, garbage=3, deflate=True)
    d.close()

    before = stripped.read_bytes()
    try:
        patched = pdf._fangsong_pdf_bytes(stripped)
        assert patched is not None and b"FangSong" in patched
        img = pdf.render_page(stripped, 1, dpi=100)
        assert img.shape[2] == 3 and int((img < 100).sum()) > 500
        assert stripped.read_bytes() == before  # 原 PDF 不被修改
        out_dir = tmp_path / "pages"
        out_paths = pdf.render_pages(stripped, out_dir, dpi=72)
        assert len(out_paths) == 1 and out_paths[0].stat().st_size > 0

        # 找不到仿宋字体时安全回退到原有渲染，不报错且不生成替换副本
        monkeypatch.setattr(pdf, "fangsong_font_path", lambda: None)
        pdf._fangsong_render_pdf.cache_clear()
        assert pdf._fangsong_pdf_bytes(stripped) is None
        fallback = pdf.render_page(stripped, 1, dpi=100)
        assert fallback.shape == img.shape
    finally:
        pdf._fangsong_render_pdf.cache_clear()


def test_render_pages_writes_jpegs_for_all_pages(tmp_path):
    path = tmp_path / "three.pdf"
    _text_pdf(path, [EN_PAGE, EN_PAGE, EN_PAGE])
    out = tmp_path / "pages"
    paths = pdf.render_pages(path, out, dpi=150)
    assert [p.name for p in paths] == ["page_001.jpg", "page_002.jpg", "page_003.jpg"]
    assert all(p.is_file() and p.stat().st_size > 0 for p in paths)
    with Image.open(paths[2]) as im:
        assert im.format == "JPEG" and im.size == (1241, 1754)
    assert pdf.render_pages(path, tmp_path / "sel", dpi=72, indices=[3, 1]) == [
        tmp_path / "sel" / "page_001.jpg",
        tmp_path / "sel" / "page_003.jpg",
    ]
    with pytest.raises(IndexError):
        pdf.render_pages(path, tmp_path / "bad", indices=[4])
    with pytest.raises(IndexError):
        pdf.render_page(path, 0)


# ---- 抽样比对 ----


def _lines(*items: tuple[str, list[float]]) -> list[pdf.TextLine]:
    return [pdf.TextLine(text=text, bbox=bbox) for text, bbox in items]


def test_verify_text_layer_similarity():
    image = np.zeros((1000, 700, 3), dtype=np.uint8)
    lines = _lines(
        ("患者姓名：张三", [0.10, 0.100, 0.30, 0.120]),
        ("性别：女", [0.50, 0.100, 0.65, 0.120]),
        ("入院日期：2026-11-28", [0.10, 0.200, 0.50, 0.220]),
    )
    same = _FakeBackend(
        [
            pdf.TextLine("患者姓名：张三", [0.09, 0.09, 0.31, 0.13]),
            pdf.TextLine("性别:女", [0.49, 0.09, 0.66, 0.13]),  # OCR 把全角冒号认成半角，NFKC 后相同
            pdf.TextLine("入院日期：2026-11-28", [0.09, 0.19, 0.51, 0.23]),
        ]
    )
    score = pdf.verify_text_layer(image, lines, same)
    assert score == pytest.approx(1.0) and same.calls == 1  # 整页只 OCR 一次
    other = _FakeBackend([pdf.TextLine("完全不同的内容", [0.1, 0.1, 0.3, 0.12]), pdf.TextLine("另一段文字", [0.1, 0.2, 0.3, 0.22])])
    assert pdf.verify_text_layer(image, lines, other) < 0.2
    assert pdf.verify_text_layer(image, lines, _FakeBackend([])) is None  # OCR 无结果：无法比对
    assert pdf.verify_text_layer(image, lines, None) is None
    assert pdf.verify_text_layer(image, _lines(("12", [0.1, 0.1, 0.2, 0.12])), same) is None  # 没有可比对的行
    assert pdf.verify_text_layer(image, lines, same, sample=1) == pytest.approx(1.0)

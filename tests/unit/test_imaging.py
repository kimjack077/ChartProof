"""图像处理测试：预处理、区域判读、曲线读数。全部使用合成图像（numpy/OpenCV/PIL 画出），不依赖真实照片。"""

from __future__ import annotations

import cv2
import numpy as np
import pytest
from PIL import Image

from chartproof.core.imaging import (
    Transform,
    checkbox_state,
    crop_borders,
    crop_region,
    deskew,
    enhance_for_ocr,
    estimate_blur,
    estimate_noise_ratio,
    estimate_skew,
    image_dpi_hint,
    ink_ratio,
    load_image,
    make_thumbnail,
    read_curve_points,
    rotate,
    save_jpeg,
    signature_present,
    signature_similarity,
    split_double_page,
    to_gray,
)


# ------------------------------------------------------------------ 合成图辅助
def blank(w: int, h: int, value: int = 255) -> np.ndarray:
    """白底灰度图。"""
    return np.full((h, w), value, np.uint8)


def ink_bbox(img: np.ndarray) -> list[float]:
    """暗像素的归一化外接框。"""
    ys, xs = np.nonzero(to_gray(img) < 128)
    h, w = img.shape[:2]
    return [xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h]


def draw_box(img: np.ndarray, x: int, y: int, size: int, thickness: int = 1) -> None:
    cv2.rectangle(img, (x, y), (x + size, y + size), 0, thickness)


def draw_tick(img: np.ndarray, pts: list[tuple[int, int]], thickness: int) -> None:
    cv2.polylines(img, [np.array(pts, np.int32)], False, 0, thickness)


def draw_mark(img: np.ndarray, kind: str, x: int, y: int, size: int) -> None:
    """在 (x, y) 处的 size×size 方框位置画各种勾选记号。"""
    cx, cy = x + size // 2, y + size // 2
    if kind == "check":  # ✓
        draw_tick(img, [(x + 8, cy), (cx - 2, y + size - 10), (x + size - 6, y + 8)], 3)
    elif kind == "heavy":  # ✔ 粗勾
        draw_tick(img, [(x + 6, cy + 2), (cx - 3, y + size - 7), (x + size - 5, y + 6)], 5)
    elif kind == "sqrt":  # √
        draw_tick(img, [(x + 9, cy + 2), (cx - 1, y + size - 9), (x + size - 7, y + 7)], 3)
    elif kind == "cross":  # ×
        cv2.line(img, (x + 9, y + 9), (x + size - 9, y + size - 9), 0, 3)
        cv2.line(img, (x + 9, y + size - 9), (x + size - 9, y + 9), 0, 3)
    elif kind == "disc":  # ●
        cv2.circle(img, (cx, cy), size // 2 - 9, 0, -1)
    elif kind == "square":  # ■
        cv2.rectangle(img, (x + 10, y + 10), (x + size - 10, y + size - 10), 0, -1)
    elif kind == "hand":  # 手写勾：出头、较粗
        draw_tick(img, [(x + 5, cy + 4), (cx - 2, y + size - 4), (x + size - 3, y + 4)], 4)


def pseudo_text(img: np.ndarray, x: int, y: int, width: int, lines: int, seed: int, height: int = 12, gap: int = 8) -> None:
    """画几行像文字的短笔画（直接写 0，只适用于灰度图）。"""
    rng = np.random.default_rng(seed)
    for i in range(lines):
        y0 = y + i * (height + gap)
        for k in range(width // 7):
            x0 = x + k * 7 + int(rng.integers(0, 2))
            length = int(rng.integers(height // 2, height + 1))
            cv2.line(img, (x0, y0 + height - length), (x0 + int(rng.integers(0, 3)), y0 + height - 1), 0, 2)


def scribble(w: int = 150, h: int = 44, seed: int = 0, thickness: int = 2) -> np.ndarray:
    """类签名的涂鸦：几条带随机谐波的曲线。同 seed 形状相同，不同 seed 形状明显不同。"""
    rng = np.random.default_rng(seed)
    img = blank(w, h)
    xs = np.arange(6, w - 6)
    for _ in range(4):
        amp1, amp2 = rng.uniform(0.2, 0.45) * h, rng.uniform(0.05, 0.2) * h
        f1, f2 = rng.uniform(0.8, 2.0), rng.uniform(2.0, 5.0)
        p1, p2 = rng.uniform(0, 2 * np.pi, 2)
        ys = rng.uniform(0.3, 0.7) * h + amp1 * np.sin(xs / w * f1 * 2 * np.pi + p1) + amp2 * np.sin(xs / w * f2 * 2 * np.pi + p2)
        pts = np.stack([xs, np.clip(ys, 2, h - 3)], 1).astype(np.int32)
        cv2.polylines(img, [pts], False, 0, thickness)
    return img


def add_salt(img: np.ndarray, density: float, seed: int) -> np.ndarray:
    """随机撒黑点，模拟扫描噪声。"""
    out = img.copy()
    out[np.random.default_rng(seed).random(img.shape) < density] = 0
    return out


def noisy(img: np.ndarray, seed: int, density: float = 0.015) -> np.ndarray:
    """撒黑点再轻微模糊，模拟扫描噪声底。"""
    return cv2.GaussianBlur(add_salt(img, density, seed), (0, 0), 1.5)


def blotchy(img: np.ndarray, seed: int, count: int, radius: int = 2, value: int = 150) -> np.ndarray:
    """均匀撒浅灰小圆斑，模拟成块的污点、透印（区别于细小的扫描噪点）。"""
    out = img.copy()
    rng = np.random.default_rng(seed)
    h, w = out.shape
    for _ in range(count):
        cv2.circle(out, (int(rng.integers(0, w)), int(rng.integers(0, h))), radius, value, -1)
    return out


def broken_lines(img: np.ndarray, seed: int, grey: int = 175) -> np.ndarray:
    """表格线断成的小段（1 像素粗的浅灰线，段间有缺口）加零星残点，模拟翻拍照片里空签名格的线头。"""
    out = img.copy()
    h, w = out.shape
    rng = np.random.default_rng(seed)
    for y in (1, h // 2, h - 2):
        x = 0
        while x < w:
            length = int(rng.integers(5, 30))
            cv2.line(out, (x, y), (min(w - 1, x + length), y), grey, 1)
            x += length + int(rng.integers(2, 15))
    for _ in range(max(5, w // 5)):
        out[int(rng.integers(0, h)), int(rng.integers(0, w))] = 200
    return out


def paste(dst: np.ndarray, src: np.ndarray, x: int, y: int) -> np.ndarray:
    region = dst[y : y + src.shape[0], x : x + src.shape[1]]
    np.minimum(region, src, out=region)
    return dst


def text_page(w: int = 400, h: int = 300, seed: int = 0, lines: int = 12) -> np.ndarray:
    """整页文字行（供去歪斜、裁边用）；lines 少时下方留白。"""
    img = blank(w, h)
    pseudo_text(img, 30, 20, w - 60, lines, seed)
    return img


# 曲线图：区域 [0.2, 0.08, 0.9, 0.83]；横线在 40..320 每 40 像素一条，自上而下对应 42..28；每 1 度 20 像素
CHART_BBOX = [0.2, 0.08, 0.9, 0.83]
CHART_VALUES = [42, 40, 38, 36, 34, 32, 30, 28]
CHART_YP = [(40 + 40 * k + 0.5) / 400 for k in range(8)]  # 各刻度线的归一化页面 y
POINT_VALUES = [36.5, 37.0, 36.0, 38.5, 37.5, 39.0, 36.5]
POINT_XY = [(x, round(40 + (42 - v) * 20)) for x, v in zip([150, 180, 210, 240, 270, 300, 330], POINT_VALUES, strict=True)]
COLOURS = {"red": (0, 0, 255), "blue": (255, 0, 0), "black": (0, 0, 0)}


def make_chart(kinds: list[str], *, lw: int = 1, colour: str = "red", grid: bool = True, dot_r: int = 4) -> np.ndarray:
    """合成体温单网格：黑色表格线 + 彩色打点（dot=实心点，x=×，ring=○）+ 细连线。"""
    img = np.full((400, 600, 3), 255, np.uint8)
    if grid:
        for r in range(40, 321, 40):
            cv2.line(img, (120, r), (540, r), (0, 0, 0), 1)
        for c in range(120, 541, 30):
            cv2.line(img, (c, 40), (c, 320), (0, 0, 0), 1)
    c = COLOURS[colour]
    if lw:
        for (x0, y0), (x1, y1) in zip(POINT_XY[:-1], POINT_XY[1:], strict=True):
            cv2.line(img, (x0, y0), (x1, y1), c, lw)
    for (x, y), kind in zip(POINT_XY, kinds, strict=False):
        if kind == "dot":
            cv2.circle(img, (x, y), dot_r, c, -1)
        elif kind == "x":
            cv2.line(img, (x - 5, y - 5), (x + 5, y + 5), c, 2)
            cv2.line(img, (x - 5, y + 5), (x + 5, y - 5), c, 2)
        elif kind == "ring":
            cv2.circle(img, (x, y), 5, c, 1)
    return img


def assert_values(points, expected: list[float], tol: float = 0.1) -> None:
    assert [round(p.value, 2) for p in points] == pytest.approx(expected, abs=tol)
    assert all(p.x < q.x for p, q in zip(points, points[1:], strict=False))  # 按 x 排序


# ------------------------------------------------------------------ crop_region / ink_ratio
def test_crop_region_matches_slice_and_handles_bounds():
    img = np.arange(60 * 100, dtype=np.uint8).reshape(60, 100)
    crop = crop_region(img, [0.25, 0.5, 0.75, 0.75])
    assert crop.shape == (15, 50)
    np.testing.assert_array_equal(crop, img[30:45, 25:75])
    assert crop_region(img, [-0.5, -0.5, 1.5, 1.5]).shape == (60, 100)  # 越界收敛
    assert crop_region(img, [0.5, 0.5, 0.5, 0.5]).shape == (1, 1)  # 至少 1×1
    assert crop_region(img, [0.75, 0.25, 0.25, 0.5]).shape == (15, 50)  # 坐标颠倒自动交换
    crop[0, 0] = 0
    assert img[30, 25] != 0  # 返回的是拷贝
    assert crop_region(np.zeros((10, 20, 3), np.uint8), [0.5, 0.5, 1.0, 1.0]).shape == (5, 10, 3)


def test_crop_region_rejects_bad_input():
    with pytest.raises(ValueError):
        crop_region(np.zeros((0, 0), np.uint8), [0, 0, 1, 1])
    with pytest.raises(ValueError):
        crop_region(np.zeros((10, 20), np.uint8), [0, 0, 1])


def test_ink_ratio_monotonic_and_colour_equivalent():
    assert ink_ratio(blank(120, 80)) == 0.0
    assert ink_ratio(np.zeros((0, 0), np.uint8)) == 0.0
    few, many = blank(120, 80), blank(120, 80)
    cv2.line(few, (10, 20), (110, 20), 0, 2)
    for y in range(10, 70, 10):
        cv2.line(many, (10, y), (110, y), 0, 2)
    assert 0 < ink_ratio(few) < ink_ratio(many) < 1
    bgr = np.repeat(many[:, :, None], 3, axis=2)
    assert ink_ratio(bgr) == pytest.approx(ink_ratio(many))


# ------------------------------------------------------------------ 勾选框
@pytest.mark.parametrize("kind", ["check", "heavy", "sqrt", "cross", "disc", "square", "hand"])
@pytest.mark.parametrize("size", [36, 44])
def test_checkbox_marks_are_checked(kind, size):
    img = blank(120, 80)
    draw_box(img, 40, 20, size)
    draw_mark(img, kind, 40, 20, size)
    state, info = checkbox_state(img)
    assert state is True
    assert info["box_found"] is True
    assert info["ink_ratio"] > 0.14
    assert info["box"] == [40, 20, 40 + size + 1, 20 + size + 1]


def test_checkbox_empty_and_uncertain():
    img = blank(120, 80)
    draw_box(img, 40, 20, 40)
    state, info = checkbox_state(img)
    assert state is False
    assert info["ink_ratio"] < 0.09
    cv2.circle(img, (60, 40), 5, 0, -1)  # 一个小圆点：墨迹落在不确定带
    state, info = checkbox_state(img)
    assert state is None
    assert 0.09 <= info["ink_ratio"] <= 0.14


def test_checkbox_thin_tick_is_not_called_empty():
    """很细的 ✓ 墨迹不到 0.09，但连成一笔：不判空，记为无法判定。"""
    img = blank(120, 80)
    draw_box(img, 40, 20, 40)
    draw_tick(img, [(49, 42), (59, 51), (72, 28)], 1)
    state, info = checkbox_state(img)
    assert state is None
    assert info["ink_ratio"] < 0.09
    assert "细" in info["reason"]


def test_checkbox_without_box():
    img = blank(120, 80)
    draw_mark(img, "square", 30, 20, 60)  # 实心 ■：本身就是闭合方块，内部全是墨
    state, info = checkbox_state(img)
    assert state is True and info["ink_ratio"] > 0.5
    assert checkbox_state(blank(120, 80))[0] is False
    bare = blank(40, 40)  # 没有方框、占满区域的一个粗勾：按整个区域的墨迹占比判已勾
    draw_tick(bare, [(6, 20), (18, 32), (34, 6)], 4)
    state, info = checkbox_state(bare)
    assert state is True and info["box_found"] is False and info["box"] is None
    img = blank(160, 80)
    pseudo_text(img, 20, 30, 100, 1, seed=1)  # 像文字：不硬判
    state, info = checkbox_state(img)
    assert state is None
    assert info["box_found"] is False
    assert info["box"] is None and info["reason"]
    assert checkbox_state(np.zeros((0, 0), np.uint8))[0] is None


# ------------------------------------------------------------------ 签名
def test_signature_present_clean_and_noisy():
    sig = scribble(seed=3)
    state, info = signature_present(sig)
    assert state is True
    assert info["ink_ratio"] >= info["threshold"] > 0
    assert signature_present(blank(*sig.shape))[0] is False

    page = noisy(paste(blank(400, 300), sig, 40, 40), seed=5)
    noise = estimate_noise_ratio(page)
    assert noise < 0.002  # 扫描噪点很细，不算墨迹
    assert signature_present(noisy(sig, seed=6), noise)[0] is True
    for seed in (7, 8, 9):
        state, info = signature_present(noisy(blank(*sig.shape), seed=seed), noise)
        assert state is False
        assert info["ink_ratio"] < 0.6 * info["threshold"]

    heavy = estimate_noise_ratio(blotchy(text_page(lines=6), seed=5, count=400))  # 污点多的页：噪声底抬高阈值
    assert signature_present(blotchy(sig, seed=7, count=20), heavy)[0] is True
    state, info = signature_present(blotchy(blank(*sig.shape), seed=7, count=20), heavy)
    assert state is not True and info["ink_ratio"] < info["threshold"]


def test_signature_present_ignores_broken_line_fragments():
    """空签名格里断成小段的浅淡表格线、残点不算签名；带线头的签名照常判有，相似度也不受影响。"""
    cell = broken_lines(blank(140, 50), seed=11)
    state, info = signature_present(cell)
    assert state is False
    assert info["ink_ratio"] < 0.6 * info["threshold"]
    assert ink_ratio(cell) > 2 * info["threshold"]  # 不去线头的话，这些残片的墨迹占比足以误判成有签名

    signed = paste(cell, scribble(seed=3, w=120, h=36), 10, 7)
    state, info = signature_present(signed)
    assert state is True
    assert info["ink_ratio"] >= 2 * info["threshold"]
    # 同一笔迹贴进带线头的格子里再比对：背景残片与裁切差会拉低一点相似度（实测 ≈0.89），
    # 不同笔迹实测 ≤0.53，阈值 0.8 仍有足够区分度
    assert signature_similarity(signed, scribble(seed=3, w=120, h=36)) > 0.8


def test_signature_present_underline_is_not_a_signature():
    img = blank(160, 60)
    cv2.line(img, (5, 50), (155, 50), 0, 1)  # 印刷下划线
    cv2.line(img, (5, 5), (5, 55), 0, 1)  # 左边框
    state, info = signature_present(img)
    assert state is False
    assert info["ink_ratio"] < 0.01


def test_signature_present_uncertain_band_and_info():
    img = blank(160, 60)
    cv2.line(img, (20, 20), (34, 40), 0, 1)  # 很淡的一点痕迹：落在 0.6·threshold ~ threshold 之间
    state, info = signature_present(img)
    assert state is None
    assert 0.6 * info["threshold"] <= info["ink_ratio"] < info["threshold"]
    assert info["noise_ratio"] == pytest.approx(0.004)
    assert signature_present(np.zeros((0, 0), np.uint8))[0] is None


def test_estimate_noise_ratio_tracks_noise():
    assert estimate_noise_ratio(np.zeros((0, 0), np.uint8)) == 0.0
    half = text_page(lines=6)  # 上半页有字、下半页空白：噪声底应接近空白处而不是文字处
    clean = estimate_noise_ratio(half)
    assert clean < 0.002
    assert estimate_noise_ratio(noisy(half, seed=5)) < 0.002  # 细小的扫描噪点不算墨迹
    light, heavy = (estimate_noise_ratio(blotchy(half, seed=5, count=n)) for n in (60, 400))
    assert clean < light < heavy < 0.2  # 成块的污点算墨迹，噪声底随污点密度上升


def test_signature_similarity_same_and_different():
    a = scribble(seed=3)
    assert signature_similarity(a, a.copy()) > 0.9
    assert signature_similarity(a, paste(blank(220, 100), scribble(seed=3), 40, 28)) > 0.9  # 同一签名、不同留白和位置
    assert signature_similarity(scribble(seed=3), scribble(seed=9)) < 0.6
    assert signature_similarity(scribble(seed=3), scribble(seed=21)) < 0.6
    assert signature_similarity(scribble(seed=3), scribble(seed=3, thickness=3)) > 0.75  # 笔画粗细略有差别


def test_signature_similarity_returns_none_when_not_comparable():
    sig = scribble(seed=3)
    assert signature_similarity(blank(40, 40), sig) is None
    assert signature_similarity(np.zeros((0, 0), np.uint8), sig) is None
    assert signature_similarity(np.full((1, 1), 255, np.uint8), sig) is None
    tiny = blank(20, 20)
    cv2.line(tiny, (5, 5), (9, 9), 0, 1)  # 墨迹不足 30 像素且外接框不到 8×8
    assert signature_similarity(tiny, sig) is None
    assert signature_similarity(np.full((3, 5), 255, np.uint8), np.full((5, 3), 255, np.uint8)) is None


# ------------------------------------------------------------------ Transform / rotate
@pytest.mark.parametrize("degrees", [0, 90, 180, 270])
def test_transform_rotate_then_crop_maps_back(degrees):
    img = blank(100, 60)
    cv2.rectangle(img, (45, 26), (54, 33), 0, -1)  # 标记放在图心，旋转后仍落在裁剪框内
    original = ink_bbox(img)
    box = (0.2, 0.3, 0.7, 0.8)
    work = crop_region(rotate(img, degrees), box)
    transform = Transform(rotation=degrees, crop=box)
    mapped = transform.to_original(ink_bbox(work))
    assert mapped == pytest.approx(original, abs=0.03)
    assert transform.to_working(mapped) == pytest.approx(ink_bbox(work), abs=1e-9)  # 往返一致


@pytest.mark.parametrize("degrees", [0, 90, 180, 270])
def test_transform_crop_then_rotate_maps_back(degrees):
    img = blank(100, 60)
    cv2.rectangle(img, (50, 30), (74, 49), 0, -1)
    original = ink_bbox(img)
    box = (0.3, 0.2, 0.9, 0.9)
    work = rotate(crop_region(img, box), degrees)
    transform = Transform.from_crop_then_rotate(box, degrees)
    assert transform.to_original(ink_bbox(work)) == pytest.approx(original, abs=0.03)
    assert transform.to_working(original) == pytest.approx(ink_bbox(work), abs=0.03)


def test_transform_defaults_and_validation():
    assert Transform().to_original([0.1, 0.2, 0.3, 0.4]) == [0.1, 0.2, 0.3, 0.4]
    with pytest.raises(ValueError):
        Transform(rotation=45).to_original([0, 0, 1, 1])


def test_rotate_quarter_turns_and_free_angle():
    img = np.arange(60 * 100, dtype=np.uint8).reshape(60, 100)
    assert rotate(img, 0) is not img
    np.testing.assert_array_equal(rotate(img, 0), img)
    np.testing.assert_array_equal(rotate(img, 90), np.ascontiguousarray(np.rot90(img, -1)))
    np.testing.assert_array_equal(rotate(img, 180), np.ascontiguousarray(np.rot90(img, 2)))
    np.testing.assert_array_equal(rotate(img, 270), np.ascontiguousarray(np.rot90(img, 1)))
    assert rotate(np.zeros((60, 100, 3), np.uint8), 90).shape == (100, 60, 3)
    text = text_page()
    out = rotate(text, 30)
    assert out.shape[0] > 300 and out.shape[1] > 400  # 画布扩大，保留整幅
    assert out[0].min() == 255 and out[-1].min() == 255  # 空出部分填白
    assert np.count_nonzero(out < 128) >= 0.8 * np.count_nonzero(text < 128)  # 内容都在


# ------------------------------------------------------------------ 读图 / 写图 / 缩略图
def test_save_and_load_jpeg_with_chinese_name(tmp_path):
    img = np.full((30, 50, 3), 200, np.uint8)
    img[5:15, 5:15] = (0, 0, 255)
    path = save_jpeg(img, tmp_path / "子目录" / "签名 图样.jpg")
    assert path.exists() and path.is_file()
    loaded = load_image(path)
    assert loaded.shape == (30, 50, 3)
    assert np.abs(loaded[10, 10].astype(int) - [0, 0, 255]).max() <= 15  # BGR（允许 JPEG 误差）
    assert abs(int(loaded[25, 40, 0]) - 200) <= 12


def test_load_image_rejects_undecodable_file(tmp_path):
    bad = tmp_path / "坏文件.jpg"
    bad.write_bytes(b"not an image at all")
    with pytest.raises(ValueError, match="解码失败"):
        load_image(bad)
    with pytest.raises(ValueError, match="无法读取"):
        load_image(tmp_path / "不存在.jpg")


def test_load_image_max_side_and_thumbnail(tmp_path):
    img = np.full((400, 1000, 3), 255, np.uint8)
    img[:200] = 0
    loaded = load_image(save_jpeg(img, tmp_path / "大图.jpg"), max_side=250)
    assert loaded.shape[:2] == (100, 250)
    assert make_thumbnail(img, 400).shape[:2] == (160, 400)
    assert make_thumbnail(np.zeros((10, 20), np.uint8), 400).shape == (10, 20)


def test_load_image_applies_exif_orientation(tmp_path):
    img = np.zeros((20, 40, 3), np.uint8)
    img[:10] = 255  # 上半白
    exif = Image.Exif()
    exif[0x0112] = 6  # 需要顺时针转 90° 显示
    path = tmp_path / "方向.jpg"
    Image.fromarray(img).save(path, exif=exif)
    gray = to_gray(load_image(path))
    assert gray.shape == (40, 20)
    assert gray[:, 15:].mean() > 200 and gray[:, :5].mean() < 50  # 原来的上半变成右半


def test_load_image_alpha_and_16bit(tmp_path):
    rgba = np.zeros((20, 30, 4), np.uint8)
    rgba[5:15, 10:20] = (0, 0, 0, 255)  # 其余全透明
    png = tmp_path / "透明.png"
    Image.fromarray(rgba, "RGBA").save(png)
    loaded = load_image(png)
    assert loaded.shape == (20, 30, 3)
    assert loaded[2, 2].tolist() == [255, 255, 255]  # 透明处合成到白底
    assert loaded[10, 15].tolist() == [0, 0, 0]
    tif = tmp_path / "16位.tif"
    Image.fromarray(np.full((12, 16), 30000, np.uint16)).save(tif)
    loaded = load_image(tif)
    assert loaded.shape == (12, 16, 3)
    assert 100 < int(loaded[0, 0, 0]) < 130  # 30000/257 ≈ 117


def test_load_image_heic(tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")
    img = blank(48, 32)
    cv2.rectangle(img, (10, 10), (20, 20), 0, -1)
    path = tmp_path / "测试.heic"
    pillow_heif.from_pillow(Image.fromarray(img)).save(path, quality=80)
    loaded = load_image(path)
    assert loaded.shape == (32, 48, 3)
    assert to_gray(loaded)[15, 15] < 60


# ------------------------------------------------------------------ 裁边 / 去歪斜 / 增强 / 质量
def test_crop_borders_removes_desk_and_keeps_white_margins():
    img = np.full((300, 400), 60, np.uint8)  # 深色桌面
    img[30:270, 80:320] = 255  # 纸
    pseudo_text(img, 100, 50, 200, 8, seed=1)
    cropped, box = crop_borders(img)
    assert box is not None
    assert box == pytest.approx((0.191, 0.091, 0.809, 0.911), abs=0.01)  # 纸的边界外留 2 像素余量 + margin
    assert cropped.shape == (246, 248)
    white = text_page()
    cropped, box = crop_borders(white)
    assert box is None and cropped is white


def test_crop_borders_partial_strip_and_undefined_cases():
    img = text_page()
    img[:, :40] = 20  # 左侧一条黑边
    cropped, box = crop_borders(img)
    assert box is not None
    assert box[0] == pytest.approx(0.091, abs=0.01)
    assert box[1] == 0.0 and box[2] == 1.0 and box[3] == 1.0
    assert cropped.shape == (300, 364)
    solid, box = crop_borders(np.full((100, 100), 30, np.uint8))  # 整幅同色：无可裁
    assert box is None and solid.shape == (100, 100)
    tiny, box = crop_borders(np.full((4, 4), 30, np.uint8))
    assert box is None


def test_skew_estimation_and_deskew():
    text = text_page()
    assert estimate_skew(text) == pytest.approx(0.0, abs=0.2)
    tilted = rotate(text, 3.0)
    assert estimate_skew(tilted) == pytest.approx(3.0, abs=0.3)
    fixed, applied = deskew(tilted)
    assert applied == pytest.approx(-3.0, abs=0.3)
    assert estimate_skew(fixed) == pytest.approx(0.0, abs=0.3)
    same, angle = deskew(text)
    assert angle == 0.0 and same is text  # 角度很小原样返回
    assert estimate_skew(blank(100, 100)) == 0.0


def test_enhance_for_ocr_flattens_gradient_without_thickening_lines():
    w, h = 320, 200
    xs = np.linspace(0, 1, w, dtype=np.float32)
    bg = 170 + 85 * xs  # 左暗右亮
    img = np.repeat(bg[None, :], h, axis=0).astype(np.uint8)
    for x in range(20, w - 20, 40):
        img[60:120, x : x + 2] = (bg[x] - 120).astype(np.uint8)  # 深色文字笔画
    for y in (30, 170):
        img[y, :] = (bg - 45).astype(np.uint8)  # 浅色表格线：只比背景暗一点
    out = enhance_for_ocr(img)
    assert out.shape == (h, w) and out.dtype == np.uint8
    assert out[10, 5] >= 240 and out[10, w - 6] >= 240  # 两端背景都被拉平
    assert out[80, 21] < 90 and out[80, 261] < 150  # 文字仍然深（亮的一侧相对背景也明显更暗）
    column = out[:, 150] < 128
    assert not column[28] and not column[32]  # 浅线没有变粗
    assert out[30, 150] > 140  # 也没有被压成黑块
    tiny = np.full((6, 6), 200, np.uint8)
    np.testing.assert_array_equal(enhance_for_ocr(tiny), tiny)


def test_blur_and_dpi_hint():
    text = text_page()
    assert estimate_blur(text) > estimate_blur(cv2.GaussianBlur(text, (0, 0), 3.0)) > 0
    assert estimate_blur(np.zeros((4, 4), np.uint8)) == 0.0
    assert image_dpi_hint(np.zeros((600, 800, 3), np.uint8)) == (800, 600)


# ------------------------------------------------------------------ 双页
def test_split_double_page_finds_gutter_between_pages():
    img = np.full((300, 800), 50, np.uint8)  # 深色桌面
    for x0 in (40, 460):
        img[30:270, x0 : x0 + 340] = 255
        pseudo_text(img, x0 + 10, 40, 320, 12, seed=x0, height=12, gap=16)
    left, right, info = split_double_page(img)
    assert info["found"] is True
    assert info["gutter_x"] == pytest.approx(0.5, abs=0.03)
    assert left is not None and right is not None
    assert left.shape[0] == right.shape[0] == 300
    assert 300 < left.shape[1] < 400 and 300 < right.shape[1] < 400
    assert info["gutter"][0] < info["gutter_x"] < info["gutter"][1]


def test_split_double_page_white_background_with_wide_gap():
    img = np.full((300, 800), 255, np.uint8)
    pseudo_text(img, 40, 40, 320, 12, seed=1, height=12, gap=16)
    pseudo_text(img, 480, 40, 280, 12, seed=2, height=12, gap=16)  # 中间留 120 像素空白
    left, right, info = split_double_page(img)
    assert info["found"] is True
    assert info["gutter_x"] == pytest.approx(0.52, abs=0.05)


def test_split_double_page_rejects_single_page():
    img = np.full((300, 800), 255, np.uint8)
    pseudo_text(img, 40, 40, 720, 12, seed=1, height=12, gap=16)
    left, right, info = split_double_page(img)
    assert left is None and right is None
    assert info["found"] is False and info["gutter_x"] is None and info["reason"]
    assert split_double_page(np.full((400, 300), 255, np.uint8))[2]["found"] is False  # 竖长图
    assert split_double_page(np.full((100, 800), 255, np.uint8))[2]["found"] is False  # 空白图


# ------------------------------------------------------------------ 曲线读数
def test_curve_points_auto_scale_with_joined_dots():
    points, info = read_curve_points(make_chart(["dot"] * 7, lw=2), CHART_BBOX, y_values=CHART_VALUES)
    assert info["n_points"] == 7 and info["notes"] == []
    assert_values(points, POINT_VALUES)
    assert info["y_axis"]["source"] == "auto"
    assert info["y_axis"]["y_pixels"] == pytest.approx(CHART_YP, abs=0.002)
    for p, (x, y) in zip(points, POINT_XY, strict=True):
        assert p.x == pytest.approx((x + 0.5) / 600, abs=0.004)
        assert p.y == pytest.approx((y + 0.5) / 400, abs=0.004)
        assert p.bbox[0] <= p.x <= p.bbox[2] and p.bbox[1] <= p.y <= p.bbox[3]
        assert 0 < p.confidence <= 1


@pytest.mark.parametrize("colour", ["red", "blue", "black"])
def test_curve_points_explicit_scale_and_colours(colour):
    img = make_chart(["dot"] * 7, lw=1, colour=colour)
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES, y_pixels=CHART_YP, color=colour)
    assert_values(points, POINT_VALUES)
    assert info["y_axis"]["source"] == "given"


@pytest.mark.parametrize("kind", ["x", "ring"])
def test_curve_points_crosses_and_rings_joined_by_lines(kind):
    img = make_chart([kind] * 7, lw=1, colour="blue", grid=False)
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES, y_pixels=CHART_YP, color="blue")
    assert_values(points, POINT_VALUES)
    assert info["n_points"] == 7


def test_curve_points_without_joining_lines():
    img = make_chart(["dot", "x", "ring"] * 3, lw=0, colour="black", grid=False)
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES, y_pixels=CHART_YP, color="black", join_lines=False)
    assert_values(points, POINT_VALUES)
    assert info["n_points"] == 7


def test_curve_points_mixed_marks():
    points, _ = read_curve_points(make_chart(["dot", "x", "ring"] * 3, lw=2), CHART_BBOX, y_values=CHART_VALUES)
    assert_values(points, POINT_VALUES)


def test_curve_points_none_and_mismatch():
    img = make_chart([], lw=0)
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES)
    assert points == [] and info["n_points"] == 0
    assert info["y_axis"]["source"] == "auto"
    points, info = read_curve_points(img, CHART_BBOX, y_values=[42, 36, 30])  # 3 个刻度值对不上 8 条线
    assert points == [] and any("对不上" in n for n in info["notes"])
    points, info = read_curve_points(make_chart(["dot"] * 7, grid=False), CHART_BBOX, y_values=[42])
    assert points == [] and any("2 个刻度" in n for n in info["notes"])


def test_curve_points_fine_grid_and_extrapolation():
    img = make_chart([], lw=1, grid=False)  # 先画连线
    for r in range(40, 321, 20):  # 每 0.5 度一条细线：15 条线对 8 个刻度值
        cv2.line(img, (120, r), (540, r), (0, 0, 0), 1)
    for x, y in POINT_XY:  # 再画点（点盖在表格线上）
        cv2.circle(img, (x, y), 4, COLOURS["red"], -1)
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES)
    assert_values(points, POINT_VALUES)
    cv2.circle(img, (380, 36), 4, COLOURS["red"], -1)  # 最高刻度线（42 度，第 40 行）之上
    points, info = read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES)
    assert points[-1].value == pytest.approx(42.2, abs=0.1)
    assert points[-1].confidence < 0.7
    assert any("超出刻度范围" in n for n in info["notes"])


def test_curve_points_input_validation():
    img = make_chart(["dot"] * 7, lw=1)
    with pytest.raises(ValueError):
        read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES, y_pixels=CHART_YP[:3])
    with pytest.raises(ValueError):
        read_curve_points(img, CHART_BBOX, y_values=[42, 36], y_pixels=[0.2, 0.2])
    with pytest.raises(ValueError, match="不支持的颜色"):
        read_curve_points(img, CHART_BBOX, y_values=CHART_VALUES, y_pixels=CHART_YP, color="green")

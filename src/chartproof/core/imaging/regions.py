"""区域判读：按归一化坐标裁剪、墨迹占比、勾选框、签名区域判空、签名图样相似度、双页拆分。

判读结果都带“无法判定”（None）一档，交由上层转人工复核。全部基于自适应二值化，以适应屏幕翻拍照片的摩尔纹和光照不均；
签名相关的判读先做高斯平滑压摩尔纹，再去掉印刷线和线头残片，只数签名笔画的墨迹。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import cv2
import numpy as np

from chartproof.core.imaging.preprocess import thin_ink, to_gray

_DEFAULT_NOISE = 0.004  # 未给噪声底时的保守内置值（干净扫描/照片空白处的墨迹占比）
_NOISE_BLOCK = 64  # 估计噪声底的小块边长（像素）
_NOISE_LOW_FRACTION = 0.2  # 先取墨迹占比最低的这一部分小块
_NOISE_SAME_LEVEL = 1.5  # 再把不超过上述水平 1.5 倍的小块视为同样的空白，一并计入

_CHECK_EMPTY = 0.09  # 方框内墨迹占比低于此判空
_CHECK_MARKED = 0.14  # 方框内墨迹占比高于此判已勾
_CHECK_SHRINK = 0.18  # 方框向内收缩比例，排除边框本身
_FALLBACK_EMPTY = 0.02  # 未找到方框时的后备阈值（不确定带更宽）
_FALLBACK_MARKED = 0.12

_SIM_MIN_INK = 30  # 参与相似度比较的最少墨迹像素
_SIM_MIN_SIDE = 8  # 参与相似度比较的最小墨迹外接框边长
_SIM_SIZE = 96  # 签名墨迹等比缩放后的长边
_SIM_CANVAS = 128  # 比对画布边长（四周留出平移搜索的余量）
_SIM_SHIFT = 4  # 平移搜索半径（像素）
_SIM_GRID = 6  # 密度网格边长（格数）

_SIGMA = 2.0  # 签名判读前的高斯平滑：压低屏幕翻拍照片的摩尔纹；签名笔画较粗，平滑后仍明显暗于局部背景
_MIN_STROKE = 4  # 签名笔画经上述平滑、二值化后的最细宽度（像素）：更细的连通块只可能是表格线断成的小段、残点


# ------------------------------------------------------------------ 基础
def _pixel_bounds(img: np.ndarray, bbox: Sequence[float]) -> tuple[int, int, int, int]:
    """归一化 bbox → 像素区间 [x1, y1, x2, y2)（右下开区间），收敛到图像范围且至少 1 像素；坐标颠倒时自动交换。"""
    if len(bbox) != 4:
        raise ValueError(f"bbox 需要 4 个数 [x1, y1, x2, y2]，收到 {len(bbox)} 个")
    h, w = img.shape[:2]
    if h == 0 or w == 0:
        raise ValueError("图像为空，无法裁剪")
    xa, xb = sorted((float(bbox[0]), float(bbox[2])))
    ya, yb = sorted((float(bbox[1]), float(bbox[3])))
    xa, xb = min(max(xa, 0.0), 1.0), min(max(xb, 0.0), 1.0)
    ya, yb = min(max(ya, 0.0), 1.0), min(max(yb, 0.0), 1.0)
    x1, x2 = min(int(np.floor(xa * w)), w - 1), max(int(np.ceil(xb * w)), 1)
    y1, y2 = min(int(np.floor(ya * h)), h - 1), max(int(np.ceil(yb * h)), 1)
    return x1, y1, max(x2, x1 + 1), max(y2, y1 + 1)


def crop_region(img: np.ndarray, bbox: Sequence[float]) -> np.ndarray:
    """按归一化坐标裁剪区域；越界部分收敛到图像范围，至少返回 1×1。返回拷贝。

    bbox 为 [x1, y1, x2, y2]（相对图宽/图高，原点左上）；x2 < x1 或 y2 < y1 时自动交换。
    """
    x1, y1, x2, y2 = _pixel_bounds(img, bbox)
    return img[y1:y2, x1:x2].copy()


def _ink(img: np.ndarray, block_size: int = 35, offset: float = 10.0) -> np.ndarray:
    """自适应二值化墨迹掩膜（0/255）；彩色先转灰度，空图返回空数组。"""
    gray = to_gray(img)
    if gray.size == 0:
        return np.zeros(gray.shape, np.uint8)
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, max(3, int(block_size) | 1), offset)


def _sig_ink(crop: np.ndarray) -> np.ndarray:
    """签名判读用的墨迹掩膜：先高斯平滑压低摩尔纹，再自适应二值化。"""
    gray = to_gray(crop)
    if gray.size == 0 or min(gray.shape) < 8:
        return _ink(crop)
    return _ink(cv2.GaussianBlur(gray, (0, 0), _SIGMA))


def ink_ratio(img: np.ndarray, *, block_size: int = 35, offset: float = 10.0) -> float:
    """自适应二值化后前景（墨迹）像素占比 0~1。彩色输入先转灰度。空图返回 0。"""
    if img.size == 0:
        return 0.0
    mask = _ink(img, block_size, offset)
    return float(np.count_nonzero(mask)) / mask.size


def _remove_lines(mask: np.ndarray) -> np.ndarray:
    """去掉贯穿墨迹范围的长直线（签名行的下划线、单元格边框），避免把印刷线当成墨迹。

    长度按墨迹外接框算而不是按裁剪区域算，同一个签名无论裁得松还是紧，结果都一样。
    """
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return mask
    lh = max(8, round(0.5 * (xs.max() - xs.min() + 1)))
    lv = max(8, round(0.5 * (ys.max() - ys.min() + 1)))
    lines = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, lh), np.uint8)) | cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((lv, 1), np.uint8)
    )
    return cv2.bitwise_and(mask, cv2.bitwise_not(lines))


def _drop_thin(mask: np.ndarray) -> np.ndarray:
    """去掉外接框短边不足 _MIN_STROKE 像素的连通块（表格线断成的小段、摩尔纹和噪点的残片）。

    真实照片里浅淡的表格线平滑、二值化后会断成 1~3 像素宽的小段，散在空签名格里；签名笔画平滑后的宽度至少 4 像素。
    斜向的细笔画外接框两个方向都不窄，不受影响。
    """
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return mask
    keep = np.zeros(n, bool)
    keep[1:] = np.minimum(stats[1:, cv2.CC_STAT_WIDTH], stats[1:, cv2.CC_STAT_HEIGHT]) >= _MIN_STROKE
    return np.where(keep[labels], mask, 0).astype(np.uint8)


def _signature_ink(crop: np.ndarray) -> np.ndarray:
    """签名墨迹：平滑二值化 → 去长线 → 去细直碎片。签名判空、相似度、噪声底统一用这一口径。"""
    return _drop_thin(_remove_lines(_sig_ink(crop)))


# ------------------------------------------------------------------ 勾选框
def _find_box(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """找最大的近似正方形闭合轮廓：宽高比 0.6~1.6、面积占外接矩形 ≥ 0.6、边长 ≥ 6 像素。"""
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    best, best_area = None, 0
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if min(w, h) < 6 or not 0.6 <= w / h <= 1.6:
            continue
        if cv2.contourArea(c) < 0.6 * w * h:
            continue
        if w * h > best_area:
            best, best_area = (x, y, w, h), w * h
    return best


def _looks_like_text(mask: np.ndarray) -> bool:
    """未找到方框时判断区域是否像文字：≥ 3 个高度相近的连通块，或墨迹过密（> 0.25）。"""
    if float(np.count_nonzero(mask)) / mask.size > 0.25:
        return True
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    comps = stats[1:] if n > 1 else np.zeros((0, 5), np.int32)
    comps = comps[comps[:, 4] >= 6]
    if len(comps) < 3:
        return False
    heights = comps[:, cv2.CC_STAT_HEIGHT]
    ref = float(np.median(heights))
    return bool(ref > 0 and np.count_nonzero(np.abs(heights - ref) <= 0.35 * ref) >= 3)


def _thin_mark(inner: np.ndarray) -> bool:
    """框内墨迹虽少，但连成一条贯穿大半个框的笔画（细的 ✓、√），不像散点噪声。"""
    total = int(np.count_nonzero(inner))
    if total == 0:
        return False
    n, _, stats, _ = cv2.connectedComponentsWithStats(inner, connectivity=8)
    big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    longest = max(int(stats[big, cv2.CC_STAT_WIDTH]), int(stats[big, cv2.CC_STAT_HEIGHT]))
    return longest >= 0.5 * max(inner.shape) and int(stats[big, cv2.CC_STAT_AREA]) >= 0.6 * total


def checkbox_state(crop: np.ndarray) -> tuple[bool | None, dict[str, Any]]:
    """勾选框判读：(True=已勾, False=空, None=无法判定), info dict。

    找区域内最大的近似正方形闭合轮廓作为方框，在方框向内收缩 18% 的范围内量墨迹：< 0.09 判空，> 0.14 判已勾，其间无法判定。
    例外：墨迹不到 0.09 但连成一条贯穿大半框的细笔画（高分辨率下的细 ✓、√）时不判空，记为无法判定并写 reason。
    info: box_found / ink_ratio / box=[x1, y1, x2, y2]（像素，右下开区间）/ reason（仅无法判定时）。
    未找到方框时的后备规则：区域像文字（≥ 3 个高度相近的连通块，或墨迹占比 > 0.25）→ None，不硬判；
    否则按整个区域的墨迹占比判读，不确定带更宽：< 0.02 判空，> 0.12 判已勾。实心块（■、●）也计入墨迹，不靠边框识别。
    """
    if crop.size == 0:
        return None, {"box_found": False, "ink_ratio": 0.0, "box": None, "reason": "区域为空"}
    gray = to_gray(crop)
    # 实心黑块内部没有局部对比度，自适应二值化会漏掉；补上“明显暗于纸面”的像素
    paper = int(np.percentile(gray, 90))
    mask = _ink(crop) | np.where(gray < 0.45 * paper, 255, 0).astype(np.uint8)
    box = _find_box(mask)
    if box is not None:
        x, y, w, h = box
        dx, dy = max(1, round(w * _CHECK_SHRINK)), max(1, round(h * _CHECK_SHRINK))
        inner = mask[y + dy : y + h - dy, x + dx : x + w - dx]
        ratio = float(np.count_nonzero(inner)) / inner.size
        info: dict[str, Any] = {"box_found": True, "ink_ratio": ratio, "box": [x, y, x + w, y + h]}
        if ratio >= _CHECK_EMPTY:
            return (True if ratio > _CHECK_MARKED else None), info
        if _thin_mark(inner):
            info["reason"] = "框内有一条很细的笔画，像细勾，无法确定"
            return None, info
        return False, info
    ratio = float(np.count_nonzero(mask)) / mask.size
    info: dict[str, Any] = {"box_found": False, "ink_ratio": ratio, "box": None}
    if _looks_like_text(mask):
        info["reason"] = "未找到方框，区域像文字"
        return None, info
    info["reason"] = "未找到方框，按整个区域的墨迹占比判读"
    return (True if ratio > _FALLBACK_MARKED else False if ratio < _FALLBACK_EMPTY else None), info


# ------------------------------------------------------------------ 签名
def estimate_noise_ratio(img: np.ndarray) -> float:
    """估计整页空白噪声底：把页面分成小块，取墨迹占比最低的一部分小块的中位数。

    先取最低的 20%，再把与之同一水平（≤ 1.5 倍）的小块一并计入，求中位数：页面既有空白又有文字时得到空白处的水准，
    整页均匀噪声时不会被“最干净的几块”拉低。墨迹按签名判读同样的方式量（先平滑再自适应二值化，不算细直的残片），
    可直接作为 signature_present 的 noise_ratio。屏幕翻拍照片的空白纸面平滑后几乎没有墨迹，结果常为 0，此时判空用的是 threshold 的下限。
    """
    if img.size == 0:
        return 0.0
    mask = _drop_thin(_sig_ink(img))
    h, w = mask.shape
    bs = max(4, min(_NOISE_BLOCK, min(h, w) // 4))  # 小图也至少分出 4×4 块
    blocks = cv2.resize((mask > 0).astype(np.float32), (-(-w // bs), -(-h // bs)), interpolation=cv2.INTER_AREA)  # 每块的平均墨迹占比
    lowest = np.sort(blocks.ravel())
    k = max(1, round(len(lowest) * _NOISE_LOW_FRACTION))
    level = float(np.median(lowest[:k]))
    return float(np.median(lowest[lowest <= _NOISE_SAME_LEVEL * level]))


def signature_present(crop: np.ndarray, noise_ratio: float | None = None) -> tuple[bool | None, dict[str, Any]]:
    """签名区域判空：(True=有签名, False=空, None=无法判定), info dict。

    先去掉贯穿区域的长直线（签名行常带印刷下划线，它本身不算签名）和又细又直的残片，再量墨迹占比，与同页噪声底比较：
    threshold = max(noise * 2.5, noise + 0.012, 0.004)；占比 ≥ threshold 判有，< 0.6 * threshold 判空，其间无法判定。
    noise_ratio 为同一页空白处的墨迹占比（estimate_noise_ratio），None 时用内置保守值。info: ink_ratio / noise_ratio / threshold。
    """
    noise = _DEFAULT_NOISE if noise_ratio is None else float(noise_ratio)
    threshold = max(noise * 2.5, noise + 0.012, 0.004)
    if crop.size == 0:
        return None, {"ink_ratio": 0.0, "noise_ratio": noise, "threshold": threshold, "reason": "区域为空"}
    ratio = float(np.count_nonzero(_signature_ink(crop))) / crop.shape[0] / crop.shape[1]
    state = True if ratio >= threshold else False if ratio < 0.6 * threshold else None
    return state, {"ink_ratio": ratio, "noise_ratio": noise, "threshold": threshold}


def _tight_crop(mask: np.ndarray) -> np.ndarray | None:
    """按墨迹外接框裁紧；墨迹太少或太小时返回 None。"""
    ys, xs = np.nonzero(mask)
    if len(xs) < _SIM_MIN_INK:
        return None
    x1, y1, x2, y2 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    if x2 - x1 < _SIM_MIN_SIDE or y2 - y1 < _SIM_MIN_SIDE:
        return None
    return mask[y1:y2, x1:x2]


def _fit(mask: np.ndarray) -> np.ndarray:
    """墨迹等比缩放到长边 96，居中放进 128×128 的浮点画布（0~1）。"""
    h, w = mask.shape
    scale = _SIM_SIZE / max(h, w)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    small = cv2.resize(mask.astype(np.float32) / 255.0, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    canvas = np.zeros((_SIM_CANVAS, _SIM_CANVAS), np.float32)
    x0, y0 = (_SIM_CANVAS - size[0]) // 2, (_SIM_CANVAS - size[1]) // 2
    canvas[y0 : y0 + size[1], x0 : x0 + size[0]] = small
    return canvas


def _dice(a: np.ndarray, b: np.ndarray) -> float:
    """模糊集 Dice 系数 2·Σmin(a,b) / (Σa + Σb)。"""
    total = float(a.sum() + b.sum())
    return 2.0 * float(np.minimum(a, b).sum()) / total if total > 0 else 0.0


def _grid_correlation(a: np.ndarray, b: np.ndarray) -> float:
    """粗网格墨迹密度的皮尔逊相关（衡量整体结构），无差异时记 0。"""
    ga = cv2.resize(a, (_SIM_GRID, _SIM_GRID), interpolation=cv2.INTER_AREA).ravel()
    gb = cv2.resize(b, (_SIM_GRID, _SIM_GRID), interpolation=cv2.INTER_AREA).ravel()
    if float(ga.std()) < 1e-6 or float(gb.std()) < 1e-6:
        return 0.0
    return float(np.corrcoef(ga, gb)[0, 1])


def signature_similarity(a: np.ndarray, b: np.ndarray) -> float | None:
    """两处签名区域的图样相似度 0~1（越大越像）。任一区域过小或墨迹过少无法比较时返回 None。

    做法：去线去残片、二值化、按墨迹外接框裁紧、各自等比缩放后居中对齐；取 ±4 像素平移搜索下的最佳 Dice 系数（权重 0.75）
    与 6×6 密度网格相关系数（权重 0.25）的加权和。电子签名的同一人图样近乎相同，应接近 1；不同人明显偏低。
    """
    if a.size == 0 or b.size == 0:
        return None
    ta, tb = _tight_crop(_signature_ink(a)), _tight_crop(_signature_ink(b))
    if ta is None or tb is None:
        return None
    ma, mb = _fit(ta), _fit(tb)
    best = 0.0
    for dx in range(-_SIM_SHIFT, _SIM_SHIFT + 1):
        for dy in range(-_SIM_SHIFT, _SIM_SHIFT + 1):
            best = max(best, _dice(np.roll(ma, (dy, dx), axis=(0, 1)), mb))
    return float(np.clip(0.75 * best + 0.25 * max(_grid_correlation(ma, mb), 0.0), 0.0, 1.0))


# ------------------------------------------------------------------ 双页
def split_double_page(img: np.ndarray) -> tuple[np.ndarray | None, np.ndarray | None, dict[str, Any]]:
    """一张图含左右并排两页时，检测中缝并拆成 (左页, 右页, info)。

    中缝 = 图像中部（30%~70%）墨迹列密度最低的一段低谷（两页内边距 + 间隔），两侧须都有足够内容。
    低谷里要有页面分界（桌面缝隙、页面阴影等非纸面竖条），或者足够宽（≥ 6% 图宽），才认定是两页；
    只有一两条空白竖列的单页不会被拆开。
    info: found / gutter_x（归一化中缝中心，未检出为 None）/ gutter（归一化 [x1, x2] 无内容带）/ reason。
    未检测到返回 (None, None, info)。拆出的两页可再各自调用 crop_borders。
    """
    h, w = img.shape[:2]
    info: dict[str, Any] = {"found": False, "gutter_x": None, "gutter": None, "reason": ""}

    def miss(reason: str) -> tuple[np.ndarray | None, np.ndarray | None, dict[str, Any]]:
        info["reason"] = reason
        return None, None, info

    if w < max(32, h):
        return miss("图像不是横向的，不按双页处理")
    scale = min(1.0, 1200.0 / w)
    sw, sh = max(32, round(w * scale)), max(32, round(h * scale))
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    gray = to_gray(small)
    # 列墨迹密度：只数细的暗结构（文字、表格线），大片桌面、边框不算；再做较宽的平滑，抹掉页边阴影线
    kernel = max(9, int(0.03 * sw)) | 1
    prof = cv2.blur(thin_ink(gray).mean(axis=0).reshape(1, -1), (kernel, 1)).ravel()
    level = float(np.median(prof))
    if level < 0.01:
        return miss("页面内容太少，不按双页处理")
    lo, hi = int(0.3 * sw), int(0.7 * sw)
    xs = lo + int(np.argmin(prof[lo:hi]))
    if prof[xs] > 0.3 * level:
        return miss("图像中部没有明显的空白低谷")
    x1, x2 = xs, xs
    while x1 > 0 and prof[x1 - 1] <= 0.5 * level:
        x1 -= 1
    while x2 < sw - 1 and prof[x2 + 1] <= 0.5 * level:
        x2 += 1
    paper = gray >= int(0.6 * np.percentile(gray, 95))  # 纸面：足够亮的像素
    has_separator = bool((paper[:, x1 : x2 + 1].mean(axis=0) < 0.6).any())  # 低谷里有非纸面的竖条
    if not has_separator and (x2 - x1 + 1) < 0.06 * sw:
        return miss("中部空白带太窄且没有页面分界，不像两页")
    margin = int(0.03 * sw)
    left = float(prof[int(0.05 * sw) : max(int(0.05 * sw) + 1, x1 - margin)].mean())
    right = float(prof[min(sw - 1, x2 + margin) : int(0.95 * sw)].mean())
    if min(left, right) < 0.5 * level:
        return miss("空白带一侧没有足够内容，不像两页")
    fx1, fx2 = x1 / sw, (x2 + 1) / sw
    px1, px2 = max(1, min(w - 1, round(fx1 * w))), max(1, min(w - 1, round(fx2 * w)))  # 两页都至少留 1 列
    info.update(found=True, gutter_x=(fx1 + fx2) / 2, gutter=(fx1, fx2))
    return img[:, :px1].copy(), img[:, px2:].copy(), info

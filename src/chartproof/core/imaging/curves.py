"""曲线网格读数：体温单等图表里按颜色打的点（. × ○）及其连线的识别与刻度换算。

打点比连线粗：按“局部粗细”提取点的核心（实心点直接得到；○ 先把空心补上；× 靠交叉处闭运算后变粗），
连线、同色表格线因为细而被排除。读数由点的纵坐标在相邻刻度线之间线性插值得到。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from chartproof.core.imaging.preprocess import thin_ink, to_gray
from chartproof.core.imaging.regions import _pixel_bounds, crop_region

# 各颜色的 HSV 范围（OpenCV 取值：H 0~179，S/V 0~255）
_HSV_RANGES: dict[str, tuple[tuple[tuple[int, int, int], tuple[int, int, int]], ...]] = {
    "red": (((0, 80, 70), (10, 255, 255)), ((170, 80, 70), (180, 255, 255))),
    "blue": (((95, 80, 90), (135, 255, 255)),),
}
_BLACK_V = 0.55  # black：暗于纸面（90 分位）的这一比例
_BLACK_S = 120  # black：饱和度上限，排除深蓝、深红等彩色线

_MIN_CORE_AREA = 4  # 核心最少像素数
_MIN_COMPACT = 0.45  # 团块短边/长边下限，太细长的是线
_MAX_BLOB_SHARE = 0.5  # 团块最长边不超过区域短边的一半
_CORE_MARGIN = 0.75  # 核心阈值 = 连线半宽 + 此余量
_LINE_MIN = 15  # 表格线开运算的最短长度（像素）
_PEAK_SHARE = 0.7  # 距离变换的峰至少达到最粗处的这一比例才算一个点
_CROSS, _CORNER = 2, 1  # 候选点周围斜臂的定性：交叉 / 拐角
_AXIS_TOL = np.deg2rad(20.0)  # 离坐标轴 20° 以内算“贴轴”的臂（表格线、近水平/竖直的连线）


@dataclass
class CurvePoint:
    x: float  # 归一化页面横坐标（质心）
    y: float
    bbox: list[float]  # 归一化小框 [x1, y1, x2, y2]
    value: float  # 读数（由 y 位置按刻度换算）
    confidence: float


# ------------------------------------------------------------------ 颜色
def _color_mask(crop: np.ndarray, color: str) -> np.ndarray:
    """按颜色取打点掩膜（0/1）：red/blue 用 HSV 范围，black 取暗且不鲜艳的像素。"""
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    if color == "black":
        paper = int(np.percentile(hsv[:, :, 2], 90))
        return ((hsv[:, :, 2] < _BLACK_V * paper) & (hsv[:, :, 1] <= _BLACK_S)).astype(np.uint8)
    ranges = _HSV_RANGES.get(color)
    if ranges is None:
        raise ValueError(f"不支持的颜色：{color}（可选 red / blue / black）")
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for lo, hi in ranges:
        mask |= cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
    return (mask > 0).astype(np.uint8)


def _drop_specks(mask: np.ndarray, min_area: int = 2) -> np.ndarray:
    """去掉面积 ≤ min_area 的孤立噪点。"""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return mask
    keep = np.zeros(n, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] > min_area
    return keep[labels].astype(np.uint8)


# ------------------------------------------------------------------ 去线取点
def _line_half_width(dist: np.ndarray, mask: np.ndarray) -> float:
    """由距离变换的生存曲线估计连线半宽：像素数随阈值“明显陡降”的最靠右一级。估计不出按 1 像素。"""
    edges = np.arange(0.5, 8.01, 0.5)
    hist, _ = np.histogram(dist[mask > 0], bins=edges)
    surv = np.concatenate([np.cumsum(hist[::-1])[::-1], [0]])  # surv[k] = 距离 ≥ edges[k] 的像素数
    drops = surv[:-1] - surv[1:]
    k_max = int(np.argmax(drops))
    if drops[k_max] < 10:
        return 1.0
    strong = np.where((drops >= max(10.0, 0.4 * drops[k_max])) & (surv[:-1] >= 10))[0]
    return float(edges[int(strong.max())])


def _elongated_pixels(cores: np.ndarray) -> np.ndarray:
    """细长连通块（线状）的像素。"""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cores, connectivity=8)
    bad = np.zeros(n, bool)
    for i in range(1, n):
        w, h = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
        if max(w, h) >= 12 and min(w, h) <= 0.35 * max(w, h):
            bad[i] = True
    return bad[labels]


def _line_pixels(cores: np.ndarray) -> np.ndarray:
    """核心里属于连线的像素：细长的连通块，或沿线散布的大量碎点（粗线的锯齿在阈值附近冒出来的）。"""
    bad = _elongated_pixels(cores)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cores, connectivity=8)
    if np.count_nonzero(stats[1:, cv2.CC_STAT_AREA] < _MIN_CORE_AREA) >= 8:
        bad |= (stats[:, cv2.CC_STAT_AREA] < _MIN_CORE_AREA)[labels]
    return bad > 0


def _has_blobs(cores: np.ndarray) -> bool:
    n, _, stats, _ = cv2.connectedComponentsWithStats(cores, connectivity=8)
    return bool(np.any(stats[1:, cv2.CC_STAT_AREA] >= _MIN_CORE_AREA))


def _thick_cores(dist: np.ndarray, t: float) -> tuple[np.ndarray, float]:
    """距离 ≥ t 的粗核心；若其中还混着连线像素（线比估计的粗），把阈值抬到刚好高过它再取。

    抬高后若一个像样的核心都不剩（点本身很小），就退回上一步，宁可多留几个碎点交给后面的面积筛选。
    """
    cores = (dist >= t).astype(np.uint8)
    for _ in range(5):
        lin = _line_pixels(cores)
        if not lin.any():
            break
        t_new = float(np.percentile(dist[lin], 95)) + 0.25
        if t_new < t + 0.2:
            break
        trial = (dist >= t_new).astype(np.uint8)
        if not _has_blobs(trial):
            break
        t, cores = t_new, trial
    return cores, t


def _fill_rings(mask: np.ndarray, thick: np.ndarray, half: float) -> np.ndarray:
    """○ 的空心补成实心：先去掉长的表格线（保护粗核心周围），再把小而紧凑的封闭空白填上。"""
    h, w = mask.shape
    k3 = np.ones((3, 3), np.uint8)
    lh, lv = max(_LINE_MIN, int(0.2 * w)), max(_LINE_MIN, int(0.2 * h))
    lines = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, lh), np.uint8)) | cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((lv, 1), np.uint8)
    )
    removed = lines & (1 - cv2.dilate(thick, k3))
    # 表格线穿过环时会连环上的点一起去掉，把环撕出缺口：上下两侧都是墨迹的被删像素属于环，补回来
    above, below = np.zeros_like(mask), np.zeros_like(mask)
    above[1:], below[:-1] = mask[:-1], mask[1:]
    removed &= ~(above & below)
    no_grid = mask & (1 - removed)
    n, labels, stats, _ = cv2.connectedComponentsWithStats((1 - no_grid).astype(np.uint8), connectivity=4)
    out = mask.copy()
    amax = max(80.0, 60.0 * half * half)
    for i in range(1, n):
        x, y, bw, bh, a = stats[i]
        inside = x > 0 and y > 0 and x + bw < w and y + bh < h  # 贴边的空白是背景，不是环内空心
        if inside and 4 <= a <= amax and a >= 0.4 * bw * bh and 0.33 <= bw / bh <= 3.0:  # 小环的空心本身就只占外接框四成多
            out[labels == i] = 1
    return out


def _off_axis_arms(mask: np.ndarray, cx: float, cy: float, r0: float, reach: float) -> list[float]:
    """找出从 (cx, cy) 伸出去的“斜向臂”的方向：以该点为圆心，取 r0~reach 环带内的墨迹连通段，每段按方向归类。

    贴坐标轴（±20° 内）的段来自表格线或近水平/竖直的连线，不返回；返回其余各段的中心角（弧度）。
    """
    h, w = mask.shape
    x1, y1 = max(0, int(cx - reach) - 1), max(0, int(cy - reach) - 1)
    x2, y2 = min(w, int(cx + reach) + 2), min(h, int(cy + reach) + 2)
    yy, xx = np.mgrid[y1:y2, x1:x2]
    d = np.hypot(xx - cx, yy - cy)
    ring = (mask[y1:y2, x1:x2] > 0) & (d >= r0) & (d <= reach)
    n, _, stats, cent = cv2.connectedComponentsWithStats(ring.astype(np.uint8), connectivity=8)
    arms = []
    for i in range(1, n):
        ang = float(np.arctan2(cent[i][1] + y1 - cy, cent[i][0] + x1 - cx))
        if abs((ang + np.pi / 4) % (np.pi / 2) - np.pi / 4) > _AXIS_TOL:
            arms.append(ang)
    return arms


def _crossing_kind(arms: list[float]) -> int:
    """给候选点周围的斜臂定性：_CROSS=交叉（≥ 3 段，是 ×）；_CORNER=拐角（2 段且夹角 30°~150°）；0=不算。

    一条斜线被圆环截成相对的两段，夹角接近 180°，不算；表格线交叉、折线穿过表格线交点的斜臂都来自同一条折线，也不算。
    """
    if len(arms) >= 3:
        return _CROSS
    if len(arms) != 2:
        return 0
    sep = abs(arms[0] - arms[1]) % np.pi  # 两条直线方向的夹角（0~180°）
    return _CORNER if np.deg2rad(30.0) <= sep <= np.deg2rad(150.0) else 0


def _split_merged(dist: np.ndarray, labels: np.ndarray, peak_min: float) -> tuple[np.ndarray, dict[int, tuple[float, float]]]:
    """被较粗的连线连成一块的几个点按距离变换的峰拆开：每个峰是一个点，块内像素归最近的峰。

    峰须是 7×7 邻域内的最大值且不低于 peak_min，所以连线上的小起伏不会被当成点。
    拆出的块只用“够粗”的像素（距离 ≥ peak_min）求质心，免得被分进来的连线像素拉偏；返回 (编号图, 拆出块的质心)。
    """
    d_in = np.where(labels > 0, dist, 0).astype(np.float32)
    peaks = ((d_in >= cv2.dilate(d_in, np.ones((7, 7), np.float32)) - 1e-6) & (d_in >= peak_min)).astype(np.uint8)
    n, peak_labels, _, peak_cent = cv2.connectedComponentsWithStats(peaks, connectivity=8)
    centres: dict[int, tuple[float, float]] = {}
    if n <= 1:
        return labels, centres
    owner = np.zeros(n, np.int32)
    owner[peak_labels[peaks > 0]] = labels[peaks > 0]  # 每个峰所在的核心块
    next_id = int(labels.max()) + 1
    for block in np.unique(owner[1:]):
        block_peaks = peak_cent[owner == block]
        if len(block_peaks) < 2:
            continue
        ys, xs = np.nonzero(labels == block)
        near = np.argmin((xs[:, None] - block_peaks[:, 0]) ** 2 + (ys[:, None] - block_peaks[:, 1]) ** 2, axis=1)
        fat = dist[ys, xs] >= peak_min
        for k in range(len(block_peaks)):
            sel = near == k
            labels[ys[sel], xs[sel]] = next_id + k
            core = sel & fat if np.any(sel & fat) else sel
            centres[next_id + k] = (float(xs[core].mean()), float(ys[core].mean()))
        next_id += len(block_peaks)
    return labels, centres


def _mark_labels(mask: np.ndarray) -> tuple[np.ndarray, dict[int, tuple[float, float]]]:
    """去掉细连线和表格线，给每个打点的核心一个编号（0 为背景）；返回 (编号图, 需要指定质心的块)。"""
    empty: dict[int, tuple[float, float]] = {}
    if not mask.any():
        return np.zeros(mask.shape, np.int32), empty
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    half = _line_half_width(dist, mask)
    thick, t = _thick_cores(dist, half + _CORE_MARGIN)
    filled = _fill_rings(mask, thick, half)
    half = t - _CORE_MARGIN
    dist = cv2.distanceTransform(filled, cv2.DIST_L2, 5)
    # 够粗的核心；只有一两个像素的“粗”不算点，也不参与后面的排除，免得把 × 的中心挡掉
    _, thick_labels, stats, _ = cv2.connectedComponentsWithStats((dist >= t).astype(np.uint8), connectivity=8)
    solid = np.isin(thick_labels, np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] >= _MIN_CORE_AREA) + 1).astype(np.uint8)
    cores = solid.copy()
    # ×：两条细线交叉，本身不粗。闭运算把交叉处补粗；在粗核心之外找闭运算后距离变换的局部峰，
    # 峰周围须有斜臂构成交叉或拐角才算 ×（直线上相对的两段、表格线交叉都不算）
    rc = max(2, int(round(half)))
    closed = cv2.morphologyEx(filled, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rc + 1, 2 * rc + 1)))
    d_closed = cv2.distanceTransform(closed, cv2.DIST_L2, 5)
    candidates = (d_closed >= t).astype(np.uint8) & (1 - cv2.dilate(solid, np.ones((3, 3), np.uint8)))
    d_cand = np.where(candidates > 0, d_closed, 0).astype(np.float32)
    peaks = ((d_cand >= cv2.dilate(d_cand, np.ones((7, 7), np.float32)) - 1e-6) & (d_cand >= t)).astype(np.uint8)
    n, _, _, cent = cv2.connectedComponentsWithStats(peaks, connectivity=8)
    r0, reach = max(1.5, half) + half, 4.5 * half + 3.5
    strength = np.where(candidates > 0, d_closed, 0.0)
    d_solid = cv2.distanceTransform((1 - solid).astype(np.uint8), cv2.DIST_L2, 5)  # 到最近粗核心的距离
    accepted: list[tuple[float, float]] = []
    for i in sorted(range(1, n), key=lambda k: -float(strength[int(cent[k][1]), int(cent[k][0])])):
        cx, cy = cent[i]
        kind = _crossing_kind(_off_axis_arms(filled, cx, cy, r0, reach))
        near_dot = float(d_solid[int(cy), int(cx)]) <= 4.0 * half + 4.0
        # 只是“拐角”的候选如果紧挨着一个实心点，多半是连线与表格线在该点附近形成的假拐角，不要
        crowded = any(np.hypot(cx - ax, cy - ay) <= max(r0 + 1.0, 3.0 * half + 3.0) for ax, ay in accepted)
        if kind >= _CROSS and not crowded or kind == _CORNER and not (crowded or near_dot):
            accepted.append((float(cx), float(cy)))
            cv2.circle(cores, (int(round(cx)), int(round(cy))), 2, 1, -1)  # 用一个小圆代表这个点
    _, labels = cv2.connectedComponents(cores, connectivity=8)
    labels = labels.astype(np.int32)
    if solid.any():
        peak_min = max(t + 0.5, _PEAK_SHARE * float(np.percentile(dist[solid > 0], 95)))
        return _split_merged(dist, labels, peak_min)
    return labels, empty


def _label_stats(labels: np.ndarray, centres: dict[int, tuple[float, float]]) -> list[tuple[float, float, int, int, int]]:
    """编号图 → 每块的 (cx, cy, 宽, 高, 面积)；centres 里指定的块用给定质心。"""
    h, w = labels.shape
    flat = labels.ravel()
    idx = np.flatnonzero(flat)
    if idx.size == 0:
        return []
    order = np.argsort(flat[idx], kind="stable")
    idx, ids = idx[order], flat[idx[order]]
    cuts = np.flatnonzero(np.diff(ids)) + 1
    out = []
    for seg, seg_ids in zip(np.split(idx, cuts), np.split(ids, cuts), strict=True):
        xs, ys = seg % w, seg // w
        cx, cy = centres.get(int(seg_ids[0]), (float(xs.mean()), float(ys.mean())))
        out.append((cx, cy, int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1), int(seg.size)))
    return out


def _blobs(labels: np.ndarray, centres: dict[int, tuple[float, float]]) -> list[tuple[float, float, int, int, int]]:
    """各块的 (cx, cy, 宽, 高, 面积)，去掉过小、过大、细长的，以及面积与多数明显不符的。"""
    height, width = labels.shape
    out = []
    for cx, cy, w, h, a in _label_stats(labels, centres):
        if a < _MIN_CORE_AREA or max(w, h) > _MAX_BLOB_SHARE * min(height, width):
            continue
        if min(w, h) < _MIN_COMPACT * max(w, h):
            continue
        out.append((cx, cy, w, h, a))
    if not out:
        return []
    med = float(np.median([b[4] for b in out]))
    return [b for b in out if 0.2 * med <= b[4] <= 5.0 * med]


# ------------------------------------------------------------------ 刻度
def _detect_scale_rows(crop: np.ndarray) -> list[float]:
    """找区域内贯穿全宽的横线（刻度线）：暗像素行占比明显偏高的行，返回线的中心行（像素坐标）。"""
    frac = thin_ink(to_gray(crop)).mean(axis=1)
    if frac.size == 0:
        return []
    on = frac >= max(0.3, 0.6 * float(frac.max()))
    rows: list[float] = []
    start = None
    for y, v in enumerate(on):
        if v and start is None:
            start = y
        elif not v and start is not None:
            rows.append(float(np.average(np.arange(start, y) + 0.5, weights=frac[start:y])))  # 行中心
            start = None
    merged: list[float] = []
    for r in rows:
        if merged and r - merged[-1] < 3:  # 相距不到 3 像素的是同一条线
            merged[-1] = (merged[-1] + r) / 2
        else:
            merged.append(r)
    return merged


def _resolve_axis(
    crop: np.ndarray,
    y0: int,
    page_h: int,
    y_values: Sequence[float],
    y_pixels: Sequence[float] | None,
    notes: list[str],
) -> tuple[np.ndarray, np.ndarray, str] | None:
    """确定刻度线位置（归一化页面 y，自上而下）与对应刻度值；定不了返回 None 并写 notes。"""
    n = len(y_values)
    values = np.asarray(y_values, dtype=float)
    if y_pixels is not None:
        if len(y_pixels) != n:
            raise ValueError(f"y_pixels 与 y_values 数量不一致：{len(y_pixels)} 对 {n}")
        px = np.asarray(y_pixels, dtype=float)
        order = np.argsort(px)
        px, values = px[order], values[order]
        if n > 1 and float(np.min(np.diff(px))) <= 0:
            raise ValueError("y_pixels 不能有重复值")
        return px, values, "given"
    if n < 2:
        notes.append("至少需要 2 个刻度值才能换算读数")
        return None
    rows = _detect_scale_rows(crop)
    m = len(rows)
    if m != n:
        if m > n and (m - 1) % (n - 1) == 0:  # 细网格：每 step 条一条对应一个刻度值，首尾对齐
            rows = rows[:: (m - 1) // (n - 1)]
        else:
            notes.append(f"检测到 {m} 条横线，与 {n} 个刻度值对不上")
            return None
    return (y0 + np.asarray(rows) + 0.5) / page_h, values, "auto"


def _interp(y: float, ys: np.ndarray, vs: np.ndarray) -> tuple[float, bool]:
    """在相邻刻度之间线性插值；超出刻度范围时按最近的线段外推，返回 (读数, 是否外推)。"""
    if y <= ys[0]:
        i = 0
    elif y >= ys[-1]:
        i = len(ys) - 2
    else:
        i = int(np.searchsorted(ys, y, side="right")) - 1
    slope = (vs[i + 1] - vs[i]) / (ys[i + 1] - ys[i])
    return float(vs[i] + (y - ys[i]) * slope), bool(y < ys[0] or y > ys[-1])


def _confidence(w: int, h: int, area: int, y: float, ys: np.ndarray) -> float:
    """团块越不规则、越贴近刻度线，可信度越低。"""
    compact = min(w, h) / max(w, h)
    fill = min(area / (w * h), 0.6) / 0.6
    conf = 1.0 - 0.35 * (1.0 - compact) - 0.25 * (1.0 - fill)
    if len(ys) >= 2 and float(np.min(np.abs(ys - y))) < 0.25 * float(np.median(np.diff(ys))):
        conf -= 0.15
    return float(min(1.0, max(0.0, conf)))


# ------------------------------------------------------------------ 主入口
def read_curve_points(
    img: np.ndarray,
    bbox: Sequence[float],
    *,
    y_values: Sequence[float],
    y_pixels: Sequence[float] | None = None,
    color: str = "red",
    join_lines: bool = True,
) -> tuple[list[CurvePoint], dict[str, Any]]:
    """读取曲线区域内的打点，返回 (按 x 排序的点, info)。

    bbox 为曲线网格的归一化区域；y_values 为刻度值，自上而下排列；y_pixels 为各刻度对应的归一化页面 y，
    None 时在区域内检测贯穿全宽的横线并按顺序对齐（细网格按等间隔抽取，首尾对齐）。
    color 选 red / blue / black；join_lines 为 True 时先去掉点之间的细连线和同色表格线。
    坐标与 bbox 都是与入参 img 同一坐标系（归一化 [x1, y1, x2, y2]）。
    info: n_points / y_axis（实际使用的刻度映射）/ notes（异常说明）。
    """
    page_h, page_w = img.shape[:2]
    notes: list[str] = []
    info: dict[str, Any] = {"n_points": 0, "y_axis": None, "notes": notes}
    x0, y0, _, _ = _pixel_bounds(img, bbox)
    crop = crop_region(img, bbox)
    axis = _resolve_axis(crop, y0, page_h, y_values, y_pixels, notes)
    if axis is None:
        return [], info
    ys, values, source = axis
    info["y_axis"] = {"y_pixels": [float(v) for v in ys], "y_values": [float(v) for v in values], "source": source}

    mask = _drop_specks(_color_mask(crop, color))
    if join_lines:
        labels, centres = _mark_labels(mask)
    else:
        labels, centres = cv2.connectedComponents(mask, connectivity=8)[1].astype(np.int32), {}
    points: list[CurvePoint] = []
    extrapolated = False
    for cx, cy, w, h, area in _blobs(labels, centres):
        xn, yn = (x0 + cx + 0.5) / page_w, (y0 + cy + 0.5) / page_h  # 像素中心 → 归一化页面坐标
        value, extra = _interp(yn, ys, values)
        extrapolated |= extra
        conf = _confidence(w, h, area, yn, ys) - (0.4 if extra else 0.0)
        rx, ry = max(w / 2.0, 1.0) / page_w, max(h / 2.0, 1.0) / page_h
        points.append(CurvePoint(xn, yn, [xn - rx, yn - ry, xn + rx, yn + ry], value, conf))
    if extrapolated:
        notes.append("有点超出刻度范围，读数按最近线段外推，可信度已降低")
    points.sort(key=lambda p: p.x)
    info["n_points"] = len(points)
    return points, info

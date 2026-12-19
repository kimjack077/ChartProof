"""图像预处理：读图、旋转、裁边、去歪斜、OCR 前增强、清晰度估计。

原始文件不改动，这里只处理内存中的工作副本；几何变换用 Transform 记录，供把工作副本上的坐标映射回原图。
全部与 Qt 无关，可在后台线程调用。
"""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

_HEIF_SUFFIXES = {".heic", ".heif", ".heifs", ".hif", ".avif"}
_heif_registered = False

# 裁边参数：近白判定、局部起伏容差、内容块占比下限
_NEAR_WHITE_V = 225
_NEAR_WHITE_S = 64
_SMOOTH_TOL = 28
_MIN_CONTENT_SHARE = 0.10
# 去歪斜参数：搜索范围与步长（度）
_SKEW_RANGE = 15.0
_SKEW_COARSE = 0.5
_SKEW_FINE = 0.1
_DESKEW_MIN = 0.2


# ------------------------------------------------------------------ 变换
def _rotate_bbox(bbox: Sequence[float], degrees: int) -> list[float]:
    """归一化 bbox 随图像顺时针旋转 degrees（90 的倍数）后的位置。"""
    k = degrees % 360
    x1, y1, x2, y2 = (float(v) for v in bbox)
    if k == 0:
        return [x1, y1, x2, y2]
    if k == 90:
        return [1.0 - y2, x1, 1.0 - y1, x2]
    if k == 180:
        return [1.0 - x2, 1.0 - y2, 1.0 - x1, 1.0 - y1]
    if k == 270:
        return [y1, 1.0 - x2, y2, 1.0 - x1]
    raise ValueError(f"rotation 必须是 90 的倍数：{degrees}")


@dataclass(frozen=True)
class Transform:
    """工作副本相对原图的几何变换：先把原图顺时针旋转 rotation 度（0/90/180/270），再按 crop 裁剪。

    crop 是旋转后图像上的归一化框 (x1,y1,x2,y2)，None 表示未裁。to_original / to_working 在工作副本与原图之间映射归一化 bbox。
    """

    rotation: int = 0  # 顺时针角度
    crop: tuple[float, float, float, float] | None = None  # 归一化裁剪框 (x1,y1,x2,y2)，None 表示未裁

    def _uncrop(self, bbox: Sequence[float]) -> list[float]:
        x1, y1, x2, y2 = self.crop  # type: ignore[misc]
        return [x1 + bbox[0] * (x2 - x1), y1 + bbox[1] * (y2 - y1), x1 + bbox[2] * (x2 - x1), y1 + bbox[3] * (y2 - y1)]

    def _apply_crop(self, bbox: Sequence[float]) -> list[float]:
        x1, y1, x2, y2 = self.crop  # type: ignore[misc]
        return [(bbox[0] - x1) / (x2 - x1), (bbox[1] - y1) / (y2 - y1), (bbox[2] - x1) / (x2 - x1), (bbox[3] - y1) / (y2 - y1)]

    def to_original(self, bbox: Sequence[float]) -> list[float]:
        """工作副本上的归一化 bbox → 原图坐标。"""
        box = [float(v) for v in bbox]
        if self.crop is not None:
            box = self._uncrop(box)
        return _rotate_bbox(box, -self.rotation)

    def to_working(self, bbox: Sequence[float]) -> list[float]:
        """原图上的归一化 bbox → 工作副本坐标（to_original 的逆映射）。"""
        box = _rotate_bbox([float(v) for v in bbox], self.rotation)
        return self._apply_crop(box) if self.crop is not None else box

    @classmethod
    def from_crop_then_rotate(cls, crop: Sequence[float], rotation: int) -> Transform:
        """先裁后转的等价变换：crop 给定在原图坐标，换算到旋转后的坐标系后统一成“先转后裁”。"""
        r = rotation % 360
        return cls(rotation=r, crop=tuple(_rotate_bbox(crop, r)))  # type: ignore[arg-type]


# ------------------------------------------------------------------ 读写
def _register_heif() -> None:
    """按需注册 HEIC 解码器（pillow_heif 导入较慢，只在用到时装载）。"""
    global _heif_registered
    if not _heif_registered:
        from pillow_heif import register_heif_opener

        register_heif_opener()
        _heif_registered = True


def _to_rgb(im: Image.Image) -> Image.Image:
    """统一成 8 位 RGB：带透明通道的合成到白底，16 位灰度按比例压到 8 位。"""
    if im.mode.startswith("I;16"):
        arr = np.clip(np.asarray(im).astype(np.float32) / 257.0, 0, 255).astype(np.uint8)
        return Image.fromarray(arr, "L").convert("RGB")
    if "A" in im.getbands() or "transparency" in im.info:
        rgba = im.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(white, rgba).convert("RGB")
    return im.convert("RGB")


def load_image(path: str | Path, *, max_side: int | None = None) -> np.ndarray:
    """读图为 BGR（按 EXIF 方向自动校正；支持 JPG/PNG/BMP/TIFF/WebP/HEIC，HEIC 用 pillow_heif）。

    max_side 给出时长边等比缩小到不超过该值。解码失败抛 ValueError（中文原因）。
    """
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as e:
        raise ValueError(f"无法读取图片文件：{e.strerror or e}") from e
    if p.suffix.lower() in _HEIF_SUFFIXES:
        _register_heif()
    try:
        with Image.open(io.BytesIO(data)) as im:
            if max_side is not None:
                im.draft("RGB", (max_side, max_side))  # JPEG 解码时先按 1/2、1/4、1/8 缩小，加快大图读取
            im = _to_rgb(ImageOps.exif_transpose(im))
            if max_side is not None and max(im.size) > max_side:
                scale = max_side / max(im.size)
                im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.Resampling.LANCZOS)
            rgb = np.asarray(im)
    except Exception as e:  # PIL 的异常类型很多（UnidentifiedImageError、OSError、SyntaxError……），统一转成 ValueError
        kind = p.suffix.lstrip(".").upper() or "无扩展名"
        raise ValueError(f"图片解码失败（{kind}），文件可能损坏或格式不支持，请转换为 JPG 或 PNG 后重试") from e
    return np.ascontiguousarray(rgb[:, :, ::-1])


def save_jpeg(img: np.ndarray, path: str | Path, *, quality: int = 88) -> Path:
    """编码为 JPEG 写盘（路径可含中文）；自动创建目录。"""
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise ValueError("JPEG 编码失败")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(buf.tobytes())
    return out


def make_thumbnail(img: np.ndarray, max_side: int = 400) -> np.ndarray:
    """长边缩到不超过 max_side 的缩略图（等比，INTER_AREA）；已经足够小则返回拷贝。"""
    h, w = img.shape[:2]
    scale = max_side / max(h, w)
    if scale >= 1.0:
        return img.copy()
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


# ------------------------------------------------------------------ 几何
def to_gray(img: np.ndarray) -> np.ndarray:
    """BGR/BGRA 转灰度；已是单通道则原样返回。"""
    if img.ndim == 2:
        return img
    if img.shape[2] == 1:
        return img[:, :, 0]
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY if img.shape[2] == 3 else cv2.COLOR_BGRA2GRAY)


def rotate(img: np.ndarray, degrees: float) -> np.ndarray:
    """旋转，顺时针为正。90 的倍数用无损转置；其余角度扩大画布以保留整幅内容，空出部分填白。"""
    k = int(round(degrees)) % 360
    if abs(degrees - round(degrees)) < 1e-9 and k % 90 == 0:
        return np.ascontiguousarray(np.rot90(img, -(k // 90)))
    h, w = img.shape[:2]
    center = (w / 2.0, h / 2.0)
    m = cv2.getRotationMatrix2D(center, -degrees, 1.0)  # getRotationMatrix2D 以逆时针为正，取负号统一成顺时针
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw = max(1, math.ceil(h * sin + w * cos - 1e-6))
    nh = max(1, math.ceil(w * sin + h * cos - 1e-6))
    m[0, 2] += nw / 2.0 - center[0]
    m[1, 2] += nh / 2.0 - center[1]
    border = (255, 255, 255) if img.ndim == 3 else 255
    return cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=border)


def crop_borders(img: np.ndarray, *, margin: float = 0.004) -> tuple[np.ndarray, tuple[float, float, float, float] | None]:
    """裁掉与纸面明显不同的纯色边框（照片里的桌面、屏幕黑边、扫描黑边等）。

    规则：局部平坦、非近白、且与图像边缘连通的区域视为边框；纸面本身（近白）永不裁掉，所以白边扫描件返回 None。
    返回 (裁剪后的图, 归一化裁剪框)；无可裁或结果不可信时原样返回 (img, None)。margin 为裁剪框四周保留的归一化留白。
    """
    h, w = img.shape[:2]
    if min(h, w) < 16:
        return img, None
    scale = min(1.0, 800.0 / max(h, w))
    sw, sh = max(16, round(w * scale)), max(16, round(h * scale))
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    if small.ndim == 3:
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        v, s = hsv[:, :, 2], hsv[:, :, 1]
    else:
        v, s = small, np.zeros_like(small)
    near_white = (v >= _NEAR_WHITE_V) & (s <= _NEAR_WHITE_S)
    r = max(3, round(0.0125 * min(sh, sw)))  # 页边阴影带的大致宽度（分析图上的像素）
    kd = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    relief = cv2.dilate(v, kd).astype(np.int16) - cv2.erode(v, kd).astype(np.int16)  # 局部起伏
    cand = ((relief < _SMOOTH_TOL) & ~near_white).astype(np.uint8)
    n, labels = cv2.connectedComponents(cand, connectivity=4)
    on_edge = np.zeros(n, bool)
    on_edge[labels[0, :]] = True
    on_edge[labels[-1, :]] = True
    on_edge[labels[:, 0]] = True
    on_edge[labels[:, -1]] = True
    on_edge[0] = False
    border = on_edge[labels]
    if not border.any() or border.all():
        return img, None
    if np.median(v[border]) > np.median(v[~border]) - 25:  # 边框不比内容暗：多半是把纸面当成了边框
        return img, None
    # 最大内容块：边框先向外扩 r（把页边附近的阴影、抗锯齿带也算作边框），再开运算去掉细长的附属物（任务栏、窗口按钮条等）
    core = cv2.morphologyEx((1 - cv2.dilate(border.astype(np.uint8), kd)).astype(np.uint8), cv2.MORPH_OPEN, kd)
    n2, _, stats, _ = cv2.connectedComponentsWithStats(core)
    if n2 <= 1:
        return img, None
    big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    if stats[big, cv2.CC_STAT_AREA] < _MIN_CONTENT_SHARE * sw * sh:
        return img, None
    x, y, cw, ch = (int(v_) for v_ in stats[big, :4])
    grow, mx, my = 2.0, margin * sw, margin * sh  # 留 2 像素余量，再加上调用方要的留白
    box = (
        max(0.0, (x - grow - mx) / sw),
        max(0.0, (y - grow - my) / sh),
        min(1.0, (x + cw + grow + mx) / sw),
        min(1.0, (y + ch + grow + my) / sh),
    )
    if box[0] <= 0.0 and box[1] <= 0.0 and box[2] >= 1.0 and box[3] >= 1.0:
        return img, None
    px1, py1 = min(w - 1, round(box[0] * w)), min(h - 1, round(box[1] * h))
    px2, py2 = max(px1 + 1, round(box[2] * w)), max(py1 + 1, round(box[3] * h))
    return img[py1:py2, px1:px2].copy(), box


# ------------------------------------------------------------------ 去歪斜
def thin_ink(gray: np.ndarray) -> np.ndarray:
    """局部背景扣除后的暗像素（文字、表格线），大片暗区（键盘、边框）不计。"""
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, k)  # 闭运算让亮背景吞掉暗字
    return (gray.astype(np.int16) < bg.astype(np.int16) - 25).astype(np.uint8)


def _row_profile_score(x: np.ndarray, y: np.ndarray, angle_deg: float, offset: float, bins: int) -> float:
    """把墨迹点投影到与水平成 angle_deg 的行方向，返回行投影直方图的方差（行对齐越好越大）。"""
    th = np.deg2rad(angle_deg)
    r = -x * np.sin(th) + y * np.cos(th) + offset
    i0 = np.floor(r).astype(np.int64)
    f = r - i0  # 相邻两行线性分摊，减少量化抖动
    hist = np.bincount(i0, weights=1.0 - f, minlength=bins) + np.bincount(i0 + 1, weights=f, minlength=bins)
    return float(np.var(hist) / len(r))


def estimate_skew(img: np.ndarray) -> float:
    """估计页面歪斜角度（度，顺时针为正，约 ±15）：按文本行方向统计，取行投影最锐的角度。校正用 rotate(img, -角度)。"""
    gray = to_gray(img)
    h, w = gray.shape
    if min(h, w) < 16:
        return 0.0
    scale = min(1.0, 800.0 / max(h, w))
    if scale < 1.0:
        gray = cv2.resize(gray, (max(16, round(w * scale)), max(16, round(h * scale))), interpolation=cv2.INTER_AREA)
    ink = thin_ink(gray)
    ys, xs = np.nonzero(ink)
    if len(xs) < 200:
        return 0.0
    hh, ww = gray.shape
    x = xs.astype(np.float64) - ww / 2.0
    y = ys.astype(np.float64) - hh / 2.0
    offset = (ww + hh) / 2.0 + 2.0
    bins = ww + hh + 8

    def score(a: float) -> float:
        return _row_profile_score(x, y, a, offset, bins)

    coarse = np.arange(-_SKEW_RANGE, _SKEW_RANGE + 1e-9, _SKEW_COARSE)
    best = float(coarse[int(np.argmax([score(a) for a in coarse]))])
    fine = np.arange(best - _SKEW_COARSE, best + _SKEW_COARSE + 1e-9, _SKEW_FINE)
    return float(fine[int(np.argmax([score(a) for a in fine]))])


def deskew(img: np.ndarray, *, max_angle: float = 15.0) -> tuple[np.ndarray, float]:
    """去歪斜，返回 (校正图, 实际旋转角度，顺时针为正)；角度很小（< 0.2°）时原样返回。

    这是非 90 倍数的旋转，坐标回映射不做要求，由调用方记录角度参数。
    """
    skew = estimate_skew(img)
    if abs(skew) < _DESKEW_MIN:
        return img, 0.0
    applied = -float(np.clip(skew, -max_angle, max_angle))
    return rotate(img, applied), applied


# ------------------------------------------------------------------ 增强与质量
def enhance_for_ocr(img: np.ndarray) -> np.ndarray:
    """识别前增强：灰度 → 大核背景扣除（消除光照不均）→ 温和线性拉伸。

    只做逐像素运算，不二值化、不做局部对比度增强，浅色表格线保持细而浅，不会变成粗黑块。
    """
    gray = to_gray(img)
    h, w = gray.shape
    if min(h, w) < 8:
        return gray.copy()
    step = 4 if min(h, w) >= 240 else 1  # 背景在低分辨率上估计：快，而且更平滑
    small = cv2.resize(gray, (max(1, w // step), max(1, h // step)), interpolation=cv2.INTER_AREA) if step > 1 else gray
    k = max(15, (min(small.shape[:2]) // 6) | 1)  # 约为短边的 1/6，足以跨过文字行
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    if step > 1:
        bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)
    flat = cv2.divide(gray, np.maximum(bg, 30), scale=255)  # 背景扣除：纸面归一到 255
    stretched = (flat.astype(np.int32) - 40) * 255 // 175  # 温和拉伸：40 以下压黑，215 以上压白
    return np.clip(stretched, 0, 255).astype(np.uint8)


def estimate_blur(img: np.ndarray) -> float:
    """拉普拉斯方差，越大越清晰；先把长边缩到 1000，使不同分辨率的图可比。"""
    gray = to_gray(img)
    h, w = gray.shape
    if min(h, w) < 8:
        return 0.0
    scale = min(1.0, 1000.0 / max(h, w))
    if scale < 1.0:
        gray = cv2.resize(gray, (max(8, round(w * scale)), max(8, round(h * scale))), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def image_dpi_hint(img: np.ndarray) -> tuple[int, int]:
    """返回 (宽, 高) 像素，供调用方按“短边 < 800”提示分辨率不足。"""
    h, w = img.shape[:2]
    return int(w), int(h)

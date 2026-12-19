"""图像处理：预处理（读图、旋转、裁边、去歪斜、增强）、区域判读（勾选框、签名、双页）、曲线网格读数。

全部与 Qt 无关，可在后台线程调用。
"""

from chartproof.core.imaging.curves import CurvePoint, read_curve_points
from chartproof.core.imaging.preprocess import (
    Transform,
    crop_borders,
    deskew,
    enhance_for_ocr,
    estimate_blur,
    estimate_skew,
    image_dpi_hint,
    load_image,
    make_thumbnail,
    rotate,
    save_jpeg,
    to_gray,
)
from chartproof.core.imaging.regions import (
    checkbox_state,
    crop_region,
    estimate_noise_ratio,
    ink_ratio,
    signature_present,
    signature_similarity,
    split_double_page,
)

__all__ = [
    "CurvePoint",
    "Transform",
    "checkbox_state",
    "crop_borders",
    "crop_region",
    "deskew",
    "enhance_for_ocr",
    "estimate_blur",
    "estimate_noise_ratio",
    "estimate_skew",
    "image_dpi_hint",
    "ink_ratio",
    "load_image",
    "make_thumbnail",
    "read_curve_points",
    "rotate",
    "save_jpeg",
    "signature_present",
    "signature_similarity",
    "split_double_page",
    "to_gray",
]

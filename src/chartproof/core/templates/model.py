"""文书模板与字段定义模型（V7 FR-17、FR-18、附录 C.4）。

坐标一律为归一化 [x1, y1, x2, y2]（相对页面宽高，原点左上）。
字段可带多个提取器：第一个为主提取方式，其余为备用（候选区域、锚点、正则等），前者取不到时依次后撤。
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DataType = Literal["text", "number", "date", "time", "datetime", "bool", "enum", "table_cell", "repeating_group"]
RegionType = Literal["text", "checkbox", "signature", "curve"]
ExtractorKind = Literal["region", "anchor", "table_cells", "checkbox", "signature", "curve_points"]
PageRef = int | Literal["*", "last"]

DATA_TYPE_LABELS = {
    "text": "文本",
    "number": "数值",
    "date": "日期",
    "time": "时间",
    "datetime": "日期时间",
    "bool": "是/否",
    "enum": "枚举",
    "table_cell": "表格单元格",
    "repeating_group": "重复记录组",
}
REGION_TYPE_LABELS = {"text": "文字单元格", "checkbox": "勾选框", "signature": "签名区域", "curve": "曲线网格"}
EXTRACTOR_KIND_LABELS = {
    "region": "按区域取字",
    "anchor": "关键词锚点",
    "table_cells": "表格列/行锚点",
    "checkbox": "勾选框判读",
    "signature": "签名区域判读",
    "curve_points": "曲线打点读数",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_bbox(v: list[float] | None) -> list[float] | None:
    if v is None:
        return v
    if len(v) != 4 or not (0 <= v[0] < v[2] <= 1 and 0 <= v[1] < v[3] <= 1):
        raise ValueError("区域坐标应为 [x1, y1, x2, y2]，取值 0～1 且 x1<x2、y1<y2")
    return v


class Extractor(_Strict):
    """一种提取方式。"""

    kind: ExtractorKind = "region"
    bbox: list[float] | None = None  # 区域（归一化）
    page_index: PageRef | None = None  # None 沿用字段所在页；"*" 任意页；"last" 末页
    anchor: str | None = None  # 锚点文字：先在页面上找到它
    direction: Literal["right", "below", "left", "above"] = "right"
    max_distance: float = Field(default=0.12, gt=0, le=1)  # 锚点到取值位置的最大距离（归一化）
    column_anchor: str | None = None  # 表头文字：确定表格里的列
    row_anchor: str | None = None  # 行首固定文字：确定表格里的行（每出现一次取一行）
    regex: str | None = None  # 在取到的文字上再提取
    value_group: int = Field(default=0, ge=0)  # 取第几个捕获组
    occurrence: int = 0  # 锚点/行出现多次时取第几个；-1 表示全部（重复记录）
    offset: list[float] | None = None  # 勾选/签名：相对锚点文字框的偏移 [dx1, dy1, dx2, dy2]
    options: dict[str, Any] = Field(default_factory=dict)  # 类型专属参数（曲线刻度、颜色等）

    @field_validator("bbox")
    @classmethod
    def _bbox_ok(cls, v: list[float] | None) -> list[float] | None:
        return _check_bbox(v)

    @field_validator("regex")
    @classmethod
    def _regex_ok(cls, v: str | None) -> str | None:
        if v is not None:
            re.compile(v)
        return v

    @model_validator(mode="after")
    def _check(self) -> Extractor:
        if self.kind == "anchor" and not self.anchor:
            raise ValueError("锚点提取必须填写锚点文字")
        if self.kind == "table_cells" and not (self.column_anchor or self.row_anchor):
            raise ValueError("表格提取必须给出表头文字（列）或行首文字（行）")
        if self.kind in ("checkbox", "signature") and self.bbox is None and not (self.anchor and self.offset):
            raise ValueError("勾选框/签名区域需要区域坐标，或“锚点文字＋偏移”")
        if self.kind == "curve_points" and self.bbox is None:
            raise ValueError("曲线读数需要区域坐标")
        return self


class TemplateField(_Strict):
    """模板里的一个字段。"""

    field_code: str = Field(pattern=r"^[a-z][A-Za-z0-9_]{0,47}$")
    name: str = ""
    data_type: DataType = "text"
    region_type: RegionType = "text"
    unit: str | None = None
    required: bool = False
    page_index: PageRef = 1
    bbox: list[float] | None = None  # 主区域；等于第一个带区域的提取器
    extractors: list[Extractor] = Field(default_factory=list)
    min_confidence: float | None = Field(default=None, gt=0, le=1)  # None 沿用全局默认
    on_low_confidence: Literal["needs_review", "skip"] = "needs_review"
    value_range: list[float] | None = None  # [最小值, 最大值]：数值型字段的合法范围
    semantic_role: str | None = None  # 跨文书语义角色（患者姓名、住院号、预产期等）
    options: list[str] = Field(default_factory=list)  # 枚举取值
    repeating: bool = False  # 重复记录（胎心记录、医嘱行等）
    group: str = ""  # 重复记录组名：同组字段按行对齐
    min_rows: int = Field(default=0, ge=0)  # 重复记录至少应有的行数；一行都没取到时也产出一行空值
    sort_order: int = 0
    preset_key: str | None = None

    @field_validator("bbox")
    @classmethod
    def _bbox_ok(cls, v: list[float] | None) -> list[float] | None:
        return _check_bbox(v)

    @field_validator("value_range")
    @classmethod
    def _range_ok(cls, v: list[float] | None) -> list[float] | None:
        if v is not None and (len(v) != 2 or v[0] > v[1]):
            raise ValueError("合法范围应为 [最小值, 最大值]")
        return v

    @model_validator(mode="after")
    def _check(self) -> TemplateField:
        if self.region_type in ("checkbox", "signature", "curve") and self.data_type not in ("bool", "number", "repeating_group"):
            raise ValueError("勾选框/签名/曲线字段的数据类型应为 bool、number 或 repeating_group")
        if self.data_type == "enum" and not self.options:
            raise ValueError("枚举字段必须给出可选值")
        if not self.extractors:
            self.extractors = [Extractor(kind=_default_kind(self), bbox=self.bbox)]  # 只给了区域：默认按区域取字
        elif self.bbox is None:
            self.bbox = next((e.bbox for e in self.extractors if e.bbox), None)
        return self

    @property
    def label(self) -> str:
        return self.name or self.field_code

    @property
    def image_based(self) -> bool:
        """需要页面图像才能判读的字段（勾选、签名、曲线）。"""
        return self.region_type in ("checkbox", "signature", "curve") or any(e.kind in ("checkbox", "signature", "curve_points") for e in self.extractors)


def _default_kind(field: TemplateField) -> ExtractorKind:
    return {"checkbox": "checkbox", "signature": "signature", "curve": "curve_points"}.get(field.region_type, "region")  # type: ignore[return-value]


class MatchHints(_Strict):
    """版式匹配线索：页面上应出现的文字，用来发现“版式与模板不符”。"""

    required_texts: list[str] = Field(default_factory=list)  # 必须出现的文字（表头、栏目名）
    title_text: str | None = None  # 文书标题文字
    min_match_ratio: float = Field(default=0.7, gt=0, le=1)
    page_markers: dict[int, str] = Field(default_factory=dict)  # 模板页序号 → 该页特有文字


class DocTemplate(_Strict):
    """一份文书的模板（带版本）。"""

    doc_type_code: str = Field(pattern=r"^[A-Z]{2,4}$")
    name: str
    version: str = Field(default="v1", pattern=r"^[A-Za-z0-9_.\-]{1,20}$")
    status: Literal["draft", "enabled", "retired"] = "enabled"
    layout: Literal["single", "double"] = "single"  # 一页一幅 / 一页两幅（双页并排）
    page_count_hint: int | None = None
    note: str = ""
    sample_page_size: list[float] | None = None  # 样本页尺寸 [宽, 高]（pt），用于长宽比核对
    match: MatchHints = Field(default_factory=MatchHints)
    fields: list[TemplateField] = Field(default_factory=list)
    preset_key: str | None = None
    preset_version: int = 0

    @field_validator("doc_type_code", mode="before")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("sample_page_size")
    @classmethod
    def _size_ok(cls, v: list[float] | None) -> list[float] | None:
        if v is not None and (len(v) != 2 or v[0] <= 0 or v[1] <= 0):
            raise ValueError("样本页尺寸应为 [宽, 高]")
        return v

    @model_validator(mode="after")
    def _check(self) -> DocTemplate:
        codes = [f.field_code for f in self.fields]
        if len(codes) != len(set(codes)):
            dupes = sorted({c for c in codes if codes.count(c) > 1})
            raise ValueError(f"字段编码重复：{dupes}")
        return self

    # ---- 便捷访问 ----
    def field(self, field_code: str) -> TemplateField | None:
        return next((f for f in self.fields if f.field_code == field_code), None)

    def fields_with_role(self, role: str) -> list[TemplateField]:
        return [f for f in self.fields if f.semantic_role == role]

    @property
    def repeating_groups(self) -> dict[str, list[TemplateField]]:
        groups: dict[str, list[TemplateField]] = {}
        for f in self.fields:
            if f.repeating and f.group:
                groups.setdefault(f.group, []).append(f)
        return groups

    @property
    def aspect_ratio(self) -> float | None:
        return (self.sample_page_size[0] / self.sample_page_size[1]) if self.sample_page_size else None


__all__ = [
    "DATA_TYPE_LABELS",
    "EXTRACTOR_KIND_LABELS",
    "REGION_TYPE_LABELS",
    "DocTemplate",
    "Extractor",
    "MatchHints",
    "TemplateField",
]

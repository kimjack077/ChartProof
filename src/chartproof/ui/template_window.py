"""模板与字段管理窗口（V7 FR-17～FR-19）：模板版本、字段区域框选、样本页测试提取。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from chartproof.core import pdf
from chartproof.core.templates import DocTemplate, Extractor, TemplateExtractor, TemplateField, adapt
from chartproof.core.templates.model import DATA_TYPE_LABELS, EXTRACTOR_KIND_LABELS, REGION_TYPE_LABELS
from chartproof.services.templates import STATUS_LABELS
from chartproof.ui.helpers import confirm, current_data, fill_table, info, make_table, warn
from chartproof.ui.preview import ImagePreview

FIELD_DATA_TYPES = list(DATA_TYPE_LABELS.keys())
REGION_TYPES = list(REGION_TYPE_LABELS.keys())
EXTRACTOR_KINDS = list(EXTRACTOR_KIND_LABELS.keys())


def _bbox_text(box: list[float] | None) -> str:
    return ", ".join(f"{v:.4f}" for v in box) if box else ""


def _parse_bbox(text: str) -> list[float] | None:
    text = text.strip()
    if not text:
        return None
    parts = [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]
    if len(parts) != 4:
        raise ValueError("区域坐标应为 4 个 0～1 的数字，如 0.1, 0.2, 0.4, 0.25")
    values = [float(p) for p in parts]
    if not (0 <= values[0] < values[2] <= 1 and 0 <= values[1] < values[3] <= 1):
        raise ValueError("区域坐标应满足 0 ≤ x1 < x2 ≤ 1、0 ≤ y1 < y2 ≤ 1")
    return [round(v, 4) for v in values]


class FieldEditDialog(QDialog):
    def __init__(self, field: TemplateField | None = None, *, bbox: list[float] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑字段" if field else "新增字段")
        self.resize(560, 640)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.code = QLineEdit(field.field_code if field else "")
        self.code.setPlaceholderText("小写字母开头，如 adm_T、fh_time；与规则字段编码对应")
        self.name = QLineEdit(field.name if field else "")
        self.data_type = QComboBox()
        for dt in FIELD_DATA_TYPES:
            self.data_type.addItem(DATA_TYPE_LABELS[dt], dt)
        self.region_type = QComboBox()
        for rt in REGION_TYPES:
            self.region_type.addItem(REGION_TYPE_LABELS[rt], rt)
        self.unit = QLineEdit((field.unit if field else "") or "")
        self.required = QCheckBox("必填")
        self.required.setChecked(bool(field.required) if field else False)
        self.page_index = QSpinBox()
        self.page_index.setRange(1, 99)
        self.page_index.setValue(int(field.page_index) if field and isinstance(field.page_index, int) else 1)
        self.bbox = QLineEdit(_bbox_text(field.bbox if field else bbox))
        self.bbox.setPlaceholderText("归一化坐标 x1, y1, x2, y2（可在样本预览上拖动框选后自动填入）")
        self.semantic_role = QLineEdit((field.semantic_role if field else "") or "")
        form.addRow("字段编码", self.code)
        form.addRow("字段名称", self.name)
        form.addRow("数据类型", self.data_type)
        form.addRow("区域类型", self.region_type)
        form.addRow("单位", self.unit)
        form.addRow("是否必填", self.required)
        form.addRow("所在页", self.page_index)
        form.addRow("区域坐标", self.bbox)
        form.addRow("跨文书语义角色", self.semantic_role)
        layout.addLayout(form)
        first_ex = field.extractors[0] if field and field.extractors else None
        self.kind = QComboBox()
        for kind in EXTRACTOR_KINDS:
            self.kind.addItem(EXTRACTOR_KIND_LABELS[kind], kind)
        self.kind.setCurrentIndex(max(self.kind.findData(first_ex.kind if first_ex else "region"), 0))
        self.anchor = QLineEdit((first_ex.anchor if first_ex else "") or "")
        self.direction = QComboBox()
        for label, val in (("右侧", "right"), ("下方", "below"), ("左侧", "left"), ("上方", "above")):
            self.direction.addItem(label, val)
        if first_ex:
            self.direction.setCurrentIndex(max(self.direction.findData(first_ex.direction), 0))
        self.occurrence = QSpinBox()
        self.occurrence.setRange(-1, 99)
        self.occurrence.setToolTip("-1 表示全部出现的位置（重复记录）")
        self.occurrence.setValue(first_ex.occurrence if first_ex else 0)
        self.column_anchor = QLineEdit((first_ex.column_anchor if first_ex else "") or "")
        self.row_anchor = QLineEdit((first_ex.row_anchor if first_ex else "") or "")
        self.regex = QLineEdit((first_ex.regex if first_ex else "") or "")
        self.offset = QLineEdit(_bbox_text(first_ex.offset if first_ex else None))
        self.offset.setPlaceholderText("勾选/签名相对锚点文字框的偏移 dx1, dy1, dx2, dy2")
        self.options = QLineEdit(json.dumps(first_ex.options, ensure_ascii=False) if first_ex and first_ex.options else "")
        self.options.setPlaceholderText('类型专属参数，如曲线 {"y_values": [42,40,38,36,34], "y_pixels": [0,0.25,0.5,0.75,1], "color": "red"}')
        self.repeating = QCheckBox("重复记录（按行出现多次）")
        self.repeating.setChecked(bool(field.repeating) if field else False)
        self.group = QLineEdit((field.group if field else "") or "")
        self.min_rows = QSpinBox()
        self.min_rows.setRange(0, 99)
        self.min_rows.setValue(int(field.min_rows) if field else 0)
        # 字段级质量要求与枚举可选值（V7 FR-18、FR-25）
        self.min_confidence = QDoubleSpinBox()
        self.min_confidence.setRange(0.0, 1.0)
        self.min_confidence.setDecimals(2)
        self.min_confidence.setSingleStep(0.05)
        self.min_confidence.setSpecialValueText("沿用默认")
        self.min_confidence.setValue(float(field.min_confidence) if field and field.min_confidence else 0.0)
        self.on_low = QComboBox()
        self.on_low.addItem("转人工复核", "needs_review")
        self.on_low.addItem("跳过该规则", "skip")
        if field:
            self.on_low.setCurrentIndex(max(self.on_low.findData(field.on_low_confidence), 0))
        self.value_range = QLineEdit(", ".join(f"{v:g}" for v in field.value_range) if field and field.value_range else "")
        self.value_range.setPlaceholderText("数值合法范围：最小值, 最大值（可空）")
        self.enum_options = QLineEdit("、".join(field.options) if field and field.options else "")
        self.enum_options.setPlaceholderText("枚举可选值，用顿号或逗号分隔（仅枚举类型需要）")
        ex_form = QFormLayout()
        ex_form.addRow("提取方式", self.kind)
        ex_form.addRow("锚点文字", self.anchor)
        ex_form.addRow("锚点方向", self.direction)
        ex_form.addRow("取第几个（-1=全部）", self.occurrence)
        ex_form.addRow("表格列锚点（表头）", self.column_anchor)
        ex_form.addRow("表格行锚点（行首）", self.row_anchor)
        ex_form.addRow("补充正则", self.regex)
        ex_form.addRow("勾选/签名偏移", self.offset)
        ex_form.addRow("类型参数（JSON）", self.options)
        ex_form.addRow("", self.repeating)
        ex_form.addRow("重复组名", self.group)
        ex_form.addRow("至少行数", self.min_rows)
        layout.addLayout(ex_form)
        q_form = QFormLayout()
        q_form.addRow("关键字段置信度门槛", self.min_confidence)
        q_form.addRow("低置信处理", self.on_low)
        q_form.addRow("数值合法范围", self.value_range)
        q_form.addRow("枚举可选值", self.enum_options)
        layout.addLayout(q_form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        try:
            bbox = _parse_bbox(self.bbox.text())
            offset = _parse_bbox(self.offset.text()) if self.offset.text().strip() else None
            options = json.loads(self.options.text()) if self.options.text().strip() else {}
            if not isinstance(options, dict):
                raise ValueError("类型参数应为 JSON 对象")
            value_range = None
            if self.value_range.text().strip():
                parts = [p.strip() for p in self.value_range.text().replace("，", ",").split(",") if p.strip()]
                if len(parts) != 2:
                    raise ValueError("数值合法范围应填写两个数字：最小值, 最大值")
                low, high = float(parts[0]), float(parts[1])
                if low > high:
                    raise ValueError("数值合法范围的最小值不能大于最大值")
                value_range = [low, high]
            enum_options = [p.strip() for p in self.enum_options.text().replace(",", "、").replace("，", "、").split("、") if p.strip()]
            kind = self.kind.currentData()
            extractor = Extractor(
                kind=kind, bbox=bbox if kind not in ("anchor",) else None, anchor=self.anchor.text().strip() or None,
                direction=self.direction.currentData(), occurrence=self.occurrence.value(), column_anchor=self.column_anchor.text().strip() or None,
                row_anchor=self.row_anchor.text().strip() or None, regex=self.regex.text().strip() or None, offset=offset, options=options,
            )
            data_type = self.data_type.currentData()
            if self.region_type.currentData() in ("checkbox", "signature", "curve") and data_type not in ("bool", "number", "repeating_group"):
                data_type = "number" if self.region_type.currentData() == "curve" else "bool"
            field = TemplateField(
                field_code=self.code.text().strip(), name=self.name.text().strip(), data_type=data_type, region_type=self.region_type.currentData(),
                unit=self.unit.text().strip() or None, required=self.required.isChecked(), page_index=self.page_index.value(), bbox=bbox,
                extractors=[extractor], semantic_role=self.semantic_role.text().strip() or None, repeating=self.repeating.isChecked(),
                group=self.group.text().strip(), min_rows=self.min_rows.value(),
                min_confidence=self.min_confidence.value() if self.min_confidence.value() > 0 else None,
                on_low_confidence=self.on_low.currentData(), value_range=value_range, options=enum_options,
            )
        except (ValueError, ValidationError) as exc:
            warn(self, f"字段数据不正确：{exc}")
            return
        self.field = field
        self.accept()


class TemplateEditDialog(QDialog):
    def __init__(self, template: DocTemplate | None, doc_types: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("模板信息" if template else "新建模板")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.doc_type = QComboBox()
        for d in doc_types:
            self.doc_type.addItem(f"{d['name']}（{d['code']}）", d["code"])
        if template:
            self.doc_type.setCurrentIndex(max(self.doc_type.findData(template.doc_type_code), 0))
            self.doc_type.setEnabled(False)
        self.name = QLineEdit(template.name if template else "")
        self.version = QLineEdit(template.version if template else "v1")
        self.status = QComboBox()
        for key, label in STATUS_LABELS.items():
            self.status.addItem(label, key)
        self.status.setCurrentIndex(max(self.status.findData(template.status if template else "draft"), 0))
        self.layout_kind = QComboBox()
        self.layout_kind.addItem("一页一幅", "single")
        self.layout_kind.addItem("一页两幅（双页并排）", "double")
        self.layout_kind.setCurrentIndex(max(self.layout_kind.findData(template.layout if template else "single"), 0))
        self.note = QLineEdit(template.note if template else "")
        form.addRow("文书类型", self.doc_type)
        form.addRow("模板名称", self.name)
        form.addRow("版本号", self.version)
        form.addRow("状态", self.status)
        form.addRow("版式", self.layout_kind)
        form.addRow("说明", self.note)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if not self.name.text().strip():
            warn(self, "模板名称不能为空")
            return
        self.values = {"doc_type_code": self.doc_type.currentData(), "name": self.name.text().strip(), "version": self.version.text().strip() or "v1", "status": self.status.currentData(), "layout": self.layout_kind.currentData(), "note": self.note.text().strip()}
        self.accept()


class TemplateWindow(QMainWindow):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("模板与字段管理")
        self.resize(1320, 840)
        self.current_template: DocTemplate | None = None
        self.current_template_id: int | None = None
        self.sample_image: Any = None
        self.sample_lines: list[Any] = []
        self.sample_size: tuple[int, int] = (0, 0)
        self.sample_name = ""
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter)
        # 左：模板列表
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.templates_table = make_table(["文书类型", "模板名称", "版本", "状态", "字段数"], parent=left)
        for col, width in ((0, 58), (1, 190), (2, 48), (3, 54), (4, 48)):
            self.templates_table.setColumnWidth(col, width)
        ll.addWidget(self.templates_table, 1)
        row1 = QHBoxLayout()
        self.btn_new = QPushButton("新建模板…")
        self.btn_edit_info = QPushButton("改名称/说明…")
        self.btn_duplicate = QPushButton("复制为新模板…")
        for btn in (self.btn_new, self.btn_edit_info, self.btn_duplicate):
            row1.addWidget(btn)
        ll.addLayout(row1)
        row2 = QHBoxLayout()
        self.btn_save = QPushButton("保存修改")
        self.btn_new_version = QPushButton("保存为新版本")
        self.btn_enable = QPushButton("启用")
        self.btn_retire = QPushButton("停用")
        for btn in (self.btn_save, self.btn_new_version, self.btn_enable, self.btn_retire):
            row2.addWidget(btn)
        ll.addLayout(row2)
        row3 = QHBoxLayout()
        self.btn_restore = QPushButton("恢复预置")
        self.btn_delete = QPushButton("删除")
        self.btn_import = QPushButton("导入 JSON…")
        self.btn_export = QPushButton("导出 JSON…")
        for btn in (self.btn_restore, self.btn_delete, self.btn_import, self.btn_export):
            row3.addWidget(btn)
        ll.addLayout(row3)
        note = QLabel("预置模板随安装包只读发布；用户修改保存在数据目录，升级不覆盖。同一类型同一时间只有一个启用版本，旧版本只读保留。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #475467; font-size: 11px;")
        ll.addWidget(note)
        splitter.addWidget(left)

        # 中：字段列表
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(4, 0, 4, 0)
        self.template_label = QLabel("请选择左侧模板")
        self.template_label.setStyleSheet("font-weight: 600;")
        ml.addWidget(self.template_label)
        self.fields_table = make_table(["字段编码", "名称", "数据类型", "区域类型", "页", "必填", "提取方式", "重复", "区域坐标"], parent=mid)
        for col, width in ((0, 120), (1, 110), (2, 66), (3, 68), (4, 30), (5, 36), (6, 100), (7, 40), (8, 170)):
            self.fields_table.setColumnWidth(col, width)
        ml.addWidget(self.fields_table, 1)
        fb = QHBoxLayout()
        self.btn_field_add = QPushButton("新增字段…")
        self.btn_field_edit = QPushButton("编辑字段…")
        self.btn_field_delete = QPushButton("删除字段")
        for btn in (self.btn_field_add, self.btn_field_edit, self.btn_field_delete):
            fb.addWidget(btn)
        fb.addStretch(1)
        ml.addLayout(fb)
        splitter.addWidget(mid)

        # 右：样本测试与框选
        right = QTabWidget()
        test_tab = QWidget()
        rl = QVBoxLayout(test_tab)
        rl.setContentsMargins(4, 4, 4, 4)
        sb = QHBoxLayout()
        self.btn_sample = QPushButton("打开样本 PDF / 图片…")
        self.btn_test = QPushButton("测试提取")
        sb.addWidget(self.btn_sample)
        sb.addWidget(self.btn_test)
        sb.addStretch(1)
        rl.addLayout(sb)
        self.sample_label = QLabel("未加载样本页。加载后可在页面上拖动鼠标框选区域，自动作为新字段的区域坐标。")
        self.sample_label.setWordWrap(True)
        self.sample_label.setStyleSheet("color: #475467; font-size: 11px;")
        rl.addWidget(self.sample_label)
        self.preview = ImagePreview(test_tab)
        self.preview.select_mode = True
        rl.addWidget(self.preview, 2)
        self.result_table = make_table(["字段编码", "名称", "行", "原值", "归一化值", "置信度", "质量", "说明"], parent=test_tab)
        for col, width in ((0, 110), (1, 80), (2, 30), (3, 90), (4, 80), (5, 50), (6, 44), (7, 180)):
            self.result_table.setColumnWidth(col, width)
        rl.addWidget(self.result_table, 1)
        test_tab.setLayout(rl)
        right.addTab(test_tab, "样本测试与框选")
        splitter.addWidget(right)
        splitter.setSizes([300, 470, 540])

        self.templates_table.itemSelectionChanged.connect(self._on_template_selected)
        self.fields_table.itemDoubleClicked.connect(lambda _item: self._edit_field(None))
        self.btn_new.clicked.connect(self._new_template)
        self.btn_edit_info.clicked.connect(self._edit_template_info)
        self.btn_duplicate.clicked.connect(self._duplicate_template)
        self.btn_save.clicked.connect(self._save_current)
        self.btn_new_version.clicked.connect(self._save_new_version)
        self.btn_enable.clicked.connect(lambda: self._set_status("enabled"))
        self.btn_retire.clicked.connect(lambda: self._set_status("retired"))
        self.btn_restore.clicked.connect(self._restore_preset)
        self.btn_delete.clicked.connect(self._delete_template)
        self.btn_import.clicked.connect(self._import_json)
        self.btn_export.clicked.connect(self._export_json)
        self.btn_field_add.clicked.connect(lambda: self._edit_field("new"))
        self.btn_field_edit.clicked.connect(lambda: self._edit_field(None))
        self.btn_field_delete.clicked.connect(self._delete_field)
        self.btn_sample.clicked.connect(self._open_sample)
        self.btn_test.clicked.connect(self._test_extract)
        self.preview.box_selected.connect(self._on_box_selected)

    # ------------------------------------------------------------------ 模板列表与字段
    def reload(self, select_id: int | None = None) -> None:
        rows = self.ctx.templates.list()
        target = select_id if select_id is not None else self.current_template_id
        table_rows = []
        for row in rows:
            table_rows.append(([row["doc_type_code"] or "", row["name"], row["version"], row["status_label"], row.get("field_count", 0)], row["id"], None, None))
        fill_table(self.templates_table, table_rows)
        if target is not None:
            for index, row in enumerate(rows):
                if row["id"] == target:
                    self.templates_table.selectRow(index)
                    self._on_template_selected()
                    return
        if rows:
            self.templates_table.selectRow(0)
            self._on_template_selected()
        else:
            self.current_template = None
            self.current_template_id = None
            self.fields_table.setRowCount(0)
            self.template_label.setText("还没有模板：点击“新建模板…”创建。")

    def _on_template_selected(self) -> None:
        template_id = current_data(self.templates_table)
        if template_id is None:
            return
        self.current_template_id = int(template_id)
        template = self.ctx.templates.get(self.current_template_id)
        self.current_template = template
        if template is None:
            return
        self.template_label.setText(f"{template.doc_type_code} · {template.name} {template.version}（{STATUS_LABELS.get(template.status, template.status)}）")
        self._fill_fields()
        if self.sample_image is not None:
            self._test_extract()

    def _fill_fields(self) -> None:
        template = self.current_template
        if template is None:
            self.fields_table.setRowCount(0)
            return
        rows = []
        for f in template.fields:
            ex = f.extractors[0] if f.extractors else None
            ex_text = EXTRACTOR_KIND_LABELS.get(ex.kind, ex.kind) if ex else "—"
            if ex and ex.anchor:
                ex_text += f"：{ex.anchor}"
            rows.append(([f.field_code, f.name, DATA_TYPE_LABELS.get(f.data_type, f.data_type), REGION_TYPE_LABELS.get(f.region_type, f.region_type), f.page_index, "是" if f.required else "", ex_text, "是" if f.repeating else "", _bbox_text(f.bbox)], f.field_code, None, {8: _bbox_text(f.bbox)}))
        fill_table(self.fields_table, rows)

    def _selected_field_code(self) -> str | None:
        value = current_data(self.fields_table)
        return str(value) if value is not None else None

    def _replace_template_fields(self, fields: list[TemplateField]) -> None:
        if self.current_template is None:
            return
        self.current_template = DocTemplate.model_validate({**self.current_template.model_dump(mode="json"), "fields": [f.model_dump(mode="json") for f in fields]})
        self._fill_fields()

    def _edit_field(self, field: TemplateField | str | None = None) -> None:
        if self.current_template is None:
            return
        if field == "new":
            field = None
        elif field is None:
            code = self._selected_field_code()
            field = self.current_template.field(code) if code else None
            if field is None:
                warn(self, "请先选中要编辑的字段（双击字段行也可编辑）。")
                return
        if isinstance(field, str):
            field = None
        dialog = FieldEditDialog(field, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_field = dialog.field
        others = [f for f in self.current_template.fields if f.field_code != (field.field_code if field else None) and f.field_code != new_field.field_code]
        if field is not None and field.field_code != new_field.field_code:
            others = [f for f in self.current_template.fields if f.field_code != field.field_code]
        if any(f.field_code == new_field.field_code for f in others):
            warn(self, f"字段编码 {new_field.field_code} 已存在")
            return
        ordered = sorted([*others, new_field], key=lambda f: f.sort_order)
        for index, f in enumerate(ordered):
            ordered[index] = f.model_copy(update={"sort_order": index})
        self._replace_template_fields(ordered)

    def _delete_field(self) -> None:
        if self.current_template is None:
            return
        code = self._selected_field_code()
        if not code:
            return
        if not confirm(self, f"从模板中删除字段 {code}？（需点击“保存修改”或“保存为新版本”后才写入数据库）"):
            return
        self._replace_template_fields([f for f in self.current_template.fields if f.field_code != code])

    def _on_box_selected(self, bbox: list[float]) -> None:
        if self.current_template is None:
            info(self, "请先在左侧选择一个模板，再框选区域添加字段。")
            return
        dialog = FieldEditDialog(None, bbox=bbox, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_field = dialog.field
        if self.current_template.field(new_field.field_code):
            if not confirm(self, f"字段 {new_field.field_code} 已存在，是否替换它？"):
                return
        fields = [f for f in self.current_template.fields if f.field_code != new_field.field_code]
        new_field = new_field.model_copy(update={"sort_order": len(fields)})
        self._replace_template_fields([*fields, new_field])
        self._test_extract()

    # ------------------------------------------------------------------ 模板操作
    def _doc_types(self) -> list[dict[str, Any]]:
        return self.ctx.repo.list("doc_type", "1=1", order="sort_order, code")

    def _new_template(self) -> None:
        dialog = TemplateEditDialog(None, self._doc_types(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            template = DocTemplate(**dialog.values, fields=[])
            template_id = self.ctx.templates.save(template, operator=self.ctx.operator, change_note="新建模板")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"新建模板失败：{exc}")
            return
        self.current_template_id = template_id
        self.reload(select_id=template_id)

    def _edit_template_info(self) -> None:
        if self.current_template is None or self.current_template_id is None:
            return
        dialog = TemplateEditDialog(self.current_template, self._doc_types(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            data = {**self.current_template.model_dump(mode="json"), **dialog.values}
            self.current_template = DocTemplate.model_validate(data)
            self.ctx.templates.save(self.current_template, template_id=self.current_template_id, operator=self.ctx.operator, change_note="修改模板信息")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"保存模板信息失败：{exc}")
            return
        self.reload(select_id=self.current_template_id)

    def _duplicate_template(self) -> None:
        if self.current_template is None or self.current_template_id is None:
            return
        dialog = TemplateEditDialog(None, self._doc_types(), self)
        dialog.doc_type.setCurrentIndex(max(dialog.doc_type.findData(self.current_template.doc_type_code), 0))
        dialog.name.setText(f"{self.current_template.name}（副本）")
        dialog.version.setText("v1")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            copy = self.current_template.model_copy(update={"name": dialog.values["name"], "version": dialog.values["version"], "status": "draft", "preset_key": None, "preset_version": 0})
            template_id = self.ctx.templates.save(copy, operator=self.ctx.operator, change_note="复制模板")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"复制模板失败：{exc}")
            return
        self.current_template_id = template_id
        self.reload(select_id=template_id)

    def _save_current(self) -> None:
        if self.current_template is None or self.current_template_id is None:
            return
        try:
            self.ctx.templates.save(self.current_template, template_id=self.current_template_id, operator=self.ctx.operator, change_note="保存模板字段修改")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"保存模板失败：{exc}")
            return
        info(self, "模板已保存。已校对的历史文书仍绑定其校对时使用的模板版本。")
        self.reload(select_id=self.current_template_id)

    def _save_new_version(self) -> None:
        if self.current_template is None or self.current_template_id is None:
            return
        try:
            template_id = self.ctx.templates.new_version(self.current_template_id, {"fields": [f.model_dump(mode="json") for f in self.current_template.fields], "status": "enabled"}, operator=self.ctx.operator, change_note="保存为新版本")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"保存新版本失败：{exc}")
            return
        info(self, "已保存为新版本并启用；旧版本转为已停用但只读保留。")
        self.current_template_id = template_id
        self.reload(select_id=template_id)

    def _set_status(self, status: str) -> None:
        if self.current_template_id is None:
            return
        try:
            self.ctx.templates.set_status(self.current_template_id, status, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload(select_id=self.current_template_id)

    def _restore_preset(self) -> None:
        if self.current_template_id is None:
            return
        if not confirm(self, "把该模板恢复为预置内容？用户修改将被覆盖。"):
            return
        from chartproof.presets import load_templates

        ok = self.ctx.templates.restore_preset(self.current_template_id, load_templates(self.ctx.paths.presets_dir / "templates"), operator=self.ctx.operator)
        if not ok:
            info(self, "该模板不是预置模板，无法恢复为预置内容。")
            return
        self.reload(select_id=self.current_template_id)

    def _delete_template(self) -> None:
        if self.current_template_id is None:
            return
        if not confirm(self, "删除当前模板？预置模板不能删除；有历史文书使用过的模板不能删除（可停用）。"):
            return
        try:
            self.ctx.templates.delete(self.current_template_id, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.current_template_id = None
        self.reload()

    def _import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入模板 JSON", str(self.ctx.paths.exports_dir), "模板文件 (*.json)")
        if not path:
            return
        try:
            template_id = self.ctx.templates.import_json(Path(path).read_text(encoding="utf-8"), operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导入模板失败：{exc}")
            return
        self.reload(select_id=template_id)

    def _export_json(self) -> None:
        if self.current_template_id is None:
            return
        template = self.current_template
        default = f"{template.doc_type_code}_{template.name}_{template.version}.json" if template else "template.json"
        path, _ = QFileDialog.getSaveFileName(self, "导出模板 JSON", str(self.ctx.paths.exports_dir / default), "模板文件 (*.json)")
        if not path:
            return
        try:
            text = self.ctx.templates.to_json(self.current_template_id)
            Path(path).write_text(text, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导出模板失败：{exc}")
            return
        info(self, f"已导出模板：\n{path}")

    # ------------------------------------------------------------------ 样本测试
    def _open_sample(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "打开样本 PDF 或图片", "", "样本文件 (*.pdf *.jpg *.jpeg *.png *.heic *.heif);;PDF (*.pdf);;图片 (*.jpg *.jpeg *.png *.heic *.heif)")
        if not path:
            return
        try:
            self.load_sample(path)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"加载样本失败：{exc}")

    def load_sample(self, path: str | Path) -> None:
        path = Path(path)
        ext = path.suffix.lower()
        if ext == ".pdf":
            pdf_info = pdf.inspect_pdf(path)
            if not pdf_info.ok:
                raise ValueError(pdf_info.error or "PDF 无法打开")
            page_info = pdf_info.pages[0]
            image = pdf.render_page(path, 1, dpi=int(self.ctx.settings.get("ocr.dpi_text_page", 150) or 150))
            if page_info.status == "ok" and page_info.pipeline == "text_pdf":
                text_lines = pdf.extract_text(path, pdf_info)[0]
                lines = adapt({1: text_lines})[1]
            else:
                lines = adapt({1: self.ctx.recognizer.recognize(image, page_index=1)})[1]
        else:
            from chartproof.core.imaging.preprocess import load_image

            image = load_image(path, max_side=2000)
            lines = adapt({1: self.ctx.recognizer.recognize(image, page_index=1)})[1]
        self.sample_image = image
        self.sample_lines = lines
        self.sample_size = (int(image.shape[1]), int(image.shape[0]))
        self.sample_name = path.name
        self.preview.set_image(image)
        self.preview.select_mode = True
        self.preview.set_blocks([{"id": i, "text": ln.text, "bbox": ln.bbox, "confidence": ln.confidence, "source": ln.source} for i, ln in enumerate(lines)])
        self.sample_label.setText(f"样本：{path.name}（{self.sample_size[0]}×{self.sample_size[1]} 像素，{len(lines)} 行文字）。在预览上按住鼠标左键拖动框选区域可添加字段；点“测试提取”查看字段值。")
        self._test_extract()

    def _test_extract(self) -> None:
        if self.current_template is None or self.sample_image is None:
            return
        try:
            extractor = TemplateExtractor(self.current_template, page_image_fn=lambda _page: self.sample_image, page_sizes={1: self.sample_size})
            match = extractor.match({1: self.sample_lines})
            result = extractor.extract({1: self.sample_lines})
        except Exception as exc:  # noqa: BLE001
            warn(self, f"测试提取失败：{exc}")
            return
        rows = []
        for fv in result.fields:
            quality = "通过" if fv.quality_ok else "未通过"
            rows.append(([fv.field_code, fv.name, fv.row_index, fv.raw or "", fv.display(), f"{fv.confidence:.2f}" if fv.confidence is not None else "—", quality, result.notes.get(fv.field_code) or fv.note], fv.field_code, {6: "#067647" if fv.quality_ok else "#b42318"}, None))
        fill_table(self.result_table, rows)
        if not match.ok:
            self.sample_label.setText(self.sample_label.text().split("【")[0] + f"【版式匹配未通过：缺少 {'、'.join(match.missing) or '页面文字'}；仍按当前模板显示提取结果】")


__all__ = ["FieldEditDialog", "TemplateEditDialog", "TemplateWindow"]

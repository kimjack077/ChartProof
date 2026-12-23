"""主窗口（V7 8.1）：患者组列表、导入、批量校对、打印导出与管理入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chartproof.config import app_icon_path
from chartproof.services.audit import PRINT, PROOFREAD
from chartproof.services.demo import load_demo_case
from chartproof.services.exports import KIND_TITLES, ExportService
from chartproof.ui.helpers import (
    CONCLUSION_COLORS,
    confirm,
    current_data,
    fill_table,
    info,
    make_table,
    primary_button,
    selected_data,
    warn,
)
from chartproof.ui.printing import print_lists
from chartproof.ui.workbench import CaseInfoDialog, Workbench
from chartproof.version import version_text

CONCLUSION_FILTERS = [("全部结论", None), ("不合格", "不合格"), ("待人工复核", "待人工复核"), ("无法校对", "无法校对"), ("未发现已配置规则问题", "未发现已配置规则问题")]
DELIVERY_FILTERS = [("全部分娩方式", None), ("顺产", "顺产"), ("剖宫产", "剖宫产"), ("顺转剖", "顺转剖")]
FILE_FILTER = "文书文件 (*.pdf *.jpg *.jpeg *.png *.heic *.heif *.bmp *.tif *.tiff *.webp);;PDF 文件 (*.pdf);;图片 (*.jpg *.jpeg *.png *.heic *.heif)"


class PrintOptionsDialog(QDialog):
    def __init__(self, ctx: Any, case_count: int, parent: QWidget | None = None, *, for_pdf: bool = False, current_doc_title: str = ""):
        super().__init__(parent)
        self.setWindowTitle("导出 PDF" if for_pdf else "打印清单")
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"将处理选中的 {case_count} 个患者组（每个患者组单独分页）。"))
        kinds_box = QGroupBox("清单类型")
        kl = QHBoxLayout(kinds_box)
        self.kind_boxes: dict[str, QCheckBox] = {}
        for kind, label in KIND_TITLES.items():
            box = QCheckBox(label)
            box.setChecked(True)
            self.kind_boxes[kind] = box
            kl.addWidget(box)
        layout.addWidget(kinds_box)
        id_box = QGroupBox("患者标识（可取消不打印）")
        il = QHBoxLayout(id_box)
        self.name_box = QCheckBox("姓名")
        self.inp_box = QCheckBox("住院号")
        self.bed_box = QCheckBox("床号")
        self.name_box.setChecked(bool(ctx.settings.get("print.show_name", True)))
        self.inp_box.setChecked(bool(ctx.settings.get("print.show_inpatient_no", True)))
        self.bed_box.setChecked(bool(ctx.settings.get("print.show_bed_no", True)))
        for box in (self.name_box, self.inp_box, self.bed_box):
            il.addWidget(box)
        layout.addWidget(id_box)
        opts = QFormLayout()
        self.only_current_doc = QCheckBox("仅当前文书（工作台选中的文书）" + (f"：{current_doc_title}" if current_doc_title else "（需先在左侧选中单个患者组并在工作台选中文书）"))
        self.only_current_doc.setEnabled(bool(current_doc_title) and case_count == 1)
        opts.addRow("", self.only_current_doc)
        self.only_issues = QCheckBox("只打印有问题的患者组")
        opts.addRow("", self.only_issues)
        self.orientation = QComboBox()
        self.orientation.addItem("A4 纵向", "portrait")
        self.orientation.addItem("A4 横向", "landscape")
        default_orientation = str(ctx.settings.get("print.orientation", "portrait"))
        self.orientation.setCurrentIndex(max(self.orientation.findData(default_orientation), 0))
        opts.addRow("纸张方向", self.orientation)
        layout.addLayout(opts)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("导出 PDF…" if for_pdf else "下一步")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self) -> dict[str, Any]:
        kinds = tuple(k for k, box in self.kind_boxes.items() if box.isChecked())
        return {
            "kinds": kinds,
            "show_name": self.name_box.isChecked(),
            "show_inpatient_no": self.inp_box.isChecked(),
            "show_bed_no": self.bed_box.isChecked(),
            "only_with_issues": self.only_issues.isChecked(),
            "orientation": self.orientation.currentData(),
            "only_current_doc": self.only_current_doc.isChecked() and self.only_current_doc.isEnabled(),
        }


class ExportOptionsDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("导出结构化校对结果")
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.fmt = QComboBox()
        self.fmt.addItem("Excel 工作簿（.xlsx，含 5 个工作表）", "xlsx")
        self.fmt.addItem("JSON（单个文件）", "json")
        self.fmt.addItem("CSV（每个清单一个文件，导出到文件夹）", "csv")
        form.addRow("格式", self.fmt)
        self.include_identity = QCheckBox("包含患者姓名、住院号、床号（取消后仅保留患者代号）")
        form.addRow("", self.include_identity)
        layout.addLayout(form)
        tip = QLabel("导出内容：患者组汇总（结论、数量、处理进度）、问题清单、复核清单、人工检查记录、规则执行记录。导出文件不包含任何接口密钥。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467;")
        layout.addWidget(tip)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("选择保存位置…")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self) -> dict[str, Any]:
        return {"fmt": self.fmt.currentData(), "include_identity": self.include_identity.isChecked()}


class SplitCaseDialog(QDialog):
    """把当前患者组的部分文书拆出去另成新患者组（FR-02）。"""

    def __init__(self, docs: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("拆分患者组")
        self.resize(460, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("勾选要拆出去另成新患者组的文书（患者信息与病例概况复制到新组）："))
        self.list = QListWidget()
        for doc in docs:
            item = QListWidgetItem(f"{doc.get('doc_type_code') or '未分类'} · {doc['title']}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, doc["id"])
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("拆分为新患者组")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def document_ids(self) -> list[int]:
        out = []
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(int(item.data(Qt.ItemDataRole.UserRole)))
        return out


class DemoThread(QThread):
    """后台生成并校对演示病例，避免界面卡顿。"""

    loaded = Signal(dict)
    failed = Signal(str)

    def __init__(self, ctx: Any, operator: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.operator = operator

    def run(self) -> None:
        try:
            result = load_demo_case(self.ctx, operator=self.operator)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
        else:
            self.loaded.emit(result)
        finally:
            try:
                self.ctx.db.close_current()
            except Exception:  # noqa: BLE001
                pass


class MainWindow(QMainWindow):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.ctx = ctx
        self.current_case_id: int | None = None
        self._case_rows: list[dict[str, Any]] = []
        self._batch_tasks: set[int] = set()
        self._batch_total = 0
        self._batch_done = 0
        self._batch_failed = 0
        self._batch_cancelled = 0
        self._updating = False
        self._demo_thread: DemoThread | None = None
        self.setWindowTitle("护理病例校对审核系统（ChartProof）")
        icon = app_icon_path()
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.resize(1400, 860)
        self.setMinimumSize(1100, 700)
        self._build_ui()
        self._build_menus()
        self.workbench.request_import.connect(self.import_files_interactive)
        self.workbench.case_updated.connect(self._update_guide)
        self._batch_timer = QTimer(self)
        self._batch_timer.setInterval(300)
        self._batch_timer.timeout.connect(self._poll_batch)
        self._refresh_toolbar_labels()
        self.refresh_cases()

    # ------------------------------------------------------------------ 界面搭建
    def _build_ui(self) -> None:
        toolbar = QToolBar("主工具栏", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        self.act_new = QAction("新建患者组", self)
        self.act_import = QAction("导入文件…", self)
        self.act_import_dir = QAction("导入文件夹…", self)
        self.act_demo = QAction("载入演示病例（模拟数据）", self)
        self.act_proofread = QAction("校对选中", self)
        self.act_print = QAction("打印清单…", self)
        self.act_pdf = QAction("导出 PDF…", self)
        self.act_struct = QAction("导出结构化结果…", self)
        self.act_refresh = QAction("刷新", self)
        for act in (self.act_new, self.act_import, self.act_proofread, self.act_print):
            toolbar.addAction(act)
        self.btn_toolbar_more = QToolButton()
        self.btn_toolbar_more.setText("更多 ▾")
        self.btn_toolbar_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        toolbar_more = QMenu(self.btn_toolbar_more)
        toolbar_more.addAction(self.act_demo)
        toolbar_more.addSeparator()
        toolbar_more.addAction(self.act_import_dir)
        toolbar_more.addAction(self.act_pdf)
        toolbar_more.addAction(self.act_struct)
        toolbar_more.addSeparator()
        toolbar_more.addAction(self.act_refresh)
        self.btn_toolbar_more.setMenu(toolbar_more)
        toolbar.addWidget(self.btn_toolbar_more)
        toolbar.addSeparator()
        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding, spacer.sizePolicy().verticalPolicy())
        toolbar.addWidget(spacer)
        self.mode_label = QLabel("")
        self.operator_label = QLabel("")
        self.operator_label.setStyleSheet("font-weight: 600;")
        toolbar.addWidget(self.mode_label)
        toolbar.addWidget(QLabel("　"))
        toolbar.addWidget(self.operator_label)
        self.act_new.triggered.connect(self.new_case_interactive)
        self.act_import.triggered.connect(self.import_files_interactive)
        self.act_import_dir.triggered.connect(self.import_folder_interactive)
        self.act_demo.triggered.connect(self.load_demo_interactive)
        self.act_proofread.triggered.connect(self.proofread_selected)
        self.act_print.triggered.connect(self.print_selected_preview)
        self.act_pdf.triggered.connect(self.export_pdf_selected)
        self.act_struct.triggered.connect(self.export_structured_selected)
        self.act_refresh.triggered.connect(lambda: self.refresh_cases(select_case_id=self.current_case_id))

        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self._build_guide_bar())
        splitter = QSplitter(Qt.Orientation.Horizontal, central)
        central_layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        # 左：患者组列表与筛选
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 4, 6)
        ll.setSpacing(4)
        filter_row1 = QHBoxLayout()
        self.keyword_edit = QLineEdit()
        self.keyword_edit.setPlaceholderText("搜索患者代号 / 姓名 / 住院号 / 床号")
        self.btn_search_cases = QPushButton("查询")
        filter_row1.addWidget(self.keyword_edit, 1)
        filter_row1.addWidget(self.btn_search_cases)
        ll.addLayout(filter_row1)
        filter_row2 = QHBoxLayout()
        self.conclusion_combo = QComboBox()
        for label, val in CONCLUSION_FILTERS:
            self.conclusion_combo.addItem(label, val)
        self.delivery_combo = QComboBox()
        for label, val in DELIVERY_FILTERS:
            self.delivery_combo.addItem(label, val)
        filter_row2.addWidget(self.conclusion_combo, 1)
        filter_row2.addWidget(self.delivery_combo, 1)
        ll.addLayout(filter_row2)
        self.cases_table = make_table(["患者代号", "姓名", "住院号", "结论", "问题", "复核", "处理进度", "更新时间"], multi=True, parent=left)
        for col, width in ((0, 110), (1, 62), (2, 68), (3, 120), (4, 44), (5, 44), (6, 76), (7, 112)):
            self.cases_table.setColumnWidth(col, width)
        self.cases_table.horizontalHeader().setStretchLastSection(True)
        ll.addWidget(self.cases_table, 1)
        self.cases_summary = QLabel("")
        self.cases_summary.setStyleSheet("color: #475467;")
        self.cases_summary.setWordWrap(True)
        ll.addWidget(self.cases_summary)
        btn_row = QHBoxLayout()
        self.btn_left_new = QPushButton("新建患者组")
        self.btn_left_import = QPushButton("导入文件…")
        self.btn_left_void = QPushButton("作废选中")
        self.btn_left_void.setToolTip("作废的患者组进入回收站，可在“管理 → 回收站与清理”中恢复")
        btn_row.addWidget(self.btn_left_new)
        btn_row.addWidget(self.btn_left_import)
        btn_row.addWidget(self.btn_left_void)
        ll.addLayout(btn_row)
        splitter.addWidget(left)

        # 右：病例工作台（无患者组时显示“三步开始使用”欢迎页）
        self.workbench = Workbench(self.ctx, self)
        self.welcome = self._build_welcome()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.workbench)
        self.stack.addWidget(self.welcome)
        splitter.addWidget(self.stack)
        splitter.setSizes([380, 1000])
        self.statusBar().showMessage("就绪")

        self.keyword_edit.returnPressed.connect(self._on_filter_changed)
        self.btn_search_cases.clicked.connect(self._on_filter_changed)
        self.conclusion_combo.currentIndexChanged.connect(self._on_filter_changed)
        self.delivery_combo.currentIndexChanged.connect(self._on_filter_changed)
        self.cases_table.itemSelectionChanged.connect(self._on_case_selection)
        self.btn_left_new.clicked.connect(self.new_case_interactive)
        self.btn_left_import.clicked.connect(self.import_files_interactive)
        self.btn_left_void.clicked.connect(self.void_selected_cases)

    def _build_guide_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("guideBar")
        bar.setStyleSheet("QFrame#guideBar { background: #f0fdfa; border-bottom: 1px solid #ccfbf1; }")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 5, 10, 5)
        self.guide_label = QLabel("")
        self.guide_label.setWordWrap(True)
        self.guide_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.guide_label, 1)
        btn = QPushButton("新手引导")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self.show_quick_guide)
        layout.addWidget(btn)
        return bar

    def _build_welcome(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 24, 24, 24)
        card = QFrame()
        card.setObjectName("welcomeCard")
        card.setStyleSheet("QFrame#welcomeCard { background: white; border: 1px solid #d0d5dd; border-radius: 10px; }")
        card.setMaximumWidth(880)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(28, 24, 28, 24)
        cl.setSpacing(10)
        icon_path = app_icon_path()
        if icon_path.exists():
            icon = QLabel()
            icon.setPixmap(QPixmap(str(icon_path)).scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            cl.addWidget(icon)
        title = QLabel("三步开始使用 · 打开即用，无需登录")
        title.setStyleSheet("font-size: 18px; font-weight: 700; color: #0f172a;")
        sub = QLabel("把 HIS 导出的 PDF 或手机拍的护理文书照片交给系统：自动识别文字、执行本地规则，列出需要修改的问题和需要人工核对的事项。")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #475467;")
        cl.addWidget(title)
        cl.addWidget(sub)
        steps = QHBoxLayout()
        steps.setSpacing(12)
        for num, head, body in (
            ("1", "新建 / 导入", "新建患者组并导入 PDF 或照片；也可以把文件直接拖进窗口。"),
            ("2", "一键校对", "点击“开始校对”，系统在本地完成识别、字段提取与规则检查。"),
            ("3", "处理与打印", "点击问题可定位原页；处理后打印清单，回 HIS 修改后标记已处理。"),
        ):
            box = QFrame()
            box.setObjectName("stepBox")
            box.setStyleSheet("QFrame#stepBox { background: #f8fafc; border: 1px solid #e4e7ec; border-radius: 8px; }")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 10, 12, 10)
            h = QLabel(f"{num}　{head}")
            h.setStyleSheet("font-weight: 700; color: #0f766e;")
            b = QLabel(body)
            b.setWordWrap(True)
            b.setStyleSheet("color: #475467;")
            bl.addWidget(h)
            bl.addWidget(b)
            steps.addWidget(box)
        cl.addLayout(steps)
        btns = QHBoxLayout()
        self.btn_welcome_demo = primary_button(QPushButton("载入演示病例（模拟数据）"))
        self.btn_welcome_new = QPushButton("新建患者组")
        self.btn_welcome_import = QPushButton("导入文件…")
        self.btn_welcome_demo.clicked.connect(self.load_demo_interactive)
        self.btn_welcome_new.clicked.connect(self.new_case_interactive)
        self.btn_welcome_import.clicked.connect(self.import_files_interactive)
        btns.addWidget(self.btn_welcome_demo)
        btns.addWidget(self.btn_welcome_new)
        btns.addWidget(self.btn_welcome_import)
        btns.addStretch(1)
        cl.addLayout(btns)
        foot = QLabel(f"数据目录：{self.ctx.paths.data_dir}　｜　默认离线，不发起任何网络请求　｜　所有数据仅保存在本机")
        foot.setWordWrap(True)
        foot.setStyleSheet("color: #667085; font-size: 11px;")
        cl.addWidget(foot)
        outer.addStretch(1)
        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)
        return page

    def load_demo_interactive(self) -> None:
        if self._demo_thread is not None and self._demo_thread.isRunning():
            info(self, "演示病例正在载入，请稍候…")
            return
        progress = QProgressDialog("正在生成并校对演示病例（模拟数据，约需十余秒）…", "", 0, 0, self)
        progress.setWindowTitle("载入演示病例")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.show()
        QApplication.processEvents()
        thread = DemoThread(self.ctx, self.ctx.operator, self)
        self._demo_thread = thread

        def done(result: dict[str, Any]) -> None:
            progress.close()
            self._demo_thread = None
            self.refresh_cases(select_case_id=int(result["case_id"]))
            self.statusBar().showMessage(
                f"已载入演示病例 {result.get('case_code', '')}：{result.get('documents', 0)} 份文书，{result.get('issues', 0)} 条待处理问题（模拟数据，可随时作废）",
                8000,
            )

        def failed(message: str) -> None:
            progress.close()
            self._demo_thread = None
            warn(self, f"载入演示病例失败：{message}")

        thread.loaded.connect(done)
        thread.failed.connect(failed)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def show_quick_guide(self) -> None:
        QMessageBox.information(
            self,
            "新手引导",
            "四步完成一次护理文书校对：\n\n"
            "① 新建患者组并导入 HIS 导出的 PDF 或照片（也可以把文件直接拖进窗口）\n"
            "② 点击“开始校对”，系统在本地识别文字并执行规则\n"
            "③ 点击问题清单中的一行可定位原页；处理完成后标记“已处理”或“无需处理”\n"
            "④ 打印/导出清单，回 HIS 修改后选中文书点“标记已在 HIS 修改”\n\n"
            "说明：打开即用、无需登录；默认离线，不发起任何网络请求；\n“未发现已配置规则问题”不等同于绝对合格。",
        )

    def _update_guide(self) -> None:
        steps = ["① 导入文书", "② 开始校对", "③ 处理问题与复核", "④ 打印清单 / 标记已在 HIS 修改"]
        current = 1
        note = "先新建患者组并导入 PDF / 照片；也可以点“载入演示病例”先体验一遍完整流程。"
        if self.current_case_id is not None:
            case = self.ctx.cases.get(self.current_case_id)
            if case:
                stats = case.get("stats") or {}
                docs = int(stats.get("documents") or 0)
                conclusion = stats.get("conclusion") or "未校对"
                issues = stats.get("issues") or {}
                reviews = stats.get("reviews") or {}
                pending_issues = int(issues.get("pending") or 0)
                pending_reviews = int(reviews.get("pending") or 0)
                if docs == 0:
                    current = 1
                    note = "点击上方“导入文件…”，或把 PDF / 照片直接拖进窗口。"
                elif conclusion == "未校对":
                    current = 2
                    note = "点击“开始校对”，系统会自动识别文字并执行本地规则。"
                elif pending_issues or pending_reviews:
                    current = 3
                    note = f"还有待处理问题 {pending_issues} 条、待复核 {pending_reviews} 条；点击清单一行可定位原页。"
                else:
                    current = 4
                    note = "可打印或导出清单；回 HIS 修改后，选中文书点“标记已在 HIS 修改”。"
        spans = []
        for index, text in enumerate(steps, start=1):
            if index == current:
                spans.append(f"<span style='color:#0f766e; font-weight:700;'>{text}</span>")
            else:
                spans.append(f"<span style='color:#98a2b3;'>{text}</span>")
        self.guide_label.setText("　→　".join(spans) + f"　　<span style='color:#344054;'>{note}</span>")

    def _build_menus(self) -> None:
        bar = self.menuBar()
        current = {}
        file_menu = bar.addMenu("文件")
        for text, shortcut, slot in (
            ("新建患者组…", "Ctrl+N", self.new_case_interactive),
            ("导入文件…", "Ctrl+I", self.import_files_interactive),
            ("导入文件夹…", "Ctrl+Shift+I", self.import_folder_interactive),
            ("载入演示病例（模拟数据）", "", self.load_demo_interactive),
        ):
            act = QAction(text, self)
            if shortcut:
                act.setShortcut(shortcut)
            act.triggered.connect(slot)
            file_menu.addAction(act)
        file_menu.addSeparator()
        quit_act = QAction("退出", self)
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        manage_menu = bar.addMenu("管理")
        entries = [
            ("规则台账…", "ledger"),
            ("模板与字段管理…", "templates"),
            ("合并选中的患者组", "merge"),
            ("拆分当前患者组…", "split"),
            ("备份与恢复…", "backup"),
            ("回收站与清理…", "recycle"),
            ("任务队列…", "tasks"),
            ("操作日志…", "logs"),
            ("大模型调用日志…", "ai_calls"),
        ]
        for text, key in entries:
            act = QAction(text, self)
            act.triggered.connect(lambda _checked=False, k=key: self._open_manage(k))
            manage_menu.addAction(act)
        base_menu = manage_menu.addMenu("基础数据 ▾")
        for text, key in (("文书类型管理…", "doc_types"), ("词典管理…", "dictionaries"), ("人员名册…", "roster")):
            act = QAction(text, self)
            act.triggered.connect(lambda _checked=False, k=key: self._open_manage(k))
            base_menu.addAction(act)
        current["manage"] = manage_menu

        settings_menu = bar.addMenu("设置")
        for text, key in (("系统设置…", "settings"), ("大模型辅助设置…", "llm")):
            act = QAction(text, self)
            act.triggered.connect(lambda _checked=False, k=key: self._open_manage(k))
            settings_menu.addAction(act)

        help_menu = bar.addMenu("帮助")
        quick_guide_act = QAction("新手引导", self)
        quick_guide_act.triggered.connect(self.show_quick_guide)
        guide_act = QAction("使用说明", self)
        guide_act.triggered.connect(self.open_guide)
        about_act = QAction("关于 / 版本信息", self)
        about_act.triggered.connect(self.show_about)
        help_menu.addAction(quick_guide_act)
        help_menu.addAction(guide_act)
        help_menu.addAction(about_act)

    # ------------------------------------------------------------------ 顶部标签与患者组列表
    def _refresh_toolbar_labels(self) -> None:
        enabled = self.ctx.settings.llm_enabled
        self.mode_label.setText("大模型辅助已开启" if enabled else "离线模式")
        self.mode_label.setStyleSheet("color: #b54708; font-weight: 700;" if enabled else "color: #067647; font-weight: 700;")
        name = self.ctx.operator.name if self.ctx.operator and self.ctx.operator.is_set else "未选择"
        self.operator_label.setText(f"当前操作人：{name}")

    def _on_filter_changed(self) -> None:
        self.refresh_cases(select_case_id=self.current_case_id)

    def refresh_cases(self, *, select_case_id: int | None = None) -> None:
        keyword = self.keyword_edit.text().strip()
        cases = self.ctx.cases.list(keyword=keyword, conclusion=self.conclusion_combo.currentData(), delivery_mode=self.delivery_combo.currentData())
        self._case_rows = cases
        rows = []
        for case in cases:
            stats = case.get("stats") or {}
            issues = stats.get("issues") or {}
            reviews = stats.get("reviews") or {}
            manual = stats.get("manual") or {}
            issue_pending = issues.get("pending", 0)
            issue_total = sum(issues.values())
            review_pending = reviews.get("pending", 0)
            manual_done = manual.get("ok", 0) + manual.get("issue_found", 0) + manual.get("na", 0)
            manual_total = sum(manual.values())
            conclusion = stats.get("conclusion") or "未校对"
            progress = f"问题 {issue_total - issue_pending}/{issue_total} · 复核 {review_pending}待"
            if manual_total:
                progress += f" · 人工 {manual_done}/{manual_total}"
            rows.append(
                (
                    [case["case_code"], case.get("patient_name") or "", case.get("inpatient_no") or "", conclusion, f"{issue_total}（{issue_pending}待）", f"{review_pending}/{sum(reviews.values())}", progress, (stats.get("updated_at") or case.get("updated_at") or "").replace("T", " ")],
                    case["id"],
                    {3: CONCLUSION_COLORS.get(conclusion, "#475467"), 4: "#b42318" if issue_pending else "#067647"},
                    None,
                )
            )
        fill_table(self.cases_table, rows)
        target = select_case_id if select_case_id is not None else self.current_case_id
        self._updating = True
        try:
            selected_row = -1
            for index, case in enumerate(cases):
                if case["id"] == target:
                    selected_row = index
                    break
            if selected_row < 0 and cases:
                selected_row = 0
            if selected_row >= 0:
                self.cases_table.selectRow(selected_row)
                self.current_case_id = cases[selected_row]["id"]
        finally:
            self._updating = False
        self._sync_workbench(target if target is not None else self.current_case_id)
        if cases:
            self.cases_summary.setText(f"共 {len(cases)} 个患者组（已选 {len(selected_data(self.cases_table))} 个）；可按结论、分娩方式筛选，按住 Ctrl/Shift 可多选后批量打印或校对。")
        else:
            total = self.ctx.repo.count("case_group", "is_void = 0")
            self.cases_summary.setText("没有符合筛选条件的患者组。" if total else "还没有患者组：点击“新建患者组”或“导入文件…”开始，也可以先载入演示病例体验。")

    def _sync_workbench(self, case_id: int | None) -> None:
        has_any = self.ctx.repo.count("case_group", "is_void = 0") > 0
        if case_id is None:
            self.workbench.set_case(None)
            self.stack.setCurrentWidget(self.workbench if has_any else self.welcome)
            self._update_guide()
            return
        self.stack.setCurrentWidget(self.workbench)
        if self.workbench.case_id != case_id:
            self.workbench.set_case(case_id)
        else:
            self.workbench.refresh_all(keep_page=self.workbench.page_index)
        self._update_guide()

    def _on_case_selection(self) -> None:
        if self._updating:
            return
        case_id = current_data(self.cases_table)
        if case_id is None:
            return
        case_id = int(case_id)
        if case_id == self.current_case_id:
            return
        self.current_case_id = case_id
        self._sync_workbench(case_id)

    def selected_case_ids(self) -> list[int]:
        ids = [int(i) for i in selected_data(self.cases_table)]
        if not ids and self.current_case_id is not None:
            ids = [self.current_case_id]
        return ids

    # ------------------------------------------------------------------ 患者组与导入
    def new_case_interactive(self) -> int | None:
        dialog = CaseInfoDialog({"case_code": self.ctx.cases.next_case_code()}, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        values = dialog.values()
        try:
            case_id = self.ctx.cases.create(values, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return None
        self.refresh_cases(select_case_id=case_id)
        return case_id

    def _ensure_case(self) -> int | None:
        if self.current_case_id is not None and self.ctx.cases.get(self.current_case_id) is not None:
            return self.current_case_id
        return self.new_case_interactive()

    def import_files_interactive(self) -> None:
        case_id = self._ensure_case()
        if case_id is None:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "导入文书文件（PDF 或照片；可多选）", "", FILE_FILTER)
        if paths:
            self.import_paths(paths, case_id)

    def import_folder_interactive(self) -> None:
        case_id = self._ensure_case()
        if case_id is None:
            return
        directory = QFileDialog.getExistingDirectory(self, "选择包含文书 PDF/照片的文件夹")
        if not directory:
            return
        root = Path(directory)
        exts = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".bmp", ".tif", ".tiff", ".webp"}
        paths = sorted(str(p) for p in root.rglob("*") if p.is_file() and p.suffix.lower() in exts)
        if not paths:
            info(self, "该文件夹里没有找到 PDF 或照片文件。")
            return
        self.import_paths(paths, case_id)

    def import_paths(self, paths: list[str], case_id: int | None = None) -> list[dict[str, Any]]:
        case_id = case_id if case_id is not None else self._ensure_case()
        if case_id is None or not paths:
            return []
        dialog = QProgressDialog("正在导入…", "", 0, len(paths), self)
        dialog.setWindowTitle("导入进度")
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setValue(0)

        def progress(done: int, total: int, name: str) -> None:
            dialog.setMaximum(total)
            dialog.setValue(done)
            dialog.setLabelText(f"正在导入（{done}/{total}）：{name}")
            QApplication.processEvents()

        try:
            results = self.ctx.documents.import_files(paths, case_id=case_id, operator=self.ctx.operator, progress=progress)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导入失败：{exc}")
            return []
        finally:
            dialog.close()
        ok = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        lines = [f"成功导入 {len(ok)} 个文件，失败 {len(failed)} 个。"]
        if failed:
            lines.append("")
            lines.append("失败原因：")
            for item in failed[:12]:
                lines.append(f"· {item.get('name')}：{item.get('error') or '未知原因'}")
            if len(failed) > 12:
                lines.append(f"…… 另有 {len(failed) - 12} 个失败文件")
        if failed:
            QMessageBox.warning(self, "导入完成（部分失败）", "\n".join(lines))
        else:
            self.statusBar().showMessage(f"已导入 {len(ok)} 个文件到当前患者组", 5000)
        self.refresh_cases(select_case_id=case_id)
        return results

    def void_selected_cases(self) -> None:
        ids = [int(i) for i in selected_data(self.cases_table)]
        if not ids:
            info(self, "请先在左侧选中要作废的患者组。")
            return
        if not confirm(self, f"作废选中的 {len(ids)} 个患者组？原始文件会保留，可在“回收站与清理”中恢复。"):
            return
        for case_id in ids:
            self.ctx.cases.set_void(case_id, True, operator=self.ctx.operator)
        if self.current_case_id in ids:
            self.current_case_id = None
        self.refresh_cases()

    # ------------------------------------------------------------------ 批量校对
    def proofread_selected(self) -> None:
        ids = self.selected_case_ids()
        if not ids:
            info(self, "请先在左侧选择患者组。")
            return
        if not self._batch_tasks:
            self._batch_total = 0
            self._batch_done = 0
            self._batch_failed = 0
            self._batch_cancelled = 0
        submitted = 0
        for case_id in ids:
            self.ctx.audit.record(PROOFREAD, operator=self.ctx.operator, object_type="case", object_id=case_id, detail={"source": "批量/选中校对"})
            task_id = self.ctx.queue.submit("proofread_case", {"case_id": case_id}, object_type="case", object_id=case_id, label=f"校对患者组 #{case_id}")
            self._batch_tasks.add(int(task_id))
            submitted += 1
        self._batch_total += submitted
        if submitted:
            self.statusBar().showMessage(f"已提交 {submitted} 个患者组的校对任务（累计 {self._batch_total} 个）…")
            self._batch_timer.start()
            if self.current_case_id is not None:
                self.workbench.refresh_all(keep_page=self.workbench.page_index)

    def _poll_batch(self) -> None:
        if not self._batch_tasks:
            self._batch_timer.stop()
            return
        finished: list[tuple[int, str]] = []
        for task_id in list(self._batch_tasks):
            task = self.ctx.queue.get(task_id)
            status = "failed" if task is None else str(task.get("status") or "")
            if task is None or status in ("done", "failed", "cancelled"):
                finished.append((task_id, status))
        for task_id, status in finished:
            self._batch_tasks.discard(task_id)
            if status == "done":
                self._batch_done += 1
            elif status == "cancelled":
                self._batch_cancelled += 1
            else:
                self._batch_failed += 1
        remaining = len(self._batch_tasks)
        if remaining:
            self.statusBar().showMessage(f"校对任务进行中：剩余 {remaining} 个（共 {self._batch_total} 个）…")
            return
        self._batch_timer.stop()
        self.refresh_cases(select_case_id=self.current_case_id)
        if self.current_case_id is not None:
            self.workbench.refresh_all(keep_page=self.workbench.page_index)
        total = self._batch_total
        summary = f"成功 {self._batch_done} 个"
        if self._batch_failed:
            summary += f"，失败 {self._batch_failed} 个"
        if self._batch_cancelled:
            summary += f"，取消 {self._batch_cancelled} 个"
        if self._batch_failed or self._batch_cancelled:
            self.statusBar().showMessage(f"批量校对结束：{summary}", 8000)
            warn(self, f"批量校对结束（共 {total} 个）：{summary}。\n\n失败/取消的任务可在“管理 → 任务队列…”中查看原因。", "批量校对结束")
        else:
            self.statusBar().showMessage(f"校对任务已完成（共 {total} 个，{summary}）", 5000)

    # ------------------------------------------------------------------ 打印与导出
    def _codes_for(self, case_ids: list[int]) -> list[str]:
        codes = []
        for case_id in case_ids:
            case = self.ctx.cases.get(case_id)
            if case:
                codes.append(case["case_code"])
        return codes

    def print_selected_preview(self) -> None:
        self._print_or_export_pdf(mode="preview")

    def _print_or_export_pdf(self, *, mode: str) -> None:
        ids = self.selected_case_ids()
        if not ids:
            info(self, "请先选择要打印/导出的患者组。")
            return
        current_doc_title = ""
        current_doc = self.ctx.documents.get(self.workbench.doc_id) if self.workbench.doc_id and self.workbench.case_id in ids else None
        if current_doc is not None and len(ids) == 1:
            current_doc_title = f"{current_doc.get('doc_type_code') or '未分类'} · {current_doc['title']}"
        dialog = PrintOptionsDialog(self.ctx, len(ids), self, for_pdf=(mode == "pdf"), current_doc_title=current_doc_title)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        opts = dialog.options()
        if not opts["kinds"]:
            warn(self, "请至少选择一种清单类型。")
            return
        document_ids: list[int] | None = None
        doc_label = ""
        if opts.get("only_current_doc") and current_doc is not None:
            document_ids = [int(current_doc["id"])]
            doc_label = f"{current_doc.get('doc_type_code') or '未分类'}_{current_doc['title']}"
        landscape = opts["orientation"] == "landscape"
        if mode == "pdf":
            codes = self._codes_for(ids)
            default_name = ExportService.suggest_pdf_name(codes, opts["kinds"], doc_label=doc_label)
            path, _ = QFileDialog.getSaveFileName(self, "导出 PDF", str(self.ctx.paths.exports_dir / default_name), "PDF 文件 (*.pdf)")
            if not path:
                return
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            try:
                written = self.ctx.exports.export_pdf(
                    ids, path, kinds=opts["kinds"], show_name=opts["show_name"], show_inpatient_no=opts["show_inpatient_no"],
                    show_bed_no=opts["show_bed_no"], operator_name=self.ctx.operator.name, only_with_issues=opts["only_with_issues"],
                    orientation=opts["orientation"], operator=self.ctx.operator, document_ids=document_ids,
                )
            except Exception as exc:  # noqa: BLE001
                warn(self, f"导出 PDF 失败：{exc}")
                return
            info(self, f"已导出 PDF：\n{written}")
            return
        html = self.ctx.exports.render_html(
            ids, kinds=opts["kinds"], show_name=opts["show_name"], show_inpatient_no=opts["show_inpatient_no"], show_bed_no=opts["show_bed_no"],
            operator_name=self.ctx.operator.name, only_with_issues=opts["only_with_issues"], orientation=opts["orientation"], document_ids=document_ids,
        )
        self._last_html = html
        self._last_opts = opts
        choice = QMessageBox.question(
            self, "打印清单", "选择“打印预览”可先查看并调整；选择“直接打印”会弹出系统打印对话框。\n\n是否直接打开打印对话框？（选“否”则打开打印预览）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.No,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return
        run_mode = "direct" if choice == QMessageBox.StandardButton.Yes else "preview"

        def record_print() -> None:
            self.ctx.audit.record(PRINT, operator=self.ctx.operator, object_type="case", object_id=",".join(str(c) for c in ids), detail={"kinds": [KIND_TITLES[k] for k in opts["kinds"]], "cases": self._codes_for(ids), "orientation": opts["orientation"], "only_with_issues": opts["only_with_issues"], "document_ids": document_ids})

        try:
            print_lists(self, html, landscape=landscape, mode=run_mode, on_direct_printed=record_print)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"打印失败：{exc}")
            return
        if run_mode == "preview":
            self.ctx.audit.record(PRINT, operator=self.ctx.operator, object_type="case", object_id=",".join(str(c) for c in ids), detail={"kinds": [KIND_TITLES[k] for k in opts["kinds"]], "cases": self._codes_for(ids), "mode": "打印预览", "document_ids": document_ids})

    def export_pdf_selected(self) -> None:
        self._print_or_export_pdf(mode="pdf")

    def export_structured_selected(self) -> None:
        ids = self.selected_case_ids()
        if not ids:
            info(self, "请先选择要导出的患者组。")
            return
        dialog = ExportOptionsDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        opts = dialog.options()
        fmt = opts["fmt"]
        codes = self._codes_for(ids)
        base = ExportService.suggest_structured_name(codes, fmt)
        if fmt == "csv":
            directory = QFileDialog.getExistingDirectory(self, "选择 CSV 导出文件夹", str(self.ctx.paths.exports_dir))
            if not directory:
                return
            target = Path(directory) / base[:-4]
        else:
            filter_text = "Excel 工作簿 (*.xlsx)" if fmt == "xlsx" else "JSON 文件 (*.json)"
            path, _ = QFileDialog.getSaveFileName(self, "导出结构化校对结果", str(self.ctx.paths.exports_dir / base), filter_text)
            if not path:
                return
            if not path.lower().endswith("." + fmt):
                path += "." + fmt
            target = Path(path)
        try:
            written = self.ctx.exports.export_structured(ids, target, fmt, include_identity=opts["include_identity"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导出失败：{exc}")
            return
        info(self, "已导出：\n" + "\n".join(str(p) for p in written))

    # ------------------------------------------------------------------ 管理入口
    def _open_manage(self, key: str) -> None:
        from chartproof.ui import manage_windows

        if key == "merge":
            self.merge_selected_cases()
            return
        if key == "split":
            self.split_current_case()
            return
        if key == "ledger":
            manage_windows.open_ledger(self.ctx, self)
        elif key == "templates":
            manage_windows.open_templates(self.ctx, self)
        elif key == "doc_types":
            manage_windows.open_doc_types(self.ctx, self)
        elif key == "dictionaries":
            manage_windows.open_dictionaries(self.ctx, self)
        elif key == "roster":
            manage_windows.open_roster(self.ctx, self)
        elif key == "backup":
            manage_windows.open_backup(self.ctx, self, on_changed=self.after_maintenance)
        elif key == "recycle":
            manage_windows.open_recycle(self.ctx, self, on_changed=self.after_maintenance)
        elif key == "logs":
            manage_windows.open_logs(self.ctx, self)
        elif key == "ai_calls":
            manage_windows.open_ai_calls(self.ctx, self)
        elif key == "tasks":
            manage_windows.open_tasks(self.ctx, self)
        elif key == "settings":
            if manage_windows.open_settings(self.ctx, self):
                self.after_maintenance()
        elif key == "llm":
            if manage_windows.open_settings(self.ctx, self, focus_llm=True):
                self.after_maintenance()

    # ------------------------------------------------------------------ 合并/拆分患者组、拖拽导入
    def merge_selected_cases(self) -> None:
        ids = [int(i) for i in selected_data(self.cases_table)]
        if len(ids) < 2:
            info(self, "请先在左侧按住 Ctrl/Shift 选中至少两个患者组，再执行合并。")
            return
        codes = self._codes_for(ids)
        if not confirm(self, f"把选中的 {len(ids)} 个患者组（{'、'.join(codes[:5])}）合并到第一个患者组“{codes[0]}”？\n其余患者组作废（可在回收站恢复），文书并入目标组。", "合并患者组确认"):
            return
        try:
            target = self.ctx.cases.merge(ids, target_case_id=ids[0], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.current_case_id = target
        self.refresh_cases(select_case_id=target)

    def split_current_case(self) -> None:
        if self.current_case_id is None:
            info(self, "请先选择要拆分的患者组。")
            return
        docs = self.ctx.documents.list_for_case(self.current_case_id)
        if len(docs) < 2:
            info(self, "当前患者组不足两份文书，无需拆分。")
            return
        dialog = SplitCaseDialog(docs, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        doc_ids = dialog.document_ids()
        if not doc_ids:
            info(self, "没有勾选要拆出的文书。")
            return
        try:
            new_id = self.ctx.cases.split(self.current_case_id, doc_ids, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_cases(select_case_id=new_id)

    def dragEnterEvent(self, event: Any) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls() and any(url.isLocalFile() for url in mime.urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: Any) -> None:
        event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:
        exts = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".bmp", ".tif", ".tiff", ".webp"}
        paths: list[str] = []
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_dir():
                paths.extend(sorted(str(p) for p in path.rglob("*") if p.is_file() and p.suffix.lower() in exts))
            elif path.is_file() and path.suffix.lower() in exts:
                paths.append(str(path))
        if not paths:
            info(self, "没有可导入的 PDF 或图片文件（支持 PDF、JPG、JPEG、PNG、HEIC/HEIF、BMP、TIFF、WebP；BMP/TIFF/WebP 建议先转为 JPG/PNG 以提高识别质量）。")
            return
        case_id = self._ensure_case()
        if case_id is not None:
            self.import_paths(paths, case_id)
        event.acceptProposedAction()

    def after_maintenance(self) -> None:
        """管理操作（设置、恢复、清理等）之后的界面刷新。"""
        self.ctx.refresh_settings()
        self._refresh_toolbar_labels()
        self.refresh_cases(select_case_id=self.current_case_id)

    def open_guide(self) -> None:
        root = Path(self.ctx.paths.install)
        for candidate in (root / "docs" / "使用说明.md", root / "使用说明.md", root / "README.md"):
            if candidate.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(candidate)))
                return
        info(self, "未找到使用说明文档（docs/使用说明.md）。", "使用说明")

    def show_about(self) -> None:
        QMessageBox.information(self, "关于 / 版本信息", version_text(self.ctx))

    def closeEvent(self, event: Any) -> None:
        if self._demo_thread is not None and self._demo_thread.isRunning():
            if not confirm(self, "演示病例正在生成并校对，退出需要等待其完成（最多约 30 秒）。确定退出吗？", "退出确认"):
                event.ignore()
                return
            self.statusBar().showMessage("正在等待演示病例生成完成…")
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            QApplication.processEvents()
            try:
                finished = self._demo_thread.wait(30000)
            finally:
                QApplication.restoreOverrideCursor()
            if not finished:
                warn(self, "演示病例仍在生成，请稍候几秒再退出。", "暂时无法退出")
                event.ignore()
                return
        if self._batch_tasks:
            if not confirm(self, "还有批量校对任务在进行，确定退出吗？退出后未完成的页不会保留。", "退出确认"):
                event.ignore()
                return
        active_tasks = self.ctx.queue.list(status="running") + self.ctx.queue.list(status="queued")
        for row in active_tasks:
            self.ctx.queue.cancel(int(row["id"]))
        if active_tasks or self._batch_tasks:
            self.statusBar().showMessage("正在取消未完成的后台任务…")
            QApplication.processEvents()
        event.accept()


__all__ = ["ExportOptionsDialog", "MainWindow", "PrintOptionsDialog"]

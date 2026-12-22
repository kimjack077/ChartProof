"""程序入口：打开即用（无需登录）→ 单实例锁 → 装配服务 → 主窗口（V7 3.1、FR-38、FR-50）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from chartproof.config import AppPaths, app_icon_path
from chartproof.operator import Operator
from chartproof.ui.context import AppContext
from chartproof.ui.main_window import MainWindow


def _acquire_instance_lock(paths: AppPaths):
    """同一数据目录只允许一个桌面实例运行；成功返回 QLockFile，已有实例运行返回 None。"""
    lock = QLockFile(str(paths.data_dir / ".chartproof.lock"))
    lock.setStaleLockTime(0)  # 由 QLockFile 通过进程号判断残留锁，不按超时抢占正在运行的实例
    return lock if lock.tryLock(100) else None


def _auto_operator(ctx: AppContext) -> None:
    """无需登录/选择操作人：优先沿用上次记住的人员；否则使用本机默认操作人，打开即用。"""
    ctx.refresh_settings()
    last_id = ctx.settings.get("operator.last_staff_id")
    if last_id:
        row = ctx.repo.get("staff", int(last_id))
        if row and row.get("enabled"):
            try:
                ctx.set_operator(ctx.session.select(int(last_id), remember=True))
                return
            except Exception:  # noqa: BLE001
                pass
    ctx.set_operator(Operator(name="本机操作人", temporary=True))


def self_test(out_path: str | None = None) -> int:
    """离线自检（供打包后的 exe 验证运行时/预置/OCR/PDF 导出/GUI）：不发起网络请求、不读写用户正式数据目录。"""
    import json
    import os
    import tempfile
    import time
    import traceback

    report: dict = {"ok": False, "checks": {}, "errors": []}
    tmp: Path | None = None
    ctx = None
    try:
        from chartproof.config import AppPaths
        from chartproof.version import version_info

        detected = AppPaths.detect()
        report["install_dir"] = str(detected.install)
        report["presets_dir"] = str(detected.presets_dir)
        tmp = Path(tempfile.mkdtemp(prefix="chartproof_selftest_"))
        paths = AppPaths(data_dir=tmp / "data", install=detected.install)
        from chartproof.ui.context import AppContext

        ctx = AppContext(paths)
        info = version_info(ctx)
        rule_count = ctx.repo.count("rule")
        pt_count = ctx.repo.count("problem_type")
        tpl_count = ctx.repo.count("doc_template")
        qs_count = ctx.repo.count("quality_standard")
        ocr_models = len(info["ocr"]["files"])
        report["checks"]["presets"] = {"ok": rule_count >= 50 and pt_count >= 90 and tpl_count >= 12 and qs_count >= 95 and ocr_models >= 3, "rules": rule_count, "problem_types": pt_count, "templates": tpl_count, "quality_standards": qs_count, "ocr_models": ocr_models}
        report["versions"] = {k: info.get(k) for k in ("app_version", "schema_version", "presets_version", "rules_total", "problem_types", "templates_total", "quality_standards")}
        # 本地 OCR 引擎实际加载并识别一张空白图（验证随包模型与推理运行时可用，离线）
        import numpy as np

        t0 = time.perf_counter()
        lines = ctx.recognizer.recognize(np.full((120, 320, 3), 255, dtype=np.uint8), page_index=1)
        report["checks"]["ocr_engine"] = {"ok": True, "elapsed_s": round(time.perf_counter() - t0, 2), "lines": len(lines)}
        # 若设置了 QT_QPA_PLATFORM（如 offscreen），先创建完整的 QApplication，后续 PDF 导出与主窗口共用
        qapp = None
        use_gui = bool(os.environ.get("QT_QPA_PLATFORM"))
        if use_gui:
            qapp = QApplication.instance() or QApplication([])
        # Qt 打印引擎导出 PDF
        from chartproof.services.exports import html_to_pdf

        pdf_path = tmp / "selftest.pdf"
        html_to_pdf("<html><body><h1>ChartProof 自检</h1><p>文本层与 PDF 导出自检</p></body></html>", pdf_path)
        report["checks"]["pdf_export"] = {"ok": pdf_path.exists() and pdf_path.read_bytes()[:4] == b"%PDF"}
        # 验证主窗口能装配并渲染
        if use_gui and qapp is not None:
            from chartproof.ui.main_window import MainWindow

            window = MainWindow(ctx)
            window.show()
            qapp.processEvents()
            report["checks"]["gui"] = {"ok": window.cases_table is not None and window.workbench is not None, "operator": window.operator_label.text()}
            window.close()
            window.deleteLater()
            qapp.processEvents()
        report["ok"] = all(bool(v.get("ok")) for v in report["checks"].values()) and not report["errors"]
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["trace"] = traceback.format_exc()
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001
                pass
        if tmp is not None:
            import shutil as _shutil

            _shutil.rmtree(tmp, ignore_errors=True)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if out_path:
        try:
            Path(out_path).write_text(text, encoding="utf-8")
        except OSError:
            pass
    print(text)
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    if "--self-test" in args:
        out_path = None
        for index, arg in enumerate(args):
            if arg.startswith("--self-test-out="):
                out_path = arg.split("=", 1)[1]
            elif arg == "--self-test-out" and index + 1 < len(args):
                out_path = args[index + 1]
        return self_test(out_path)
    app = QApplication(args)
    app.setApplicationName("ChartProof")
    app.setApplicationDisplayName("护理病例校对审核系统")
    app.setOrganizationName("ChartProof")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei", 9))
    icon = app_icon_path()
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    # 打开即用：不弹出登录/选择操作人/首次运行数据目录对话框；默认数据目录自动创建，可在“设置 → 数据目录”中迁移
    paths = AppPaths.detect()
    try:
        paths.data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        QMessageBox.critical(None, "启动失败", f"无法创建数据目录：\n{paths.data_dir}\n{exc}")
        return 2
    lock = _acquire_instance_lock(paths)
    if lock is None:
        QMessageBox.information(
            None,
            "ChartProof 已在运行",
            f"护理病例校对审核系统已经在运行中（数据目录：{paths.data_dir}）。\n\n"
            "请切换到已打开的窗口；如需重新打开，请先关闭已有窗口。",
        )
        return 0
    try:
        try:
            ctx = AppContext(paths)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(None, "启动失败", f"无法加载预置数据或打开数据库：\n{exc}\n\n请检查安装文件是否完整，或联系技术维护人员。")
            return 2
        _auto_operator(ctx)
        ctx.startup_maintenance()
        window = MainWindow(ctx)
        window.show()
        smoke_ms = os.environ.get("CHART_PROOF_SMOKE_QUIT_MS", "")
        if smoke_ms.isdigit():
            QTimer.singleShot(int(smoke_ms), app.quit)
        if ctx.startup_notes:
            notes = "\n".join(ctx.startup_notes)
            QTimer.singleShot(600, lambda: QMessageBox.warning(window, "启动提示", notes))
        code = app.exec()
        ctx.close()
        return code
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())

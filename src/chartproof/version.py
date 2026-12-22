"""版本与组件信息（V7 FR-41、FR-42）：软件版本、OCR 模型、词典/名册/模板/规则版本、组件版本清单、数据库结构版本。"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
from typing import Any

from chartproof import __version__
from chartproof.util import human_size


def component_versions() -> list[tuple[str, str]]:
    names = ("PySide6", "rapidocr", "onnxruntime", "numpy", "opencv-python-headless", "Pillow", "pillow-heif", "pypdfium2", "pdfplumber", "openpyxl", "PyYAML", "pydantic", "reportlab")
    out: list[tuple[str, str]] = []
    for name in names:
        try:
            out.append((name, metadata.version(name)))
        except metadata.PackageNotFoundError:
            out.append((name, "未安装"))
    return out


def ocr_model_info(paths: Any = None) -> dict[str, Any]:
    """随包 OCR 模型信息（文件名、大小）。"""
    candidates: list[Path] = []
    if paths is not None and getattr(paths, "models_dir", None):
        candidates.append(Path(paths.models_dir) / "ocr")
    try:
        import rapidocr

        candidates.append(Path(rapidocr.__file__).resolve().parent / "models")
    except Exception:  # noqa: BLE001
        pass
    files: list[dict[str, Any]] = []
    directory = next((c for c in candidates if c.exists()), None)
    if directory is not None:
        for file in sorted(directory.rglob("*")):
            if file.is_file() and file.suffix.lower() in (".onnx", ".yaml", ".yml", ".txt"):
                files.append({"name": file.name, "path": str(file), "size": file.stat().st_size, "size_label": human_size(file.stat().st_size)})
    return {"directory": str(directory) if directory else "", "files": files}


def version_info(ctx: Any = None) -> dict[str, Any]:
    info: dict[str, Any] = {
        "app_version": __version__,
        "python": "",
        "components": component_versions(),
        "ocr": ocr_model_info(getattr(ctx, "paths", None) if ctx is not None else None),
        "data_dir": str(ctx.paths.data_dir) if ctx is not None else "",
    }
    import platform

    info["python"] = platform.python_version()
    info["platform"] = platform.platform()
    if ctx is None:
        return info
    repo = ctx.repo
    schema_version = repo.scalar("SELECT MAX(version) FROM schema_version")
    info["schema_version"] = schema_version
    info["presets_version"] = ctx.presets.pack_version
    info["rules_total"] = repo.count("rule")
    info["rules_user_modified"] = repo.count("rule", "user_modified = 1")
    info["templates_total"] = repo.count("doc_template")
    info["templates_enabled"] = repo.count("doc_template", "status = 'enabled'")
    info["dictionaries_total"] = repo.count("dictionary")
    info["roster_total"] = repo.count("staff")
    info["problem_types"] = repo.count("problem_type")
    info["quality_standards"] = repo.count("quality_standard")
    info["db_size"] = human_size(ctx.paths.db_path.stat().st_size) if ctx.paths.db_path.exists() else "—"
    info["backup_root"] = str(ctx.backup.backup_root())
    return info


def version_text(ctx: Any = None) -> str:
    info = version_info(ctx)
    lines = [
        f"软件版本：ChartProof {info['app_version']}（护理病例校对审核系统）",
        f"数据目录：{info['data_dir'] or '—'}",
        f"数据库结构版本：{info.get('schema_version', '—')}（{info['db_size']}）",
        f"预置包版本：{info.get('presets_version', '—')}",
        f"规则：{info.get('rules_total', 0)} 条（用户修改 {info.get('rules_user_modified', 0)} 条）　问题类型：{info.get('problem_types', 0)} 类　质量评价标准：{info.get('quality_standards', 0)} 项",
        f"文书模板：{info.get('templates_total', 0)} 份（启用 {info.get('templates_enabled', 0)} 份）　词典词条：{info.get('dictionaries_total', 0)} 条　名册人数：{info.get('roster_total', 0)} 人",
        f"Python：{info['python']}　平台：{info['platform']}",
        "",
        "组件版本清单：",
    ]
    lines.extend(f"  {name} {ver}" for name, ver in info["components"])
    lines.append("")
    lines.append(f"OCR 模型（{info['ocr']['directory'] or '未找到随包模型目录'}）：")
    if info["ocr"]["files"]:
        lines.extend(f"  {f['name']}（{f['size_label']}）" for f in info["ocr"]["files"])
    else:
        lines.append("  未发现模型文件")
    lines.append("")
    lines.append("本软件为本地离线运行；不提供在线检查更新。大模型辅助默认关闭，关闭时软件不发起任何网络请求。")
    return "\n".join(lines)


__all__ = ["component_versions", "ocr_model_info", "version_info", "version_text"]

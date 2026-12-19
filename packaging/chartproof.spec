# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（V7 FR-42）。

在项目根目录执行：
    .venv/Scripts/python -m PyInstaller packaging/chartproof.spec --noconfirm --clean
产物：dist/ChartProof/ChartProof.exe（onedir，随带 Python 运行时、PySide6、OCR 模型、预置数据）。
随后用 Inno Setup 编译 packaging/chartproof.iss 生成离线安装包。
"""

from pathlib import Path

import rapidocr
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
RAPIDOCR_DIR = Path(rapidocr.__file__).resolve().parent
MODELS_DIR = RAPIDOCR_DIR / "models"

block_cipher = None
datas = [
    (str(ROOT / "src" / "chartproof" / "presets"), "presets"),
    (str(ROOT / "src" / "chartproof" / "assets"), "assets"),
    (str(ROOT / "src" / "chartproof" / "llm_defaults.json"), "chartproof"),
    (str(ROOT / "docs"), "docs"),
    (str(ROOT / "README.md"), "."),
]
# rapidocr 的数据文件（config.yaml、default_models.yaml）与随包模型必须保持在其包目录下，代码才能离线找到
datas += collect_data_files("rapidocr")
# pdfminer.six 的字符映射表（pdfplumber 提取中文/特殊字符需要）
datas += collect_data_files("pdfminer")
if MODELS_DIR.is_dir():
    print("rapidocr 随包模型：", sorted(p.name for p in MODELS_DIR.glob("*.onnx")))
else:
    print("警告：未找到 rapidocr 随包模型目录，安装包可能无法离线 OCR：", MODELS_DIR)

hiddenimports = [
    "chartproof.launch",
    "chartproof.ui.context",
    "chartproof.ui.main_window",
    "chartproof.ui.workbench",
    "chartproof.ui.ledger_window",
    "chartproof.ui.template_window",
    "chartproof.ui.manage_windows",
    "chartproof.ui.printing",
    "chartproof.ui.preview",
    "chartproof.ui.operator_dialog",
    "chartproof.simdocs",
    "yaml",
    "openpyxl",
    "pypdfium2",
    "pdfplumber",
    "PIL",
    "pillow_heif",
] + collect_submodules("rapidocr")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff", "tests", "tools"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ChartProof",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "packaging" / "chartproof.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ChartProof",
    contents_directory=".",  # 让 presets/models/docs 与 ChartProof.exe 同级，安装目录即数据目录（只读预置）
)

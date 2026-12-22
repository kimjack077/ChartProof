"""生成交付资料（V7 11.2、11.3）：规则台账（Excel/JSON/CSV）、应有文书清单、模拟样本、版本清单与依赖锁定清单。

全部为自造数据，不含真实患者信息。用法（项目根目录）：.venv/Scripts/python tools/make_deliverables.py
"""

from __future__ import annotations

import csv
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartproof.config import AppPaths  # noqa: E402
from chartproof.ledger import quality_standard_rows  # noqa: E402
from chartproof.simdocs import generate_samples  # noqa: E402
from chartproof.ui.context import AppContext  # noqa: E402
from chartproof.util import now_iso, remove_tree, sha256_file, write_json_atomic  # noqa: E402
from chartproof.version import ocr_model_info, version_info  # noqa: E402

EXPECTED_DOC_ROWS = [
    ("体温单", "TW", "95.6%", "97.0%", "所有病例", "所有病例"),
    ("医嘱单", "YZ", "86.7%", "85.9%", "所有病例", "所有病例"),
    ("新生儿单", "XSE", "85.4%", "85.1%", "所有病例", "所有病例"),
    ("分娩单", "FM", "86.0%", "4.0%", "顺产应有；剖宫产基本没有", "顺产"),
    ("核查单", "HC", "86.5%", "8.2%", "顺产应有；剖宫产基本没有", "顺产"),
    ("产程单", "CC", "83.6%", "17.3%", "顺产应有；剖宫产少数有", "顺产"),
    ("体征单", "TZ", "81.1%", "20.1%", "顺产多有；剖宫产少数有", "顺产"),
    ("待产单", "DC", "59.6%", "76.6%", "剖宫产多有；顺产约六成", "剖宫产"),
    ("催产单", "CY", "26.6%", "10.1%", "按情形（催产）", "按情形：催产"),
    ("血糖单", "XT", "17.8%", "17.7%", "按情形（血糖监测医嘱）", "按情形：血糖监测"),
    ("护理单", "HL", "8.2%", "1.1%", "适用条件待确认", "待科室确认"),
    ("病重单", "BZ", "3.4%", "5.1%", "按情形（下病重或转 ICU）", "按情形：下病重/转 ICU"),
]


def main() -> int:
    deliverables = ROOT / "deliverables"
    deliverables.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="cp_deliv_"))
    paths = AppPaths(data_dir=tmp / "data", install=ROOT)
    ctx = AppContext(paths)
    try:
        # 0) 先把标准用例全部运行一遍并把实际结果写回台账（这样导出的台账与测试用例带运行结果）
        results = ctx.rules.run_tests()
        failed = [r for r in results if not r.passed]
        print(f"规则标准用例：共 {len(results)} 个，通过 {len(results) - len(failed)}，未通过 {len(failed)}")
        for r in failed[:10]:
            print("  未通过：", r.rule_no, r.case_no, r.expected, "→", r.actual, r.diff_reason[:80])
        # 1) 规则台账：xlsx / json / csv
        xlsx = ctx.rules.export_ledger(deliverables / "规则台账_94类问题类型与规则映射.xlsx", fmt="xlsx")
        json_path = ctx.rules.export_ledger(deliverables / "规则台账_94类问题类型与规则映射.json", fmt="json")
        csv_path = ctx.rules.export_ledger(deliverables / "94类问题类型-规则映射表.csv", fmt="csv")
        print("台账导出：", xlsx.name, json_path.name, csv_path.name)
        # 1.1) 需求方质量评价标准（95 项）对照表
        standards_csv = deliverables / "质量评价标准_95项-规则映射表.csv"
        with open(standards_csv, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(quality_standard_rows(ctx.rules.ledger()))
        print("质量评价标准对照表已导出：", standards_csv.name)
        # 2) 应有文书清单（初稿，待科室确认）
        with open(deliverables / "应有文书清单_初稿_待科室确认.csv", "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["文书", "编码", "顺产出现率", "剖宫产出现率", "初步归类（V7 6.9）", "本系统默认建议", "确认状态"])
            for row in EXPECTED_DOC_ROWS:
                writer.writerow([*row[:6], "待科室确认"])
        print("应有文书清单已导出")
        # 3) 模拟样本（标准病例 + 缺陷病例 + 答案卡 + 图片型样本 + 照片 + 配套模板）
        sim_dir = deliverables / "模拟样本"
        remove_tree(sim_dir)
        result = generate_samples(sim_dir, with_defects=True, write_templates=True)
        print(f"模拟样本：{len(result['standard']['documents'])} 份标准 + {len(result['defects']['documents'])} 份缺陷 + {len(result['images'])} 个图片型样本 + {len(result['templates'])} 份模板")
        # 4) 版本清单与依赖锁定
        info = version_info(ctx)
        info.pop("data_dir", None)
        info.pop("backup_root", None)
        info["generated_at"] = now_iso()
        info["install_requirements"] = "Windows 10/11 64 位；Python 3.11（安装包已随带运行时）；默认离线；OCR 模型随包（RapidOCR 自带的 PP-OCR 模型）"
        ocr = ocr_model_info(paths)
        info["ocr_models"] = [{"name": f["name"], "size": f["size"], "size_label": f["size_label"], "sha256": sha256_file(f["path"])} for f in ocr["files"]]
        preset_hashes = []
        for file in sorted((SRC / "chartproof" / "presets").rglob("*")):
            if file.is_file() and file.suffix in (".json",):
                preset_hashes.append({"file": file.relative_to(SRC).as_posix(), "sha256": sha256_file(file), "size": file.stat().st_size})
        info["presets_files"] = preset_hashes
        info["source_files"] = [
            {"file": f.relative_to(ROOT).as_posix(), "sha256": sha256_file(f)}
            for f in sorted((SRC / "chartproof").rglob("*.py"))
        ]
        info["platform"] = platform.platform()
        try:
            from importlib import metadata as _metadata

            inno = "Inno Setup 6.7.4（已编译 ChartProof-Setup-0.1.0.exe）" if (ROOT / ".local" / "inno" / "ISCC.exe").exists() else "未安装（安装脚本 packaging/chartproof.iss 已提供）"
            info["build_tools"] = {"pyinstaller": _metadata.version("pyinstaller"), "inno_setup": inno}
        except Exception:  # noqa: BLE001
            info["build_tools"] = {"pyinstaller": "未安装", "inno_setup": "未安装"}
        write_json_atomic(deliverables / "版本清单.json", info)
        print("版本清单.json 已生成（源文件", len(info["source_files"]), "个，预置文件", len(preset_hashes), "个）")
        # 依赖锁定
        try:
            freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=60, check=False).stdout
            (deliverables / "requirements.lock").write_text(freeze, encoding="utf-8")
            print("requirements.lock 已生成")
        except Exception as exc:  # noqa: BLE001
            print("生成 requirements.lock 失败：", exc)
    finally:
        ctx.close()
        remove_tree(tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""生成开发自造的模拟文书样本（12 类、标准病例 + 缺陷病例 + 答案卡 + 配套模板）。

用法（在项目根目录执行）：
    .venv/Scripts/python tools/make_sim_docs.py --out sim_samples
    .venv/Scripts/python tools/make_sim_docs.py --write-presets   # 只刷新预置模板 JSON
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartproof.simdocs import DOC_CODES, generate_samples, write_preset_templates  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 ChartProof 模拟文书样本与配套模板（全部为自造数据）")
    parser.add_argument("--out", default=str(ROOT / "sim_samples"), help="输出目录（默认项目根目录下 sim_samples）")
    parser.add_argument("--no-defects", action="store_true", help="只生成标准病例，不生成缺陷病例")
    parser.add_argument("--no-templates", action="store_true", help="不在输出目录附带模板 JSON")
    parser.add_argument("--write-presets", action="store_true", help="把 12 类配套模板写入 src/chartproof/presets/templates 后退出")
    args = parser.parse_args()
    if args.write_presets:
        written = write_preset_templates(ROOT / "src" / "chartproof" / "presets" / "templates")
        print(f"已写入 {len(written)} 份预置模板：{written[0].parent}")
        return 0
    result = generate_samples(args.out, with_defects=not args.no_defects, write_templates=not args.no_templates)
    print(f"模拟样本已生成：{result['dir']}")
    print(f"  标准病例：{len(result['standard']['documents'])} 份文书（{len(DOC_CODES)} 类齐全）")
    print(f"  缺陷病例：{len(result['defects'].get('documents', [])) if result.get('defects') else 0} 份文书（含答案卡 expected_issues={result.get('defects', {}).get('expected_issues', []) if result.get('defects') else []}）")
    print(f"  图片型样本与照片：{len(result.get('images', []))} 个")
    print(f"  配套模板：{len(result.get('templates', []))} 份")
    print(f"  答案卡：{Path(result['standard']['dir']) / 'answer_card.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

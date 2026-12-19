"""独立的 PDF 导出子进程（Qt 的打印引擎只能在主线程使用，网页版请求线程通过此入口调用）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from chartproof.config import AppPaths
from chartproof.operator import Operator


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chartproof.web.pdf_export")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--install", default="")
    parser.add_argument("--case-id", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--kinds", default="issues,reviews,checks")
    parser.add_argument("--show-name", default="1")
    parser.add_argument("--show-inpatient-no", default="1")
    parser.add_argument("--show-bed-no", default="1")
    parser.add_argument("--operator-name", default="本机操作人")
    parser.add_argument("--orientation", default="portrait")
    args = parser.parse_args(argv)

    from chartproof.ui.context import AppContext

    install = Path(args.install) if args.install else AppPaths.detect().install
    paths = AppPaths(data_dir=Path(args.data_dir), install=install)
    ctx = AppContext(paths)
    try:
        op = Operator(name=args.operator_name or "本机操作人", temporary=True)
        ctx.set_operator(op)
        kinds = [k for k in args.kinds.split(",") if k in ("issues", "reviews", "checks")] or ["issues", "reviews", "checks"]
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        written = ctx.exports.export_pdf(
            [args.case_id],
            out,
            kinds=kinds,
            show_name=args.show_name == "1",
            show_inpatient_no=args.show_inpatient_no == "1",
            show_bed_no=args.show_bed_no == "1",
            operator_name=op.name,
            orientation=args.orientation if args.orientation in ("portrait", "landscape") else "portrait",
            operator=op,
        )
        print(json.dumps({"ok": True, "path": str(written), "name": out.name}, ensure_ascii=False))
        return 0
    finally:
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

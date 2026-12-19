"""本机实测脚本（V7 10.1、10.5）：用真实照片、模拟 PDF（文本层与图片型）记录耗时、内存与失败原因。

输出 JSON 到 .local/实测数据.json；真实照片含患者信息，结果只保存在本机 .local/，不进入交付物。
用法（项目根目录）：.venv/Scripts/python tools/measure_photos.py
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartproof.config import AppPaths  # noqa: E402
from chartproof.operator import Operator  # noqa: E402
from chartproof.simdocs import generate_samples  # noqa: E402
from chartproof.ui.context import AppContext  # noqa: E402
from chartproof.util import now_iso, remove_tree, write_json_atomic  # noqa: E402
from chartproof.version import version_info  # noqa: E402


def _mb(value: int) -> float:
    return round(value / 1024 / 1024, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--photos", default=str(ROOT / "病例照片"), help="真实照片目录（本机实测用，勿提交到仓库）")
    parser.add_argument("--data-dir", default=str(ROOT / ".local" / "measure_data"))
    parser.add_argument("--sim-dir", default=str(ROOT / ".local" / "measure_samples"))
    parser.add_argument("--out", default=str(ROOT / ".local" / "实测数据.json"))
    args = parser.parse_args()
    photos_dir = Path(args.photos)
    photos = sorted(photos_dir.glob("*.jpg")) + sorted(photos_dir.glob("*.jpeg")) + sorted(photos_dir.glob("*.png"))
    if not photos:
        print(f"没有找到照片：{photos_dir}")
        return 1
    data_dir = Path(args.data_dir)
    remove_tree(data_dir)
    paths = AppPaths(data_dir=data_dir, install=ROOT)
    ctx = AppContext(paths)
    op = Operator(name="本机实测", temporary=True)
    ctx.set_operator(op)
    report: dict = {
        "generated_at": now_iso(),
        "environment": {"platform": platform.platform(), "python": platform.python_version(), "processor": platform.processor() or platform.machine(), "cpu_count": __import__("os").cpu_count()},
        "versions": version_info(ctx),
        "sim_text_pdf": {},
        "sim_image_pdf": {},
        "photos_single": [],
        "photos_full_run": {},
    }
    samples = generate_samples(args.sim_dir, with_defects=True, write_templates=False)

    # 1) 模拟 PDF：文本层直接提取（12 类标准病例）
    card_dir = Path(samples["standard"]["dir"])
    card = json.loads((card_dir / "answer_card.json").read_text(encoding="utf-8"))
    ident = card["identity"]
    case_id = ctx.cases.create({"patient_name": ident["patient_name"], "inpatient_no": ident["inpatient_no"], "department": ident["department"], "bed_no": ident["bed_no"]}, operator=op)
    ctx.cases.set_profile(case_id, card["profile"], operator=op)
    for item in card["documents"]:
        res = ctx.documents.import_files([card_dir / item["file"]], case_id=case_id, operator=op)[0]
        ctx.documents.set_doc_type(res["document_id"], item["doc_type"], operator=op)
    tracemalloc.start()
    t0 = time.perf_counter()
    summary = ctx.proofreader.proofread_case(case_id, operator=op)
    elapsed = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    pages = ctx.repo.query("SELECT pipeline, text_layer_status, mean_confidence FROM document_page WHERE document_id IN (SELECT id FROM document WHERE case_id = ?)", (case_id,))
    report["sim_text_pdf"] = {
        "documents": len(card["documents"]),
        "pages": len(pages),
        "pipelines": {p: sum(1 for x in pages if x["pipeline"] == p) for p in {x["pipeline"] for x in pages}},
        "elapsed_s": round(elapsed, 2),
        "peak_python_mb": _mb(peak),
        "rules_run": summary["rules_run"],
        "issues": summary["issues"],
        "reviews": summary["reviews"],
        "conclusions": {d["doc_type_code"]: d["conclusion"] for d in ctx.documents.list_for_case(case_id) if d.get("doc_type_code")},
        "note": "文本层页面直接提取；首页抽样核对会调用一次 OCR 验证文本层与页面显示一致",
    }
    print(f"[文本层 PDF] 12 份 {elapsed:.1f}s，峰值 Python 内存 {_mb(peak)} MB，结论分布 {set(report['sim_text_pdf']['conclusions'].values())}")

    # 2) 模拟 PDF：图片型（无文本层，整页 OCR）
    img_pdf = next(Path(p) for p in samples["images"] if p.endswith(".pdf"))
    case2 = ctx.cases.create({"patient_name": "测试患者甲", "inpatient_no": "T000001"}, operator=op)
    doc_id = ctx.documents.import_files([img_pdf], case_id=case2, operator=op, doc_type="TW")[0]["document_id"]
    tracemalloc.start()
    t0 = time.perf_counter()
    summary2 = ctx.proofreader.proofread_case(case2, operator=op)
    elapsed2 = time.perf_counter() - t0
    _, peak2 = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    page_row = ctx.documents.page(doc_id, 1)
    fields = ctx.repo.list("field_value", "document_id = ?", (doc_id,))
    report["sim_image_pdf"] = {
        "pages": 1,
        "elapsed_s": round(elapsed2, 2),
        "peak_python_mb": _mb(peak2),
        "pipeline": page_row.get("pipeline"),
        "text_layer_status": page_row.get("text_layer_status"),
        "mean_confidence": page_row.get("mean_confidence"),
        "blocks": ctx.repo.count("ocr_block", "page_id = ?", (page_row["id"],)),
        "fields": len(fields),
        "conclusion": ctx.documents.get(doc_id)["conclusion"],
        "issues": summary2["issues"],
        "reviews": summary2["reviews"],
    }
    print(f"[图片型 PDF] 1 页 OCR {elapsed2:.2f}s，识别块 {report['sim_image_pdf']['blocks']}，字段 {len(fields)}，结论 {report['sim_image_pdf']['conclusion']}")

    # 3) 真实照片：逐张预处理 + OCR（记录每张耗时、峰值内存、文字块、置信度、双页拆分）
    out_dir = data_dir / "photo_work"
    for index, path in enumerate(photos, start=1):
        tracemalloc.start()
        t0 = time.perf_counter()
        try:
            outputs = ctx.recognizer.photo_pages(path, out_dir / f"p{index}", page_index=index)
            error = ""
        except Exception as exc:  # noqa: BLE001
            outputs = []
            error = f"{type(exc).__name__}: {exc}"
        elapsed_one = time.perf_counter() - t0
        _, peak_one = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        sheets = []
        for out in outputs:
            confs = [ln.confidence for ln in out.lines if ln.confidence is not None]
            sheets.append(
                {
                    "sheet_index": out.sheet_index,
                    "width": out.width,
                    "height": out.height,
                    "blocks": len(out.lines),
                    "mean_confidence": round(sum(confs) / len(confs), 3) if confs else None,
                    "elapsed_s": out.elapsed,
                    "text_preview": " ".join(ln.text for ln in out.lines[:6])[:80],
                }
            )
        report["photos_single"].append(
            {"file": path.name, "size_mb": round(path.stat().st_size / 1024 / 1024, 2), "sheets": len(outputs), "per_sheet": sheets, "elapsed_s": round(elapsed_one, 2), "peak_python_mb": _mb(peak_one), "error": error}
        )
        print(f"[照片 {index}/{len(photos)}] {path.name}: {len(outputs)} 页，{round(elapsed_one, 2)}s，峰值 {_mb(peak_one)} MB，错误：{error or '无'}")

    # 4) 真实照片整组流程：12 张照片合并为一份文书 → 校对（预处理/识别/质量检查/规则）
    case3 = ctx.cases.create({"patient_name": "照片实测病例（代号）"}, operator=op)
    t0 = time.perf_counter()
    import_result = ctx.documents.import_files(photos, case_id=case3, operator=op)
    import_elapsed = time.perf_counter() - t0
    doc3 = import_result[0]["document_id"]
    page_count = ctx.documents.get(doc3)["page_count"]
    tracemalloc.start()
    t0 = time.perf_counter()
    summary3 = ctx.proofreader.proofread_case(case3, operator=op)
    run_elapsed = time.perf_counter() - t0
    _, peak3 = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    reviews = ctx.repo.list("review_item", "case_id = ?", (case3,))
    report["photos_full_run"] = {
        "photos": len(photos),
        "import_elapsed_s": round(import_elapsed, 2),
        "page_count": page_count,
        "proofread_elapsed_s": round(run_elapsed, 2),
        "peak_python_mb": _mb(peak3),
        "blocks": ctx.repo.count("ocr_block", "page_id IN (SELECT id FROM document_page WHERE document_id = ?)", (doc3,)),
        "fields": len(ctx.repo.list("field_value", "document_id = ?", (doc3,))),
        "zoom_s": 2,
        "conclusion": ctx.documents.get(doc3)["conclusion"],
        "conclusion_reason": ctx.documents.get(doc3).get("conclusion_reason"),
        "issues": summary3["issues"],
        "reviews_total": len(reviews),
        "reviews_by_source": {s: sum(1 for r in reviews if r["source"] == s) for s in {r["source"] for r in reviews}},
        "errors": ctx.repo.count("rule_run", "case_id = ? AND status = 'error'", (case3,)),
    }
    print(f"[照片整组] {len(photos)} 张 {page_count} 页，导入 {import_elapsed:.1f}s，校对 {run_elapsed:.1f}s，峰值 {_mb(peak3)} MB，结论 {report['photos_full_run']['conclusion']}，复核 {len(reviews)} 项")

    write_json_atomic(args.out, report)
    print(f"实测数据已写入：{args.out}")
    ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

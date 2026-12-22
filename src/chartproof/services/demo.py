"""一键载入演示病例（开发自造模拟数据，不含任何真实患者信息）。

桌面版与本地网页版共用：生成 12 类缺陷文书 → 新建患者组 → 导入并指定类型 → 本地校对。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chartproof.simdocs import generate_samples
from chartproof.util import now_iso


def load_demo_case(ctx: Any, *, operator: Any = None, proofread: bool = True) -> dict[str, Any]:
    """生成并导入一个带已知缺陷的演示病例，返回 {case_id, documents, issues, reviews, elapsed}。"""
    import time

    started = time.perf_counter()
    stamp = now_iso().replace("-", "").replace(":", "").replace("T", "_")[:15]
    out_dir = ctx.paths.working_dir / "demo_samples" / f"demo_{stamp}"
    n = 1
    while out_dir.exists():
        n += 1
        out_dir = ctx.paths.working_dir / "demo_samples" / f"demo_{stamp}_{n}"
    samples = generate_samples(out_dir, with_defects=True, write_templates=False, defects_only=True)
    defect_dir = Path(samples["defects"]["dir"])
    card = json.loads((defect_dir / "answer_card.json").read_text(encoding="utf-8"))
    ident = card.get("identity") or {}
    case_id = ctx.cases.create(
        {
            "patient_name": ident.get("patient_name") or "测试患者甲",
            "inpatient_no": ident.get("inpatient_no") or "T000001",
            "department": ident.get("department") or "产科",
            "bed_no": ident.get("bed_no") or "12",
            "admission_date": str(ident.get("admission_datetime") or "")[:10] or None,
            "note": "演示病例（系统生成的模拟数据，可随时作废）",
        },
        operator=operator,
    )
    ctx.cases.set_profile(case_id, card.get("profile") or {}, operator=operator)
    docs = card.get("documents") or []
    paths = [defect_dir / item["file"] for item in docs]
    results = ctx.documents.import_files(paths, case_id=case_id, operator=operator)
    imported = 0
    for item, result in zip(docs, results, strict=False):
        if result.get("ok") and result.get("document_id"):
            code = item.get("doc_type")
            # 演示病例是自造模拟版式，明确绑定配套的模拟样本模板 v1（当前启用的真实 HIS 模板 v2 不适用于模拟件）
            v1 = ctx.repo.find("doc_template", "preset_key = ?", (f"{code}@v1",)) if code else None
            ctx.documents.set_doc_type(int(result["document_id"]), code, operator=operator, template_id=v1["id"] if v1 else None)
            imported += 1
    summary: dict[str, Any] = {}
    if proofread:
        summary = ctx.proofreader.proofread_case(case_id, operator=operator)
    return {
        "case_id": case_id,
        "case_code": (ctx.cases.get(case_id) or {}).get("case_code", ""),
        "documents": imported,
        "failed": [r.get("name") for r in results if not r.get("ok")],
        "issues": int(summary.get("issues") or 0),
        "reviews": int(summary.get("reviews") or 0),
        "elapsed": round(time.perf_counter() - started, 1),
    }


__all__ = ["load_demo_case"]

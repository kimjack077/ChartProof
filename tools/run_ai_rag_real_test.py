"""实测脚本：使用系统现有 llm_defaults.json 的 API，对病例照片/ 下 10 份真实 HIS PDF
运行「可逆脱敏 + 跨文书时间线 + 95项评价标准 RAG + 四重防幻觉校验」语义审核。

注意：
- 不修改仓库中的 llm_defaults.json，不把任何 API Key 或真实患者姓名/病案号写入报告或日志；
- 报告默认输出到 .local/ai_rag_real_test_report.json（已在 .gitignore 中）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pdfplumber  # noqa: E402

from chartproof.services.ai import AiError, AiService, LlmProvider  # noqa: E402
from chartproof.services.kb_rag import KbRagService  # noqa: E402
from chartproof.services.timeline import DocPacket, build_case_digest  # noqa: E402

PDF_DIR = ROOT / "病例照片"
STD_XLSX = ROOT / "护理文书问题" / "最新版山东大学第二医院护理信息（护理文书）质量评价标准10.14(1).xlsx"
LLM_DEFAULTS = ROOT / "src" / "chartproof" / "llm_defaults.json"
OUT_PATH = ROOT / ".local" / "ai_rag_real_test_report.json"

GROUPS = [
    {
        "label": "患者A",
        "patient_name": "荆彤",
        "inpatient_no": "1005012",
        "bed_no": "待09",
        "admission_date": "2026-11-28",
        "docs": [
            ("体温单.pdf", "TW", "体温单"),
            ("待产记录.pdf", "DC", "待产记录"),
            ("生命体征记录单.pdf", "TZ", "生命体征记录单"),
            ("危重单.pdf", "BZ", "危重单"),
            ("血糖记录单.pdf", "XT", "血糖记录单"),
        ],
    },
    {
        "label": "患者B",
        "patient_name": "唐晓岚",
        "inpatient_no": "1008213",
        "bed_no": "",
        "admission_date": "2026-12-18",
        "docs": [
            ("分娩记录.pdf", "FM", "分娩记录"),
            ("催产引产.pdf", "CY", "催产引产"),
            ("出生记录.pdf", "XSE", "出生记录"),
            ("安全核查.pdf", "HC", "安全核查"),
        ],
    },
    {
        "label": "患者C",
        "patient_name": "陈美静",
        "inpatient_no": "1008411",
        "bed_no": "",
        "admission_date": "2026-12-19",
        "docs": [
            ("产程记录.pdf", "CC", "产程记录"),
        ],
    },
]


class LocalKeyAiService(AiService):
    """临时实测子类：仅在内存中加载本地 llm_defaults.json 的 provider，不写盘/不打印密钥。"""

    def __init__(self, providers: list[LlmProvider]):
        settings = SimpleNamespace(
            llm_enabled=True,
            get=lambda k, default=None: {"llm.mask": True, "llm.timeout": 120}.get(k, default),
        )
        super().__init__(repo=None, paths=None, settings=settings)
        self._test_providers = providers

    def providers(self) -> list[LlmProvider]:
        return list(self._test_providers)

    def _record_call(self, **kwargs) -> int:
        return int(time.time() * 1000) % 1000000

    def _save_transcript(self, call_id, provider, prompt, answer, usage):
        return OUT_PATH.parent / f"ai_rag_call_{call_id}.json"


def _load_local_providers() -> list[LlmProvider]:
    data = json.loads(LLM_DEFAULTS.read_text(encoding="utf-8"))
    out: list[LlmProvider] = []
    for p in data.get("providers", []):
        key = str(p.get("api_key") or "").strip()
        if p.get("base_url") and p.get("model") and key:
            out.append(LlmProvider(p.get("key", "primary"), p.get("name", p["model"]), p["base_url"], p["model"], key))
    env_key = (os.environ.get("CHART_PROOF_LLM_KEY") or "").strip()
    if env_key and out:
        out[0].api_key = env_key
    return out


def _extract_doc_packet(pdf_path: Path, doc_code: str, title: str) -> DocPacket:
    pages: list[tuple[int, str]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for idx, page in enumerate(pdf.pages, start=1):
            txt = page.extract_text(layout=True) or ""
            pages.append((idx, txt))
    return DocPacket(doc_code=doc_code, title=title, pages=pages)


def main() -> int:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    providers = _load_local_providers()
    if not providers:
        print("ERROR: 未在 src/chartproof/llm_defaults.json 中找到可用的 provider 配置。")
        return 1

    print(f"已加载 {len(providers)} 个模型配置：{[f'{p.name}({p.model})' for p in providers]}")
    kb = KbRagService()
    kb_count = kb.load_from_excel(str(STD_XLSX))
    print(f"已加载最新版评价标准 RAG 条款：{kb_count} 条")

    ai = LocalKeyAiService(providers)
    report: dict = {"kb_chunks": kb_count, "patients": []}

    for g in GROUPS:
        t0 = time.perf_counter()
        packets = [_extract_doc_packet(PDF_DIR / fn, code, title) for fn, code, title in g["docs"]]
        digest = build_case_digest(packets)
        doc_codes = [code for _, code, _ in g["docs"]]
        chunks = kb.retrieve(
            query_text=digest.to_prompt_text(max_timeline_lines=40),
            doc_types=doc_codes,
            event_tags=digest.detected_events,
            top_k=12,
        )
        print(f"\n=== {g['label']} | 文书={doc_codes} | 挂载条款={len(chunks)} | 事件={digest.detected_events} ===")
        try:
            res = ai.semantic_audit_case(
                digest,
                chunks,
                identities=[{
                    "patient_name": g["patient_name"],
                    "inpatient_no": g["inpatient_no"],
                    "bed_no": g["bed_no"],
                }],
                admission_date=g["admission_date"],
                shift_dates=True,
                max_tokens=6000,
            )
            elapsed = round(time.perf_counter() - t0, 2)
            print(f"耗时 {elapsed}s | 模型={res['model']} | 通过四重校验={len(res['findings'])} | 拦截幻觉={res['rejected_count']}")
            for idx, f in enumerate(res["findings"], start=1):
                print(f"  [{idx}] ({f['severity']}) {f['issue_type']} | 条款={f['rule_ref']['chunk_id']} | {f['reason']}")
            if res["rejected"]:
                print("  被拦截原因示例：", [r.get("reject_reason") for r in res["rejected"][:3]])

            # 脱敏保存报告（不写真实姓名/病案号）
            report["patients"].append({
                "label": g["label"],
                "doc_codes": doc_codes,
                "elapsed_sec": elapsed,
                "model": res["model"],
                "mask_summary": res["mask_summary"],
                "metrics": digest.metrics,
                "mounted_chunks": [c.chunk_id for c in chunks],
                "accepted_count": len(res["findings"]),
                "rejected_count": res["rejected_count"],
                "findings": [
                    {
                        "issue_type": f["issue_type"],
                        "severity": f["severity"],
                        "rule_ref": f["rule_ref"],
                        "missing_check": f["missing_check"],
                        "reason": f["reason"],
                        "suggestion": f["suggestion"],
                        "evidences_count": len(f["evidences"]),
                    }
                    for f in res["findings"]
                ],
                "rejected_reasons": [r.get("reject_reason") for r in res["rejected"]],
            })
        except AiError as exc:
            print(f"调用失败：{exc}")
            report["patients"].append({"label": g["label"], "error": str(exc)})

    OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n实测报告已保存：{OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""AI + RAG + 可逆脱敏 + 跨文书时间线 + 四重防幻觉校验单元测试（全部使用自造数据）。"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from chartproof.services.ai import AI_LIVE, AiError, AiLiveHub, AiService, LlmProvider, extract_usage_numbers, parse_audit_findings
from chartproof.services.deidentify import Deidentifier
from chartproof.services.kb_rag import KbChunk, KbRagService, detect_event_tags
from chartproof.services.timeline import DocPacket, build_case_digest


def test_deidentifier_masks_and_restores_with_date_shift():
    deid = Deidentifier(enabled=True, shift_dates=True)
    session = deid.create_session(
        identities=[{"patient_name": "测试甲", "inpatient_no": "T900123", "bed_no": "产01"}],
        staff_names=["张护士"],
        admission_date="2026-12-18",
    )
    raw = (
        "患者测试甲（住院号T900123，床号产01），新生儿测试甲之女（T900123_1），"
        "联系电话13800138000，身份证110101199001011234，"
        "2026-12-20 13:06 由张护士记录。"
    )
    masked = session.mask(raw)
    assert "测试甲" not in masked
    assert "T900123" not in masked
    assert "产01" not in masked
    assert "13800138000" not in masked
    assert "110101199001011234" not in masked
    assert "张护士" not in masked
    assert "2026-12-20" not in masked
    assert "D2 13:06" in masked
    assert "【患者1姓名】之女" in masked
    assert "【患者1住院号】_1" in masked

    restored = session.restore(masked)
    assert "测试甲" in restored
    assert "T900123" in restored
    assert "2026-12-20 13:06" in restored
    assert "张护士" in restored


def test_kb_rag_sqlite_fts_and_event_retrieval():
    conn = sqlite3.connect(":memory:")
    kb = KbRagService(conn)
    count = kb.load_from_quality_standard_rows([
        {"standard_no": "STD-1", "category": "危重护理记录单", "text": "每班交班前书写本班工作小结", "doc_type_code": "BZ", "score": 1},
        {"standard_no": "STD-2", "category": "电子体温单", "text": "实施疼痛干预治疗后进行疼痛复评，并有复评符号", "doc_type_code": "TW", "score": 1},
        {"standard_no": "STD-3", "category": "其他", "text": "护理文书书写规范，无错别字", "doc_type_code": "CY", "score": 1},
    ])
    assert count == 3
    assert "疼痛评估" in detect_event_tags("孕妇行分娩镇痛，效果好")

    hits = kb.retrieve(query_text="分娩镇痛后未做评分复评", doc_types=["CC"], top_k=2)
    assert hits and hits[0].chunk_id == "STD-2"

    bz_hits = kb.retrieve(query_text="危重患者交班小结缺失", doc_types=["BZ"], top_k=1)
    assert bz_hits and bz_hits[0].chunk_id == "STD-1"
    conn.close()


def test_build_case_digest_detects_conflicts_and_metrics():
    docs = [
        DocPacket(
            doc_code="BZ",
            title="危重单",
            pages=[
                (1, "床号：待01 诊断：前置胎盘 G2P1A0L1 孕30周+6天\n2026-11-28 17:30 穿刺处辅料干燥。"),
                (2, "床号：待09\n2026-11-29 08:00 110/98 生命体征平稳。"),
            ],
        ),
        DocPacket(
            doc_code="DC",
            title="待产记录",
            pages=[
                (1, "床号：待09 生育史：G3P1A0L1 诊断：孕30周\n2026-11-28 18:00 胎心140。"),
            ],
        ),
        DocPacket(
            doc_code="FM",
            title="分娩记录",
            pages=[
                (1, "宫缩规律时间：2026-12-20 13:06\n宫口开全时间：2026-12-20 19:40"),
            ],
        ),
        DocPacket(
            doc_code="CY",
            title="催产引产",
            pages=[
                (1, "2026-12-20 13:06 剂量2.5 滴数8 胎心139 宫缩 无 遵医嘱静滴缩宫素\n2026-12-20 15:20 胎心146 宫缩 20S/2-3min"),
            ],
        ),
    ]
    digest = build_case_digest(docs)
    assert digest.metrics["gpal_conflict"] is True
    assert digest.metrics["bz_shift_summary_count"] == 0
    assert digest.metrics["typo_counts"]["BZ:辅料"] == 1
    assert digest.metrics["bed_changes_by_doc"]["BZ"] == ["待01", "待09"]
    assert len(digest.metrics["narrow_pulse_pressure_bp"]) == 1
    assert "缩宫素催产" in digest.detected_events

    prompt_txt = digest.to_prompt_text()
    assert "2026-12-20 13:06" in prompt_txt
    assert "宫缩 无" in prompt_txt
    assert "事件=宫缩规律时间" in prompt_txt


def test_parse_audit_findings_four_gates():
    kb_chunks = [
        KbChunk("STD-R56", "评价标准", "危重护理记录单", "每班交班前书写本班工作小结", doc_types=["BZ"]),
        KbChunk("STD-R37", "评价标准", "护理记录单", "遵循客观、真实、准确、及时、完整、规范的原则", doc_types=["FM", "CY"]),
    ]
    digest_text = (
        "[D2 13:06 | FM P1] 事件=宫缩规律时间\n"
        "[D2 13:06 | CY P1] 胎心139 宫缩 无 遵医嘱静滴缩宫素"
    )
    metrics = {"bz_shift_summary_count": 0}

    answer = json.dumps({
        "findings": [
            # 1. 合法：跨文书双证据 + 真实条款
            {
                "issue_type": "cross_doc_conflict",
                "rule_ref": {"chunk_id": "STD-R37", "quote": "遵循客观、真实、准确"},
                "evidences": [
                    {"doc_code": "FM", "page": 1, "quote": "事件=宫缩规律时间"},
                    {"doc_code": "CY", "page": 1, "quote": "宫缩 无 遵医嘱静滴缩宫素"},
                ],
                "severity": "高",
                "reason": "规律宫缩时间与催产记录不符",
                "suggestion": "回 HIS 核对规律宫缩时间",
            },
            # 2. 合法：缺失类问题 + 本地统计指标一致
            {
                "issue_type": "missing_required",
                "rule_ref": {"chunk_id": "STD-R56", "quote": "每班交班前书写本班工作小结"},
                "evidences": [],
                "missing_check": {"metric": "bz_shift_summary_count", "actual": 0},
                "severity": "高",
                "reason": "危重单缺少每班工作小结",
                "suggestion": "补齐各班次交班小结",
            },
            # 3. 拦截：编造 chunk_id
            {
                "issue_type": "clinical_logic",
                "rule_ref": {"chunk_id": "STD-FAKE-999", "quote": "不存在的条款"},
                "evidences": [{"doc_code": "CY", "page": 1, "quote": "胎心139"}],
                "severity": "中",
                "reason": "编造条款",
                "suggestion": "",
            },
            # 4. 拦截：cross_doc_conflict 只有单份文书证据
            {
                "issue_type": "cross_doc_conflict",
                "rule_ref": {"chunk_id": "STD-R37", "quote": "准确"},
                "evidences": [{"doc_code": "CY", "page": 1, "quote": "胎心139"}],
                "severity": "中",
                "reason": "单侧证据不应通过",
                "suggestion": "",
            },
            # 5. 拦截：missing_check 数值与本地实际不符
            {
                "issue_type": "missing_required",
                "rule_ref": {"chunk_id": "STD-R56", "quote": "工作小结"},
                "evidences": [],
                "missing_check": {"metric": "bz_shift_summary_count", "actual": 3},
                "severity": "中",
                "reason": "数值造假",
                "suggestion": "",
            },
        ]
    }, ensure_ascii=False)

    valid, rejected = parse_audit_findings(answer, kb_chunks=kb_chunks, masked_digest_text=digest_text, metrics=metrics)
    assert len(valid) == 2
    assert len(rejected) == 3
    assert {v["issue_type"] for v in valid} == {"cross_doc_conflict", "missing_required"}


def test_semantic_check_validates_against_masked_text():
    """回归测试：当模型引用含脱敏占位符【患者1姓名】的原文时，不能被误丢弃。"""
    settings = SimpleNamespace(llm_enabled=True, get=lambda k, default=None: True if k == "llm.mask" else default)
    svc = AiService(repo=None, paths=None, settings=settings)

    def fake_complete(prompt, **kwargs):
        return {
            "text": json.dumps({
                "verdict": "suspected",
                "evidence": "患者【患者1姓名】遵医嘱静推二联。",
                "suggestion": "写明具体药名、剂量和途径",
                "reason": "缩写不规范",
            }, ensure_ascii=False),
            "call_id": 1,
            "model": "mock-model",
        }

    svc.complete = fake_complete  # type: ignore[method-assign]
    rule = SimpleNamespace(rule_no="R-TEST-1", ai_instruction="检查是否使用不规范缩写", name="缩写检查")
    res = svc.semantic_check(
        rule,
        "患者测试甲遵医嘱静推二联。",
        identities=[{"patient_name": "测试甲"}],
        document_title="产程记录",
    )
    assert res is not None
    assert res["verdict"] == "suspected"
    assert "【患者1姓名】" in res["evidence"]


def test_deidentifier_handles_chinese_adjacent_ids_dates_and_spaced_name():
    deid = Deidentifier(enabled=True, shift_dates=True)
    session = deid.create_session(
        identities=[{"patient_name": "唐晓岚", "inpatient_no": "T1008213", "bed_no": "待09"}],
        admission_date="2026-12-18",
    )
    raw = "患者唐 晓 岚，身份证110101199001011234，于2026-12-20记录，床号待09。"
    masked = session.mask(raw)
    assert "唐 晓 岚" not in masked and "110101199001011234" not in masked
    assert "2026-12-20" not in masked and "D2" in masked
    assert "待09" not in masked
    restored = session.restore(masked)
    assert "唐晓岚" in restored and "2026-12-20" in restored and "110101199001011234" in restored


def test_timeline_parses_split_column_dates_and_vitals_layout():
    docs = [
        DocPacket(
            doc_code="CC",
            title="产程记录",
            pages=[(1, "姓名：测试患者\n2026-12-19 容指\n145 25S/ 4-5min S-2 软 未破 阴检\n18:30 松\n2026-12-19\n150 25S/ 4-5min 未破\n19:00\n2026-12-19 孕妇自述偶有胸闷，汇\n143 25S/ 4-5min 未破\n20:30 报值班医师，给予低流量吸氧。")],
        ),
        DocPacket(
            doc_code="BZ",
            title="危重单",
            pages=[(1, "2026.1\n17:30 36.6 98 20 110/65 患者入院观察。\n1.28\n2026-11-29 08:00 穿刺处辅料干燥。")],
        ),
        DocPacket(
            doc_code="TZ",
            title="生命体征记录单",
            pages=[(1, "2026-11-28\n36.5 100 20 114/74\n15:33\n11-28\n98 22 107/69 96\n15:59")],
        ),
    ]
    digest = build_case_digest(docs)
    joined = "\n".join(digest.timeline_lines)
    assert "[2026-12-19 18:30 | CC P1]" in joined and "未破 阴检 松" in joined
    assert "[2026-12-19 20:30 | CC P1]" in joined and "低流量吸氧" in joined
    assert "[2026-11-28 17:30 | BZ P1]" in joined
    assert "[2026-11-28 15:33 | TZ P1]" in joined and "114/74" in joined
    assert "[2026-11-28 15:59 | TZ P1]" in joined and "107/69" in joined
    assert "[2026-11-29 08:00 | BZ P1]" in joined


def test_ai_post_messages_rejects_truncated_empty_output_and_disables_reasoning():
    settings = SimpleNamespace(llm_enabled=True, get=lambda k, default=None: default)
    svc = AiService(repo=None, paths=None, settings=settings)
    seen: dict = {}

    def fake_post_json(url, payload, headers, timeout):
        seen.update(payload)
        return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}

    svc._post_json = fake_post_json  # type: ignore[method-assign]
    provider = LlmProvider("primary", "SenseNova", "https://token.sensenova.cn/v1", "sensenova-6.9-flash", "k")
    with pytest.raises(AiError, match="截断"):
        svc._post_messages(provider, [{"role": "user", "content": "x"}], timeout=5, max_tokens=100)
    assert seen.get("reasoning_effort") == "none"


def test_ai_live_hub_streaming_state_and_usage_numbers():
    assert extract_usage_numbers({"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}) == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert extract_usage_numbers({"input_tokens": 3, "output_tokens": 4})["total_tokens"] == 7
    assert extract_usage_numbers(None)["total_tokens"] == 0

    hub = AiLiveHub()
    hub.begin(7, call_type="semantic_rag", label="跨文书语义审核")
    hub.provider(7, "SenseNova", "sensenova-6.9-flash")
    hub.delta(7, "第一段")
    hub.delta(7, "第二段")
    active = hub.snapshot()["active"]
    assert len(active) == 1 and active[0]["text"] == "第一段第二段" and active[0]["status"] == "running"
    assert active[0]["model"] == "sensenova-6.9-flash"
    hub.finish(7, status="ok", usage={"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14})
    snap = hub.snapshot()
    assert snap["active"] == []
    assert snap["recent"][0]["status"] == "ok" and snap["recent"][0]["usage"]["total_tokens"] == 14
    assert AI_LIVE is not hub  # 模块级仓库独立存在，避免测试互相污染

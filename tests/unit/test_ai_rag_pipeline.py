"""V8 基础模块单元测试：可逆脱敏、本地知识库检索、跨文书时间线与实时状态仓库（全部使用自造数据）。"""

from __future__ import annotations

import json
import sqlite3

from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.kb_rag import KbChunk, KbRagService, detect_event_tags
from chartproof_v8.live import AI_LIVE, AiLiveHub, extract_usage_numbers
from chartproof_v8.timeline import DocPacket, build_case_digest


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
    assert "【D2】 13:06" in masked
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
    # 交班小结字面计数与床号变化不再作为机器自动缺失指标输出（易误报）
    assert "bz_shift_summary_count" not in digest.metrics
    assert "bed_changes_by_doc" not in digest.metrics
    assert digest.metrics["typo_counts"]["BZ:辅料"] == 1
    assert len(digest.metrics["narrow_pulse_pressure_bp"]) == 1
    assert "缩宫素催产" in digest.detected_events

    prompt_txt = digest.to_prompt_text()
    assert "2026-12-20 13:06" in prompt_txt
    assert "宫缩 无" in prompt_txt
    assert "事件=宫缩规律时间" in prompt_txt


def test_deidentifier_handles_chinese_adjacent_ids_dates_and_spaced_name():
    deid = Deidentifier(enabled=True, shift_dates=True)
    session = deid.create_session(
        identities=[{"patient_name": "唐晓岚", "inpatient_no": "T1008213", "bed_no": "待09"}],
        admission_date="2026-12-18",
    )
    raw = "患者唐 晓 岚，身份证110101199001011234，于2026-12-20记录，床号待09。"
    masked = session.mask(raw)
    assert "唐 晓 岚" not in masked and "110101199001011234" not in masked
    assert "2026-12-20" not in masked and "【D2】" in masked
    assert "待09" not in masked
    restored = session.restore(masked)
    assert "唐 晓 岚" in restored and "2026-12-20" in restored and "110101199001011234" in restored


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


def test_deidentifier_bed_context_formats_and_structured_value():
    s = Deidentifier(enabled=True, shift_dates=False).create_session(identities=[{"bed_no": "01"}])
    raw = "床号：01 床号=01 床号 01 01床 床号01，心率101 01月 2026-01-01 101/70"
    masked = s.mask(raw)
    assert "心率101" in masked and "01月" in masked and "2026-01-01" in masked and "101/70" in masked
    assert "【患者1床号】" in masked
    assert s.restore(masked) == raw
    assert s.restore(s.mask_bed_value("01")) == "01"

    s_chan = Deidentifier(enabled=True, shift_dates=False).create_session(identities=[{"bed_no": "产01"}])
    raw_chan = "产01 床号产01 床号=产01 床号：产01 床号 产01"
    masked_chan = s_chan.mask(raw_chan)
    assert "产01" not in masked_chan
    assert s_chan.restore(masked_chan) == raw_chan
    assert s_chan.restore(s_chan.mask_bed_value("产01")) == "产01"

    s_digit = Deidentifier(enabled=True, shift_dates=False).create_session(identities=[{"bed_no": "8"}])
    raw_digit = "床号：8 8床，体温38.5 心率118 第8页"
    masked_digit = s_digit.mask(raw_digit)
    assert "体温38.5" in masked_digit and "心率118" in masked_digit and "第8页" in masked_digit
    assert s_digit.restore(masked_digit) == raw_digit

    s_suffix = Deidentifier(enabled=True, shift_dates=False).create_session(identities=[{"bed_no": "12床"}])
    m12 = s_suffix.mask("床号：12床")
    assert "12床" not in m12 and s_suffix.restore(m12) == "床号：12床"
    assert s_suffix.restore(s_suffix.mask_bed_value("12床")) == "12"


def test_timeline_cross_year_and_admission_year_anchor():
    from chartproof_v8.timeline import _infer_year_from_texts, _page_records

    assert _infer_year_from_texts(["2027-99-99", "2027-99-99", "2026-01-01"]) == 2026

    digest = build_case_digest(
        [DocPacket(doc_code="DC", title="待产记录", pages=[(1, "2025-12-31 23:50 吸氧\n01-01 00:10 停止吸氧")])]
    )
    joined = digest.timeline_lines
    idx_o2 = next(i for i, ln in enumerate(joined) if "吸氧" in ln)
    idx_stop = next(i for i, ln in enumerate(joined) if "停止吸氧" in ln)
    assert idx_o2 < idx_stop
    assert "2025-12-31 23:50" in joined[idx_o2]
    assert "2026-01-01 00:10" in joined[idx_stop]

    ts_keys = [ts for ts, _ in _page_records("11-28 08:00 入院胎心140\n12-01 08:00 复查胎心138", default_year=2025)]
    assert ts_keys == ["2025-11-28 08:00", "2025-12-01 08:00"]
    digest2 = build_case_digest(
        [DocPacket(doc_code="DC", title="待产记录", pages=[(1, "11-28 08:00 入院胎心140\n12-01 08:00 复查胎心138")])],
        admission_date="2025-11-28",
    )
    assert any("2025-11-28 08:00" in ln for ln in digest2.timeline_lines)
    assert any("2025-12-01 08:00" in ln for ln in digest2.timeline_lines)


def test_same_type_document_matching_evidence_and_rule_ref():
    from chartproof_v8.audit import _filter_rule_ref, _match_document, _parse_findings

    docs = [
        {"id": 101, "title": "护理记录甲", "doc_type": "HL", "page_count": 1},
        {"id": 102, "title": "护理记录乙", "doc_type": "HL", "page_count": 1},
    ]
    assert _match_document("[HL] 护理记录乙", docs)["id"] == 102
    assert _match_document("[HL] 护理记录甲", docs)["id"] == 101

    same_title_docs = [
        {"id": 101, "title": "护理记录单", "doc_type": "HL", "page_count": 1},
        {"id": 102, "title": "护理记录单", "doc_type": "HL", "page_count": 1},
    ]
    masked_pages = {(101, 1): "甲文书独有证据胎心140", (102, 1): "乙文书独有证据血压110/98"}
    answer = {
        "findings": [
            {"severity": "中", "category": "临床逻辑", "title": "乙文书问题", "document_title": "[HL] 护理记录单", "page": 1, "evidence": "乙文书独有证据血压110/98", "reason": "r"},
            {"severity": "中", "category": "临床逻辑", "title": "跨归属伪造核验", "document_title": "HL#101", "page": 1, "evidence": "乙文书独有证据血压110/98", "reason": "r"},
            {"severity": "低", "category": "其他", "title": "规则过滤", "document_title": "跨文书", "page": None, "evidence": "甲文书独有证据胎心140", "reason": "r", "rule_ref": "[QS-999]、QS-51、《护理分级》WS/T 431-2023"},
        ]
    }
    session = Deidentifier(enabled=False).create_session()
    parsed = _parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=same_title_docs,
        masked_digest="甲文书独有证据胎心140 乙文书独有证据血压110/98",
        masked_pages=masked_pages,
        session=session,
        valid_rule_refs={"QS-51", "skill-HL"},
    )
    assert parsed[0]["document_id"] == 102 and parsed[0]["evidence_verified"] is True
    assert parsed[1]["document_id"] == 101 and parsed[1]["evidence_verified"] is False
    assert parsed[2]["rule_ref"] == "QS-51、《护理分级》WS/T 431-2023"
    assert _filter_rule_ref("QS-999（虚构）", {"QS-51"}) == ""
    assert _filter_rule_ref("skill-BZ v1", {"skill-BZ"}) == "skill-BZ"

    digest = build_case_digest([
        DocPacket("HL", "护理记录单", [(1, "床号：01 G2P1A0L1 2026-12-20 08:00 胎心140")], doc_id=101),
        DocPacket("HL", "护理记录单", [(1, "床号：02 G3P1A0L1 2026-12-20 09:00 胎心145")], doc_id=102),
    ])
    assert digest.metrics["gpal_conflict"] is True
    assert "bed_changes_by_doc" not in digest.metrics
    assert digest.doc_page_texts[("HL#101", 1)] != digest.doc_page_texts[("HL#102", 1)]


def test_kb_fts5_in_retrieve_kb_and_wildcard_and_sync(tmp_path, monkeypatch):
    import sqlite3

    from chartproof_v8 import kb_rag
    from chartproof_v8.audit import retrieve_kb
    from chartproof_v8.config import V8Paths
    from chartproof_v8.store import V8Store

    kb = KbRagService()
    try:
        assert kb._fts_ready is True
        kb.upsert_chunks([
            KbChunk(chunk_id="TW-SPEC", source_name="体温单", category="体温单", text="表格栏目逐项核对填写", doc_types=["TW"]),
            KbChunk(chunk_id="GEN-WILD", source_name="通用", category="通用", text="表格栏目核对", doc_types=["*"]),
        ])
        hits = kb.retrieve(query_text="表格栏目逐项核对填写要求", doc_types=["*"], event_tags=[], top_k=2)
        assert hits and hits[0].chunk_id == "TW-SPEC"

        kb.upsert_chunks([
            KbChunk(chunk_id="TW-SPEC", source_name="体温单", category="体温单", text="斑马消毒流程全新条款", doc_types=["TW"]),
        ])
        updated_hits = kb.retrieve(query_text="斑马消毒流程", doc_types=["*"], top_k=1)
        assert updated_hits and "斑马消毒流程" in updated_hits[0].text

        conn = sqlite3.connect(":memory:")
        try:
            kb_db = KbRagService(conn)
            kb_db.upsert_chunks([
                KbChunk(chunk_id="DB-1", source_name="测试", category="通用", text="初始条款内容", doc_types=["HL"]),
            ])
            kb_db.upsert_chunks([
                KbChunk(chunk_id="DB-1", source_name="测试", category="通用", text="修订后的心电监护报警处理时限", doc_types=["HL"]),
            ])
            assert kb_db.retrieve(query_text="心电监护报警处理时限", doc_types=["HL"], top_k=1)[0].chunk_id == "DB-1"
            conn.execute("UPDATE kb_chunk SET enabled = 0 WHERE chunk_id = 'DB-1'")
            conn.commit()
            kb_db2 = KbRagService(conn)
            try:
                assert kb_db2.retrieve(query_text="心电监护报警处理时限", doc_types=["HL"], top_k=5) == []
            finally:
                kb_db2.close()
            kb_db.close()
        finally:
            conn.close()  # 外部 conn 由测试自己关闭，不受 kb.close() 影响
    finally:
        kb.close()

    # 验证业务入口 retrieve_kb() 实际执行了内存 FTS5 MATCH 查询
    fts_sql: list[str] = []
    real_cls = kb_rag.KbRagService

    class _FtsConnSpy:
        def __init__(self, real):
            self._real = real

        def execute(self, sql, *args, **kwargs):
            fts_sql.append(str(sql))
            return self._real.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    class _SpyKb(real_cls):
        def __init__(self, conn=None):
            super().__init__(conn)
            if self._fts_conn is not None:
                self._fts_conn = _FtsConnSpy(self._fts_conn)

    monkeypatch.setattr(kb_rag, "KbRagService", _SpyKb)
    store = V8Store(V8Paths(data_dir=tmp_path / "kbstore"))
    try:
        monkeypatch.setattr(
            store.knowledge,
            "list",
            lambda enabled_only=True: [
                {"id": "KB-T1", "title": "执行时限", "category": "通用", "body": "护士执行医嘱后应立即记录具体时分", "doc_types": ["HL"], "version": 1},
                {"id": "KB-T2", "title": "无关条款", "category": "通用", "body": "膳食营养搭配参考建议", "doc_types": ["*"], "version": 1},
            ],
        )
        hits = retrieve_kb(store, "执行医嘱具体时分核对", ["*"], [], top_k=2)
        assert hits and hits[0].chunk_id == "KB-T1"
        assert any("kb_token_fts" in sql and "MATCH" in sql for sql in fts_sql)
    finally:
        store.close()

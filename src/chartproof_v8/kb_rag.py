"""护理评价标准与指南本地 RAG 检索服务（零重依赖，基于 SQLite FTS5）。

设计目标：
- 把医院最新版《护理信息（护理文书）质量评价标准》及后续导入的《护理文书书写规范/专科指南》
  切片存入本地 SQLite（kb_chunk + FTS5 索引，FTS5 不可用时自动退化为关键词打分）；
- 支持按「文书类型 + 临床事件标签 + 关键词」精准检索 Top-K 条款原文与唯一 chunk_id；
- 每次调用大模型只挂载 Top 5~8 条最相关条款，并把 chunk_id + 原文交给防幻觉校验器硬性核验。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

# 事件触发关键词 → 标准标签映射（改为较精确的临床事件短语，去掉“评分/签名/静滴/颜色/规范”等泛化单词单独触发）
EVENT_TAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "体温异常": ("体温≥37.5", "体温≥39", "发热", "降温", "复测", "35℃以下", "体温不升"),
    "疼痛评估": ("分娩镇痛", "无痛", "镇痛", "疼痛", "止痛", "复评"),
    "缩宫素催产": ("缩宫素", "催产素", "催产", "引产", "调速", "停滴", "滴速"),
    "胎心异常": ("胎心", "NST", "减速", "心动过速", "反应欠佳", "吸氧"),
    "危重护理": ("病重", "病危", "危重", "一级护理", "腕带", "交班", "接班"),
    "出入量": ("出入量", "入量", "出量", "尿量", "大便", "呕吐"),
    "血压监护": ("血压", "心电监护", "持续监护", "高血压", "脉压", "mmHg"),
    "产程破膜": ("破膜", "羊水", "宫口", "先露", "宫缩", "阴检"),
    "风险评估": ("跌倒", "压疮", "压力性损伤", "VTE", "非计划拔管", "自理能力"),
    "血糖": ("血糖", "空腹", "餐后", "胰岛素", "mmol/L"),
    "安全核查": ("安全核查", "三方确认", "清点", "分娩安全核查"),
    "书写规范": ("错别字", "复制粘贴", "医学词汇", "术语", "辅料", "敷料", "空项"),
}

CATEGORY_TO_DOC_TYPES: dict[str, list[str]] = {
    "电子体温单": ["TW"],
    "医嘱执行": ["YZ"],
    "护理记录单": ["HL", "BZ", "DC", "CC", "FM"],
    "危重护理记录单": ["BZ"],
    "生命体征记录单": ["TZ"],
    "血糖记录单": ["XT"],
    "分娩安全核查记录": ["HC"],
    "手术安全核查记录": ["HC"],
    "催产引产记录": ["CY"],
    "分娩记录": ["FM"],
    "待产记录": ["DC"],
    "产程记录": ["CC"],
    "出生记录": ["XSE"],
    "手术清点记录": ["*"],
    "其他": ["*"],
    "总原则": ["*"],
    "PDA管理": ["*"],
    "信息系统功能": ["*"],
}


def detect_event_tags(text: str) -> list[str]:
    """从临床文本中检测命中的事件标签。"""
    if not text:
        return []
    hits: list[str] = []
    for tag, keywords in EVENT_TAG_KEYWORDS.items():
        if any(kw in text for kw in keywords):
            hits.append(tag)
    return hits


def _tokenize_zh(text: str) -> list[str]:
    """轻量中文/英文切词（无需 jieba）：保留 2~4 字词与英文数字词。"""
    text = (text or "").lower()
    tokens: list[str] = []
    # 英文/数字术语
    for m in re.findall(r"[a-z0-9_]+(?:\.\d+)?", text):
        if len(m) >= 2:
            tokens.append(m)
    # 中文连续段：提取 2-gram 与 3-gram
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for n in (2, 3):
                for i in range(len(seg) - n + 1):
                    tokens.append(seg[i : i + n])
    return tokens


@dataclass
class KbChunk:
    chunk_id: str
    source_name: str
    category: str
    text: str
    doc_types: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    page_no: int | None = None
    score_val: float | None = None
    version: str = "2026.10"

    def to_prompt_line(self) -> str:
        loc = f"P{self.page_no}" if self.page_no else self.category
        scope = ",".join(self.doc_types) or "*"
        return f"[{self.chunk_id} | {self.source_name} / {loc} | 适用文书：{scope} | v{self.version}] {self.text}"


def _chunk_index_text(chunk: KbChunk) -> str:
    """构造条款统一检索文本：包含标题(source_name)、分类、正文与标签。"""
    return f"{chunk.source_name} {chunk.category} {chunk.text} {' '.join(chunk.tags)}"


class KbRagService:
    """本地护理规范/评价标准知识库与检索器（纯内存 + 可选 SQLite 持久化）。"""

    def __init__(self, conn: Any | None = None):
        self.conn = conn
        self._chunks: list[KbChunk] = []
        self._fts_ready = False
        self._ext_fts_ready = False
        self._fts_conn: sqlite3.Connection | None = None
        self._init_local_fts()
        if conn is not None:
            self.ensure_schema(conn)
            self._load_from_db()

    def _init_local_fts(self) -> None:
        """建立实例自有的内存 FTS5 索引（按中文 2/3-gram 预分词），避免外部 SQLite 连接跨线程与短语匹配问题。"""
        try:
            fts_conn = sqlite3.connect(":memory:")
            fts_conn.execute(
                "CREATE VIRTUAL TABLE kb_token_fts USING fts5(chunk_id UNINDEXED, tokens, tokenize='unicode61')"
            )
            self._fts_conn = fts_conn
            self._fts_ready = True
        except Exception:  # noqa: BLE001
            self._fts_conn = None
            self._fts_ready = False

    def _rebuild_fts(self) -> None:
        if not self._fts_ready or self._fts_conn is None:
            return
        try:
            self._fts_conn.execute("DELETE FROM kb_token_fts")
            self._fts_conn.executemany(
                "INSERT INTO kb_token_fts (chunk_id, tokens) VALUES (?, ?)",
                [
                    (c.chunk_id, " ".join(sorted(set(_tokenize_zh(_chunk_index_text(c))))))
                    for c in self._chunks
                ],
            )
            self._fts_conn.commit()
        except Exception:  # noqa: BLE001
            self._fts_ready = False

    def close(self) -> None:
        """关闭实例自有的内存 FTS 连接；外部传入的 self.conn 由调用方负责关闭。"""
        if self._fts_conn is not None:
            try:
                self._fts_conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._fts_conn = None
        self._fts_ready = False

    def ensure_schema(self, conn: Any) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS kb_chunk (
                chunk_id TEXT PRIMARY KEY,
                source_name TEXT NOT NULL,
                category TEXT NOT NULL,
                text TEXT NOT NULL,
                doc_types_csv TEXT DEFAULT '',
                tags_csv TEXT DEFAULT '',
                page_no INTEGER,
                score_val REAL,
                version TEXT DEFAULT '2026.10',
                enabled INTEGER DEFAULT 1
            )
            """
        )
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunk_fts
                USING fts5(chunk_id UNINDEXED, category, text, tags_csv, tokenize='unicode61')
                """
            )
            self._ext_fts_ready = True
        except Exception:  # noqa: BLE001
            self._ext_fts_ready = False
        conn.commit()

    def _load_from_db(self) -> None:
        if self.conn is None:
            return
        rows = self.conn.execute(
            "SELECT chunk_id, source_name, category, text, doc_types_csv, tags_csv, page_no, score_val, version "
            "FROM kb_chunk WHERE enabled = 1 ORDER BY chunk_id"
        ).fetchall()
        self._chunks = [
            KbChunk(
                chunk_id=r[0],
                source_name=r[1],
                category=r[2],
                text=r[3],
                doc_types=[x for x in (r[4] or "").split(",") if x],
                tags=[x for x in (r[5] or "").split(",") if x],
                page_no=r[6],
                score_val=r[7],
                version=r[8] or "2026.10",
            )
            for r in rows
        ]
        self._rebuild_fts()

    def upsert_chunks(self, chunks: list[KbChunk]) -> int:
        by_id = {c.chunk_id: c for c in self._chunks}
        for c in chunks:
            if not c.tags:
                c.tags = detect_event_tags(f"{c.source_name} {c.category} {c.text}")
            by_id[c.chunk_id] = c
            if self.conn is not None:
                self.conn.execute(
                    """
                    INSERT INTO kb_chunk
                        (chunk_id, source_name, category, text, doc_types_csv, tags_csv, page_no, score_val, version, enabled)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                        source_name=excluded.source_name,
                        category=excluded.category,
                        text=excluded.text,
                        doc_types_csv=excluded.doc_types_csv,
                        tags_csv=excluded.tags_csv,
                        page_no=excluded.page_no,
                        score_val=excluded.score_val,
                        version=excluded.version,
                        enabled=1
                    """,
                    (
                        c.chunk_id,
                        c.source_name,
                        c.category,
                        c.text,
                        ",".join(c.doc_types),
                        ",".join(c.tags),
                        c.page_no,
                        c.score_val,
                        c.version,
                    ),
                )
                if self._ext_fts_ready:
                    self.conn.execute("DELETE FROM kb_chunk_fts WHERE chunk_id = ?", (c.chunk_id,))
                    self.conn.execute(
                        "INSERT INTO kb_chunk_fts (chunk_id, category, text, tags_csv) VALUES (?, ?, ?, ?)",
                        (c.chunk_id, c.category, c.text, " ".join(c.tags)),
                    )
        if self.conn is not None:
            self.conn.commit()
        self._chunks = list(by_id.values())
        self._rebuild_fts()
        return len(chunks)

    def load_from_quality_standard_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        source_name: str = "山东大学齐鲁第二医院护理信息质量评价标准(10.14)",
        version: str = "2026.10",
    ) -> int:
        """从 ChartProof 现有 `quality_standard` 表行导入为 RAG 条款。"""
        chunks: list[KbChunk] = []
        for idx, r in enumerate(rows, start=1):
            text = str(r.get("text") or "").strip()
            if not text:
                continue
            category = str(r.get("category") or "其他").strip()
            std_no = str(r.get("standard_no") or f"STD-{idx:03d}").strip()
            doc_code = str(r.get("doc_type_code") or "").strip()
            doc_types = [doc_code] if doc_code else list(CATEGORY_TO_DOC_TYPES.get(category, []))
            chunks.append(
                KbChunk(
                    chunk_id=std_no,
                    source_name=source_name,
                    category=category,
                    text=text,
                    doc_types=doc_types,
                    tags=detect_event_tags(f"{category} {text}"),
                    page_no=r.get("source_row"),
                    score_val=r.get("score"),
                    version=version,
                )
            )
        return self.upsert_chunks(chunks)

    def load_from_excel(
        self,
        xlsx_path: str,
        *,
        source_name: str = "山东大学齐鲁第二医院护理信息质量评价标准(10.14)",
        version: str = "2026.10",
    ) -> int:
        """直接从医院下发的 Excel 评价标准导入为 RAG 条款。"""
        import openpyxl

        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        ws = wb[wb.sheetnames[0]]
        chunks: list[KbChunk] = []
        cur_category = "总原则"
        seq = 0
        for r in range(4, ws.max_row + 1):
            cat_cell = ws.cell(r, 1).value
            txt_cell = ws.cell(r, 3).value
            score_cell = ws.cell(r, 7).value
            if cat_cell and str(cat_cell).strip():
                val = str(cat_cell).strip()
                if val.startswith("参考资料"):
                    continue
                cur_category = val
            if not txt_cell or not str(txt_cell).strip():
                continue
            seq += 1
            text = str(txt_cell).strip()
            doc_types = list(CATEGORY_TO_DOC_TYPES.get(cur_category, []))
            chunks.append(
                KbChunk(
                    chunk_id=f"STD-R{r}",
                    source_name=source_name,
                    category=cur_category,
                    text=text,
                    doc_types=doc_types,
                    tags=detect_event_tags(f"{cur_category} {text}"),
                    page_no=r,
                    score_val=float(score_cell) if isinstance(score_cell, (int, float)) else None,
                    version=version,
                )
            )
        return self.upsert_chunks(chunks)

    @property
    def chunks(self) -> list[KbChunk]:
        return list(self._chunks)

    def retrieve_scored(
        self,
        *,
        query_text: str = "",
        doc_types: list[str] | None = None,
        event_tags: list[str] | None = None,
        fts_limit: int = 40,
    ) -> list[tuple[float, KbChunk, bool]]:
        """综合文书类型 + 事件标签/自定义标签 + FTS5 全文检索 + 关键词重合度打分，返回 (score, chunk, has_signal) 降序列表。"""
        if not self._chunks:
            return []
        raw_doc_types = [str(d).strip().upper() for d in (doc_types or []) if str(d).strip()]
        doc_set = {d for d in raw_doc_types if d != "*"}
        unrestricted = not raw_doc_types or "*" in raw_doc_types
        tag_set = set(event_tags or []) | set(detect_event_tags(query_text))
        q_lower = (query_text or "").lower()
        q_tokens = set(_tokenize_zh(query_text))
        chunk_tokens = {c.chunk_id: set(_tokenize_zh(_chunk_index_text(c))) for c in self._chunks}
        df: dict[str, int] = {}
        for tokens in chunk_tokens.values():
            for tok in tokens:
                df[tok] = df.get(tok, 0) + 1

        fts_scores: dict[str, float] = {}
        if self._fts_ready and self._fts_conn is not None and query_text:
            # 用与索引一致的分词器提取 token；按临床关键词 + IDF/词频重要性排序，不再按 Unicode 字典序截前 80 词
            import math
            from collections import Counter as _Counter

            raw_q_tokens = _tokenize_zh(query_text)
            qtf = _Counter(raw_q_tokens)
            # 临床关键词必须按与索引一致的分词器预处理（如“分娩镇痛”→分娩/娩镇/镇痛/分娩镇/娩镇痛），
            # 否则 4 字及以上或带标点/单位的词永远无法与 2/3-gram token 相交而失去加权。
            clinical_terms = set()
            for kws in EVENT_TAG_KEYWORDS.values():
                for kw in kws:
                    clinical_terms.add(kw.lower())
                    clinical_terms.update(_tokenize_zh(kw))
            n_chunks = max(1, len(self._chunks))

            def _term_weight(t: str) -> float:
                idf = math.log((n_chunks + 1) / (df.get(t, 0) + 1))
                freq_boost = min(2.0, math.log1p(qtf.get(t, 0)))
                length_boost = 2.0 if len(t) == 3 and re.fullmatch(r"[\u4e00-\u9fff]+", t) else 1.0
                return (4.0 if t in clinical_terms else 0.0) + idf * freq_boost * 1.5 + length_boost

            candidates = [t for t in set(raw_q_tokens) if len(t) >= 2 and df.get(t, 0) > 0]
            priority = sorted([t for t in candidates if t in clinical_terms], key=lambda t: (-_term_weight(t), -len(t), t))
            rest = sorted([t for t in candidates if t not in clinical_terms], key=lambda t: (-_term_weight(t), -len(t), t))
            terms = (priority + rest)[:80]
            if terms:
                fts_query = " OR ".join(f'"{t}"' for t in terms)
                try:
                    fts_rows = self._fts_conn.execute(
                        "SELECT chunk_id, bm25(kb_token_fts) AS rank FROM kb_token_fts WHERE kb_token_fts MATCH ? ORDER BY rank LIMIT ?",
                        (fts_query, max(fts_limit, 30)),
                    ).fetchall()
                    for pos, row in enumerate(fts_rows):
                        fts_scores[str(row[0])] = max(0.5, 3.0 - pos * 0.12)
                except Exception:  # noqa: BLE001
                    fts_scores = {}

        scored: list[tuple[float, KbChunk, bool]] = []
        for chunk in self._chunks:
            score = 0.0
            # 文书类型命中：专科条款加分，不属于当前文书类型的专科条款降权（不再只给 0 分），通配条款低权重
            chunk_doc_types = {d.upper() for d in chunk.doc_types if d}
            specific_types = chunk_doc_types - {"*"}
            if not unrestricted and doc_set:
                if specific_types & doc_set:
                    score += 3.5
                elif "*" in chunk_doc_types:
                    score += 1.0
                elif specific_types:
                    score -= 2.5
            # 事件标签 + 用户自定义标签命中（递减上限，避免多标签条款无限叠加压过精准条款）
            chunk_tags = {str(t).strip() for t in (chunk.tags or []) if str(t).strip()}
            overlap_tags = tag_set & chunk_tags
            custom_tag_hits = {
                t for t in chunk_tags
                if t not in overlap_tags and len(t) >= 2 and q_lower and t.lower() in q_lower
            }
            all_overlap_tags = overlap_tags | custom_tag_hits
            if all_overlap_tags:
                score += min(7.0, 3.5 + 1.75 * (len(all_overlap_tags) - 1))
            # FTS5 全文检索加分
            fts_hit = chunk.chunk_id in fts_scores
            if fts_hit:
                score += fts_scores[chunk.chunk_id]
            # 关键词重合度
            overlap_tok = 0
            if q_tokens:
                overlap_tok = len(q_tokens & chunk_tokens.get(chunk.chunk_id, set()))
                if overlap_tok:
                    score += min(6.0, overlap_tok * 0.45)
            has_signal = bool(all_overlap_tags or fts_hit or overlap_tok)
            if score > 0:
                scored.append((score, chunk, has_signal))

        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        return scored

    def retrieve(
        self,
        *,
        query_text: str = "",
        doc_types: list[str] | None = None,
        event_tags: list[str] | None = None,
        top_k: int = 8,
    ) -> list[KbChunk]:
        """综合文书类型 + 事件标签 + FTS5 全文检索 + 关键词重合度检索 Top-K 条款。"""
        scored = self.retrieve_scored(
            query_text=query_text,
            doc_types=doc_types,
            event_tags=event_tags,
            fts_limit=max(top_k * 3, 30),
        )
        return [c for _, c, _ in scored[:top_k]]


__all__ = ["KbChunk", "KbRagService", "detect_event_tags"]

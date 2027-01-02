"""V8 数据存储：Markdown 技能包/知识库（带版本历史）+ SQLite 病例/文书/问题/反馈/调用日志。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .config import V8Paths, load_settings, provider_configs
from .deidentify import Deidentifier, MaskSession
from .evidence import GLUED_DATETIME_RE, is_frequency_finding
from .identity import mask_identities
from .kb_rag import CATEGORY_TO_DOC_TYPES
from .util import now_iso

# ------------------------------------------------------------------ 文书类型与默认技能

DOC_TYPES: list[tuple[str, str]] = [
    ("TW", "电子体温单"),
    ("DC", "待产记录"),
    ("TZ", "生命体征记录单"),
    ("BZ", "危重护理记录单"),
    ("XT", "血糖记录单"),
    ("FM", "分娩记录"),
    ("CY", "催产引产记录"),
    ("XSE", "出生记录"),
    ("HC", "分娩安全核查记录"),
    ("CC", "产程记录"),
    ("YZ", "医嘱单"),
    ("HL", "护理记录单"),
]
DOC_TYPE_NAMES = dict(DOC_TYPES)
DOC_TYPE_CODES = {code for code, _name in DOC_TYPES}
_DOC_TYPE_ALIASES: dict[str, str] = {
    **{name: code for code, name in DOC_TYPES},
    "通用": "*",
    "全部": "*",
    "ALL": "*",
    "体温单": "TW",
    "手术安全核查记录": "HC",
    "分娩安全核查": "HC",
    "危重单": "BZ",
    "体征单": "TZ",
    "血糖单": "XT",
    "新生儿出生记录": "XSE",
    "医嘱执行": "YZ",
}


def normalize_doc_types(raw: Any, *, strict: bool = False, default: list[str] | None = None) -> list[str]:
    """规范化技能/知识库的适用文书代码列表（支持中英文分隔符、大小写与中文文书名映射）。"""
    if raw is None:
        items: list[str] = []
    elif isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[,，、;；\s]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = []
        for elem in raw:
            if elem is None:
                continue
            for part in re.split(r"[,，、;；\s]+", str(elem)):
                part = part.strip()
                if part:
                    items.append(part)
    else:
        items = [str(raw).strip()] if str(raw).strip() else []

    out: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for token in items:
        mapped = _DOC_TYPE_ALIASES.get(token) or _DOC_TYPE_ALIASES.get(token.upper())
        code = mapped if mapped is not None else token.upper()
        if code == "*" or code in DOC_TYPE_CODES:
            if code not in seen:
                seen.add(code)
                out.append(code)
        else:
            invalid.append(token)
            if not strict and token not in seen:
                seen.add(token)
                out.append(token)
    if strict and invalid:
        valid_str = ", ".join(code for code, _ in DOC_TYPES)
        raise ValueError(f"包含不支持的文书类型代码：{'、'.join(invalid)}（可选：{valid_str} 或 *）")
    if not out:
        return list(default) if default is not None else ["*"]
    return out

DOC_TYPE_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("TW", ("体温单", "体温")),
    ("DC", ("待产",)),
    ("TZ", ("生命体征", "体征单")),
    ("BZ", ("危重", "病重", "病危")),
    ("XT", ("血糖",)),
    ("FM", ("分娩记录", "分娩单")),
    ("CY", ("催产", "引产", "缩宫素")),
    ("XSE", ("出生记录", "新生儿", "出生")),
    ("HC", ("分娩安全核查", "安全核查", "核查单", "核查表")),
    ("CC", ("产程",)),
    ("YZ", ("医嘱",)),
    ("HL", ("护理记录", "一般护理", "护理单")),
]


def guess_doc_type(title: str) -> str | None:
    text = str(title or "")
    # 先匹配更具体的“分娩记录/分娩单”等，避免“出生”误伤；关键词表顺序已按优先级排列
    for code, keywords in DOC_TYPE_KEYWORDS:
        if any(kw in text for kw in keywords):
            return code
    return None


# ------------------------------------------------------------------ Markdown frontmatter

def _parse_scalar(value: str) -> Any:
    v = value.strip()
    if v.startswith("[") and v.endswith("]"):
        try:
            data = json.loads(v.replace("，", ","))
            if isinstance(data, list):
                return [str(x) for x in data]
        except ValueError:
            pass
        inner = v[1:-1].strip()
        return [x.strip().strip("'\"") for x in inner.split(",") if x.strip()] if inner else []
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(v) if re.fullmatch(r"-?\d+", v) else (float(v) if re.fullmatch(r"-?\d+\.\d+", v) else v)
    except ValueError:
        return v


def parse_markdown(text: str, default_id: str = "") -> tuple[dict[str, Any], str]:
    """解析简单 frontmatter（key: value），返回 (meta, body)。"""
    raw = (text or "").lstrip("\ufeff")
    meta: dict[str, Any] = {}
    body = raw
    if raw.startswith("---"):
        lines = raw.splitlines()
        end = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end = i
                break
        if end is not None:
            for line in lines[1:end]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                meta[key.strip()] = _parse_scalar(value)
            body = "\n".join(lines[end + 1 :]).lstrip("\n")
    if default_id and not meta.get("id"):
        meta["id"] = default_id
    return meta, body


def _dump_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ",".join(str(x) for x in value)
    return str(value if value is not None else "")


def dump_markdown(meta: dict[str, Any], body: str) -> str:
    order = ["id", "name", "title", "category", "doc_types", "tags", "version", "enabled", "score", "updated_at"]
    keys = [k for k in order if k in meta] + [k for k in meta if k not in order]
    lines = ["---"]
    for key in keys:
        if meta.get(key) is None:
            continue
        lines.append(f"{key}: {_dump_value(meta[key])}")
    lines.append("---")
    lines.append("")
    lines.append((body or "").strip())
    lines.append("")
    return "\n".join(lines)


def entry_enabled(meta: dict[str, Any], default: bool = True) -> bool:
    enabled = meta.get("enabled")
    if isinstance(enabled, str):
        return enabled.strip().lower() in ("true", "1", "yes", "on")
    return bool(enabled) if enabled is not None else default


def _normalize_entry(meta: dict[str, Any], body: str, entry_id: str, source_path: Path) -> dict[str, Any]:
    doc_types = meta.get("doc_types", [])
    if isinstance(doc_types, str):
        doc_types = [x.strip() for x in doc_types.split(",") if x.strip()]
    tags = meta.get("tags", [])
    if isinstance(tags, str):
        tags = [x.strip() for x in tags.split(",") if x.strip()]
    try:
        version = int(meta.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    return {
        "id": entry_id,
        "name": str(meta.get("name") or meta.get("title") or entry_id),
        "title": str(meta.get("title") or meta.get("name") or entry_id),
        "category": str(meta.get("category") or ""),
        "doc_types": doc_types,
        "doc_types_text": ",".join(doc_types),
        "tags": tags,
        "tags_text": ",".join(tags),
        "version": version,
        "enabled": entry_enabled(meta),
        "score": meta.get("score"),
        "updated_at": str(meta.get("updated_at") or ""),
        "body": body,
        "path": str(source_path),
    }


class MarkdownCollection:
    """技能包 / 知识库文件集合：文件即数据源，每次保存生成新版本并归档旧版本。"""

    def __init__(self, directory: Path, versions_dir: Path, kind: str):
        self.directory = directory
        self.versions_dir = versions_dir
        self.kind = kind
        self.directory.mkdir(parents=True, exist_ok=True)
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        # 进程内索引：{path: ((mtime_ns, size), entry)}；仅文件变更时重新读取，避免每次 get/save 全目录重扫 O(N²)
        self._cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        self.revision = 0  # 供规则指纹缓存判断是否需要重算

    def _files(self) -> list[Path]:
        return sorted(self.directory.glob("*.md"), key=lambda p: p.name.lower())

    def _load_path(self, path: Path) -> dict[str, Any] | None:
        key = str(path)
        try:
            st = path.stat()
        except OSError:
            self._cache.pop(key, None)
            return None
        sig = (st.st_mtime_ns, st.st_size)
        cached = self._cache.get(key)
        if cached is not None and cached[0] == sig:
            return dict(cached[1])
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        meta, body = parse_markdown(text, default_id=path.stem)
        entry = _normalize_entry(meta, body, str(meta.get("id") or path.stem), path)
        self._cache[key] = (sig, entry)
        return dict(entry)

    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        files = self._files()
        seen: set[str] = set()
        for path in files:
            seen.add(str(path))
            entry = self._load_path(path)
            if entry is None:
                continue
            if enabled_only and not entry["enabled"]:
                continue
            out.append(entry)
        for stale in list(self._cache):
            if stale not in seen:
                self._cache.pop(stale, None)
        return out

    def get(self, entry_id: str) -> dict[str, Any] | None:
        target = str(entry_id or "").strip().lower()
        if not target:
            return None
        # 快路径：ID 通常等于文件名，直接读单个文件；仅找不到时才回退全表匹配
        for path in self._files():
            if path.stem.lower() == target:
                entry = self._load_path(path)
                if entry is not None and entry["id"].lower() == target:
                    return entry
        for entry in self.list():
            if entry["id"].lower() == target:
                return entry
        return None

    def _id_taken(self, candidate: str) -> bool:
        target = candidate.lower()
        if any(p.stem.lower() == target for p in self._files()):
            return True
        return self.get(candidate) is not None

    def delete(self, entry_id: str) -> bool:
        """删除条目文件及其历史版本（内置条目由调用方先行拦截）。"""
        entry = self.get(entry_id)
        if entry is None:
            return False
        path = Path(entry["path"])
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise ValueError(f"删除条目文件失败：{exc}") from exc
        self._cache.pop(str(path), None)
        arch_dir = self.versions_dir / str(entry["id"])
        try:
            if arch_dir.is_dir():
                import shutil

                shutil.rmtree(arch_dir, ignore_errors=True)
        except OSError:
            pass
        self.revision += 1
        return True

    def _next_id(self, prefix: str) -> str:
        nums = []
        pat = re.compile(rf"^{re.escape(prefix)}(\d+)$", re.IGNORECASE)
        for p in self._files():
            m = pat.match(p.stem)
            if m:
                nums.append(int(m.group(1)))
        n = (max(nums) if nums else 0) + 1
        candidate = f"{prefix}{n:03d}"
        while self._id_taken(candidate):
            n += 1
            candidate = f"{prefix}{n:03d}"
        return candidate

    def next_id(self, *, prefix: str = "KB-") -> str:
        return self._next_id(prefix)

    def save(
        self,
        entry_id: str | None = None,
        *,
        meta: dict[str, Any] | None = None,
        body: str | None = None,
        actor: str = "本机操作人",
        note: str = "",
    ) -> dict[str, Any]:
        meta_in = dict(meta or {})
        existing: dict[str, Any] | None = None
        if entry_id:
            existing = self.get(entry_id)
        if existing is not None:
            entry_id = existing["id"]  # 以磁盘上的规范大小写为准，避免 Windows 大小写不敏感导致覆盖
        elif not entry_id:
            if self.kind == "skill":
                doc_types = meta_in.get("doc_types") or []
                if isinstance(doc_types, str):
                    doc_types = [x.strip() for x in doc_types.split(",") if x.strip()]
                suffix = str(doc_types[0]) if doc_types and doc_types[0] != "*" else "custom"
                suffix = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "-", suffix).strip("-") or "custom"
                base = f"skill-{suffix}"
                candidate = base
                n = 2
                while self._id_taken(candidate):
                    candidate = f"{base}-{n}"
                    n += 1
                entry_id = candidate
            else:
                entry_id = self.next_id(prefix=meta_in.get("id_prefix") or "KB-")
        else:
            candidate = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "-", entry_id).strip("-") or entry_id
            if self._id_taken(candidate):
                # 指定了已存在的 ID（含大小写变体）但未查到：避免覆盖，改用原规范 ID
                hit = self.get(entry_id)
                if hit is not None:
                    existing = hit
                    entry_id = hit["id"]
                else:
                    n = 2
                    base = candidate
                    while self._id_taken(candidate):
                        candidate = f"{base}-{n}"
                        n += 1
                    entry_id = candidate
            else:
                entry_id = candidate

        path = Path(existing["path"]) if existing is not None and existing.get("path") else self.directory / f"{entry_id}.md"
        now = now_iso()
        old_meta: dict[str, Any] = {}
        old_body = ""
        if existing is not None:
            old_meta = {
                "id": existing["id"],
                "name": existing["name"],
                "title": existing["title"],
                "category": existing["category"],
                "doc_types": existing["doc_types"],
                "tags": existing["tags"],
                "version": existing["version"],
                "enabled": existing["enabled"],
                "score": existing.get("score"),
                "updated_at": existing["updated_at"],
            }
            old_body = existing["body"]
            # 归档旧版本全文
            arch_dir = self.versions_dir / entry_id
            arch_dir.mkdir(parents=True, exist_ok=True)
            arch = arch_dir / f"v{existing['version']}.md"
            if not arch.exists():
                arch.write_text(dump_markdown(old_meta, old_body), encoding="utf-8")

        merged_meta: dict[str, Any] = {}
        if existing is not None:
            merged_meta.update(
                {
                    "id": existing["id"],
                    "name": existing["name"],
                    "title": existing["title"],
                    "category": existing["category"],
                    "doc_types": existing["doc_types"],
                    "tags": existing["tags"],
                    "enabled": existing["enabled"],
                    "score": existing.get("score"),
                }
            )
        for key, value in meta_in.items():
            if key == "doc_types":
                value = normalize_doc_types(value, strict=False)
            elif key == "tags" and isinstance(value, str):
                value = [x.strip() for x in re.split(r"[,，、;；]+", value) if x.strip()]
            merged_meta[key] = value
        if self.kind == "skill":
            if "name" in meta_in and "title" not in meta_in:
                merged_meta["title"] = meta_in["name"]
            if "title" in meta_in and "name" not in meta_in:
                merged_meta["name"] = meta_in["title"]
        else:
            if "title" in meta_in and "name" not in meta_in:
                merged_meta["name"] = meta_in["title"]
        merged_meta["id"] = entry_id
        merged_meta["version"] = int(existing["version"]) + 1 if existing else 1
        merged_meta.setdefault("enabled", True)
        merged_meta["updated_at"] = now
        new_body = existing["body"] if (existing is not None and body is None) else (body or "")
        path.write_text(dump_markdown(merged_meta, new_body), encoding="utf-8")
        self._cache.pop(str(path), None)
        saved = self.get(entry_id)
        if saved is None:
            raise RuntimeError("保存技能/知识条目失败")
        self.revision += 1
        return saved

    def versions(self, entry_id: str) -> list[dict[str, Any]]:
        current = self.get(entry_id)
        if current is None:
            return []
        clean_meta = {
            k: current.get(k)
            for k in ("id", "name", "title", "category", "doc_types", "tags", "version", "enabled", "score", "updated_at")
            if current.get(k) is not None
        }
        out = [{"version": current["version"], "content": dump_markdown(clean_meta, current["body"]), "is_current": True, "enabled": current["enabled"], "updated_at": current["updated_at"]}]
        arch_dir = self.versions_dir / entry_id
        if arch_dir.is_dir():
            for path in arch_dir.glob("v*.md"):
                m = re.fullmatch(r"v(\d+)\.md", path.name)
                if not m:
                    continue
                try:
                    content = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                meta, _body = parse_markdown(content, default_id=entry_id)
                out.append({
                    "version": int(m.group(1)), "content": content, "is_current": False,
                    "enabled": entry_enabled(meta, current["enabled"]), "updated_at": str(meta.get("updated_at") or ""),
                })
        out.sort(key=lambda x: -int(x["version"]))
        return out

    def version_content(self, entry_id: str, version: int) -> dict[str, Any] | None:
        for item in self.versions(entry_id):
            if int(item["version"]) == int(version):
                return item
        return None


# ------------------------------------------------------------------ 默认技能内容

DEFAULT_SKILLS = [
    {
        "id": "skill-general",
        "name": "全局审核总则",
        "doc_types": ["*"],
        "body": """## 怎么查
先核对整份病例表头（姓名/住院号/床号/孕周/诊断/GPAL）是否一致；再按时间顺序通读跨文书时间线，检查入院、临产、破膜、分娩、手术、转科、返回病房等关键事件是否连贯；最后结合各文书专属技能检查记录完整性、临床逻辑与书写规范。

## 检查重点
1. 跨文书矛盾：同一指标/时间/诊断/床号在不同文书中不一致（GPAL、孕周、破膜时间、宫口开全时间、床号、分娩方式等）；产房待产床（“待08”等）与病房床号不同属转床，不报告。孕周为动态值：入院表头/首页诊断中的孕周是入院时点，待产/产程/病程记录中的孕周随孕周增长而变化，比较前先加上两次记录相隔的天数，换算后相差≤1周不判矛盾，仍相差≥2周或方向相反（如入院 39+3、后续 38+5）才提示。
2. 记录缺失：应记录而未记录（每班接班评估/病情变化记录、疼痛评分与镇痛后复评、生命体征频次、异常事件处理闭环等）。判断“缺失”前先核对相邻时间行与全部列：处理后下一行已记录复查/效果（如 NST 反应型、胎心恢复、疼痛评分下降）时，不得判为无复查/无闭环；同一行或相邻行已记录吸氧、停滴/调速、改变体位、汇报医师等任一处理措施时即视为已处理，不得因“仅吸氧”“未停滴”判处理措施不完整；确需提示只指出具体哪次异常后缺少处理或评价。
3. 临床逻辑：时间倒置、数值异常（如脉压差 < 20mmHg）、处置与记录不匹配、转科/手术期间记录断档。注意：临产/破膜早于入院登记属于正常就诊过程，不得判为时间倒置。
4. 术语规范：错别字（辅料→敷料）、不规范缩写（d/分→滴/分、大夫→医师、“二联”未写药名）、语句残缺。日期脱敏平移开启时不检查“日期写法不统一”。

## 可以忽略
- 表头中已脱敏的占位符（【患者1姓名】等）；
- 正常排版换行、表格列顺序、页眉页脚、印刷体标题；
- 不影响含义的空格、标点与常见简写（本科室技能另有要求的除外）；
- 摘要包未展示的页面不要臆测为缺失，没有原文依据不要编造问题；
- 表单上没有印出的栏目不得按缺失报告；没有实施的操作（如未行分娩镇痛）不要求其后续评估。

## 需要重点检查
- 同一事件在两份文书上的时间不一致；
- 关键评估/复评缺失（疼痛、跌倒、压疮、VTE、自理能力等）；
- 危重/病重患者记录频次与每班接班评估；
- 用药名称、剂量、滴速与观察记录的逻辑关系。

## 输出要求
只输出有原文依据的问题；每条须给出逐字原文证据、所在文书与页码、原因与修改建议；evidence 必须逐字来自摘要包/原文，不得改写或编造。""",
    },
    {
        "id": "skill-TW",
        "name": "电子体温单审核技能",
        "doc_types": ["TW"],
        "body": """## 怎么查
电子体温单（TW）已由程序按坐标还原为“每日一行”的表格（体温、脉搏、呼吸、疼痛按时点列出，血压、大便、体重、出入量按日列出）。先核对表头身份信息，再逐日核对数值、频次与事件时间。

## 检查重点
- 表头身份信息（入院日期、床号、病案号）与明确文字说明是否准确、与其他文书一致；
- 入院/转入/分娩/手术/出院/死亡等明确标注的事件时间与实际、医嘱执行时间是否一致；
- 入院当日：体温、脉搏、呼吸、血压、疼痛、大便、体重、身高齐全；手术/分娩当日：有体重和疼痛评分；住院期间大便每日记录（以上漏项由程序核对，不必重复报告）；
- 体温≥37.5℃后有复测，降温处理后有复测值；疼痛评分≥4 分后有止痛措施与复评；
- 体重栏写“卧床”属于科室认可的合规写法，不得作为问题报告。

## 可以忽略
- 表格最后一行是导出当日，可能尚未录完，不据此判漏记；
- 未能还原为每日表格的体温单（只有零散数字和符号）不做数值判断；
- 页眉页脚、印刷体医院名称、图例及已脱敏的姓名/住院号占位符。

## 需要重点检查
- 表头身份信息与日期错误；
- 明确文字事件时间与危重单/待产记录/医嘱执行时间矛盾；
- 同日同时点的体温、脉搏、血压与危重单/生命体征单/待产记录不一致；
- 发热、疼痛≥4 分后没有复测或复评。""",
    },
    {
        "id": "skill-DC",
        "name": "待产记录审核技能",
        "doc_types": ["DC"],
        "body": """## 怎么查
先核对表头 GPAL、孕周、诊断、床号、入院日期是否准确且与其他文书一致；再通读待产记录时间线，检查胎心、宫缩、宫口、先露、胎膜、血压、用药（安宝/缩宫素/阿托西班等）与医嘱执行记录。

## 检查重点
- GPAL、孕周、诊断与危重单/分娩记录/产程记录是否一致；
- 胎心监护记录频次与异常处理（NST 反应欠佳→复查/吸氧/报告医师）；
- 确定临产时间以分娩安全核查表“确定临产”阶段为准，不要用分娩记录的“宫缩规律时间”反推；
- 宫缩、阴道流血、腹痛变化；临产时间、破膜时间；
- 用药名称、剂量、滴速（滴/分），保胎药/缩宫素使用与观察记录；
- 转科（产房/病房）时间与后续记录衔接。

## 可以忽略
- 正常排版换行、重复表头；
- 已脱敏的姓名/住院号；
- 无临床意义的印刷体说明文字。

## 需要重点检查
- GPAL/孕周/床号与危重单矛盾；
- 停监护、停滴、转科后记录是否连续；
- “辅料”“d/分”“大夫”等不规范用词。""",
    },
    {
        "id": "skill-TZ",
        "name": "生命体征记录单审核技能",
        "doc_types": ["TZ"],
        "body": """## 怎么查
按时间顺序核对每一条生命体征记录（体温、脉搏、呼吸、血压、血氧等），检查记录频次、时间连续性、异常值以及是否与危重单/体温单重复或矛盾。

## 检查重点
- 仅对危重/病重患者要求生命体征至少每 4 小时记录 1 次、体温至少每日 4 次；非危重患者不得套用病重频次标准；
- 血压明显异常或脉压差过窄（如 110/98，脉压 12mmHg）需核实是否为录入错误；
- 分娩后 2 小时生命体征连续监测；
- 同时间点与危重单、体温单的数值是否一致；有无漏项/只有日期没有时间。

## 可以忽略
- 正常范围内的常规生命体征重复记录；
- 页眉表头、印刷体列名；
- 已脱敏的标识。

## 需要重点检查
- 危重/病重患者住院期间记录时间间隔超过 4 小时的空档；
- 脉压差异常、血压与危重单重复；
- 停心电监护后仍按监护频次记录或反之。""",
    },
    {
        "id": "skill-BZ",
        "name": "危重护理记录单审核技能",
        "doc_types": ["BZ"],
        "body": """## 怎么查
危重单通常页数多、按班次连续记录。先核对首页表头（姓名、病案号、床号、诊断、孕周、GPAL），再按日期时间逐页检查：首次记录、每班记录、交班小结、生命体征、出入量、用药与病情观察、转科/手术返回记录。

## 检查重点
- 新下病重/病危首次记录是否写明病情简要进展、下达危重原因、腕带位置；
- 每班是否有接班评估与病情变化记录（按班次/时间段判断内容连续性，不以是否出现“交班小结”字面标题作硬性缺失判定）；
- 生命体征频次口径：危重/病重患者生命体征至少每 4 小时 1 次、体温每日至少 4 次；病情稳定后每班至少记录 1 次是护理记录频次，两种口径不得互相套用，也不得把“每班 1 次”当作“每 4 小时 1 次”判缺失；
- 出入量：食物含水量、饮水量、出量颜色/性状；
- 病情观察、护理措施及效果是否客观完整；手术/介入患者是否记录麻醉方式、手术名称、返回病室时间、切口/引流情况；
- 转科/转产房期间记录是否连续；床号变化是否同步更新；用药（安宝、缩宫素、阿托西班、抗生素等）剂量、滴速、泵入速度与观察。

## 可以忽略
- 表格线、页眉页脚、重复表头；已脱敏标识；
- 正常停测胎心、入睡巡视等常规记录（除非频次/时间异常）；
- 相邻时间行已有复查/处理/效果记录的异常值，不再判“无复查/无闭环”。

## 需要重点检查
- 每班接班评估/病情变化记录断档、记录频次不足、转科/手术记录断档；
- “辅料”“d/分”“大夫”等错别字/不规范用词；
- 血压脉压差过窄、重复时间戳、生命体征异常未处理；
- 与待产记录/分娩记录/生命体征记录单的时间与数值矛盾；
- 手写签名/勾选痕迹不在文字层，不判定签名缺失（确需提示仅列低危并注明人工核对原图）。""",
    },
    {
        "id": "skill-XT",
        "name": "血糖记录单审核技能",
        "doc_types": ["XT"],
        "body": """## 怎么查
核对血糖单表头（姓名、病案号、床号）与各时点血糖记录（空腹、三餐前后、睡前、夜间、随机），检查时点完整性、异常血糖处理与胰岛素使用记录。

## 检查重点
- 各时点是否漏记（空腹、餐后、睡前、夜间等）；
- 高血糖/低血糖阈值及复测、处理记录；
- 胰岛素名称、剂量、给药时间与血糖对应关系；
- 血糖单与病程/危重单记录的血糖值是否一致。

## 可以忽略
- 表格空白行、页眉页脚；已脱敏标识。

## 需要重点检查
- 应测时点缺失；异常值无处理/复测；数值与危重单矛盾。""",
    },
    {
        "id": "skill-FM",
        "name": "分娩记录审核技能",
        "doc_types": ["FM"],
        "body": """## 怎么查
核对分娩记录表头（GPAL、孕周、诊断、住院号）与产程时间锚点：宫缩规律时间、宫口开全时间、破膜时间与方式、胎儿娩出时间、胎盘娩出时间、总产程/各产程时限；再核对新生儿信息、会阴/切口、出血量、镇痛方式等。

## 检查重点
- 时间链：宫缩规律→宫口开全→胎儿娩出→胎盘娩出，各产程时限计算是否自洽；
- 破膜时间、方式、羊水性状与催产引产记录/产程记录是否一致；
- GPAL、孕周、诊断与其他文书一致；
- 新生儿性别/体重/身长与出生记录一致（Apgar 评分在出生记录中核对，分娩记录不要求记录 Apgar）；
- 会阴裂伤/侧切/缝合、产后出血量、分娩镇痛记录与“辅料→敷料”等术语；已写“分娩镇痛：椎管内麻醉”等具体方式时不得判“未记录镇痛方式”，只能指出具体药物/疼痛评分/效果评价缺失；
- 产后观察：1小时内每15分钟、1～2小时每30分钟一次（漏测由程序核对，不必重复报告）；急产指总产程不足3小时；

## 可以忽略
- 内缝（缝合：内）的针数；产后1小时15分钟、1小时45分钟未测量；
- 页眉页脚、已脱敏标识；
- 与临床无关的排版空格。

## 需要重点检查
- 宫缩规律时间与催产记录矛盾、产程时限计算错误；
- 破膜时间不一致、产后出血记录缺失、会阴/胎盘描述矛盾。""",
    },
    {
        "id": "skill-CY",
        "name": "催产引产记录审核技能",
        "doc_types": ["CY"],
        "body": """## 怎么查
核对催产/引产记录表头（姓名、孕周、胎次、住院号）与用药记录（缩宫素/安宝/阿托西班等）：剂量、滴数（滴/分）、静滴/泵入方式、调速/停滴时间；同步核对胎心、宫缩、血压、破膜与产程进展。

## 检查重点
- 缩宫素/保胎药的名称、剂量、滴速、给药途径、起止时间；
- 宫缩描述（强度、频率、持续时间）与产程记录/分娩记录“宫缩规律时间”是否一致；
- 胎心监护、NST 异常处理；
- “容指”“容指松”“容一指”是规范的宫口描述，不得因未写厘米数报告；常规递增滴速不要求逐次写调节依据；
- 破膜时间、羊水性状与分娩记录/产程记录是否一致；
- 错别字“辅料”“d/分”；血压栏全程空白或填“/”、“压疮高危因素”栏空白不报告。

## 可以忽略
- 重复页眉表头、空行；已脱敏标识。

## 需要重点检查
- 宫缩规律时间矛盾、破膜记录不一致；
- 用药滴速/剂量与医嘱不符、停滴/调速无记录；
- 胎心异常（NST 反应欠佳）无复查/处理闭环；异常胎心后后续任一时间行再次记录胎心（含恢复正常）即视为已复查，不判缺失；末次异常胎心距分娩<10分钟时不判“无复查”；异常所在行或相邻行已记录吸氧、停滴/调速缩宫素、改变体位、汇报医师等任一措施即视为已处理，不得因“仅吸氧”“未停滴”再判处理措施不完整。""",
    },
    {
        "id": "skill-XSE",
        "name": "出生记录审核技能",
        "doc_types": ["XSE"],
        "body": """## 怎么查
核对出生记录表头（新生儿姓名/母亲姓名、病案号含新生儿副号、出生时间、性别、体重、身长、Apgar 评分、复苏抢救情况）并与分娩记录、待产记录/出生时间一致。

## 检查重点
- 出生时间、性别、体重、身长与分娩记录一致；
- Apgar 1/5 分钟评分、复苏措施、羊水情况记录；皮肤接触“未做”但已转新生儿科的不报告；
- 新生儿病案号与母亲住院号关系（如 _1 副号）；
- 母婴信息、腕带/标识记录。

## 可以忽略
- 本表单没有脐带、胎盘、出生后即刻处理栏，不得报告这些项目缺失；Apgar 10 分钟栏仅在需要时填写，为空不报告；签名是图片，不报告签名问题；
- 页眉页脚、已脱敏标识；正常印刷体说明。

## 需要重点检查
- 与分娩记录出生时间/体重/性别矛盾；Apgar 缺失或与抢救记录矛盾。""",
    },
    {
        "id": "skill-HC",
        "name": "分娩安全核查记录审核技能",
        "doc_types": ["HC"],
        "body": """## 怎么查
核对产房分娩安全核查表（确定临产、准备接产、分娩后2小时三个阶段）的核查项目：产妇及胎儿异常征象、急产/产后出血/子宫瘢痕等风险史、备血/抗菌药物/硫酸镁等准备、新生儿复苏用品、产后出血与转儿科评估等。若确为手术安全核查表，则按麻醉实施前/手术开始前/患者离开手术室前三时点核对，不将产房核查表误当手术核查表。

## 检查重点
- 产房分娩安全核查三个阶段（确定临产/准备接产/分娩后2小时）的项目记录是否齐全；
- 核查表中的异常征象、风险因素、用药/备血/复苏准备与分娩记录、产程记录、护理记录是否一致；
- 记录时间与临产、接产、产后2小时观察时间是否吻合；
- 表头身份信息与其他文书一致；“产后出血史”“急产史”是既往史，不与本次分娩比较；
- 勾选框已还原为文字时（“√”=已勾选，“□”=未勾选），核对勾选内容与诊断、用药、产次、产程和分娩记录是否一致；漏勾、同时勾选是和否、清点物品由程序核对。

## 可以忽略
- 文字中没有“√/□”时说明未取得勾选状态，不推断勾选了哪一项，也不报告未勾选；表格线；已脱敏标识；
- 签名是图片，不在文字层，不报告签名问题。

## 需要重点检查
- 核查项目与产程/分娩/产后记录矛盾；
- 风险因素或异常征象已出现但核查表未记录的明确文字项；
- 不要把产房分娩安全核查表当作手术安全核查表要求三时点或手术清点。""",
    },
    {
        "id": "skill-CC",
        "name": "产程记录审核技能",
        "doc_types": ["CC"],
        "body": """## 怎么查
按时间顺序核对产程记录中的胎心、宫缩、宫口扩张、先露位置、宫颈成熟度、胎膜、羊水性状、血压、阴检、镇痛、吸氧及异常事件处理（胸闷、NST 异常等）。

## 检查重点
- 产程时间轴与分娩记录（宫缩规律、宫口开全、破膜、胎儿娩出）是否一致；
- 宫口扩张、先露下降、宫缩描述是否连续连贯；
- 实施了分娩镇痛时：镇痛前、后疼痛评分及复评符号（缺失应重点提示）；没有实施镇痛的不要求评分和复评；
- 破膜时间、方式、羊水性状；异常事件（胸闷/吸氧/NST 反应欠佳）是否有处理与复查闭环；
- 不规范简称（如“二联”未写明具体药物）、记录格式是否统一；“容指松”“容一指”等是规范的宫口描述，不得因未量化报告。

## 可以忽略
- 本表单印有血压、胎位列，但本院通常不在此填写，整列空白不报告（科室如要求填写，请修改本条）；血压下降等异常事件后没有复测值仍应报告；本表单没有体温列；
- 表头、页眉页脚、已脱敏标识；正常规律记录。

## 需要重点检查
- 产程时间与分娩记录矛盾、破膜时间不一致；
- 疼痛评分/复评缺失、胎心异常处理后无复查（相邻时间行已记录 NST 反应型/胎心恢复时不算）、宫口记录格式混乱。""",
    },
    {
        "id": "skill-YZ",
        "name": "医嘱单审核技能",
        "doc_types": ["YZ"],
        "body": """## 怎么查
核对长期/临时医嘱的开立时间、医嘱内容、剂量、频次、途径、停止时间、医师签名与执行记录。

## 检查重点
- 医嘱时间逻辑（开始≤停止、临时医嘱执行时间）；
- 高危药品/皮试/抗生素等记录完整性；
- 医嘱与护理记录执行时间、途径、剂量是否一致；
- 执行记录是否完整（手写签名不在文字层，不判定缺签名）。

## 可以忽略
- 表格线、印刷体页眉页脚、已脱敏标识；手写签名/核对者签名痕迹。

## 需要重点检查
- 有医嘱无执行记录、时间矛盾、剂量途径不一致。""",
    },
    {
        "id": "skill-HL",
        "name": "护理记录单审核技能",
        "doc_types": ["HL"],
        "body": """## 怎么查
按时间顺序核对护理记录单的首次记录、病情观察、护理措施及效果、评估记录（跌倒、压疮、VTE、自理能力、疼痛）、出入量、健康宣教、转科/出院记录。

## 检查重点
- 入院/转入首次护理记录是否完整；
- 病情观察、措施、效果是否闭环；
- 评估频次与记录是否规范；
- 与危重单/生命体征单/分娩记录的时间、数值是否一致；
- 错别字与不规范表述。

## 可以忽略
- 表头、页眉页脚、已脱敏标识；常规排版换行。

## 需要重点检查
- 关键评估缺失、记录与医嘱/其他文书矛盾、护理措施无效果评价。""",
    },
]


# 上一版官方发布的内置技能正文哈希：仅当本地正文未被用户修改过（仍等于上一版官方正文）时自动升级到当前 DEFAULT_SKILLS；
# 每次发布新版内置技能后，需把“发布前”的正文哈希追加到此处（保留更早版本），否则跳过版本升级的旧安装不会自动升级。
_BUILTIN_SKILL_OFFICIAL_HASHES: dict[str, str | tuple[str, ...]] = {
    "skill-general": (
        "47a0c97b1f80d500b0c8bb0b780186bae95e879341f463828daacc1831efbbc4",
        "24ff70c4de3e14fdb5416096853a54fd0bf8b1cd14ed10e7ca3b3660d402b3dc",
        "032bc97f0ef7af7dddb0632f765746fe1517a8899a03b96f5aae8a4213b0f4a0",
        "a833d7dec4e41aeaf730a4540bedeb0f1fdbd49942a638f3a2ebb83d767a3846",
        "b61cbe728177eef57bc341299421a31b911520f94968be5178e5e57c0350e490",
    ),
    "skill-TW": (
        "db92d25ad7a029c68d773b78d0903b1b9c68b1f4309e70dbe996e4e0c1384b52",
        "aaf07244d7abd3bf14084b51f07940ebeb72a953046b4e0619eebe9e9c223f95",
        "99d1fdd4fd7b5a69ef91cdc344d9d3117da3214cd4b1548de972fc05b8256108",
        "1a6c9541b253fe9abdbfea26c43b9c1797d0a2ed7aa389a0d9333b90d1a19c2a",
    ),
    "skill-DC": (
        "4f8fcb824f31938b9f0675d0d87f731f72a69bf01488a32ac4b681e411bc6b3e",
        "28e5f2efd0fcd1a2326fb169c9c38a4a2c0deb1894d468fa6ca9096005883e55",
    ),
    "skill-TZ": (
        "c072c8a5d15d705a7f18a52cc8bb72f45cd8ae1261bad4afaa18df66b93e2bb5",
        "59793b90160cc3fac7cfb4dcaa6b25a18efc42eb12dde3608f73000def32e7d0",
    ),
    "skill-BZ": (
        "3ebc851855bcc512ae4a18581094ce07a60fac27f39967af0434190e674f76b5",
        "7b6b782889f67d72eaf499cff7ff20bbe9551d823e2c09272caf764505474fc1",
        "6fee64d869951e9acee4596cf90773fe361b9c083c2a8aef7567b027c4bdc164",
    ),
    "skill-XT": (
        "a1664d4ebd860c968785a34fe54cd206efcbc109d0eb142d1a595b356cf61b7c",
    ),
    "skill-FM": (
        "87aba7d4b0b886230548dad0fa730de5fd1128ba6dcb18778b56718213b15255",
        "e11b9280771c702a0d9bfab8c928f2dc2afe563fa8cf4e1d00014a706df98e0d",
        "6249b45edd68ccd0fb36d780c53c9589aec3e9b919ac53f188e422442aa9268d",
    ),
    "skill-CY": (
        "d6107dacdbe0cd027ab08601c4a95583a5a84123257366fa019e8a9c22b2e498",
        "ff34335a043687f257becf7d2cfe87aec622565a188e3c8e291140e310709f0e",
        "ee865680cb40f04c645daf49e9cf7f7b32b7a06405173d6fe4132a42202050ff",
    ),
    "skill-XSE": (
        "e03bacb885c7a7552aa0b8d3deb11ac2071061f7bcea94f80a86d75ce9c05613",
        "fa8c39dac1e9c13bd7d76255c91d7833d94b2c2a4a92412c7493114c36c541c7",
    ),
    "skill-HC": (
        "970187992ce7110bd04084534466249e2557a2cd8081b515577dc24881559702",
        "2892fe1baef8cd762da1854020c6b5bd152821bd846024e2409b13ec855e7d66",
        "d7967689162cdd5322f7131685acdc319d57199b50eada498c0b5bc0ac9799da",
        "1bd18281bb3499a46f5c9cca39c4df17c324b4a4bd27738ac22f65715b4ebf43",
    ),
    "skill-CC": (
        "8938e77665a4d1a986c67663a51965b21daa98865a12bff1d2abfe128bcebde1",
        "305dbfc505b2809acf3a3c96d65300357afefbffd8cd1122a40f162469454522",
        "4476b4be62bafd838dfdf9e5ba36b709a1c6739a38d5864d51b11164ae26b1b3",
    ),
    "skill-YZ": (
        "cb6c45810896d715bd275ceb314b48291f7d24155d84563363057a046e5ecaee",
        "d37cbb3be3e133f49b0b5d172bfacbbb736b274a97611f17719681f8b8c154eb",
    ),
    "skill-HL": (
        "6f70f54f55f85679d95af36e8ac36d0af909c5172c86616558989e41766d8cd1",
    ),
}


def _write_skill_files(paths: V8Paths, collection: MarkdownCollection) -> int:
    count = 0
    for item in DEFAULT_SKILLS:
        existing = collection.get(item["id"])
        if existing is None:
            collection.save(item["id"], meta={"name": item["name"], "doc_types": item["doc_types"], "enabled": True}, body=item["body"])
            count += 1
            continue
        cur_hash = hashlib.sha256(existing["body"].encode("utf-8")).hexdigest()
        new_hash = hashlib.sha256(item["body"].encode("utf-8")).hexdigest()
        known = _BUILTIN_SKILL_OFFICIAL_HASHES.get(item["id"]) or ()
        official_hashes = (known,) if isinstance(known, str) else known
        # 未经用户改动的旧官方正文自动升级并归档旧版本；用户自行修改过的正文保持原样
        if cur_hash != new_hash and cur_hash in official_hashes:
            collection.save(
                item["id"],
                meta={"name": item["name"], "doc_types": item["doc_types"], "enabled": bool(existing.get("enabled", True))},
                body=item["body"],
            )
            count += 1
    return count


CATEGORY_DOC_TYPES: dict[str, str] = {
    category: ",".join(codes) for category, codes in CATEGORY_TO_DOC_TYPES.items()
}


def _preset_standards() -> list[dict[str, Any]]:
    preset = Path(__file__).resolve().parent / "presets" / "quality_standards.json"
    try:
        data = json.loads(preset.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    standards = data.get("standards") if isinstance(data, dict) else []
    return [x for x in (standards or []) if isinstance(x, dict)]


def _preset_body(item: dict[str, Any], *, legacy_note: bool = False) -> str:
    """内置评价标准正文：只保留规范原文与分值；开发状态备注/旧规则号不再注入审核 Prompt。"""
    category = str(item.get("category") or "其他").strip()
    text = str(item.get("text") or "").strip()
    body = f"## 评价标准\n{text}"
    if item.get("score") is not None:
        body += f"\n\n## 分值\n{category}｜{item.get('score')} 分"
    if legacy_note:
        note = str(item.get("note") or "").strip()
        if note:
            body += f"\n\n## 检查提示\n{note}"
    return body


def builtin_skill_ids() -> set[str]:
    return {str(item["id"]) for item in DEFAULT_SKILLS}


def builtin_knowledge_ids() -> set[str]:
    return {str(item.get("id") or "").strip() for item in _preset_standards() if str(item.get("id") or "").strip()}


def _seed_knowledge_files(collection: MarkdownCollection) -> int:
    if collection.list():
        return 0
    count = 0
    for item in _preset_standards():
        if _save_preset_knowledge(collection, item):
            count += 1
    return count


def _save_preset_knowledge(collection: MarkdownCollection, item: dict[str, Any]) -> bool:
    """按预设条目写入一条知识库文件；返回是否写入。"""
    sid = str(item.get("id") or "").strip()
    text = str(item.get("text") or "").strip()
    if not sid or not text:
        return False
    category = str(item.get("category") or "其他").strip()
    doc_types = str(item.get("doc_type_code") or CATEGORY_DOC_TYPES.get(category, "*") or "*")
    collection.save(
        sid,
        meta={
            "title": f"{category}：{text[:22]}{'…' if len(text) > 22 else ''}",
            "category": category,
            "doc_types": [x.strip() for x in doc_types.split(",") if x.strip()],
            "score": item.get("score"),
            # 只默认启用已映射为自动审核项（mapped）；候选/仅人工/超范围条款默认停用，由管理员审阅后手动开启
            "enabled": str(item.get("disposition") or "").strip() == "mapped",
        },
        body=_preset_body(item),
    )
    return True


def _seed_missing_knowledge_presets(collection: MarkdownCollection) -> int:
    """为已有知识库补充后续版本新增的内置条目（如 QS-96～QS-103），不覆盖用户已有条目。"""
    count = 0
    for item in _preset_standards():
        sid = str(item.get("id") or "").strip()
        if not sid or collection.get(sid) is not None:
            continue
        if _save_preset_knowledge(collection, item):
            count += 1
    return count


def _migrate_knowledge_presets(paths: V8Paths, collection: MarkdownCollection) -> int:
    """一次性迁移旧版已播种的 95 条知识：去掉开发备注、仅启用 mapped 条款。"""
    marker = paths.config_dir / "knowledge_presets_v2.migrated"
    if marker.exists():
        return 0
    updated = 0
    for item in _preset_standards():
        sid = str(item.get("id") or "").strip()
        if not sid:
            continue
        entry = collection.get(sid)
        if entry is None:
            continue
        old_body = _preset_body(item, legacy_note=True).strip()
        new_body = _preset_body(item).strip()
        cur_body = str(entry.get("body") or "").strip()
        disposition = str(item.get("disposition") or "").strip()
        if cur_body == new_body:
            if disposition != "mapped" and entry.get("enabled", True):
                collection.save(sid, meta={"enabled": False})
                updated += 1
            continue
        # 仅升级仍为旧版默认正文的条目，用户自行改过的正文保持原样
        if cur_body != old_body:
            continue
        collection.save(
            sid,
            meta={"enabled": bool(entry.get("enabled", True)) and disposition == "mapped"},
            body=new_body,
        )
        updated += 1
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("v2\n", encoding="utf-8")
    except OSError:
        pass
    return updated


_V3_LEGACY_PRESET_TEXTS: dict[str, str] = {
    "QS-22": "大便每天记录一次，用“*”表示大便失禁，用“   ”表示人工肛门",
    "QS-27": "实施疼痛干预治疗后，根据所用药物或治疔方式达到峰值效果的时间，如：皮下注射用药30min,静脉给药15min，口服给药1h，贴剂4h后（或遵说明书），进行疼痛复评，并有复评符号，疼痛评分<4 分，恢复常规评估",
    "QS-77": "VTE风险评估单评估时机、频次准确，评估内容正确，警示标识悬挂（或电子信息正确显示示）及粘贴正确",
    "QS-98": "分娩记录应完整记录分娩方式、产程各阶段时间（宫缩规律、破膜、宫口开全、胎儿娩出、胎盘娩出）、胎儿娩出时间与Apgar评分、出生体重与性别、产后出血量、会阴/切口情况及分娩镇痛方式",
    "QS-99": "分娩记录中的胎儿娩出时间、胎盘娩出时间、Apgar评分、出生体重、性别应与出生记录、电子体温单及分娩安全核查记录一致；产后2小时观察应记录阴道出血量、宫缩及血压",
    "QS-100": "待产记录应逐次记录宫缩（间隔、持续时间）、宫口扩张、胎先露下降、胎心率、血压及疼痛评分，并记录每次检查的时间与检查者",
    "QS-103": "分娩安全核查记录应在产妇入院/临产、确定临产、分娩前、产后等各阶段逐项完成核查并签名；各阶段关键信息（孕周、胎先露、胎心、宫缩、分娩方式）应与其他文书一致",
}
_V3_DISPOSITION_CHANGES: dict[str, tuple[bool, bool]] = {
    # sid: (v2_default_enabled, v3_default_enabled)
    "QS-05": (True, False),
    "QS-06": (True, False),
    "QS-28": (True, False),
    "QS-29": (True, False),
    "QS-30": (False, True),
    "QS-32": (True, False),
    "QS-36": (False, True),
    "QS-37": (False, True),
    "QS-43": (False, True),
    "QS-57": (True, False),
    "QS-59": (True, False),
}


def _migrate_knowledge_presets_v3(paths: V8Paths, collection: MarkdownCollection) -> int:
    """一次性迁移旧版内置知识：修复错别字/空白符号、消除与技能包冲突的条目，并补齐护理记录单默认启用规则。"""
    marker = paths.config_dir / "knowledge_presets_v3.migrated"
    if marker.exists():
        return 0
    updated = 0
    for item in _preset_standards():
        sid = str(item.get("id") or "").strip()
        if sid not in _V3_LEGACY_PRESET_TEXTS and sid not in _V3_DISPOSITION_CHANGES:
            continue
        entry = collection.get(sid)
        if entry is None:
            continue
        new_body = _preset_body(item).strip()
        cur_body = str(entry.get("body") or "").strip()
        old_text = _V3_LEGACY_PRESET_TEXTS.get(sid)
        old_body = _preset_body({**item, "text": old_text}).strip() if old_text else new_body
        # 用户自行修改过的正文一律保持原样，不覆盖
        if cur_body not in (old_body, new_body):
            continue
        meta_patch: dict[str, Any] = {}
        body_patch: str | None = None
        if cur_body != new_body:
            category = str(item.get("category") or "其他").strip()
            text = str(item.get("text") or "").strip()
            meta_patch["title"] = f"{category}：{text[:22]}{'…' if len(text) > 22 else ''}"
            body_patch = new_body
        if sid in _V3_DISPOSITION_CHANGES:
            old_en, new_en = _V3_DISPOSITION_CHANGES[sid]
            if bool(entry.get("enabled", True)) == old_en and old_en != new_en:
                meta_patch["enabled"] = new_en
        if meta_patch or body_patch is not None:
            collection.save(sid, meta=meta_patch, body=body_patch, note="内置规范 v3 对齐升级")
            updated += 1
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("v3\n", encoding="utf-8")
    except OSError:
        pass
    return updated


# 系统补充条款按本院表单实际栏目修订：旧文要求了表单没有的栏目，造成每份文书都误报缺失
_V4_LEGACY_PRESET_TEXTS: dict[str, str] = {
    "QS-96": "使用缩宫素/催产素引产或催产时，应记录引产/催产指征、缩宫素剂量与滴速（滴/分）、每次调节时间及调节依据；每次调节后应记录宫缩（间隔、持续时间）与胎心率",
    "QS-100": "待产记录应逐次记录宫缩（间隔、持续时间）、宫口扩张、胎先露下降、胎心率、血压及疼痛评分，并记录每次检查的时间（手写检查者签名不在文字层，不直接判缺失）",
    "QS-102": "出生记录应完整记录出生时间、性别、出生体重、身长、Apgar评分（1分钟/5分钟）、羊水情况、脐带与胎盘情况、出生后即刻处理及母婴皮肤接触/早开奶情况；出生时间、性别、体重应与分娩记录一致",
    "QS-103": "分娩安全核查记录应在确定临产、准备接产、分娩后2小时等各阶段逐项完成核查（手写勾选与签名不在文字层，不直接判缺失）；各阶段关键信息（孕周、胎先露、胎心、宫缩、分娩方式）应与其他文书一致",
}


def _migrate_knowledge_presets_v4(paths: V8Paths, collection: MarkdownCollection) -> int:
    """一次性把未经科室修改的 QS-96/100/102/103 升级为与表单一致的正文；改过的保留原样。"""
    marker = paths.config_dir / "knowledge_presets_v4.migrated"
    if marker.exists():
        return 0
    updated = 0
    for item in _preset_standards():
        sid = str(item.get("id") or "").strip()
        entry = collection.get(sid) if sid in _V4_LEGACY_PRESET_TEXTS else None
        if entry is None:
            continue
        old_bodies = {_preset_body({**item, "text": _V4_LEGACY_PRESET_TEXTS[sid]}).strip()}
        if sid in _V3_LEGACY_PRESET_TEXTS:
            old_bodies.add(_preset_body({**item, "text": _V3_LEGACY_PRESET_TEXTS[sid]}).strip())
        if str(entry.get("body") or "").strip() not in old_bodies:
            continue
        text = str(item.get("text") or "").strip()
        title = f"{str(item.get('category') or '其他').strip()}：{text[:22]}{'…' if len(text) > 22 else ''}"
        collection.save(sid, meta={"title": title}, body=_preset_body(item).strip(), note="内置规范 v4 与表单栏目对齐")
        updated += 1
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("v4\n", encoding="utf-8")
    except OSError:
        pass
    return updated


# 护士长反馈确认的口径：催产血压、待产血压/先露部空白不报，产后观察按时点核对
_V5_LEGACY_PRESET_TEXTS: dict[str, str] = {
    "QS-96": "使用缩宫素/催产素引产或催产时，应记录缩宫素剂量与滴速（滴/分）、每次调节的时间；每次调节后应记录宫缩（间隔、持续时间）与胎心率；血压栏应填写实测值，不得全程空白或填“/”。因胎心异常、宫缩过强等情况调慢或停滴时，应在备注写明原因",
    "QS-97": "催产引产期间应按规定频次监测并记录血压、脉搏、宫缩及胎心率；出现宫缩过强、胎心异常、血压骤升等情况时，应立即记录处理措施及处理后的复查结果",
    "QS-99": "分娩记录中的胎儿娩出时间、胎盘娩出时间、出生体重、性别应与出生记录、电子体温单及分娩安全核查记录一致；产后2小时观察应记录阴道出血量、宫缩及血压",
    "QS-100": "待产记录应按表单栏目逐次记录胎心率、宫缩、胎动及记录时间；表单印有血压、先露部栏的，不得整列空白；备注中应记录病情变化、用药与处理、转科或转产房时间，异常情况处理后应有复查或转归",
}


def _migrate_knowledge_presets_v5(paths: V8Paths, collection: MarkdownCollection) -> int:
    """一次性把未经科室修改的 QS-96/97/99/100 升级为护士长确认的口径；改过的保留原样。"""
    marker = paths.config_dir / "knowledge_presets_v5.migrated"
    if marker.exists():
        return 0
    updated = 0
    for item in _preset_standards():
        sid = str(item.get("id") or "").strip()
        entry = collection.get(sid) if sid in _V5_LEGACY_PRESET_TEXTS else None
        if entry is None or str(entry.get("body") or "").strip() != _preset_body({**item, "text": _V5_LEGACY_PRESET_TEXTS[sid]}).strip():
            continue
        text = str(item.get("text") or "").strip()
        title = f"{str(item.get('category') or '其他').strip()}：{text[:22]}{'…' if len(text) > 22 else ''}"
        collection.save(sid, meta={"title": title}, body=_preset_body(item).strip(), note="内置规范 v5 按护士长反馈口径修订")
        updated += 1
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("v5\n", encoding="utf-8")
    except OSError:
        pass
    return updated


# ------------------------------------------------------------------ SQLite 存储

class AuditInputChangedError(ValueError):
    """审核期间病例或文书集合发生变化，本次结果不得写回。"""


def _norm_finding_text(value: Any) -> str:
    return re.sub(r"[\s，。；：、（）()【】\[\],.;:!?！？\"'“”‘’\-—_/]", "", str(value or "")).lower()


def finding_text_key(value: Any) -> str:
    """问题文本的“无损格式归一”键：只处理全半角、大小写、空白与纯句读符号。

    绝不删除任何有临床含义的字词（前/后、左/右、量/部位、药名、数值……）及比较/算术符号
    （<、>、≤、≥、=、+、-、±、/、% 等），也不做同义词归并。
    小数点（含前导小数点如 .5mg）与时间/比例冒号（08:00、1:100）完整保留，仅剔除不紧邻数字的英文句点/冒号。
    """
    import unicodedata

    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = re.sub(r"[\s，。；、！？“”‘’「」『』（）()【】\[\]{}《》\"',;!?·]", "", text)
    text = re.sub(r"(?<!\d)\.(?!\d)", "", text)
    text = re.sub(r"(?<!\d):(?!\d)", "", text)
    return text


def coerce_finding_id(value: Any) -> int | None:
    """把模型回填的历史问题编号（12 / "12" / "F12" / "#12"）解析成整数；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    m = re.fullmatch(r"\s*[Ff#]?\s*(\d{1,9})\s*", str(value))
    if m and int(m.group(1)) > 0:
        return int(m.group(1))
    return None


# 模型证据常见的文书标签/页码前缀（如“[DC P1]”“[HL#101 P1]”“待产记录 P1：”）；
# 只去掉这类前缀，保留证据里的日期时间数值以免丢失事件锚点。
_EVIDENCE_MATCH_PREFIX_RES = (
    re.compile(r"^[\[【]\s*[A-Za-z]{1,6}\s*(?:#?\d+)?\s*(?:P\s*\d+)?\s*[\]】]\s*"),
    re.compile(r"^[^|；;\n：:]{1,40}?\s*(?:P\s*\d+|第\s*\d+\s*页)\s*[：:]\s*"),
)


def _strip_match_evidence_prefix(value: Any) -> str:
    raw = str(value or "").strip()
    changed = True
    while changed and raw:
        changed = False
        for pattern in _EVIDENCE_MATCH_PREFIX_RES:
            new = pattern.sub("", raw, count=1).strip()
            if new != raw:
                raw = new
                changed = True
    return raw


class V8Store:
    def __init__(self, paths: V8Paths):
        self.paths = paths
        paths.ensure_dirs()
        self._lock = threading.RLock()
        self._rules_stamp_cache: tuple[float, tuple[Any, ...], str] | None = None
        self.conn = sqlite3.connect(str(paths.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()
        self._migrate_legacy_audit_stamps()
        self._migrate_finding_date_text()
        self.skills = MarkdownCollection(paths.skills_dir, paths.versions_dir / "skills", "skill")
        self.knowledge = MarkdownCollection(paths.knowledge_dir, paths.versions_dir / "knowledge", "knowledge")
        _write_skill_files(paths, self.skills)
        _seed_knowledge_files(self.knowledge)
        _migrate_knowledge_presets(paths, self.knowledge)
        _seed_missing_knowledge_presets(self.knowledge)
        _migrate_knowledge_presets_v3(paths, self.knowledge)
        _migrate_knowledge_presets_v4(paths, self.knowledge)
        _migrate_knowledge_presets_v5(paths, self.knowledge)

    def _init_schema(self) -> None:
        with self._lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS case_group (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_code TEXT NOT NULL UNIQUE,
                    patient_name TEXT, inpatient_no TEXT, department TEXT, bed_no TEXT, admission_date TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_mask_alias (
                    case_id INTEGER NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY (case_id, field, value)
                );
                CREATE TABLE IF NOT EXISTS document (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    doc_type TEXT,
                    original_name TEXT,
                    stored_path TEXT NOT NULL,
                    page_count INTEGER DEFAULT 0,
                    parse_note TEXT,
                    file_hash TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS document_page (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL,
                    page_index INTEGER NOT NULL,
                    text TEXT DEFAULT '',
                    blocks_json TEXT DEFAULT '[]',
                    pipeline TEXT DEFAULT '',
                    text_layer_status TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    UNIQUE(document_id, page_index)
                );
                CREATE TABLE IF NOT EXISTS audit_rule_snapshot (
                    id INTEGER PRIMARY KEY,
                    content TEXT NOT NULL UNIQUE
                );
                CREATE TABLE IF NOT EXISTS audit_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id INTEGER NOT NULL,
                    document_id INTEGER,
                    status TEXT NOT NULL,
                    model TEXT,
                    prompt_tokens INTEGER DEFAULT 0,
                    completion_tokens INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    skills_json TEXT DEFAULT '[]',
                    kb_ids_json TEXT DEFAULT '[]',
                    findings_count INTEGER DEFAULT 0,
                    pages_total INTEGER DEFAULT 0,
                    pages_included INTEGER DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS finding (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id INTEGER NOT NULL,
                    run_id INTEGER,
                    severity TEXT,
                    category TEXT,
                    title TEXT,
                    document_id INTEGER,
                    document_title TEXT,
                    page_index INTEGER,
                    evidence TEXT,
                    reason TEXT,
                    suggestion TEXT,
                    rule_ref TEXT,
                    evidence_verified INTEGER DEFAULT 0,
                    related_docs_json TEXT DEFAULT '[]',
                    candidate_finding_id INTEGER,
                    status TEXT DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    status_updated_at TEXT,
                    assigned_nurse_id INTEGER,
                    rectification_exported_at TEXT
                );
                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id INTEGER,
                    finding_id INTEGER,
                    finding_title TEXT,
                    finding_reason TEXT,
                    finding_evidence TEXT,
                    case_code TEXT,
                    doc_type TEXT,
                    feedback_type TEXT,
                    content TEXT NOT NULL,
                    expected TEXT,
                    status TEXT DEFAULT 'pending',
                    resolution_target TEXT,
                    resolution_id TEXT,
                    resolution_version INTEGER,
                    resolution_note TEXT,
                    resolution_summary TEXT,
                    created_at TEXT NOT NULL,
                    processed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS llm_call (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id INTEGER,
                    call_type TEXT,
                    mask_enabled INTEGER,
                    model TEXT,
                    status TEXT,
                    prompt_tokens INTEGER DEFAULT 0,
                    completion_tokens INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    duration_ms INTEGER,
                    error_message TEXT,
                    request_path TEXT,
                    started_at TEXT,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS nurse (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    aliases_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_doc_case ON document(case_id);
                CREATE INDEX IF NOT EXISTS idx_page_doc ON document_page(document_id, page_index);
                CREATE INDEX IF NOT EXISTS idx_finding_case ON finding(case_id);
                CREATE INDEX IF NOT EXISTS idx_feedback_finding ON feedback(finding_id);
                """
            )
            # 兼容旧库：补充反馈关联问题的快照字段，避免原问题/文书被删除后反馈找不到上下文
            existing_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(feedback)").fetchall()}
            # 旧反馈没有提交时的脱敏副本，不能根据今天的病例信息猜测补齐。
            for col in ("finding_title", "finding_reason", "finding_evidence", "finding_snapshot", "masked_context"):
                if col not in existing_cols:
                    self.conn.execute(f"ALTER TABLE feedback ADD COLUMN {col} TEXT")
            # 旧记录无法根据今天的配置推断当时是否启用了脱敏，保留 NULL。
            call_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(llm_call)")}
            if "mask_enabled" not in call_cols:
                self.conn.execute("ALTER TABLE llm_call ADD COLUMN mask_enabled INTEGER")
            # 兼容旧库：记录审核范围（空=全量审核，非空=聚焦该文书）
            nurse_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(nurse)")}
            if "alias_sources_json" not in nurse_cols:
                self.conn.execute("ALTER TABLE nurse ADD COLUMN alias_sources_json TEXT DEFAULT '{}'")
            run_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(audit_run)").fetchall()}
            if "document_id" not in run_cols:
                self.conn.execute("ALTER TABLE audit_run ADD COLUMN document_id INTEGER")
            for col, ddl in (
                ("pages_total", "INTEGER DEFAULT 0"),
                ("pages_included", "INTEGER DEFAULT 0"),
                ("input_stamp", "TEXT"),
                ("rule_versions_json", "TEXT DEFAULT '[]'"),
            ):
                if col not in run_cols:
                    self.conn.execute(f"ALTER TABLE audit_run ADD COLUMN {col} {ddl}")
            doc_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(document)").fetchall()}
            if "file_hash" not in doc_cols:
                self.conn.execute("ALTER TABLE document ADD COLUMN file_hash TEXT DEFAULT ''")
            # 文书被更正后的新版替换：旧版保留原件备查，不再参与审核、统计和导出
            if "superseded_by" not in doc_cols:
                self.conn.execute("ALTER TABLE document ADD COLUMN superseded_by INTEGER")
                self.conn.execute("ALTER TABLE document ADD COLUMN superseded_at TEXT")
            fb_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(feedback)").fetchall()}
            if "case_code" not in fb_cols:
                self.conn.execute("ALTER TABLE feedback ADD COLUMN case_code TEXT")
            find_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(finding)").fetchall()}
            if "related_docs_json" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN related_docs_json TEXT DEFAULT '[]'")
            # 兼容旧库：记录问题状态最近一次变更时间（已确认问题即确认时间），供整改文档展示确认时间
            if "status_updated_at" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN status_updated_at TEXT")
            if "candidate_finding_id" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN candidate_finding_id INTEGER")
            # 兼容旧库：记录护士长手动指定的整改责任人（nurse.id），切页或再次预览时沿用
            # similar_finding_id：程序判断“疑似上次已处理过的同一问题”，只作提示，由人决定是否沿用
            # variants_json：护士长沿用结论时记下的其他写法，下次逐字相同即自动归到该结论
            if "similar_finding_id" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN similar_finding_id INTEGER")
            if "variants_json" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN variants_json TEXT DEFAULT '[]'")
            if "assigned_nurse_id" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN assigned_nurse_id INTEGER")
            # 兼容旧库：记录问题最近一次导出整改通知单的时间，供整改文档页区分“未导出 / 已导出”
            if "rectification_exported_at" not in find_cols:
                self.conn.execute("ALTER TABLE finding ADD COLUMN rectification_exported_at TEXT")
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ---- 基础查询
    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            cur = self.conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return int(cur.lastrowid or 0)

    # ---- 病例
    def list_cases(self) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM case_group ORDER BY id DESC")
        for row in rows:
            row.update(self.case_stats(row["id"]))
        return rows

    @staticmethod
    def _legacy_audit_input_stamp(case: dict[str, Any], docs: list[dict[str, Any]]) -> str:
        fields = [case.get(k) for k in ("patient_name", "inpatient_no", "bed_no", "admission_date", "department")]
        inputs = [(d["id"], d.get("doc_type"), d.get("title"), d.get("page_count")) for d in docs]
        return hashlib.sha256(json.dumps([fields, sorted(inputs)]).encode()).hexdigest()

    def _config_stamp_signature(self) -> tuple[Any, ...]:
        out: list[Any] = []
        for path in (
            self.paths.settings_file,
            self.paths.config_dir / "llm_defaults.json",
            self.paths.config_dir / "llm.key",
        ):
            try:
                st = path.stat()
                out.append((str(path), st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((str(path), 0, 0))
        return tuple(out)

    def audit_rules_stamp(self) -> str:
        """启用技能/知识条目版本 + 模型配置 + 脱敏设置指纹，用于识别“规则/模型已变更，建议重审”。"""
        key = (self.skills.revision, self.knowledge.revision, self._config_stamp_signature())
        now = time.monotonic()
        cached = self._rules_stamp_cache
        if cached is not None and cached[1] == key and now - cached[0] < 2.0:
            return cached[2]
        skills = sorted(
            (
                str(e.get("id") or ""),
                int(e.get("version") or 0),
                str(e.get("updated_at") or ""),
                hashlib.sha256(str(e.get("body") or "").encode("utf-8")).hexdigest()[:16],
            )
            for e in self.skills.list(enabled_only=True)
        )
        knowledge = sorted(
            (
                str(e.get("id") or ""),
                int(e.get("version") or 0),
                str(e.get("updated_at") or ""),
                hashlib.sha256(str(e.get("body") or "").encode("utf-8")).hexdigest()[:16],
            )
            for e in self.knowledge.list(enabled_only=True)
        )
        providers = [
            (
                str(p.get("key") or ""),
                str(p.get("name") or ""),
                str(p.get("base_url") or ""),
                str(p.get("model") or ""),
                str(p.get("reasoning_effort") or ""),
                bool(p.get("has_key")),
            )
            for p in provider_configs(self.paths)
        ]
        settings = load_settings(self.paths)
        payload = {
            "skills": skills,
            "knowledge": knowledge,
            "providers": providers,
            "mask": bool(settings.get("mask", True)),
            "shift_dates": bool(settings.get("shift_dates", True)),
        }
        stamp = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        self._rules_stamp_cache = (now, key, stamp)
        return stamp

    def audit_input_stamp(self, case: dict[str, Any], docs: list[dict[str, Any]]) -> str:
        """绑定本次送审的病例信息与文书集合（不含规则/模型配置），仅在病例或文书变更时触发“变更待审”。"""
        return self._legacy_audit_input_stamp(case, docs)

    def _migrate_legacy_audit_stamps(self) -> int:
        """一次性迁移历史全量审核指纹：
        1. 旧版 v2: 指纹混入了知识库/技能/模型配置，规则更新或升级后会导致未变动的已全审病例误标“变更待审”；
        2. 更早版本的全量审核记录未写入 input_stamp，导致未变动的已全审病例一直显示“部分审核”。
        仅对“已成功全量审核、纳入全部页面、当前文书总页数一致且审核后病例与文书均无新增/修改”的记录回填当前病例+文书指纹。
        """
        with self._lock:
            ver_row = self.conn.execute("PRAGMA user_version").fetchone()
            version = int(ver_row[0] or 0) if ver_row else 0
            if version >= 1:
                return 0
            migrated = 0
            cases = self._rows("SELECT * FROM case_group")
            for case in cases:
                cid = int(case["id"])
                full = self._one(
                    "SELECT id, input_stamp, pages_included, pages_total, created_at, finished_at FROM audit_run "
                    "WHERE case_id = ? AND status = 'ok' AND document_id IS NULL ORDER BY id DESC LIMIT 1",
                    (cid,),
                )
                if not full:
                    continue
                stored_stamp = str(full.get("input_stamp") or "")
                if stored_stamp and not stored_stamp.startswith("v2:"):
                    continue
                docs = self.list_documents(cid)
                if not docs:
                    continue
                pages_total = int(full.get("pages_total") or 0)
                pages_included = int(full.get("pages_included") or 0)
                if pages_total <= 0 or pages_total != pages_included:
                    continue
                if sum(int(d.get("page_count") or 0) for d in docs) != pages_total:
                    continue
                run_time = str(full.get("finished_at") or full.get("created_at") or "")
                if not run_time:
                    continue
                if str(case.get("updated_at") or "") > run_time:
                    continue
                if any(str(d.get("created_at") or "") > run_time for d in docs):
                    continue
                new_stamp = self.audit_input_stamp(case, docs)
                self.conn.execute("UPDATE audit_run SET input_stamp = ? WHERE id = ?", (new_stamp, int(full["id"])))
                migrated += 1
            self.conn.execute("PRAGMA user_version = 1")
            self.conn.commit()
            return migrated

    def _migrate_finding_date_text(self) -> int:
        """一次性修复历史问题文字：把“D24”换回真实日期，并给粘连的日期时间补空格。"""
        with self._lock:
            version = int((self.conn.execute("PRAGMA user_version").fetchone() or [0])[0] or 0)
            if version >= 2:
                return 0
            fixed = 0
            for case in self._rows("SELECT id, admission_date FROM case_group"):
                session = Deidentifier().create_session(admission_date=case.get("admission_date"))
                # 有入院日期时，旧审核的 D0 就是入院日；没有则无法可靠换算，只补空格
                session._date_delta_counts = dict.fromkeys(range(0, 200), 1) if session.base_date else {}
                for row in self._rows("SELECT id, title, reason, suggestion, evidence FROM finding WHERE case_id = ?", (case["id"],)):
                    changes: dict[str, str] = {}
                    for key in ("title", "reason", "suggestion", "evidence"):
                        before = str(row.get(key) or "")
                        after = before if key == "evidence" else session.restore_prose(before)
                        after = GLUED_DATETIME_RE.sub(r"\1 ", after)
                        if after != before:
                            changes[key] = after
                    if changes:
                        sets = ", ".join(f"{k} = ?" for k in changes)
                        self.conn.execute(f"UPDATE finding SET {sets} WHERE id = ?", (*changes.values(), row["id"]))
                        fixed += 1
            self.conn.execute("PRAGMA user_version = 2")
            self.conn.commit()
            return fixed

    def audit_content_stamp(self, case_id: int) -> str:
        """当前病例与全部文书（含页文本）的内容指纹，用于防止审核期间移动/删除文书后写回旧结果。"""
        with self._lock:
            case = self._one("SELECT * FROM case_group WHERE id = ?", (case_id,))
            if case is None:
                raise KeyError("病例不存在")
            docs = self._rows("SELECT * FROM document WHERE case_id = ? AND superseded_by IS NULL ORDER BY id", (case_id,))
            base = self._legacy_audit_input_stamp(case, docs)
            notes = [(int(d["id"]), str(d.get("doc_type") or ""), str(d.get("parse_note") or "")) for d in docs]
            page_digests = []
            for d in docs:
                page_rows = self._rows("SELECT page_index, text FROM document_page WHERE document_id = ? ORDER BY page_index", (int(d["id"]),))
                payload = "\n".join(f"{r['page_index']}:{r.get('text') or ''}" for r in page_rows)
                page_digests.append((int(d["id"]), hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]))
            return hashlib.sha256(json.dumps([base, notes, page_digests], ensure_ascii=False).encode("utf-8")).hexdigest()

    def case_stats(self, case_id: int) -> dict[str, Any]:
        docs = self.list_documents(case_id)
        findings = self._rows(
            "SELECT severity, status, COUNT(*) AS n, "
            "SUM(CASE WHEN rectification_exported_at IS NOT NULL AND rectification_exported_at != '' THEN 1 ELSE 0 END) AS exported_n, "
            "MAX(CASE WHEN rectification_exported_at IS NOT NULL AND rectification_exported_at != '' THEN rectification_exported_at ELSE '' END) AS last_exported_at "
            "FROM finding WHERE case_id = ? GROUP BY severity, status",
            (case_id,),
        )
        counts: dict[str, int] = {}
        exported_counts: dict[str, int] = {}
        exported_at_by_status: dict[str, str] = {}
        last_exported_at = ""
        high_total = 0
        high_pending = 0
        for r in findings:
            n = int(r["n"] or 0)
            exp_n = int(r["exported_n"] or 0)
            status = str(r["status"] or "pending")
            counts[status] = counts.get(status, 0) + n
            exported_counts[status] = exported_counts.get(status, 0) + exp_n
            ts = str(r["last_exported_at"] or "")
            if ts > exported_at_by_status.get(status, ""):
                exported_at_by_status[status] = ts
            if ts > last_exported_at:
                last_exported_at = ts
            if str(r["severity"] or "") in ("高", "严重"):
                high_total += n
                if status == "pending":
                    high_pending += n
        total = sum(counts.values())
        last_any = self._one("SELECT status, finished_at, created_at FROM audit_run WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,))
        last_ok = self._one("SELECT finished_at, created_at FROM audit_run WHERE case_id = ? AND status = 'ok' ORDER BY id DESC LIMIT 1", (case_id,))
        full = self._one(
            "SELECT input_stamp, pages_included, pages_total FROM audit_run "
            "WHERE case_id = ? AND status = 'ok' AND document_id IS NULL ORDER BY id DESC LIMIT 1", (case_id,),
        )
        coverage = "partial" if last_ok and docs else "none"
        if docs and full and full["input_stamp"]:
            current = self._one("SELECT * FROM case_group WHERE id = ?", (case_id,)) or {}
            stored_stamp = str(full["input_stamp"] or "")
            if stored_stamp != self.audit_input_stamp(current, docs):
                coverage = "changed"
            elif full["pages_total"] and full["pages_total"] == full["pages_included"]:
                coverage = "full"
        last_audit_at = (last_ok or {}).get("finished_at") or (last_ok or {}).get("created_at") or ""
        return {
            "documents": len(docs),
            "audit_coverage": coverage,
            "findings_total": total,
            "findings_pending": counts.get("pending", 0),
            "findings_accepted": counts.get("accepted", 0),
            "findings_dismissed": counts.get("dismissed", 0),
            "findings_accepted_exported": exported_counts.get("accepted", 0),
            "findings_pending_exported": exported_counts.get("pending", 0),
            "findings_dismissed_exported": exported_counts.get("dismissed", 0),
            "findings_exported_total": sum(exported_counts.values()),
            "rectification_exported_at": last_exported_at,
            "rectification_exported_at_by_status": {
                "accepted": exported_at_by_status.get("accepted", ""),
                "pending": exported_at_by_status.get("pending", ""),
                "dismissed": exported_at_by_status.get("dismissed", ""),
            },
            "findings_high": high_total,
            "findings_high_pending": high_pending,
            "last_audit_at": last_audit_at,
            "last_audit_status": (last_any or {}).get("status") or "",
        }

    def create_case(self, data: dict[str, Any]) -> dict[str, Any]:
        now = now_iso()
        day = now[:10].replace("-", "")
        with self._lock:
            # 用自增序列而不是当前行数：删除最近的病例后，编号不能再发给另一位患者（反馈归档仍引用旧编号）
            n = (self._one("SELECT seq AS n FROM sqlite_sequence WHERE name = 'case_group'") or {"n": 0})["n"] + 1
            code = str(data.get("case_code") or f"P{day}-{n:04d}")
            while self._one("SELECT id FROM case_group WHERE case_code = ?", (code,)):
                n += 1
                code = f"P{day}-{n:04d}"
            cur = self.conn.execute(
                "INSERT INTO case_group (case_code, patient_name, inpatient_no, department, bed_no, admission_date, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    code,
                    str(data.get("patient_name") or "").strip() or None,
                    str(data.get("inpatient_no") or "").strip() or None,
                    str(data.get("department") or "").strip() or None,
                    str(data.get("bed_no") or "").strip() or None,
                    str(data.get("admission_date") or "").strip() or None,
                    now,
                    now,
                ),
            )
            self.conn.commit()
            case_id = int(cur.lastrowid)
        return self.get_case(case_id) or {}

    def get_case(self, case_id: int) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM case_group WHERE id = ?", (case_id,))
        if row:
            row.update(self.case_stats(case_id))
        return row

    def update_case(self, case_id: int, data: dict[str, Any]) -> None:
        fields = [k for k in ("patient_name", "inpatient_no", "department", "bed_no", "admission_date") if k in data]
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
        values = {k: str(data.get(k) or "").strip() or None for k in fields}
        with self._lock, self.conn:
            # 旧值可能只出现在无表头的正文、文件名或人工判定中。仅在本病例内用于脱敏。
            old = self._one("SELECT patient_name, inpatient_no, bed_no FROM case_group WHERE id = ?", (case_id,))
            self.conn.executemany(
                "INSERT OR IGNORE INTO case_mask_alias (case_id, field, value) VALUES (?,?,?)",
                [(case_id, k, v) for k, v in (old or {}).items() if v and k in values and values[k] != v],
            )
            self.conn.execute(f"UPDATE case_group SET {sets} WHERE id = ?", (*values.values(), now_iso(), case_id))

    def case_mask_session(
        self, case: dict[str, Any] | None, *, enabled: bool, shift_dates: bool, fallback_base_date: str | None = None,
    ) -> MaskSession:
        """重审和反馈共用身份来源。原始坐标行与 Markdown 可能各自缺少某些栏位。"""
        masker = Deidentifier(enabled=enabled, shift_dates=shift_dates)
        if not enabled:
            return masker.create_session()
        identities = [case] if case else []
        if case:
            aliases = self._rows("SELECT field, value FROM case_mask_alias WHERE case_id = ?", (case["id"],))
            pages = self._rows(
                "SELECT p.text, p.blocks_json FROM document_page p JOIN document d ON p.document_id = d.id "
                "WHERE d.case_id = ? ORDER BY d.id, p.page_index", (case["id"],),
            )
            fields = ("patient_name", "inpatient_no", "bed_no")
            seen = {(k, case.get(k)) for k in fields}

            def add(field: str, value: str) -> None:
                if (field, value) not in seen:
                    identities.append({field: value})
                    seen.add((field, value))

            for alias in aliases:
                add(alias["field"], alias["value"])
            for page in pages:
                try:
                    blocks = json.loads(page["blocks_json"] or "[]")
                except ValueError:
                    blocks = []
                lines = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict)) if isinstance(blocks, list) else ""
                for source in (lines, page["text"]):
                    for field, value in mask_identities(source):
                        add(field, value)
        return masker.create_session(
            identities=identities, staff_names=[n["name"] for n in self.list_nurses()],
            admission_date=(case or {}).get("admission_date") or fallback_base_date,
        )

    def delete_case(self, case_id: int) -> None:
        with self._lock:
            doc_rows = self.conn.execute("SELECT id, stored_path FROM document WHERE case_id = ?", (case_id,)).fetchall()
            doc_ids = [r["id"] for r in doc_rows]
            self.conn.execute("DELETE FROM finding WHERE case_id = ?", (case_id,))
            # 历史反馈记录与归档 Markdown 属于长期质控资产，不随病例物理删除
            self.conn.execute("UPDATE feedback SET case_id = NULL WHERE case_id = ?", (case_id,))
            self.conn.execute("DELETE FROM audit_run WHERE case_id = ?", (case_id,))
            self.conn.execute("DELETE FROM llm_call WHERE case_id = ?", (case_id,))
            for did in doc_ids:
                self.conn.execute("DELETE FROM document_page WHERE document_id = ?", (did,))
            self.conn.execute("DELETE FROM document WHERE case_id = ?", (case_id,))
            self.conn.execute("DELETE FROM case_mask_alias WHERE case_id = ?", (case_id,))
            self.conn.execute("DELETE FROM case_group WHERE id = ?", (case_id,))
            self.conn.commit()
        # 同步清理本机文件：原始 PDF、页面预览缓存；历史反馈记录与反馈 Markdown 归档保留
        for row in doc_rows:
            self._remove_document_files(int(row["id"]), str(row["stored_path"] or ""))
        # 旧版本移出的 PDF 可能仍由其他病例引用，不递归删除整个原病例目录。
        try:
            (self.paths.originals_dir / str(case_id)).rmdir()
        except OSError:
            pass

    def _remove_document_files(self, document_id: int, stored_path: str) -> None:
        if stored_path and not self._one("SELECT id FROM document WHERE stored_path = ?", (stored_path,)):
            try:
                p = Path(stored_path)
                if not p.is_absolute():
                    p = self.paths.data_dir / p
                if p.is_file() and p.resolve().is_relative_to(self.paths.data_dir.resolve()):
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            for path in self.paths.pages_dir.glob(f"doc_{document_id}_p*.jpg"):
                path.unlink(missing_ok=True)
        except OSError:
            pass

    # ---- 文书
    def add_document(self, case_id: int, *, title: str, doc_type: str | None, original_name: str, stored_path: str, page_count: int, parse_note: str, pages: list[dict[str, Any]], file_hash: str = "") -> int:
        now = now_iso()
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO document (case_id, title, doc_type, original_name, stored_path, page_count, parse_note, file_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (case_id, title, doc_type, original_name, stored_path, page_count, parse_note, file_hash or "", now),
            )
            doc_id = int(cur.lastrowid)
            for page in pages:
                self.conn.execute(
                    "INSERT INTO document_page (document_id, page_index, text, blocks_json, pipeline, text_layer_status, reason) VALUES (?,?,?,?,?,?,?)",
                    (
                        doc_id,
                        int(page["page_index"]),
                        page.get("text") or "",
                        json.dumps(page.get("blocks") or [], ensure_ascii=False),
                        page.get("pipeline") or "",
                        page.get("text_layer_status") or "",
                        page.get("reason") or "",
                    ),
                )
            self.conn.execute("UPDATE case_group SET updated_at = ? WHERE id = ?", (now, case_id))
            self.conn.commit()
        return doc_id

    def list_documents(self, case_id: int) -> list[dict[str, Any]]:
        return self._rows("SELECT id, case_id, title, doc_type, original_name, page_count, parse_note, created_at FROM document WHERE case_id = ? AND superseded_by IS NULL ORDER BY id", (case_id,))

    def list_superseded_documents(self, case_id: int) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT id, case_id, title, doc_type, original_name, page_count, created_at, superseded_by, superseded_at "
            "FROM document WHERE case_id = ? AND superseded_by IS NOT NULL ORDER BY superseded_at DESC, id DESC", (case_id,),
        )

    def supersede_document(self, new_id: int, old_id: int) -> dict[str, Any]:
        """用更正后重新导出的新版文书替换旧版。

        旧版原件保留备查；已确认/已忽略的人工结论转到新版文书，供重审时对照是否已整改；
        旧版的待确认问题是机器对旧内容的判断，直接清理，由新版重新审核得出。
        """
        with self._lock:
            new, old = self.get_document(new_id), self.get_document(old_id)
            if new is None or old is None:
                raise KeyError("文书不存在")
            if int(new["id"]) == int(old["id"]):
                raise ValueError("不能用文书替换它自己")
            if int(new["case_id"]) != int(old["case_id"]):
                raise ValueError("只能替换同一病例内的文书")
            if new.get("superseded_by") or old.get("superseded_by"):
                raise ValueError("所选文书已经是旧版，请刷新页面后重试")
            case_id, now = int(new["case_id"]), now_iso()
            kept = removed = 0
            with self.conn:
                for row in self._rows("SELECT * FROM finding WHERE case_id = ?", (case_id,)):
                    try:
                        related = [dict(d) for d in json.loads(row.get("related_docs_json") or "[]") if isinstance(d, dict)]
                    except (TypeError, ValueError):
                        related = []
                    direct = row["document_id"] is not None and int(row["document_id"]) == int(old_id)
                    linked = any(str(d.get("document_id")) == str(old_id) for d in related)
                    if not direct and not linked:
                        continue
                    if str(row.get("status") or "pending") == "pending":
                        self.conn.execute("DELETE FROM finding WHERE id = ?", (row["id"],))
                        removed += 1
                        continue
                    for d in related:
                        if str(d.get("document_id")) == str(old_id):
                            d["document_id"], d["title"] = int(new_id), new["title"]
                    page = row.get("page_index")
                    variants = self._variants(row)
                    for v in variants:
                        if str(v.get("document_id")) == str(old_id):
                            v["document_id"] = int(new_id)
                    self.conn.execute("UPDATE finding SET variants_json = ? WHERE id = ?", (json.dumps(variants, ensure_ascii=False), row["id"]))
                    if direct and page:
                        page = min(int(page), max(1, int(new.get("page_count") or 1)))
                    self.conn.execute(
                        "UPDATE finding SET document_id = ?, document_title = ?, page_index = ?, related_docs_json = ? WHERE id = ?",
                        (
                            int(new_id) if direct else row["document_id"], new["title"] if direct else row["document_title"],
                            page, json.dumps(related, ensure_ascii=False), row["id"],
                        ),
                    )
                    kept += 1
                # 旧版若曾替换过更早的版本，一并归到最新版名下
                self.conn.execute("UPDATE document SET superseded_by = ? WHERE superseded_by = ?", (int(new_id), int(old_id)))
                self.conn.execute("UPDATE document SET superseded_by = ?, superseded_at = ? WHERE id = ?", (int(new_id), now, int(old_id)))
                self.conn.execute("UPDATE case_group SET updated_at = ? WHERE id = ?", (now, case_id))
            return {"document": self.get_document(new_id), "kept_findings": kept, "removed_findings": removed}

    def get_document(self, document_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM document WHERE id = ?", (document_id,))

    def _backfill_document_hashes(self, case_id: int | None = None) -> None:
        """旧库文书 file_hash 为空时按原始文件补算哈希，供查重使用。"""
        sql = "SELECT id, stored_path FROM document WHERE (file_hash IS NULL OR file_hash = '')"
        params: tuple[Any, ...] = ()
        if case_id is not None:
            sql += " AND case_id = ?"
            params = (case_id,)
        sql += " ORDER BY id"
        for doc in self._rows(sql, params):
            p = Path(str(doc.get("stored_path") or ""))
            if not p.is_absolute():
                p = self.paths.data_dir / p
            try:
                if not p.is_file():
                    continue
                digest = hashlib.sha256(p.read_bytes()).hexdigest()
            except OSError:
                continue
            self._exec("UPDATE document SET file_hash = ? WHERE id = ?", (digest, int(doc["id"])))

    @staticmethod
    def _duplicate_select_sql(where: str) -> str:
        return (
            "SELECT d.id, d.case_id, d.title, d.original_name, d.file_hash, c.case_code "
            "FROM document d LEFT JOIN case_group c ON c.id = d.case_id "
            f"WHERE {where} ORDER BY d.id LIMIT 1"
        )

    def find_duplicate_document(self, case_id: int, file_hash: str) -> dict[str, Any] | None:
        """按内容哈希查找同一病例中是否已存在相同 PDF；无哈希的旧文书按需回填哈希后再比对。"""
        if not file_hash:
            return None
        sql = self._duplicate_select_sql("d.case_id = ? AND d.file_hash = ?")
        row = self._one(sql, (case_id, file_hash))
        if row:
            return row
        self._backfill_document_hashes(case_id)
        return self._one(sql, (case_id, file_hash))

    def find_document_by_hash(self, file_hash: str) -> dict[str, Any] | None:
        """全库按内容哈希查重（含病例编号），用于避免未识别身份 PDF 反复新建空白病例。"""
        if not file_hash:
            return None
        sql = self._duplicate_select_sql("d.file_hash = ?")
        row = self._one(sql, (file_hash,))
        if row:
            return row
        self._backfill_document_hashes(None)
        return self._one(sql, (file_hash,))

    @staticmethod
    def validate_document_update(data: dict[str, Any]) -> dict[str, Any]:
        """校验并整理文书可修改字段；只校验不写库，供接口层在移动文书前先校验，避免半提交。"""
        allowed: dict[str, Any] = {}
        if "doc_type" in data:
            raw_type = str(data.get("doc_type") or "").strip().upper() or None
            if raw_type is not None and raw_type not in DOC_TYPE_CODES:
                raise ValueError(f"文书类别代码无效：{raw_type}")
            allowed["doc_type"] = raw_type
        if "title" in data:
            allowed["title"] = str(data.get("title") or "").strip() or "未命名文书"
        return allowed

    def update_document(self, document_id: int, data: dict[str, Any]) -> None:
        allowed = self.validate_document_update(data)
        if not allowed:
            return
        with self._lock:
            doc = self._one("SELECT id, case_id, title FROM document WHERE id = ?", (document_id,))
            sets = ", ".join(f"{k} = ?" for k in allowed)
            self.conn.execute(f"UPDATE document SET {sets} WHERE id = ?", tuple(allowed.values()) + (document_id,))
            if doc is not None:
                self.conn.execute("UPDATE case_group SET updated_at = ? WHERE id = ?", (now_iso(), int(doc["case_id"])))
            if doc is not None and "title" in allowed:
                new_title = str(allowed["title"])
                # 问题/关联位置中的旧文书名同步更新，避免整改位置与打印页眉继续使用旧名
                self.conn.execute("UPDATE finding SET document_title = ? WHERE document_id = ?", (new_title, document_id))
                rows = self.conn.execute(
                    "SELECT id, related_docs_json FROM finding WHERE case_id = ?", (int(doc["case_id"]),)
                ).fetchall()
                for row in rows:
                    try:
                        related = json.loads(row["related_docs_json"] or "[]")
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(related, list):
                        continue
                    changed = False
                    for item in related:
                        if isinstance(item, dict) and str(item.get("document_id")) == str(document_id) and item.get("title") != new_title:
                            item["title"] = new_title
                            changed = True
                    if changed:
                        self.conn.execute(
                            "UPDATE finding SET related_docs_json = ? WHERE id = ?",
                            (json.dumps(related, ensure_ascii=False), int(row["id"])),
                        )
            self.conn.commit()

    def move_document(self, document_id: int, target_case_id: int) -> dict[str, Any]:
        """把识别归属错误的文书移动到另一个病例，并同步迁移其直接问题、清理旧病例中依赖它的跨文书结论。"""
        with self._lock:
            doc = self.get_document(document_id)
            if doc is None:
                raise KeyError("文书不存在")
            if not self._one("SELECT id FROM case_group WHERE id = ?", (target_case_id,)):
                raise ValueError("目标病例不存在")
            old_case_id = int(doc["case_id"])
            target_id = int(target_case_id)
            if old_case_id == target_id:
                return doc
            stored = doc["stored_path"]
            source = (self.paths.data_dir / stored).resolve()
            target_dir = self.paths.originals_dir / str(target_id)
            copied = None
            try:
                # 先复制，再提交归属，最后清旧副本。数据库失败时原件仍在。
                if source.is_file() and source.is_relative_to(self.paths.originals_dir.resolve()) and source.parent != target_dir.resolve():
                    import shutil

                    target_dir.mkdir(parents=True, exist_ok=True)
                    copied = target_dir / f"{uuid.uuid4().hex}.pdf"
                    shutil.copy2(source, copied)
                    stored = copied.relative_to(self.paths.data_dir).as_posix()
                with self.conn:
                    self.conn.execute("UPDATE document SET case_id = ?, stored_path = ? WHERE id = ?", (target_id, stored, document_id))
                    self.conn.execute("UPDATE finding SET case_id = ? WHERE document_id = ?", (target_id, document_id))
                    for row in self.list_findings(old_case_id):
                        if row["document_id"] is None and any(isinstance(d, dict) and str(d.get("document_id")) == str(document_id) for d in row["related_docs"]):
                            self.conn.execute("DELETE FROM finding WHERE id = ?", (row["id"],))
                    self.conn.execute("UPDATE case_group SET updated_at = ? WHERE id IN (?, ?)", (now_iso(), old_case_id, target_id))
            except Exception:
                if copied:
                    copied.unlink(missing_ok=True)
                raise
            if copied and not self._one("SELECT id FROM document WHERE stored_path = ?", (doc["stored_path"],)):
                try:
                    source.unlink(missing_ok=True)
                except OSError:
                    pass  # 目标文件和数据库已提交
            return self.get_document(document_id) or {}

    def restore_missing_pdf(self, document_id: int, uploaded: Path) -> bool:
        """旧版移动后原件已丢失时，只用完全同内容的重复上传补回原件，保留原 ID。"""
        with self._lock:
            doc = self.get_document(document_id)
            if not doc or (self.paths.data_dir / doc["stored_path"]).is_file():
                return False
            if hashlib.sha256(uploaded.read_bytes()).hexdigest() != doc["file_hash"]:
                return False
            folder = self.paths.originals_dir / str(doc["case_id"])
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{uuid.uuid4().hex}.pdf"
            uploaded.replace(target)
            self._exec("UPDATE document SET stored_path = ? WHERE id = ?", (target.relative_to(self.paths.data_dir).as_posix(), document_id))
            return True

    def delete_document(self, document_id: int) -> None:
        with self._lock:
            # 删除当前版本时，其名下的历史旧版随之删除，不留下无法从界面访问的文书
            for older in self._rows("SELECT id FROM document WHERE superseded_by = ?", (document_id,)):
                self.delete_document(int(older["id"]))
            doc = self.conn.execute("SELECT id, case_id, stored_path, title FROM document WHERE id = ?", (document_id,)).fetchone()
            self.conn.execute("DELETE FROM document_page WHERE document_id = ?", (document_id,))
            self.conn.execute("DELETE FROM document WHERE id = ?", (document_id,))
            if doc is not None:
                case_id = int(doc["case_id"])
                # 仅删除“本问题直接归属该文书”或“跨文书结论依赖该文书”的问题，避免误删无关跨文书结论
                rows = self.conn.execute("SELECT id, document_id, document_title, related_docs_json, status FROM finding WHERE case_id = ?", (case_id,)).fetchall()
                remaining_docs = self.conn.execute("SELECT id, title FROM document WHERE case_id = ? AND superseded_by IS NULL", (case_id,)).fetchall()
                remaining_titles = {_norm_finding_text(row["title"]) for row in remaining_docs}
                deleted_title = _norm_finding_text(doc["title"])
                for row in rows:
                    related_ids: set[int] = set()
                    try:
                        for item in json.loads(row["related_docs_json"] or "[]"):
                            if isinstance(item, dict) and item.get("document_id") is not None:
                                related_ids.add(int(item["document_id"]))
                    except (ValueError, TypeError):
                        related_ids = set()
                    if row["document_id"] is not None and int(row["document_id"]) == int(document_id):
                        self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
                    elif related_ids and int(document_id) in related_ids:
                        self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
                    elif str(row["status"] or "pending") == "pending" and row["document_id"] is None and not related_ids:
                        # 未绑定文书编号的遗留待办：若删除后再无任何文书，或该文书标题已不存在，则清理无法定位的待办
                        row_title = _norm_finding_text(row["document_title"])
                        if not remaining_docs or (row_title and row_title == deleted_title and deleted_title not in remaining_titles):
                            self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
            if doc is not None:
                self.conn.execute("UPDATE case_group SET updated_at = ? WHERE id = ?", (now_iso(), int(doc["case_id"])))
            self.conn.commit()
            stored_path = str(doc["stored_path"] or "") if doc is not None else ""
        self._remove_document_files(document_id, stored_path)

    def list_pages(self, document_id: int, *, include_blocks: bool = False) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM document_page WHERE document_id = ? ORDER BY page_index", (document_id,))
        out = []
        for row in rows:
            item = {k: row[k] for k in ("id", "document_id", "page_index", "pipeline", "text_layer_status", "reason")}
            item["has_text"] = bool((row.get("text") or "").strip())
            if include_blocks:
                try:
                    item["blocks"] = json.loads(row.get("blocks_json") or "[]")
                except ValueError:
                    item["blocks"] = []
                item["text"] = row.get("text") or ""
            out.append(item)
        return out

    def document_page_texts(self, document_id: int) -> list[tuple[int, str]]:
        rows = self._rows("SELECT page_index, text FROM document_page WHERE document_id = ? ORDER BY page_index", (document_id,))
        return [(int(r["page_index"]), r.get("text") or "") for r in rows]

    def document_pages_full(self, document_id: int) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT page_index, text, blocks_json, pipeline, text_layer_status, reason FROM document_page WHERE document_id = ? ORDER BY page_index",
            (document_id,),
        )

    def update_document_pages_and_note(
        self, document_id: int, pages: list[tuple[int, str]], parse_note: str, *, blocks: dict[int, list[dict[str, Any]]] | None = None,
    ) -> None:
        with self._lock:
            for page_index, items in (blocks or {}).items():
                self.conn.execute(
                    "UPDATE document_page SET blocks_json = ? WHERE document_id = ? AND page_index = ?",
                    (json.dumps(items, ensure_ascii=False), document_id, int(page_index)),
                )
            for page_index, text in pages:
                self.conn.execute(
                    "UPDATE document_page SET text = ? WHERE document_id = ? AND page_index = ?",
                    (text, document_id, int(page_index)),
                )
            self.conn.execute("UPDATE document SET parse_note = ? WHERE id = ?", (parse_note, document_id))
            self.conn.commit()

    def get_page(self, document_id: int, page_index: int) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM document_page WHERE document_id = ? AND page_index = ?", (document_id, page_index))
        if row:
            try:
                row["blocks"] = json.loads(row.get("blocks_json") or "[]")
            except ValueError:
                row["blocks"] = []
        return row

    # ---- 审核与问题
    def create_audit_run(
        self, case_id: int, document_id: int | None = None, *, input_stamp: str | None = None,
        rule_versions: list[dict[str, Any]] | None = None,
    ) -> int:
        # 自定义条目可连同历史文件删除、复用 ID。按实际注入的规则原文去重留档，不保存病例提示词。
        with self._lock, self.conn:
            manifest = []
            for rule in rule_versions or []:
                entry = dict(rule)
                content = entry.pop("content")
                self.conn.execute("INSERT OR IGNORE INTO audit_rule_snapshot(content) VALUES (?)", (content,))
                entry["snapshot_id"] = self.conn.execute("SELECT id FROM audit_rule_snapshot WHERE content = ?", (content,)).fetchone()[0]
                manifest.append(entry)
            cur = self.conn.execute(
                "INSERT INTO audit_run (case_id, document_id, status, created_at, input_stamp, rule_versions_json) "
                "VALUES (?, ?, 'running', ?, ?, ?)",
                (case_id, document_id, now_iso(), input_stamp, json.dumps(manifest, ensure_ascii=False)),
            )
            return int(cur.lastrowid)

    def get_rule_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        return self._one("SELECT content FROM audit_rule_snapshot WHERE id = ?", (snapshot_id,))

    def finish_audit_run(self, run_id: int, *, status: str, model: str = "", prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0, skills: list[str] | None = None, kb_ids: list[str] | None = None, findings_count: int = 0, pages_total: int = 0, pages_included: int = 0, error: str = "") -> None:
        self._exec(
            "UPDATE audit_run SET status = ?, model = ?, prompt_tokens = ?, completion_tokens = ?, total_tokens = ?, skills_json = ?, kb_ids_json = ?, findings_count = ?, pages_total = ?, pages_included = ?, error_message = ?, finished_at = ? WHERE id = ?",
            (status, model, prompt_tokens, completion_tokens, total_tokens, json.dumps(skills or [], ensure_ascii=False), json.dumps(kb_ids or [], ensure_ascii=False), findings_count, pages_total, pages_included, error or None, now_iso(), run_id),
        )

    def last_audit_run(self, case_id: int) -> dict[str, Any] | None:
        row = self._one(
            "SELECT ar.*, d.title AS document_title FROM audit_run ar LEFT JOIN document d ON d.id = ar.document_id "
            "WHERE ar.case_id = ? ORDER BY ar.id DESC LIMIT 1",
            (case_id,),
        )
        if row:
            for key in ("skills_json", "kb_ids_json", "rule_versions_json"):
                try:
                    row[key] = json.loads(row.get(key) or "[]")
                except ValueError:
                    row[key] = []
        return row

    def replace_findings(self, case_id: int, run_id: int, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """整表替换问题（仅用于显式重置/测试）；智能审核重跑请用 merge_findings。"""
        now = now_iso()
        with self._lock:
            self.conn.execute("DELETE FROM finding WHERE case_id = ?", (case_id,))
            for f in findings:
                self.conn.execute(
                    "INSERT INTO finding (case_id, run_id, severity, category, title, document_id, document_title, page_index, evidence, reason, suggestion, rule_ref, evidence_verified, related_docs_json, status, created_at, status_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        case_id,
                        run_id,
                        f.get("severity") or "低",
                        f.get("category") or "其他",
                        f.get("title") or "",
                        f.get("document_id"),
                        f.get("document_title") or "",
                        f.get("page") or f.get("page_index"),
                        f.get("evidence") or "",
                        f.get("reason") or "",
                        f.get("suggestion") or "",
                        f.get("rule_ref") or "",
                        1 if f.get("evidence_verified") else 0,
                        json.dumps(f.get("related_docs") or [], ensure_ascii=False),
                        "pending",
                        now,
                        now,
                    ),
                )
            self.conn.commit()
        return self.list_findings(case_id)

    @staticmethod
    def _finding_doc_key(finding: dict[str, Any]) -> tuple[str, str]:
        doc_id = finding.get("document_id")
        if doc_id not in (None, ""):
            return ("id", str(doc_id))
        # 跨文书问题按关联文书 ID 集合区分，避免涉及不同文书的两个跨文书问题被当作同一文书而误合并
        related = finding.get("related_docs")
        if related is None:
            related = finding.get("related_docs_json")
        if isinstance(related, str):
            try:
                related = json.loads(related)
            except ValueError:
                related = []
        if isinstance(related, list):
            ids = sorted({
                f"{d['document_id']}:{d.get('page') or '?'}" for d in related
                if isinstance(d, dict) and d.get("document_id") is not None
            })
            if ids:
                return ("cross", ",".join(ids))
        return ("cross", "")

    @staticmethod
    def _numeric_anchors(text: Any) -> set[str]:
        return set(re.findall(r"\d+(?:[:：.]\d+)*", str(text or "")))

    @staticmethod
    def _event_anchors(text: Any) -> tuple[set[str], set[str]]:
        """提取证据中的时间点(HH:MM)与日期锚点，用于区分同名但不同时间的新旧事件。"""
        raw = str(text or "")
        times = {re.sub(r"：", ":", m) for m in re.findall(r"\d{1,2}[:：]\d{2}", raw)}
        dates = set(re.findall(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", raw))
        return times, dates

    @staticmethod
    def _finding_page(finding: dict[str, Any]) -> int | None:
        raw = finding.get("page_index") or finding.get("page")
        try:
            return int(raw) if raw else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _findings_identical(cls, existing: dict[str, Any], incoming: dict[str, Any]) -> bool:
        """两条问题是否“逐项完全相同”（跨次审核可确定继承人工结论的唯一代码路径）。

        文书（或跨文书关联）、页码、类别、标题、证据、原因必须全部一致，仅允许无损的格式归一
        （见 finding_text_key）。不做任何相似度、覆盖率、删词或同义词判断：只要有一项不同，就视为
        不同问题，宁可多出一条待确认，也不让人工结论误吞另一个真实缺陷。
        """
        if cls._finding_doc_key(existing) != cls._finding_doc_key(incoming):
            return False
        if str(existing.get("category") or "") != str(incoming.get("category") or ""):
            return False
        old_page, new_page = cls._finding_page(existing), cls._finding_page(incoming)
        if old_page and new_page and old_page != new_page:
            return False
        title = finding_text_key(existing.get("title"))
        if not title or title != finding_text_key(incoming.get("title")):
            return False
        old_ev = finding_text_key(_strip_match_evidence_prefix(existing.get("evidence")))
        new_ev = finding_text_key(_strip_match_evidence_prefix(incoming.get("evidence")))
        if old_ev != new_ev:
            return False
        return finding_text_key(existing.get("reason")) == finding_text_key(incoming.get("reason"))

    @classmethod
    def _claim_conflicts(cls, existing: dict[str, Any], incoming: dict[str, Any]) -> bool:
        """模型声明“本条就是历史问题 F-x”时的硬冲突否决（只能否决，绝不能凭它新增匹配）。

        仅检查不依赖语义猜测的客观事实：文书/页码/类别不同，或证据里的时间、日期、数值互不相交，
        或频次类问题的时段不一致。否决的后果只是多出一条待确认问题，不会造成漏报。
        """
        if cls._finding_doc_key(existing) != cls._finding_doc_key(incoming):
            return True
        if str(existing.get("category") or "") != str(incoming.get("category") or ""):
            return True
        old_page, new_page = cls._finding_page(existing), cls._finding_page(incoming)
        if old_page and new_page and old_page != new_page:
            return True
        old_ev = _strip_match_evidence_prefix(existing.get("evidence"))
        new_ev = _strip_match_evidence_prefix(incoming.get("evidence"))
        old_times, old_dates = cls._event_anchors(old_ev)
        new_times, new_dates = cls._event_anchors(new_ev)
        if old_times and new_times and not (old_times & new_times):
            return True
        if old_dates and new_dates and not (old_dates & new_dates):
            return True
        old_nums, new_nums = cls._numeric_anchors(old_ev), cls._numeric_anchors(new_ev)
        # 更宽的引文必须包含更窄引文的全部数值；互不包含（哪怕共享日期/时间）就是不同事件或不同取值
        if old_nums and new_nums and not (old_nums <= new_nums or new_nums <= old_nums):
            return True
        if any(is_frequency_finding(f.get("title"), f.get("reason")) for f in (existing, incoming)):
            # 频次问题的日期/时段常只写在原因里，时段不完全一致就是另一条问题
            old_rt, old_rd = cls._event_anchors(existing.get("reason"))
            new_rt, new_rd = cls._event_anchors(incoming.get("reason"))
            if old_rt != new_rt or old_rd != new_rd:
                return True
        return False

    def merge_findings(
        self,
        case_id: int,
        run_id: int,
        findings: list[dict[str, Any]],
        *,
        scope_document_id: int | None = None,
        expected_content_stamp: str | None = None,
        retract_predicate: Any = None,
        claimable_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """本次审核与已有问题对账合并。**保守原则：信息不足时绝不自动合并，也绝不自动继承人工结论。**

        自动继承/抑制旧问题只有唯一路径：
        - 严格相同：文书、页码、类别、标题、证据、原因逐项一致（仅无损格式归一，见 _findings_identical）。
        模型在 matched_finding_id 中声明的关联，**仅作为非破坏性的候选重复提示（candidate_finding_id）保存**，
        绝不直接触发自动抑制（dismissed）或覆盖人工结论（accepted）；即使模型认领错了编号，新问题仍以 pending 保留由人工核对。

        - 命中已忽略(dismissed)的旧问题（仅严格相同）：抑制本次输出，不改旧记录状态；
        - 命中已确认(accepted)的旧问题（仅严格相同）：更新内容并保留人工状态；
        - 命中 pending 的旧问题（仅严格相同）：原位更新；
        - 未命中的机器 pending 旧问题按本次审核范围清理（全量审核=全病例；聚焦审核=该文书）；
        - 已确认/已忽略的人工结论始终保留。
        传入 expected_content_stamp 时在同一把锁内先核对病例/文书内容未变化，
        并在写入前原子清理本次范围内已撤回的 pending 问题，避免审核中输入变化写错病例。
        """
        now = now_iso()
        added = 0
        matched = 0
        suppressed = 0
        removed = 0
        purged_retracted = 0
        with self._lock:
            if expected_content_stamp is not None:
                try:
                    current_stamp = self.audit_content_stamp(case_id)
                except KeyError as exc:
                    raise AuditInputChangedError("审核期间病例已不存在或已被删除，本次审核结果未写回，请重新审核") from exc
                if current_stamp != expected_content_stamp:
                    raise AuditInputChangedError("审核期间病例或文书已发生变化（移入、移出、删除或修改文书），本次审核结果未写回，请重新审核")
            existing = self._rows("SELECT * FROM finding WHERE case_id = ? ORDER BY id", (case_id,))
            variants = {int(r["id"]): self._variants(r) for r in existing}
            if callable(retract_predicate):
                kept_rows: list[dict[str, Any]] = []
                for row in existing:
                    if str(row.get("status") or "pending") != "pending":
                        kept_rows.append(row)
                        continue
                    if scope_document_id is not None and row.get("document_id") != scope_document_id:
                        kept_rows.append(row)
                        continue
                    if retract_predicate(self._decode_finding(dict(row))):
                        self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
                        purged_retracted += 1
                        continue
                    kept_rows.append(row)
                existing = kept_rows
            human_statuses = ("accepted", "dismissed")
            by_id = {int(r["id"]): r for r in existing}

            def in_scope(row: dict[str, Any]) -> bool:
                return scope_document_id is None or row.get("document_id") == scope_document_id

            # 人工结论优先参与严格匹配，其次按 id 顺序
            candidates = sorted(
                (r for r in existing if in_scope(r)),
                key=lambda r: (0 if str(r.get("status") or "pending") in human_statuses else 1, int(r["id"])),
            )
            used: set[int] = set()
            assigned: dict[int, dict[str, Any]] = {}
            candidate_links: dict[int, int] = {}
            # 第一轮：只有逐项完全相同才能自动继承/抑制旧问题
            for idx, f in enumerate(findings):
                for row in candidates:
                    if int(row["id"]) in used:
                        continue
                    if self._findings_identical(row, f) or any(
                        self._findings_identical({**row, **v}, f) for v in variants.get(int(row["id"]), [])
                    ):
                        used.add(int(row["id"]))
                        assigned[idx] = row
                        break
            # 第二轮：模型声明的 matched_finding_id 仅记录为候选关联提示，不触发自动抑制或状态继承
            for idx, f in enumerate(findings):
                if idx in assigned:
                    continue
                claim = coerce_finding_id(f.get("matched_finding_id"))
                if claim is None or claim in used:
                    continue
                row = by_id.get(claim)
                if row is None or not in_scope(row):
                    continue
                if str(row.get("status") or "pending") not in human_statuses:
                    continue
                if claimable_ids is not None and claim not in claimable_ids:
                    continue
                if self._claim_conflicts(row, f):
                    continue
                candidate_links[idx] = claim
            # 第三轮：程序按“同文书 + 位置/数值不冲突 + 标题原因相近”提示疑似已处理过的问题，同样只作提示
            similar_links: dict[int, int] = {}
            human_rows = [r for r in candidates if str(r.get("status") or "pending") in human_statuses and int(r["id"]) not in used]
            for idx, f in enumerate(findings):
                if idx in assigned:
                    continue
                scored = [(self._similarity(r, f), int(r["id"])) for r in human_rows]
                best = max(scored, default=(0.0, 0))
                if best[0] > 0:
                    similar_links[idx] = best[1]
            for idx, f in enumerate(findings):
                severity = f.get("severity") or "低"
                category = f.get("category") or "其他"
                title = f.get("title") or ""
                doc_id = f.get("document_id")
                doc_title = f.get("document_title") or ("跨文书" if not doc_id else "")
                page = f.get("page") if f.get("page") is not None else f.get("page_index")
                evidence = f.get("evidence") or ""
                reason = f.get("reason") or ""
                suggestion = f.get("suggestion") or ""
                rule_ref = f.get("rule_ref") or ""
                verified = 1 if f.get("evidence_verified") else 0
                related_json = json.dumps(f.get("related_docs") or [], ensure_ascii=False)
                candidate_id = candidate_links.get(idx)
                similar_id = similar_links.get(idx)
                best_row = assigned.get(idx)
                if best_row is not None:
                    if best_row.get("status") == "dismissed":
                        # 人工已忽略的完全相同问题：抑制本次输出，不修改旧记录状态
                        suppressed += 1
                        continue
                    matched += 1
                    if not self._findings_identical(best_row, f):
                        # 命中的是护士长沿用过的另一种写法：保留原结论的正文，只记录本次仍然存在
                        self.conn.execute("UPDATE finding SET run_id = ? WHERE id = ?", (run_id, int(best_row["id"])))
                        continue
                    self.conn.execute(
                        "UPDATE finding SET run_id = ?, severity = ?, category = ?, title = ?, document_id = ?, document_title = ?, page_index = ?, evidence = ?, reason = ?, suggestion = ?, rule_ref = ?, evidence_verified = ?, related_docs_json = ?, candidate_finding_id = NULL WHERE id = ?",
                        (run_id, severity, category, title, doc_id, doc_title, page, evidence, reason, suggestion, rule_ref, verified, related_json, int(best_row["id"])),
                    )
                else:
                    added += 1
                    self.conn.execute(
                        "INSERT INTO finding (case_id, run_id, severity, category, title, document_id, document_title, page_index, evidence, reason, suggestion, rule_ref, evidence_verified, related_docs_json, candidate_finding_id, similar_finding_id, status, created_at, status_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (case_id, run_id, severity, category, title, doc_id, doc_title, page, evidence, reason, suggestion, rule_ref, verified, related_json, candidate_id, similar_id, "pending", now, now),
                    )
            # 对账清理：本次未再命中的机器 pending 旧问题（人工 accepted/dismissed 永远保留）
            for row in existing:
                if int(row["id"]) in used:
                    continue
                if str(row.get("status") or "pending") in ("accepted", "dismissed"):
                    continue
                if scope_document_id is not None:
                    # 聚焦审核只清理该文书范围内的问题，不碰其他文书与跨文书结论
                    row_doc = row.get("document_id")
                    if row_doc is None or int(row_doc) != int(scope_document_id):
                        continue
                self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
                removed += 1
            self.conn.commit()
            total = len(existing) - removed + added
        return {
            "findings": self.list_findings(case_id),
            "added": added,
            "matched": matched,
            "suppressed": suppressed,
            "removed": removed,
            # 未删除、未被本次命中的旧记录（含已抑制的 dismissed 旧记录）都仍保留在库中
            "retained": len(existing) - matched - removed,
            "total": total,
            "purged_retracted": purged_retracted,
        }

    @staticmethod
    def _variants(row: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            data = json.loads(row.get("variants_json") or "[]")
        except (TypeError, ValueError):
            return []
        return [v for v in data if isinstance(v, dict)] if isinstance(data, list) else []

    _TITLE_METRICS = (
        "血压", "血糖", "胎心", "体温", "脉搏", "心率", "呼吸", "疼痛", "宫缩", "胎动", "尿量", "出血", "大便", "体重", "血氧",
        "宫口", "先露", "胎膜", "签名", "床号", "孕周", "诊断",
    )

    @classmethod
    def _similarity(cls, existing: dict[str, Any], incoming: dict[str, Any]) -> float:
        """两条问题有多像“换了说法的同一问题”；0 表示不提示。

        只用于给护士长排出待比对的配对，绝不据此改变状态。文书不同、引用的时间/日期完全不同，
        或标题与原因都不相近时返回 0。
        """
        if cls._finding_doc_ids(existing) != cls._finding_doc_ids(incoming):
            return 0.0

        def grams(value: Any) -> set[str]:
            text = re.sub(r"[\d\W_]+", "", finding_text_key(value))
            return {text[i:i + 2] for i in range(len(text) - 1)} or ({text} if text else set())

        def dice(a: Any, b: Any) -> float:
            x, y = grams(a), grams(b)
            return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0

        # 两个标题各自点名了不同的观察项目（血压单位 / 血糖单位）时不是同一问题
        metrics = [{m for m in cls._TITLE_METRICS if m in str(f.get("title") or "")} for f in (existing, incoming)]
        if metrics[0] and metrics[1] and not metrics[0] & metrics[1]:
            return 0.0
        title = dice(existing.get("title"), incoming.get("title"))
        reason = dice(existing.get("reason"), incoming.get("reason"))
        old_ev, new_ev = (_strip_match_evidence_prefix(f.get("evidence")) for f in (existing, incoming))
        old_times, old_dates = cls._event_anchors(old_ev)
        new_times, new_dates = cls._event_anchors(new_ev)
        same_row = bool(old_times & new_times) and (not old_dates or not new_dates or bool(old_dates & new_dates))
        same_quote = bool(finding_text_key(old_ev)) and finding_text_key(old_ev) == finding_text_key(new_ev)
        anchored = same_row or same_quote
        conflict = bool(old_times and new_times and not old_times & new_times) or bool(old_dates and new_dates and not old_dates & new_dates)
        if anchored and (title >= 0.35 or (title >= 0.2 and reason >= 0.35)):
            return 1.0 + title + reason
        # 整列未填、全程用词等问题每次引用的行可能不同：标题必须高度相近
        if title >= (0.7 if conflict else 0.5):
            return title + reason / 2
        return 0.0

    @staticmethod
    def _finding_doc_ids(finding: dict[str, Any]) -> tuple[str, ...]:
        if finding.get("document_id") not in (None, ""):
            return (str(finding["document_id"]),)
        related = finding.get("related_docs")
        if related is None:
            try:
                related = json.loads(finding.get("related_docs_json") or "[]")
            except (TypeError, ValueError):
                related = []
        ids = sorted({str(d["document_id"]) for d in related or [] if isinstance(d, dict) and d.get("document_id") is not None})
        return ("cross", *ids)

    def adopt_prior_decisions(self, case_id: int, finding_ids: list[int]) -> dict[str, Any]:
        """护士长确认“这就是上次处理过的那条”：合并到原结论，并记住这次的写法，下次逐字相同时自动归入。"""
        adopted: list[dict[str, Any]] = []
        with self._lock, self.conn:
            for raw in dict.fromkeys(finding_ids):
                row = self._one("SELECT * FROM finding WHERE id = ? AND case_id = ?", (int(raw), int(case_id)))
                if row is None or str(row.get("status") or "pending") != "pending":
                    raise ValueError("所选问题已变化，请刷新页面后重试")
                prior = None
                for key in ("similar_finding_id", "candidate_finding_id"):
                    if row.get(key):
                        prior = self._one("SELECT * FROM finding WHERE id = ? AND case_id = ?", (int(row[key]), int(case_id)))
                    if prior is not None and str(prior.get("status") or "") in ("accepted", "dismissed"):
                        break
                    prior = None
                if prior is None:
                    raise ValueError("该问题没有可沿用的历史结论，请直接确认或忽略")
                variant = {k: row.get(k) for k in ("category", "title", "page_index", "evidence", "reason", "document_id", "related_docs_json")}
                variants = [*self._variants(prior), variant][-20:]
                self.conn.execute(
                    "UPDATE finding SET variants_json = ?, run_id = ? WHERE id = ?",
                    (json.dumps(variants, ensure_ascii=False), row.get("run_id"), int(prior["id"])),
                )
                self.conn.execute("DELETE FROM finding WHERE id = ?", (int(row["id"]),))
                adopted.append({"finding_id": int(row["id"]), "prior_id": int(prior["id"]), "status": prior["status"]})
        return {"adopted": adopted, "findings": self.list_findings(case_id)}

    # 保留旧问题时 run_id 可能早于最近一次审核。按原批次关联，不以当前启用版本补全历史缺口。
    _FINDING_SQL = """
        SELECT f.*, ar.rule_versions_json,
               (SELECT COUNT(*) FROM feedback fb WHERE fb.finding_id = f.id) AS feedback_count
        FROM finding f LEFT JOIN audit_run ar ON ar.id = f.run_id
    """

    @staticmethod
    def _resolve_rule_versions(ref: str, raw: str | None) -> list[dict[str, Any]]:
        if not ref or not raw:
            return []
        try:
            versions = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(versions, list):
            return []
        # 模型输出已由 _filter_rule_ref 规范化；仅接受精确 ID 或唯一的技能名，不猜测自由文本。
        result = []
        for part in ref.split("、"):
            token = part.strip()
            matches = [
                v for v in versions if isinstance(v, dict) and token
                and (v.get("id") == token or (v.get("kind") == "skill" and v.get("name") == token))
            ]
            if len(matches) != 1:
                continue
            rule = matches[0]
            if rule.get("kind") in ("skill", "kb") and rule.get("id") and re.fullmatch(r"[1-9]\d*", str(rule.get("version"))):
                if rule not in result:
                    result.append(rule)
        return result

    @staticmethod
    def _decode_finding(row: dict[str, Any]) -> dict[str, Any]:
        # 在读取边界统一旧值，详情、证据预览及整改导出都使用与工作台一致的严重度。
        if row.get("severity") == "严重":
            row["severity"] = "高"
        try:
            related = json.loads(row.get("related_docs_json") or "[]")
        except (ValueError, TypeError):
            related = []
        row["related_docs"] = related if isinstance(related, list) else []
        row.pop("variants_json", None)
        row["rule_versions"] = V8Store._resolve_rule_versions(row.get("rule_ref") or "", row.pop("rule_versions_json", None))
        assigned = row.get("assigned_nurse_id")
        row["assigned_nurse_id"] = int(assigned) if assigned is not None else None
        row["rectification_exported_at"] = str(row.get("rectification_exported_at") or "")
        return row

    def list_findings(self, case_id: int) -> list[dict[str, Any]]:
        order = "CASE severity WHEN '高' THEN 0 WHEN '严重' THEN 0 WHEN '中' THEN 1 WHEN '低' THEN 2 ELSE 3 END, f.id"
        return [self._decode_finding(row) for row in self._rows(self._FINDING_SQL + f" WHERE f.case_id = ? ORDER BY {order}", (case_id,))]

    def get_finding(self, finding_id: int) -> dict[str, Any] | None:
        row = self._one(self._FINDING_SQL + " WHERE f.id = ?", (finding_id,))
        return self._decode_finding(row) if row else None

    def update_finding_status(self, finding_id: int, status: str) -> None:
        if status not in ("pending", "accepted", "dismissed"):
            raise ValueError("无效的问题处理状态")
        with self._lock:
            row = self.conn.execute("SELECT status FROM finding WHERE id = ?", (finding_id,)).fetchone()
            if row is None or str(row["status"] or "pending") == status:
                # 状态未变化不刷新时间，重复提交同一状态不改变确认时间
                return
            self.conn.execute(
                "UPDATE finding SET status = ?, status_updated_at = ? WHERE id = ?",
                (status, now_iso(), finding_id),
            )
            self.conn.commit()

    def assign_findings_nurse(self, finding_ids: list[int], nurse_id: int | None) -> list[int]:
        """为指定问题持久化保存（或清除）人工指定的整改责任人护士 ID。"""
        ids: list[int] = []
        for raw in finding_ids or []:
            try:
                fid = int(raw)
            except (TypeError, ValueError):
                continue
            if fid > 0 and fid not in ids:
                ids.append(fid)
        if not ids:
            raise ValueError("请指定至少一条问题")
        target_id: int | None = None
        if nurse_id is not None and str(nurse_id).strip() != "":
            try:
                target_id = int(nurse_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("责任人护士参数不正确") from exc
            if target_id <= 0:
                raise ValueError("责任人护士参数不正确")
        with self._lock:
            if target_id is not None:
                nurse_row = self.conn.execute("SELECT id FROM nurse WHERE id = ?", (target_id,)).fetchone()
                if nurse_row is None:
                    raise KeyError("指定的护士不存在或已被移除")
            placeholders = ",".join("?" for _ in ids)
            existing = {
                int(row["id"])
                for row in self.conn.execute(f"SELECT id FROM finding WHERE id IN ({placeholders})", ids).fetchall()
            }
            if len(existing) != len(ids):
                raise ValueError("部分问题不存在或已被删除，请重新生成预览")
            self.conn.execute(
                f"UPDATE finding SET assigned_nurse_id = ? WHERE id IN ({placeholders})",
                [target_id, *ids],
            )
            self.conn.commit()
        return ids

    def mark_findings_exported(self, finding_ids: list[int], exported_at: str | None = None) -> int:
        """记录问题最近一次导出整改通知单的时间；空列表直接返回 0。"""
        ids: list[int] = []
        for raw in finding_ids or []:
            try:
                fid = int(raw)
            except (TypeError, ValueError):
                continue
            if fid > 0 and fid not in ids:
                ids.append(fid)
        if not ids:
            return 0
        ts = str(exported_at or "").strip() or now_iso()
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            cur = self.conn.execute(
                f"UPDATE finding SET rectification_exported_at = ? WHERE id IN ({placeholders})",
                [ts, *ids],
            )
            self.conn.commit()
            return int(cur.rowcount or 0)

    def set_cases_export_status(
        self,
        case_ids: list[int],
        *,
        exported: bool,
        statuses: list[str] | None = None,
        exported_at: str | None = None,
    ) -> dict[str, Any]:
        """批量手动标记或重置病例的整改导出状态。"""
        ids: list[int] = []
        for raw in case_ids or []:
            try:
                cid = int(raw)
            except (TypeError, ValueError):
                continue
            if cid > 0 and cid not in ids:
                ids.append(cid)
        if not ids:
            raise ValueError("请选择至少一个病例")
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            existing = {
                int(row["id"])
                for row in self.conn.execute(f"SELECT id FROM case_group WHERE id IN ({placeholders})", ids).fetchall()
            }
            if len(existing) != len(ids):
                raise KeyError("部分病例不存在或已被删除，请刷新页面后重试")
            if exported:
                valid = ("accepted", "pending", "dismissed")
                raw_statuses = ["accepted"] if statuses is None else statuses
                selected: list[str] = []
                for item in raw_statuses:
                    key = str(item or "").strip().lower()
                    if key in valid and key not in selected:
                        selected.append(key)
                if not selected:
                    raise ValueError("请至少选择一种问题范围")
                ts = str(exported_at or "").strip() or now_iso()
                st_ph = ",".join("?" for _ in selected)
                cur = self.conn.execute(
                    f"UPDATE finding SET rectification_exported_at = ? "
                    f"WHERE case_id IN ({placeholders}) AND status IN ({st_ph}) "
                    f"AND (rectification_exported_at IS NULL OR rectification_exported_at = '')",
                    [ts, *ids, *selected],
                )
                self.conn.commit()
                return {
                    "case_ids": ids,
                    "exported": True,
                    "updated_findings": int(cur.rowcount or 0),
                    "exported_at": ts,
                }
            if statuses is None:
                cur = self.conn.execute(
                    f"UPDATE finding SET rectification_exported_at = NULL "
                    f"WHERE case_id IN ({placeholders}) "
                    f"AND rectification_exported_at IS NOT NULL AND rectification_exported_at != ''",
                    ids,
                )
            else:
                valid = ("accepted", "pending", "dismissed")
                selected = []
                for item in statuses:
                    key = str(item or "").strip().lower()
                    if key in valid and key not in selected:
                        selected.append(key)
                if not selected:
                    raise ValueError("请至少选择一种问题范围")
                st_ph = ",".join("?" for _ in selected)
                cur = self.conn.execute(
                    f"UPDATE finding SET rectification_exported_at = NULL "
                    f"WHERE case_id IN ({placeholders}) AND status IN ({st_ph}) "
                    f"AND rectification_exported_at IS NOT NULL AND rectification_exported_at != ''",
                    [*ids, *selected],
                )
            self.conn.commit()
            return {
                "case_ids": ids,
                "exported": False,
                "updated_findings": int(cur.rowcount or 0),
                "exported_at": "",
            }

    def delete_finding(self, finding_id: int) -> None:
        self._exec("DELETE FROM finding WHERE id = ?", (finding_id,))

    # ---- 护士名单（整改文档签名 OCR 结果比对）
    @staticmethod
    def _norm_nurse_key(value: Any) -> str:
        return re.sub(r"\s+", "", str(value or ""))

    @classmethod
    def _clean_alias_list(cls, aliases: Any, *, exclude: list[str] | None = None) -> list[str]:
        if isinstance(aliases, str):
            aliases = [aliases]
        exclude_keys = {cls._norm_nurse_key(x) for x in (exclude or []) if cls._norm_nurse_key(x)}
        out: list[str] = []
        seen: set[str] = set()
        for raw in aliases or []:
            text = str(raw or "").strip()
            key = cls._norm_nurse_key(text)
            if not key or len(text) > 20 or key in exclude_keys or key in seen:
                continue
            seen.add(key)
            out.append(text)
        return out

    @classmethod
    def _decode_nurse(cls, row: dict[str, Any]) -> dict[str, Any]:
        try:
            aliases = json.loads(row.get("aliases_json") or "[]")
        except (ValueError, TypeError):
            aliases = []
        out = dict(row)
        out["id"] = int(out.get("id") or 0)
        out["name"] = str(out.get("name") or "")
        out["aliases"] = cls._clean_alias_list(aliases, exclude=[out["name"]])
        out.pop("aliases_json", None)
        try:
            sources = json.loads(out.pop("alias_sources_json", None) or "{}")
        except (TypeError, ValueError):
            sources = {}
        out["alias_sources"] = {a: sources[a] for a in out["aliases"] if isinstance(sources, dict) and a in sources}
        return out

    def list_nurses(self) -> list[dict[str, Any]]:
        return [self._decode_nurse(row) for row in self._rows("SELECT * FROM nurse ORDER BY id")]

    def get_nurse(self, nurse_id: int) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM nurse WHERE id = ?", (int(nurse_id),))
        return self._decode_nurse(row) if row else None

    def _strip_alias_from_others(self, alias_keys: set[str], keep_id: int | None) -> None:
        if not alias_keys:
            return
        for nurse in self.list_nurses():
            if keep_id is not None and nurse["id"] == int(keep_id):
                continue
            kept = [a for a in nurse["aliases"] if self._norm_nurse_key(a) not in alias_keys]
            if len(kept) != len(nurse["aliases"]):
                self.conn.execute(
                    "UPDATE nurse SET aliases_json = ?, alias_sources_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(kept, ensure_ascii=False), json.dumps({a: v for a, v in nurse["alias_sources"].items() if a in kept}, ensure_ascii=False), now_iso(), nurse["id"]),
                )

    @classmethod
    def _is_combined_roster_alias(cls, alias: str, nurses: list[dict[str, Any]]) -> bool:
        """判断别名是否由名单中两位不同护士姓名拼接而成（双人签名绝不能学成单人全局别名）。"""
        raw = str(alias or "").strip()
        key = cls._norm_nurse_key(raw)
        if not key:
            return False
        name_keys = {cls._norm_nurse_key(n.get("name")) for n in nurses if cls._norm_nurse_key(n.get("name"))}
        if key in name_keys:
            return False
        parts = [cls._norm_nurse_key(p) for p in re.split(r"[\s、,/／+＋&＆]+", raw) if cls._norm_nurse_key(p)]
        if len(parts) == 2 and parts[0] != parts[1] and parts[0] in name_keys and parts[1] in name_keys:
            return True
        if 4 <= len(key) <= 8:
            for cut in range(2, len(key) - 1):
                left, right = key[:cut], key[cut:]
                if left != right and left in name_keys and right in name_keys:
                    return True
        return False

    def create_nurse(self, name: str, aliases: list[str] | None = None) -> dict[str, Any]:
        display = str(name or "").strip()
        key = self._norm_nurse_key(display)
        if not key:
            raise ValueError("护士姓名不能为空")
        if len(display) > 20:
            raise ValueError("护士姓名过长（最多 20 个字符）")
        existing_nurses = self.list_nurses()
        for existing in existing_nurses:
            if self._norm_nurse_key(existing["name"]) == key:
                raise ValueError(f"护士“{existing['name']}”已在名单中")
        roster_with_new = [*existing_nurses, {"name": display}]
        other_names = {self._norm_nurse_key(n["name"]) for n in existing_nurses}
        alias_list = [
            a for a in self._clean_alias_list(aliases or [], exclude=[display])
            if self._norm_nurse_key(a) not in other_names
            and not self._is_combined_roster_alias(a, roster_with_new)
        ]
        now = now_iso()
        with self._lock:
            # 一个 OCR 写法只对应一位护士：新护士确认该写法后，从其他护士别名中移除
            self._strip_alias_from_others({self._norm_nurse_key(a) for a in alias_list}, keep_id=None)
            cur = self.conn.execute(
                "INSERT INTO nurse (name, aliases_json, alias_sources_json, created_at, updated_at) VALUES (?,?,?,?,?)",
                (display, json.dumps(alias_list, ensure_ascii=False),
                 json.dumps({a: {"source": "新建护士", "at": now} for a in alias_list}, ensure_ascii=False), now, now),
            )
            self.conn.commit()
            nurse_id = int(cur.lastrowid)
        return self.get_nurse(nurse_id) or {}

    def add_nurses(self, names: list[str] | str) -> tuple[list[dict[str, Any]], list[str]]:
        """批量添加护士：返回 (新增护士列表, 已存在/重复跳过姓名列表)。"""
        if isinstance(names, str):
            names = re.split(r"[\s,，、;；]+", names)
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in names or []:
            display = str(raw or "").strip()
            key = self._norm_nurse_key(display)
            if not key:
                continue
            if len(display) > 20:
                raise ValueError(f"护士姓名过长：{display[:20]}…")
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(display)
        if not cleaned:
            raise ValueError("请输入护士姓名")
        created: list[dict[str, Any]] = []
        skipped: list[str] = []
        for display in cleaned:
            key = self._norm_nurse_key(display)
            existing = next((n for n in self.list_nurses() if self._norm_nurse_key(n["name"]) == key), None)
            if existing is None:
                existing = next((n for n in self.list_nurses() if any(self._norm_nurse_key(a) == key for a in n["aliases"])), None)
            if existing is not None:
                skipped.append(display)
                continue
            created.append(self.create_nurse(display))
        return created, skipped

    def update_nurse(
        self,
        nurse_id: int,
        *,
        name: str | None = None,
        aliases: list[str] | None = None,
        add_aliases: list[str] | None = None,
        remove_aliases: list[str] | None = None,
        assigned_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        nurse = self.get_nurse(nurse_id)
        if nurse is None:
            raise KeyError("护士不存在")
        old_name = nurse["name"]
        new_name = old_name
        if name is not None:
            display = str(name).strip()
            key = self._norm_nurse_key(display)
            if not key:
                raise ValueError("护士姓名不能为空")
            if len(display) > 20:
                raise ValueError("护士姓名过长（最多 20 个字符）")
            if key != self._norm_nurse_key(old_name):
                for other in self.list_nurses():
                    if other["id"] != int(nurse_id) and self._norm_nurse_key(other["name"]) == key:
                        raise ValueError(f"护士“{other['name']}”已在名单中")
                new_name = display
        alias_list = list(nurse["aliases"]) if aliases is None else self._clean_alias_list(aliases)
        if new_name != old_name:
            old_key = self._norm_nurse_key(old_name)
            if old_key and not any(self._norm_nurse_key(a) == old_key for a in alias_list):
                # 改名后旧姓名保留为别名，确保历史 OCR 写法仍能匹配到该护士
                alias_list.append(old_name)
        new_key = self._norm_nurse_key(new_name)
        all_nurses = self.list_nurses()
        roster_after = [{**n, "name": new_name} if n["id"] == int(nurse_id) else n for n in all_nurses]
        other_names = {self._norm_nurse_key(n["name"]) for n in all_nurses if n["id"] != int(nurse_id)}
        alias_list = [
            a for a in self._clean_alias_list(alias_list)
            if self._norm_nurse_key(a) not in (other_names | {new_key})
            and not self._is_combined_roster_alias(a, roster_after)
        ]
        remove_keys = {self._norm_nurse_key(a) for a in (remove_aliases or []) if self._norm_nurse_key(a)}
        alias_list = [a for a in alias_list if self._norm_nurse_key(a) not in remove_keys]
        seen = {self._norm_nurse_key(a) for a in alias_list}
        for alias in self._clean_alias_list(add_aliases or [], exclude=[new_name]):
            key = self._norm_nurse_key(alias)
            if key in other_names or key in seen or self._is_combined_roster_alias(alias, roster_after):
                continue
            seen.add(key)
            alias_list.append(alias)
        now = now_iso()
        sources = {a: v for a, v in nurse["alias_sources"].items() if a in alias_list}
        for alias in alias_list:
            if alias in nurse["aliases"]:
                continue  # 未记录来源的旧别名也不能冒充本次新增
            if alias == old_name:
                sources[alias] = {"source": "护士更名", "at": now}
            elif assigned_ids:
                sources[alias] = {"source": "整改分组指定", "at": now, "finding_ids": assigned_ids}
            else:
                sources[alias] = {"source": "名单维护", "at": now}
        with self._lock:
            self._strip_alias_from_others({self._norm_nurse_key(a) for a in alias_list}, keep_id=int(nurse_id))
            self.conn.execute(
                "UPDATE nurse SET name = ?, aliases_json = ?, alias_sources_json = ?, updated_at = ? WHERE id = ?",
                (new_name, json.dumps(alias_list, ensure_ascii=False), json.dumps(sources, ensure_ascii=False), now, int(nurse_id)),
            )
            self.conn.commit()
        return self.get_nurse(nurse_id) or {}

    def delete_nurse(self, nurse_id: int) -> bool:
        if self.get_nurse(nurse_id) is None:
            return False
        with self._lock:
            self.conn.execute("UPDATE finding SET assigned_nurse_id = NULL WHERE assigned_nurse_id = ?", (int(nurse_id),))
            self.conn.execute("DELETE FROM nurse WHERE id = ?", (int(nurse_id),))
            self.conn.commit()
        return True

    # ---- 反馈
    def fb_code(self, feedback_id: int) -> str:
        return f"FB-{int(feedback_id):04d}"

    @staticmethod
    def feedback_context(fb: dict[str, Any], finding: dict[str, Any] | None) -> str:
        """只选取模型需要的字段，不复制原始问题和规则版本快照。"""
        block = "（无关联具体问题）"
        if finding:
            page = f" 第{finding['page_index']}页" if finding.get("page_index") else ""
            block = (
                f"问题标题：{finding.get('title') or ''}\n严重级别：{finding.get('severity') or ''}\n类别：{finding.get('category') or ''}\n"
                f"对应文书：{finding.get('document_title') or ''}{page}\n证据：{finding.get('evidence') or ''}\n"
                f"原因：{finding.get('reason') or ''}\n建议：{finding.get('suggestion') or ''}"
            )
        return (
            f"文书类型：{fb.get('doc_type') or '未指定'}\n反馈类型：{fb.get('feedback_type') or '其他'}\n"
            f"护士长反馈：{fb['content']}\n期望结果：{fb.get('expected') or '（未填写）'}\n关联问题：\n{block}"
        )

    def _masked_feedback_context(
        self, case: dict[str, Any] | None, fb: dict[str, Any], finding: dict[str, Any] | None,
    ) -> str | None:
        # 无论当前开关如何，都在提交时去掉患者标识。日期平移仍以实际调用时的设置为准。
        session = self.case_mask_session(case, enabled=True, shift_dates=False)
        text = session.mask(self.feedback_context(fb, finding))
        if case and case.get("case_code"):
            text = text.replace(case["case_code"], "【病例编号】")
        try:
            session.check_patient_text(text)
        except ValueError:
            return None  # 仍允许本地记录和手动纠偏
        standalone = not case or all(len(str(case.get(k) or "").strip()) >= 2 for k in ("patient_name", "inpatient_no"))
        return json.dumps({"text": text, "standalone": standalone}, ensure_ascii=False)

    def masked_feedback_text(self, feedback_id: int, *, has_case: bool) -> str:
        row = self._one("SELECT masked_context FROM feedback WHERE id = ?", (feedback_id,))
        try:
            saved = json.loads((row or {}).get("masked_context") or "null")
        except ValueError:
            saved = None
        if isinstance(saved, dict) and (has_case or saved.get("standalone") is True):
            text = saved.get("text")
            if isinstance(text, str) and text.strip():
                return text
        raise ValueError("无法核实这条反馈提交时的患者身份，已停止发送。请使用“手动转技能/知识”处理。")

    def create_feedback(self, data: dict[str, Any]) -> dict[str, Any]:
        content = str(data.get("content") or "").strip()
        if not content:
            raise ValueError("反馈内容不能为空")
        finding_id = data.get("finding_id") or None
        finding_title = finding_reason = finding_evidence = snapshot = None
        doc_type = str(data.get("doc_type") or "").strip() or None
        case = finding = None
        if finding_id:
            finding = self.get_finding(int(finding_id))
            if finding:
                # 提交时固化问题快照，原问题后续被合并/清理后反馈仍能展示当时上下文
                snapshot = json.dumps({k: finding.get(k) for k in ("title", "reason", "evidence", "severity", "category", "document_title", "page_index", "suggestion", "run_id", "rule_ref", "rule_versions")}, ensure_ascii=False)
                finding_title = finding.get("title")
                finding_reason = finding.get("reason")
                finding_evidence = finding.get("evidence")
                if not doc_type and finding.get("document_id"):
                    doc = self.get_document(int(finding["document_id"]))
                    doc_type = str((doc or {}).get("doc_type") or "").strip() or None
                if data.get("case_id") and int(data["case_id"]) != finding["case_id"]:
                    raise ValueError("关联问题不属于该病例，请核对后重新提交")
                if not data.get("case_id") and finding.get("case_id"):
                    data = {**data, "case_id": finding.get("case_id")}
        case_id = data.get("case_id") or None
        if case_id:
            case = self.get_case(int(case_id))
        case_code = (case or {}).get("case_code")
        context = None
        if (not case_id or case) and (not finding_id or finding):
            context = self._masked_feedback_context(case, {**data, "doc_type": doc_type, "content": content}, finding)
        fid = self._exec(
            "INSERT INTO feedback (case_id, case_code, finding_id, finding_title, finding_reason, finding_evidence, finding_snapshot, masked_context, doc_type, feedback_type, content, expected, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'pending',?)",
            (
                case_id,
                case_code,
                finding_id,
                finding_title,
                finding_reason,
                finding_evidence,
                snapshot,
                context,
                doc_type,
                str(data.get("feedback_type") or "其他").strip(),
                content,
                str(data.get("expected") or "").strip() or None,
                now_iso(),
            ),
        )
        fb = self.get_feedback(fid)
        if fb:
            self._write_feedback_md(fb)
        return fb or {}

    def list_feedback(self, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT f.*, COALESCE(f.case_code, c.case_code) AS case_code FROM feedback f LEFT JOIN case_group c ON c.id = f.case_id"
        params: tuple[Any, ...] = ()
        if status:
            sql += " WHERE f.status = ?"
            params = (status,)
        sql += " ORDER BY f.id DESC"
        rows = self._rows(sql, params)
        for row in rows:
            row.pop("masked_context", None)
            row["code"] = self.fb_code(row["id"])
        return rows

    def get_feedback(self, feedback_id: int) -> dict[str, Any] | None:
        row = self._one("SELECT f.*, COALESCE(f.case_code, c.case_code) AS case_code FROM feedback f LEFT JOIN case_group c ON c.id = f.case_id WHERE f.id = ?", (feedback_id,))
        if row:
            row.pop("masked_context", None)
            row["code"] = self.fb_code(row["id"])
        return row

    def update_feedback(self, feedback_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        allowed_keys = ("status", "resolution_target", "resolution_id", "resolution_version", "resolution_note", "resolution_summary", "processed_at")
        fields = {k: data[k] for k in allowed_keys if k in data}
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            self._exec(f"UPDATE feedback SET {sets} WHERE id = ?", tuple(fields.values()) + (feedback_id,))
        fb = self.get_feedback(feedback_id)
        if fb:
            self._write_feedback_md(fb)
        return fb

    def _write_feedback_md(self, fb: dict[str, Any]) -> None:
        code = self.fb_code(fb["id"]) if isinstance(fb.get("id"), int) else str(fb.get("code") or "")
        meta = {
            "id": code,
            "case_code": fb.get("case_code") or "",
            "case_id": fb.get("case_id") or "",
            "finding_id": fb.get("finding_id") or "",
            "doc_type": fb.get("doc_type") or "",
            "feedback_type": fb.get("feedback_type") or "",
            "status": fb.get("status") or "pending",
            "resolution_target": fb.get("resolution_target") or "",
            "resolution_id": fb.get("resolution_id") or "",
            "resolution_version": fb.get("resolution_version") or "",
            "created_at": fb.get("created_at") or "",
            "processed_at": fb.get("processed_at") or "",
        }
        body = f"## 护士长反馈\n{fb.get('content') or ''}\n\n## 期望结果\n{fb.get('expected') or '（未填写）'}\n"
        if fb.get("finding_title") or fb.get("finding_reason"):
            body += f"\n## 关联问题快照\n问题：{fb.get('finding_title') or ''}\n原因：{fb.get('finding_reason') or ''}\n证据：{fb.get('finding_evidence') or ''}\n"
        if fb.get("resolution_summary") or fb.get("resolution_note"):
            body += f"\n## 处理结果\n目标：{fb.get('resolution_target') or ''} {fb.get('resolution_id') or ''} v{fb.get('resolution_version') or ''}\n\n{fb.get('resolution_summary') or ''}\n\n{fb.get('resolution_note') or ''}\n"
        path = self.paths.feedback_dir / f"{code}.md"
        path.write_text(dump_markdown(meta, body), encoding="utf-8")

    # ---- 调用日志
    def create_llm_call(
        self, *, case_id: int | None, call_type: str, model: str, status: str, started_at: str, mask_enabled: bool | None = None,
    ) -> int:
        return self._exec(
            "INSERT INTO llm_call (case_id, call_type, model, status, started_at, mask_enabled) VALUES (?,?,?,?,?,?)",
            (case_id, call_type, model, status, started_at, mask_enabled),
        )

    def finish_llm_call(self, call_id: int, *, status: str, model: str = "", prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0, duration_ms: int | None = None, error: str = "", request_path: str = "", finished_at: str = "") -> None:
        self._exec(
            "UPDATE llm_call SET status = ?, model = COALESCE(NULLIF(?, ''), model), prompt_tokens = ?, completion_tokens = ?, total_tokens = ?, duration_ms = ?, error_message = ?, request_path = ?, finished_at = ? WHERE id = ?",
            (status, model, prompt_tokens, completion_tokens, total_tokens, duration_ms, error or None, request_path or None, finished_at or now_iso(), call_id),
        )

    def list_llm_calls(self, limit: int = 200) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM llm_call ORDER BY id DESC LIMIT ?", (max(1, min(1000, int(limit))),))

    def llm_call_stats(self) -> dict[str, int]:
        """全量调用统计（与日志页展示条数无关，避免不同页面 token 口径不一致）。"""
        row = self._one(
            "SELECT COUNT(*) AS calls, "
            "COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS ok, "
            "COALESCE(SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), 0) AS failed, "
            "COALESCE(SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END), 0) AS cancelled, "
            "COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, "
            "COALESCE(SUM(completion_tokens), 0) AS completion_tokens, "
            "COALESCE(SUM(total_tokens), 0) AS total_tokens FROM llm_call"
        ) or {}
        return {
            "calls": int(row.get("calls") or 0),
            "ok": int(row.get("ok") or 0),
            "failed": int(row.get("failed") or 0),
            "cancelled": int(row.get("cancelled") or 0),
            "prompt_tokens": int(row.get("prompt_tokens") or 0),
            "completion_tokens": int(row.get("completion_tokens") or 0),
            "total_tokens": int(row.get("total_tokens") or 0),
        }

    def get_llm_call(self, call_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM llm_call WHERE id = ?", (call_id,))

    def llm_call_detail(self, call_id: int) -> dict[str, Any] | None:
        row = self.get_llm_call(call_id)
        if row is None:
            return None
        payload: dict[str, Any] = {"prompt": "", "answer": "", "usage": {}}
        path = row.get("request_path")
        if path:
            p = Path(path)
            if not p.is_absolute():
                p = self.paths.data_dir / p
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        payload.update({"prompt": data.get("prompt") or "", "answer": data.get("answer") or "", "usage": data.get("usage") or {}})
                except (OSError, ValueError):
                    pass
        return {"call": row, "transcript": payload}

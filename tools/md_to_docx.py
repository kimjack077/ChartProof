"""把 docs 下的 Markdown 说明文档转成可读的 Word .docx（仅用标准库，无第三方依赖）。

支持：标题（#～####）、段落、无序/有序列表、代码块、管道表格、引用块、行内粗体/行内代码标记清理。
用法（项目根目录）：.venv/Scripts/python tools/md_to_docx.py docs
"""

from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

FONT_CN = "Microsoft YaHei"
FONT_MONO = "Consolas"


def _run(text: str, *, bold: bool = False, size: int = 21, mono: bool = False, color: str | None = None) -> str:
    props = [f'<w:rFonts w:ascii="{FONT_MONO if mono else FONT_CN}" w:hAnsi="{FONT_MONO if mono else FONT_CN}" w:eastAsia="{FONT_CN}"/>']
    if bold:
        props.append("<w:b/>")
    props.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    return f'<w:r><w:rPr>{"".join(props)}</w:rPr><w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _inline(text: str) -> str:
    """清理行内 Markdown 标记并按粗体/代码分段成 w:r。"""
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return text


def _para(text: str, *, style: str | None = None, size: int = 21, bold: bool = False, indent: int | None = None, mono: bool = False, color: str | None = None, jc: str | None = None, spacing_before: int = 0, spacing_after: int = 60) -> str:
    ppr = ["<w:pPr>"]
    if style:
        ppr.append(f'<w:pStyle w:val="{style}"/>')
    if indent is not None:
        ppr.append(f'<w:ind w:left="{indent}"/>')
    if jc:
        ppr.append(f'<w:jc w:val="{jc}"/>')
    ppr.append(f'<w:spacing w:before="{spacing_before}" w:after="{spacing_after}" w:line="320" w:lineRule="auto"/>')
    ppr.append("</w:pPr>")
    text = _inline(text)
    return f"<w:p>{''.join(ppr)}{_run(text, bold=bold, size=size, mono=mono, color=color)}</w:p>"


def _table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    width = 9000 // max(ncols, 1)
    out = ['<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>']
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        out.append(f'<w:{edge} w:val="single" w:sz="4" w:space="0" w:color="98A2B3"/>')
    out.append('</w:tblBorders><w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="80" w:type="dxa"/><w:bottom w:w="40" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>')
    out.extend(f'<w:gridCol w:w="{width}"/>' for _ in range(ncols))
    out.append("</w:tblGrid>")
    for row_index, row in enumerate(rows):
        out.append("<w:tr>")
        if row_index == 0:
            out.append("<w:trPr><w:tblHeader/></w:trPr>")
        for col in range(ncols):
            cell = row[col] if col < len(row) else ""
            shade = '<w:shd w:val="clear" w:color="auto" w:fill="EEF2F7"/>' if row_index == 0 else ""
            out.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>{_para(cell, size=18, bold=row_index == 0, spacing_after=20)}</w:tc>')
        out.append("</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def markdown_to_body(md: str) -> str:
    lines = md.splitlines()
    body: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            i += 1
            code_lines: list[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            body.append(_para("", spacing_after=0))
            for code_line in code_lines:
                body.append(_para(code_line if code_line else " ", size=17, mono=True, indent=200, color="334155", spacing_after=0))
            body.append(_para("", spacing_after=40))
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            table_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            rows: list[list[str]] = []
            for raw in table_lines:
                cells = [c.strip() for c in raw.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                    continue
                rows.append(cells)
            body.append(_table(rows))
            body.append(_para("", spacing_after=40))
            continue
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            text = stripped[level:].strip()
            size = {1: 34, 2: 28, 3: 24, 4: 22}.get(level, 21)
            body.append(_para(text, size=size, bold=True, spacing_before=160 if level <= 2 else 100, spacing_after=80, color="1F2937"))
            i += 1
            continue
        if stripped.startswith(("- ", "* ")):
            body.append(_para("• " + stripped[2:], indent=260, spacing_after=30))
            i += 1
            continue
        match = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if match:
            body.append(_para(f"{match.group(1)}. {match.group(2)}", indent=260, spacing_after=30))
            i += 1
            continue
        if stripped.startswith(">"):
            body.append(_para(stripped.lstrip("> ").strip(), indent=200, color="475467", size=19))
            i += 1
            continue
        if set(stripped) <= {"-", "*", "_"} and len(stripped) >= 3:
            i += 1
            continue
        body.append(_para(stripped, spacing_after=60))
        i += 1
    return "".join(body)


CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{FONT_CN}" w:hAnsi="{FONT_CN}" w:eastAsia="{FONT_CN}"/><w:sz w:val="21"/><w:szCs w:val="21"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="60" w:line="320" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
</w:styles>"""


def markdown_to_docx(md_path: str | Path, docx_path: str | Path) -> Path:
    md_path, docx_path = Path(md_path), Path(docx_path)
    body = markdown_to_body(md_path.read_text(encoding="utf-8"))
    # A4 页面：11906 x 16838 twip，页边距 1440（2.54cm）
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        f"{body}"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1300" w:bottom="1440" w:left="1300" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", RELS)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS)
        zf.writestr("word/styles.xml", STYLES)
        zf.writestr("word/document.xml", document)
    return docx_path


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    directory = Path(args[0]) if args else Path("docs")
    files = sorted(directory.glob("*.md"))
    if not files:
        print(f"{directory} 下没有 Markdown 文档")
        return 1
    for md in files:
        out = markdown_to_docx(md, md.with_suffix(".docx"))
        print(f"已生成：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Document-to-HTML converters (.md, .html, .docx) and @page CSS builder."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Iterator

import markdown

_BASE_DOC_CSS = """
body {
    font-family: sans-serif;
    line-height: 1.45;
    color: #111111;
}
h1, h2, h3, h4, h5, h6 {
    margin-top: 1em;
    margin-bottom: 0.4em;
}
pre, code {
    font-family: monospace;
}
pre {
    background-color: #f4f4f4;
    padding: 0.6em;
    white-space: pre-wrap;
    overflow-wrap: break-word;
}
table {
    border-collapse: collapse;
    margin: 0.8em 0;
    width: 100%;
}
th, td {
    border: 1px solid #cccccc;
    padding: 0.35em 0.5em;
    text-align: left;
}
"""


def build_page_css(page_size: str, margin_mm: float | None) -> str | None:
    """Build an ``@page`` CSS rule when explicit page size or margin is requested.

    Under ``--page-size fit`` with no ``--margin``, returns ``None`` so no
    ``@page`` CSS is injected, preserving WeasyPrint defaults and any ``@page``
    rules embedded in source HTML documents.
    """
    declarations: list[str] = []
    size_lower = page_size.lower()
    if size_lower == "a4":
        declarations.append("size: A4;")
    elif size_lower == "letter":
        declarations.append("size: letter;")
    elif size_lower != "fit":
        raise ValueError(
            f"invalid page_size '{page_size}': expected 'fit', 'a4', or 'letter'"
        )

    if margin_mm is not None:
        declarations.append(f"margin: {margin_mm:.4f}mm;")

    if not declarations:
        return None
    return "@page { " + " ".join(declarations) + " }"


def _wrap_html_document(body_html: str, title: str | None = None) -> str:
    title_tag = f"<title>{html.escape(title)}</title>" if title else ""
    return (
        "<!DOCTYPE html>\n"
        "<html>\n"
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"{title_tag}\n"
        f"<style>{_BASE_DOC_CSS}</style>\n"
        "</head>\n"
        f"<body>\n{body_html}\n</body>\n"
        "</html>\n"
    )


def markdown_to_html(path: Path) -> str:
    """Convert a Markdown file to a standalone HTML document."""
    text = path.read_text(encoding="utf-8")
    body = markdown.markdown(text, extensions=["extra", "tables", "fenced_code"])
    return _wrap_html_document(body, title=path.stem)


def html_to_html(path: Path) -> str:
    """Read an HTML document directly as UTF-8 text."""
    return path.read_text(encoding="utf-8")


def _render_docx_runs(paragraph) -> str:
    """Render paragraph runs with HTML escaping and bold/italic tags."""
    if not paragraph.runs:
        return html.escape(paragraph.text)

    parts: list[str] = []
    for run in paragraph.runs:
        escaped = html.escape(run.text)
        if not escaped:
            continue
        if run.bold:
            escaped = f"<strong>{escaped}</strong>"
        if run.italic:
            escaped = f"<em>{escaped}</em>"
        parts.append(escaped)
    return "".join(parts)


def _heading_level(style_name: str) -> int | None:
    if style_name == "Title":
        return 1
    if style_name.startswith("Heading "):
        suffix = style_name[len("Heading ") :].strip()
        if suffix.isdigit():
            return max(1, min(6, int(suffix)))
    return None


def _build_docx_numbering_map(document) -> dict[tuple[str, str], str]:
    """Map ``(numId, ilvl)`` pairs from ``numbering.xml`` to their ``w:numFmt`` value."""
    from docx.oxml.ns import qn

    try:
        numbering_elm = document.part.numbering_part.element
    except Exception:
        return {}

    abstract_fmts: dict[str, dict[str, str]] = {}
    for abstract_num in numbering_elm.findall(qn("w:abstractNum")):
        abs_id = abstract_num.get(qn("w:abstractNumId"))
        if abs_id is None:
            continue
        lvl_map: dict[str, str] = {}
        for lvl in abstract_num.findall(qn("w:lvl")):
            ilvl = lvl.get(qn("w:ilvl")) or "0"
            num_fmt_el = lvl.find(qn("w:numFmt"))
            if num_fmt_el is not None:
                val = num_fmt_el.get(qn("w:val"))
                if val:
                    lvl_map[ilvl] = val
        abstract_fmts[abs_id] = lvl_map

    result: dict[tuple[str, str], str] = {}
    for num in numbering_elm.findall(qn("w:num")):
        num_id = num.get(qn("w:numId"))
        if num_id is None:
            continue
        abs_ref = num.find(qn("w:abstractNumId"))
        if abs_ref is not None:
            abs_id = abs_ref.get(qn("w:val"))
            if abs_id and abs_id in abstract_fmts:
                for ilvl, fmt in abstract_fmts[abs_id].items():
                    result[(num_id, ilvl)] = fmt
        for override in num.findall(qn("w:lvlOverride")):
            ov_ilvl = override.get(qn("w:ilvl")) or "0"
            ov_lvl = override.find(qn("w:lvl"))
            if ov_lvl is not None:
                num_fmt_el = ov_lvl.find(qn("w:numFmt"))
                if num_fmt_el is not None:
                    val = num_fmt_el.get(qn("w:val"))
                    if val:
                        result[(num_id, ov_ilvl)] = val

    return result


def _list_kind(
    paragraph,
    style_name: str,
    num_fmt_map: dict[tuple[str, str], str],
) -> str | None:
    lower = style_name.lower()
    if "list number" in lower:
        return "ol"
    if "list bullet" in lower:
        return "ul"
    # Detect OOXML numbering properties (<w:numPr>) even when style is Normal.
    ppr = paragraph._p.pPr
    if ppr is not None and ppr.numPr is not None:
        from docx.oxml.ns import qn

        num_id_el = ppr.numPr.find(qn("w:numId"))
        num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
        if num_id == "0":
            return None
        ilvl_el = ppr.numPr.find(qn("w:ilvl"))
        ilvl = (ilvl_el.get(qn("w:val")) if ilvl_el is not None else None) or "0"
        if num_id is not None:
            fmt = num_fmt_map.get((num_id, ilvl)) or num_fmt_map.get((num_id, "0"))
            if fmt is not None and fmt.lower() not in ("bullet", "none"):
                return "ol"
        return "ul"
    return None


def _iter_docx_blocks(doc) -> Iterator[tuple[str, object]]:
    """Yield ``('p', Paragraph)`` and ``('tbl', Table)`` in document body order."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in doc.element.body.iterchildren():
        local_name = child.tag.rsplit("}", 1)[-1]
        if local_name == "p":
            yield ("p", Paragraph(child, doc))
        elif local_name == "tbl":
            yield ("tbl", Table(child, doc))


def docx_to_html(path: Path) -> str:
    """Convert a ``.docx`` file (headings, paragraphs, runs, lists, tables) to HTML."""
    import docx

    document = docx.Document(str(path))
    num_fmt_map = _build_docx_numbering_map(document)
    fragments: list[str] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list is not None:
            fragments.append(f"</{open_list}>")
            open_list = None

    for kind, block in _iter_docx_blocks(document):
        if kind == "p":
            para = block
            style_name = para.style.name if para.style is not None else ""
            inline = _render_docx_runs(para)
            if not inline.strip():
                continue

            level = _heading_level(style_name)
            if level is not None:
                close_list()
                fragments.append(f"<h{level}>{inline}</h{level}>")
                continue

            lkind = _list_kind(para, style_name, num_fmt_map)
            if lkind is not None:
                if open_list != lkind:
                    close_list()
                    fragments.append(f"<{lkind}>")
                    open_list = lkind
                fragments.append(f"<li>{inline}</li>")
                continue

            close_list()
            fragments.append(f"<p>{inline}</p>")
        elif kind == "tbl":
            close_list()
            table = block
            rows_html: list[str] = ["<table>"]
            for row in table.rows:
                cells_html: list[str] = []
                for cell in row.cells:
                    cell_parts = [
                        _render_docx_runs(p)
                        for p in cell.paragraphs
                        if p.text.strip()
                    ]
                    cell_content = "<br>".join(cell_parts)
                    cells_html.append(f"<td>{cell_content}</td>")
                rows_html.append("<tr>" + "".join(cells_html) + "</tr>")
            rows_html.append("</table>")
            fragments.append("\n".join(rows_html))

    close_list()
    return _wrap_html_document("\n".join(fragments), title=path.stem)


def document_to_html(path: Path) -> str:
    """Dispatch a rich document path to its corresponding HTML converter."""
    ext = path.suffix.lower()
    if ext == ".md":
        return markdown_to_html(path)
    if ext == ".html":
        return html_to_html(path)
    if ext == ".docx":
        return docx_to_html(path)
    raise ValueError(f"unsupported document extension '{ext}' for '{path}'")

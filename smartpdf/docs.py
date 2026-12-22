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


def _decode_utf8_text(data: bytes, path: Path) -> str:
    """Decode UTF-8 text, dropping a leading BOM (common in files saved on Windows)."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"'{path}' is not valid UTF-8 text (byte 0x{data[exc.start]:02x} "
            f"at offset {exc.start}); re-save it with UTF-8 encoding"
        ) from exc


def markdown_to_html(path: Path) -> str:
    """Convert a Markdown file to a standalone HTML document."""
    text = _decode_utf8_text(path.read_bytes(), path)
    body = markdown.markdown(text, extensions=["extra", "tables", "fenced_code"])
    return _wrap_html_document(body, title=path.stem)


def html_to_html(path: Path) -> str:
    """Read an HTML document directly as UTF-8 text (a leading BOM is dropped)."""
    return _decode_utf8_text(path.read_bytes(), path)


def load_document_source(path: Path) -> str | bytes:
    """Return the HTML source WeasyPrint should render for a rich document.

    ``.html`` files that are valid UTF-8 are returned as text (as before). Other
    ``.html`` files are returned as raw bytes so WeasyPrint's HTML5 parser can
    honor their ``<meta charset>`` declaration (e.g. ``windows-1252``).
    """
    if path.suffix.lower() == ".html":
        data = path.read_bytes()
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return data
    return document_to_html(path)


def _iter_paragraph_items(paragraph) -> Iterator[tuple[object, str | None]]:
    """Yield ``(run, hyperlink_url)`` pairs in order, including hyperlink runs.

    ``Paragraph.runs`` omits runs nested in ``<w:hyperlink>``, which silently
    dropped link text; ``iter_inner_content()`` (python-docx >= 1.0) keeps them.
    """
    iter_inner = getattr(paragraph, "iter_inner_content", None)
    if iter_inner is None:
        for run in paragraph.runs:
            yield run, None
        return
    for item in iter_inner():
        nested_runs = getattr(item, "runs", None)
        if nested_runs is None:
            yield item, None
            continue
        url = getattr(item, "url", None) or None
        for run in nested_runs:
            yield run, url


def _format_run(run) -> str:
    escaped = html.escape(run.text or "")
    if not escaped:
        return ""
    # python-docx renders <w:br/> and <w:cr/> as "\n".
    escaped = escaped.replace("\n", "<br>\n")
    if run.bold:
        escaped = f"<strong>{escaped}</strong>"
    if run.italic:
        escaped = f"<em>{escaped}</em>"
    if run.underline:
        escaped = f"<u>{escaped}</u>"
    if getattr(run.font, "strike", None):
        escaped = f"<s>{escaped}</s>"
    return escaped


def _render_docx_runs(paragraph) -> str:
    """Render paragraph runs (including hyperlinks and line breaks) as escaped HTML."""
    items = list(_iter_paragraph_items(paragraph))
    if not items:
        return html.escape(paragraph.text)

    parts: list[str] = []
    open_url: str | None = None
    for run, url in items:
        if url != open_url:
            if open_url is not None:
                parts.append("</a>")
            if url is not None:
                parts.append(f'<a href="{html.escape(url, quote=True)}">')
            open_url = url
        parts.append(_format_run(run))
    if open_url is not None:
        parts.append("</a>")
    return "".join(parts)


def _list_level(paragraph, style_name: str) -> int:
    """Return the 0-based nesting level of a list paragraph (``ilvl`` or style suffix)."""
    ppr = paragraph._p.pPr
    if ppr is not None and ppr.numPr is not None:
        from docx.oxml.ns import qn

        ilvl_el = ppr.numPr.find(qn("w:ilvl"))
        raw = ilvl_el.get(qn("w:val")) if ilvl_el is not None else None
        if raw is not None and raw.isdecimal():
            return min(int(raw), 8)
    # Built-in styles such as "List Bullet 2" / "List Number 3".
    tail = style_name.rsplit(" ", 1)[-1]
    if tail.isdecimal() and style_name.lower().startswith(("list bullet", "list number")):
        return max(0, min(int(tail) - 1, 8))
    return 0


class _ListBuilder:
    """Emit properly nested ``<ul>``/``<ol>`` markup for leveled list items."""

    def __init__(self, fragments: list[str]) -> None:
        self._fragments = fragments
        self._stack: list[list] = []  # [kind, li_open]

    def add(self, kind: str, level: int, inline: str) -> None:
        depth = level + 1
        while len(self._stack) > depth:
            self._close_level()
        if len(self._stack) == depth and self._stack[-1][0] != kind:
            self._close_level()
        if len(self._stack) == depth and self._stack[-1][1]:
            self._close_item()
        while len(self._stack) < depth:
            if self._stack and not self._stack[-1][1]:
                # Skipped level (e.g. first item at level 2): give the nested
                # list a parent item so the markup stays valid.
                self._fragments.append('<li style="list-style: none">')
                self._stack[-1][1] = True
            self._fragments.append(f"<{kind}>")
            self._stack.append([kind, False])
        self._fragments.append(f"<li>{inline}")
        self._stack[-1][1] = True

    def close(self) -> None:
        while self._stack:
            self._close_level()

    def _close_item(self) -> None:
        # Keep "<li>text</li>" on one line (unchanged markup) unless the item
        # contains a nested list.
        if self._fragments and self._fragments[-1].startswith("<li>"):
            self._fragments[-1] += "</li>"
        else:
            self._fragments.append("</li>")
        self._stack[-1][1] = False

    def _close_level(self) -> None:
        if self._stack[-1][1]:
            self._close_item()
        kind, _ = self._stack.pop()
        self._fragments.append(f"</{kind}>")


def _render_docx_table(table) -> str:
    """Render a table honoring horizontal (gridSpan) and vertical (vMerge) merges."""
    from docx.table import _Cell

    grid_rows: list[list[tuple[int, int, str | None, object]]] = []
    for tr in table._tbl.tr_lst:
        col = int(getattr(tr, "grid_before", 0) or 0)
        cells: list[tuple[int, int, str | None, object]] = []
        for tc in tr.tc_lst:
            span = max(1, int(tc.grid_span or 1))
            cells.append((col, span, tc.vMerge, tc))
            col += span
        grid_rows.append(cells)

    rows_html: list[str] = ["<table>"]
    for row_index, cells in enumerate(grid_rows):
        cells_html: list[str] = []
        for col, span, vmerge, tc in cells:
            if vmerge == "continue":
                continue  # covered by a rowspan from the row above
            rowspan = 1
            if vmerge == "restart":
                for later in grid_rows[row_index + 1 :]:
                    below = next((c for c in later if c[0] == col), None)
                    if below is None or below[2] != "continue":
                        break
                    rowspan += 1
            attrs = ""
            if span > 1:
                attrs += f' colspan="{span}"'
            if rowspan > 1:
                attrs += f' rowspan="{rowspan}"'
            cell = _Cell(tc, table)
            cell_parts = [_render_docx_runs(p) for p in cell.paragraphs if p.text.strip()]
            cells_html.append(f"<td{attrs}>{'<br>'.join(cell_parts)}</td>")
        rows_html.append("<tr>" + "".join(cells_html) + "</tr>")
    rows_html.append("</table>")
    return "\n".join(rows_html)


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
    lists = _ListBuilder(fragments)
    close_list = lists.close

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
                lists.add(lkind, _list_level(para, style_name), inline)
                continue

            close_list()
            fragments.append(f"<p>{inline}</p>")
        elif kind == "tbl":
            close_list()
            fragments.append(_render_docx_table(block))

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

"""Shared synthetic fixture builders and PDF inspection helpers for tests."""

from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument
from PIL import Image
from pypdf import PdfReader


def make_rgb_image(
    path: Path,
    size: tuple[int, int] = (200, 100),
    color: tuple[int, int, int] = (20, 60, 200),
    fmt: str | None = None,
) -> Path:
    """Create a solid-color RGB image with no white edge pixels."""
    img = Image.new("RGB", size, color)
    img.save(path, format=fmt)
    return path


def make_rgba_image(
    path: Path,
    size: tuple[int, int] = (120, 80),
) -> Path:
    """Create an RGBA image with a fully transparent left half and solid red right half."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(size[0] // 2, size[0]):
        for y in range(size[1]):
            img.putpixel((x, y), (220, 30, 30, 255))
    img.save(path, format="PNG")
    return path


def make_exif_jpeg(
    path: Path,
    size: tuple[int, int] = (200, 100),
    orientation: int = 6,
    color: tuple[int, int, int] = (30, 120, 200),
) -> Path:
    """Create a JPEG with a specific EXIF Orientation tag (0x0112)."""
    img = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[0x0112] = orientation
    img.save(path, format="JPEG", exif=exif.tobytes())
    return path


def make_sample_markdown(path: Path, marker: str = "MARKDOWN_MARKER") -> Path:
    """Create a Markdown file exercising headings, tables, and fenced code blocks."""
    content = (
        f"# Document Title {marker}\n\n"
        "Paragraph with **bold** and *italic* text.\n\n"
        "| ColA | ColB |\n"
        "|------|------|\n"
        "| Val1 | Val2 |\n\n"
        "```python\n"
        "x = 42\n"
        "```\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def make_sample_html(path: Path, marker: str = "HTML_MARKER") -> Path:
    """Create an HTML document with a recognizable text marker."""
    content = (
        "<!DOCTYPE html>\n"
        "<html><head><meta charset='utf-8'><title>Sample HTML</title></head>"
        f"<body><h1>HTML Heading {marker}</h1><p>Body paragraph text.</p></body>"
        "</html>\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def make_sample_docx(path: Path, marker: str = "DOCX_MARKER") -> Path:
    """Create a synthetic .docx file with heading, styled runs, list, and table."""
    doc = DocxDocument()
    doc.add_heading(f"Docx Heading {marker}", level=1)

    para = doc.add_paragraph("Intro ")
    bold_run = para.add_run("bold-text")
    bold_run.bold = True
    para.add_run(" and ")
    italic_run = para.add_run("italic-text")
    italic_run.italic = True

    doc.add_paragraph("Bullet item one", style="List Bullet")
    doc.add_paragraph("Bullet item two", style="List Bullet")

    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "HeaderA"
    table.cell(0, 1).text = "HeaderB"
    table.cell(1, 0).text = "Cell1"
    table.cell(1, 1).text = "Cell2"

    doc.save(str(path))
    return path


def read_pdf_strict(path: Path) -> PdfReader:
    """Assert the file starts with %PDF and parse it strictly with pypdf."""
    raw = path.read_bytes()
    assert raw.startswith(b"%PDF"), f"expected %PDF header in {path}"
    return PdfReader(str(path))


def weasyprint_available() -> bool:
    """Return True if WeasyPrint and its native Pango libraries can render a tiny PDF."""
    try:
        import weasyprint

        weasyprint.HTML(string="<p>ok</p>").write_pdf()
        return True
    except Exception:
        return False

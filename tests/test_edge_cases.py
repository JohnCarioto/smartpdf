"""Edge-case regression tests for CLI validation, discovery, image modes, and documents."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import sys

from PIL import Image
import pytest

from smartpdf import cli
from smartpdf.cli import main
from smartpdf.docs import (
    build_page_css,
    docx_to_html,
    html_to_html,
    load_document_source,
    markdown_to_html,
)
from smartpdf.py_engine import _load_image_rgb
from smartpdf.router import (
    classify_extension,
    is_hidden_name,
    iter_directory_files,
    natural_sort_key,
)
from tests.conftest import (
    make_rgb_image,
    make_sample_markdown,
    read_pdf_strict,
    weasyprint_available,
)

_SKIP_DOCS = pytest.mark.skipif(
    not weasyprint_available(),
    reason="WeasyPrint native Pango/Cairo libraries are unavailable on this host",
)
_ENGINES = ("python", "rust")


def _temp_leftovers(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if p.name.endswith(".smartpdf-tmp")]


def _first_page_image(pdf_path: Path) -> Image.Image:
    reader = read_pdf_strict(pdf_path)
    images = reader.pages[0].images
    assert images, f"expected an embedded image in {pdf_path}"
    return images[0].image.convert("RGB")


def _page_size(pdf_path: Path) -> tuple[float, float]:
    box = read_pdf_strict(pdf_path).pages[0].mediabox
    return (float(box.width), float(box.height))


# ---------------------------------------------------------------------------
# Router: natural sort, hidden files, directory walking
# ---------------------------------------------------------------------------


def test_natural_sort_key_handles_non_ascii_digits_and_case() -> None:
    # Superscript digits satisfy str.isdigit() but not int(); must not crash.
    assert natural_sort_key("²") == (((1, "²"),), "²")
    assert natural_sort_key("scan² 1.png")[0][0] == (1, "scan² ")

    names = ["img10.png", "IMG2.png", "img1.png", "img01.png", "img¹.png"]
    ordered = sorted(names, key=natural_sort_key)
    assert ordered[:4] == ["img01.png", "img1.png", "IMG2.png", "img10.png"]
    # Ties on numeric value fall back to the raw text for determinism.
    assert sorted(["a01", "a1"], key=natural_sort_key) == ["a01", "a1"]


def test_classify_extension_is_case_insensitive() -> None:
    assert classify_extension(Path("A.JPEG")) == "image"
    assert classify_extension(Path("b.WebP")) == "image"
    assert classify_extension(Path("c.MD")) == "doc"
    assert classify_extension(Path("d.Docx")) == "doc"
    assert classify_extension(Path("e.pdf")) == "unsupported"
    assert classify_extension(Path(".jpg")) == "unsupported"  # dotfile, no suffix
    assert is_hidden_name(".DS_Store") and is_hidden_name("._a.jpg")
    assert not is_hidden_name("a.jpg")


def test_iter_directory_files_skips_hidden_and_sorts(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / ".hidden_dir").mkdir()
    for rel in ("p10.png", "p2.png", "sub/p1.png", ".hidden_dir/x.png", "._p3.jpg", ".DS_Store"):
        (root / rel).write_bytes(b"x")

    flat = [p.relative_to(root).as_posix() for p in iter_directory_files(root, False)]
    assert flat == ["p2.png", "p10.png"]

    deep = [p.relative_to(root).as_posix() for p in iter_directory_files(root, True)]
    assert deep == ["p2.png", "p10.png", "sub/p1.png"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_recursive_discovery_does_not_follow_symlinked_dirs(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    make_rgb_image(root / "a.png", (10, 10))
    outside = tmp_path / "outside"
    outside.mkdir()
    make_rgb_image(outside / "b.png", (10, 10))
    os.symlink(outside, root / "linked_dir", target_is_directory=True)
    os.symlink(root, root / "loop", target_is_directory=True)  # would loop forever
    os.symlink(root / "a.png", root / "z_link.png")  # file symlinks are still files

    found = [p.relative_to(root).as_posix() for p in iter_directory_files(root, True)]
    assert found == ["a.png", "z_link.png"]


def test_cli_skips_appledouble_files_in_directories(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "photos"
    folder.mkdir()
    make_rgb_image(folder / "IMG_0001.jpg", (30, 20), fmt="JPEG")
    (folder / "._IMG_0001.jpg").write_bytes(b"\x00\x05\x16\x07 AppleDouble junk")
    out = tmp_path / "out.pdf"
    for engine in _ENGINES:
        assert main([str(folder), "--engine", engine, "-q", "-o", str(out)]) == 0
        assert len(read_pdf_strict(out).pages) == 1
    # Explicitly named hidden files are still honored (and fail loudly if corrupt).
    rc = main([str(folder / "._IMG_0001.jpg"), "-o", str(out)])
    assert rc == 1
    assert "._IMG_0001.jpg" in capsys.readouterr().err


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions are not enforced for root or on Windows",
)
def test_cli_unreadable_directory_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    make_rgb_image(locked / "a.png", (10, 10))
    nested_parent = tmp_path / "parent"
    (nested_parent / "inner").mkdir(parents=True)
    make_rgb_image(nested_parent / "top.png", (10, 10))
    locked_inner = nested_parent / "inner"
    os.chmod(locked, 0)
    os.chmod(locked_inner, 0)
    try:
        rc = main([str(locked), "-o", str(tmp_path / "x.pdf")])
        assert rc == 1
        err = capsys.readouterr().err
        assert "cannot read input directory" in err
        assert "Traceback" not in err

        rc = main([str(nested_parent), "-r", "-o", str(tmp_path / "y.pdf")])
        assert rc == 1
        assert "inner" in capsys.readouterr().err
    finally:
        os.chmod(locked, stat.S_IRWXU)
        os.chmod(locked_inner, stat.S_IRWXU)


# ---------------------------------------------------------------------------
# CLI argument and output validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "-0.01"])
def test_cli_rejects_non_finite_or_negative_margin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))
    out = tmp_path / "out.pdf"
    rc = main([str(img), f"--margin={bad}", "-o", str(out)])
    assert rc == 2
    assert "--margin must be a finite number >= 0" in capsys.readouterr().err
    assert not out.exists()


def test_cli_zero_margin_on_fixed_page_is_valid(tmp_path: Path) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))
    out = tmp_path / "out.pdf"
    assert main([str(img), "--page-size", "a4", "--margin", "0", "-q", "-o", str(out)]) == 0
    assert abs(_page_size(out)[0] - 595.28) < 0.2


def test_cli_empty_and_unsupported_only_directories(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty)]) == 2
    err = capsys.readouterr().err
    assert "no supported input files found" in err
    assert "--recursive" in err

    junk = tmp_path / "junk"
    junk.mkdir()
    (junk / "a.txt").write_text("x", encoding="utf-8")
    (junk / "b.pdf").write_bytes(b"%PDF-1.4")
    assert main([str(junk), "-r"]) == 2
    err = capsys.readouterr().err
    assert "ignored 2 unsupported file(s)" in err
    assert "--recursive" not in err


def test_cli_output_is_directory_or_missing_parent_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))
    out_dir = tmp_path / "outdir"
    out_dir.mkdir()
    for extra in ([], ["--dry-run"]):
        assert main([str(img), "-o", str(out_dir), *extra]) == 2
        assert "output path is a directory" in capsys.readouterr().err

    missing = tmp_path / "nope" / "deeper" / "out.pdf"
    for engine in _ENGINES:
        assert main([str(img), "--engine", engine, "-o", str(missing)]) == 2
        assert "output directory does not exist" in capsys.readouterr().err
    assert not (tmp_path / "nope").exists()


@pytest.mark.parametrize("engine", _ENGINES)
def test_cli_refuses_to_overwrite_an_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], engine: str
) -> None:
    img = make_rgb_image(tmp_path / "photo.png", (12, 12))
    original = img.read_bytes()
    rc = main([str(img), "--engine", engine, "-o", str(img)])
    assert rc == 2
    assert "is also an input file" in capsys.readouterr().err
    assert img.read_bytes() == original

    # Same file reached through a directory scan and a differently spelled path.
    folder_out = tmp_path / "." / "photo.png"
    assert main([str(tmp_path), "--engine", engine, "-o", str(folder_out)]) == 2
    assert img.read_bytes() == original


@pytest.mark.parametrize("engine", _ENGINES)
def test_cli_failure_keeps_existing_output_and_leaves_no_temp_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], engine: str
) -> None:
    good = make_rgb_image(tmp_path / "a_good.png", (10, 10))
    corrupt = tmp_path / "b_corrupt.png"
    corrupt.write_bytes(b"definitely not a png")
    out = tmp_path / "out.pdf"
    out.write_bytes(b"PREVIOUS PDF")

    rc = main([str(good), str(corrupt), "--engine", engine, "-o", str(out)])
    assert rc == 1
    assert "b_corrupt.png" in capsys.readouterr().err
    assert out.read_bytes() == b"PREVIOUS PDF"
    assert _temp_leftovers(tmp_path) == []


@pytest.mark.parametrize("engine", _ENGINES)
def test_cli_success_replaces_output_atomically(tmp_path: Path, engine: str) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))
    out = tmp_path / "out.pdf"
    out.write_bytes(b"OLD")
    if sys.platform != "win32":
        os.chmod(out, 0o640)
    assert main([str(img), "--engine", engine, "-q", "-o", str(out)]) == 0
    assert out.read_bytes().startswith(b"%PDF")
    assert _temp_leftovers(tmp_path) == []
    if sys.platform != "win32":
        assert stat.S_IMODE(out.stat().st_mode) == 0o640


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_cli_output_symlink_is_written_through(tmp_path: Path) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))
    real = tmp_path / "real.pdf"
    real.write_bytes(b"OLD")
    link = tmp_path / "link.pdf"
    os.symlink(real, link)
    assert main([str(img), "-q", "-o", str(link)]) == 0
    assert link.is_symlink()
    assert real.read_bytes().startswith(b"%PDF")


def test_cli_keyboard_interrupt_exit_130_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    img = make_rgb_image(tmp_path / "a.png", (10, 10))

    def _interrupt(_paths, output, **_kwargs):
        Path(output).write_bytes(b"partial")
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "convert_to_pdf", _interrupt)
    out = tmp_path / "out.pdf"
    assert main([str(img), "--engine", "python", "-o", str(out)]) == 130
    assert "interrupted" in capsys.readouterr().err
    assert not out.exists()
    assert _temp_leftovers(tmp_path) == []


def test_cli_quiet_json_and_verbose_interaction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    make_rgb_image(folder / "a.png", (10, 10))
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    out = tmp_path / "out.pdf"

    assert main([str(folder), "-q", "--verbose", "--json", "-o", str(out)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert set(payload) == {"engine", "reason", "files", "pages", "time_ms", "output", "bytes"}
    assert payload["pages"] == 1 and payload["bytes"] == out.stat().st_size

    assert main([str(folder), "--verbose", "-o", str(out)]) == 0
    err = capsys.readouterr().err
    assert "ignored 1 unsupported" in err and "routed to engine=python" in err


# ---------------------------------------------------------------------------
# Image modes: parity between the Python and Rust engines
# ---------------------------------------------------------------------------


def _make_mode_fixture(tmp_path: Path, kind: str) -> tuple[Path, tuple[int, int, int]]:
    """Return (path, expected RGB of pixel (0, 0)) for a tricky image mode."""
    path = tmp_path / f"{kind}.png"
    if kind == "gray16":
        Image.new("I;16", (32, 32), 32896).save(path)
        return path, (128, 128, 128)
    if kind == "gray_trns":
        img = Image.new("L", (32, 32), 0)
        img.putpixel((31, 31), 90)
        img.save(path, transparency=0)
        return path, (255, 255, 255)
    if kind == "rgb_trns":
        img = Image.new("RGB", (32, 32), (0, 0, 0))
        img.putpixel((31, 31), (10, 200, 10))
        img.save(path, transparency=(0, 0, 0))
        return path, (255, 255, 255)
    if kind == "palette_trns":
        img = Image.new("P", (32, 32), 0)
        img.putpalette([0, 0, 0, 200, 30, 30] + [0] * 762)
        img.putpixel((31, 31), 1)
        img.save(path, transparency=0)
        return path, (255, 255, 255)
    if kind == "la_half":
        Image.new("LA", (32, 32), (0, 128)).save(path)
        return path, (127, 127, 127)
    if kind == "bilevel":
        Image.new("1", (32, 32), 0).save(path)
        return path, (0, 0, 0)
    raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind", ["gray16", "gray_trns", "rgb_trns", "palette_trns", "la_half", "bilevel"]
)
def test_image_mode_parity_between_engines(tmp_path: Path, kind: str) -> None:
    src, expected = _make_mode_fixture(tmp_path, kind)
    loaded = _load_image_rgb(src)
    assert loaded.mode == "RGB"
    assert all(abs(a - b) <= 2 for a, b in zip(loaded.getpixel((0, 0)), expected)), (
        kind,
        loaded.getpixel((0, 0)),
    )
    for engine in _ENGINES:
        out = tmp_path / f"{kind}_{engine}.pdf"
        assert main([str(src), "--engine", engine, "-q", "-o", str(out)]) == 0
        px = _first_page_image(out).getpixel((0, 0))
        assert all(abs(a - b) <= 3 for a, b in zip(px, expected)), (kind, engine, px)


def test_cmyk_and_grayscale_jpegs_both_engines(tmp_path: Path) -> None:
    cmyk = tmp_path / "cmyk.jpg"
    Image.new("CMYK", (16, 8), (0, 255, 255, 0)).save(cmyk, format="JPEG", quality=95)
    gray = tmp_path / "gray.jpg"
    Image.new("L", (16, 8), 60).save(gray, format="JPEG", quality=95)
    for engine in _ENGINES:
        out = tmp_path / f"jpegs_{engine}.pdf"
        assert main([str(cmyk), str(gray), "--engine", engine, "-q", "-o", str(out)]) == 0
        reader = read_pdf_strict(out)
        assert len(reader.pages) == 2
        r, g, b = reader.pages[0].images[0].image.convert("RGB").getpixel((4, 4))
        assert r > 180 and g < 90 and b < 90, (engine, (r, g, b))


def test_animated_webp_uses_first_frame_both_engines(tmp_path: Path) -> None:
    frames = [Image.new("RGB", (20, 10), c) for c in ((200, 20, 20), (20, 200, 20))]
    anim = tmp_path / "anim.webp"
    frames[0].save(anim, format="WEBP", save_all=True, append_images=frames[1:], lossless=True)
    for engine in _ENGINES:
        out = tmp_path / f"anim_{engine}.pdf"
        assert main([str(anim), "--engine", engine, "-q", "-o", str(out)]) == 0
        reader = read_pdf_strict(out)
        assert len(reader.pages) == 1
        r, g, _b = reader.pages[0].images[0].image.convert("RGB").getpixel((5, 5))
        assert r > 150 and g < 80, (engine, r, g)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_exif_orientation_all_values_page_dimensions(tmp_path: Path, orientation: int) -> None:
    img = Image.new("RGB", (300, 150), (30, 120, 200))
    exif = Image.Exif()
    exif[0x0112] = orientation
    src = tmp_path / f"o{orientation}.jpg"
    img.save(src, format="JPEG", exif=exif.tobytes())
    expected = (72.0, 144.0) if orientation >= 5 else (144.0, 72.0)
    for engine in _ENGINES:
        out = tmp_path / f"o{orientation}_{engine}.pdf"
        assert main([str(src), "--engine", engine, "-q", "-o", str(out)]) == 0
        w, h = _page_size(out)
        assert abs(w - expected[0]) < 0.5 and abs(h - expected[1]) < 0.5, (engine, w, h)


def test_misnamed_png_with_jpg_extension_both_engines(tmp_path: Path) -> None:
    src = tmp_path / "actually_png.jpg"
    Image.new("RGB", (20, 10), (1, 2, 3)).save(src, format="PNG")
    for engine in _ENGINES:
        out = tmp_path / f"misnamed_{engine}.pdf"
        assert main([str(src), "--engine", engine, "-q", "-o", str(out)]) == 0


# ---------------------------------------------------------------------------
# Documents: encodings, DOCX structure, error messages
# ---------------------------------------------------------------------------


def test_markdown_and_html_utf8_bom_is_stripped(tmp_path: Path) -> None:
    md = tmp_path / "bom.md"
    md.write_bytes("﻿# Heading With BOM\n\nbody\n".encode("utf-8"))
    rendered = markdown_to_html(md)
    assert "<h1>Heading With BOM</h1>" in rendered
    assert "﻿" not in rendered

    page = tmp_path / "bom.html"
    page.write_bytes("﻿<p>café</p>".encode("utf-8"))
    assert html_to_html(page) == "<p>café</p>"
    assert load_document_source(page) == "<p>café</p>"


def test_markdown_title_is_escaped(tmp_path: Path) -> None:
    md = tmp_path / "a&b 'x'.md"
    md.write_text("text", encoding="utf-8")
    assert "<title>a&amp;b &#x27;x&#x27;</title>" in markdown_to_html(md)

    if os.name != "nt":
        angle_md = tmp_path / "a&b <x>.md"
        angle_md.write_text("text", encoding="utf-8")
        assert "<title>a&amp;b &lt;x&gt;</title>" in markdown_to_html(angle_md)


def test_non_utf8_markdown_reports_file_and_encoding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    md = tmp_path / "latin1.md"
    md.write_bytes("# Café\n".encode("latin-1"))
    with pytest.raises(ValueError, match="not valid UTF-8"):
        markdown_to_html(md)
    rc = main([str(md), "-o", str(tmp_path / "out.pdf")])
    assert rc == 1
    err = capsys.readouterr().err
    assert "latin1.md" in err and "UTF-8" in err


def test_legacy_encoded_html_is_passed_as_bytes(tmp_path: Path) -> None:
    page = tmp_path / "legacy.html"
    page.write_bytes(
        b'<html><head><meta charset="windows-1252"></head><body><p>caf\xe9</p></body></html>'
    )
    source = load_document_source(page)
    assert isinstance(source, bytes)


@_SKIP_DOCS
def test_legacy_encoded_html_renders_text(tmp_path: Path) -> None:
    page = tmp_path / "legacy.html"
    page.write_bytes(
        b'<html><head><meta charset="windows-1252"></head>'
        b"<body><p>Legacy caf\xe9 page</p></body></html>"
    )
    out = tmp_path / "legacy.pdf"
    assert main([str(page), "-q", "-o", str(out)]) == 0
    text = "".join(p.extract_text() or "" for p in read_pdf_strict(out).pages)
    assert "café" in text


def test_corrupt_docx_reports_file_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "broken.docx"
    bad.write_bytes(b"PK\x03\x04 not really a zip")
    out = tmp_path / "out.pdf"
    rc = main([str(bad), "-o", str(out)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "failed to read document" in err and "broken.docx" in err
    assert not out.exists()


def test_weasyprint_import_failure_keeps_stdout_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    md = make_sample_markdown(tmp_path / "doc.md")
    monkeypatch.setitem(sys.modules, "weasyprint", None)
    rc = main([str(md), "--json", "-o", str(tmp_path / "doc.pdf")])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "WeasyPrint failed to load" in captured.err and "doc.md" in captured.err


def _add_hyperlink(paragraph, url: str, text: str) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    text_el = OxmlElement("w:t")
    text_el.text = text
    run.append(text_el)
    link.append(run)
    paragraph._p.append(link)


def _build_rich_docx(path: Path) -> Path:
    from docx import Document

    doc = Document()
    para = doc.add_paragraph("See ")
    _add_hyperlink(para, "https://example.com/?a=1&b=2", "the <docs>")
    para.add_run(" now.")

    multi = doc.add_paragraph()
    first = multi.add_run("line one")
    first.add_break()
    multi.add_run("line two")
    under = multi.add_run(" under")
    under.underline = True

    only_link = doc.add_paragraph()
    _add_hyperlink(only_link, "mailto:a@example.com", "LinkOnlyParagraph")

    doc.add_paragraph("Top item", style="List Bullet")
    doc.add_paragraph("Child item", style="List Bullet 2")
    doc.add_paragraph("Grandchild", style="List Bullet 3")
    doc.add_paragraph("Back to top", style="List Bullet")
    doc.add_paragraph("Numbered", style="List Number")

    table = doc.add_table(rows=3, cols=3)
    wide = table.cell(0, 0).merge(table.cell(0, 1))
    wide.text = "Wide & merged"
    tall = table.cell(1, 2).merge(table.cell(2, 2))
    tall.text = "Tall"
    table.cell(1, 0).text = "R1C0"
    table.cell(2, 1).text = "<R2C1>"
    doc.save(str(path))
    return path


def test_docx_hyperlinks_breaks_nested_lists_and_merged_cells(tmp_path: Path) -> None:
    rendered = docx_to_html(_build_rich_docx(tmp_path / "rich.docx"))
    body = rendered[rendered.index("<body>") :]

    # Hyperlink text is preserved and escaped; the URL becomes a real link.
    assert '<a href="https://example.com/?a=1&amp;b=2">the &lt;docs&gt;</a>' in body
    assert "See " in body and " now." in body
    assert "LinkOnlyParagraph" in body

    # Line breaks and underline survive.
    assert "line one<br>\nline two" in body
    assert "<u> under</u>" in body

    # Nested list markup: children live inside the parent <li>.
    assert (
        "<ul>\n<li>Top item\n<ul>\n<li>Child item\n<ul>\n<li>Grandchild</li>\n</ul>\n</li>\n"
        "</ul>\n</li>\n<li>Back to top</li>\n</ul>\n<ol>\n<li>Numbered</li>\n</ol>"
    ) in body
    assert body.count("<ul>") == body.count("</ul>")
    assert body.count("<li") == body.count("</li>")

    # Merged cells are emitted once with colspan/rowspan, not duplicated.
    assert body.count("Wide &amp; merged") == 1
    assert '<td colspan="2">Wide &amp; merged</td>' in body
    assert body.count("Tall") == 1
    assert '<td rowspan="2">Tall</td>' in body
    assert "&lt;R2C1&gt;" in body
    rows = body.split("<tr>")[1:]
    assert len(rows) == 3
    assert rows[2].count("<td") == 2  # third column covered by the rowspan


def test_docx_list_starting_at_deeper_level_stays_balanced(tmp_path: Path) -> None:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Starts deep", style="List Bullet 3")
    doc.add_paragraph("Then shallow", style="List Bullet")
    path = tmp_path / "deep.docx"
    doc.save(str(path))
    body = docx_to_html(path)
    body = body[body.index("<body>") :]
    assert body.count("<ul>") == body.count("</ul>") == 3
    assert body.count("<li") == body.count("</li>")
    assert "Then shallow" in body


def test_empty_docx_and_markdown_produce_html(tmp_path: Path) -> None:
    from docx import Document

    empty_docx = tmp_path / "empty.docx"
    Document().save(str(empty_docx))
    assert "<body>\n\n</body>" in docx_to_html(empty_docx)
    empty_md = tmp_path / "empty.md"
    empty_md.write_text("", encoding="utf-8")
    assert "<body>" in markdown_to_html(empty_md)


@_SKIP_DOCS
def test_empty_documents_render_one_page(tmp_path: Path) -> None:
    from docx import Document

    empty_docx = tmp_path / "empty.docx"
    Document().save(str(empty_docx))
    empty_md = tmp_path / "empty.md"
    empty_md.write_text("", encoding="utf-8")
    out = tmp_path / "out.pdf"
    assert main([str(empty_docx), str(empty_md), "-q", "-o", str(out)]) == 0
    assert len(read_pdf_strict(out).pages) == 2


@_SKIP_DOCS
def test_rich_docx_renders_hyperlink_text_into_pdf(tmp_path: Path) -> None:
    src = _build_rich_docx(tmp_path / "rich.docx")
    out = tmp_path / "rich.pdf"
    assert main([str(src), "-q", "-o", str(out)]) == 0
    text = "".join(p.extract_text() or "" for p in read_pdf_strict(out).pages)
    assert "the <docs>" in text
    assert "LinkOnlyParagraph" in text


def test_build_page_css_edge_cases() -> None:
    assert build_page_css("fit", None) is None
    assert build_page_css("FIT", 0.0) == "@page { margin: 0.0000mm; }"
    assert build_page_css("Letter", None) == "@page { size: letter; }"
    with pytest.raises(ValueError, match="invalid page_size"):
        build_page_css("legal", None)


def test_dry_run_json_lists_inputs_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    make_rgb_image(folder / "b10.png", (5, 5))
    make_rgb_image(folder / "b9.png", (5, 5))
    (folder / ".hidden.png").write_bytes(b"x")
    out = tmp_path / "never.pdf"
    assert main([str(folder), "--dry-run", "--json", "-o", str(out)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [Path(i["path"]).name for i in payload["inputs"]] == ["b9.png", "b10.png"]
    assert payload["ignored"] == []
    assert not out.exists()
    assert _temp_leftovers(tmp_path) == []


def test_python_engine_reads_jpeg_once_from_validated_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = make_rgb_image(tmp_path / "once.jpg", (10, 10), fmt="JPEG")
    real_open = Image.open
    seen: list[object] = []

    def _spy(fp, *args, **kwargs):
        seen.append(fp)
        return real_open(fp, *args, **kwargs)

    monkeypatch.setattr("smartpdf.py_engine.Image.open", _spy)
    _load_image_rgb(src)
    assert len(seen) == 1 and isinstance(seen[0], io.BytesIO)

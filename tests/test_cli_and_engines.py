"""End-to-end CLI, Rust engine, Python engine, and feature tests for smartpdf."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import sys

from PIL import Image
import pytest

from smartpdf import DEFAULT_PRODUCER, __version__
from smartpdf.cli import main
from smartpdf.py_engine import (
    MM_TO_PT,
    PAGE_CANVAS_A4_PX,
    PAGE_SIZE_A4_PT,
    PAGE_SIZE_LETTER_PT,
    place,
)
from tests.conftest import (
    make_exif_jpeg,
    make_rgb_image,
    make_rgba_image,
    make_sample_docx,
    make_sample_html,
    make_sample_markdown,
    read_pdf_strict,
    weasyprint_available,
)

_SKIP_DOCS = pytest.mark.skipif(
    not weasyprint_available(),
    reason="WeasyPrint native Pango/Cairo libraries are unavailable on this host",
)


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert f"smartpdf {__version__}" in captured.out


def test_cli_error_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing path -> exit 2
    rc = main([str(tmp_path / "does_not_exist.png")])
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err

    # Explicit unsupported file -> exit 2
    txt = tmp_path / "notes.txt"
    txt.write_text("plain text", encoding="utf-8")
    rc = main([str(txt)])
    assert rc == 2
    assert "unsupported" in capsys.readouterr().err.lower()

    # Negative margin -> exit 2
    img = make_rgb_image(tmp_path / "sample.png", (100, 100))
    rc = main([str(img), "--margin", "-1", "-o", str(tmp_path / "bad.pdf")])
    assert rc == 2
    assert "--margin" in capsys.readouterr().err

    # Excessive margin on a4 and letter -> exit 2
    for size_name in ("a4", "letter"):
        rc = main(
            [
                str(img),
                "--page-size",
                size_name,
                "--margin",
                "200",
                "-o",
                str(tmp_path / f"bad_{size_name}.pdf"),
            ]
        )
        assert rc == 2
        assert "too large" in capsys.readouterr().err.lower()

    # Large margin IS allowed on --page-size fit
    fit_out = tmp_path / "fit_big_margin.pdf"
    rc = main([str(img), "--page-size", "fit", "--margin", "200", "-o", str(fit_out)])
    assert rc == 0
    assert fit_out.exists()

    # --engine rust with doc (and combined with --dry-run) -> exit 2
    md = make_sample_markdown(tmp_path / "doc.md")
    for extra in ([], ["--dry-run"]):
        rc = main([str(md), "--engine", "rust", *extra, "-o", str(tmp_path / "no.pdf")])
        assert rc == 2
        assert "images only" in capsys.readouterr().err.lower()

    # Corrupt PNG -> exit 1 in both engines
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not a real png file")
    for eng in ("python", "rust"):
        rc = main([str(corrupt), "--engine", eng, "-o", str(tmp_path / f"c_{eng}.pdf")])
        assert rc == 1
        err = capsys.readouterr().err
        assert "corrupt.png" in err


def test_cli_truncated_and_corrupt_jpeg_exit_1_both_engines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Build a valid non-uniform JPEG, then truncate it shortly after the SOS marker.
    img = Image.new("RGB", (64, 64))
    for x in range(64):
        for y in range(64):
            img.putpixel((x, y), ((x * 4) % 256, (y * 4) % 256, ((x + y) * 2) % 256))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    full_jpeg = buf.getvalue()

    sos_idx = full_jpeg.index(b"\xff\xda")
    # Keep header + SOS marker + SOS header + 6 scan bytes, dropping the rest and EOI.
    truncated_jpg = tmp_path / "truncated_photo.jpg"
    truncated_jpg.write_bytes(full_jpeg[: sos_idx + 20])

    # Header-only JPEG (SOI + SOF0 + EOI, missing DQT/DHT/SOS).
    header_only_jpg = tmp_path / "header_only.jpg"
    header_only_jpg.write_bytes(
        b"\xff\xd8"
        b"\xff\xc0\x00\x11\x08\x00\x40\x00\x40\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
        b"\xff\xd9"
    )

    for bad_jpg in (truncated_jpg, header_only_jpg):
        for eng in ("python", "rust"):
            out_pdf = tmp_path / f"{bad_jpg.stem}_{eng}.pdf"
            rc = main([str(bad_jpg), "--engine", eng, "-o", str(out_pdf)])
            assert rc == 1, f"{eng} should exit 1 for {bad_jpg.name}, got {rc}"
            err = capsys.readouterr().err
            assert bad_jpg.name in err, f"{eng} stderr should name {bad_jpg.name}: {err!r}"
            assert not out_pdf.exists()


def test_cli_single_file_default_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    img = make_rgb_image(tmp_path / "portrait_shot.png", (150, 300))

    rc = main([str(img)])
    assert rc == 0
    out_str = capsys.readouterr().out
    assert "engine=python" in out_str
    assert "pages=1" in out_str

    expected_pdf = tmp_path / "portrait_shot.pdf"
    assert expected_pdf.exists()
    reader = read_pdf_strict(expected_pdf)
    assert len(reader.pages) == 1
    mb = reader.pages[0].mediabox
    assert abs(float(mb.width) - 72.0) <= 1.0
    assert abs(float(mb.height) - 144.0) <= 1.0


def test_cli_multi_files_and_out_flag(tmp_path: Path) -> None:
    png = make_rgba_image(tmp_path / "alpha.png", (150, 100))
    jpg = make_rgb_image(tmp_path / "photo.jpg", (200, 100), fmt="JPEG")
    webp = make_rgb_image(tmp_path / "graphic.webp", (300, 150), fmt="WEBP")
    out_pdf = tmp_path / "combined.pdf"

    rc = main([str(png), str(jpg), str(webp), "-o", str(out_pdf)])
    assert rc == 0

    reader = read_pdf_strict(out_pdf)
    assert len(reader.pages) == 3

    expected_sizes = [(72.0, 48.0), (96.0, 48.0), (144.0, 72.0)]
    for page, (ew, eh) in zip(reader.pages, expected_sizes):
        assert abs(float(page.mediabox.width) - ew) <= 1.0
        assert abs(float(page.mediabox.height) - eh) <= 1.0

    # Verify transparent left side of RGBA PNG was composited onto white, not black.
    page0_img = Image.open(io.BytesIO(reader.pages[0].images[0].data)).convert("RGB")
    r, g, b = page0_img.getpixel((5, 5))
    assert (r, g, b) == (255, 255, 255), f"expected white alpha matte, got {(r, g, b)}"


def test_cli_folder_natural_sort(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "album"
    folder.mkdir()
    make_rgb_image(folder / "img1.png", (100, 100))
    make_rgb_image(folder / "img2.png", (200, 100))
    make_rgb_image(folder / "img10.png", (300, 100))
    (folder / "readme.txt").write_text("ignored", encoding="utf-8")

    out_pdf = tmp_path / "sorted.pdf"
    rc = main([str(folder), "-o", str(out_pdf)])
    assert rc == 0

    captured = capsys.readouterr()
    assert "ignored 1 unsupported file" in captured.err
    assert "ignored" not in captured.out

    reader = read_pdf_strict(out_pdf)
    assert len(reader.pages) == 3
    widths = [round(float(p.mediabox.width)) for p in reader.pages]
    assert widths == [48, 96, 144]


def test_cli_recursive_flag(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    sub = root / "nested"
    sub.mkdir(parents=True)
    make_rgb_image(root / "top.png", (100, 100))
    make_rgb_image(sub / "deep.png", (200, 100))

    out_non_rec = tmp_path / "nonrec.pdf"
    assert main([str(root), "-o", str(out_non_rec)]) == 0
    assert len(read_pdf_strict(out_non_rec).pages) == 1

    out_rec = tmp_path / "rec.pdf"
    assert main([str(root), "-r", "-o", str(out_rec)]) == 0
    assert len(read_pdf_strict(out_rec).pages) == 2


def test_cli_rust_20_images_e2e(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "batch20"
    folder.mkdir()
    expected_widths_pt: list[float] = []
    for i in range(1, 21):
        w_px = 100 + i * 10
        h_px = 100
        ext = "png" if i % 3 == 0 else ("webp" if i % 3 == 1 else "jpg")
        fmt = {"png": "PNG", "webp": "WEBP", "jpg": "JPEG"}[ext]
        make_rgb_image(folder / f"img_{i}.{ext}", (w_px, h_px), fmt=fmt)
        expected_widths_pt.append(w_px * 72.0 / 150.0)

    out_pdf = tmp_path / "rust20.pdf"
    rc = main([str(folder), "-o", str(out_pdf)])
    assert rc == 0

    out_text = capsys.readouterr().out
    assert "engine=rust" in out_text
    assert "pages=20" in out_text

    reader = read_pdf_strict(out_pdf)
    assert len(reader.pages) == 20
    for page, ew in zip(reader.pages, expected_widths_pt):
        assert abs(float(page.mediabox.width) - ew) <= 1.0
        assert abs(float(page.mediabox.height) - 48.0) <= 1.0


@_SKIP_DOCS
def test_cli_docs_md_html_docx(tmp_path: Path) -> None:
    md = make_sample_markdown(tmp_path / "a.md", marker="MD_ALPHA_99")
    html = make_sample_html(tmp_path / "b.html", marker="HTML_BETA_88")
    docx = make_sample_docx(tmp_path / "c.docx", marker="DOCX_GAMMA_77")

    for doc_path, expected_tokens in (
        (md, ["MD_ALPHA_99", "Val1", "x = 42"]),
        (html, ["HTML_BETA_88", "Body paragraph text"]),
        (docx, ["DOCX_GAMMA_77", "bold-text", "italic-text", "Bullet item one", "Cell2"]),
    ):
        out_pdf = tmp_path / f"{doc_path.stem}_out.pdf"
        rc = main([str(doc_path), "-o", str(out_pdf)])
        assert rc == 0
        reader = read_pdf_strict(out_pdf)
        assert len(reader.pages) >= 1
        full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        for token in expected_tokens:
            assert token in full_text, f"missing '{token}' in rendered {doc_path.name}"


@_SKIP_DOCS
def test_default_md_weasyprint_defaults(tmp_path: Path) -> None:
    md = make_sample_markdown(tmp_path / "default_layout.md", marker="DEFAULT_A4_CHECK")
    out_pdf = tmp_path / "default_layout.pdf"

    rc = main([str(md), "-o", str(out_pdf)])
    assert rc == 0

    reader = read_pdf_strict(out_pdf)
    page = reader.pages[0]
    # Assert WeasyPrint default A4 page size strictly (no Letter fallback).
    assert abs(float(page.mediabox.width) - PAGE_SIZE_A4_PT[0]) <= 1.0
    assert abs(float(page.mediabox.height) - PAGE_SIZE_A4_PT[1]) <= 1.0

    # Verify non-zero margins: extracted text positions must be inset from page edges.
    xs: list[float] = []
    ys: list[float] = []

    def visitor(text: str, _cm, tm, _font_dict, _font_size) -> None:
        if text.strip():
            xs.append(float(tm[4]))
            ys.append(float(tm[5]))

    page.extract_text(visitor_text=visitor)
    assert xs and ys, "expected text coordinates on rendered markdown page"
    assert min(xs) > 20.0, f"expected non-zero left margin, got min x={min(xs)}"
    assert max(ys) < PAGE_SIZE_A4_PT[1] - 20.0, (
        f"expected non-zero top margin, got max y={max(ys)}"
    )


@_SKIP_DOCS
def test_cli_mixed_images_and_docs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    img1 = make_rgb_image(tmp_path / "cover.png", (150, 100))
    md = make_sample_markdown(tmp_path / "middle.md", marker="MIXED_MD_TOKEN")
    img2 = make_rgb_image(tmp_path / "divider.jpg", (300, 150), fmt="JPEG")
    docx = make_sample_docx(tmp_path / "end.docx", marker="MIXED_DOCX_TOKEN")

    out_pdf = tmp_path / "mixed.pdf"
    rc = main([str(img1), str(md), str(img2), str(docx), "-o", str(out_pdf)])
    assert rc == 0
    assert "engine=python" in capsys.readouterr().out

    reader = read_pdf_strict(out_pdf)
    assert len(reader.pages) == 4
    # Page 0: cover.png (150x100 @ 150 DPI -> 72x48 pt)
    assert abs(float(reader.pages[0].mediabox.width) - 72.0) <= 1.0
    assert abs(float(reader.pages[0].mediabox.height) - 48.0) <= 1.0
    # Page 1: middle.md
    assert "MIXED_MD_TOKEN" in (reader.pages[1].extract_text() or "")
    # Page 2: divider.jpg (300x150 @ 150 DPI -> 144x72 pt)
    assert abs(float(reader.pages[2].mediabox.width) - 144.0) <= 1.0
    assert abs(float(reader.pages[2].mediabox.height) - 72.0) <= 1.0
    # Page 3: end.docx
    assert "MIXED_DOCX_TOKEN" in (reader.pages[3].extract_text() or "")


def test_lazy_native_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import smartpdf

    # Block smartpdf._native cleanly both in sys.modules and attribute cache.
    monkeypatch.setitem(sys.modules, "smartpdf._native", None)
    if hasattr(smartpdf, "_native"):
        monkeypatch.delattr(smartpdf, "_native")

    img = make_rgb_image(tmp_path / "one.png", (100, 100))
    py_out = tmp_path / "py_ok.pdf"
    assert main([str(img), "--engine", "python", "-o", str(py_out)]) == 0
    assert len(read_pdf_strict(py_out).pages) == 1
    capsys.readouterr()

    # Forced rust -> exit 1 with clear stderr message
    rc_rust = main([str(img), "--engine", "rust", "-o", str(tmp_path / "rust_fail.pdf")])
    assert rc_rust == 1
    assert "_native" in capsys.readouterr().err

    # Auto mode hitting 20-image Rust threshold -> exit 1 with clear stderr message
    folder = tmp_path / "twenty"
    folder.mkdir()
    for i in range(20):
        make_rgb_image(folder / f"p{i}.png", (40, 40))
    rc_auto = main([str(folder), "-o", str(tmp_path / "auto_fail.pdf")])
    assert rc_auto == 1
    assert "_native" in capsys.readouterr().err


def test_python_images_no_weasyprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Block weasyprint in-process to prove image-only Python path never imports it.
    monkeypatch.setitem(sys.modules, "weasyprint", None)

    img1 = make_rgb_image(tmp_path / "a.png", (120, 80))
    img2 = make_rgb_image(tmp_path / "b.png", (160, 80))
    out_pdf = tmp_path / "no_wp.pdf"

    rc = main([str(img1), str(img2), "--engine", "python", "-o", str(out_pdf)])
    assert rc == 0
    reader = read_pdf_strict(out_pdf)
    assert len(reader.pages) == 2


def test_exif_orientation_both_engines(tmp_path: Path) -> None:
    rotated_jpg = make_exif_jpeg(tmp_path / "rot6.jpg", size=(200, 100), orientation=6)

    for eng in ("rust", "python"):
        out_pdf = tmp_path / f"rot6_{eng}.pdf"
        rc = main([str(rotated_jpg), "--engine", eng, "-o", str(out_pdf)])
        assert rc == 0
        reader = read_pdf_strict(out_pdf)
        mb = reader.pages[0].mediabox
        # 200x100 rotated 90 deg -> 100x200 px -> 48x96 pt at 150 DPI
        assert abs(float(mb.width) - 48.0) <= 1.0, f"{eng}: width={mb.width}"
        assert abs(float(mb.height) - 96.0) <= 1.0, f"{eng}: height={mb.height}"


def test_exif_tag_zero_no_crash(tmp_path: Path) -> None:
    for invalid_tag in (0, 9):
        jpg = make_exif_jpeg(
            tmp_path / f"invalid_orient_{invalid_tag}.jpg",
            size=(200, 100),
            orientation=invalid_tag,
        )
        for eng in ("rust", "python"):
            out_pdf = tmp_path / f"tag{invalid_tag}_{eng}.pdf"
            rc = main([str(jpg), "--engine", eng, "-o", str(out_pdf)])
            assert rc == 0
            mb = read_pdf_strict(out_pdf).pages[0].mediabox
            # Treated as identity: 200x100 px -> 96x48 pt at 150 DPI
            assert abs(float(mb.width) - 96.0) <= 1.0
            assert abs(float(mb.height) - 48.0) <= 1.0


def test_rust_jpeg_passthrough_and_fallback(tmp_path: Path) -> None:
    src_jpg = make_rgb_image(tmp_path / "orig.jpg", size=(200, 100), fmt="JPEG")
    src_sha256 = hashlib.sha256(src_jpg.read_bytes()).hexdigest()

    # Passthrough must hold under both fit and a4 + margin (scaling is PDF geometry).
    for label, extra_args in (
        ("fit", []),
        ("a4_margin", ["--page-size", "a4", "--margin", "10"]),
    ):
        out_pdf = tmp_path / f"passthrough_{label}.pdf"
        rc = main([str(src_jpg), "--engine", "rust", *extra_args, "-o", str(out_pdf)])
        assert rc == 0
        reader = read_pdf_strict(out_pdf)
        xobj = reader.pages[0]["/Resources"]["/XObject"]["/Im0"].get_object()
        assert str(xobj["/Filter"]) == "/DCTDecode"
        embedded_sha256 = hashlib.sha256(xobj.get_data()).hexdigest()
        assert embedded_sha256 == src_sha256, f"JPEG bytes were modified under {label}"

    # Orientation=6 JPEG must fall back to /FlateDecode with swapped dimensions.
    rot_jpg = make_exif_jpeg(tmp_path / "rot6_fb.jpg", size=(200, 100), orientation=6)
    fb_pdf = tmp_path / "fallback_rot6.pdf"
    rc = main([str(rot_jpg), "--engine", "rust", "-o", str(fb_pdf)])
    assert rc == 0
    fb_reader = read_pdf_strict(fb_pdf)
    fb_xobj = fb_reader.pages[0]["/Resources"]["/XObject"]["/Im0"].get_object()
    assert str(fb_xobj["/Filter"]) == "/FlateDecode"
    assert int(fb_xobj["/Width"]) == 100
    assert int(fb_xobj["/Height"]) == 200


def _parse_rust_cm_and_clip(page) -> tuple[tuple[float, float, float, float], bool]:
    content = page.get_contents().get_data().decode("latin1")
    has_clip = bool(re.search(r"re\s+W\s+n", content))
    match = re.search(
        r"([-0-9.]+)\s+0\s+0\s+([-0-9.]+)\s+([-0-9.]+)\s+([-0-9.]+)\s+cm",
        content,
    )
    assert match is not None, f"missing CTM cm operator in stream: {content!r}"
    w, h, x, y = (float(match.group(i)) for i in (1, 2, 3, 4))
    return (x, y, w, h), has_clip


def _non_white_bbox_px(img: Image.Image) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) pixel bounds of non-white content."""
    rgb = img.convert("RGB")
    # Threshold at 200 to ignore minor JPEG DCT ringing (~235-255) in Pillow PDF output.
    mask = rgb.point(lambda v: 0 if v >= 200 else 255).convert("L")
    bbox = mask.getbbox()
    assert bbox is not None, "rendered canvas contained no non-white pixels"
    return bbox


def test_page_size_margin_fit_e2e(tmp_path: Path) -> None:
    # Solid blue fixture with NO white edge pixels so bounding-box check is exact.
    solid_blue = make_rgb_image(
        tmp_path / "blue_200x100.png", size=(200, 100), color=(20, 60, 200)
    )
    margin_mm = 10.0
    margin_pt = margin_mm * MM_TO_PT

    # 1. Verify A4 + margin 10 across contain, cover, stretch in BOTH engines.
    for fit_mode in ("contain", "cover", "stretch"):
        exp_x, exp_y, exp_w, exp_h = place(
            (200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, fit_mode
        )

        # Rust engine: verify MediaBox, clip operator, and exact cm operands.
        rust_pdf = tmp_path / f"rust_a4_{fit_mode}.pdf"
        assert (
            main(
                [
                    str(solid_blue),
                    "--engine",
                    "rust",
                    "--page-size",
                    "a4",
                    "--margin",
                    str(margin_mm),
                    "--fit",
                    fit_mode,
                    "-o",
                    str(rust_pdf),
                ]
            )
            == 0
        )
        rust_page = read_pdf_strict(rust_pdf).pages[0]
        assert abs(float(rust_page.mediabox.width) - PAGE_SIZE_A4_PT[0]) <= 1.0
        assert abs(float(rust_page.mediabox.height) - PAGE_SIZE_A4_PT[1]) <= 1.0
        (rx, ry, rw, rh), has_clip = _parse_rust_cm_and_clip(rust_page)
        assert has_clip
        assert abs(rx - exp_x) <= 0.05
        assert abs(ry - exp_y) <= 0.05
        assert abs(rw - exp_w) <= 0.05
        assert abs(rh - exp_h) <= 0.05

        # Python engine: verify MediaBox and rendered non-white bounding box (±1 px).
        py_pdf = tmp_path / f"py_a4_{fit_mode}.pdf"
        assert (
            main(
                [
                    str(solid_blue),
                    "--engine",
                    "python",
                    "--page-size",
                    "a4",
                    "--margin",
                    str(margin_mm),
                    "--fit",
                    fit_mode,
                    "-o",
                    str(py_pdf),
                ]
            )
            == 0
        )
        py_page = read_pdf_strict(py_pdf).pages[0]
        assert abs(float(py_page.mediabox.width) - PAGE_SIZE_A4_PT[0]) <= 1.0
        assert abs(float(py_page.mediabox.height) - PAGE_SIZE_A4_PT[1]) <= 1.0

        canvas_img = Image.open(io.BytesIO(py_page.images[0].data))
        assert canvas_img.size == PAGE_CANVAS_A4_PX
        left, top, right, bottom = _non_white_bbox_px(canvas_img)

        sx = PAGE_CANVAS_A4_PX[0] / PAGE_SIZE_A4_PT[0]
        sy = PAGE_CANVAS_A4_PX[1] / PAGE_SIZE_A4_PT[1]
        if fit_mode == "cover":
            # Cover is clipped to the printable area inside margins.
            exp_left = round(margin_pt * sx)
            exp_top = round(margin_pt * sy)
            exp_right = PAGE_CANVAS_A4_PX[0] - exp_left
            exp_bottom = PAGE_CANVAS_A4_PX[1] - exp_top
        else:
            exp_left = round(exp_x * sx)
            exp_top = round((PAGE_SIZE_A4_PT[1] - (exp_y + exp_h)) * sy)
            exp_right = exp_left + round(exp_w * sx)
            exp_bottom = exp_top + round(exp_h * sy)

        assert abs(left - exp_left) <= 1, f"{fit_mode}: left={left}, exp={exp_left}"
        assert abs(top - exp_top) <= 1, f"{fit_mode}: top={top}, exp={exp_top}"
        assert abs(right - exp_right) <= 1, f"{fit_mode}: right={right}, exp={exp_right}"
        assert abs(bottom - exp_bottom) <= 1, (
            f"{fit_mode}: bottom={bottom}, exp={exp_bottom}"
        )

    # 2. Verify Letter MediaBox parity between both engines.
    for eng in ("rust", "python"):
        letter_pdf = tmp_path / f"{eng}_letter.pdf"
        assert (
            main(
                [
                    str(solid_blue),
                    "--engine",
                    eng,
                    "--page-size",
                    "letter",
                    "-o",
                    str(letter_pdf),
                ]
            )
            == 0
        )
        mb = read_pdf_strict(letter_pdf).pages[0].mediabox
        assert abs(float(mb.width) - PAGE_SIZE_LETTER_PT[0]) <= 1.0
        assert abs(float(mb.height) - PAGE_SIZE_LETTER_PT[1]) <= 1.0

    # 3. Verify fit + --margin 10 expands MediaBox by 2 * 10mm (+56.69 pt) in both engines.
    for eng in ("rust", "python"):
        fit_m_pdf = tmp_path / f"{eng}_fit_m10.pdf"
        assert (
            main(
                [
                    str(solid_blue),
                    "--engine",
                    eng,
                    "--page-size",
                    "fit",
                    "--margin",
                    "10",
                    "-o",
                    str(fit_m_pdf),
                ]
            )
            == 0
        )
        mb = read_pdf_strict(fit_m_pdf).pages[0].mediabox
        assert abs(float(mb.width) - (96.0 + 2.0 * margin_pt)) <= 1.0
        assert abs(float(mb.height) - (48.0 + 2.0 * margin_pt)) <= 1.0

    # 4. Verify explicit --page-size letter --margin 15 applies @page CSS to .md docs.
    if weasyprint_available():
        md = make_sample_markdown(tmp_path / "letter_doc.md", marker="LETTER_MD_CHECK")
        md_pdf = tmp_path / "letter_doc.pdf"
        assert (
            main(
                [
                    str(md),
                    "--page-size",
                    "letter",
                    "--margin",
                    "15",
                    "-o",
                    str(md_pdf),
                ]
            )
            == 0
        )
        mb = read_pdf_strict(md_pdf).pages[0].mediabox
        assert abs(float(mb.width) - PAGE_SIZE_LETTER_PT[0]) <= 1.0
        assert abs(float(mb.height) - PAGE_SIZE_LETTER_PT[1]) <= 1.0


def test_cli_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "drydir"
    folder.mkdir()
    make_rgb_image(folder / "img1.png", (60, 60))
    make_rgb_image(folder / "img10.png", (60, 60))
    make_rgb_image(folder / "img2.png", (60, 60))
    (folder / "skip.txt").write_text("x", encoding="utf-8")

    out_pdf = tmp_path / "must_not_exist.pdf"
    rc = main([str(folder), "--dry-run", "-o", str(out_pdf)])
    assert rc == 0
    assert not out_pdf.exists()

    out_text = capsys.readouterr().out
    assert "engine=python" in out_text
    assert "img1.png" in out_text
    assert "img2.png" in out_text
    assert "img10.png" in out_text
    assert out_text.index("img1.png") < out_text.index("img2.png") < out_text.index("img10.png")
    assert "skip.txt" in out_text


def test_cli_json_and_dry_run_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "jsondir"
    folder.mkdir()
    make_rgb_image(folder / "img1.png", (50, 50))
    make_rgb_image(folder / "img2.png", (50, 50))
    make_rgb_image(folder / "img10.png", (50, 50))
    (folder / "note1.txt").write_text("a", encoding="utf-8")
    (folder / "note2.txt").write_text("b", encoding="utf-8")
    (folder / "note10.txt").write_text("c", encoding="utf-8")

    # Regular run with --json on folder containing unsupported .txt files.
    out_pdf = tmp_path / "json_out.pdf"
    rc = main([str(folder), "--json", "-o", str(out_pdf)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "ignored 3 unsupported" in captured.err
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert set(data.keys()) == {
        "engine",
        "reason",
        "files",
        "pages",
        "time_ms",
        "output",
        "bytes",
    }
    assert data["engine"] == "python"
    assert data["files"] == 3
    assert data["pages"] == 3
    assert isinstance(data["time_ms"], int)
    assert data["output"] == str(out_pdf)
    assert data["bytes"] == out_pdf.stat().st_size

    # --dry-run --json: writes no file, pages==0, bytes==0, natural order for inputs & ignored.
    dry_pdf = tmp_path / "dry_json_no_file.pdf"
    rc_dry = main([str(folder), "--dry-run", "--json", "-o", str(dry_pdf)])
    assert rc_dry == 0
    assert not dry_pdf.exists()
    dry_captured = capsys.readouterr()
    dry_data = json.loads(dry_captured.out.strip())
    assert dry_data["pages"] == 0
    assert dry_data["bytes"] == 0
    input_names = [Path(item["path"]).name for item in dry_data["inputs"]]
    assert input_names == ["img1.png", "img2.png", "img10.png"]
    assert all(item["bytes"] > 0 for item in dry_data["inputs"])
    ignored_names = [Path(p).name for p in dry_data["ignored"]]
    assert ignored_names == ["note1.txt", "note2.txt", "note10.txt"]


def test_pdf_metadata_both_engines(tmp_path: Path) -> None:
    img = make_rgb_image(tmp_path / "meta.png", (100, 100))

    # Default metadata: /Author unset, /Producer == "smartpdf 0.1.0".
    for eng in ("rust", "python"):
        default_pdf = tmp_path / f"meta_default_{eng}.pdf"
        assert main([str(img), "--engine", eng, "-o", str(default_pdf)]) == 0
        meta = read_pdf_strict(default_pdf).metadata
        assert meta is not None
        assert meta.get("/Producer") == DEFAULT_PRODUCER
        assert "/Author" not in meta or meta.get("/Author") in (None, "")

        # Explicit --title and --author.
        tagged_pdf = tmp_path / f"meta_tagged_{eng}.pdf"
        assert (
            main(
                [
                    str(img),
                    "--engine",
                    eng,
                    "--title",
                    "Project Report",
                    "--author",
                    "QA Team",
                    "-o",
                    str(tagged_pdf),
                ]
            )
            == 0
        )
        tmeta = read_pdf_strict(tagged_pdf).metadata
        assert tmeta is not None
        assert tmeta.get("/Title") == "Project Report"
        assert tmeta.get("/Author") == "QA Team"
        assert tmeta.get("/Producer") == DEFAULT_PRODUCER

    # Also verify metadata on documents.
    if weasyprint_available():
        md = make_sample_markdown(tmp_path / "meta_doc.md")
        doc_default = tmp_path / "meta_doc_default.pdf"
        assert main([str(md), "-o", str(doc_default)]) == 0
        dmeta = read_pdf_strict(doc_default).metadata
        assert dmeta is not None
        assert dmeta.get("/Producer") == DEFAULT_PRODUCER
        assert "/Author" not in dmeta or dmeta.get("/Author") in (None, "")

        doc_tagged = tmp_path / "meta_doc_tagged.pdf"
        assert (
            main(
                [
                    str(md),
                    "--title",
                    "Doc Title",
                    "--author",
                    "Doc Author",
                    "-o",
                    str(doc_tagged),
                ]
            )
            == 0
        )
        dtmeta = read_pdf_strict(doc_tagged).metadata
        assert dtmeta is not None
        assert dtmeta.get("/Title") == "Doc Title"
        assert dtmeta.get("/Author") == "Doc Author"
        assert dtmeta.get("/Producer") == DEFAULT_PRODUCER


def test_docx_numbered_vs_bullet_lists(tmp_path: Path) -> None:
    from docx import Document as DocxDocument
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    from smartpdf.docs import docx_to_html

    doc = DocxDocument()
    doc.add_paragraph("Bullet one", style="List Bullet")
    doc.add_paragraph("Bullet two", style="List Bullet")
    doc.add_paragraph("Number one", style="List Number")
    doc.add_paragraph("Number two", style="List Number")

    # Find an existing decimal numId and bullet numId in numbering.xml to test
    # Normal-styled paragraphs carrying explicit <w:numPr>.
    numbering_elm = doc.part.numbering_part.element
    abs_fmt: dict[str, str] = {}
    for ab in numbering_elm.findall(qn("w:abstractNum")):
        aid = ab.get(qn("w:abstractNumId"))
        lvl0 = ab.find(qn("w:lvl"))
        nf = lvl0.find(qn("w:numFmt")) if lvl0 is not None else None
        if aid is not None and nf is not None and nf.get(qn("w:val")):
            abs_fmt[aid] = nf.get(qn("w:val"))

    decimal_num_id = None
    bullet_num_id = None
    for num in numbering_elm.findall(qn("w:num")):
        nid = num.get(qn("w:numId"))
        aref = num.find(qn("w:abstractNumId"))
        if nid is None or aref is None:
            continue
        fmt = abs_fmt.get(aref.get(qn("w:val"), ""))
        if fmt == "decimal" and decimal_num_id is None:
            decimal_num_id = nid
        elif fmt == "bullet" and bullet_num_id is None:
            bullet_num_id = nid

    assert decimal_num_id is not None and bullet_num_id is not None

    def add_numpr_para(text: str, num_id: str) -> None:
        p = doc.add_paragraph(text)
        ppr = p._p.get_or_add_pPr()
        numpr = OxmlElement("w:numPr")
        ilvl = OxmlElement("w:ilvl")
        ilvl.set(qn("w:val"), "0")
        nid_el = OxmlElement("w:numId")
        nid_el.set(qn("w:val"), num_id)
        numpr.append(ilvl)
        numpr.append(nid_el)
        ppr.append(numpr)

    add_numpr_para("Raw decimal item", decimal_num_id)
    add_numpr_para("Raw bullet item", bullet_num_id)

    docx_path = tmp_path / "lists.docx"
    doc.save(str(docx_path))

    rendered = docx_to_html(docx_path)
    assert "<ul>\n<li>Bullet one</li>\n<li>Bullet two</li>\n</ul>" in rendered
    assert "<ol>\n<li>Number one</li>\n<li>Number two</li>\n<li>Raw decimal item</li>\n</ol>" in rendered
    assert "<ul>\n<li>Raw bullet item</li>\n</ul>" in rendered


@_SKIP_DOCS
def test_pdf_metadata_mixed_run(tmp_path: Path) -> None:
    img = make_rgb_image(tmp_path / "mix_cover.png", (150, 100))
    md = make_sample_markdown(tmp_path / "mix_notes.md", marker="MIX_META_MD")
    docx = make_sample_docx(tmp_path / "mix_appendix.docx", marker="MIX_META_DOCX")

    default_pdf = tmp_path / "mixed_meta_default.pdf"
    assert main([str(img), str(md), str(docx), "-o", str(default_pdf)]) == 0
    default_reader = read_pdf_strict(default_pdf)
    assert len(default_reader.pages) == 3
    dmeta = default_reader.metadata
    assert dmeta is not None
    assert dmeta.get("/Producer") == DEFAULT_PRODUCER
    assert "/Author" not in dmeta or dmeta.get("/Author") in (None, "")

    tagged_pdf = tmp_path / "mixed_meta_tagged.pdf"
    assert (
        main(
            [
                str(img),
                str(md),
                str(docx),
                "--title",
                "Mixed Report",
                "--author",
                "Release Team",
                "-o",
                str(tagged_pdf),
            ]
        )
        == 0
    )
    tagged_reader = read_pdf_strict(tagged_pdf)
    assert len(tagged_reader.pages) == 3
    tmeta = tagged_reader.metadata
    assert tmeta is not None
    assert tmeta.get("/Title") == "Mixed Report"
    assert tmeta.get("/Author") == "Release Team"
    assert tmeta.get("/Producer") == DEFAULT_PRODUCER


def test_cli_quiet_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "quietdir"
    folder.mkdir()
    make_rgb_image(folder / "a.png", (80, 80))
    (folder / "ignore.txt").write_text("ignored", encoding="utf-8")

    # -q alone: valid PDF, empty stdout, suppresses non-error stderr warnings.
    out_q = tmp_path / "quiet.pdf"
    rc = main([str(folder), "-q", "-o", str(out_q)])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert len(read_pdf_strict(out_q).pages) == 1

    # -q --json: still emits single-line valid JSON on stdout while suppressing warnings.
    out_qj = tmp_path / "quiet_json.pdf"
    rc_qj = main([str(folder), "-q", "--json", "-o", str(out_qj)])
    assert rc_qj == 0
    qj_cap = capsys.readouterr()
    assert qj_cap.err == ""
    parsed = json.loads(qj_cap.out.strip())
    assert parsed["pages"] == 1
    assert parsed["engine"] == "python"

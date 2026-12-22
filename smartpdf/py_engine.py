"""Python rendering engine for smartpdf (Pillow for images, lazy WeasyPrint for docs)."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sys
from typing import Sequence

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter

from smartpdf import DEFAULT_PRODUCER
from smartpdf.docs import build_page_css, load_document_source
from smartpdf.router import classify_extension

DEFAULT_DPI: int = 150
PDF_POINTS_PER_INCH: float = 72.0
MM_TO_PT: float = 72.0 / 25.4

PAGE_SIZE_A4_PT: tuple[float, float] = (595.28, 841.89)
PAGE_SIZE_LETTER_PT: tuple[float, float] = (612.0, 792.0)

# Canvas pixel dimensions at 150 DPI matching A4 and Letter MediaBox sizes.
PAGE_CANVAS_A4_PX: tuple[int, int] = (1240, 1754)
PAGE_CANVAS_LETTER_PX: tuple[int, int] = (1275, 1650)

_EXIF_ORIENTATION_TAG = 0x0112

# Pillow modes that carry an alpha channel (premultiplied variants included).
_ALPHA_MODES: frozenset[str] = frozenset({"RGBA", "LA", "PA", "RGBa", "La"})

# High bit-depth single-channel modes (e.g. 16-bit grayscale PNG). Pillow's
# plain ``convert("RGB")`` clips these at 255 instead of scaling, which renders
# almost every pixel white.
_HIGH_BIT_GRAY_MODES: frozenset[str] = frozenset({"I", "I;16", "I;16L", "I;16B", "I;16N"})


def place(
    img_px: tuple[float, float],
    page_pt: tuple[float, float],
    margin_pt: float,
    fit: str = "contain",
) -> tuple[float, float, float, float]:
    """Compute centered placement ``(x, y, w, h)`` in PDF points (bottom-left origin).

    Matches the Rust ``place()`` helper so both engines share identical page geometry.
    """
    img_w, img_h = float(img_px[0]), float(img_px[1])
    page_w, page_h = float(page_pt[0]), float(page_pt[1])
    avail_w = page_w - 2.0 * margin_pt
    avail_h = page_h - 2.0 * margin_pt
    mode = fit.lower()

    if mode == "contain":
        scale = min(avail_w / img_w, avail_h / img_h)
        w = img_w * scale
        h = img_h * scale
        x = margin_pt + (avail_w - w) / 2.0
        y = margin_pt + (avail_h - h) / 2.0
        return (x, y, w, h)

    if mode == "cover":
        scale = max(avail_w / img_w, avail_h / img_h)
        w = img_w * scale
        h = img_h * scale
        x = margin_pt + (avail_w - w) / 2.0
        y = margin_pt + (avail_h - h) / 2.0
        return (x, y, w, h)

    if mode == "stretch":
        return (margin_pt, margin_pt, avail_w, avail_h)

    raise ValueError(f"invalid fit mode '{fit}': expected 'contain', 'cover', or 'stretch'")


def _fixed_page_pt(page_size: str) -> tuple[float, float] | None:
    lower = page_size.lower()
    if lower == "a4":
        return PAGE_SIZE_A4_PT
    if lower == "letter":
        return PAGE_SIZE_LETTER_PT
    if lower == "fit":
        return None
    raise ValueError(f"invalid page_size '{page_size}': expected 'fit', 'a4', or 'letter'")


def _fixed_canvas_px(page_size: str, dpi: int) -> tuple[int, int]:
    lower = page_size.lower()
    if dpi == DEFAULT_DPI:
        if lower == "a4":
            return PAGE_CANVAS_A4_PX
        if lower == "letter":
            return PAGE_CANVAS_LETTER_PX
    page_pt = _fixed_page_pt(page_size)
    assert page_pt is not None
    pt_to_px = dpi / PDF_POINTS_PER_INCH
    return (round(page_pt[0] * pt_to_px), round(page_pt[1] * pt_to_px))


def _check_jpeg_stream_complete(data: bytes, path: Path) -> None:
    """Reject truncated or structurally incomplete JPEG streams before Pillow's lenient libjpeg decode."""
    if not data.startswith(b"\xff\xd8"):
        return

    n = len(data)
    pos = 2
    has_sos = False
    while pos < n:
        if data[pos] != 0xFF:
            raise RuntimeError(f"failed to open image '{path}': malformed JPEG marker stream")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise RuntimeError(f"failed to open image '{path}': truncated JPEG marker")
        marker = data[pos]
        pos += 1

        if marker == 0xD9:  # EOI before SOS
            raise RuntimeError(f"failed to open image '{path}': JPEG missing scan data")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            raise RuntimeError(f"failed to open image '{path}': truncated JPEG segment header")
        seg_len = int.from_bytes(data[pos : pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            raise RuntimeError(f"failed to open image '{path}': truncated JPEG segment")
        pos += seg_len

        if marker == 0xDA:  # SOS
            has_sos = True
            # Scan entropy-coded data (and any subsequent progressive scans) for EOI.
            while pos < n:
                idx = data.find(b"\xff", pos)
                if idx == -1 or idx + 1 >= n:
                    raise RuntimeError(f"failed to open image '{path}': truncated JPEG scan (missing EOI)")
                nxt = data[idx + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    pos = idx + 2
                    continue
                pos = idx
                while pos < n and data[pos] == 0xFF:
                    pos += 1
                if pos >= n:
                    raise RuntimeError(f"failed to open image '{path}': truncated JPEG scan (missing EOI)")
                m = data[pos]
                pos += 1
                if m == 0xD9:
                    return
                if m == 0x00 or 0xD0 <= m <= 0xD7:
                    continue
                if pos + 2 > n:
                    raise RuntimeError(f"failed to open image '{path}': truncated JPEG segment after scan")
                seg_len = int.from_bytes(data[pos : pos + 2], "big")
                if seg_len < 2 or pos + seg_len > n:
                    raise RuntimeError(f"failed to open image '{path}': truncated JPEG segment after scan")
                pos += seg_len
            break

    if not has_sos:
        raise RuntimeError(f"failed to open image '{path}': truncated or incomplete JPEG (missing SOS)")
    raise RuntimeError(f"failed to open image '{path}': truncated JPEG (missing EOI)")


def _gray16_to_l(img: Image.Image) -> Image.Image:
    """Scale a 16-bit (``I;16*``/``I``) grayscale image down to 8-bit ``L``.

    Matches the Rust ``image`` crate, which maps 0..65535 onto 0..255.
    """
    as_int = img if img.mode == "I" else img.convert("I")
    return as_int.point(lambda v: v * (1.0 / 257.0) + 0.5).convert("L")


def _load_image_rgb(path: Path) -> Image.Image:
    """Open an image, apply JPEG-only EXIF orientation, and composite alpha on white."""
    is_jpeg = path.suffix.lower() in {".jpg", ".jpeg"}
    source: Path | io.BytesIO = path
    if is_jpeg:
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"failed to read image '{path}': {exc}") from exc
        _check_jpeg_stream_complete(raw_bytes, path)
        # Decode the exact bytes that were validated (single read, no TOCTOU).
        source = io.BytesIO(raw_bytes)

    try:
        with Image.open(source) as raw:
            raw.load()
            img = raw.copy()
    except Exception as exc:
        raise RuntimeError(f"failed to open image '{path}': {exc}") from exc

    # Apply EXIF orientation for JPEG only (parity with Rust engine).
    if is_jpeg:
        orient = None
        try:
            exif = img.getexif()
            if exif:
                orient = exif.get(_EXIF_ORIENTATION_TAG)
        except Exception:
            orient = None
        # Only valid non-identity orientations 2..=8 are transposed; 0 or >8 are no-ops.
        if isinstance(orient, int) and 2 <= orient <= 8:
            img = ImageOps.exif_transpose(img)

    if img.mode in _HIGH_BIT_GRAY_MODES:
        img = _gray16_to_l(img)

    # Alpha channels and tRNS color keys (palette, grayscale, or RGB PNGs) are
    # all matted onto white, matching the Rust engine.
    has_alpha = img.mode in _ALPHA_MODES or "transparency" in img.info
    if has_alpha:
        rgba = img.convert("RGBA")
        white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
        white_bg.paste(rgba, mask=rgba.getchannel("A"))
        return white_bg

    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _render_image_canvas(
    path: Path,
    dpi: int,
    page_size: str,
    margin_mm: float,
    fit: str,
) -> Image.Image:
    """Render an image onto an RGB page canvas honoring page-size, margin, and fit."""
    img = _load_image_rgb(path)
    margin_pt = margin_mm * MM_TO_PT
    pt_to_px = dpi / PDF_POINTS_PER_INCH
    fixed_pt = _fixed_page_pt(page_size)

    if fixed_pt is None:
        if margin_mm == 0.0:
            return img
        margin_px = round(margin_pt * pt_to_px)
        canvas = Image.new(
            "RGB",
            (img.width + 2 * margin_px, img.height + 2 * margin_px),
            (255, 255, 255),
        )
        canvas.paste(img, (margin_px, margin_px))
        return canvas

    page_w_pt, page_h_pt = fixed_pt
    canvas_w, canvas_h = _fixed_canvas_px(page_size, dpi)
    x_pt, y_pt, w_pt, h_pt = place(
        (float(img.width), float(img.height)),
        (page_w_pt, page_h_pt),
        margin_pt,
        fit,
    )

    # Convert PDF bottom-left coordinates (pt) to Pillow top-left coordinates (px).
    sx = canvas_w / page_w_pt
    sy = canvas_h / page_h_pt
    x0 = round(x_pt * sx)
    y0 = round((page_h_pt - (y_pt + h_pt)) * sy)
    w_px = max(1, round(w_pt * sx))
    h_px = max(1, round(h_pt * sy))

    resized = img.resize((w_px, h_px), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))

    # Clip to printable area inside margins (critical for cover mode).
    clip_left = round(margin_pt * sx)
    clip_top = round(margin_pt * sy)
    clip_right = canvas_w - clip_left
    clip_bottom = canvas_h - clip_top

    dest_left = max(x0, clip_left)
    dest_top = max(y0, clip_top)
    dest_right = min(x0 + w_px, clip_right)
    dest_bottom = min(y0 + h_px, clip_bottom)

    if dest_right > dest_left and dest_bottom > dest_top:
        src_box = (
            dest_left - x0,
            dest_top - y0,
            dest_right - x0,
            dest_bottom - y0,
        )
        canvas.paste(resized.crop(src_box), (dest_left, dest_top))

    return canvas


def _images_to_pdf_bytes(
    image_paths: Sequence[Path],
    dpi: int,
    page_size: str,
    margin_mm: float,
    fit: str,
) -> bytes:
    """Render one or more images to an in-memory PDF via Pillow (no WeasyPrint)."""
    canvases = [
        _render_image_canvas(p, dpi=dpi, page_size=page_size, margin_mm=margin_mm, fit=fit)
        for p in image_paths
    ]
    buf = io.BytesIO()
    first, rest = canvases[0], canvases[1:]
    first.save(
        buf,
        format="PDF",
        resolution=float(dpi),
        save_all=bool(rest),
        append_images=rest,
    )
    return buf.getvalue()


def _render_doc_to_pdf_bytes(
    path: Path,
    page_size: str,
    margin_mm: float | None,
) -> bytes:
    """Render a single rich document (.md/.html/.docx) to PDF bytes using lazy WeasyPrint."""
    # Convert the document first so unreadable/corrupt inputs are reported with
    # their file name even when WeasyPrint itself is unavailable.
    try:
        html_content = load_document_source(path)
    except Exception as exc:
        raise RuntimeError(f"failed to read document '{path}': {exc}") from exc

    weasyprint = _import_weasyprint(path)
    stylesheets = []
    page_css = build_page_css(page_size, margin_mm)
    if page_css is not None:
        stylesheets.append(weasyprint.CSS(string=page_css))

    try:
        return weasyprint.HTML(
            string=html_content,
            base_url=str(path.parent.resolve()),
        ).write_pdf(stylesheets=stylesheets)
    except Exception as exc:
        raise RuntimeError(f"failed to render document '{path}': {exc}") from exc


def _import_weasyprint(path: Path):
    """Import WeasyPrint lazily with a friendly error if native libraries are missing."""
    try:
        # WeasyPrint prints a troubleshooting banner to stdout when its native
        # libraries fail to load; keep stdout clean for --json consumers.
        with contextlib.redirect_stdout(sys.stderr):
            import weasyprint
    except Exception as exc:
        raise RuntimeError(
            f"WeasyPrint failed to load while rendering '{path}': {exc}. "
            "Ensure the native Pango/HarfBuzz/GObject libraries are installed "
            "(see the README section 'Runtime Dependency Caveat')."
        ) from exc
    return weasyprint


def _build_metadata(
    title: str | None,
    author: str | None,
    producer: str,
) -> dict[str, str]:
    meta: dict[str, str] = {"/Producer": producer}
    if title is not None:
        meta["/Title"] = title
    if author is not None:
        meta["/Author"] = author
    return meta


def convert_to_pdf(
    paths: Sequence[Path],
    output: Path,
    *,
    dpi: int = DEFAULT_DPI,
    page_size: str = "fit",
    margin_mm: float | None = None,
    fit: str = "contain",
    title: str | None = None,
    author: str | None = None,
    producer: str = DEFAULT_PRODUCER,
) -> int:
    """Convert images, rich documents, or mixed inputs into a single PDF.

    Image-only runs use Pillow + pypdf and never import WeasyPrint.
    Returns the total number of pages written.
    """
    if not paths:
        raise RuntimeError("no input files provided")

    image_margin_mm = 0.0 if margin_mm is None else margin_mm
    kinds = [classify_extension(p) for p in paths]
    has_docs = any(k == "doc" for k in kinds)

    writer = PdfWriter()

    if not has_docs:
        # Image-only fast path: render with Pillow, never touch WeasyPrint.
        pdf_bytes = _images_to_pdf_bytes(
            paths,
            dpi=dpi,
            page_size=page_size,
            margin_mm=image_margin_mm,
            fit=fit,
        )
        reader = PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages:
            writer.add_page(page)
    else:
        # Documents or mixed inputs: render each file in exact input order and merge.
        for path, kind in zip(paths, kinds):
            if kind == "image":
                chunk_bytes = _images_to_pdf_bytes(
                    [path],
                    dpi=dpi,
                    page_size=page_size,
                    margin_mm=image_margin_mm,
                    fit=fit,
                )
            elif kind == "doc":
                chunk_bytes = _render_doc_to_pdf_bytes(
                    path,
                    page_size=page_size,
                    margin_mm=margin_mm,
                )
            else:
                raise RuntimeError(f"unsupported file type: '{path}'")

            reader = PdfReader(io.BytesIO(chunk_bytes))
            for page in reader.pages:
                writer.add_page(page)

    writer.add_metadata(_build_metadata(title=title, author=author, producer=producer))

    try:
        with output.open("wb") as fh:
            writer.write(fh)
    except OSError as exc:
        raise RuntimeError(f"failed to write output PDF '{output}': {exc}") from exc

    return len(writer.pages)

# Idea research (ideas only, no code copied)
Repos looked at (README/description only): josch/img2pdf (lossless JPEG/PNG passthrough, EXIF rotation incl. invalid orientation value 0 handled with an "ifvalid" mode, decompression-bomb awareness, default stdout), pdfcpu/pdfcpu (metadata/properties, page boxes, import images with page size / margin / scale options), simonhaenisch/md-to-pdf (config-driven styling, CSS), ABClize/mdtopdf (JSON diagnostics output, themes, environment doctor check), jgm/pandoc (metadata flags title/author), Kozea/WeasyPrint (page CSS @page size/margins), typst/typst (page size & margin options).

Features to adopt (all contained, no new heavy deps):
A. EXIF auto-orientation for JPEG (and WebP/PNG where the decoder reports it) in BOTH engines; an invalid orientation value (0 or >8) is treated as "no rotation", never an error.
B. Lossless JPEG passthrough in Rust (embed original DCT stream, no re-encode) when the JPEG is baseline/progressive 8-bit Gray or RGB, orientation is normal, and no --page-size fit/margin scaling needs pixel changes (scaling is done by page geometry, not pixels, so passthrough remains valid). Fall back to decode + Flate otherwise. Python/Pillow engine may re-encode (documented).
C. --page-size {fit,a4,letter} (default fit = page equals image at 150 DPI) and --margin MM (default 0) and --fit {contain,cover,stretch} semantic only used when page-size is a4/letter (default contain, centered). Both engines produce identical page geometry (MediaBox in points, tolerance 1pt). Documents (md/html/docx) use the same page size + margin via @page CSS.
D. --dry-run: print routing decision, reason, the sorted file list with sizes (and unsupported ignored files) and exit 0 without writing a PDF.
E. --json: machine-readable single-line JSON summary (engine, reason, files, pages, time_ms, output, bytes) printed to stdout instead of the human line (works with --dry-run too).
F. --title and --author PDF metadata (both engines); default Producer "smartpdf 0.1.0".
G. Natural sort + --recursive (already) and a clear -q/--quiet flag suppressing the human summary line.
Not adopted: stdout default output, OCR, JBIG2/CCITT, Chromium backend, config files/themes (bloat).

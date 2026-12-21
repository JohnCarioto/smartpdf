# STEP 0: Scope, Architecture, and Acceptance Plan (`smartpdf`)

## Acceptance Criteria

- [ ] **CLI & Discovery**: `smartpdf` accepts one file, multiple files, or a directory (non-recursive by default; `-r`/`--recursive` optional), sorts directory entries deterministically via natural sort of relative path, ignores unsupported files in directories with a warning count emitted to **stderr** (never stdout), errors with exit `2` on missing paths, explicit unsupported CLI file args, or invalid layout args (`--margin < 0`, or `2 * margin_pt >= min(page_w, page_h)` when `--page-size` is `a4`/`letter`), supports `-o`/`--output`, `--engine [auto|rust|python]`, `--page-size {fit,a4,letter}`, `--margin MM`, `--fit {contain,cover,stretch}`, `--dry-run`, `--json`, `--title`, `--author`, `-q`/`--quiet`, `--version`, and `--verbose`, and exits `0` (ok), `2` (usage/input error), or `1` (runtime error, including corrupt inputs or missing `_native` when Rust is needed).
- [ ] **Routing**: Pure functions in `smartpdf/router.py` return `Decision(engine, reason)`: image-only jobs route to `rust` iff `count >= 20` or `total_bytes > 50 * 1024 * 1024`; `< 20` images (`<= 50 MiB`) or any `.md`/`.html`/`.docx` input routes to `python` (stating doc presence if `> 50 MiB`); `--engine` overrides apply; `--engine rust` with any non-image exits `2` with a clear stderr message before importing `_native` (including when combined with `--dry-run`).
- [ ] **Rust Native Extension**: Crate `smartpdf` (`pyproject.toml` maturin backend, `src/lib.rs`) exposes `smartpdf._native.images_to_pdf(paths: list[str], output: str, dpi: int = 150, page_size: str = "fit", margin_mm: float = 0.0, fit: str = "contain", title: str | None = None, author: str | None = None, producer: str = "smartpdf 0.1.0") -> int`, releases the GIL (`py.allow_threads`), processes JPG/JPEG/PNG/WEBP (`image` crate features `jpeg, png, webp` only, `default-features = false`) in bounded parallel chunks via `rayon`, composites alpha onto white, embeds PDF streams via `lopdf` dropping decoded RGB pixel buffers per chunk (note: `lopdf::Document` retains compressed image streams in memory until `save()`), places images via a pure `place(img_px, page_pt, margin_pt, fit) -> (x, y, w, h)` helper driving PDF CTM/clip, writes one page per image honoring layout geometry and PDF metadata, and returns a `PyErr` naming any failing file.
- [ ] **Python Engine & Lazy Imports**: `smartpdf/py_engine.py` converts image-only jobs via Pillow (EXIF-oriented for JPEG, RGBA composited onto white, RGB, `150` DPI, matching `place(img_px, page_pt, margin_pt, fit)` geometry on a `150` DPI white canvas for `a4`/`letter`, and PDF metadata) without importing `weasyprint`, and renders `.md` (`extra`, `tables`, `fenced_code`), `.html`, and `.docx` (paragraphs, `Heading N`, bold/italic runs, simple tables, lists via `smartpdf/docs.py`) via WeasyPrint. Both `smartpdf._native` and `weasyprint` are imported lazily; if Rust is selected and `_native` is missing, exit `1` with a clear stderr message.
- [ ] **Mixed & Multi-Document Inputs**: Runs combining images and/or rich documents execute on the Python engine, render each input cleanly with configured page geometry, and merge in exact input order via `pypdf` (required runtime dependency), preserving PDF metadata.
- [ ] **Feature A — EXIF Auto-Orientation (JPEG Only)**: Both engines auto-orient EXIF-tagged JPEGs (`.jpg`/`.jpeg` only, documented in `README.md`, ensuring cross-engine parity); an invalid orientation value (`0` or `> 8`) is treated as no rotation (identity), never an error or crash.
- [ ] **Feature B — Lossless JPEG Passthrough (Rust)**: Rust embeds original JPEG bytes verbatim with `/Filter /DCTDecode` (no re-encode) when the JPEG is baseline (`SOF0`) or progressive (`SOF2`), 8-bit Gray or RGB, and EXIF orientation is normal (absent, `1`, or invalid `0`/`>8`). Scaling/placement for `--page-size`/`--margin`/`--fit` uses PDF page geometry (CTM + clip), so passthrough remains valid. Rotated JPEGs (orientation `2..=8`), non-8-bit/CMYK JPEGs, and PNG/WEBP fall back to decode + transform + `/FlateDecode`. Python/Pillow may re-encode (documented in `README.md`).
- [ ] **Feature C — Page Geometry (`--page-size`, `--margin`, `--fit`)**: `--page-size {fit,a4,letter}` (default `fit` = image size at 150 DPI), `--margin MM` (optional; default `0` for images, unset for documents), and `--fit {contain,cover,stretch}` (default `contain`, centered; applied when `page-size` is `a4`/`letter`) produce identical MediaBox geometry in both engines within `1.0 pt` tolerance (`a4`: `595.28 x 841.89 pt`, `letter`: `612.0 x 792.0 pt`; `fit` expands by `2 * margin_pt` when `margin > 0`). Both engines implement a pure `place(img_px, page_pt, margin_pt, fit) -> (x, y, w, h)` function (PDF bottom-left pt); Pillow renders `a4`/`letter` onto a white RGB canvas at `150` DPI (`1240x1754 px` A4, `1275x1650 px` Letter). For documents (`.md`/`.html`/`.docx`), under `--page-size fit` with no `--margin`, inject **no** `@page` CSS (preserving WeasyPrint defaults and `.html` `@page` rules); inject `@page` CSS only for explicit `a4`/`letter` and/or explicit `--margin`.
- [ ] **Feature D — Dry-Run (`--dry-run`)**: Validates inputs/layout/engine routing first (e.g., `--dry-run --engine rust` with `.md` exits `2`), then prints routing decision, reason, naturally sorted input file list with byte sizes, and any ignored unsupported files, and exits `0` without creating or modifying any output PDF.
- [ ] **Feature E — Machine-Readable JSON (`--json`)**: Prints a single-line JSON object to stdout parseable by `json.loads` with keys `engine`, `reason`, `files`, `pages`, `time_ms`, `output`, `bytes` (replacing the human summary line; warnings stay on stderr so stdout stays valid JSON). Works with `--dry-run` (writing no file, `pages: 0`, `bytes: 0`, plus ordered `inputs` and `ignored` lists).
- [ ] **Feature F — PDF Metadata (`--title`, `--author`)**: `--title` and `--author` write `/Title` and `/Author` PDF metadata in BOTH engines (images, docs, and mixed); PDF `/Author` remains **unset** by default when `--author` is omitted. Default `/Producer` is `"smartpdf 0.1.0"` in both engines, readable via `pypdf.PdfReader.metadata`.
- [ ] **Feature G — Natural Sort, `--recursive`, & Quiet Mode (`-q`/`--quiet`)**: Directory discovery uses natural sort and optional `-r`/`--recursive`; `-q`/`--quiet` suppresses the human summary line and non-error stderr warnings on successful runs while keeping errors on stderr. Combining `-q` with `--json` still prints the single-line JSON to stdout.
- [ ] **Summary Output**: Default successful runs print one concise human summary line containing `engine`, `reason`, `files`, `pages`, elapsed `time` in `ms`, and `output` (suppressed by `-q`/`--quiet`; replaced by JSON under `--json`).
- [ ] **Automated Tests**: `pytest` suite in `tests/` (configured with `--basetemp=.pytest-tmp`) verifies PDFs strictly with `pypdf.PdfReader` (no raw-byte fallback), never skips image/router/CLI/Rust tests, verifies all Features A–G across both engines: JPEG EXIF rotation & tag `0`/`9`, Rust `/DCTDecode` passthrough via SHA-256 of extracted raw stream matching source JPEG bytes (plus rotated `/FlateDecode` fallback), pure `place(...)` numeric unit tests in both engines (`200x100 px`, `contain`, A4, `10 mm` margin => `x=28.35, y=286.31, w=538.58, h=269.29`) plus Rust `cm` operands and Python rendered rectangle checks, default `.md` A4/Letter MediaBox with non-zero margins, `--dry-run` (incl. `--dry-run --engine rust` + `.md` => exit `2` and JSON `inputs`/`ignored` ordering), `--json` on a folder containing `.txt` parsing via `json.loads`, `-q` alone and `-q --json`, `--title`/`--author` (unset by default)/`/Producer`, page ordering via MediaBox and `extract_text()`, in-process `main()` test blocking `weasyprint` on Python image-only runs, and `--version` / exit codes `1`/`2`.
- [ ] **Standalone Binary**: Nuitka `--onefile` build from `smartpdf_launcher.py` produces `artifacts-build/smartpdf` (Linux/macOS) or `artifacts-build/smartpdf.exe` (Windows) with `smartpdf._native` bundled and verified on Rust 20-image (`engine=rust`, 20 pages via `pypdf`), Python image, and `.md` inputs (build agent verifies in a clean repo subfolder `artifacts-verify/`; human/orchestrator runs final standalone verification from `/tmp` outside the repo).
- [ ] **Project Docs, Packaging & CI**: `pyproject.toml` and `Cargo.toml` set `authors` to `"John Carioto"`; MIT `LICENSE` contains `"Copyright (c) 2026 John Carioto"`; `README.md` covers overview, routing table, Linux/Windows/macOS build & Nuitka commands, CLI examples for Features A–G, JPEG-only EXIF note, Pillow re-encode note, and honest WeasyPrint native-lib caveat; `.gitignore` includes `.venv`, `target/`, `artifacts/`, `artifacts-build/`, `artifacts-verify/`, `.pytest-tmp/`, `*.so`, `dist/`, `build/`, `__pycache__`, `*.build`, `*.onefile-build`, `*.dist`; `.github/workflows/build.yml` runs a 3-OS matrix on **Python 3.12** installing Pango (apt/brew/MSYS2) and setting `WEASYPRINT_DLL_DIRECTORIES` on Windows.

## Out of Scope

- GUI, HTTP service, file watcher, interactive prompts, or `typer` / heavy CLI frameworks.
- PDF-as-input merging, OCR, JBIG2/CCITT, encryption/passwords, digital signatures, or PDF/A conformance.
- Default stdout PDF streaming, Chromium backend, external config files/themes, or new heavy dependencies.
- Document formats beyond `.md`, `.html`, `.docx`; image formats beyond `.jpg`, `.jpeg`, `.png`, `.webp`; EXIF orientation on non-JPEG formats (PNG/WebP).
- Advanced `.docx` constructs (embedded images/charts, headers/footers, footnotes, comments, nested tables).
- Bundling Pango/Cairo/GObject C libraries inside the Nuitka binary (documented as target-host runtime dependencies for document conversion only).
- Fetching remote URLs as CLI inputs; `abi3` wheel packaging.

## Planned Independent Reviews

1. **Step 0 Independent Review**: Independent model reviews `STEP0.md` and `PREFLIGHT.md` against `.agy-spec.txt` and `RESEARCH_IDEAS.md` before implementation, auditing requirements, boundaries, constants/units, and test falsifiability.
2. **Finished-Build Independent Review**: Independent model reviews finished code, test suite, Rust extension, and Nuitka `--onefile` executable against every criterion in `STEP0.md` and assumption in `PREFLIGHT.md`.

## Architecture Summary

```text
smartpdf_launcher.py (Nuitka entry) -> smartpdf/cli.py (argparse + main)
  1. Discover & normalize inputs (files / dir + natural sort; ignored-file warnings -> stderr)
  2. Validate layout args (--margin < 0; a4/letter margin overflow) & router.inspect() + decide()
     (--engine rust + non-image => stderr + exit 2, even under --dry-run)
  2b. If --dry-run -> print human or --json summary with sorted inputs & ignored lists, exit 0
  3a. engine == "rust"   -> lazy import smartpdf._native (missing => exit 1)
                            images_to_pdf(paths, out, dpi=150, page_size, margin_mm, fit, title, author, producer)
                            [Rust: py.allow_threads + rayon chunks(8) + JPEG EXIF check + /DCTDecode
                             passthrough or decode/rotate + pure place() -> lopdf CTM/clip + /Info]
  3b. engine == "python" -> smartpdf/py_engine.py:
                            - image-only: Pillow (JPEG EXIF transpose, RGBA-on-white, pure place(),
                              150 DPI canvas for a4/letter) + pypdf /Info [never imports weasyprint]
                            - docs / mixed: per-file Pillow or WeasyPrint (lazy; no @page CSS under
                              fit without --margin) -> merge in input order via pypdf.PdfWriter + /Info
  4. Print summary: --json single line (printed even with -q), silent if -q alone, else human line
```

Key files: `pyproject.toml` (author `"John Carioto"`; runtime deps: `Pillow`, `weasyprint`, `markdown`, `python-docx`, `pypdf`; test deps: `pytest`, `pypdf`), `Cargo.toml` (author `"John Carioto"`), `src/lib.rs`, `smartpdf_launcher.py`, `smartpdf/__init__.py` (`__version__ = "0.1.0"`), `smartpdf/__main__.py`, `smartpdf/cli.py`, `smartpdf/router.py`, `smartpdf/py_engine.py`, `smartpdf/docs.py`, `tests/`.

## Routing Table

| `--engine` | Input Types | Image Count | Total Input Bytes | Outcome | Reason / Behavior |
|---|---|---|---|---|---|
| `auto` | Images only | `< 20` | `<= 52,428,800` | `python` | `< 20 images and <= 50 MiB` |
| `auto` | Images only | `>= 20` | any | `rust` | `<N> images >= 20 threshold` (missing `_native` => exit `1`) |
| `auto` | Images only | `< 20` | `> 52,428,800` | `rust` | `total size > 50 MiB threshold` (missing `_native` => exit `1`) |
| `auto` | Any doc / mixed | any | `<= 52,428,800` | `python` | `rich documents present` |
| `auto` | Any doc / mixed | any | `> 52,428,800` | `python` | `rich documents present (overrides > 50 MiB threshold)` |
| `rust` | Images only | any | any | `rust` | `forced by --engine rust` (missing `_native` => exit `1`) |
| `rust` | Any doc / mixed | any | any | Error | Clear stderr message, exit `2` (incl. with `--dry-run`) |
| `python` | Any supported | any | any | `python` | `forced by --engine python` |

## Mixed and Multi-Document Input Handling

When a run contains rich documents (multiple docs, or images mixed with `.md`/`.html`/`.docx`):

1. **Routing**: Always routed to `python` (or exit `2` if `--engine rust` was forced).
2. **Per-File Render + `pypdf` Merge**: Chosen because `pypdf` is a required runtime dependency and rendering each input independently avoids cross-document CSS `<style>` leakage, preserves each `.html` file's `base_url` for relative `<link>`/`<img>` references, and applies consistent `--page-size`/`--margin`/`--fit` geometry and `/Info` metadata across all pages.
3. **Order & Merging**:
   - Inputs are rendered strictly in resolved input order (CLI arg order; natural sort within any directory).
   - Each image is rendered to an in-memory PDF via Pillow (JPEG EXIF auto-oriented, alpha composited onto white, pure `place(...)` layout on a 150 DPI canvas).
   - Each `.md` (`extra`, `tables`, `fenced_code`), `.html` (`base_url=path.parent`), and `.docx` (`smartpdf/docs.py`) is rendered to an in-memory PDF via lazily imported `weasyprint` (injecting no `@page` CSS under `fit` when `--margin` is omitted; applying `@page` size/margin when explicitly requested).
   - Final output sets `/Title` and `/Author` only when given, plus `/Producer` (`"smartpdf 0.1.0"`), via `pypdf.PdfWriter`, writes `output`, and reports `len(writer.pages)`.

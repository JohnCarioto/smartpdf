# PREFLIGHT: Inputs, Constants, Tests, and Environment Assumptions

## Inputs and Where Each Points

| Input / Option | Accepted Forms | Destination / Handler |
|---|---|---|
| Positional `inputs` (1+) | Single file, multiple files, or directory paths | `smartpdf/cli.py` discovery -> `smartpdf/router.py` (missing path => stderr + exit `2`) |
| `.jpg`, `.jpeg`, `.png`, `.webp` | Case-insensitive image files | `smartpdf._native.images_to_pdf` (`rust`, `/DCTDecode` passthrough or decode) or Pillow 150 DPI (`python`); EXIF auto-orientation applied to JPEG only |
| `.md` | Markdown UTF-8 text | `smartpdf/docs.py` (`markdown`: `extra`, `tables`, `fenced_code`) -> WeasyPrint (`smartpdf/py_engine.py`) |
| `.html` | HTML UTF-8 text | `smartpdf/docs.py` (direct HTML, `base_url=path.parent`) -> WeasyPrint (`smartpdf/py_engine.py`) |
| `.docx` | Word OpenXML document | `smartpdf/docs.py` (`python-docx`: paragraphs, `Heading N`, bold/italic, simple tables, lists -> escaped HTML) -> WeasyPrint |
| Unsupported extension | Any other file extension | Directory scan: ignored + warning count to **stderr**; explicit CLI file arg: stderr error + exit `2` |
| Directory input | Folder path | Non-recursive by default; `-r`/`--recursive` traverses subdirs; natural sort on relative path; zero supported files => exit `2` |
| `-o` / `--output` | Output PDF path | Destination PDF; default `<input_stem>.pdf` in `.` for single file input, else `output.pdf` in `.` |
| `--engine` | `auto` (default), `rust`, `python` | `smartpdf/router.py` override (`rust` + doc => stderr + exit `2`, incl. under `--dry-run`; missing `_native` => exit `1`) |
| `--page-size` | `fit` (default), `a4`, `letter` | Images: `fit` = image at 150 DPI (+ `2*margin`); `a4`/`letter` fixed MediaBox (`±1 pt`). Docs: under `fit` with no `--margin`, inject NO `@page` CSS (WeasyPrint defaults); inject `@page` CSS when `a4`/`letter` or explicit `--margin` |
| `--margin` | Non-negative float in `mm` (images default `0`; docs default unset) | Content inset (`mm * 72 / 25.4` pt); `< 0` => exit `2`; `2 * margin_pt >= min(page_w, page_h)` => exit `2` **only** when `--page-size` is `a4`/`letter` |
| `--fit` | `contain` (default), `cover`, `stretch` | Image placement via pure `place(img_px, page_pt, margin_pt, fit) -> (x, y, w, h)` (centered) when `--page-size` is `a4`/`letter`; ignored under `fit` |
| `--dry-run` | Flag | After input/layout/routing checks, print routing decision, reason, sorted files + sizes, and ignored files; write NO PDF; exit `0` |
| `--json` | Flag | Single-line JSON on stdout (`engine`, `reason`, `files`, `pages`, `time_ms`, `output`, `bytes`); works with `--dry-run` (adds ordered `inputs`, `ignored`) and still prints under `-q`; warnings go to stderr |
| `--title` / `--author` | Optional strings (both unset by default) | Written to PDF `/Info` (`/Title`, `/Author`) only when provided, alongside default `/Producer` `"smartpdf 0.1.0"`; package/crate `authors` and `LICENSE` use `"John Carioto"` |
| `-q` / `--quiet` | Flag | Suppress human summary line and non-error stderr warnings; errors still go to stderr; `--json` still prints JSON to stdout |
| `--version` / `--verbose` | Flags | Print `smartpdf 0.1.0` and exit `0` / emit discovery & routing diagnostics to stderr |

## Sizing Basis, Units, and Constants

| Constant | Value | Unit | Basis / Source |
|---|---|---|---|
| `RUST_IMAGE_THRESHOLD` | `20` | image count | `.agy-spec.txt` §1 (`>= 20` images -> Rust when image-only) |
| `RUST_SIZE_THRESHOLD_BYTES` | `52_428_800` (`50 * 1024 * 1024`) | bytes (50 MiB) | `.agy-spec.txt` §1 (strict `> 50*1024*1024` bytes -> Rust when image-only) |
| `DEFAULT_DPI` | `150` | px / in | `.agy-spec.txt` §1, §3 (fixed 150 DPI in Rust and Pillow `resolution=150`) |
| `PDF_POINTS_PER_INCH` | `72.0` | pt / in | PDF 1.7 / ISO 32000-1 default user-space unit (`1/72` in) |
| `PX_TO_PT` | `72.0 / dpi` (`0.48` at 150 DPI) | pt / px | Derived from `PDF_POINTS_PER_INCH / DEFAULT_DPI` (`pt = px * 72 / dpi`) |
| `MM_TO_PT` | `72.0 / 25.4` (`~2.8346457`) | pt / mm | Exact ISO 32000-1 conversion (`1 in = 25.4 mm = 72 pt`) |
| `PAGE_SIZE_A4_PT` | `595.28 x 841.89` (`1240 x 1754 px` @ 150 DPI) | pt / px | ISO 216 A4 (`210 x 297 mm`); Pillow canvas gives `595.2 x 841.9 pt` (within `1.0 pt` tol) |
| `PAGE_SIZE_LETTER_PT` | `612.0 x 792.0` (`1275 x 1650 px` @ 150 DPI) | pt / px | ANSI Letter (`8.5 x 11 in`); Pillow canvas gives exact `612.0 x 792.0 pt` |
| `place()` reference case | `200x100 px`, `contain`, A4, `10 mm` -> `(28.35, 286.31, 538.58, 269.29)` | pt (PDF bottom-left) | Pure `place(img_px, page_pt, margin_pt, fit) -> (x, y, w, h)` in both engines (`±0.02 pt`) |
| `EXIF_ORIENTATION_VALID` | `1..=8` (`0` or `>8` => `1`), JPEG only | EXIF tag `0x0112` | EXIF 2.32; JPEG-only in both engines for parity; invalid values treated as identity |
| `JPEG_PASSTHROUGH_SOF` | `SOF0` / `SOF2`, 8-bit, 1 or 3 ch, normal EXIF | JPEG marker check | Rust `/DCTDecode` eligibility (verbatim bytes; CTM/clip handles layout) |
| Alpha matte color | `#FFFFFF` (`(255, 255, 255)`) | RGB8 | Composite RGBA/LA/palette-alpha onto white before RGB in both engines |
| `RUST_CHUNK_SIZE` | `8` | images / chunk | Bounds peak decoded RGB buffers in `rayon`; limitation: `lopdf::Document` keeps compressed streams in RAM until `save()` |
| `DEFAULT_PRODUCER` | `"smartpdf 0.1.0"` | PDF `/Producer` | `RESEARCH_IDEAS.md` F; set in both engines (`f"smartpdf {__version__}"`) |
| Elapsed time | integer `ms` (`perf_counter()`) | milliseconds | `.agy-spec.txt` §2 summary (`time=137 ms`) and `--json` `time_ms` |
| Exit codes | `0` ok, `1` runtime, `2` usage/input | process status | `1`: corrupt file, I/O error, missing `_native`; `2`: bad args/margin, missing path, explicit unsupported file, `rust`+docs |
| `__version__` | `"0.1.0"` | semver string | `.agy-spec.txt` §4 |

## Planned Tests and Failure Triggers

All PDF assertions use `pypdf.PdfReader` (required dependency; no raw-byte page-count fallback). `pyproject.toml` sets `pytest` `addopts = "--basetemp=.pytest-tmp"` so temp fixtures stay inside cwd. Image, router, CLI, and Rust `_native` tests NEVER skip (no `importorskip`). Only document/mixed tests may skip if host WeasyPrint native Pango libs fail to load.

| Test (`tests/`) | Verifies | Change That Would Make It Fail |
|---|---|---|
| `test_router_19_images_python` | 19 images (`<= 50 MiB`) -> `python` | Changing threshold to `>= 19` or defaulting to `rust` |
| `test_router_20_images_rust` | 20 images -> `rust` | Using strict `>` instead of `>=` on image count |
| `test_router_size_boundary_50mb` | `50*1024*1024` -> `python`; `+1` byte -> `rust` (monkeypatched size) | Using decimal `50_000_000`, `>=` instead of `>`, or ignoring total bytes |
| `test_router_docs_under_50mb_python` | Docs `<= 50 MiB` -> `python` with doc reason | Misrouting small doc jobs or omitting doc reason |
| `test_router_docs_over_50mb_python` | Docs `> 50 MiB` -> `python` with doc override reason | Letting byte threshold override doc presence or omitting reason |
| `test_router_engine_overrides` | `--engine python` (500 imgs) & `--engine rust` (2 imgs) | Ignoring explicit `--engine` override |
| `test_router_rust_with_docs_fails` | `--engine rust` + `.md`/`.html`/`.docx` -> exit `2` (incl. with `--dry-run`) | Allowing Rust on docs, bypassing check on `--dry-run`, or exiting `0`/`1` |
| `test_cli_version` | `--version` prints `smartpdf 0.1.0` and exits `0` | Wrong version string or non-zero exit |
| `test_cli_error_exit_codes` | Missing path -> `2`; explicit `.txt` -> `2`; `--margin -1` -> `2`; `--margin 200` on `a4`/`letter` -> `2` (allowed on `fit`); corrupt `.png` -> `1` | Wrong exit code, rejecting large margin under `fit`, or uncaught traceback |
| `test_cli_single_file_default_out` | Single PNG -> `<stem>.pdf` in cwd, `%PDF`, 1 page, 150 DPI MediaBox | Writing `output.pdf`, 72 DPI sizing, or corrupt PDF |
| `test_cli_multi_files_and_out_flag` | RGBA PNG + JPG + WEBP with `-o` -> 3 pages at 150 DPI, white matte | Dropping a format, ignoring `-o`, black alpha, or wrong page sizes |
| `test_cli_folder_natural_sort` | `img1` (100x100), `img2` (200x100), `img10` (300x100) + `.txt` -> MediaBox order `[48, 96, 144]` pt + stderr warning count | Lexicographic sort (`1, 10, 2`), warning on stdout, crashing on `.txt`, or missing warning |
| `test_cli_recursive_flag` | Subfolder skipped by default, included with `-r` | Recursing by default or failing to descend with `-r` |
| `test_cli_rust_20_images_e2e` | 20 distinct-size images -> `engine=rust`, `%PDF`, 20 pages, 150 DPI MediaBox sizes (no skip) | Broken `_native` build, skipping test, wrong DPI/order, or page count mismatch |
| `test_cli_docs_md_html_docx` | `.md`, `.html`, `.docx` render valid PDFs with expected `extract_text()` markers | Broken markdown extensions, docx heading/run/table/list conversion, or WeasyPrint error |
| `test_default_md_weasyprint_defaults` | Default `.md` (no `--page-size`, no `--margin`) gives A4 or Letter MediaBox (`±1 pt`) with non-zero margins (text inset from edges) | Injecting `@page { margin: 0 }` or overriding WeasyPrint default page size/margins |
| `test_cli_mixed_images_and_docs` | Distinct-size images + marked `.md`/`.docx` -> `engine=python`, exact order via MediaBox & `extract_text()` | Routing to Rust, reversing/losing order, CSS bleed, or dropping pages |
| `test_lazy_native_import` | Blocked `_native`: Python path exits `0`; Rust-needing `auto`/`rust` exits `1` with clear stderr | Eager top-level `_native` import, uncaught `ImportError`, or wrong exit code |
| `test_python_images_no_weasyprint` | In-process `main([...])` with `sys.modules["weasyprint"] = None` + `--engine python` on PNGs -> exit `0`, valid PDF | Eager `import weasyprint` in `py_engine.py` (subprocess would not test `sys.modules`) |
| `test_exif_orientation_both_engines` | EXIF Orientation=6 (`200x100` JPEG) yields swapped MediaBox (`48x96 pt`, tol `1 pt`) in BOTH `rust` & `python` | Ignoring EXIF rotation, only fixing one engine, or wrong axis swap |
| `test_exif_tag_zero_no_crash` | JPEG with EXIF Orientation=`0` and `9` exits `0` in BOTH engines with unswapped `96x48 pt` MediaBox | Crashing on tag `0`/`>8` or erroneously rotating |
| `test_rust_jpeg_passthrough_and_fallback` | Rust on unrotated 8-bit RGB JPEG (`fit` & `a4`+`--margin 10`): XObject `/Filter` is `/DCTDecode` and SHA-256 of extracted raw XObject stream equals SHA-256 of source JPEG file; Orientation=6 JPEG falls back to `/FlateDecode` with swapped dims | Decoding & re-encoding JPEG (e.g., quality 95 breaks SHA-256), disabling passthrough under `--page-size`/`--margin`, or passing through rotated JPEG |
| `test_place_geometry_unit` | Python `place()` (and Rust `place()` in `cargo test`) exact checks: `200x100 px`, `contain`, A4, `10 mm` -> `(28.35, 286.31, 538.58, 269.29)` (`±0.02 pt`), plus `cover` & `stretch` | Wrong centering, aspect ratio, or `MM_TO_PT` math |
| `test_page_size_margin_fit_e2e` | `a4`/`letter` (`±1 pt`), `--margin 10`, `--fit contain/cover/stretch` in BOTH engines + `.md` `@page` CSS; Rust checks `cm` operands (`w 0 0 h x y cm` matching `place()`) & clip; Python checks rendered Pillow canvas image bounding box (non-white rect matching `place()`) & `fit`+margin `+56.69 pt` | Top-left placement instead of centered, wrong `cm`/canvas rect, >1 pt engine drift, or missing `@page` CSS |
| `test_cli_dry_run` | `--dry-run` on dir exits `0`, writes NO output PDF, stdout lists engine, reason, naturally sorted files + sizes, and ignored files; `--dry-run --engine rust` with `.md` exits `2` | Creating output PDF, wrong exit code, or allowing `--dry-run` to bypass `rust`+doc error |
| `test_cli_json_and_dry_run_json` | `--json` on folder containing `.txt` parses via `json.loads` on stdout (warning on stderr) with keys `engine`, `reason`, `files`, `pages`, `time_ms`, `output`, `bytes` (`bytes == file size`); `--dry-run --json` verifies `pages == 0`, `bytes == 0`, natural-sorted `inputs` order, and `ignored` list | Warning polluting stdout, missing key, wrong `bytes`, unsorted `inputs`, or writing file on dry-run |
| `test_pdf_metadata_both_engines` | Default run leaves `/Author` unset and sets `/Producer == "smartpdf 0.1.0"`; `--title` & `--author` set `/Title` & `/Author` via `pypdf.PdfReader.metadata` in BOTH engines (images & docs) | Setting `/Author` by default, missing `/Title`/`/Author`/`/Producer`, or losing metadata on merge |
| `test_cli_quiet_flag` | `-q` produces valid PDF, exits `0`, empty stdout, suppresses non-error stderr warnings; `-q --json` still prints valid JSON to stdout | Printing human summary under `-q` or suppressing JSON under `-q --json` |
| `test_rust_unit_tests` (`cargo test`) | Pure Rust `place()` exact numbers (`28.35, 286.31, 538.58, 269.29`), `72/dpi` sizing, RGBA white matte, JPEG EXIF parser, missing-file `Err` naming file | Broken placement math, black alpha, broken EXIF parse, or generic error lacking filename |

## Toolchain, Dependencies, CI, and Nuitka Assumptions

1. **Observed Local Toolchain & Network Access**: `.venv` has Python `3.13.5`, `pypdf 7.4.2`, `pillow 13.0.0`, `weasyprint 70.0`, `Markdown 3.11.4`, `python-docx 1.2.0`, `maturin 1.16.0`, `Nuitka 4.4.4`, `patchelf 0.19.3.0`, `pytest 9.2.0`; Rust toolchain has `rustc 1.85.1`, `cargo 1.85.1`. Network access to PyPI and crates.io is available (not offline).
2. **Dependencies & Memory Note**: `pypdf` is a required runtime dependency (`pyproject.toml` `dependencies`) and test dependency. `pyproject.toml` and `Cargo.toml` set `authors` to `"John Carioto"`. Rust `Cargo.toml` uses edition 2021, `pyo3 = { version = "0.22", features = ["extension-module"] }` (`>= 0.22.2` for Python 3.13), `rayon`, `image = { version = "...", default-features = false, features = ["jpeg", "png", "webp"] }`, `lopdf`, and `flate2`. JPEG SOF/EXIF inspection in Rust uses lightweight header parsing (no heavy EXIF crates); Python uses Pillow `ImageOps.exif_transpose` for JPEG only, guarded against invalid tags `0`/`>8`. Chunking (`RUST_CHUNK_SIZE = 8`) bounds peak decoded RGB pixel buffers, while `lopdf::Document` keeps compressed streams in memory until `save()`.
3. **WeasyPrint Native Libraries & CI**: Local host has Pango/Cairo/GObject installed (`import weasyprint` succeeds). Nuitka `--onefile` does **not** bundle these system libs; target hosts need them for `.md`/`.html`/`.docx` only (image-only paths never import `weasyprint`). `.github/workflows/build.yml` uses **Python 3.12** across Ubuntu (`apt-get` Pango + `patchelf`), macOS (`brew install pango`), and Windows (MSYS2 Pango runtime with `WEASYPRINT_DLL_DIRECTORIES` pointed at the MSYS2 `bin` folder so document tests run); pytest skips ONLY document/mixed tests if native Pango libs are absent, while image/router/CLI/Rust tests never skip.
4. **Nuitka Bundling & Binary Verification**: Run `maturin develop --release` first so `smartpdf/_native*.so` (or `.pyd`) lives inside `smartpdf/` for `--include-package=smartpdf`. Output binary is `artifacts-build/smartpdf` (Linux/macOS) or `artifacts-build/smartpdf.exe` (Windows); both `artifacts-build/` and `artifacts-verify/` are listed in `.gitignore`. Note: Nuitka `--onefile` unpacks to the OS temp directory at runtime. The build agent verifies the binary inside a clean repo subfolder (`artifacts-verify/`, with no `smartpdf/` package), while the human/orchestrator runs the final standalone test from `/tmp` outside the repo. Verification asserts: (a) `--engine rust` on 20 images -> exit `0`, `engine=rust`, `pypdf` counts 20 pages; (b) `--engine python` on images -> exit `0`, `engine=python`, valid PDF; (c) `.md` input -> exit `0`, valid PDF with expected `extract_text()` proving `--include-package-data` works.

# smartpdf

`smartpdf` is a hybrid Python and Rust command-line tool that converts images (`.jpg`, `.jpeg`, `.png`, `.webp`) and rich documents (`.md`, `.html`, `.docx`) into a single PDF, packaged as a standalone single-file executable with Nuitka.

It inspects inputs first and automatically selects the fastest engine for the job:
- **Rust native engine (`smartpdf._native`)**: built with PyO3, `rayon`, `image`, and `lopdf`. Used for large image-only batches (`>= 20` images or `> 50 MiB`). Releases the Python GIL, processes images in bounded parallel chunks, and embeds eligible JPEGs losslessly via `/DCTDecode`.
- **Python engine**: uses Pillow for small image batches and WeasyPrint for rich documents (`.md`, `.html`, `.docx`) and mixed image+document runs, merged in exact input order with `pypdf`. Both `smartpdf._native` and `weasyprint` are imported lazily so image-only Python runs never require WeasyPrint or the native extension.

## Features

- **Automatic hybrid routing** with `--engine {auto,rust,python}` override
- **Supported formats**: `.jpg`, `.jpeg`, `.png`, `.webp`, `.md` (`extra`, `tables`, `fenced_code`), `.html`, `.docx` (headings, paragraphs, bold/italic runs, lists, simple tables)
- **JPEG EXIF auto-orientation**: automatically applies EXIF orientation tags (`1..=8`) to `.jpg`/`.jpeg` files in both engines for cross-engine parity; invalid tags (`0` or `> 8`) are safely treated as no rotation (PNG/WebP EXIF is not transposed)
- **Lossless JPEG passthrough (Rust)**: unrotated baseline (`SOF0`) and progressive (`SOF2`) 8-bit grayscale/RGB JPEGs are embedded verbatim with `/DCTDecode` without re-encoding (page sizing/margins/fitting are applied via PDF page geometry and clipping); rotated JPEGs and PNG/WebP fall back to `/FlateDecode`. The Python/Pillow engine may re-encode images when generating PDF pages
- **Page geometry**: `--page-size {fit,a4,letter}` (default `fit` at 150 DPI), `--margin MM` (default `0` for images; unset for documents so WeasyPrint defaults and `.html` `@page` rules remain intact), and `--fit {contain,cover,stretch}` (default `contain`, centered on `a4`/`letter`)
- **Dry-run inspection (`--dry-run`)**: validates inputs, layout, and routing, prints the engine decision, naturally sorted input file list with byte sizes, and ignored unsupported files, and exits `0` without writing a PDF
- **Machine-readable JSON (`--json`)**: emits a single-line JSON summary to stdout (`engine`, `reason`, `files`, `pages`, `time_ms`, `output`, `bytes`, plus ordered `inputs` and `ignored` under `--dry-run`); warnings stay on stderr so stdout remains valid JSON
- **PDF metadata (`--title`, `--author`)**: sets `/Title` and `/Author` in both engines (leaving `/Author` unset by default) alongside default `/Producer` (`smartpdf 0.1.0`)
- **Directory discovery**: deterministic natural sort of relative paths, optional `-r`/`--recursive` traversal, warning count on stderr for ignored unsupported files, `-q`/`--quiet` mode, `--verbose`, and `--version`. Directory scans skip hidden (dot-prefixed) files and folders such as `.git`, `.DS_Store`, and macOS `._*` AppleDouble files, and do not descend into symlinked directories (files named explicitly on the command line are always used)
- **Safe output handling**: the PDF is written to a temporary sibling file and atomically renamed into place, so a failed or interrupted run never leaves a partial PDF or clobbers an existing one. `-o` must not be a directory, its parent directory must exist, and it must not point at one of the input files (all exit code `2`)
- **Image modes**: alpha channels and PNG `tRNS` transparency (palette, grayscale, and RGB) are composited onto white, and 16-bit grayscale PNGs are scaled to 8-bit, identically in both engines
- **Documents**: UTF-8 Markdown/HTML (with or without a BOM); `.html` files in legacy encodings are decoded via their `<meta charset>`; `.docx` hyperlinks, line breaks, underline/strikethrough, nested lists, and merged table cells (`colspan`/`rowspan`) are preserved

## Routing Table

| `--engine` | Input Types | Image Count | Total Input Bytes | Engine | Reason / Behavior |
|---|---|---|---|---|---|
| `auto` | Images only | `< 20` | `<= 52,428,800` (50 MiB) | `python` | `< 20 images and <= 50 MiB` |
| `auto` | Images only | `>= 20` | any | `rust` | `<N> images >= 20 threshold` |
| `auto` | Images only | `< 20` | `> 52,428,800` (50 MiB) | `rust` | `total size > 50 MiB threshold` |
| `auto` | Any doc / mixed | any | `<= 52,428,800` (50 MiB) | `python` | `rich documents present` |
| `auto` | Any doc / mixed | any | `> 52,428,800` (50 MiB) | `python` | `rich documents present (overrides > 50 MiB threshold)` |
| `rust` | Images only | any | any | `rust` | `forced by --engine rust` |
| `rust` | Any doc / mixed | any | any | Error | Clear stderr error, exit code `2` (including with `--dry-run`) |
| `python` | Any supported | any | any | `python` | `forced by --engine python` |

Exit codes: `0` success, `2` usage/input/validation error, `1` runtime error (corrupt input, unreadable input directory, I/O failure, or missing `_native` extension when Rust is selected), `130` interrupted with Ctrl+C.

## CLI Usage Examples

```bash
# Single file (writes report.pdf in the current directory)
smartpdf report.md

# Multiple files (images + docs merged in input order)
smartpdf cover.png notes.md appendix.docx -o bundle.pdf

# Directory (non-recursive by default, natural sort) and recursive scan
smartpdf photos/ -o album.pdf
smartpdf photos/ --recursive -o album-full.pdf

# Fixed page size, margin, and fit mode
smartpdf scans/ --page-size a4 --margin 10 --fit contain -o scans-a4.pdf
smartpdf banner.jpg --page-size letter --margin 12.5 --fit cover -o banner.pdf

# Force a specific engine
smartpdf img1.png img2.png --engine rust -o fast.pdf
smartpdf large_folder/ --engine python -o py-out.pdf

# Dry-run and machine-readable JSON output
smartpdf photos/ --dry-run
smartpdf photos/ --dry-run --json
smartpdf photos/ --json -o photos.pdf

# PDF metadata and quiet mode
smartpdf report.md --title "Quarterly Summary" --author "Engineering" -o summary.pdf
smartpdf photos/ -q -o silent.pdf
smartpdf photos/ -q --json -o silent.pdf
```

## Installation and Building from Source

Prerequisites: Python 3.10+ (CI tests on Python 3.12) and a Rust toolchain (`rustup` / `cargo` 1.85+).

### 1. Create a virtual environment and install dependencies

#### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install Pillow markdown python-docx weasyprint pypdf pytest maturin nuitka
```

#### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install Pillow markdown python-docx weasyprint pypdf pytest maturin nuitka
```

### 2. Build the Rust native extension with maturin

```bash
maturin develop --release
```

(If invoking maturin without activating the virtualenv, export `VIRTUAL_ENV` pointing to `.venv` first.)

### 3. Run the test suite

```bash
cargo test
pytest
```

(`cargo test` builds and runs the pure-Rust unit tests without requiring `libpython`, because the PyO3 extension module bindings are gated behind `#[cfg(not(test))]`; `build.rs` adds `-undefined dynamic_lookup` for the extension `cdylib` on macOS so plain `cargo build`/`cargo test` link there too. Both bare `pytest` and `python -m pytest` work via `pythonpath = ["."]` in `pyproject.toml`.)

### 4. Build a standalone single-file executable with Nuitka

Build the Rust extension with `maturin develop --release` first so the compiled `smartpdf._native` shared library is present inside `smartpdf/` and bundled by `--include-package=smartpdf`.

#### Linux

```bash
python -m nuitka --onefile \
  --assume-yes-for-downloads \
  --output-dir=artifacts-build \
  --output-filename=smartpdf \
  --include-package=smartpdf \
  --include-package-data=weasyprint \
  --include-package-data=tinycss2 \
  --include-package-data=pydyf \
  --include-package-data=pyphen \
  --follow-imports \
  smartpdf_launcher.py
```

On Debian/Ubuntu, install `patchelf` (`sudo apt install patchelf`) before running Nuitka. When building with the Debian/Ubuntu system Python, Nuitka also needs the Python C headers (`sudo apt install python3-dev`), or alternatively use a standalone python.org or `uv`-managed CPython 3.12 installation.

#### Windows (`.exe`)

```powershell
python -m nuitka --onefile `
  --assume-yes-for-downloads `
  --output-dir=artifacts-build `
  --output-filename=smartpdf.exe `
  --include-package=smartpdf `
  --include-package-data=weasyprint `
  --include-package-data=tinycss2 `
  --include-package-data=pydyf `
  --include-package-data=pyphen `
  --follow-imports `
  smartpdf_launcher.py
```

#### macOS

```bash
python -m nuitka --onefile \
  --assume-yes-for-downloads \
  --output-dir=artifacts-build \
  --output-filename=smartpdf \
  --include-package=smartpdf \
  --include-package-data=weasyprint \
  --include-package-data=tinycss2 \
  --include-package-data=pydyf \
  --include-package-data=pyphen \
  --follow-imports \
  smartpdf_launcher.py
```

## Known Limitations (Memory Usage)

- **Python image engine (`--engine python`)**: Pillow's multi-page PDF export requires passing all rendered RGB page canvases at once, so `--engine python` holds every page canvas in memory simultaneously until the PDF is written (for example, ~3 GB of RAM for 500 A4 pages at 150 DPI). For large image-only batches, rely on the default `--engine auto` (which switches to the Rust engine at `>= 20` images or `> 50 MiB`) or pass `--engine rust`, which decodes images in bounded parallel chunks of 8 and embeds eligible JPEGs losslessly without decoding pixels.

## Runtime Dependency Caveat (WeasyPrint Native Libraries)

WeasyPrint relies on native system libraries (**Pango**, **Cairo**, and **GObject**) at runtime to lay out HTML/CSS and render rich documents. **Nuitka `--onefile` does not bundle these native OS libraries.**

- **Image-only workflows** (both the Rust engine and the Python/Pillow image engine) have **no native Pango/Cairo/GObject dependency** and work out of the box with the standalone binary.
- **Document workflows** (`.md`, `.html`, `.docx`, or mixed runs) require those system libraries on the target machine:
  - **Debian / Ubuntu** (22.04, 24.04, 26.04): `sudo apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libgdk-pixbuf-2.0-0` (the older `libgdk-pixbuf2.0-0` name no longer exists on Ubuntu 26.04)
  - **macOS**: `brew install pango`; on Apple Silicon, also `export DYLD_FALLBACK_LIBRARY_PATH="$(brew --prefix)/lib:/usr/local/lib:/usr/lib"` so WeasyPrint can find the Homebrew libraries
  - **Windows**: install the GTK3 / MSYS2 Pango runtime (`mingw-w64-x86_64-pango`) and set `WEASYPRINT_DLL_DIRECTORIES` to its `bin` directory.

## License

MIT License. See [LICENSE](LICENSE).

## CI workflow

The cross-OS GitHub Actions workflow (Linux, Windows, macOS: build the Rust extension with maturin, run `cargo test` and pytest, build the Nuitka one-file binary, and smoke-test it) lives at `.github/workflows/build.yml`. Each job has a 45-minute timeout, and superseded pull-request runs are cancelled automatically.

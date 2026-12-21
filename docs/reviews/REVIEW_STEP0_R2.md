**Step 0 review, round 2 (STEP0.md and PREFLIGHT.md)**

**Round-1 BLOCKER/MAJOR status: all fixed.**
- B1: pypdf is now a required runtime and test dependency, and the raw-byte fallback is gone (PREFLIGHT.md:48,84; STEP0.md:9,18,56).
- B2: `--basetemp=.pytest-tmp` is set and the build agent verifies the binary in `artifacts-verify/` (PREFLIGHT.md:48,86). The `/tmp` run and network access match the orchestrator's note in `.agy-p2.txt`.
- M1: page order is checked with MediaBox `[48,96,144]` and `extract_text()` markers (PREFLIGHT.md:63,67).
- M2: the weasyprint-blocked image test is added (PREFLIGHT.md:69).
- M3: CI installs Pango, and only the document tests may skip (PREFLIGHT.md:85; STEP0.md:20).
- M4: `--version` and the exit 1/2 tests are added (PREFLIGHT.md:59-60).
- M5: the no-skip rule is stated and the binary assertions are spelled out (PREFLIGHT.md:48,65,86).
- Round-1 NITs fixed: missing `_native` exits 1, Pillow 150 DPI, white matte, per-file rendering against CSS bleed, `.exe` name, document router test, `.md` in the binary check.

**Spec compatibility: no contradictions found.** The routing table (STEP0.md:62-69) keeps `>= 20` and `> 52,428,800`, keeps documents on Python above 50 MiB, and keeps `--engine rust` image-only with exit 2 before `_native` is imported. `images_to_pdf` only adds keyword arguments with defaults, and `dpi` stays third, so the spec's call still works.

## MAJOR
**M1. The passthrough test can't tell passthrough from a re-encode.** PREFLIGHT.md:72 checks that the stream length "equals source JPEG scan data size within container overhead". A Rust path that decodes and re-encodes as JPEG (the `image` crate's `jpeg` feature includes an encoder) still produces `/DCTDecode` and a similar size, so the test passes.
- Fix: assert the raw XObject stream bytes equal the source file bytes exactly, or compare SHA-256.
- Falsify: plant a decode-and-re-encode at quality 95 and show the test fails.

**M2. `--fit` and `--margin` placement has no concrete test and no cross-engine check.** PREFLIGHT.md:73 says "distinct valid placements" and :74 says "verifiable in draw rect/pixels". Neither checks the centring or aspect ratio claimed at STEP0.md:12. A top-left, non-centred "contain" would pass. The plan also never says how Pillow builds an a4/letter page (STEP0.md:49), while Rust places the image with CTM.
- Fix: write one pure `place(img_px, page_pt, margin_pt, fit) -> (x, y, w, h)` per engine and unit-test it with exact numbers. Example: 200x100 px, contain, A4, 10 mm margin should give x=28.35, y=286.31, w=538.58, h=269.29.
- Then the Rust test checks the `cm` operands in the page content, and the Python test checks the image rectangle.
- State that Pillow renders onto a 1240x1754 px canvas at 150 DPI. That gives 595.2x841.9 pt, within the 1 pt tolerance.

**M3. The new flags change the spec's default document output.** STEP0.md:12 and PREFLIGHT.md:16 apply `@page` size and margin to documents, but `fit` means "image at 150 DPI", which has no meaning for a document. The default `--margin 0` would force `margin: 0`, so every default `.md`/`.docx` renders edge to edge. It would also override an `.html` file's own `@page` rules.
- Fix: under `fit` with no `--margin`, inject no `@page` CSS, so WeasyPrint's defaults apply.
- Add a test: a default `.md` run gives an A4 MediaBox and non-zero margins.

## NIT
- **EXIF orientation formats:** STEP0.md:10 applies orientation to PNG/WebP "where the decoder reports it". Pillow and the `image` crate differ here, which breaks the Feature C page-size match between engines without any test noticing. Either limit orientation to JPEG in both engines or add a WebP Orientation=6 test for both.
- **Warnings and `--json`:** the output stream for warnings is never stated (PREFLIGHT.md:20,22). A warning on stdout breaks `json.loads`. Require stderr and test `--json` on a folder that contains a `.txt`.
- **Dry-run and quiet gaps:**
  - The dry-run JSON test (PREFLIGHT.md:76) never checks the order of `inputs` or `ignored`.
  - `--dry-run --engine rust` with a `.md` input should exit 2 and is untested.
  - Using `-q` and `--json` together is undefined.
- **Author metadata:** the spec says the author in metadata is "John Carioto". STEP0.md:20 doesn't mention pyproject/Cargo `authors` or the LICENSE line "Copyright (c) 2026 John Carioto". It should also confirm that PDF `/Author` stays unset by default.
- **.gitignore:** add `artifacts-build/` and `artifacts-verify/`. The spec's list only covers `artifacts/`.
- **CI:** state Python 3.12 (spec §6). On Windows, WeasyPrint needs `WEASYPRINT_DLL_DIRECTORIES` set to the MSYS2 bin folder, or the document tests will always skip.
- **Margin check:** `2*margin_pt >= min(page)` (PREFLIGHT.md:17) can't trigger under `fit`, because the page grows with the margin. Say it applies only to a4/letter.
- **Weasyprint-blocked test:** `test_python_images_no_weasyprint` (PREFLIGHT.md:69) must call `main()` in-process, because `sys.modules` changes don't carry into a subprocess.
- **Memory (from round 1):** a `lopdf` Document keeps every compressed stream until it saves, so chunking only limits decode memory. Note this as a limitation.
- **Falsifiability of A, D, E, F, G:** otherwise fine.
  - A: tag 0/9 gives 96x48; Orientation=6 swaps to 48x96 in both engines.
  - D: no output file is written.
  - E: `bytes == file size`.
  - F: `/Producer` is checked in both engines.
  - G: empty stdout under `-q`.

VERDICT: FAIL

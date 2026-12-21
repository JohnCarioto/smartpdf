Risk: Med. Blast radius: this covers only the plan. It decides the test oracles, the CI matrix and how the binary is checked.

## BLOCKER
**B1. The plan says pypdf is not installed, but it is. That wrong fact led to weaker page-count tests than the spec asks for.**
Evidence: PREFLIGHT.md:58 says "`pypdf` is not pre-installed in `.venv`", and STEP0.md:63 makes the same claim. But `.venv/lib/*/site-packages/` contains `pypdf-7.4.2.dist-info`. Spec §5 requires "correct page count via pypdf". The planned fallback counts `/Type /Page` in the raw bytes. That breaks on compressed object streams, which WeasyPrint 70 with pydyf 0.13 can emit. It also cannot check page order at all. Correct: make pypdf a required test dependency, drop the fallback counter, and fix the reason given at STEP0.md:63. The single WeasyPrint call is still allowed by the spec, but it needs a true reason.

**B2. The plan writes files outside the working directory, which the spec's safety rules forbid.**
Evidence: the spec says "Only read/write files inside the current working directory." PREFLIGHT.md:57 runs the binary "from a separate temp directory (outside the repo)". pytest's `tmp_path` also defaults to the system temp directory. Correct: set `addopts = --basetemp=.pytest-tmp` (or similar) and run the binary check from a subfolder of the working directory with no `smartpdf/` package in it, such as `artifacts/verify/`. Also note that Nuitka onefile unpacks itself to the system temp directory at runtime. That comes from the spec's own command, so record it as a known assumption.

## MAJOR
**M1. The tests can't detect wrong page order.**
Evidence: PREFLIGHT.md:45 and :49 say the tests catch "Lexicographic sort (1, 10, 2)" and "losing input order", but neither names a way to check order. Image pages have no text, so a page-count check still passes when the order is wrong.
Verify: give each fixture image its own pixel size and check the order of the page MediaBox sizes with pypdf. Put unique marker text in each document and check the order of `extract_text()` results. Plant a mutant that reverses the input list and show both tests fail.

**M2. Nothing tests the claim that the Pillow image path avoids WeasyPrint.**
Evidence: PREFLIGHT.md:56 says image-only jobs "never import `weasyprint`". The README caveat depends on that, but only `_native` gets a laziness test (PREFLIGHT.md:50).
Verify: add a test that sets `sys.modules["weasyprint"] = None`, runs `--engine python` on PNGs and expects exit 0 with a valid PDF. Plant a mutant that imports weasyprint at the top of `py_engine.py` and show the test fails.

**M3. CI will fail on macOS and Windows.**
Evidence: STEP0.md:13 runs pytest, including the document tests, across 3 operating systems. Neither file plans how Pango gets onto those runners. Without it, `import weasyprint` fails there.
Verify: build.yml either installs Pango (`brew install pango` on macOS; MSYS2/GTK on Windows) or marks the document tests to skip only when the native libs are missing. Image tests must never skip.

**M4. Parts of the CLI criterion (STEP0.md:5) have no test.**
Evidence: the test list at PREFLIGHT.md:37-51 has nothing for `--version`, exit code 1 (for example a corrupt image), exit code 2 for a missing path, or exit code 2 for an unsupported file named directly on the command line (PREFLIGHT.md:12).
Verify: add those 4 tests and plant one mutant per exit-code path.

**M5. The Rust and native-import tests could pass by skipping.**
Evidence: PREFLIGHT.md:47 says a "Broken `_native` build" fails the test. That only holds if the test never calls `importorskip` or skips when `_native` won't import. The binary checks (STEP0.md:12, PREFLIGHT.md:57) also don't say what they assert.
Verify: state that there is no skip. The binary check must assert exit 0, `engine=rust`, and that pypdf counts 20 pages.

## NIT
- Both files say `--engine rust` with any non-image input "exits 2" (STEP0.md:6, PREFLIGHT.md:42), so the exit code is covered. What's missing is a decision on the exit code (1 or 2) when `_native` is missing in auto or rust mode.
- Pillow's PDF `resolution` defaults to 72 DPI, while Rust uses 150 (PREFLIGHT.md:24). Pass `resolution=150` so page sizes match across engines.
- printpdf 0.7 keeps every embedded image in memory until it saves. Splitting the decode into chunks (PREFLIGHT.md:28) doesn't limit total memory. Consider passing JPEG data through unchanged (DCTDecode) or compressing the streams.
- In the single combined HTML file, one document's `<style>` affects every other document, and relative `<link>`/`<img>` paths in `.html` inputs can break (STEP0.md:67). Scope the styles to each section, or note this as a limitation.
- Converting RGBA images to RGB drops transparency, so transparent areas can turn black. Composite onto white first.
- STEP0.md:12 names the binary `artifacts-build/smartpdf`. On Windows it will be `smartpdf.exe`.
- The router test for documents under 50 MiB going to python is only covered indirectly, through the end-to-end mixed test.
- The binary check should also convert one `.md` file, to prove the `--include-package-data` options work.

Everything else checked out:
- **Thresholds and units:** both are correct and consistent: `>= 20` images, and strictly `> 52,428,800` bytes, with a boundary test at exactly that size and at one byte more (STEP0.md:6,49-51; PREFLIGHT.md:22-23,39).
- **WeasyPrint caveat:** the wording is honest (PREFLIGHT.md:56). The note about the Pillow path depends on M2.
- **Nuitka plan:** it is feasible because `maturin develop` comes first and the binary is checked outside the repo.
- **Spec coverage:** every spec requirement maps to an acceptance criterion.

VERDICT: FAIL

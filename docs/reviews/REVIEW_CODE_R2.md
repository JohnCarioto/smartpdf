I've reviewed all the R1 items against the current code. No BLOCKER or MAJOR issues remain, with three caveats. I couldn't run anything: my permissions blocked every command, so this review comes from reading the files. The repo has no commits, so the CI changes have never actually run. The test results I cite are what `MUTANTS.md` reports, not runs I did myself.

**R1 items — checked**
- **B1 (CI venv): fixed.** `build.yml:68-78` creates `.venv`, writes `VIRTUAL_ENV` and the venv's bin folder into the environment for later steps, and calls `maturin develop` from the venv (`:84`).
- **M1 (pwsh line continuations): fixed.** Every multi-line step now sets `shell: bash` (`:69,81,87,93,99,115,142`).
- **M2 (Rust accepts a corrupt JPEG): fixed.**
  - `lib.rs:157-171` now only passes a JPEG through if it has DQT, DHT, a valid SOS, a trailing EOI, and no framing errors. `lib.rs:519-523` rejects a JPEG that is malformed or has no EOI after scan data, before the lenient decoder sees it.
  - The scan walk (`:272-334`) handles stuffed bytes, RST markers, fill bytes and multiple progressive scans correctly. The SOF and SOS segment lengths are checked exactly (`:390,409`).
  - The Python side has a matching check (`py_engine.py:92-153`).
  - Tests: `test_cli_and_engines.py:109-141` checks both engines with a truncated and a header-only file, expecting exit 1, the file named on stderr, and no PDF written. There is a Rust unit test at `lib.rs:986-1060`.
- **Minor 1 (smoke test): fixed.** `build.yml:114-138` runs a 20-image job, asserts `engine == "rust"` and checks for 20 pages with pypdf, which proves `_native` is bundled. There is also a `.md` smoke test on Linux (`:140-154`).
- **Minor 2: fixed.** `--assume-yes-for-downloads` is at `build.yml:103`.
- **Minor 3: fixed.** `pyproject.toml:39` sets `pythonpath = ["."]`, and `MUTANTS.md:87-94` shows bare `pytest` passing 31 tests.
- **Minor 4: mostly fixed.** `.gitignore:3-4` covers `.agy-*` and `.review-*`. One new file is missed (NIT 1).
- **Minor 6: fixed.** `test_cli_and_engines.py:833-871` covers mixed-run metadata with the default and tagged values.
- **Minor 7: fixed.** `MUTANTS.md:26-94` now has the pasted `cargo test` output (7 passed) and pytest output (31 passed). M13–M16 target the new code.
- **Minor 8: fixed.**
  - `docs.py:124-169` builds a numId/ilvl → numFmt map, including `lvlOverride`. `_list_kind` (`:172-198`) returns `<ol>` for any format other than bullet or none, and treats `numId=0` as "not a list".
  - The test at `test_cli_and_engines.py:770-830` checks both a `numPr` paragraph that resolves to decimal and one that resolves to bullet.
- **Minor 5 (Python engine holds all canvases in memory): not addressed.** R1 only rated it MINOR, so it doesn't block.

## BLOCKER
None.

## MAJOR
None.

## NIT
1. **`.build312.sh` isn't ignored.** It contains an absolute path (`.build312.sh:3` `cd <repo>`) and isn't matched by `.gitignore`, so `git add .` would commit it. This is the same kind of problem as R1 Minor 4. Fix: add it to `.gitignore` or delete it.
2. **The two engines can disagree on a JPEG with an empty scan (PLAUSIBLE, not run).** For SOI…SOS followed straight by EOI, Rust needs `scan_data_bytes > 0` (`lib.rs:327`) and exits 1. Python returns as soon as it sees EOI (`py_engine.py:139-140`) and leaves the rest to Pillow, which I expect will decode it with a warning and exit 0. Fix: count scan bytes in the Python check and add a test case.
3. **Data after EOI turns off passthrough.** Google Motion Photos (with an MP4 appended), MPO files and padded files don't get `has_trailing_eoi` (`lib.rs:329`), so they fall back to a full decode to `/FlateDecode`. The output is still correct, but the file is re-encoded and the job is slower. Fix: embed `raw_bytes[..eoi_end]` with `/DCTDecode` instead.
4. **The CI test steps haven't been proven on macOS or Windows.** `Cargo.toml:16` turns on pyo3's `extension-module` feature, which PyO3's FAQ names as a cause of `cargo test` link failures. It passes locally on Linux, but there has been no CI run (no commits). Push and check the first run, or make the feature optional and enable it in maturin's `features`.
5. **A scan with a bad bit but an intact EOI is still embedded as-is.** This is the R1 backlog item about a lightweight integrity check, and it's still open. It's acceptable for now.

VERDICT: PASS
finished

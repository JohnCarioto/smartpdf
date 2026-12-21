I've finished reading everything in scope and am writing up the review.

# smartpdf: finished-build review (round 1, Standard)
Risk: Med
Blast radius: the CI workflow, which produces every release artifact; JPEG input handling in the Rust engine; packaging and the tracked-file hygiene checks. Not checked by running anything: the review was read-only, so I did not run pytest, cargo or Nuitka, and `MUTANTS.md` says the suites "passed cleanly" without any pasted output.

**Checked and OK:**
- **Routing thresholds:** `router.py:15,126,132` use `>= 20` images and `> 52428800` bytes. Documents are checked first (`:118`).
- **`--engine rust` with documents:** exits 2 before `_native` is imported, including under `--dry-run` (`cli.py:200-205` runs before `:262`).
- **GIL and parallelism:** the GIL is released at `lib.rs:623`. Work runs in rayon chunks of 8 (`:478-482`) and is built with lopdf.
- **JPEG passthrough is real:** the original bytes are embedded with `/DCTDecode` (`lib.rs:371-385`), and a SHA-256 test proves it (`test_cli_and_engines.py:380-396`).
- **EXIF rotation:** orientations 2–8 fall back to decoding, and I checked that the 5 and 7 transposes are correct.
- **`place()` maths:** the reference y works out to 286.2985, which is inside ±0.02 of STEP0's 286.31.
- **CLI behaviour:** dry-run, JSON, quiet, metadata, natural sort and stderr-only warnings all match STEP0.
- **Tests:** only the document tests can skip; the assertions are meaningful.
- **README:** honest about WeasyPrint's native libraries.
- **Personal info:** none in the scoped files apart from "John Carioto" in `pyproject.toml`, `Cargo.toml` and `LICENSE`.

## BLOCKER
**1. CI cannot run on any OS: `maturin develop` is used without a virtualenv.**
Evidence: `.github/workflows/build.yml:65-71` installs with pip into the `setup-python` interpreter and then runs `maturin develop --release`. That command refuses to run unless `VIRTUAL_ENV` or `CONDA_PREFIX` is set or a `.venv` exists, and the README admits this at `README.md:98`. So the pytest, Nuitka and upload steps never run on any of the three OSes, which fails STEP0 "Project Docs, Packaging & CI" and spec §6.
Correct looks like: create and activate a venv in each job (or `pip install .`/`maturin build` plus installing the wheel), then run the same steps.

## MAJOR
**1. The Windows Nuitka step breaks under PowerShell.**
Evidence: `build.yml:79-90` continues lines with `\`, but the default shell on `windows-latest` is pwsh, where `\` does not continue a line. Each flag line then runs as its own command and the step fails.
Verify: add `shell: bash` to that step (or use backtick continuations) and the Windows job reaches the "Smoke test" step.

**2. The Rust engine accepts a corrupt or header-only `.jpg` and exits 0.**
Evidence: `lib.rs:371-385` embeds any file whose markers parse, without checking it any further. The parser accepts SOI+SOF+EOI with no DQT, DHT or SOS, and the unit test at `lib.rs:704-751` itself marks such a file as eligible. So a truncated JPEG gives exit 0 and an unrenderable page under `--engine rust`, while the Python engine exits 1. That breaks the STEP0 CLI rule "exit 1 … corrupt inputs". The corrupt-input test only covers PNG (`test_cli_and_engines.py:99-106`).
Verify: add a test where a truncated JPEG (header plus a few scan bytes) under `--engine rust` expects exit 1. A fix that keeps passthrough is to require SOS plus a trailing EOI, or to run the image crate's JPEG header and table parse first.

## MINOR
1. The CI smoke test only runs `--version` (`build.yml:95`), so it never proves `_native` is bundled (spec §7). It should run a 20-image Rust job.
2. Nuitka in CI has no `--assume-yes-for-downloads`, so it can fail on non-interactive download prompts.
3. The tests use `from tests.conftest import …` (`test_cli_and_engines.py:24`, `test_router.py:16`), which only works with `python -m pytest`; bare `pytest` fails. Add `pythonpath = ["."]` to `pyproject.toml`.
4. The process files (`.agy-*.txt`, `.review-*.txt`) contain absolute `<workspace>` paths and are not in `.gitignore`. A `git add .` would commit them.
5. The Python engine keeps every page canvas in memory at once (`py_engine.py:204-207`). For `--engine python` on 500 A4 pages that is about 3 GB.
6. Metadata is tested on images and `.md` but not on mixed runs (STEP0 Feature F); the code path is the same, but there is no test for it.
7. `MUTANTS.md` has no pasted pytest or cargo output; it needs pasting before the next round (REVIEW_PASS_RULES "Done is proven by checks").
8. `docs.py:132-133` turns any `numPr` paragraph, including numbered lists, into `<ul>`.

## PRE-EXISTING
None (first build round).

## BACKLOG
- Consider a decoder-free JPEG integrity check that stays cheap for big batches.

VERDICT: FAIL
finished

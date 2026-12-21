**Step 0 review, round 3 (STEP0.md and PREFLIGHT.md against .agy-spec.txt)**

**All three round-2 MAJORs are fixed:**
- **M1, passthrough:** PREFLIGHT.md:74 now compares the SHA-256 of the raw XObject stream with the SHA-256 of the source JPEG. The failure column says a quality-95 re-encode breaks the match, so the test can tell passthrough from a re-encode.
- **M2, placement:**
  - Both engines now use a pure `place()` function (STEP0.md:7,8,12; PREFLIGHT.md:18,37).
  - Unit tests check the reference numbers in both engines (PREFLIGHT.md:75,81).
  - The end-to-end test checks the Rust `cm` operands and the Python rendered rectangle (PREFLIGHT.md:76).
  - Pillow canvas sizes are stated: 1240x1754 px for A4 and 1275x1650 px for Letter (STEP0.md:12; PREFLIGHT.md:35-36).
- **M3, document defaults:** no `@page` CSS is injected for documents under `fit` when `--margin` is not given (STEP0.md:12,81; PREFLIGHT.md:16). The new test is at PREFLIGHT.md:68.

**All round-2 NITs are fixed:**
- EXIF orientation is JPEG-only in both engines (STEP0.md:10,27; PREFLIGHT.md:8,38).
- Warnings go to stderr, and the `--json` test runs on a folder with a `.txt` (STEP0.md:5,14; PREFLIGHT.md:78).
- `--dry-run --engine rust` with `.md` exits 2 (PREFLIGHT.md:59,77), and `-q --json` still prints JSON (STEP0.md:16; PREFLIGHT.md:80).
- Author metadata, LICENSE and unset `/Author` are covered (STEP0.md:15,20; PREFLIGHT.md:79).
- `.gitignore` additions, Python 3.12 and `WEASYPRINT_DLL_DIRECTORIES` are in place (STEP0.md:20; PREFLIGHT.md:87).
- The margin check applies only to a4/letter (PREFLIGHT.md:17,61).
- The no-weasyprint test calls `main()` in-process (PREFLIGHT.md:71).
- The lopdf memory limitation is noted (STEP0.md:7; PREFLIGHT.md:41,86).

**Spec compatibility: nothing contradicts .agy-spec.txt.**
- `images_to_pdf` keeps `paths, output, dpi=150` first; everything after is a keyword argument with a default (spec §3).
- Routing still uses `>= 20` and `> 52,428,800` bytes, and documents stay on Python above 50 MiB (§1).
- The summary line format and the 0/1/2 exit codes are unchanged (§2).
- The `/tmp` test run and network access match the orchestrator's note in `.agy-p2.txt`.

## NIT
- **Wrong `place()` reference value for y:** the plan gives y=286.31 (STEP0.md:18; PREFLIGHT.md:37,75,81), but working it by hand gives y≈286.30. With exact A4 it is 286.2993; with 595.28x841.89 it is 286.298. The test still passes within the ±0.02 tolerance, but the error eats half of it. Change it to 286.30.
- **Default `.md` page size test is too loose:** PREFLIGHT.md:68 accepts "A4 or Letter". WeasyPrint's default is always A4, so allowing Letter weakens the test. Assert A4 only.
- **Python rectangle check has no tolerance:** PREFLIGHT.md:76 doesn't state one. One pixel at 150 DPI is 0.48 pt, so allow ±1 px (about 0.5 pt). Also require a fixture image with no white edge pixels, or the bounding box shrinks.
- **`ignored` order is promised but not tested:** STEP0.md:14 says both `inputs` and `ignored` are ordered, but PREFLIGHT.md:78 only checks the order of `inputs`. Either assert natural order for `ignored` too, or drop "ordered" for it.
- **Reminder for the implementation:** spec line 3 forbids names and absolute paths in files apart from author metadata and the LICENSE line. The planning docs are fine, but README and code must not repeat `/tmp` or the name outside those uses.

VERDICT: PASS

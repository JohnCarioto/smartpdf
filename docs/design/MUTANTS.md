# Plant-a-Mutant Verification Results (`smartpdf`)

Each mutant below temporarily introduced a targeted defect into the production code, ran the corresponding test(s), confirmed failure (**KILLED**), and was immediately reverted. After all mutants were reverted, the Rust native extension was rebuilt in `--release` mode and both `cargo test` and the full `pytest` suite passed cleanly.

| ID | Target File | Planted Mutation | Killing Test(s) | Observed Failure | Status |
|---|---|---|---|---|---|
| M1 | `smartpdf/router.py` | Changed `stats.image_count >= RUST_IMAGE_THRESHOLD` to `>` | `test_router_20_images_rust`, `test_cli_rust_20_images_e2e` | 20-image batch routed to `python` instead of `rust` | **KILLED** |
| M2 | `smartpdf/router.py` | Changed `RUST_SIZE_THRESHOLD_BYTES` from `50 * 1024 * 1024` (50 MiB) to `50_000_000` | `test_router_size_boundary_50mb` | Boundary assertion `50000000 == 52428800` failed | **KILLED** |
| M3 | `smartpdf/router.py` | Evaluated `total_bytes > RUST_SIZE_THRESHOLD_BYTES` before `stats.doc_count > 0` | `test_router_docs_over_50mb_python` | `> 50 MiB` `.md` job routed to `rust` instead of `python` | **KILLED** |
| M4 | `smartpdf/cli.py` | Replaced `natural_sort_key(...)` with lexicographic `as_posix()` sorting | `test_cli_folder_natural_sort`, `test_cli_dry_run`, `test_cli_json_and_dry_run_json` | Order became `img1, img10, img2` (`[48, 144, 96]` pt instead of `[48, 96, 144]` pt) | **KILLED** |
| M5 | `smartpdf/docs.py` | Returned `"@page { margin: 0; }"` when no `--page-size`/`--margin` was given | `test_default_md_weasyprint_defaults` | Extracted text left coordinate dropped to `min x=8.0` (expected `> 20.0`) | **KILLED** |
| M6 | `smartpdf/py_engine.py` | Set `x = margin_pt; y = margin_pt` in `place()` `contain` mode (uncentered) | `test_place_geometry_unit`, `test_page_size_margin_fit_e2e` | `y=28.35` instead of `286.30` (drift `257.95 pt`) | **KILLED** |
| M7 | `smartpdf/py_engine.py` | Disabled `ImageOps.exif_transpose(img)` for JPEG images | `test_exif_orientation_both_engines` | Orientation=6 JPEG stayed `96x48 pt` instead of swapped `48x96 pt` | **KILLED** |
| M8 | `smartpdf/py_engine.py` | Populated `/Author = "DefaultAuthor"` when `--author` was omitted | `test_pdf_metadata_both_engines` | Default PDF unexpectedly contained `/Author` metadata | **KILLED** |
| M9 | `smartpdf/cli.py` | Printed ignored-file warning to `sys.stdout` instead of `sys.stderr` | `test_cli_folder_natural_sort`, `test_cli_json_and_dry_run_json` | `stderr` lacked warning and `--json` stdout was polluted | **KILLED** |
| M10 | `src/lib.rs` | Forced `JpegHeaderInfo::is_passthrough_eligible()` to return `false` | `tests::test_jpeg_exif_parser_and_passthrough_rules` (`cargo test`), `test_rust_jpeg_passthrough_and_fallback` | Rust XObject filter became `/FlateDecode` instead of `/DCTDecode` | **KILLED** |
| M11 | `src/lib.rs` | Flipped 1 bit in verbatim `/DCTDecode` stream bytes (simulating re-encode) | `test_rust_jpeg_passthrough_and_fallback` | Raw XObject stream SHA-256 no longer matched source JPEG SHA-256 | **KILLED** |
| M12 | `src/lib.rs` | Set `x = margin_pt; y = margin_pt` in Rust `place()` `Contain` branch | `tests::test_place_reference_a4_contain` (`cargo test`), `test_page_size_margin_fit_e2e` | Rust `cm` operand `y=28.3465` instead of `286.2982` | **KILLED** |
| M13 | `src/lib.rs` | Removed `has_dqt && has_dht && has_sos && has_trailing_eoi` from `is_passthrough_eligible()` | `tests::test_jpeg_exif_parser_and_passthrough_rules`, `tests::test_truncated_and_header_only_jpeg_return_error_naming_file` (`cargo test`) | `assertion failed: !header_only.is_passthrough_eligible()` and `assertion failed: !parsed_trunc.is_passthrough_eligible()` (`5 passed; 2 failed`) | **KILLED** |
| M14 | `smartpdf/py_engine.py` | Short-circuited `_check_jpeg_stream_complete()` with early `return` | `test_cli_truncated_and_corrupt_jpeg_exit_1_both_engines` | `AssertionError: python should exit 1 for truncated_photo.jpg, got 0` | **KILLED** |
| M15 | `smartpdf/docs.py` | Disabled `numFmt` `<ol>` check in `_list_kind()` so `<w:numPr>` always returned `"ul"` | `test_docx_numbered_vs_bullet_lists` | `Raw decimal item` rendered inside `<ul>` instead of `<ol>` | **KILLED** |
| M16 | `smartpdf/py_engine.py` | Skipped `writer.add_metadata(...)` when `has_docs` was true | `test_pdf_metadata_mixed_run` | `AssertionError: assert 'pypdf' == 'smartpdf 0.1.0'` on mixed-run `/Producer` | **KILLED** |

**Summary**: 16 / 16 planted mutants **KILLED** (100% kill rate across Python and Rust engines).

## Post-Revert Verification Output Tails

### `cargo test`

```text
running 7 tests
test tests::test_alpha_composite_onto_white ... ok
test tests::test_jpeg_exif_parser_and_passthrough_rules ... ok
test tests::test_pixels_to_points_150_dpi ... ok
test tests::test_place_reference_a4_contain ... ok
test tests::test_place_cover_and_stretch ... ok
test tests::test_missing_file_error_names_file ... ok
test tests::test_truncated_and_header_only_jpeg_return_error_naming_file ... ok

test result: ok. 7 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

   Doc-tests smartpdf

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
```

### `.venv/bin/python -m pytest -v`

```text
tests/test_cli_and_engines.py::test_cli_version PASSED                   [  3%]
tests/test_cli_and_engines.py::test_cli_error_exit_codes PASSED          [  6%]
tests/test_cli_and_engines.py::test_cli_truncated_and_corrupt_jpeg_exit_1_both_engines PASSED [  9%]
tests/test_cli_and_engines.py::test_cli_single_file_default_out PASSED   [ 12%]
tests/test_cli_and_engines.py::test_cli_multi_files_and_out_flag PASSED  [ 16%]
tests/test_cli_and_engines.py::test_cli_folder_natural_sort PASSED       [ 19%]
tests/test_cli_and_engines.py::test_cli_recursive_flag PASSED            [ 22%]
tests/test_cli_and_engines.py::test_cli_rust_20_images_e2e PASSED        [ 25%]
tests/test_cli_and_engines.py::test_cli_docs_md_html_docx PASSED         [ 29%]
tests/test_cli_and_engines.py::test_default_md_weasyprint_defaults PASSED [ 32%]
tests/test_cli_and_engines.py::test_cli_mixed_images_and_docs PASSED     [ 35%]
tests/test_cli_and_engines.py::test_lazy_native_import PASSED            [ 38%]
tests/test_cli_and_engines.py::test_python_images_no_weasyprint PASSED   [ 41%]
tests/test_cli_and_engines.py::test_exif_orientation_both_engines PASSED [ 45%]
tests/test_cli_and_engines.py::test_exif_tag_zero_no_crash PASSED        [ 48%]
tests/test_cli_and_engines.py::test_rust_jpeg_passthrough_and_fallback PASSED [ 51%]
tests/test_cli_and_engines.py::test_page_size_margin_fit_e2e PASSED      [ 54%]
tests/test_cli_and_engines.py::test_cli_dry_run PASSED                   [ 58%]
tests/test_cli_and_engines.py::test_cli_json_and_dry_run_json PASSED     [ 61%]
tests/test_cli_and_engines.py::test_pdf_metadata_both_engines PASSED     [ 64%]
tests/test_cli_and_engines.py::test_docx_numbered_vs_bullet_lists PASSED [ 67%]
tests/test_cli_and_engines.py::test_pdf_metadata_mixed_run PASSED        [ 70%]
tests/test_cli_and_engines.py::test_cli_quiet_flag PASSED                [ 74%]
tests/test_router.py::test_router_19_images_python PASSED                [ 77%]
tests/test_router.py::test_router_20_images_rust PASSED                  [ 80%]
tests/test_router.py::test_router_size_boundary_50mb PASSED              [ 83%]
tests/test_router.py::test_router_docs_under_50mb_python PASSED          [ 87%]
tests/test_router.py::test_router_docs_over_50mb_python PASSED           [ 90%]
tests/test_router.py::test_router_engine_overrides PASSED                [ 93%]
tests/test_router.py::test_router_rust_with_docs_fails PASSED            [ 96%]
tests/test_router.py::test_place_geometry_unit PASSED                    [100%]

============================== 31 passed in 2.79s ==============================
```

### Bare `.venv/bin/pytest`

```text
tests/test_cli_and_engines.py .......................                    [ 74%]
tests/test_router.py ........                                            [100%]

============================== 31 passed in 2.94s ==============================
```

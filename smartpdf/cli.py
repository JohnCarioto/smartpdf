"""Command-line interface for smartpdf."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time
from typing import Sequence

from smartpdf import DEFAULT_PRODUCER, __version__
from smartpdf.py_engine import (
    DEFAULT_DPI,
    MM_TO_PT,
    PAGE_SIZE_A4_PT,
    PAGE_SIZE_LETTER_PT,
    convert_to_pdf,
)
from smartpdf.router import (
    RoutingError,
    classify_extension,
    decide,
    get_file_size,
    inspect,
    natural_sort_key,
)


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the smartpdf CLI."""
    parser = argparse.ArgumentParser(
        prog="smartpdf",
        description=(
            "Convert images (.jpg/.jpeg/.png/.webp) and rich documents "
            "(.md/.html/.docx) into a single PDF."
        ),
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Input file(s) or directory path(s) to convert",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help=(
            "Output PDF path (default: <input_stem>.pdf in current directory for "
            "a single file, otherwise output.pdf)"
        ),
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "rust", "python"],
        default="auto",
        help="Force rendering engine or select automatically (default: auto)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Recursively scan subdirectories when given a directory input",
    )
    parser.add_argument(
        "--page-size",
        choices=["fit", "a4", "letter"],
        default="fit",
        help="Target page size (default: fit)",
    )
    parser.add_argument(
        "--margin",
        type=float,
        default=None,
        metavar="MM",
        help="Page margin in millimeters (images default: 0; docs default: WeasyPrint default)",
    )
    parser.add_argument(
        "--fit",
        choices=["contain", "cover", "stretch"],
        default="contain",
        help="Image placement mode for a4/letter page sizes (default: contain)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show routing decision and sorted file list without writing a PDF",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit a single-line JSON summary to stdout",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Set PDF /Title metadata",
    )
    parser.add_argument(
        "--author",
        default=None,
        help="Set PDF /Author metadata (unset by default)",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress human summary output and non-error warnings",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print discovery and routing diagnostics to stderr",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"smartpdf {__version__}",
    )
    return parser


def _discover_inputs(
    raw_inputs: Sequence[str],
    recursive: bool,
) -> tuple[list[Path], list[Path]]:
    """Resolve positional CLI arguments into ordered supported and ignored file lists."""
    supported: list[Path] = []
    ignored: list[Path] = []

    for raw in raw_inputs:
        path = Path(raw)
        if not path.exists():
            raise ValueError(f"input path does not exist: '{raw}'")

        if path.is_file():
            if classify_extension(path) == "unsupported":
                raise ValueError(f"unsupported input file type: '{raw}'")
            supported.append(path)
        elif path.is_dir():
            iterator = path.rglob("*") if recursive else path.iterdir()
            entries = [entry for entry in iterator if entry.is_file()]
            entries.sort(key=lambda p: natural_sort_key(p.relative_to(path).as_posix()))
            for entry in entries:
                if classify_extension(entry) == "unsupported":
                    ignored.append(entry)
                else:
                    supported.append(entry)
        else:
            raise ValueError(f"input path is neither a file nor a directory: '{raw}'")

    if not supported:
        raise ValueError("no supported input files found")

    return supported, ignored


def _resolve_output_path(raw_inputs: Sequence[str], output_arg: str | None) -> Path:
    if output_arg is not None:
        return Path(output_arg)
    if len(raw_inputs) == 1:
        single = Path(raw_inputs[0])
        if single.is_file():
            return Path(f"{single.stem}.pdf")
    return Path("output.pdf")


def _validate_layout(page_size: str, margin_mm: float | None) -> None:
    if margin_mm is None:
        return
    if not math.isfinite(margin_mm) or margin_mm < 0.0:
        raise ValueError(f"--margin must be >= 0, got {margin_mm}")
    if page_size in ("a4", "letter"):
        page_w, page_h = PAGE_SIZE_A4_PT if page_size == "a4" else PAGE_SIZE_LETTER_PT
        margin_pt = margin_mm * MM_TO_PT
        if 2.0 * margin_pt >= min(page_w, page_h):
            raise ValueError(
                f"--margin {margin_mm} mm is too large for --page-size {page_size}"
            )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code (0 ok, 1 runtime, 2 input/usage)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    # Step 1: Discover inputs and validate layout arguments.
    try:
        _validate_layout(args.page_size, args.margin)
        discovered_files, ignored_files = _discover_inputs(args.inputs, args.recursive)
    except ValueError as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 2

    output_path = _resolve_output_path(args.inputs, args.output)

    # Step 2: Inspect inputs and determine engine routing.
    try:
        stats = inspect(discovered_files)
        decision = decide(stats, engine_override=args.engine)
    except RoutingError as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 1

    # Emit non-error diagnostics/warnings strictly to stderr.
    if ignored_files and not args.quiet:
        print(
            f"smartpdf: warning: ignored {len(ignored_files)} unsupported file(s)",
            file=sys.stderr,
        )

    if args.verbose and not args.quiet:
        print(
            f"smartpdf: discovered {len(discovered_files)} supported file(s) "
            f"(images={stats.image_count}, docs={stats.doc_count}, "
            f"bytes={stats.total_bytes}), ignored={len(ignored_files)}",
            file=sys.stderr,
        )
        print(
            f"smartpdf: routed to engine={decision.engine} (reason: {decision.reason})",
            file=sys.stderr,
        )

    # Step 2b: Handle --dry-run without creating or modifying any output PDF.
    if args.dry_run:
        if args.json_output:
            payload = {
                "engine": decision.engine,
                "reason": decision.reason,
                "files": len(discovered_files),
                "pages": 0,
                "time_ms": 0,
                "output": str(output_path),
                "bytes": 0,
                "inputs": [
                    {"path": str(p), "bytes": get_file_size(p)}
                    for p in discovered_files
                ],
                "ignored": [str(p) for p in ignored_files],
            }
            print(json.dumps(payload))
        elif not args.quiet:
            print(
                f"smartpdf (dry-run): engine={decision.engine} "
                f"(reason: {decision.reason}) | files={len(discovered_files)} "
                f"| total_bytes={stats.total_bytes} | output={output_path}"
            )
            for p in discovered_files:
                print(f"  input: {p} ({get_file_size(p)} bytes)")
            for p in ignored_files:
                print(f"  ignored: {p}")
        return 0

    # Step 3: Execute conversion on selected engine.
    start = time.perf_counter()
    try:
        if decision.engine == "rust":
            try:
                from smartpdf import _native
            except ImportError as exc:
                print(
                    f"smartpdf: error: Rust native extension 'smartpdf._native' is not available "
                    f"({exc}). Build it with 'maturin develop --release' or pass '--engine python'.",
                    file=sys.stderr,
                )
                return 1

            image_margin_mm = 0.0 if args.margin is None else args.margin
            pages = _native.images_to_pdf(
                [str(p) for p in discovered_files],
                str(output_path),
                dpi=DEFAULT_DPI,
                page_size=args.page_size,
                margin_mm=image_margin_mm,
                fit=args.fit,
                title=args.title,
                author=args.author,
                producer=DEFAULT_PRODUCER,
            )
        else:
            pages = convert_to_pdf(
                discovered_files,
                output_path,
                dpi=DEFAULT_DPI,
                page_size=args.page_size,
                margin_mm=args.margin,
                fit=args.fit,
                title=args.title,
                author=args.author,
                producer=DEFAULT_PRODUCER,
            )
    except Exception as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 1

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    output_bytes = output_path.stat().st_size

    # Step 4: Print summary (JSON even under -q; silent if -q alone; else human line).
    if args.json_output:
        payload = {
            "engine": decision.engine,
            "reason": decision.reason,
            "files": len(discovered_files),
            "pages": pages,
            "time_ms": elapsed_ms,
            "output": str(output_path),
            "bytes": output_bytes,
        }
        print(json.dumps(payload))
    elif not args.quiet:
        print(
            f"smartpdf: engine={decision.engine} (reason: {decision.reason}) "
            f"| files={len(discovered_files)} | pages={pages} "
            f"| time={elapsed_ms} ms | output={output_path}"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())

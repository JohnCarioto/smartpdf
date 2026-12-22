"""Command-line interface for smartpdf."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import secrets
import shutil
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
    iter_directory_files,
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


class InputReadError(OSError):
    """Raised when an input directory cannot be listed (runtime I/O failure, exit 1)."""


def _discover_inputs(
    raw_inputs: Sequence[str],
    recursive: bool,
) -> tuple[list[Path], list[Path]]:
    """Resolve positional CLI arguments into ordered supported and ignored file lists.

    Raises ``ValueError`` for usage/input errors (exit 2) and ``InputReadError``
    when a directory cannot be read (exit 1).
    """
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
            try:
                entries = iter_directory_files(path, recursive)
            except OSError as exc:
                where = exc.filename if exc.filename is not None else raw
                reason = exc.strerror or exc
                raise InputReadError(f"cannot read input directory '{where}': {reason}") from exc
            for entry in entries:
                if classify_extension(entry) == "unsupported":
                    ignored.append(entry)
                else:
                    supported.append(entry)
        else:
            raise ValueError(f"input path is neither a file nor a directory: '{raw}'")

    if not supported:
        detail = f" (ignored {len(ignored)} unsupported file(s))" if ignored else ""
        hint = "" if recursive else "; use -r/--recursive to scan subdirectories"
        raise ValueError(f"no supported input files found{detail}{hint}")

    return supported, ignored


def _resolve_output_path(raw_inputs: Sequence[str], output_arg: str | None) -> Path:
    if output_arg is not None:
        return Path(output_arg)
    if len(raw_inputs) == 1:
        single = Path(raw_inputs[0])
        if single.is_file():
            return Path(f"{single.stem}.pdf")
    return Path("output.pdf")


def _validate_output(output_path: Path, inputs: Sequence[Path]) -> None:
    """Reject output paths that cannot be written or would clobber an input file."""
    if output_path.is_dir():
        raise ValueError(f"output path is a directory: '{output_path}'")
    parent = output_path.parent
    if not parent.is_dir():
        raise ValueError(f"output directory does not exist: '{parent}'")
    if output_path.exists():
        for candidate in inputs:
            try:
                same = os.path.samefile(candidate, output_path)
            except OSError:
                same = False
            if same:
                raise ValueError(
                    f"output path '{output_path}' is also an input file; "
                    "refusing to overwrite it"
                )


def _temp_output_for(final_path: Path) -> Path:
    """Return a unique sibling temp path so a failed run never leaves a partial PDF."""
    token = secrets.token_hex(4)
    return final_path.with_name(f".{final_path.name}.{os.getpid()}.{token}.smartpdf-tmp")


def _finalize_output(tmp_path: Path, final_path: Path) -> None:
    """Atomically move the finished temp PDF over the requested output path."""
    if final_path.exists():
        # Keep the permission bits of a PDF that is being regenerated.
        try:
            shutil.copymode(final_path, tmp_path)
        except OSError:
            pass
    os.replace(tmp_path, final_path)


def _validate_layout(page_size: str, margin_mm: float | None) -> None:
    if margin_mm is None:
        return
    if not math.isfinite(margin_mm) or margin_mm < 0.0:
        raise ValueError(f"--margin must be a finite number >= 0, got {margin_mm}")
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
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("smartpdf: interrupted", file=sys.stderr)
        return 130


def _run(args: argparse.Namespace) -> int:
    # Step 1: Discover inputs and validate layout and output arguments.
    try:
        _validate_layout(args.page_size, args.margin)
        discovered_files, ignored_files = _discover_inputs(args.inputs, args.recursive)
        output_path = _resolve_output_path(args.inputs, args.output)
        _validate_output(output_path, discovered_files)
    except InputReadError as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 2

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

    # Step 3: Execute conversion on selected engine. Write to a sibling temp
    # file and atomically rename it so failures never leave a partial PDF or
    # clobber a previous output.
    final_path = output_path.resolve() if output_path.is_symlink() else output_path
    tmp_path = _temp_output_for(final_path)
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
                str(tmp_path),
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
                tmp_path,
                dpi=DEFAULT_DPI,
                page_size=args.page_size,
                margin_mm=args.margin,
                fit=args.fit,
                title=args.title,
                author=args.author,
                producer=DEFAULT_PRODUCER,
            )
        _finalize_output(tmp_path, final_path)
    except Exception as exc:
        _discard(tmp_path)
        print(f"smartpdf: error: {exc}", file=sys.stderr)
        return 1
    except BaseException:
        _discard(tmp_path)
        raise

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


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())

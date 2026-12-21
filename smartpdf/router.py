"""Pure input inspection and engine routing logic for smartpdf."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, Sequence

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".html", ".docx"})
SUPPORTED_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | DOC_EXTENSIONS

RUST_IMAGE_THRESHOLD: int = 20
RUST_SIZE_THRESHOLD_BYTES: int = 50 * 1024 * 1024  # 50 MiB (52,428,800 bytes)

EngineName = Literal["rust", "python"]
FileKind = Literal["image", "doc", "unsupported"]

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")


class RoutingError(ValueError):
    """Raised when the requested engine cannot process the provided inputs."""


@dataclass(frozen=True)
class InputStats:
    """Summary statistics collected from resolved input paths."""

    files: tuple[Path, ...]
    image_count: int
    doc_count: int
    total_bytes: int


@dataclass(frozen=True)
class Decision:
    """Engine selection outcome and human-readable explanation."""

    engine: EngineName
    reason: str


def natural_sort_key(text: str) -> tuple[tuple[tuple[int, int | str], ...], str]:
    """Return a deterministic natural-sort key comparing numeric runs as integers."""
    parts = _NATURAL_SPLIT_RE.split(text)
    tokens: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    return (tuple(tokens), text)


def classify_extension(path: Path) -> FileKind:
    """Classify a file path by its lowercase extension."""
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in DOC_EXTENSIONS:
        return "doc"
    return "unsupported"


def get_file_size(path: Path) -> int:
    """Return file size in bytes (separated for straightforward test monkeypatching)."""
    return path.stat().st_size


def inspect(paths: Sequence[Path]) -> InputStats:
    """Inspect resolved input files and collect counts and total byte size."""
    image_count = 0
    doc_count = 0
    total_bytes = 0

    for path in paths:
        kind = classify_extension(path)
        if kind == "image":
            image_count += 1
        elif kind == "doc":
            doc_count += 1
        else:
            raise RoutingError(f"unsupported file type: '{path}'")
        total_bytes += get_file_size(path)

    return InputStats(
        files=tuple(paths),
        image_count=image_count,
        doc_count=doc_count,
        total_bytes=total_bytes,
    )


def decide(stats: InputStats, engine_override: str = "auto") -> Decision:
    """Select the rendering engine ('rust' or 'python') from input statistics."""
    mode = engine_override.lower()

    if mode == "rust":
        if stats.doc_count > 0:
            raise RoutingError(
                "Rust engine supports images only (.jpg, .jpeg, .png, .webp); "
                "rich documents require --engine python or --engine auto"
            )
        return Decision(engine="rust", reason="forced by --engine rust")

    if mode == "python":
        return Decision(engine="python", reason="forced by --engine python")

    if mode != "auto":
        raise RoutingError(
            f"invalid engine '{engine_override}': expected 'auto', 'rust', or 'python'"
        )

    if stats.doc_count > 0:
        if stats.total_bytes > RUST_SIZE_THRESHOLD_BYTES:
            return Decision(
                engine="python",
                reason="rich documents present (overrides > 50 MiB threshold)",
            )
        return Decision(engine="python", reason="rich documents present")

    if stats.image_count >= RUST_IMAGE_THRESHOLD:
        return Decision(
            engine="rust",
            reason=f"{stats.image_count} images >= {RUST_IMAGE_THRESHOLD} threshold",
        )

    if stats.total_bytes > RUST_SIZE_THRESHOLD_BYTES:
        return Decision(engine="rust", reason="total size > 50 MiB threshold")

    return Decision(
        engine="python",
        reason=f"< {RUST_IMAGE_THRESHOLD} images and <= 50 MiB",
    )

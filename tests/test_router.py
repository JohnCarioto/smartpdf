"""Unit tests for smartpdf.router and pure placement geometry."""

from __future__ import annotations

from pathlib import Path
import pytest

from smartpdf.py_engine import MM_TO_PT, PAGE_SIZE_A4_PT, place
from smartpdf.router import (
    RUST_SIZE_THRESHOLD_BYTES,
    InputStats,
    RoutingError,
    decide,
    inspect,
)
from tests.conftest import make_rgb_image, make_sample_docx, make_sample_html, make_sample_markdown


def test_router_19_images_python(tmp_path: Path) -> None:
    paths = [make_rgb_image(tmp_path / f"img_{i}.png", (20, 20)) for i in range(19)]
    stats = inspect(paths)
    decision = decide(stats, engine_override="auto")
    assert decision.engine == "python"
    assert "20" in decision.reason


def test_router_20_images_rust(tmp_path: Path) -> None:
    paths = [make_rgb_image(tmp_path / f"img_{i}.png", (20, 20)) for i in range(20)]
    stats = inspect(paths)
    decision = decide(stats, engine_override="auto")
    assert decision.engine == "rust"
    assert "20" in decision.reason


def test_router_size_boundary_50mb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    img = make_rgb_image(tmp_path / "big.png", (20, 20))

    # Exactly 50 MiB -> python
    monkeypatch.setattr("smartpdf.router.get_file_size", lambda _p: RUST_SIZE_THRESHOLD_BYTES)
    stats_eq = inspect([img])
    assert stats_eq.total_bytes == 50 * 1024 * 1024
    assert decide(stats_eq, engine_override="auto").engine == "python"

    # 50 MiB + 1 byte -> rust
    monkeypatch.setattr(
        "smartpdf.router.get_file_size", lambda _p: RUST_SIZE_THRESHOLD_BYTES + 1
    )
    stats_over = inspect([img])
    decision_over = decide(stats_over, engine_override="auto")
    assert decision_over.engine == "rust"
    assert "50 MiB" in decision_over.reason


def test_router_docs_under_50mb_python(tmp_path: Path) -> None:
    md = make_sample_markdown(tmp_path / "doc.md")
    stats = inspect([md])
    decision = decide(stats, engine_override="auto")
    assert decision.engine == "python"
    assert "document" in decision.reason.lower()


def test_router_docs_over_50mb_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    md = make_sample_markdown(tmp_path / "huge.md")
    monkeypatch.setattr(
        "smartpdf.router.get_file_size", lambda _p: RUST_SIZE_THRESHOLD_BYTES + 1024
    )
    stats = inspect([md])
    decision = decide(stats, engine_override="auto")
    assert decision.engine == "python"
    assert "document" in decision.reason.lower()
    assert "50 MiB" in decision.reason


def test_router_engine_overrides() -> None:
    many_images = InputStats(
        files=tuple(Path(f"img_{i}.png") for i in range(500)),
        image_count=500,
        doc_count=0,
        total_bytes=500 * 1024,
    )
    dec_py = decide(many_images, engine_override="python")
    assert dec_py.engine == "python"
    assert "python" in dec_py.reason

    few_images = InputStats(
        files=(Path("a.png"), Path("b.png")),
        image_count=2,
        doc_count=0,
        total_bytes=2048,
    )
    dec_rs = decide(few_images, engine_override="rust")
    assert dec_rs.engine == "rust"
    assert "rust" in dec_rs.reason


def test_router_rust_with_docs_fails(tmp_path: Path) -> None:
    md = make_sample_markdown(tmp_path / "a.md")
    html = make_sample_html(tmp_path / "b.html")
    docx = make_sample_docx(tmp_path / "c.docx")

    for doc_path in (md, html, docx):
        stats = inspect([doc_path])
        with pytest.raises(RoutingError, match="Rust engine supports images only"):
            decide(stats, engine_override="rust")


def test_place_geometry_unit() -> None:
    margin_pt = 10.0 * MM_TO_PT
    x, y, w, h = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, "contain")
    assert abs(x - 28.35) <= 0.02
    assert abs(y - 286.30) <= 0.02
    assert abs(w - 538.58) <= 0.02
    assert abs(h - 269.29) <= 0.02

    avail_w = PAGE_SIZE_A4_PT[0] - 2.0 * margin_pt
    avail_h = PAGE_SIZE_A4_PT[1] - 2.0 * margin_pt

    cx, cy, cw, ch = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, "cover")
    assert abs(ch - avail_h) <= 0.01
    assert abs(cw - avail_h * 2.0) <= 0.01
    assert abs(cy - margin_pt) <= 0.01
    assert cx < margin_pt

    sx, sy, sw, sh = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, "stretch")
    assert abs(sx - margin_pt) <= 0.01
    assert abs(sy - margin_pt) <= 0.01
    assert abs(sw - avail_w) <= 0.01
    assert abs(sh - avail_h) <= 0.01

"""Reads must be bounded in memory, not merely bounded in output.

`SECURITY.md` guarantee 7 claims a caller cannot exhaust memory. Before these
tests, `read_file` loaded the entire file and only then truncated, so a single
request against one oversized file inside an allowlisted root allocated the
whole thing.
"""

from __future__ import annotations

import tracemalloc
from pathlib import Path

import pytest

from personal_mcp_bridge.bridge import ReadOnlyBridge, _read_bounded_bytes

ONE_MB = 1024 * 1024


def _sparse_file(path: Path, size: int) -> Path:
    """A large file that costs no real disk space."""
    with open(path, "wb") as handle:
        handle.truncate(size)
    return path


def test_read_bounded_bytes_reports_truncation(tmp_path: Path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"abcdefghij")
    assert _read_bounded_bytes(path, 4) == (b"abcd", True)
    assert _read_bounded_bytes(path, 10) == (b"abcdefghij", False)
    assert _read_bounded_bytes(path, 99) == (b"abcdefghij", False)


def test_read_file_does_not_load_whole_file(registry, sample_root: Path):
    """The regression test for the finding: 400 MB in, 64 KB out, bounded peak."""
    _sparse_file(sample_root / "big.bin", 400 * ONE_MB)
    bridge = ReadOnlyBridge(registry, max_read_bytes=64 * 1024)

    tracemalloc.start()
    try:
        out = bridge.read_file("notes", "big.bin")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert out["truncated"] is True
    assert out["bytes"] == 64 * 1024
    # Pre-fix this peaked at ~400 MB.
    assert peak < 8 * ONE_MB, f"peak allocation was {peak / 1e6:.0f} MB"


def test_partial_utf8_sequence_does_not_raise(registry, sample_root: Path):
    """Cutting mid-sequence must degrade to U+FFFD, not blow up."""
    (sample_root / "multi.txt").write_text("한글" * 100, "utf-8")
    bridge = ReadOnlyBridge(registry, max_read_bytes=7)  # splits a 3-byte char
    out = bridge.read_file("notes", "multi.txt")
    assert out["truncated"] is True
    assert "\ufffd" in out["content"]


# --------------------------------------------------------------------------- #
# Range and tail: bounded slices of files larger than the search cap
# --------------------------------------------------------------------------- #


@pytest.fixture
def big_text(sample_root: Path) -> Path:
    """~5.4 MB of numbered lines, well past the 1 MB search cap."""
    path = sample_root / "huge.txt"
    path.write_text("".join(f"line{n}\n" for n in range(1, 500_001)), "utf-8")
    return path


def test_read_file_range_works_above_search_cap(registry, big_text: Path):
    """This raised ValueError before: range reused the whole-file search cap."""
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "huge.txt", start_line=3, line_count=2)
    assert out["content"] == "line3\nline4\n"
    assert out["start_line"] == 3
    assert out["end_line"] == 4
    assert out["total_lines"] == 500_000


def test_tail_file_works_above_search_cap(registry, big_text: Path):
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "huge.txt", last_lines=2)
    assert out["content"] == "line499999\nline500000\n"
    assert out["start_line"] == 499_999
    assert out["end_line"] == 500_000


def test_range_and_tail_stay_memory_bounded(registry, big_text: Path):
    bridge = ReadOnlyBridge(registry)
    tracemalloc.start()
    try:
        bridge.read_file_range("notes", "huge.txt", start_line=1, line_count=5)
        bridge.tail_file("notes", "huge.txt", last_lines=5)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * ONE_MB, f"peak allocation was {peak / 1e6:.1f} MB"


def test_range_past_eof_returns_what_exists(registry, sample_root: Path):
    (sample_root / "short.txt").write_text("a\nb\nc\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "short.txt", start_line=99, line_count=10)
    assert out["content"] == ""
    assert out["total_lines"] == 3


def test_range_covers_whole_file_when_window_is_larger(registry, sample_root: Path):
    (sample_root / "short.txt").write_text("a\nb\nc\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "short.txt", start_line=1, line_count=100)
    assert out["content"] == "a\nb\nc\n"
    assert out["end_line"] == 3
    assert out["total_lines"] == 3


def test_final_line_without_newline_is_returned(registry, sample_root: Path):
    (sample_root / "noeol.txt").write_text("first\nsecond", "utf-8")
    bridge = ReadOnlyBridge(registry)
    assert bridge.tail_file("notes", "noeol.txt", last_lines=1)["content"] == "second"
    out = bridge.read_file_range("notes", "noeol.txt", start_line=1, line_count=5)
    assert out["content"] == "first\nsecond"
    assert out["total_lines"] == 2


def test_tail_of_single_enormous_line_is_clamped(registry, sample_root: Path):
    """maxlen bounds the window; the per-line clamp bounds each entry."""
    (sample_root / "oneline.txt").write_text("z" * 2_000_000, "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "oneline.txt", last_lines=10, max_chars=500)
    assert len(out["content"]) == 500
    assert out["truncated"] is True


# --------------------------------------------------------------------------- #
# Document parse cap
# --------------------------------------------------------------------------- #


def test_oversized_document_is_refused_before_parsing(registry, sample_root: Path):
    """Parser libraries read whole files, so size is checked before dispatch."""
    pytest.importorskip("openpyxl")
    _sparse_file(sample_root / "huge.xlsx", 40 * ONE_MB)
    bridge = ReadOnlyBridge(registry)
    with pytest.raises(ValueError, match="parse cap"):
        bridge.read_file("notes", "huge.xlsx")

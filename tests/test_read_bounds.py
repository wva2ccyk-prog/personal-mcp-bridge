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


# --------------------------------------------------------------------------- #
# Chunked streaming scanner: no-newline files, UTF-8 splits, CRLF, empty files
# --------------------------------------------------------------------------- #


def test_scanner_handles_utf8_split_across_chunks(tmp_path: Path):
    """Every 3-byte char straddles the 2-byte chunk boundary."""
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "multi.txt"
    path.write_bytes("한글한글".encode("utf-8"))
    lines = list(iter_streaming_lines(path, max_line_chars=100, chunk_bytes=2))
    assert [(l.text, l.clipped, l.terminated) for l in lines] == [
        ("한글한글", False, False)
    ]


def test_scanner_preserves_replacement_char_for_invalid_utf8(tmp_path: Path):
    """Invalid bytes must degrade to U+FFFD exactly like errors=\"replace\"."""
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "bad.txt"
    path.write_bytes(b"abc\xffdef")
    lines = list(iter_streaming_lines(path, max_line_chars=100, chunk_bytes=3))
    assert lines[0].text == "abc\ufffddef"


def test_scanner_clips_without_retaining_an_oversized_physical_line(tmp_path: Path):
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "oneline.txt"
    path.write_bytes(b"z" * 100_000 + b"\nrest")
    lines = list(iter_streaming_lines(path, max_line_chars=10))
    assert lines[0].text == "z" * 10
    assert lines[0].clipped is True
    assert lines[0].terminated is True
    assert lines[1].text == "rest"
    assert lines[1].clipped is False


def test_scanner_handles_crlf_and_empty_lines(tmp_path: Path):
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "crlf.txt"
    path.write_bytes(b"a\r\n\r\nb\r\n")
    lines = list(iter_streaming_lines(path, max_line_chars=100))
    assert [(l.text, l.terminated) for l in lines] == [
        ("a", True),
        ("", True),
        ("b", True),
    ]


def test_scanner_crlf_split_across_chunks(tmp_path: Path):
    """A CRLF pair straddling a chunk boundary is still one terminator."""
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "split.txt"
    path.write_bytes(b"ab\r\ncd")
    lines = list(iter_streaming_lines(path, max_line_chars=100, chunk_bytes=3))
    assert [(l.text, l.terminated) for l in lines] == [
        ("ab", True),
        ("cd", False),
    ]


def test_scanner_empty_file_yields_nothing(tmp_path: Path):
    from personal_mcp_bridge.text_stream import iter_streaming_lines

    path = tmp_path / "empty.txt"
    path.write_bytes(b"")
    assert list(iter_streaming_lines(path, max_line_chars=100)) == []


def test_tail_memory_stays_bounded_for_no_newline_file(registry, sample_root: Path):
    """The regression test: peak allocation must not scale with file size.

    A 64 MB file with no newline at all is one physical line. The old
    text-mode iteration materialised the whole line; the chunked scanner keeps
    only the clipped prefix, so peak allocation stays far below the file size.
    """
    _sparse_file(sample_root / "flat.bin", 64 * ONE_MB)  # one giant line of NULs
    bridge = ReadOnlyBridge(registry, max_read_bytes=128_000)
    tracemalloc.start()
    try:
        out = bridge.tail_file("notes", "flat.bin", last_lines=5, max_chars=500)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(out["content"]) == 500
    assert out["truncated"] is True
    assert out["total_lines"] == 1
    assert peak < 2 * ONE_MB, f"peak allocation was {peak / 1e6:.1f} MB"


def test_range_memory_stays_bounded_for_no_newline_file(registry, sample_root: Path):
    _sparse_file(sample_root / "flat.bin", 32 * ONE_MB)
    bridge = ReadOnlyBridge(registry)
    tracemalloc.start()
    try:
        out = bridge.read_file_range(
            "notes", "flat.bin", start_line=1, line_count=3, max_chars=500
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(out["content"]) == 500
    assert out["truncated"] is True
    assert peak < 2 * ONE_MB, f"peak allocation was {peak / 1e6:.1f} MB"


def test_utf8_char_straddling_64k_chunk_decodes_correctly(registry, sample_root: Path):
    """The default 64 KiB chunk cuts a 3-byte character in half."""
    (sample_root / "straddle.txt").write_bytes(
        b"a" * 65535 + "한".encode("utf-8") + b"\nrest"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "straddle.txt", start_line=1, line_count=5)
    assert out["content"] == "a" * 65535 + "한\nrest"
    assert out["total_lines"] == 2


def test_http_read_range_start_line_bounds_are_enforced(registry, sample_root: Path):
    """Direct HTTP handling must refuse out-of-range start_line/line_count
    with invalid-argument instead of silently clamping them."""
    from starlette.testclient import TestClient

    from personal_mcp_bridge.server import create_app

    client = TestClient(
        create_app(registry), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )
    for params, bad in (
        ({"start_line": "1000001"}, "start_line"),
        ({"start_line": "0"}, "start_line"),
        ({"start_line": "not-a-number"}, "start_line"),
        ({"line_count": "1001"}, "line_count"),
        ({"line_count": "0"}, "line_count"),
    ):
        response = client.get(
            "/read-range",
            params={"root": "notes", "path": "welcome.md", **params},
        )
        assert response.status_code == 400, params
        assert response.json()["error"] == "invalid-argument"

    ok = client.get(
        "/read-range",
        params={"root": "notes", "path": "welcome.md", "start_line": "1000000"},
    )
    assert ok.status_code == 200
    assert ok.json()["total_lines"] == 2


def test_range_and_tail_handle_crlf(registry, sample_root: Path):
    (sample_root / "crlf.txt").write_bytes(b"one\r\ntwo\r\nthree")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "crlf.txt", start_line=1, line_count=5)
    assert out["content"] == "one\ntwo\nthree"
    assert out["total_lines"] == 3
    assert bridge.tail_file("notes", "crlf.txt", last_lines=2)["content"] == "two\nthree"


def test_range_and_tail_of_empty_file(registry, sample_root: Path):
    (sample_root / "empty.txt").write_text("", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "empty.txt", start_line=1, line_count=5)
    assert out["content"] == ""
    assert out["total_lines"] == 0
    assert out["truncated"] is False
    tail = bridge.tail_file("notes", "empty.txt", last_lines=5)
    assert tail["content"] == ""
    assert tail["total_lines"] == 0


def test_tail_enforces_one_global_budget_not_last_lines_times_max_chars(
    registry, sample_root: Path
):
    """100 lines with a 100-char budget: the window keeps only the last lines
    that fit (lines 87-100 = 99 chars) and marks the discarded earlier content
    as truncated, instead of retaining ``last_lines x max_chars`` characters."""
    (sample_root / "many.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 101)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "many.txt", last_lines=1000, max_chars=100)
    assert out["content"] == "".join(f"line{n}\n" for n in range(87, 101))
    assert len(out["content"]) <= 100
    assert out["start_line"] == 87
    assert out["truncated"] is True


def test_range_budget_exhaustion_is_reported(registry, sample_root: Path):
    (sample_root / "many.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 11)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range(
        "notes", "many.txt", start_line=1, line_count=100, max_chars=20
    )
    # The first line (6 chars) fits; the second pushes past the budget, so the
    # output stops there and truncation is reported.
    assert out["content"].startswith("line1\n")
    assert out["truncated"] is True
    assert len(out["content"]) <= 20


# --------------------------------------------------------------------------- #
# Tail window accounting: unbounded deque + explicit budget/line-count limits
# --------------------------------------------------------------------------- #


def test_tail_does_not_lose_valid_lines_to_stale_budget(registry, sample_root: Path):
    """The review regression: an auto-evicted deque left `used` stale, so the
    budget loop later dropped a line that should have been returned."""
    (sample_root / "regress.txt").write_text(
        "aaa\naaa\naaa\naaa\naaa\nbbbbbbb", "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "regress.txt", last_lines=2, max_chars=20)
    assert out["content"] == "aaa\nbbbbbbb"
    assert out["start_line"] == 5
    assert out["end_line"] == 6
    assert out["total_lines"] == 6
    assert out["truncated"] is False


def test_tail_more_physical_lines_than_last_lines(registry, sample_root: Path):
    (sample_root / "many.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 21)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "many.txt", last_lines=3, max_chars=1_000_000)
    assert out["content"] == "line18\nline19\nline20\n"
    assert out["start_line"] == 18
    assert out["end_line"] == 20
    assert out["total_lines"] == 20
    assert out["truncated"] is False


def test_tail_unequal_line_lengths_within_line_count(registry, sample_root: Path):
    """Mixed short and long lines where the line-count limit is the binding one
    must all be retained, and truncated must stay False."""
    (sample_root / "mixed.txt").write_text("a\nbbbbbbbbbb\nc\ndddddddddd\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "mixed.txt", last_lines=4, max_chars=100)
    assert out["content"] == "a\nbbbbbbbbbb\nc\ndddddddddd\n"
    assert out["start_line"] == 1
    assert out["truncated"] is False


def test_tail_long_final_line_after_many_short_lines(registry, sample_root: Path):
    """A final line that alone nearly fills the character budget must not cause
    the preceding short lines to be discarded as 'truncated budget'."""
    (sample_root / "hostile.txt").write_text(
        "".join("x\n" for _ in range(50)) + "y" * 250, "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "hostile.txt", last_lines=10, max_chars=300)
    # Window = 10 lines: the final 250-char line plus 9 preceding "x\n" lines
    # (18 + 250 = 268 <= 300), so nothing is dropped for the budget.
    assert out["content"] == "x\n" * 9 + "y" * 250
    assert out["start_line"] == 42
    assert out["total_lines"] == 51
    assert out["truncated"] is False


def test_tail_budget_larger_than_requested_window(registry, sample_root: Path):
    (sample_root / "few.txt").write_text("a\nb\nc\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "few.txt", last_lines=2, max_chars=1_000_000)
    assert out["content"] == "b\nc\n"
    assert out["truncated"] is False


def test_tail_budget_smaller_than_requested_window(registry, sample_root: Path):
    (sample_root / "wide.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 201)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "wide.txt", last_lines=2000, max_chars=40)
    # Only lines that fit the 40-char budget survive; earlier content is
    # truncated away, so truncated is True.
    assert out["truncated"] is True
    assert len(out["content"]) <= 40
    assert out["content"].endswith("line200\n")


def test_tail_exactly_full_line_count(registry, sample_root: Path):
    (sample_root / "exact.txt").write_text("a\nb\nc\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "exact.txt", last_lines=3, max_chars=100)
    assert out["content"] == "a\nb\nc\n"
    assert out["truncated"] is False


def test_tail_exactly_full_character_budget(registry, sample_root: Path):
    (sample_root / "tight.txt").write_text("ab\ncd\nef\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "tight.txt", last_lines=10, max_chars=9)
    # "ab\n"+"cd\n"+"ef\n" = 3+3+3 = 9 chars: exactly on budget, no drop.
    assert out["content"] == "ab\ncd\nef\n"
    assert out["truncated"] is False


def test_tail_last_lines_one(registry, sample_root: Path):
    (sample_root / "one.txt").write_text("first\nsecond\nthird\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "one.txt", last_lines=1, max_chars=100)
    assert out["content"] == "third\n"
    assert out["start_line"] == 3
    assert out["truncated"] is False


def test_tail_empty_file_after_rework(registry, sample_root: Path):
    (sample_root / "empty2.txt").write_bytes(b"")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "empty2.txt", last_lines=5, max_chars=100)
    assert out["content"] == ""
    assert out["total_lines"] == 0
    assert out["truncated"] is False


def test_tail_final_line_without_newline_after_rework(registry, sample_root: Path):
    (sample_root / "noeol2.txt").write_text("one\ntwo\nthree", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "noeol2.txt", last_lines=2, max_chars=100)
    assert out["content"] == "two\nthree"
    assert out["truncated"] is False


def test_tail_crlf_after_rework(registry, sample_root: Path):
    (sample_root / "crlf2.txt").write_bytes(b"one\r\ntwo\r\nthree")
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "crlf2.txt", last_lines=2, max_chars=100)
    assert out["content"] == "two\nthree"
    assert out["truncated"] is False

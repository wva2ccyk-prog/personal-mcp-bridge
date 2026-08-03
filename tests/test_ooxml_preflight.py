"""OOXML archive-bomb preflight checks.

DOCX/PPTX/XLSX are ZIP containers, so a small compressed file can declare a
very large decompressed payload. The preflight inspects the ZIP directory
before any parser runs and refuses archives with too many members, excessive
total/single-member uncompressed sizes, excessive compression ratios,
encrypted entries, absolute member paths, traversal components, or invalid
ZIP structure. All fixtures are small synthetic archives.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from personal_mcp_bridge.config import load_doc_preflight_limits
from personal_mcp_bridge.ooxml import (
    ArchiveLimits,
    ArchivePreflightError,
    preflight_zip,
)

# Small test limits so every fixture stays tiny.
TINY = ArchiveLimits(
    max_members=5,
    max_total_uncompressed_bytes=1500,
    max_member_bytes=500,
    max_compression_ratio=10.0,
)


def _write_zip(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members:
            zf.writestr(name, data)
    return path


def test_valid_archive_passes_preflight(tmp_path: Path):
    path = _write_zip(
        tmp_path / "ok.docx",
        [("word/document.xml", b"<w:document/>"), ("_rels/.rels", b"<rels/>")],
    )
    preflight_zip(path, TINY)  # must not raise


def test_high_compression_ratio_is_rejected(tmp_path: Path):
    # Use a generous member cap so the ratio check fires first.
    big_member = ArchiveLimits(
        max_members=5, max_total_uncompressed_bytes=10_000_000,
        max_member_bytes=10_000_000, max_compression_ratio=10.0,
    )
    path = _write_zip(tmp_path / "bomb.docx", [("word/document.xml", b"a" * 1_000_000)])
    with pytest.raises(ArchivePreflightError, match="compression-ratio-exceeded"):
        preflight_zip(path, big_member)


def test_excessive_total_uncompressed_bytes_is_rejected(tmp_path: Path):
    lax_member = ArchiveLimits(
        max_members=5, max_total_uncompressed_bytes=1500,
        max_member_bytes=5000, max_compression_ratio=100,
    )
    path = _write_zip(
        tmp_path / "big.docx",
        [("a.xml", b"x" * 1000), ("b.xml", b"y" * 1000)],
    )
    with pytest.raises(ArchivePreflightError, match="total-size-exceeded"):
        preflight_zip(path, lax_member)


def test_excessive_member_count_is_rejected(tmp_path: Path):
    path = _write_zip(
        tmp_path / "many.docx",
        [(f"part{i}.xml", b"z") for i in range(6)],
    )
    with pytest.raises(ArchivePreflightError, match="too-many-members"):
        preflight_zip(path, TINY)


def test_oversized_single_member_is_rejected(tmp_path: Path):
    path = _write_zip(tmp_path / "big-member.docx", [("a.xml", b"x" * 1000)])
    with pytest.raises(ArchivePreflightError, match="member-size-exceeded"):
        preflight_zip(path, TINY)


@pytest.mark.parametrize(
    ("member_name", "reason"),
    [
        ("../evil.txt", "traversal-member-path"),
        ("a/../../evil.txt", "traversal-member-path"),
        ("..\\evil.txt", "traversal-member-path"),
        ("/etc/passwd", "absolute-member-path"),
        ("C:/Windows/evil.txt", "absolute-member-path"),
    ],
)
def test_unsafe_member_names_are_rejected(tmp_path: Path, member_name, reason):
    path = tmp_path / "evil.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo(member_name), b"evil")
        zf.writestr("word/document.xml", b"<w:document/>")
    with pytest.raises(ArchivePreflightError, match=reason):
        preflight_zip(path, TINY)


def test_encrypted_entry_flag_is_rejected(tmp_path: Path):
    path = tmp_path / "encrypted.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"<w:document/>")
    # zipfile clears general-purpose bit 0 when writing, so set it directly in
    # the entry's local header and central-directory flag fields.
    data = bytearray(path.read_bytes())
    data[6] |= 0x1  # local file header: general-purpose flags
    central = data.find(b"PK\x01\x02")
    assert central != -1
    data[central + 8] |= 0x1  # central directory: general-purpose flags
    path.write_bytes(bytes(data))
    with pytest.raises(ArchivePreflightError, match="encrypted-entry"):
        preflight_zip(path, TINY)


def test_invalid_zip_data_is_rejected(tmp_path: Path):
    path = tmp_path / "garbage.xlsx"
    path.write_bytes(b"this is not a zip archive at all")
    with pytest.raises(ArchivePreflightError, match="invalid-zip"):
        preflight_zip(path, TINY)


def test_truncated_zip_is_rejected(tmp_path: Path):
    path = _write_zip(tmp_path / "cut.docx", [("a.xml", b"data")])
    data = path.read_bytes()[: len(path.read_bytes()) // 2]
    path.write_bytes(data)
    with pytest.raises(ArchivePreflightError, match="invalid-zip"):
        preflight_zip(path, TINY)


def test_env_limits_are_configurable(monkeypatch):
    monkeypatch.setenv("BRIDGE_DOC_MAX_ARCHIVE_MEMBERS", "7")
    monkeypatch.setenv("BRIDGE_DOC_MAX_UNCOMPRESSED_BYTES", "999")
    monkeypatch.setenv("BRIDGE_DOC_MAX_MEMBER_BYTES", "333")
    monkeypatch.setenv("BRIDGE_DOC_MAX_COMPRESSION_RATIO", "42")
    limits = load_doc_preflight_limits()
    assert limits.max_members == 7
    assert limits.max_total_uncompressed_bytes == 999
    assert limits.max_member_bytes == 333
    assert limits.max_compression_ratio == 42


def test_default_limits_are_conservative_and_finite():
    limits = load_doc_preflight_limits()
    assert limits.max_members > 0
    assert limits.max_total_uncompressed_bytes > 0
    assert limits.max_member_bytes > 0
    assert limits.max_compression_ratio > 1


def test_preflight_does_not_extract_members_to_disk(tmp_path: Path):
    """The checks read only the ZIP directory: no member data is written."""
    path = _write_zip(
        tmp_path / "noextract.docx",
        [("word/document.xml", b"<w:document/>"), ("media/img.png", b"\x89PNG")],
    )
    preflight_zip(path, TINY)
    leftovers = [p for p in tmp_path.iterdir() if p.name != "noextract.docx"]
    assert leftovers == []

def test_zero_compressed_size_with_nonzero_payload_is_rejected(tmp_path: Path):
    """A manipulated central-directory entry declaring compress_size == 0 with
    file_size > 0 must not slip past the ratio check."""
    path = tmp_path / "zerocomp.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("word/document.xml", b"abcd")
    data = bytearray(path.read_bytes())
    central = data.find(b"PK\x01\x02")
    assert central != -1
    # Central directory compressed-size field is a 4-byte little-endian value
    # at offset +20 from the record start.
    data[central + 20 : central + 24] = (0).to_bytes(4, "little")
    path.write_bytes(bytes(data))

    # Sanity: zipfile still parses the central directory and reports the
    # doctored sizes.
    with zipfile.ZipFile(path) as zf:
        info = zf.infolist()[0]
        assert info.file_size == 4
        assert info.compress_size == 0

    with pytest.raises(ArchivePreflightError, match="compression-ratio-exceeded"):
        preflight_zip(path, TINY)

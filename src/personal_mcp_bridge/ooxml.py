"""OOXML archive-bomb preflight checks for .docx/.pptx/.xlsx.

These formats are ZIP containers: a small compressed file can declare a very
large decompressed payload, and parser libraries may read large chunks of it.
Before a third-party parser touches the archive, inspect the ZIP directory
(no extraction to disk) and refuse archives that exceed the configured member
count, total uncompressed size, single-member size, or compression ratio, or
that contain encrypted entries, absolute member paths, or traversal
components, or that are not valid ZIP files at all.

PDF files are not ZIP containers, so they remain governed by the normal
document file-size limit and are not preflighted here.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

#: General-purpose bit 0 of a ZIP entry: the entry is encrypted.
_FLAG_ENCRYPTED = 0x1

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


class ArchivePreflightError(ValueError):
    """Raised when an OOXML archive violates a preflight limit.

    The message is a stable reason string (``too-many-members``,
    ``total-size-exceeded``, ``member-size-exceeded``,
    ``compression-ratio-exceeded``, ``encrypted-entry``,
    ``absolute-member-path``, ``traversal-member-path``, ``invalid-zip``).
    """


@dataclass(frozen=True)
class ArchiveLimits:
    """Conservative caps applied to every OOXML archive before parsing."""

    max_members: int
    max_total_uncompressed_bytes: int
    max_member_bytes: int
    max_compression_ratio: float


def preflight_zip(path: Path, limits: ArchiveLimits) -> None:
    """Inspect ``path`` as a ZIP archive; raise :class:`ArchivePreflightError`.

    Only the central directory is read; nothing is extracted to disk and no
    member data is decompressed.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, NotImplementedError) as exc:
        raise ArchivePreflightError("invalid-zip") from exc

    if len(infos) > limits.max_members:
        raise ArchivePreflightError("too-many-members")

    total_uncompressed = 0
    for info in infos:
        if info.flag_bits & _FLAG_ENCRYPTED:
            raise ArchivePreflightError("encrypted-entry")

        # Normalise separators so a Windows-style traversal name
        # ("..\\evil.txt") is judged the same as a POSIX one.
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or _DRIVE_LETTER_RE.match(name):
            raise ArchivePreflightError("absolute-member-path")
        parts = PurePosixPath(name).parts
        if ".." in parts:
            raise ArchivePreflightError("traversal-member-path")

        if info.file_size > limits.max_member_bytes:
            raise ArchivePreflightError("member-size-exceeded")
        total_uncompressed += info.file_size
        if info.file_size > 0 and info.compress_size == 0:
            # A nonzero payload declared as compressing to zero bytes is a
            # manipulated directory entry; treat it as an implausible ratio.
            raise ArchivePreflightError("compression-ratio-exceeded")
        if (
            info.compress_size > 0
            and info.file_size / info.compress_size > limits.max_compression_ratio
        ):
            raise ArchivePreflightError("compression-ratio-exceeded")

    if total_uncompressed > limits.max_total_uncompressed_bytes:
        raise ArchivePreflightError("total-size-exceeded")

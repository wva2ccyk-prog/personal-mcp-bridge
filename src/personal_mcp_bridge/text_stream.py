"""Bounded streaming line scanner for range and tail reads.

Why not text-mode iteration? ``for line in handle`` materialises one whole
logical line before yielding it, so a single file containing one enormous line
(or no newline at all) forces an allocation proportional to the file size even
when only a few characters are wanted. These helpers instead:

- read the file in fixed-size byte chunks,
- decode incrementally, so UTF-8 sequences split across chunk boundaries
  decode correctly and invalid bytes still become U+FFFD exactly as a bulk
  ``errors="replace"`` decode would,
- clip each logical line to ``max_line_chars`` characters and consume the rest
  of an oversized physical line without retaining it,
- treat LF as the line terminator and strip a CR immediately before it
  (CRLF); any other CR is content,
- yield the final line of a file that does not end with a newline, and yield
  nothing for an empty file.

Memory stays bounded by one chunk plus the current line's clipped prefix,
independent of file size and of physical line length.
"""

from __future__ import annotations

import codecs
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

DEFAULT_CHUNK_BYTES = 64 * 1024


class StreamedLine(NamedTuple):
    text: str
    clipped: bool
    terminated: bool


def iter_streaming_lines(
    path: Path,
    *,
    max_line_chars: int,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> Iterator[StreamedLine]:
    """Yield ``StreamedLine`` per logical line of a UTF-8 text file.

    ``text`` never exceeds ``max_line_chars`` characters; when the physical
    line is longer, the remainder is consumed and discarded and ``clipped``
    is True. ``terminated`` is True when the line ended with a newline (so a
    final line without a trailing newline carries ``terminated=False``).
    """
    if max_line_chars < 1:
        raise ValueError("max_line_chars must be >= 1")
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts: list[str] = []
    length = 0
    clipped = False
    # A '\r' held back at the end of a chunk: it may be the CR of a CRLF pair
    # whose LF arrives with the next chunk.
    pending_cr = False

    def emit(terminated: bool) -> StreamedLine:
        nonlocal parts, length, clipped
        line = StreamedLine("".join(parts), clipped, terminated)
        parts = []
        length = 0
        clipped = False
        return line

    def add(chars: str) -> None:
        nonlocal length, clipped
        if not chars:
            return
        if length >= max_line_chars:
            clipped = True
            return
        room = max_line_chars - length
        if len(chars) > room:
            parts.append(chars[:room])
            length += room
            clipped = True
        else:
            parts.append(chars)
            length += len(chars)

    with path.open("rb") as handle:
        while True:
            raw = handle.read(chunk_bytes)
            if not raw:
                break
            text = decoder.decode(raw)
            if pending_cr:
                if text.startswith("\n"):
                    yield emit(terminated=True)
                    text = text[1:]
                else:
                    # The held-back '\r' is not followed by '\n': it is content.
                    add("\r")
                pending_cr = False
            if not text:
                continue
            pieces = text.split("\n")
            for piece in pieces[:-1]:
                if piece.endswith("\r"):
                    piece = piece[:-1]
                add(piece)
                yield emit(terminated=True)
            tail = pieces[-1]
            if tail.endswith("\r"):
                # Might be the CR of a CRLF split across chunks; hold it back.
                tail = tail[:-1]
                pending_cr = True
            add(tail)

        # Flush whatever the decoder still holds (e.g. a partial multibyte
        # sequence at EOF, which becomes U+FFFD under errors="replace").
        final = decoder.decode(b"", final=True)
        if final:
            if pending_cr:
                if final.startswith("\n"):
                    yield emit(terminated=True)
                    final = final[1:]
                else:
                    add("\r")
                pending_cr = False
            if final:
                pieces = final.split("\n")
                for piece in pieces[:-1]:
                    if piece.endswith("\r"):
                        piece = piece[:-1]
                    add(piece)
                    yield emit(terminated=True)
                add(pieces[-1])
        if pending_cr:
            # EOF right after a '\r' with no '\n': the '\r' is content.
            add("\r")
        if parts:
            yield emit(terminated=False)

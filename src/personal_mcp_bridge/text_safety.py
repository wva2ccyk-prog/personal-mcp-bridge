"""Shared checks for strings that are unsafe in JSON/UTF-8 output.

Python represents undecodable filesystem bytes on POSIX with
``surrogateescape`` (e.g. ``os.fsdecode(b"bad-\\xff.txt")`` gives
``"bad-\\udcff.txt"``). Such a string contains a lone UTF-16 surrogate code
point that a strict UTF-8 encode cannot represent, so any filesystem-derived
string (names, references, local paths) must be checked before it reaches a
JSON response serializer. The same helper backs the incoming-JSON validator,
so there is exactly one surrogate check in the project.
"""

from __future__ import annotations


def contains_surrogate_code_point(value: str) -> bool:
    """True when ``value`` contains a UTF-16 surrogate code point.

    Covers both the escaped-incoming-JSON case (``\\ud800``) and the
    POSIX ``surrogateescape`` case (``\\udcff``).
    """
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def require_json_safe_string(value: str) -> str:
    """Return ``value`` unchanged if it is safe for strict UTF-8 JSON output.

    Raises ``ValueError`` when the string contains a surrogate code point.
    Normal Unicode text (including non-BMP characters such as emoji) passes
    through unmodified; surrogates are never silently replaced or escaped.
    """
    if contains_surrogate_code_point(value):
        raise ValueError("string contains a surrogate code point")
    return value

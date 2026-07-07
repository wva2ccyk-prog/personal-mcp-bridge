"""personal-mcp-bridge: a minimal, read-only, allowlisted MCP bridge (alpha).

This is NOT a full personal automation layer. It exposes read-only capabilities
over allowlisted local directories: list roots, list files, read a file (or a
line range, tail, or several files at once), inspect file metadata, and search
text. It is designed to fail closed, to skip secret/runtime paths, and to never
leak absolute local paths or auth tokens in any web-facing response.
"""

__version__ = "0.3.0"

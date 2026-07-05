# personal-mcp-bridge

A small allowlisted bridge that lets an MCP client, ChatGPT connector, or HTTP
caller work with explicitly configured local folders.

It exposes safe read tools by default and optional limited text-file writes when
you deliberately enable a separate write surface.

- `list_roots` / `GET /roots` - list configured aliases
- `list_files` / `GET /files` - list one allowlisted directory
- `read_file` / `GET /read` - read one bounded text file
- `read_file_range` / `GET /read-range` - read a bounded line range
- `tail_file` / `GET /tail` - read the end of a bounded text file
- `read_multiple_files` - read several bounded files through `/call`
- `get_file_info` / `GET /file-info` - inspect one allowlisted path
- `search` / `GET /search` - search text files under an allowlisted root
- `write_file_limited` / `POST /write` - optional overwrite-only text write
- `edit_file_limited` / `POST /edit` - optional exact text edit with dry-run diff

## What this is not

This is not a full personal automation layer. It does not run agents, execute
shell commands, drive a browser, expose GitHub credentials, or keep a memory,
audit, or cache database. Limited writes are off by default and never include
command execution.

## Safety model in one paragraph

Fail closed. With no roots configured, every file request is blocked. Paths are
relative-only with no traversal, drive letters, backslashes, or symlink escapes.
Public/tunnel mode refuses weak tokens, URL token auth, and local path leakage.
Limited writes require `BRIDGE_ENABLE_WRITES=1` and a dedicated write token; in
public/tunnel mode that write token must be strong and distinct from the read
token. See [SECURITY.md](SECURITY.md) and [THREAT_MODEL.md](THREAT_MODEL.md).

## Install

Requires Python 3.10+.

```bash
python -m pip install -e .
# or, just install the runtime deps:
python -m pip install starlette uvicorn
```

## Run the demo

The demo allowlists only bundled synthetic data and exercises the read tools.

```bash
python demo/run_demo.py
```

## Run against your own files

Allowlist one or more directories, then start the bridge on loopback:

```bash
export BRIDGE_ROOTS="notes=/path/to/notes;docs=/path/to/work/docs"
python -m personal_mcp_bridge
# serving on http://127.0.0.1:8787
```

Then:

```bash
curl http://127.0.0.1:8787/roots
curl "http://127.0.0.1:8787/files?root=notes&path=."
curl "http://127.0.0.1:8787/read?root=notes&path=welcome.md"
curl "http://127.0.0.1:8787/search?root=notes&q=budget"
```

On loopback with no token set, local read calls are allowed for convenience. To
require a token even locally, set `BRIDGE_TOKEN` and send
`Authorization: Bearer <token>`.

## Enable limited writes

Writes are disabled unless you explicitly opt in. They require their own token
and only affect text files inside an allowlisted root.

```bash
export BRIDGE_ENABLE_WRITES=1
export BRIDGE_WRITE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Overwrite a text file:

```bash
curl -X POST http://127.0.0.1:8787/write \
  -H "Authorization: Bearer $BRIDGE_WRITE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"root":"notes","path":"welcome.md","content":"Hello\n","mode":"overwrite"}'
```

Dry-run an exact edit first:

```bash
curl -X POST http://127.0.0.1:8787/edit \
  -H "Authorization: Bearer $BRIDGE_WRITE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"root":"notes","path":"welcome.md","edits":[{"old_text":"Hello","new_text":"Hi"}]}'
```

Set `"dry_run": false` to apply the edit. Existing files are backed up under
`.personal_mcp_bridge_backups/` inside the same allowlisted root.

## Exposing it beyond localhost

Do not expose the bridge unless you mean it. If you put it behind a tunnel, set
`BRIDGE_PUBLIC_MODE=1` and a strong `BRIDGE_TOKEN` (at least 32 characters).
If limited writes are enabled in public/tunnel mode, also set a strong,
different `BRIDGE_WRITE_TOKEN`.

The generic `/call` dispatch endpoint stays localhost-only. Remote callers
should use the dedicated endpoints.

## Status

Alpha. Safe defaults, explicit allowlists, optional limited writes.

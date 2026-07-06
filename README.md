# personal-mcp-bridge

A small allowlisted bridge that lets an MCP client, ChatGPT connector, or HTTP
caller work with explicitly configured local folders.

It exposes safe read tools by default and optional limited text-file writes when
you deliberately enable a separate write surface. This public project is the
safe subset of a larger personal MCP setup; it deliberately excludes agents,
browser automation, shell execution, private knowledge stores, and credential
operations.

## Tools and endpoints

Read tools are available through the MCP endpoint `POST /mcp`, the localhost-only
compatibility dispatcher `POST /call`, and dedicated HTTP endpoints where noted.

- `list_roots` / `GET /roots` - list configured aliases
- `list_files` / `GET /files` - list one allowlisted directory
- `read_file` / `GET /read` - read one bounded text file
- `read_file_range` / `GET /read-range` - read a bounded line range
- `tail_file` / `GET /tail` - read the end of a bounded text file
- `read_multiple_files` - read several bounded files through MCP or `/call`
- `get_file_info` / `GET /file-info` - inspect one allowlisted path
- `search` / `GET /search` - search text files under an allowlisted root

Optional write tools are available through `POST /mcp-write`, `POST /call` on
loopback, and dedicated HTTP endpoints when writes are explicitly enabled.

- `write_file_limited` / `POST /write` - overwrite a text file
- `edit_file_limited` / `POST /edit` - exact text edit with dry-run diff

## What this is not

This is not a full personal automation layer. It does not run agents, execute
shell commands, drive a browser, expose GitHub credentials, keep memory, or serve
private research/knowledge databases. Limited writes are off by default and never
include command execution.

## Safety model in one paragraph

Fail closed. With no roots configured, every file request is blocked. Paths are
relative-only with no traversal, drive letters, backslashes, or symlink escapes.
Common secret/runtime/cache/generated paths are excluded from listing, reads, and
search. Public/tunnel mode refuses weak tokens, URL token auth, and local path
leakage. Limited writes require `BRIDGE_ENABLE_WRITES=1` and a dedicated write
token; in public/tunnel mode that write token must be strong and distinct from
the read token. See [SECURITY.md](SECURITY.md) and [THREAT_MODEL.md](THREAT_MODEL.md).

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
curl "http://127.0.0.1:8787/read?root=notes&path=welcome.md&max_chars=4000"
curl "http://127.0.0.1:8787/search?root=notes&q=budget&max_chars=4000"
```

On loopback with no read token set, local read calls are allowed for convenience.
To require a token even locally, set `BRIDGE_TOKEN` and send
`Authorization: Bearer <token>`.

## MCP usage

Register the read MCP endpoint:

```text
http://127.0.0.1:8787/mcp
```

For remote or tunnel use, set a strong read token and provide it as a bearer
token if your MCP client supports headers:

```bash
export BRIDGE_PUBLIC_MODE=1
export BRIDGE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

The MCP server implements:

- `initialize`
- `notifications/initialized`
- `tools/list`
- `tools/call`

`tools/list` is generated from the runtime limits loaded at process startup. If
you change any `BRIDGE_*_MAX_*` value, restart the bridge and reconnect or
re-register the MCP connector. Some clients cache schemas at registration time.

## Runtime limits

The public bridge uses character caps for schema-facing text output and byte caps
for request bodies or search-file scanning.

| Variable | Default | Purpose |
| --- | ---: | --- |
| `BRIDGE_READ_MAX_CHARS` | `128000` | Maximum returned characters for read/search style tools. |
| `BRIDGE_WRITE_MAX_CHARS` | `1000000` | Maximum characters accepted by limited writes/edits. |
| `BRIDGE_SEARCH_MAX_FILE_BYTES` | `1048576` | Largest file searched/read by helper operations that scan full files. |
| `BRIDGE_MAX_MATCHES` | `200` | Maximum search matches before truncation. |
| `BRIDGE_HTTP_MAX_BODY_BYTES` | derived | Maximum accepted JSON request body size. |

Compatibility aliases such as `BRIDGE_MAX_READ_BYTES`, `BRIDGE_MAX_WRITE_BYTES`,
and `BRIDGE_MAX_FILE_BYTES` are still accepted for existing setups.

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

The optional write MCP endpoint is separate from the read endpoint:

```text
http://127.0.0.1:8787/mcp-write
```

## Excluded paths

The bridge skips common secret, runtime, generated-output, dependency, and cache
paths during listing/search, and direct reads are blocked for those paths. This
includes `.env`, `runtime/settings.json`, token/secret/credential-like filenames,
`.git`, virtualenvs, `node_modules`, common caches, and generated output folders.

Do not allowlist a directory if you would not be comfortable with an authorized
client reading ordinary text files inside it.

## Exposing it beyond localhost

Do not expose the bridge unless you mean it. If you put it behind a tunnel, set
`BRIDGE_PUBLIC_MODE=1` and a strong `BRIDGE_TOKEN` of at least 32 characters. If
limited writes are enabled in public/tunnel mode, also set a strong, different
`BRIDGE_WRITE_TOKEN`.

Persistent `?token=` URL authentication is refused in public/tunnel mode. Use
bearer headers for remote deployments.

The generic `/call` dispatch endpoint stays localhost-only. Remote callers should
use `/mcp`, `/mcp-write`, or the dedicated endpoints.

## Status

Alpha. Safe defaults, explicit allowlists, runtime limits, MCP read tools, and
optional limited writes.

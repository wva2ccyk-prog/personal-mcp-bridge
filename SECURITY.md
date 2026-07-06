# Security

This is alpha software. Read access to your files is still access, and optional
write access can change data. Treat the allowlist and token boundaries as the
parts that matter.

## Reporting

Please open a private security advisory or contact the maintainers before filing
a public issue for anything that could expose a user's files, tokens, local path
layout, or write surface.

## Design guarantees

The bridge enforces these properties:

1. Fail closed. No allowlisted roots means file requests are refused. There is no
   implicit "serve my home directory" default.
2. No traversal. Caller paths are POSIX-relative only. Absolute paths, `..`,
   drive letters, backslashes, and NUL bytes are rejected. Resolved paths must
   stay within the allowlisted root, and symlinks are not followed out of it.
3. Read-first defaults. Reads are available to authorized callers; writes are
   disabled unless `BRIDGE_ENABLE_WRITES=1` is set.
4. Separate MCP surfaces. `POST /mcp` exposes read tools. `POST /mcp-write`
   exposes the optional write tools only after write auth succeeds.
5. Dedicated write token. Limited write/edit endpoints use `BRIDGE_WRITE_TOKEN`
   or the compatibility alias `WORKSPACE_WRITE_BRIDGE_TOKEN`. There is no
   no-token local convenience path for writes.
6. Text-only, bounded writes. Writes and edits are restricted to known text
   extensions, capped by `BRIDGE_WRITE_MAX_CHARS`, and backed up before an
   existing file is changed.
7. Bounded reads, searches, and request bodies. Schema-facing text output is
   capped by `BRIDGE_READ_MAX_CHARS`; request bodies are capped by
   `BRIDGE_HTTP_MAX_BODY_BYTES`; search scanning is capped by
   `BRIDGE_SEARCH_MAX_FILE_BYTES`.
8. Secret and runtime path exclusion. Common secret, runtime, dependency, cache,
   and generated-output paths are excluded from listing/search and direct reads.
9. No command execution. The public bridge does not expose shell commands, agent
   runners, browser automation, GitHub credentials, or admin automation.
10. No URL tokens in public mode. A persistent token passed via `?token=` is
    refused whenever public/tunnel mode is on.
11. Localhost-only dispatch. The generic `/call` endpoint refuses any request
    that is forwarded (`X-Forwarded-For`/`Forwarded`) or from a non-loopback
    client. Remote callers can only reach dedicated endpoints or MCP endpoints.
12. No path leakage. Web-facing responses reference files as
    `alias/relative/path`. Absolute local paths are emitted only when
    `INCLUDE_LOCAL_PATHS=1` in private mode, and never in public mode.

## Public/tunnel mode

Set `BRIDGE_PUBLIC_MODE=1` or `BRIDGE_TUNNEL_MODE=1` when the process may be
reachable off-localhost. The bridge then refuses to start unless:

- `BRIDGE_TOKEN` is set and at least 32 characters,
- `ALLOW_QUERY_TOKEN_AUTH` is not set,
- `INCLUDE_LOCAL_PATHS` is not set.

When limited writes are enabled in public/tunnel mode, the bridge also refuses to
start unless:

- `BRIDGE_WRITE_TOKEN` or `WORKSPACE_WRITE_BRIDGE_TOKEN` is set,
- the write token is at least 32 characters,
- the write token is different from `BRIDGE_TOKEN`.

## What is intentionally absent

No shell execution, no agent runner, no browser automation, no persistent browser
profile, no memory/audit/cache databases, and no admin connector that could
return a raw token or a `?token=` URL.

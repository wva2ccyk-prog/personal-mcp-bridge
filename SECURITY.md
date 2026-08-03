# Security

This is alpha software. It is read-only by design, but read access to your
files is still access. Treat the allowlist as the boundary that matters.

## Reporting

Please open a private security advisory or contact the maintainers before
filing a public issue for anything that could expose a user's files or token.

## Design guarantees

The bridge enforces these properties:

1. Fail closed. No allowlisted roots means every request is refused. There is
   no implicit "serve my home directory" default.
2. No traversal. Caller paths are POSIX-relative only. Absolute paths, `..`,
   drive letters, backslashes, and NUL bytes are rejected. Resolved paths must
   stay within the allowlisted root, and symlinks are not followed out of it.
3. Read-only. There is no write, delete, move, or execute path anywhere in the
   public surface. Every tool (`list_roots`, `list_files`, `read_file`,
   `read_file_range`, `tail_file`, `read_multiple_files`, `get_file_info`,
   `search`) only reads.
4. No URL tokens in public mode. A persistent token passed via `?token=` is
   refused whenever public/tunnel mode is on, because URL tokens leak through
   logs, proxies, history, and referrers.
   Tokens are compared with `hmac.compare_digest`, so a remote caller cannot
   recover one by measuring response times.
5. Localhost-only dispatch. The generic `/call` endpoint refuses any request
   that is forwarded (`X-Forwarded-For`/`Forwarded`) or from a non-loopback
   client. Remote callers can only reach the dedicated read-only endpoints.
   Note: this check infers locality from headers, so a tunnel that neither sets
   a forwarded header nor rewrites the peer address can still reach `/call`.
   Treat it as defence in depth, not a boundary.
6. No path leakage. Web-facing responses reference files as
   `alias/relative/path`. Absolute local paths are emitted only when
   `INCLUDE_LOCAL_PATHS=1` in private mode, and never in public mode.
7. Bounded reads. File reads and searches are size-capped (bytes and
   characters) so a caller cannot exhaust memory; `read_file`/`search` report
   the applied `limits`.
   `read_file` reads only the bytes it will return, and `read_file_range` and
   `tail_file` use a fixed-size chunk reader that clips each logical line to
   the output limit, so peak memory stays bounded even for files with no
   newline at all and does not scale with file size. HTTP request bodies are
   streamed and bounded too: consumption stops with `413` the moment the
   limit is crossed, and `Content-Length` is not trusted as the only
   enforcement. Documents are the exception: their parsers read whole files,
   so oversized ones are refused before parsing (`BRIDGE_DOC_MAX_FILE_BYTES`),
   and OOXML formats (DOCX/PPTX/XLSX) additionally pass archive-bomb
   preflight inspection before a parser touches them.
8. Secret and runtime path exclusion. Common secret, runtime, dependency,
   cache, and generated-output paths are excluded from listing, direct reads,
   and search traversal: every `.env*` variant, token/secret/credential-prefixed
   names, SSH private keys, `.netrc`/`.git-credentials`/`.npmrc`/`.pypirc`/
   `kubeconfig`, key material and keystores, databases, backups,
   `runtime/settings.json`, `.git`, virtualenvs, `node_modules`, and caches.
   This is a best-effort filter over filenames, not a guarantee: it cannot
   recognise a secret stored under an ordinary name. `.log` files are readable
   by design. See README for the full list and its known false positives.
9. Anti-rebinding checks. Every request must carry a `Host` naming this machine
   or listed in `BRIDGE_ALLOWED_HOSTS`, and any `Origin` present must be
   loopback or listed in `BRIDGE_ALLOWED_ORIGINS`. A missing `Origin` is
   accepted, since non-browser clients omit it and a hostile page cannot
   suppress it. Refusals return `403` with `host-not-allowed` or
   `origin-not-allowed`.

10. Rate limiting. Public/tunnel mode always has a finite rate limit (default
    600/min, configurable via `BRIDGE_RATE_LIMIT_PER_MINUTE`). The limiter is
    keyed by socket peer address only, never `X-Forwarded-For` or `Forwarded`.
    Private mode is unlimited by default; an explicit `0` disables the
    limiter. Refusals return `429` with `rate-limited` and `Retry-After`.
    `/health` reports both the configured and the effective
    `rate_limit_per_minute` values, so the runtime behavior in public mode
    (where an unset variable still applies the finite default) is not
    misreported.
11. Stable, categorized error codes. Error codes fall into four categories,
    each documented here; no single enum claims to cover every surface.
    - **Tool execution errors** (produced by `classify_exception` for bridge
      operations, including `read_multiple_files` per-file results):
      `path-excluded`, `file-not-found`, `not-a-directory`, `invalid-argument`,
      `permission-denied`, `unknown-root`, `archive-rejected`,
      `internal-error`.
    - **HTTP transport / input errors**: `invalid-json`,
      `invalid-content-length`, `request-body-too-large`,
      `json-object-required`, `unexpected-json-rpc-response`.
    - **Authentication / exposure errors**: `token-in-url-refused`,
      `invalid-token`, `host-not-allowed`, `origin-not-allowed`,
      `generic /call is localhost-only`.
    - **Rate-limit errors**: `rate-limited` (HTTP 429 with `Retry-After`).
    `POST /call` uses `invalid-argument` for invalid envelopes and
    `unknown-tool` for unknown tools. Caller-facing responses never include
    raw exception text; unexpected exceptions are logged with the exception
    type, stack frames, and an incident id (never the raw exception message,
    which may embed tokens or paths) and reported only as `internal-error`.
12. Strict input parsing. HTTP JSON bodies are parsed with non-standard
    constants (`NaN`, `Infinity`, `-Infinity`) rejected, and parser errors
    (`UnicodeDecodeError`, `JSONDecodeError`, `ValueError`, `RecursionError`)
    map to `400 invalid-json` rather than an unhandled server error. Request
    bodies accumulate into one bounded buffer, so a many-chunk request stays
    close to the configured limit in memory. JSON-RPC response objects
    arriving on `POST /mcp` (this server never issues server-to-client
    requests) are rejected with `400 unexpected-json-rpc-response` instead of
    a misleading `-32600` with HTTP 200.
13. Notification handling. Only a *valid* JSON-RPC envelope without an `id` is
    treated as a notification: malformed objects are answered with JSON-RPC
    errors instead of being swallowed, an empty HTTP body returns `400`, and a
    `notifications/*` method carrying an `id` is an error. Valid notifications
    receive `202 Accepted` with no body, as the MCP Streamable HTTP transport
    requires.
14. Filesystem-derived surrogateescape names are never surfaced in JSON. On
    POSIX, a filename with undecodable bytes is decoded by Python as a lone
    surrogate (e.g. `b"bad-\xff.txt"` -> `"bad-\udcff.txt"`), which a strict
    UTF-8 JSON encode cannot represent. Discovery (`list_files`, `search`)
    skips such entries so one undecodable filename does not break a listing;
    direct reads of such a path return the stable `path-excluded` error rather
    than an unhandled `UnicodeEncodeError`; and `INCLUDE_LOCAL_PATHS=1` debug
    output omits any unsafe local path instead of passing it to the JSON
    serializer. The shared `text_safety` helper is the single policy behind
    both this and the incoming-JSON lone-surrogate rejection.
## Browser-facing allowlists

A page the operator merely visits can point a `fetch()` at `127.0.0.1`, so
loopback binding alone is not a boundary. The bridge validates `Host` and
`Origin` on every request, as the MCP HTTP transport requires.

| Variable | Purpose |
| --- | --- |
| `BRIDGE_ALLOWED_ORIGINS` | Comma-separated exact origins, e.g. `https://app.example.com` |
| `BRIDGE_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `bridge.example.com` |

If you reach the bridge by any name other than `localhost`, `127.0.0.1`, or
`::1`, add that name to `BRIDGE_ALLOWED_HOSTS` or requests will be refused.

## Public/tunnel mode

Set `BRIDGE_PUBLIC_MODE=1` (or `BRIDGE_TUNNEL_MODE=1`) when the process may be
reachable off-localhost. The bridge then refuses to start unless:

- `BRIDGE_TOKEN` is set and at least 32 characters,
- `ALLOW_QUERY_TOKEN_AUTH` is not set,
- `INCLUDE_LOCAL_PATHS` is not set.

## What is intentionally absent

No agent runner, no shell execution, no file writes, no persistent browser
profile, no memory/audit/cache databases, no admin connector that could return
a raw token or a `?token=` URL. These were excluded from the public bridge on
purpose.

# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project aims
to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once it
leaves alpha.

## [Unreleased]
### Security (final hardening round)
- Escaped lone Unicode surrogates in incoming JSON (`\ud800`–`\udfff`) are
  rejected with `400 invalid-json`. Python's parser accepts them into Python
  strings the HTTP serializer cannot encode to UTF-8, so the parsed object is
  recursively validated after `json.loads` succeeds - ids, methods, tool
  names, parameter keys/values, and nested structures. Valid surrogate pairs
  (non-BMP characters) and normal Korean/emoji text still work.
- JSON-RPC validation order is deterministic: `jsonrpc`, then `method`, then
  `id` type, then `params` type. An invalid id combined with malformed params
  always returns `-32600` with `id: null`.
- Dedicated HTTP endpoints (`/read`, `/read-range`, `/tail`, `/search`) now
  strictly validate an explicit `max_chars` against `1..BRIDGE_READ_MAX_CHARS`
  and return `400 invalid-argument` instead of silently clamping, matching MCP
  and `/call`.
- `read_multiple_files.max_chars` is now explicitly an aggregate
  caller-visible payload-string budget counted in Python characters - not a
  serialized JSON or HTTP response cap. The response reports
  `limits.max_payload_chars` / `limits.used_payload_chars`.
- Filesystem-derived surrogateescape names are kept out of JSON responses. On
  POSIX, a filename with undecodable bytes is decoded by Python as a lone
  surrogate (e.g. `b"bad-\xff.txt"` -> `"bad-\udcff.txt"`), which strict UTF-8
  JSON cannot encode. Discovery (`list_files`, `search`) skips such entries so
  one undecodable filename does not break a listing; direct reads of such a
  path are refused with the stable `path-excluded` error; and
  `INCLUDE_LOCAL_PATHS=1` debug output omits any unsafe local path. The shared
  `text_safety` helper backs both this and the incoming-JSON lone-surrogate
  rejection.
- `read_multiple_files` no longer reports `truncated=true` merely because the
  aggregate budget was used exactly. `truncated` is true only when an item is
  actually omitted (budget/allowance exhaustion or a remaining caller-supplied
  path that cannot fit).

### Security (protocol/input hardening round)
- HTTP JSON parsing is strict: `NaN`, `Infinity`, and `-Infinity` are rejected
  via `parse_constant`, and `UnicodeDecodeError`, `JSONDecodeError`,
  `ValueError`, and `RecursionError` (e.g. deeply nested input) all map to
  `400 invalid-json` instead of an unhandled server error. JSON-RPC ids accept
  finite numbers only (non-finite floats are rejected).
- An invalid or untrusted JSON-RPC id (object, array, boolean, non-finite
  float) is never reflected in an error response: every early-envelope error
  answers with `id: null`.
- JSON-RPC response objects arriving on `POST /mcp` are rejected with
  `400 unexpected-json-rpc-response` instead of being misrouted as malformed
  requests with HTTP 200 (this server issues no server-to-client requests).
- Unbounded per-chunk allocation is gone: request bodies accumulate into one
  bounded `bytearray`, and the oversize error code is the stable
  `request-body-too-large`.
- Unexpected exception messages (which may embed tokens, environment values,
  absolute paths, or file contents) are no longer written to logs. Only the
  exception type, stack frames, and an incident id are logged; caller-facing
  output stays `internal-error`.
- `read_multiple_files` treats `max_chars` as an aggregate caller-visible
  payload-string budget (paths, refs, error codes, content, and a per-item
  allowance, counted as Python characters); it is not a serialized JSON or
  HTTP response cap. The response reports `max_payload_chars` /
  `used_payload_chars`.
- String arguments are length-capped in the tool schemas (paths/queries at
  1024 chars) and `read_file_range.start_line` carries its 1,000,000 maximum,
  so MCP, `/call`, and the dedicated HTTP endpoints agree on bounds instead of
  silently clamping.


### Security (review follow-up round)
- `tail_file` no longer uses `deque(maxlen=...)`, whose silent auto-eviction
  left the character-budget counter stale and could later discard valid tail
  lines. Both the line-count window and the character budget are now enforced
  explicitly; dropping for the window is normal tail behavior, dropping for
  the budget sets `truncated`.
- Per-file failures in `read_multiple_files` are routed through the shared
  error classifier, so a raw OS exception (which may embed an absolute path,
  an environment value, or a token) can no longer reach a caller inside a
  successful aggregate result.
- `POST /call` now validates its envelope with exact types: `tool` must be a
  non-empty string and `args` must be an object when present. Falsy `args`
  values are no longer collapsed to `{}` and tool names are no longer
  stringified before validation; unknown tools return the stable
  `unknown-tool` code.
- Malformed JSON-RPC objects are no longer treated as notifications. The
  envelope is validated before the id-absence check, so `{}`, a missing
  `jsonrpc`, a missing method, or a `notifications/*` method carrying an `id`
  (now `-32600`) all receive responses. Only valid envelopes without an `id`
  get HTTP 202, and an empty HTTP body returns `400 invalid-json`.
- `initialize` parameters are validated (`protocolVersion` non-empty string,
  `capabilities` object, `clientInfo` object with non-empty `name`/`version`),
  and protocol negotiation echoes a supported requested version or selects
  the server's own version for an unsupported one.
- OOXML preflight rejects ZIP entries declaring `file_size > 0` with
  `compress_size == 0` as an implausible compression ratio, closing the gap
  where the ratio check was skipped.
- `/health` now reports both `configured_rate_limit_per_minute` and
  `effective_rate_limit_per_minute`; previously public mode with an unset
  variable reported `0` while the limiter actually applied the 600/min
  default.

### Added
- Regression tests for the tail window accounting, aggregate-error
  sanitization, `/call` exact-type matrix, JSON-RPC validation order,
  `initialize` parameter matrix, health rate-limit reporting, and the OOXML
  zero-compressed-size edge case.

### Fixed
- Duplicated bearer-token changelog entry removed.
- The autouse test environment fixture now clears every PR #3 configuration
  variable, so tests never depend on the invoking shell's environment.


### Security
- **Breaking.** Every request is now checked for DNS-rebinding shape before
  routing: `Host` must name this machine or appear in the new
  `BRIDGE_ALLOWED_HOSTS`, and any `Origin` present must be loopback or listed in
  the new `BRIDGE_ALLOWED_ORIGINS`. Refusals return `403` with
  `host-not-allowed` or `origin-not-allowed`. The MCP HTTP transport requires
  `Origin` validation and states that loopback binding is not a substitute;
  without it, a page the operator merely visited could read allowlisted files
  through their browser. Requests with no `Origin` are still accepted, since
  `curl` and most MCP clients send none. If you reach the bridge by any name
  other than `localhost`, `127.0.0.1`, or `::1`, set `BRIDGE_ALLOWED_HOSTS`.
- Reads are bounded in memory, not just in output. `read_file` previously loaded
  an entire file before truncating, so one oversized file in an allowlisted root
  made a single request allocate all of it (400 MB file, 256 KB returned, 419 MB
  peak). Now 0.20 MB peak for the same call. Documents keep whole-file parsing
  because their libraries require it, so oversized ones are refused up front via
  the new `BRIDGE_DOC_MAX_FILE_BYTES` (default 25 MB).
- Secret-path exclusion now covers what the docs promised. `.env` is matched as
  a prefix rather than three literal names, so `.env.staging`, `.env.dev`, and
  `.env.prod` are excluded. Added SSH private keys, `.netrc`,
  `.git-credentials`, `.npmrc`, `.pypirc`, `kubeconfig`,
  `service-account.json`, further keystore extensions, and the `.ssh`, `.aws`,
  `.kube`, `.docker`, and `.gnupg` directories.
- Bearer tokens are compared with `hmac.compare_digest` instead of `!=`, which
  short-circuited and leaked the token to timing analysis.
- Every caller-facing surface now returns stable, documented error codes
  instead of raw exception text. Unexpected failures are logged server-side
  with their traceback and reported only as `internal-error`, so an OS-level
  exception can never leak an absolute local path, an environment value, or a
  token.
- HTTP request bodies are streamed and bounded: consumption stops with `413`
  as soon as more than `BRIDGE_HTTP_MAX_BODY_BYTES` has been received, and
  `Content-Length` is not trusted as the only enforcement (malformed or
  negative values are rejected with `400`).
- MCP notifications return HTTP `202 Accepted` with no body instead of
  `204 No Content`, per the Streamable HTTP transport.
- JSON-RPC envelopes and tool arguments are validated server-side; the old
  silent `str()`/`int()`/`bool()` coercions are gone, and `POST /call` runs the
  same validation as `POST /mcp`.

### Added
- `BRIDGE_ALLOWED_ORIGINS`, `BRIDGE_ALLOWED_HOSTS`, and
  `BRIDGE_DOC_MAX_FILE_BYTES`. The previously undocumented
  `BRIDGE_XLSX_MAX_SHEETS`, `BRIDGE_XLSX_MAX_ROWS`, and `BRIDGE_XLSX_MAX_COLS`
  are now in the README and `.env.example`.
- A CI job that installs the `documents` extra. All six document tests skipped
  on every previous run, so the advertised PDF/DOCX/PPTX/XLSX support had no
  coverage; `BRIDGE_REQUIRE_DOCUMENTS=1` now makes a missing parser a failure
  rather than a silent skip.
- OOXML archive-bomb preflight: DOCX/PPTX/XLSX archives are inspected before
  any parser touches them. Archives with too many members, excessive total or
  single-member uncompressed sizes, excessive compression ratios, encrypted
  entries, absolute member paths, or traversal components are refused with
  `archive-rejected`. PDF is not a ZIP container and is not preflighted.
  Configurable via `BRIDGE_DOC_MAX_ARCHIVE_MEMBERS`,
  `BRIDGE_DOC_MAX_UNCOMPRESSED_BYTES`, `BRIDGE_DOC_MAX_MEMBER_BYTES`, and
  `BRIDGE_DOC_MAX_COMPRESSION_RATIO`. Document text extraction stops
  accumulating once the character budget is exhausted.
- In-memory per-peer rate limiting for the HTTP surface. Keyed by socket peer
  address only (never `X-Forwarded-For` or `Forwarded`). Defaults to disabled
  in private mode; public/tunnel mode always has a finite limit (default
  600/min) and refuses an explicit `0`. Refusals return `429` with
  `rate-limited` and `Retry-After`. Configurable via
  `BRIDGE_RATE_LIMIT_PER_MINUTE`.
- `read_file_range` and `tail_file` now use a chunked streaming line scanner
  that decodes UTF-8 incrementally across chunk boundaries, clips each logical
  line to the output limit, and enforces a global output character budget
  instead of `last_lines x max_chars`. Peak memory stays bounded even for
  files with no newline at all.
- CI job that builds the wheel and smoke-tests the installed package.
- CI workflow permissions are now `contents: read` and GitHub Actions are
  pinned to immutable commit SHAs.

### Fixed
- `tail_file` can read `.log` files again. `.log` was in the sensitive-suffix
  list while also listed as searchable, so the two policies contradicted each
  other and the tool refused exactly the files it exists for. Databases and
  backups stay excluded.
- `read_file_range` and `tail_file` work on files of any size. Both reused the
  1 MB *search* cap and read whole files, so asking for 5 lines out of a 2.5 MB
  file raised `ValueError`. They now stream a bounded window.
- Per-line clamping in range/tail no longer reports `truncated: false` when an
  oversized line was in fact cut.
- `read_multiple_files` enforces the `maxItems: 50` its schema advertises; 5000
  paths were previously accepted.
- MCP tool-execution failures return a result with `isError: true` instead of a
  `-32603` internal error, so clients can surface the problem to the model and
  let it retry. Unknown tool names return `-32602`.
- MCP notifications no longer receive responses. Only
  `notifications/initialized` was special-cased, so `notifications/cancelled`
  drew an `"id": null` error response, which JSON-RPC forbids.
- An unsupported `MCP-Protocol-Version` header now returns `400` naming the
  supported versions instead of being ignored.
- `.html` extraction no longer depends on the undeclared `bs4`. A stdlib
  fallback backs the "always supported" claim; previously the `ImportError` was
  swallowed and HTML files silently yielded no text.

### Documentation
- `README.md`, `SECURITY.md`, and `THREAT_MODEL.md` corrected where they
  overstated. The exclusion list is now described as a best-effort filename
  filter that cannot recognise a secret stored under an ordinary name, and the
  `token` prefix's known false positives (`tokenizer.py`) are documented rather
  than surprising. `/call`'s localhost-only claim is qualified: it infers
  locality from headers that some tunnels omit.
- Added `REVIEW_FINDINGS.md` and `REMEDIATION.md` recording the audit that
  produced these changes.

## [0.3.0] - 2026-07-08

### Added
- New bounded read tools alongside the existing `list_roots`/`read_file`/
  `search`: `list_files` (list one allowlisted directory), `read_file_range`
  (read a bounded line range), `tail_file` (read the end of a file),
  `read_multiple_files` (read several files with per-file and total caps), and
  `get_file_info` (inspect path metadata without leaking local paths). They are
  exposed over MCP (`tools/list`/`tools/call` and `POST /mcp`), the
  localhost-only `POST /call` dispatcher, and dedicated HTTP endpoints
  (`GET /files`, `/read-range`, `/tail`, `/file-info`). `read_multiple_files`
  reuses the `read_file` path, so it stays document-aware. Still read-only.
- Character caps for read/search output: `read_file` and `search` accept an
  optional `max_chars` (capped by `BRIDGE_READ_MAX_CHARS`) and report the
  applied `limits` in their response.

### Security
- Secret/runtime path hardening: listing, direct reads, and search traversal now
  skip common secret, runtime, dependency, cache, and generated-output paths
  (`.env*`, token/secret/credential-like filenames, key material, databases,
  logs, backups, `.git`, virtualenvs, `node_modules`, caches, and generated
  output folders). Secret files are never listed, read, or matched by search.

## [0.2.0] - 2026-07-08

### Added
- Optional document reading: `read_file` and `search` now understand
  PDF/DOCX/PPTX/XLSX when the new `documents` extra
  (`pip install personal-mcp-bridge[documents]`) is installed. `read_file`
  renders each file as citation-prefixed text (e.g. `[p.3]`, `[Sheet1!2-5]`);
  `search` matches block by block and reports the same citation in a new
  optional `loc` field on each match. Still read-only; still degrades
  gracefully (formats without their parser library installed are simply
  absent) if the extra isn't installed.

### Changed
- Modernized packaging license metadata to the SPDX `license = "MIT"` string
  plus `license-files`, removing the deprecated setuptools license table.

### Documentation
- Added this changelog, a public `ROADMAP.md`, and GitHub issue/pull-request
  templates to make maintenance and contribution expectations explicit.

## [0.1.0] - 2026-06-30

### Added
- Initial public alpha release of the minimal, read-only, allowlisted MCP file
  bridge: `list_roots`, `read_file`, and `search` over public aliases.
- Bundled in-process demo against synthetic `demo/mock_data` showing the three
  tools and a refused traversal attempt.
- GitHub Actions CI running the test suite on each push.

### Security
- Fail-closed defaults: no roots configured means every request is blocked.
- Relative-only paths with no traversal, drive letters, or symlink escapes.
- Hardened public/tunnel mode: refuses to start without a strong token, refuses
  tokens in the URL, refuses the generic `/call` endpoint for forwarded
  requests, and never emits absolute local paths. See `SECURITY.md` and
  `THREAT_MODEL.md`.

[Unreleased]: https://github.com/wva2ccyk-prog/personal-mcp-bridge/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/wva2ccyk-prog/personal-mcp-bridge/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/wva2ccyk-prog/personal-mcp-bridge/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/wva2ccyk-prog/personal-mcp-bridge/releases/tag/v0.1.0

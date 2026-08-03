# Roadmap

This roadmap describes the direction for personal-mcp-bridge. The whole point of
this project is to be a small, auditable, read-only file bridge, so the roadmap
protects that: it stays read-only, fail-closed, and free of agent/automation
features. Anything that would turn it into a do-everything runtime is out of
scope by design.

Status legend: `planned`, `exploring`, `done`.

## Review-driven priorities (2026-08-01)

An external review at v0.3.0 tested the documented guarantees against the code
and found several that do not hold, plus one mandatory MCP requirement that is
absent. Details, reproductions, and suggested fixes are in
[REVIEW_FINDINGS.md](REVIEW_FINDINGS.md); step-by-step fix instructions, with
verified code and tests, are in [REMEDIATION.md](REMEDIATION.md). These come
before other roadmap work, because they are the difference between the safety
model as documented and the safety model as implemented.

- `done` Validate `Origin` and `Host` on every request, as the MCP transport
  spec requires, so a hostile web page cannot read allowlisted files through the
  operator's browser.
- `done` Make reads genuinely bounded. Peak allocation for a 400 MB file dropped
  from 419 MB to 0.20 MB.
- `done` Widen secret-path exclusion to match the documented `.env*` promise and
  cover extensionless key/credential files.
- `done` Compare bearer tokens with `hmac.compare_digest`.
- `done` Fix the bounded-read helpers: `.log` files are readable again, and
  range/tail stream instead of reusing the whole-file search cap.
- `done` Enforce `read_multiple_files`' advertised `maxItems` cap server-side.
- `done` Apply selected MCP transport and tool-conformance fixes: `isError`
  results for tool-execution failures, `MCP-Protocol-Version` handling,
  responses only to valid notifications (malformed objects are answered with
  JSON-RPC errors, `notifications/*` with an `id` is `-32600`), validated
  `initialize` parameters with explicit protocol negotiation, and `202` for
  valid notifications. This is not full lifecycle/session conformance: only
  the handshake, tools, and notifications are implemented and tested.
- `done` Remove the undeclared `bs4` requirement for `.html` extraction and add
  a CI job installing `".[documents,test]"`.
- `done` Document `BRIDGE_XLSX_MAX_SHEETS`, `BRIDGE_XLSX_MAX_ROWS`, and
  `BRIDGE_XLSX_MAX_COLS`.
- `done` Make range and tail reads truly memory-bounded. A chunked streaming
  line scanner decodes UTF-8 across chunk boundaries and clips each logical
  line, so a file that is one enormous line (or has no newline at all) no
  longer forces an allocation proportional to the file.
- `done` Stream and bound HTTP request bodies. Consumption stops with `413`
  the moment the limit is crossed; `Content-Length` is not trusted as the
  only enforcement.
- `done` Return HTTP `202 Accepted` with no body for MCP notifications, per
  the Streamable HTTP transport.
- `done` Validate JSON-RPC envelopes and tool arguments server-side (required
  properties, unknown-property rejection, exact types, integer bounds, array
  rules); `/call` runs the same validation as `/mcp`.
- `done` Rate-limit the HTTP surface in public/tunnel mode with a finite
  default; private mode stays unlimited unless configured
  (`BRIDGE_RATE_LIMIT_PER_MINUTE`).
- `done` Sanitize every public error path: stable codes for known failures,
  `internal-error` (with server-side logging) for everything else, so no
  absolute path or token can leak through an OS-level exception.
- `done` Preflight OOXML archives (DOCX/PPTX/XLSX) for archive bombs before
  any parser touches them, and bound extracted-text accumulation.
- `done` Cap `list_files` output at `BRIDGE_LIST_FILES_MAX_ENTRIES` with a
  `truncated` field.
- `planned` Decide the fate of the generic `/call` endpoint. Its localhost-only
  guarantee relies on forwarded headers that common tunnels omit; the docs now
  say so. It duplicates `POST /mcp`, so removing it would shrink the surface at
  no functional cost, but that is a breaking change for its own release.
- `planned` Real pagination for `list_files`. The current cap returns the
  first `BRIDGE_LIST_FILES_MAX_ENTRIES` entries with a `truncated` flag;
  cursor-based pagination would need an API change and is deliberately
  deferred.
- `planned` Full MCP lifecycle/session enforcement. The current surface is a
  stateless subset (initialize handshake, tools/list, tools/call,
  notifications); session state, resource subscriptions, sampling, and root
  changes are not implemented. Do not claim full MCP conformance until they
  are.
- `done` Fix `tail_file` window accounting: the deque auto-eviction no longer
  desyncs the character-budget counter from the retained content.
- `done` Route `read_multiple_files` per-file failures through the shared
  error classifier.
- `done` Exact-type validation for the `POST /call` envelope (no coercion of
  tool/args) and stable `unknown-tool` for unknown tools.
- `done` Validate JSON-RPC envelopes before notification classification.
- `done` Validate `initialize` parameters and negotiate the protocol version
  explicitly.
- `done` Expose the effective rate limit on `/health` (configured vs
  effective).
- `done` Strict JSON parsing: non-finite constants rejected, parser errors map
  to `400 invalid-json`, and non-finite JSON-RPC ids rejected.
- `done` JSON-RPC response objects on `POST /mcp` rejected with
  `400 unexpected-json-rpc-response` (no server-to-client requests exist).
- `done` `tools/call.arguments` optional (omitted = `{}`), falsy values
  rejected.
- `done` Invalid JSON-RPC ids never reflected in error responses (id: null).
- `done` Many-chunk body allocation bounded via a single `bytearray`.
- `done` Unexpected exception messages removed from server logs (type +
  frames + incident id only).
- `done` `read_multiple_files` counts the caller-visible payload strings
  against `max_chars` (an aggregate string-field budget in Python characters,
  reported as `max_payload_chars`/`used_payload_chars`, not a serialized
  response cap) with a top-level `truncated` flag.
- `done` Reject escaped lone Unicode surrogates in parsed JSON (IDS, methods,
  params keys/values, nested structures) while keeping valid non-BMP text.
- `done` Keep filesystem-derived surrogateescape names out of JSON responses:
  discovery (`list_files`, `search`) skips undecodable-byte entries, direct
  reads of such a path return the stable `path-excluded` error, and
  `INCLUDE_LOCAL_PATHS=1` debug output omits unsafe local paths. One shared
  `text_safety` helper backs both the JSON and filesystem checks.
- `done` `read_multiple_files` reports `truncated=false` when the aggregate
  budget is used exactly and nothing is omitted; `truncated=true` only when an
  item is actually dropped (budget/allowance exhaustion or a remaining path
  that cannot fit).
- `done` Deterministic JSON-RPC validation order (jsonrpc, method, id type,
  params), so an invalid id combined with invalid params returns exactly
  `-32600` with `id: null`.
- `done` Strict `max_chars` bounds on the dedicated HTTP endpoints, matching
  MCP and `/call` (explicit out-of-range values are refused, not clamped).
- `done` Repair the accidentally empty 64 KiB UTF-8 chunk-boundary test and
  remove the tautological serialized-size assertion.

- `done` Schema/runtime alignment: `start_line` maximum and 1024-char string
  caps enforced on every surface; HTTP endpoints refuse instead of clamping.
- `planned` Version bump to `0.4.0` (or the next appropriate version) as a
  required pre-release step before publishing this branch as a release.

- `exploring` Optional read-only listing of a directory's entries (still
  alias-scoped, still no traversal) if a concrete operator need appears.

## Near term

- `done` Modernize packaging license metadata to SPDX.
- `done` Add a small test that asserts public/tunnel mode refuses to start
  without a strong token, as living evidence of the fail-closed posture.
  (Implemented in `tests/test_public_mode.py`.)
- `planned` Add a short troubleshooting section for common setup mistakes
  (no roots configured, wrong alias, path outside an allowlisted root).
  Worth covering the silent-exclusion surprise too: a legitimate folder named
  `env`, `runtime`, `build`, or `dist` is hidden with no diagnostic.
- `planned` Document the exact JSON shapes returned by `list_roots`,
  `read_file`, and `search` in one reference section.

## Medium term

- `exploring` Optional read-only listing of a directory's entries (still
  alias-scoped, still no traversal) if a concrete operator need appears.
- `done` Configurable max file size and result limits surfaced as explicit
  settings rather than constants. (Implemented in `config.py`:
  `BRIDGE_READ_MAX_CHARS`, `BRIDGE_SEARCH_MAX_FILE_BYTES`,
  `BRIDGE_MAX_MATCHES`, `BRIDGE_HTTP_MAX_BODY_BYTES`.)
- `exploring` Make the ignored-directory list configurable, so operators are not
  silently blocked from ordinary folder names.

## Explicitly out of scope

- Writing, moving, or deleting files.
- Running shell commands, agents, or browser automation.
- Persisting any memory, audit, or cache database.
- Serving paths outside an allowlisted root, or emitting absolute local paths.

## How to influence the roadmap

Open a feature request issue describing the read-only access pattern you need.
Requests that keep the surface small and auditable are the best fit.

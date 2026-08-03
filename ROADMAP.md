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

- `planned` Validate `Origin` (and `Host`) on every request. The MCP
  `2025-06-18` transport spec requires this to prevent DNS rebinding, and
  localhost binding is explicitly not a substitute. Today a hostile web page can
  read allowlisted files through the operator's browser.
- `planned` Make reads genuinely bounded. `read_file` currently loads a whole
  file into memory before truncating, so `SECURITY.md`'s "cannot exhaust memory"
  claim is not yet true.
- `planned` Widen secret-path exclusion to match the documented `.env*` promise
  and to cover extensionless key/credential files (`id_rsa`, `.netrc`,
  `.git-credentials`, `kubeconfig`).
- `planned` Compare bearer tokens with `hmac.compare_digest` instead of `!=`.
- `planned` Decide the fate of the generic `/call` endpoint. Its localhost-only
  guarantee relies on forwarded headers that common tunnels omit. It duplicates
  `POST /mcp`, so removing it would shrink the surface at no functional cost.
- `planned` Fix the bounded-read helpers: `tail_file` refuses `.log` files, and
  `read_file_range`/`tail_file` fail above 1 MB because they reuse the search
  cap and read whole files.
- `planned` Enforce `read_multiple_files`' advertised `maxItems` cap
  server-side.
- `planned` Align the MCP surface with the spec: return `isError` results for
  tool-execution failures instead of `-32603`, honour `MCP-Protocol-Version`,
  and stop sending responses to notifications.
- `planned` Declare or remove the `bs4` dependency that `.html` extraction needs
  and add a CI job installing `".[documents,test]"`, since the document tests
  skip on every current run.
- `planned` Document `BRIDGE_XLSX_MAX_SHEETS`, `BRIDGE_XLSX_MAX_ROWS`, and
  `BRIDGE_XLSX_MAX_COLS`.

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

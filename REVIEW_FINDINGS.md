# Review findings: spec compliance and documentation accuracy

Date: 2026-08-01. Reviewed at commit `b9d8a07` (v0.3.0).

This document records findings from an external review that deliberately did not
trust the existing docs. Every claim in `README.md`, `SECURITY.md`, and
`THREAT_MODEL.md` was tested against the actual code. Findings below were
reproduced by executing the code, not inferred by reading it.

The headline result: several documented security guarantees do not hold as
written, and one mandatory requirement of the MCP protocol version this server
advertises is absent. The project's entire value proposition is "read-only, so
it is safe to point at your files," so a gap between that claim and the code
matters more here than the alpha label suggests.

Existing tests all pass (50 passed, 6 skipped). The failures below are cases the
current suite does not cover.

Fix instructions for everything below live in
[REMEDIATION.md](REMEDIATION.md), with verified code and tests per finding. This
file stays diagnosis-only so it remains an accurate record of the v0.3.0 state.

## Severity 1: documented guarantees that do not hold

### 1.1 No `Origin` validation (MCP spec violation)

`mcp.py` advertises `PROTOCOL_VERSION = "2025-06-18"`. That version of the MCP
specification requires that HTTP-transport servers **MUST** validate the
`Origin` header on every request to prevent DNS rebinding, and states explicitly
that binding to localhost is not a substitute. No `Origin` check exists anywhere
in `server.py`.

Reproduced: in private mode (the default), from a loopback client, with no token
configured:

```
GET /read?root=notes&path=welcome.md
Host: attacker.example.com
Origin: https://attacker.example.com
-> 200 OK, {"ref": "notes/welcome.md", "content": "..."}
```

Impact: any web page the operator visits can have their browser read files from
every allowlisted root and exfiltrate the contents. The default posture
(loopback allowed without a token) exposes this directly.

Fix: reject requests whose `Origin` is present and not in an allowlist
(configurable, defaulting to none/`null` plus explicit localhost origins).
Validate `Host` against expected values as well. Add a regression test.

### 1.2 `.env*` exclusion is far narrower than documented

`README.md`, `SECURITY.md`, and `THREAT_MODEL.md` each claim `.env*` is
excluded. `fs_safety.SENSITIVE_FILE_NAMES` hardcodes exactly three names, so
the claim is false for every other variant. Common key and credential files are
also readable because the filter is extension-based and SSH keys have no
extension.

Reproduced with `is_sensitive_rel_path()`:

| Path | Documented | Actual |
| --- | --- | --- |
| `.env`, `.env.local`, `.env.production` | excluded | excluded |
| `.env.staging`, `.env.dev`, `.env.prod`, `.env.test` | excluded | **readable** |
| `id_rsa`, `id_ed25519`, `.ssh/id_rsa` | key material excluded | **readable** |
| `.netrc`, `.git-credentials`, `.npmrc`, `.pypirc` | credential-like excluded | **readable** |
| `kubeconfig`, `service-account.json` | (implied) | **readable** |

Fix: match `.env` as a prefix rather than enumerating names, and add the
extensionless key/credential filenames above. Either that, or narrow the docs to
state the exact list. Widening the filter is the better option, since the docs
are what an operator relies on when deciding which directory to allowlist.

### 1.3 "Cannot exhaust memory" is incorrect

`SECURITY.md` guarantee 7 states reads are bounded so "a caller cannot exhaust
memory." `ReadOnlyBridge.read_file` calls `resolved.read_bytes()`, loading the
entire file into memory, and only then truncates to `max_read_bytes`.

Reproduced: a single `read_file` against a 400 MB file returned 262144 bytes
while process RSS grew by ~420 MB. One oversized file inside any allowlisted
root turns a single request into an OOM vector. `_read_text_file` has the same
read-everything-first shape.

Fix: stream a bounded prefix (open the file and read only `max_read_bytes + 1`),
or `stat()` first and refuse early. Add a test asserting peak allocation stays
bounded for an oversized file.

### 1.4 Token comparison is not constant-time

`server._authorized` compares with `token != expected`. Python string comparison
short-circuits on the first differing byte, so in public mode a remote attacker
can use response timing to recover the token incrementally. Use
`hmac.compare_digest`.

### 1.5 `/call` is not actually localhost-only behind common tunnels

`SECURITY.md` guarantee 5 and `THREAT_MODEL.md` both assert the generic `/call`
dispatcher refuses remote callers. `_client_is_loopback` decides this from the
presence of `X-Forwarded-For`/`Forwarded` plus the socket peer address. Tunnels
that do not inject those headers (SSH port forwarding, and several tunnel
clients in TCP mode) present a `127.0.0.1` peer, so the check passes.

Reproduced: public mode, valid bearer token, loopback peer, no forwarded header:
`POST /call {"tool": "list_roots"}` -> `200 OK`.

Fix: gate `/call` on an explicit opt-in rather than inferring locality from
headers, or drop the endpoint. It duplicates `/mcp`, so removing it shrinks the
surface at no functional cost. Until then, correct the docs.

## Severity 2: functional defects

### 2.1 `tail_file` refuses `.log` files

`.log` is in `SENSITIVE_FILE_SUFFIXES`, so tailing a log file - the primary use
case for a tail tool - always fails with `PathSafetyError`. The same extension
is simultaneously listed in `bridge.TEXT_EXTS` as searchable, so the two
policies contradict each other. Decide whether `.log` is sensitive or readable
and apply it consistently.

### 2.2 `read_file_range` and `tail_file` fail on files above 1 MB

Both call `_read_text_file`, which enforces `search_max_file_bytes` (default
1 MB) and reads the whole file. Reading a bounded slice of a large file is
exactly what these tools exist for, yet requesting 5 lines from a 2.5 MB text
file raises `ValueError: File exceeds configured search/read helper cap`.

Fix: read incrementally for range/tail instead of reusing the search cap.

### 2.3 `maxItems` is advertised but not enforced

The `read_multiple_files` schema declares `maxItems: 50`. `bridge.read_multiple_files`
does not check the list length; 5000 paths were accepted and processed. Enforce
the cap server-side, since schemas are client-side hints only.

### 2.4 Over-broad silent directory exclusion

`IGNORED_DIR_NAMES` hides ordinary names including `build`, `dist`, `env`, and
`runtime`, and `IGNORED_DIR_PREFIXES` hides anything starting with `outputs` or
`agent_jobs`. An operator who allowlists a directory containing a legitimate
folder named `env` or `runtime` sees it silently missing with no diagnostic.
Consider reporting skipped entries in listings, or making the ignore list
configurable.

## Severity 3: MCP protocol conformance

### 3.1 Tool execution errors use the wrong channel

The spec distinguishes protocol-level failures (JSON-RPC `error`) from tool
execution failures (a normal result with `isError: true`), so the model can see
and correct its own mistake. `handle_json_rpc` wraps every exception as
`-32603`. A rejected path currently returns:

```json
{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"message":"PathSafetyError: ..."}}
```

Fix: return `isError: true` results for tool-execution and input-validation
failures; reserve `-32601`/`-32602` for genuine protocol errors.

### 3.2 `MCP-Protocol-Version` header is not handled

The server never reads the header and never rejects an unsupported version. A
request declaring `protocolVersion: "1999-01-01"` is answered normally with a
`2025-06-18` response. Validate and return `400` for unsupported versions.

### 3.3 Notifications receive responses

Only `notifications/initialized` is special-cased. Any other notification - for
example `notifications/cancelled`, which has no `id` - gets a JSON-RPC error
response with `"id": null`. JSON-RPC forbids responding to notifications. Detect
the absence of `id` and return `204` instead.

## Severity 4: packaging, CI, and documentation drift

### 4.1 HTML parsing needs an undeclared dependency

`doc_parsers` documents `.html`/`.htm` as always supported and includes them in
`_ALWAYS`, but `_extract_html` imports `bs4`, which appears in no dependency
group in `pyproject.toml`. The import failure is swallowed, so HTML files
silently yield no text. Either add `beautifulsoup4` to the `documents` extra and
gate `.html` on its availability the way PDF and DOCX are gated, or implement a
stdlib `html.parser` fallback.

### 4.2 CI never exercises the document code path

`.github/workflows/ci.yml` installs `".[test]"` only, so all six tests in
`tests/test_documents.py` skip on every run. The PDF/DOCX/PPTX/XLSX feature
advertised in the README has no CI coverage. Add a job that installs
`".[documents,test]"`.

### 4.3 Undocumented environment variables

`BRIDGE_XLSX_MAX_SHEETS`, `BRIDGE_XLSX_MAX_ROWS`, and `BRIDGE_XLSX_MAX_COLS` are
read by `doc_parsers` but appear in neither `README.md` nor `.env.example`.

### 4.4 Roadmap listed completed work as pending

Two entries were stale and are corrected in this change: the public-mode
fail-closed test exists in `tests/test_public_mode.py`, and configurable file
size and result limits are implemented in `config.py`.

## Suggested order of work

1. `Origin`/`Host` validation (1.1). Spec-mandated, actively exploitable, small fix.
2. Bounded streaming reads (1.3). Makes an existing documented claim true.
3. Widen secret-path matching (1.2). Directly protects allowlisted roots.
4. `hmac.compare_digest` (1.4) and the `/call` decision (1.5).
5. Functional defects 2.1-2.3, then protocol conformance 3.1-3.3.
6. Packaging and CI cleanup in section 4.

Each fix should land with a regression test, since the gaps above all sit
outside what the current suite checks.

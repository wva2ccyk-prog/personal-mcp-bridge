# Remediation guide

Companion to [REVIEW_FINDINGS.md](REVIEW_FINDINGS.md), which diagnoses the
problems. This document is the prescription: how to fix each one, in what order,
and how to prove the fix worked.

It is written so that a contributor (human or AI) can pick up any single section
without reading the others. Findings and fixes are kept in separate files so
that sections here can be deleted as they land, while the diagnosis stays as a
record of what was wrong at v0.3.0.

**Status: all sections implemented.** Every fix below has landed, with tests.
The suite went from 50 passed / 6 skipped to 179 passed / 0 skipped with the
`documents` extra installed. `REVIEW_FINDINGS.md` stays as the record of the
v0.3.0 state; `CHANGELOG.md` describes what shipped.

Two decisions were resolved by the maintainer, both as recommended: the `token`
prefix keeps hiding ordinary files like `tokenizer.py` (documented rather than
relaxed), and `.log` left the sensitive-suffix list so `tail_file` can read logs.

Implementation notes worth keeping, because they differ from the plan below:

- Loopback `Host` is accepted in public mode. The draft in 1.2 refused it, which
  broke five existing tests for no security gain: tunnels routinely rewrite
  `Host` to the loopback target they forward to, and browsers never let scripts
  set `Host`, so a rebinding attempt still arrives carrying the attacker's
  hostname.
- Per-line clamping in range/tail needed an explicit `clipped` flag. Clamping
  each line before joining meant an oversized line could be cut while
  `truncated` stayed `False`, since the joined result landed exactly on the cap.
  The plan's snippet had this bug.
- `_read_text_file` was deleted rather than converted; once range and tail
  streamed, it had no callers.

## How the code in this document was checked

Every snippet below was executed against a copy of this repository before being
written down, so the code compiles and the assertions pass as shown. Two bugs
were found and fixed *in the guide itself* during that check; both are called
out inline as traps, because anyone reimplementing from scratch will hit them:

- Starlette's `TestClient` defaults to `Host: testserver`, which a Host
  allowlist refuses. Tests need an explicit loopback `base_url` (see 1.4).
- `rsplit(":", 1)` mangles bare IPv6 Host headers. Bracket form must be handled
  first (see 1.2).

What was *not* verified: none of this has run on Windows, and the document
parser limits in 2.3 were not exercised against real PDF or XLSX files, since
the optional extras are not installed in the review environment. Treat those two
areas as needing a real test run rather than trusting this guide.

## Suggested commit split

Five independent commits, in dependency order. Each is separately reviewable and
revertible, and each should land with its own tests.

| # | Scope | Fixes | Risk |
| --- | --- | --- | ---: |
| 1 | `Origin`/`Host` guard | 1 | high value, low churn |
| 2 | Bounded reads | 2 | low |
| 3 | Secret-path matching | 3 | needs a policy call |
| 4 | Range/tail rewrite | 4 | needs a policy call |
| 5 | MCP conformance + one-liners | 5, 6, 7 | low |

Run `python -m pytest -q` after each. Note that `tests/test_export_hygiene.py`
scans the whole tree for leaked paths, tokens, and private terms, so any new file
must clear that gate too.

Sections 3 and 4 contain decisions that are not purely technical. They are
flagged as **Decision** and should get a maintainer's answer before the code is
written, otherwise the implementer is guessing about product intent.

---

## 1. Validate `Origin` and `Host`

Fixes finding 1.1. This is first because it is the only spec violation, it is
remotely exploitable on the default configuration, and the change is contained.

### 1.1 Why this shape

The MCP `2025-06-18` transport spec requires servers to validate the `Origin`
header on all incoming connections to prevent DNS rebinding, and says explicitly
that binding to localhost is not a substitute. Later spec revisions pin the
response: if `Origin` is present and not allowed, return `403 Forbidden`.

The rule is asymmetric, and that asymmetry is the whole point:

- Browsers **always** attach `Origin` to cross-origin requests, and script
  cannot forge it.
- CLI and MCP clients (`curl`, most connector implementations) usually send
  **no** `Origin` at all.

So *absent* must pass and *present-but-unknown* must fail. Rejecting absent
`Origin` would break every legitimate client while adding no security, since an
attacker's page cannot suppress the header.

`Host` is checked alongside it. DNS rebinding works by resolving an
attacker-controlled hostname to `127.0.0.1`; the socket peer then looks like
loopback while `Host` still carries the attacker's name. Checking `Host`
catches the case where a browser sends no `Origin` (e.g. a top-level form post).

### 1.2 Implementation

Add to `release_mode.py`:

```python
_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def _csv_env(name: str) -> frozenset[str]:
    raw = os.getenv(name, "")
    return frozenset(v.strip().lower() for v in raw.split(",") if v.strip())


def allowed_origins() -> frozenset[str]:
    """Exact-match origin allowlist, e.g. "https://app.example.com,http://localhost:3000"."""
    return _csv_env("BRIDGE_ALLOWED_ORIGINS")


def allowed_hostnames() -> frozenset[str]:
    """Extra acceptable Host values, e.g. "bridge.example.com"."""
    return _csv_env("BRIDGE_ALLOWED_HOSTS")
```

Add to `server.py`:

```python
import ipaddress
from urllib.parse import urlsplit

from starlette.middleware import Middleware

from .release_mode import (
    _LOOPBACK_HOSTNAMES,
    allowed_hostnames,
    allowed_origins,
    public_mode_enabled,
)


def _is_loopback_name(host: str) -> bool:
    host = host.strip("[]").lower()
    if host in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _split_host_port(raw: str) -> str:
    """Extract the hostname from a Host header value.

    "example.com:8787" -> "example.com"
    "[::1]:8787"       -> "::1"
    "::1"              -> "::1"

    TRAP: a bare rsplit(":", 1) turns "::1" into ":" and silently refuses IPv6
    loopback. Handle the bracket form first, and only strip a port when exactly
    one colon is present.
    """
    raw = raw.strip()
    if raw.startswith("["):
        host, _, _ = raw.partition("]")
        return host[1:]
    if raw.count(":") == 1:
        return raw.rsplit(":", 1)[0]
    return raw


def _host_is_acceptable(request: Request) -> bool:
    raw = request.headers.get("host", "")
    if not raw:
        # HTTP/1.1 requires Host; absence means a non-browser caller. Tolerated
        # privately, refused in public mode.
        return not public_mode_enabled()
    hostname = _split_host_port(raw).lower()
    if hostname in allowed_hostnames():
        return True
    if public_mode_enabled():
        return False  # public deployments must name their hostname explicitly
    return _is_loopback_name(hostname)


def _origin_is_acceptable(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True  # non-browser caller; token auth still applies
    origin = origin.strip().lower()
    if origin == "null":
        return False  # file:// document or sandboxed iframe
    if origin in allowed_origins():
        return True
    if public_mode_enabled():
        return False
    parts = urlsplit(origin)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    return _is_loopback_name(parts.hostname)


class OriginGuard:
    """Reject DNS-rebinding-shaped requests before routing or auth runs."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        if not _host_is_acceptable(request):
            response = JSONResponse({"error": "host-not-allowed"}, status_code=403)
            await response(scope, receive, send)
            return
        if not _origin_is_acceptable(request):
            response = JSONResponse({"error": "origin-not-allowed"}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
```

Then wire it in at the end of `create_app`:

```python
return Starlette(routes=routes, middleware=[Middleware(OriginGuard)])
```

Middleware rather than a per-route check, so a future route cannot forget it.
`/health` is covered too, which is correct: it currently reveals the exposure
posture to any unauthenticated caller.

### 1.3 Interaction with existing auth

This guard is orthogonal to `_authorized` and runs before it. Do not merge them.
A request can carry a valid token and still be a rebinding attempt, and the
distinct `host-not-allowed` / `origin-not-allowed` reasons make that
diagnosable. Keep returning `403` for both.

### 1.4 Tests

```python
def _guarded_client(registry, **headers):
    # TRAP: TestClient's default base_url is http://testserver, so every request
    # carries "Host: testserver" and the Host allowlist refuses it. Real callers
    # reach the bridge as http://127.0.0.1:8787, so mirror that here or the
    # entire suite fails with host-not-allowed for the wrong reason.
    app = create_app(registry)
    return TestClient(
        app, headers=headers, client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1:8787",
    )


def test_request_without_origin_is_allowed(registry):
    # curl and most MCP clients send no Origin at all.
    client = _guarded_client(registry)
    assert client.get("/roots").status_code == 200


def test_loopback_origin_is_allowed(registry):
    client = _guarded_client(registry)
    r = client.get("/roots", headers={"Origin": "http://localhost:8787"})
    assert r.status_code == 200


def test_hostile_origin_is_refused(registry):
    client = _guarded_client(registry)
    r = client.get("/roots", headers={"Origin": "https://attacker.example.com"})
    assert r.status_code == 403
    assert r.json()["error"] == "origin-not-allowed"


def test_null_origin_is_refused(registry):
    client = _guarded_client(registry)
    assert client.get("/roots", headers={"Origin": "null"}).status_code == 403


def test_rebinding_host_is_refused(registry):
    client = _guarded_client(registry)
    r = client.get("/roots", headers={"Host": "attacker.example.com"})
    assert r.status_code == 403
    assert r.json()["error"] == "host-not-allowed"


def test_ipv6_loopback_host_is_allowed(registry):
    client = _guarded_client(registry)
    assert client.get("/roots", headers={"Host": "[::1]:8787"}).status_code == 200


def test_public_mode_requires_explicit_allowlists(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", "x" * 40)
    monkeypatch.setenv("BRIDGE_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("BRIDGE_ALLOWED_HOSTS", "bridge.example.com")
    app = create_app(registry)
    client = TestClient(
        app, client=("203.0.113.9", 2), base_url="http://bridge.example.com",
        headers={"authorization": f"Bearer {'x' * 40}"},
    )
    assert client.get("/roots", headers={"Origin": "https://app.example.com"}).status_code == 200
    # Loopback origins stop being implicitly trusted once public mode is on.
    assert client.get("/roots", headers={"Origin": "http://localhost:3000"}).status_code == 403
```

All eight assertions above were run and pass.

### 1.5 Operator-visible consequence

Anyone reaching the bridge by a non-loopback name (`http://my-box.local:8787`,
a container hostname, a reverse proxy) starts getting `403 host-not-allowed` and
must set `BRIDGE_ALLOWED_HOSTS`. This is a deliberate breaking change and belongs
in the changelog under a `Changed`/`Security` heading, plus a line in the README
troubleshooting section.

---

## 2. Make reads genuinely bounded

Fixes finding 1.3, which is the case where `SECURITY.md` states something untrue
rather than merely incomplete.

### 2.1 Implementation

Add to `bridge.py`:

```python
def _read_bounded_bytes(path: Path, limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes, reporting whether more remained.

    Reads limit+1 so truncation is detected without a second stat() and without
    ever holding more than the cap (plus one byte) in memory.
    """
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        return data[:limit], True
    return data, False
```

In `read_file`, replace the non-document branch:

```python
if ext in DOCUMENT_EXTS and ext in doc_parsers.supported_extensions():
    data = self._render_document(resolved).encode("utf-8")
    truncated = len(data) > self.max_read_bytes
    if truncated:
        data = data[: self.max_read_bytes]
else:
    data, truncated = _read_bounded_bytes(resolved, self.max_read_bytes)
```

Cutting mid-UTF-8 is safe because the existing decode uses
`errors="replace"`; a split sequence becomes one replacement character.

Apply the same treatment to `_read_text_file`, or delete it once section 4 lands
and nothing calls it.

### 2.2 Test

```python
def test_read_file_does_not_load_whole_file(registry, sample_root):
    with open(sample_root / "big.bin", "wb") as handle:
        handle.truncate(400 * 1024 * 1024)  # sparse: no real disk cost
    bridge = ReadOnlyBridge(registry, max_read_bytes=64 * 1024)

    tracemalloc.start()
    out = bridge.read_file("notes", "big.bin")
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert out["truncated"] is True
    assert out["bytes"] == 64 * 1024
    assert peak < 8 * 1024 * 1024
```

Measured: peak drops from **419 MB to 0.20 MB**. The assertion fails on current
`main`, which is what makes it a regression test rather than decoration.

### 2.3 Remaining exposure (do not skip)

This does **not** fix the document path. `pypdf` and `openpyxl` read the whole
file themselves, so `_render_document` still has no bound. Gate it on size
before parsing:

```python
DEFAULT_DOC_MAX_FILE_BYTES = 25 * 1024 * 1024

# in read_file, before dispatching to _render_document:
if resolved.stat().st_size > self.doc_max_file_bytes:
    raise ValueError(
        f"Document exceeds the {self.doc_max_file_bytes} byte parse cap."
    )
```

Expose it as `BRIDGE_DOC_MAX_FILE_BYTES` in `config.py`. This part was not
verified against real PDF/XLSX files, so test it with the `documents` extra
installed.

---

## 3. Widen secret-path matching

Fixes finding 1.2, where three documents promise `.env*` and key-material
exclusion but the filter covers three literal filenames.

### 3.1 Implementation

In `fs_safety.py`, move `.env` from an exact name to a prefix and add the
extensionless credential files that an extension-based filter cannot catch:

```python
SENSITIVE_FILE_PREFIXES = (
    "token", "secret", "secrets", "credential", "credentials",
    ".env",                                    # .env, .env.staging, .env.prod, ...
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",   # SSH keys have no extension
)

SENSITIVE_FILE_NAMES |= {
    ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc",
    "kubeconfig", "credentials", "service-account.json",
}

SENSITIVE_FILE_SUFFIXES += (
    ".jks", ".keystore", ".ppk", ".kdbx", ".p8", ".der", ".csr",
)

IGNORED_DIR_NAMES |= {".ssh", ".gnupg", ".aws", ".kube", ".docker"}
```

Verified: all 16 paths from the finding table are excluded afterwards, and
`notes/plan.md` stays readable.

### 3.2 Decision needed: `token` prefix false positives

The `token` prefix already blocks ordinary source files such as
`tokenizer.py`, `tokens.css`, and `token_utils.go`. Two options:

1. **Keep it, document it.** Consistent with the project's fail-closed stance;
   an operator who hits it can rename or re-scope. Add a README note.
2. **Exempt known code extensions** (`.py`, `.ts`, `.go`, `.css`, ...) from
   prefix matching while keeping extensionless and data files blocked.

Recommendation: option 1. A read-only bridge over user files should err toward
hiding, and the surprise is cheap to document. Option 2 adds a second policy
surface that will drift.

### 3.3 Test

Port the finding table directly, so the docs and the tests cannot diverge:

```python
@pytest.mark.parametrize("rel", [
    ".env", ".env.local", ".env.staging", ".env.dev", ".env.prod", ".env.test",
    "id_rsa", "id_ed25519", ".ssh/id_rsa", ".netrc", ".git-credentials",
    ".npmrc", ".pypirc", "kubeconfig", "service-account.json", "keystore.jks",
])
def test_documented_secret_paths_are_excluded(rel):
    assert is_sensitive_rel_path(rel) or is_ignored_rel_path(rel)
```

Also add an end-to-end case: write `.env.staging` into an allowlisted root and
assert `GET /read` returns `403` and that it appears in neither `/files` nor
`/search` output. Unit-level filter tests alone would not have caught this class
of bug.

### 3.4 Documentation must change with it

`README.md`, `SECURITY.md` (guarantee 8), and `THREAT_MODEL.md` (adversary 6)
all describe the old behaviour. Update them in the same commit, and state the
list is best-effort rather than exhaustive: it is a safety net, not a licence to
allowlist a directory full of secrets.

---

## 4. Rewrite range and tail as streaming reads

Fixes findings 2.1 and 2.2.

### 4.1 Decision needed: is `.log` sensitive or readable?

`.log` currently sits in both `SENSITIVE_FILE_SUFFIXES` (blocking all reads) and
`bridge.TEXT_EXTS` (advertising it as searchable). Those cannot both be right,
and the contradiction means `tail_file` refuses its own headline use case.

Recommendation: drop `.log` from the sensitive suffixes. A log inside a
directory the operator deliberately allowlisted is ordinary text, and tailing it
is why the tool exists. Keep `.db`, `.sqlite*`, `.bak`, and `.backup` excluded,
since those are bulk data rather than something a person reads.

If the answer is instead "logs stay blocked," then `.log` must come out of
`TEXT_EXTS` and the README should stop implying that tail works on logs.

### 4.2 Implementation

Both helpers currently call `_read_text_file`, which enforces the 1 MB *search*
cap and reads the entire file. Iterate the file handle instead; memory stays
proportional to the requested window, not the file.

```python
def read_file_range(self, alias, rel_path, *, start_line=1, line_count=120,
                    max_chars=None) -> dict:
    resolved = self.registry.resolve(alias, rel_path)
    root = self.registry.root_path(alias)
    rel = resolved.relative_to(root).as_posix()
    assert_public_path_allowed(rel)
    if not resolved.is_file():
        raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")

    limit = _bounded_int(max_chars, default=self.read_max_chars,
                         minimum=1, maximum=self.read_max_chars)
    start_line = _bounded_int(start_line, default=1, minimum=1, maximum=1_000_000)
    line_count = _bounded_int(line_count, default=120, minimum=1, maximum=1000)

    stop = start_line + line_count
    collected: list[str] = []
    used = 0
    total = 0
    with resolved.open("r", encoding="utf-8", errors="replace") as handle:
        for idx, line in enumerate(handle, start=1):
            total = idx
            if start_line <= idx < stop and used < limit:
                collected.append(line[:limit])   # guard pathologically long lines
                used += len(line)

    text, truncated = _clamp_text("".join(collected), limit)
    return {
        "ref": self.registry.public_ref(alias, rel),
        "start_line": start_line,
        "end_line": min(total, stop - 1),
        "total_lines": total,
        "content": text,
        "truncated": truncated,
        "limits": {"max_chars": limit},
    }
```

For `tail_file`, a bounded ring buffer gives a single pass with constant memory:

```python
from collections import deque

last_lines = _bounded_int(last_lines, default=120, minimum=1, maximum=2000)
window: deque[str] = deque(maxlen=last_lines)
total = 0
with resolved.open("r", encoding="utf-8", errors="replace") as handle:
    for idx, line in enumerate(handle, start=1):
        total = idx
        window.append(line[:limit])
text, truncated = _clamp_text("".join(window), limit)
start_idx = max(0, total - len(window))
```

`maxlen` caps the buffer at 2000 lines and `line[:limit]` caps each entry, so a
single-line 2 GB file cannot blow up the process.

Verified on a 5.4 MB fixture (well past the old 1 MB refusal): range returns
`line3\nline4\n` with `total_lines == 500000` at under 4 MB peak, and tail
returns the final two lines correctly.

### 4.3 Tests

- Range and tail against a file larger than `search_max_file_bytes`; both must
  succeed. These fail on current `main` with `ValueError`.
- `tail_file` on a `.log` file, matching whichever policy 4.1 settles on.
- Range past EOF returns what exists with an accurate `total_lines` rather than
  raising.
- A file whose last line has no trailing newline.
- `tracemalloc` bound on the tail path, mirroring 2.2.

---

## 5. Align the MCP surface with the spec

Fixes findings 3.1, 3.2, and 3.3.

### 5.1 Route errors to the right channel

The spec separates two failure kinds, and the distinction is functional rather
than cosmetic: a tool-execution error is returned as a normal result with
`isError: true` so the client can surface it to the model and let it retry with
corrected arguments. A JSON-RPC `error` means the request could not be
dispatched at all, and the model never sees it.

SEP-1303 draws the line: structurally invalid input is a protocol error, while
input that is well-formed but violates the tool's domain rules is an execution
error. A path outside an allowlisted root is the latter.

| Situation | Now | Should be |
| --- | --- | --- |
| Unknown tool name | `-32603` | `-32602` protocol error |
| `arguments` not an object | `-32602` | unchanged |
| `PathSafetyError` | `-32603` | `isError: true` result |
| `FileNotFoundError` | `-32603` | `isError: true` result |
| Genuine internal bug | `-32603` | unchanged |

```python
_TOOL_NAMES = frozenset(t["name"] for t in tool_schemas(1))


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


# inside handle_json_rpc, replacing the tools/call branch:
elif method == "tools/call":
    name = str(params.get("name"))
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        return _json_rpc_error(request_id, -32602, "arguments must be an object")
    if name not in _TOOL_NAMES:
        return _json_rpc_error(request_id, -32602, f"Unknown tool: {name}")
    try:
        result = _tool_result(_call_tool(bridge, name, args))
    except Exception as exc:
        result = _tool_error(f"{type(exc).__name__}: {exc}")
```

Verified: a traversal attempt now returns `isError: true` with no top-level
`error`, an unknown tool returns `-32602`, and a valid read is unchanged with no
`isError` key.

Keep the message free of absolute paths. The existing exceptions are
alias-relative, so `f"{type(exc).__name__}: {exc}"` is safe today; if that
changes, this becomes a path-disclosure leak.

### 5.2 Stop answering notifications

JSON-RPC forbids responding to a notification. Only
`notifications/initialized` is special-cased today, so anything else
(`notifications/cancelled`, for instance) draws a `"id": null` error response.
Key off the absence of `id`, which is what actually defines a notification:

```python
if method.startswith("notifications/") or "id" not in request:
    return None  # the HTTP layer already turns None into 204
```

### 5.3 Handle `MCP-Protocol-Version`

Clients send this header after initialization, and a server that does not
recognise the value should answer `400 Bad Request` naming what it supports. A
missing header means an older client; assume `2025-03-26`.

```python
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18",)

# in the mcp_read handler, before parsing the body:
requested = request.headers.get("mcp-protocol-version")
if requested and requested not in SUPPORTED_PROTOCOL_VERSIONS:
    return JSONResponse(
        {"error": {
            "code": -32022,
            "message": "Unsupported protocol version",
            "data": {"requested": requested,
                     "supported": list(SUPPORTED_PROTOCOL_VERSIONS)},
        }},
        status_code=400,
    )
```

---

## 6. Fix `.html` extraction

Fixes finding 4.1: `doc_parsers._ALWAYS` advertises `.html` as always supported,
but `_extract_html` imports `bs4`, which is in no dependency group. The failure
is swallowed, so HTML silently yields no text.

Preferred fix is a stdlib fallback, so the `_ALWAYS` claim becomes true with no
new dependency:

```python
from html.parser import HTMLParser


class _TextExtractor(HTMLParser):
    """Collect visible text, skipping script/style and other non-content tags."""

    _SKIP = {"script", "style", "noscript", "svg", "canvas", "template"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._depth += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._depth:
            self._depth -= 1

    def handle_data(self, data):
        if not self._depth and data.strip():
            self.parts.append(data.strip())
```

Have `_extract_html` try `bs4` first and fall back to this when the import
fails. Verified: `<style>` and `<script>` contents are dropped while headings and
paragraphs survive.

Alternative, if a real HTML parser is wanted: add `beautifulsoup4>=4.12` to the
`documents` extra and gate `.html` on availability the way `.pdf` is gated,
removing it from `_ALWAYS`. Either is fine; the current state, claiming support
that silently does not work, is not.

---

## 7. The four one-line fixes

No design work needed.

**Constant-time token comparison** (finding 1.4). Replace both `token != expected`
comparisons in `server._authorized`:

```python
import hmac


def _token_matches(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode(), expected.encode())
```

Verified for match, mismatch, and empty-input cases.

**Enforce `maxItems`** (finding 2.3). At the top of `read_multiple_files`:

```python
MAX_PATHS_PER_CALL = 50

if len(paths) > MAX_PATHS_PER_CALL:
    raise ValueError(f"At most {MAX_PATHS_PER_CALL} paths per call.")
```

`ValueError` already maps to `400`. Schemas are client-side hints, so the server
has to check.

**CI job for the documents extra** (finding 4.2). All six document tests skip on
every run today. Add a job installing `".[documents,test]"`, and add a guard so
silent skipping cannot come back:

```python
@pytest.mark.skipif(
    not os.getenv("BRIDGE_REQUIRE_DOCUMENTS"),
    reason="only enforced in the documents CI job",
)
def test_document_extras_are_installed():
    assert {".pdf", ".docx", ".pptx", ".xlsx"} <= doc_parsers.supported_extensions()
```

**Document the missing env vars** (finding 4.3). Add to the README limits table
and `.env.example`: `BRIDGE_XLSX_MAX_SHEETS`, `BRIDGE_XLSX_MAX_ROWS`,
`BRIDGE_XLSX_MAX_COLS`, plus everything introduced here
(`BRIDGE_ALLOWED_ORIGINS`, `BRIDGE_ALLOWED_HOSTS`, `BRIDGE_DOC_MAX_FILE_BYTES`).

---

## 8. Definition of done

| Criterion | Status |
| --- | --- |
| Every doc claim backed by a test or reworded | done |
| CI runs base and `documents` installs, no silent skips | done |
| `CHANGELOG.md` records the breaking `Host`/`Origin` change | done |
| Sections marked as landed rather than left as pending plans | done |

On the first row: the honest fix for a claim that is too strong is sometimes to
weaken the claim rather than harden the code. "Bounded reads" was worth
implementing. "No secret can ever be read" is not achievable by a filename
filter, so the docs now say best-effort.

## 9. What remains open

Not addressed here, and deliberately left for a maintainer decision:

- **`/call`'s future** (finding 1.5). Its localhost-only guarantee still infers
  locality from `X-Forwarded-For`/`Forwarded`, which SSH port forwarding and
  some tunnel clients omit. `SECURITY.md` now qualifies the claim instead of
  overstating it. Removing the endpoint would shrink the surface at no
  functional cost, since `POST /mcp` covers the same tools, but that is a
  breaking API change and belongs in its own release.
- **Over-broad silent directory exclusion** (finding 2.4). `build`, `dist`,
  `env`, `runtime`, and `outputs*` are still hidden with no diagnostic. Making
  the ignore list configurable is on the roadmap.
- **Windows verification.** Everything here was developed and tested on macOS;
  CI covers Windows, but the `Host`/`Origin` and streaming paths have not been
  exercised on a Windows host by hand.
- **Parser sandboxing.** The third-party parser libraries (pypdf, python-docx,
  python-pptx, openpyxl) run in-process; an OOXML archive-bomb preflight
  reduces the risk but does not sandbox the parsers themselves.
- **Action-pin verification.** The CI workflow pins `actions/checkout` and
  `actions/setup-python` to commit SHAs, but the pinned versions have not been
  manually audited for the current workflow.

## 10. Additional hardening implemented in PR #3

Beyond the original review findings, this PR also implements:

- **HTTP request body streaming** — `_json_body` reads from `request.stream()`
  incrementally and stops with `413` as soon as the limit is crossed, rather
  than calling `request.body()` first. `Content-Length` is not trusted as the
  only enforcement, and malformed or negative values are rejected with `400`.
- **MCP notification 202** — Notifications return `HTTP 202 Accepted` with no
  body instead of `204 No Content`, per the Streamable HTTP transport.
- **Server-side JSON-RPC and tool argument validation** — Envelope checks
  (`jsonrpc` must be `"2.0"`, method must be a string, params must be an
  object, ids must be valid types) and exact-type argument validation (a string
  is not a boolean, a boolean is not an integer, integer bounds, array rules).
  `POST /call` runs the same validation as `POST /mcp`.
- **Rate limiting** — In-memory fixed-window per-peer limiter. Defaults to
  disabled in private mode; public/tunnel mode always has a finite default
  (600/min). Keyed by socket peer address only; never trusts `X-Forwarded-For`
  or `Forwarded`. Refusals return `429` with `rate-limited` and `Retry-After`.
- **Stable public error codes** — All caller-facing surfaces use documented
  codes (`path-excluded`, `file-not-found`, `not-a-directory`,
  `invalid-argument`, `permission-denied`, `unknown-root`, `archive-rejected`,
  `internal-error`) instead of raw exception text. Unexpected failures are
  logged server-side with their traceback.
- **OOXML archive-bomb preflight** — ZIP directory inspection for member
  count, total uncompressed size, per-member size, compression ratio,
  encrypted entries, and unsafe member names before any parser touches the
  archive. Configurable via `BRIDGE_DOC_MAX_*` environment variables.
- **`list_files` output cap** — Returns at most `BRIDGE_LIST_FILES_MAX_ENTRIES`
  entries with a `truncated` flag; true pagination is a documented follow-up.
- **CI hardening** — Workflow permissions are `contents: read`, actions are
  pinned to immutable commit SHAs, and a `package` job builds the wheel and
  smoke-tests the installed package. The action pins were lifted to the
  current Node-24 majors (checkout v7.0.1, setup-python v7.0.0) to clear the
  Node 20 deprecation warnings, still pinned to immutable SHAs.

## 11. Review round two.

A second review found additional correctness issues, all fixed in this round:

- **`tail_file` window accounting** — silently auto-evicted `deque(maxlen=...)`
  left the character-budget counter stale and could discard valid tail lines;
  both limits are now enforced explicitly.
- **Aggregate-error sanitization** — `read_multiple_files` now routes per-file
  failures through the shared classifier instead of embedding raw exception
  text.
- **`/call` exact-type validation** — the envelope is validated before
  dispatch (non-empty string `tool`, object `args` when present); falsy `args`
  and stringified tool names are no longer coerced, and unknown tools return
  the stable `unknown-tool` code.
- **JSON-RPC notification order** — the envelope is validated before the
  id-absence notification check; malformed objects are answered, `notifications/*`
  with an `id` is `-32600`, and an empty HTTP body is `400 invalid-json`.
- **`initialize` validation** — `protocolVersion`, `capabilities`, and
  `clientInfo` are validated, and protocol negotiation is explicit.
- **Effective rate-limit reporting** — `/health` exposes configured vs
  effective limits.
- **OOXML zero-compressed-size edge case** — a doctored entry declaring
  `file_size > 0` with `compress_size == 0` is rejected as an implausible
  ratio.

The MCP surface remains a stateless subset (handshake, tools, notifications);
full lifecycle/session conformance is not claimed.

## 12. Review round three.

A third review found protocol and input-hardening issues, all fixed in this
round:

- **Strict JSON parsing** — `NaN`/`Infinity`/`-Infinity` are rejected and
  parser errors (`ValueError`, `RecursionError`, ...) map to `400 invalid-json`
  rather than an unhandled 500; JSON-RPC ids accept finite floats only.
- **Safe response ids** — an invalid/untrusted id is never reflected in an
  early-envelope error; the response id is `null`.
- **JSON-RPC response objects** on `POST /mcp` are rejected with
  `400 unexpected-json-rpc-response` (no server-to-client requests exist to
  correlate).
- **`tools/call.arguments` is optional** — omitted means `{}`; falsy values
  are rejected, matching `/call`.
- **Many-chunk body bounds** — bodies accumulate into one `bytearray`; the
  stable `request-body-too-large` code replaces an interpolated message.
- **Secret-free logs** — unexpected exception messages are not logged; only
  type, frames, and an incident id are.
- **Aggregate string-field budget** — `read_multiple_files` counts the
  caller-visible payload strings (paths, refs, error codes, content) plus a
  per-item allowance against `max_chars`, counted as Python characters and
  reported as `max_payload_chars`/`used_payload_chars`. It is not a serialized
  JSON or HTTP response cap, and the docs say so explicitly.
- **Schema/runtime alignment** — `start_line` carries its 1,000,000 maximum
  and string args are capped at 1024 chars; the HTTP endpoints refuse
  out-of-range values instead of clamping.
- **Error-code documentation** — codes are documented by category (tool
  execution, HTTP transport/input, auth/exposure, rate limit) instead of a
  single over-broad enum.

The package remains at `0.3.0` while the PR is under review; a version bump is
a required pre-release step.

## 13. Review round four.

A fourth review found final protocol and accuracy issues, all fixed:

- **Unpaired surrogate rejection** — escaped lone surrogates (`\ud800`..) in
  incoming JSON are rejected as `400 invalid-json` via a recursive
  post-parse validation, so no `UnicodeEncodeError` at serialization can
  escape as an HTTP 500. Valid surrogate pairs and normal non-BMP text still
  work.
- **Filesystem surrogateescape safety** — the same lone-surrogate policy is
  applied to *filesystem-derived* strings. On POSIX, a filename with
  undecodable bytes is decoded by Python as a lone surrogate (e.g.
  `b"bad-\xff.txt"` -> `"bad-\udcff.txt"`), which strict UTF-8 JSON cannot
  encode. Discovery (`list_files`, `search`) skips such entries so one
  undecodable filename does not break a listing; direct reads of such a path
  return the stable `path-excluded` error; and `INCLUDE_LOCAL_PATHS=1` debug
  output omits unsafe local paths. One shared `text_safety` helper backs both
  the incoming-JSON check and this filesystem check.
- **Deterministic id precedence** — the JSON-RPC handler validates `jsonrpc`,
  `method`, then `id` type, then `params`, so an invalid id combined with
  malformed params returns exactly `-32600` with `id: null`.
- **HTTP `max_chars` strictness** — `/read`, `/read-range`, `/tail`, and
  `/search` reject explicit out-of-range `max_chars` with `400
  invalid-argument` instead of silently clamping, matching MCP and `/call`.
- **Aggregate budget semantics** — `read_multiple_files.max_chars` is
  documented as a caller-visible payload-string budget in Python characters
  (not a serialized response cap) and reported as
  `max_payload_chars`/`used_payload_chars`.
- **Test repair** — the accidentally empty 64 KiB UTF-8 chunk-boundary test
  was restored as an independent test, separating it from the unrelated HTTP
  bounds test, and the tautological serialized-size assertion was removed.

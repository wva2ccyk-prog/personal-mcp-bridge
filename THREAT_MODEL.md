# Threat model (short)

## Assets

- The contents of allowlisted local directories.
- The bearer token, when one is configured.
- The fact and layout of the operator's local filesystem (path disclosure).

## Trust boundaries

- Loopback caller (the operator's own machine) is semi-trusted: in private
  mode with no token, loopback may call the read-only endpoints and the
  localhost-only `/call`.
- Remote/forwarded caller is untrusted: it can only reach the dedicated
  read-only endpoints, and only with a valid bearer token in public mode.

## Adversaries and mitigations

1. Remote attacker without a token.
   In public mode, all dedicated endpoints require a valid bearer token; the
   server refuses to start without a strong one. `/call` is refused outright
   for forwarded/remote requests.

1a. Hostile web page in the operator's own browser (DNS rebinding).
   The dangerous case for a loopback service: the operator visits a page, and
   its script points `fetch()` at the bridge. The browser supplies the loopback
   connection, so peer-address checks see nothing wrong. Mitigated by requiring
   a loopback or allowlisted `Host` and refusing any non-loopback, non-allowlisted
   `Origin`. Browsers do not let scripts forge either header. A missing `Origin`
   is accepted because non-browser clients omit it and no attack depends on it.

2. Attacker trying path traversal or symlink escape.
   Paths are relative-only and validated; resolved paths must stay within the
   allowlisted root; symlinks are not followed out of the root.

3. Token leakage via URL.
   `?token=` persistent-token auth is refused in public mode and off by default
   locally, so tokens do not end up in logs, history, or referrers.

4. Path/topology disclosure.
   Responses use alias-relative refs. Absolute paths are emitted only with an
   explicit private-mode debug flag, never in public mode.

5. Resource exhaustion.
   Reads and searches are size-, character-, and match-bounded, and the read
   paths stream rather than loading whole files, so peak memory does not scale
   with file size. Document parsing is the exception and is refused above
   `BRIDGE_DOC_MAX_FILE_BYTES`, because the parser libraries read whole files.

6. Secret file discovery.
   Common secret, runtime, dependency, cache, and generated-output paths are
   excluded from listing, direct reads, and search traversal, so a caller cannot
   enumerate or read them through any tool. Coverage is filename-based and
   therefore best-effort: every `.env*` variant, token/secret/credential
   prefixes, SSH private keys, the usual credential stores, key material,
   databases, and backups. A secret kept under an ordinary name is not
   protected, which is why the allowlist remains the boundary that matters.

7. Malicious document content (when the optional `documents` extra is
   installed).
   PDF/DOCX/PPTX/XLSX reads run third-party parser libraries (pypdf,
   python-docx, python-pptx, openpyxl) on file content, which extends the
   trust boundary to those libraries. Parsing stays read-only and never
   executes document content; a parse failure degrades to no text rather than
   raising. OOXML formats (DOCX/PPTX/XLSX) additionally pass archive-bomb
   preflight (member count, total uncompressed size, per-member size,
   compression ratio, encrypted entries, member names) before any parser
   touches the file, so a compressed "bomb" that is below the file-size
   limit cannot expand into a huge payload during parsing.

8. Network-layer resource exhaustion (HTTP flood).
   An in-memory fixed-window rate limiter keyed by socket peer address
   protects the whole HTTP surface. Public/tunnel mode always has a finite
   default limit (600/min, configurable); private mode is unlimited by
   default. State is periodically pruned and capped.

## Out of scope

- A malicious operator allowlisting a sensitive directory on purpose.
- Transport encryption (run behind your own TLS-terminating tunnel).
- Multi-tenant isolation: this is a single-operator tool.

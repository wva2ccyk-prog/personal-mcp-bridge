# Threat model (short)

## Assets

- The contents of allowlisted local directories.
- Files that limited write/edit endpoints can change when explicitly enabled.
- Bearer tokens for read and write surfaces.
- The fact and layout of the operator's local filesystem.
- MCP tool schemas and limits exposed to connected clients.

## Trust boundaries

- Loopback caller is semi-trusted for read-only local use. In private mode with
  no read token, loopback may call read endpoints and localhost-only `/call`.
- Read MCP caller is trusted to use read-only tools exposed through `POST /mcp`.
- Write MCP caller is separately trusted. `POST /mcp-write` requires
  `BRIDGE_ENABLE_WRITES=1` and a dedicated write token.
- Remote/forwarded caller is untrusted. It can only reach dedicated endpoints and
  must provide valid bearer tokens.

## Adversaries and mitigations

1. Remote attacker without a token.
   In public mode, dedicated endpoints and MCP endpoints require a valid bearer
   token; startup refuses weak or missing tokens.

2. Attacker trying path traversal or symlink escape.
   Paths are relative-only and validated; resolved paths must stay within the
   allowlisted root; symlinks are not followed out of the root.

3. Token leakage via URL.
   Persistent `?token=` auth is refused in public mode and off by default
   locally, so tokens do not end up in logs, history, or referrers unless the
   operator explicitly enables local/dev query-token auth.

4. Accidental write exposure.
   Write endpoints are disabled by default, require a separate token, are
   text-extension-only, have size caps, and back up existing files before
   applying changes. The read MCP endpoint does not list write tools.

5. Command execution escalation.
   Out of scope by design. The bridge does not expose command execution,
   agent-job execution, browser automation, or GitHub credential operations.

6. Path/topology disclosure.
   Responses use alias-relative refs. Absolute paths are emitted only with an
   explicit private-mode debug flag, never in public mode.

7. Secret file discovery.
   Common secret, runtime, dependency, cache, and generated-output paths are
   excluded from listing, direct reads, and search traversal.

8. Resource exhaustion.
   Reads, searches, writes, and JSON request bodies are bounded by runtime
   limits. MCP tool schemas advertise the active read/write caps at startup.

## Out of scope

- A malicious operator allowlisting a sensitive directory on purpose.
- Transport encryption. Run behind your own TLS-terminating tunnel.
- Multi-tenant isolation. This is a single-operator tool.

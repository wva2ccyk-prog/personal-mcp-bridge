# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project aims
to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once it
leaves alpha.

## [Unreleased]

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

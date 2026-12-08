# Changelog

All notable changes to the focus-day TUI (`focus-day-tui`) are recorded here.
The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/)
and the versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Backwards-compatibility policy

The product and agent services deploy on every merge to `main`, but an
installed TUI changes only when its user upgrades. So **every change to the
product API or the agent API stays backwards compatible with every released
TUI version**, unless the change is marked **Breaking** in this file and in
the release notes. A breaking entry names the minimum TUI version that works
with the new service, so users know when they must upgrade.

To release, add a `## [X.Y.Z] - YYYY-MM-DD` section here, set the same version
in `pyproject.toml` and push the tag `focus-day-vX.Y.Z`
([DEPLOYMENT.md](../docs/DEPLOYMENT.md#releasing-the-tui)). The section is
published as the GitHub Release notes.

## [Unreleased]

### Fixed

- The progress preview names each card by title (with a shortened ID) instead
  of the ID alone. It falls back to the ID against a service that does not
  send titles (#199).

## [1.0.0] - 2026-12-03

First public release.

### Added

- Standalone `focus-day` binaries for Windows x64, macOS (Apple silicon and
  Intel) and Linux x64, attached to the GitHub Release with a `SHA256SUMS`
  file and build provenance attestations.
- Installation through Homebrew (macOS, Linux), Scoop (Windows) and PyPI
  (`uv tool install focus-day-tui`, `pipx install focus-day-tui`).
- `focus-day --version`.

### Changed

- `focus-day` talks to the deployed service by default
  (`https://ospsd-team4-product.onrender.com` and
  `https://ospsd-team4-product-agent.onrender.com`). Use `--api-url`,
  `--agent-url`, `FOCUS_DAY_API_URL` or `FOCUS_DAY_AGENT_URL` to point it at a
  local service.

[Unreleased]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/compare/focus-day-v1.0.0...HEAD
[1.0.0]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases/tag/focus-day-v1.0.0

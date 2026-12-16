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

## [1.0.2] - 2026-12-16

A fix for Windows. No breaking changes: 1.0.2 works with the deployed service,
and 1.0.0 and 1.0.1 keep working against it too.

### Fixed

- On Windows, the **Focus day** form rejected valid time zones such as
  `America/New_York` when the computer had no time zone database, so a focus
  day could not be planned from the form. focus-day now includes the time zone
  data (the `tzdata` package) in the standalone binaries and installs it with
  the PyPI package, so there is nothing to set up (#220).

## [1.0.1] - 2026-12-09

Fixes from launch-week feedback (#198). No breaking changes: 1.0.1 works with
the deployed service, and 1.0.0 keeps working against it too.

### Fixed

- The progress preview names each card by title (with a shortened ID) instead
  of the ID alone, so you can see which card you are approving. It falls back
  to the ID against a service that does not send titles (#199).
- The Status screen shows **You** as the owner of your own plans, and its
  summary says "Owned by you", instead of your display name (#200). Against a
  service that does not say who owns the plan, it shows the name as before.
- After you sign in, the browser tab no longer ends on "127.0.0.1 refused to
  connect" if it reloads. focus-day now redirects the tab to the service's
  sign-in result page (`/auth/done`), which stays available after focus-day
  closes its local listener. The redirect carries only the outcome, never the
  login code or tokens (#202).

### Changed

- The README's Status section now says that an empty **Day** shows the
  issue's most recently planned block, whether that day is today, earlier or
  later, and that `○ Not scheduled <day>` appears only when you set a **Day**
  with no block for the issue (#200). The lookup itself is done by the
  service, which already behaves this way for every TUI version.

### Service changes (no upgrade needed)

These shipped with the product and agent services on 2026-12-09 and apply to
every TUI version:

- Asking the agent "When am I working on <card>?" without a date answers
  with the most recently planned block: the day, its start and end time in
  your time zone, and how much is left, or "no progress reported yet". It
  says "you" when the plan is yours (#200).
- The agent no longer replies with an empty or punctuation-only message (such
  as a lone `.`); it shows a short fixed sentence instead (#199).
- Reporting progress for a date with no booked focus day now says so and asks
  you to use the date the card was scheduled for, instead of showing
  `Agent request failed (HTTP 404)` (#207).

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

[Unreleased]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/compare/focus-day-v1.0.2...HEAD
[1.0.2]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/compare/focus-day-v1.0.1...focus-day-v1.0.2
[1.0.1]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/compare/focus-day-v1.0.0...focus-day-v1.0.1
[1.0.0]: https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases/tag/focus-day-v1.0.0

# Level 4.1 verification: traceability (#119)

One row for each bullet of the Level 4.1 Verification list, as #119's
acceptance criteria and #106 enumerate it, with the test that checks it or the
evidence section that records it, and its status. Every automated row is a
test in `product/tests/security/` (all paths below are relative to
`product/`), run by `product-checks` on Postgres. The suite drives the real
app with a fake Clerk and the fake connectors, two users A ("alice") and B
("bob") on separate fake accounts at all three providers, on the in-memory
store and on Postgres.

Statuses:

- **Passing**: the test passes in `uv run pytest tests/security -v` with
  `TEST_STATE_DB_URL` and `REQUIRE_POSTGRES_TESTS=1` (last run 2026-12-01).
  "Postgres only" tests skip on the in-memory store, which cannot survive a
  restart or encrypt.
- **Deferred (Level 4.2)**: not part of Level 4.1.
- **Pending (manual)**: needs the live service or a person outside the team;
  the evidence file is a template, not yet filled in.

How the suite checks, in every test:

- Each negative test has a positive control in the same module (a `test_control_*`
  test, or a control assertion on A's own object, named in the row).
- After each attempt on B's objects, `assert_unchanged` compares B's database
  rows (every table with a user ID, in Postgres; the equivalent reads in
  memory) and B's fake-provider call counters and data with what they were
  (`tests/security/conftest.py`, `Rig.snapshot`).
- `leak_scan` (#117) runs for every test of the package (an autouse fixture),
  with the session tokens, login codes, verifiers, Clerk secrets, provider
  secrets and the encryption key registered.
- Every HTTP response body the suite's client receives is scanned for a
  provider token or secret, a Clerk secret and the encryption key, and the
  test fails at its end if one holds any (`BodyScanner`, autouse).

## Test users

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| U1 | Two test users, each signed in through the Clerk round trip and connected to all three providers on their own accounts | `tests/security/conftest.py::rig` (every test of the package runs on it; A and B on separate fake Trello, Google Calendar and Dropbox accounts) | Passing |
| U2 | Automated checks for each of the five areas below, each alongside successful authorized requests | The controls named in each row; the `test_control_*` tests | Passing |

## Isolation

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| I1 | A substitutes B's approval ID: 404, identical to a random approval ID | `tests/security/test_isolation.py::test_a_substituting_bs_approval_id_is_404_and_changes_nothing` | Passing |
| I2 | A names B's Trello list ID: 404 on `PUT /v1/connections/trello/settings`, identical to a list that does not exist | `tests/security/test_isolation.py::test_a_choosing_bs_trello_list_is_404_and_changes_nothing` | Passing |
| I3 | A asks issue-status about B's issue on a list A cannot see: the response of a nonexistent issue (by ID and by title) | `tests/security/test_isolation.py::test_a_asking_about_an_issue_she_cannot_see_gets_the_nonexistent_answer` | Passing |
| I4 | A replay that names B's connection IDs is refused (the one request field that carries connection IDs) | `tests/security/test_isolation.py::test_a_replay_naming_bs_connections_is_412_and_changes_nothing` | Passing |
| I5 | No endpoint takes a connection ID or a user ID (route test over `app.routes`: path and query parameters and every field of each JSON body) | `tests/security/test_isolation.py::test_no_endpoint_takes_a_connection_or_user_id`. The one name it finds, `replay.connection_ids`, is an ownership check, not a selector, and is listed by name (I4) | Passing |
| I6 | The route test can fail: a planted route taking a connection or user ID, in the path, the query or the body, is found | `tests/security/test_isolation.py::test_the_route_inspection_flags_a_route_taking_a_connection_id` | Passing |
| I7 | After each attempt, B's fake-provider call counters and database rows are unchanged | `assert_unchanged(rig, BOB, before)` in I1 to I4 (`tests/security/test_isolation.py`) | Passing |
| I8 | Controls: A runs the same operations on A's own objects | `tests/security/test_isolation.py::test_control_a_confirms_with_her_own_approval`, `::test_control_a_chooses_her_own_trello_list`, `::test_control_a_asks_about_her_own_issue`, `::test_control_a_replays_her_own_failed_run`; and B's own approval is still confirmable after A's attempt (I1) | Passing |
| I9 | Agent requests (the agent forwards the user's token; isolation through the agent) | Not tested here | Deferred (Level 4.2) |

## Credential lifecycle

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| C1 | A missing, malformed or invalid access token is 401 `unauthenticated` with `WWW-Authenticate: Bearer`, on a read, a connections read and a write, and does nothing | `tests/security/test_credential_lifecycle.py::test_a_missing_malformed_or_invalid_token_is_401_and_does_nothing` (7 headers by 3 requests) | Passing |
| C2 | An expired access token is 401 (and a refreshed one is 200) | `tests/security/test_credential_lifecycle.py::test_an_expired_access_token_is_401_and_a_refreshed_one_is_200` | Passing |
| C3 | A revoked access token (revoked session) is 401 | `tests/security/test_credential_lifecycle.py::test_a_revoked_session_is_401_on_every_request` | Passing |
| C4 | A token replayed after sign-out is 401 (its refresh token too); the user's other device and B are unaffected | `tests/security/test_credential_lifecycle.py::test_a_token_replayed_after_sign_out_is_401` | Passing |
| C5 | A token replayed after sign-out everywhere is 401 on every session of the user; B is unaffected and A can sign in again | `tests/security/test_credential_lifecycle.py::test_a_token_replayed_after_sign_out_everywhere_is_401` | Passing |
| C6 | A token replayed after refresh-reuse detection is 401, the new tokens of the session included | `tests/security/test_credential_lifecycle.py::test_a_token_replayed_after_refresh_reuse_detection_is_401` | Passing |
| C7 | Control: a fresh token is 200 | `tests/security/test_credential_lifecycle.py::test_control_a_fresh_token_gets_200`, and the controls inside C2 and C4 to C6 | Passing |

## Sign-in integrity

After each failure the tests assert that no session row, no connection row
and (for sign-in) no user row was created (`counts` in
`tests/security/test_signin_integrity.py`).

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| S1 | A mismatched sign-in `state` creates no session and no connection (also: another sign-in's `state`) | `tests/security/test_signin_integrity.py::test_a_mismatched_sign_in_state_creates_no_session_and_no_connection`, `::test_another_sign_ins_state_creates_no_session_either` | Passing |
| S2 | A mismatched connect `state` creates no connection (also: another provider's `state`; a `state` is usable once) | `tests/security/test_signin_integrity.py::test_a_mismatched_connect_state_creates_no_connection`, `::test_another_providers_connect_state_creates_no_connection`, `::test_a_connect_state_is_usable_once` | Passing |
| S3 | A reused login code creates no second session (and revokes the first) | `tests/security/test_signin_integrity.py::test_a_reused_login_code_creates_no_second_session` | Passing |
| S4 | A reused provider code is rejected by the provider (the fake refuses it, the exchange is counted) and nothing is stored | `tests/security/test_signin_integrity.py::test_a_reused_provider_code_is_rejected_by_the_provider_and_stores_nothing` | Passing |
| S5 | A bad ID token (bad signature, `alg` none, wrong issuer, wrong audience, expired, nonce mismatch, unverified email, unknown key) creates no user, session or connection | `tests/security/test_signin_integrity.py::test_a_bad_id_token_creates_no_user_session_or_connection` | Passing |
| S6 | Controls: the same sign-in and connect, done properly, create their rows | `tests/security/test_signin_integrity.py::test_control_a_matching_state_signs_in_and_creates_the_session`, `::test_control_a_matching_connect_state_creates_the_connection`, and the control inside S4 and S5 | Passing |

## Persistence and renewal

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| P1 | A new app lifespan on the same database (a simulated restart) keeps the session and the connections working, with no new sign-in or connect (Postgres only) | `tests/security/test_persistence_renewal.py::test_a_restart_keeps_the_session_and_the_connections`; also `::test_a_session_signed_out_before_a_restart_stays_signed_out` | Passing (Postgres only) |
| P2 | Refresh persists the replacement tokens for all three providers: new ciphertext (Postgres) and `updated_at`, used by the next request, and across a restart | `tests/security/test_persistence_renewal.py::test_refresh_persists_replacement_tokens_for_all_three_providers`; `::test_the_renewed_tokens_survive_a_restart` (Postgres only) | Passing |
| P3 | A revoked grant gives 409 `reconnect_required` (for each provider, in use and at refresh), then reconnect, then success; B is unaffected | `tests/security/test_persistence_renewal.py::test_a_revoked_grant_needs_a_reconnect_and_then_works` | Passing |
| P4 | Control: the same requests succeed before the revocation, restart or expiry | `assert_works` in each test of `tests/security/test_persistence_renewal.py` | Passing |

## Secret handling and abuse

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| X1 | The log-leak fixture passes for the whole suite | The autouse `_scan_logs` fixture (`tests/security/conftest.py`); `tests/security/test_secrets_abuse.py::test_the_log_leak_scan_applies_to_every_test_in_the_suite`; `::test_a_whole_journey_logs_no_secret` | Passing |
| X2 | The log scan can fail on a planted provider or session token | `tests/security/test_secrets_abuse.py::test_the_log_leak_scan_catches_a_provider_token_in_a_log_record` | Passing |
| X3 | No provider token or Clerk secret appears in any HTTP response body the suite produces | The autouse `_scan_bodies` fixture; `tests/security/test_secrets_abuse.py::test_no_response_body_holds_a_secret` | Passing |
| X4 | The body scan can fail on a planted secret (a provider token, a Clerk key, the encryption key) and passes a safe body | `tests/security/test_secrets_abuse.py::test_the_body_scan_catches_a_planted_secret` | Passing |
| X5 | Rate limits trigger: 429 `rate_limited` with `Retry-After`, per user (API), per IP (sign-in), per session (refresh); the next window succeeds | `tests/security/test_secrets_abuse.py::test_the_per_user_limit_returns_429_with_retry_after`, `::test_sign_in_attempts_are_limited_per_ip_and_store_nothing`, `::test_refresh_attempts_are_limited_per_session_and_do_not_rotate` | Passing |
| X6 | A denial leaves the data unchanged (a denied confirm books nothing and saves no plan; a denied sign-in stores nothing) | `tests/security/test_secrets_abuse.py::test_a_write_denied_by_the_limit_changes_nothing`, `::test_sign_in_attempts_are_limited_per_ip_and_store_nothing` | Passing |
| X7 | Tokens at rest are hashes (sessions) and ciphertext (provider tokens, Postgres only) | `tests/security/test_secrets_abuse.py::test_session_tokens_are_stored_only_as_hashes`, `::test_provider_tokens_are_stored_encrypted` | Passing |

## Live run

Recorded in [level4-1-live.md](level4-1-live.md) (a template until the team
fills it in).

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| L1 | Two real users sign in and connect all three providers; their events and docs land in their own accounts | [level4-1-live.md, Check 1](level4-1-live.md#check-1-two-real-users-sign-in-and-connect-all-three-providers) | Pending (manual) |
| L2 | A substitutes B's approval ID against production: 404; the control is A's own | [level4-1-live.md, Check 2](level4-1-live.md#check-2-a-substitutes-bs-approval-id-against-production) | Pending (manual) |
| L3 | Both services restart (redeploy or restart, reopen the TUI): both users still signed in and connected, no prompts | [level4-1-live.md, Check 3](level4-1-live.md#check-3-restart-and-both-users-are-still-signed-in-and-connected) | Pending (manual) |
| L4 | A provider token refreshes: new `updated_at` and ciphertext in the database | [level4-1-live.md, Check 4](level4-1-live.md#check-4-a-provider-token-refreshes) | Pending (manual) |
| L5 | Provider access is revoked: 409 `reconnect_required`, the user reconnects, the plan works | [level4-1-live.md, Check 5](level4-1-live.md#check-5-access-revoked-at-the-provider-then-reconnect) | Pending (manual) |
| L6 | Sign-out on one device: its old token is 401, the other device works | [level4-1-live.md, Check 6](level4-1-live.md#check-6-sign-out-on-one-device) | Pending (manual) |
| L7 | The Render logs and Grafana hold no token (each user's `fd_at_` prefix and the access-token values used in the run) | [level4-1-live.md, Check 7](level4-1-live.md#check-7-no-token-in-the-logs) | Pending (manual) |

## Outside tester

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| O1 | Someone outside the team creates an account, connects all three providers and completes a scenario, using only `GETTING_STARTED.md` | [level4-1-outside-tester.md, Steps the tester took](level4-1-outside-tester.md#steps-the-tester-took) | Pending (manual) |
| O2 | They return later and are still signed in and connected | [level4-1-outside-tester.md, Return visit](level4-1-outside-tester.md#return-visit) | Pending (manual) |
| O3 | They disconnect a provider | [level4-1-outside-tester.md, Disconnecting a provider](level4-1-outside-tester.md#disconnecting-a-provider) | Pending (manual) |
| O4 | Every confusing or broken step links to a fix commit or is listed as remaining | [level4-1-outside-tester.md, What we changed](level4-1-outside-tester.md#what-we-changed) | Pending (manual) |

## Setup and records required by #119

| # | Bullet | Test or evidence | Status |
| --- | --- | --- | --- |
| D1 | "Level 4.1 one-time setup" exists in DEPLOYMENT.md, and a teammate other than its author follows it on the disposable service (or records why not) | [DEPLOYMENT.md, Level 4.1 one-time setup](../DEPLOYMENT.md#level-41-one-time-setup); the follow-through is recorded in [level4-1-live.md, Run details](level4-1-live.md#run-details) | Section written; follow-through Pending (manual) |
| D2 | The Clerk instance used in production is recorded; if development, it is a known limitation | [level4-1-live.md, Run details](level4-1-live.md#run-details); [DESIGN.md, "Clerk development instance in production"](../DESIGN.md#known-limitations-and-future-work); [DEPLOYMENT.md](../DEPLOYMENT.md#clerk-the-development-instance-on-purpose). Launch is on the development instance (decision 2026-11-29) | Limitation recorded; instance in use Pending (manual) |
| D3 | Google Calendar's consent screen is "In production" before launch, or the 7-day limit is a dated known limitation | [level4-1-live.md, Run details](level4-1-live.md#run-details); [DESIGN.md, known limitations](../DESIGN.md#known-limitations-and-future-work) (the 7-day limit, with the Level 4.1 note) | Limitation recorded; consent screen status Pending (manual) |
| D4 | `smoke_check.py` against production: how it authenticates | [DEPLOYMENT.md, The release smoke check in production](../DEPLOYMENT.md#the-release-smoke-check-in-production) (readiness and signed-out checks only; the signed-in mode is not wired into the release) | Documented |
| D5 | #106's acceptance criteria can be checked from this issue's evidence | This table, with [level4-1-live.md](level4-1-live.md) and [level4-1-outside-tester.md](level4-1-outside-tester.md) | Pending (manual) until those two are filled in |

## Known gaps in the automated suite

- **Agent requests** are Level 4.2 (I9).
- **Provider call counters are per fake account**, not per user, for the
  provider's own data (tracker, calendar, storage); the fake OAuth servers'
  `introspect` counter is shared by every user, so the isolation tests
  compare the token, refresh and revoke counters and B's data, not
  `introspect`.
- **The fakes stand in for the providers' real behaviour.** The connector
  tests carry the live evidence for each (`evidence/trello-oauth.md`,
  `evidence/dropbox-roundtrip.md`, `evidence/clerk-setup.md`); a revoked
  grant seen while a token is still valid shows as a 409 here, but the
  connection is marked `reconnect_required` only by a rejected refresh or the
  connector's rejected-grant hook (P3).
- **The restart is simulated** with a second app lifespan in the same
  process; the live restart is L3.

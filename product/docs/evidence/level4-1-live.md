# Level 4.1 live verification (#119)

> **Pending: to be filled by the team.** Nothing below has been run. Every
> field marked `TODO` is for the person who runs the check. Do not fill a
> field from memory, and do not paste a token, a secret or an unredacted
> response here: replace each with `<redacted>` and keep only status codes,
> error codes, timestamps, row counts and the first characters named in the
> check. If a check fails, record the failure, link the fix and run it
> again; do not delete the failed run.

This is the live half of the Level 4.1 checks. The automated half is
`product/tests/security/`
([level4-1-verification.md](level4-1-verification.md) maps every check).
The checks follow the HW3 Part II grading rubric, sections 7.4 and 9, which
graders run against the deployed product. The rubric number is given with
each check.

## Run details

| | |
| --- | --- |
| Run date (UTC) | TODO |
| Run by | TODO |
| Service | TODO (production `https://ospsd-team4-product.onrender.com`, and the agent service's URL) |
| Deployed commit | TODO (the `commit` that `GET /readyz` reports) |
| User A | TODO (a disposable Google account; name it by role only, for example "teammate 1") |
| User B | TODO (a second disposable Google account, with its own Trello, Dropbox and calendar) |

### Prerequisites for graders

Graders sign in as new users and connect all three providers, so these must
hold before the run (and before grading):

| | |
| --- | --- |
| Google Calendar consent screen | **In production since 2026-12-01** (user type External; unverified). Google lists the app as "requires verification" because `calendar.events` is a sensitive scope; the team did not submit it for review. Users see Google's "unverified app" screen and continue with **Advanced → Go to …**; at most 100 users can ever grant the scope (the lifetime user cap). Connections made while the screen was in Testing were reconnected: TODO (who, date). Screenshot of the Audience page: TODO |
| Trello connect for a user outside the team's workspace | TODO (works / does not: the Trello app only accepts members of its owning workspace, [DEPLOYMENT.md](../DEPLOYMENT.md#4-trello-the-oauth-20-client); record how graders get access) |

Shell variables used below (never printed):

- `URL`: the API service's base URL.
- `AGENT_URL`: the agent service's base URL.
- `A_TOKEN`, `B_TOKEN`: the users' access tokens. Read them from the TUI's
  keychain entry (macOS:
  `security find-generic-password -s focus-day -a "$URL" -w`, the
  `access_token` field) or from `POST /auth/refresh`. They last one hour.
- `DB_URL`: the state database's External Database URL, from the password
  manager.

## Check 1: each user connects their own providers (9.4)

Each user connects their own provider accounts with narrowly scoped access,
and each user's effects land only in their own accounts.

Steps: A and B each open the TUI on their own machine, sign in with Google,
open **Connections**, connect Trello (and pick a list), Google Calendar and
Dropbox, then propose and confirm a focus day.

| Field | Value |
| --- | --- |
| Command(s) | TODO (`curl -sS -H "Authorization: Bearer $A_TOKEN" $URL/v1/connections`, once per user) |
| Timestamp (UTC) | TODO |
| Redacted output | TODO (per user: each connection's `provider`, `status` and scopes as granted, with any email redacted; the focus-day response's `status` and `created` ids) |
| Evidence A | TODO (events in A's own calendar, `/standup-<day>.md` in A's own Dropbox App Folder, A's own Trello list; screenshots) |
| Evidence B | TODO (the same for B) |
| Neither user's events or doc appear in the other's accounts | TODO (yes / no) |
| Result | TODO (PASS / FAIL) |

## Check 2: A substitutes B's IDs through the API (9.3)

Signed in as A, use B's proposal (approval) ID and B's connection IDs.
Expected: the documented denial and none of B's data. The control is A's
own object.

| Field | Value |
| --- | --- |
| Command(s) | TODO. Propose as B (`POST /v1/focus-day` with `{"day": "<day>"}`) and keep its `approval_id`. Propose as A, then confirm A's plan as A with **B's** `approval_id`, then with A's own. Replay a run as A naming B's `connection_ids` (from B's focus-day response) |
| Timestamp (UTC) | TODO |
| Redacted output, B's approval ID | TODO (expected: 404, `error.code` `not_found`, no field of B's) |
| Redacted output, B's connection IDs | TODO (expected: 412 `precondition_failed`, no field of B's) |
| Redacted output, control | TODO (expected: 200 with A's own approval) |
| B's records unchanged afterwards | TODO (B's approval still confirmable as B, 200; nothing new in B's accounts) |
| Result | TODO (PASS / FAIL) |

## Check 3: restart with a proposal awaiting approval (7.4, 9.4)

Both services restart while a proposal is pending. Afterwards the proposal
is still pending, nothing has executed, no completed write is replayed, and
the sessions and connections still work.

| Field | Value |
| --- | --- |
| Before the restart | TODO (A proposes a focus day and does **not** confirm; note the `approval_id`, and what is in A's calendar and Dropbox) |
| How it was restarted | TODO (Render **Restart service** on both the API and the agent service, or a new release; timestamps before and after) |
| After the restart | TODO (A reopens the TUI: no sign-in or connect prompt; `GET /v1/connections` all `connected`; A's calendar and Dropbox unchanged; confirming the pending `approval_id` now succeeds once and books exactly once) |
| Redacted output | TODO |
| Result | TODO (PASS / FAIL) |

## Check 4: a refreshed provider token works after a restart (9.4)

Force a provider token to refresh, then restart, and the refreshed token
still works.

| Field | Value |
| --- | --- |
| Command(s), before | TODO. With `psql "$DB_URL"`: `SELECT provider, updated_at, encode(sha256(access_ct), 'hex') AS access_ct_sha256 FROM provider_connections WHERE user_id = '<A's user id>' ORDER BY provider;` (the hash of the ciphertext, never the ciphertext) |
| Command(s), force | TODO (`UPDATE provider_connections SET access_expires_at = now() - interval '1 minute' WHERE user_id = '<A's user id>' AND provider = 'google_calendar';`) |
| Command(s), request | TODO (A's focus-day proposal) |
| Command(s), after | TODO (the same `SELECT`: `updated_at` and hash changed) |
| Restart, then request again | TODO (restart the services; A's next proposal is 200 with no reconnect) |
| Timestamps (UTC) | TODO |
| Result | TODO (PASS / FAIL) |

## Check 5: disconnecting a provider (9.4)

Disconnecting stops new work through that provider and shows a reconnect
path. The service never falls back to a developer's or another user's
credentials.

| Field | Value |
| --- | --- |
| Command(s) | TODO (A disconnects Google Calendar on the TUI's Connections screen; A proposes a focus day; A reconnects; A proposes again) |
| Timestamps (UTC) | TODO |
| Redacted output, after disconnect | TODO (expected: 409, `error.code` `reconnect_required`, `error.details` `{"provider": "google_calendar", "reason": "not_connected"}`; the TUI shows the reconnect prompt) |
| No other account was used | TODO (nothing new in B's or any developer's calendar) |
| Redacted output, after reconnect | TODO (expected: 200) |
| Result | TODO (PASS / FAIL) |

## Check 6: sign-out, then replay at the API and the agent (9.1)

After sign-out, replaying the old credential fails at both the API service
and the agent service. The control is the same request before sign-out.

| Field | Value |
| --- | --- |
| Control (before sign-out) | TODO (`curl -sS -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $A_TOKEN" $URL/v1/me` gives 200; `curl -sS -H "Authorization: Bearer $A_TOKEN" -H 'Content-Type: application/json' -d '{"question":"What is on my plan today?"}' $AGENT_URL/v1/agent/messages` answers with A's plan) |
| Sign-out | TODO (`focus-day --sign-out`) |
| Replay at the API | TODO (the same `/v1/me` call with the old token: expected 401, `WWW-Authenticate: Bearer`) |
| Replay at the agent | TODO (the same agent call with the old token: expected no data of A's in the answer, and the agent's call to the API is a 401) |
| Timestamp (UTC) | TODO |
| Result | TODO (PASS / FAIL) |

## Check 7: no credential in a log entry or a model request (9.6)

Provider tokens are encrypted with a key stored apart from the database
(automated: `test_provider_tokens_are_stored_encrypted`; the key is in the
Render environment group only). This check inspects real records.

| Field | Value |
| --- | --- |
| A log entry | TODO (one actual API log entry for a request from checks 1 to 6, from the Render log, with its timestamp: it holds no token, `Authorization` value or secret) |
| A recorded model request | TODO (one actual request the agent sent to the model, from the agent's trace or log: it holds no token or secret) |
| Repository | TODO (`git grep -nE 'fd_(at|rt)_[A-Za-z0-9_-]{20}|ya29\.|sk_(test|live)_'` on the release commit: no results) |
| Client bundle | TODO (the same search over the installed TUI package: no results) |
| Result | TODO (PASS / FAIL) |

## Summary

| Check | Rubric | Result | Date (UTC) |
| --- | --- | --- | --- |
| 1. Each user connects their own providers | 9.4 | TODO | TODO |
| 2. B's IDs through the API are denied | 9.3 | TODO | TODO |
| 3. Restart with a pending proposal | 7.4, 9.4 | TODO | TODO |
| 4. Refreshed token works after a restart | 9.4 | TODO | TODO |
| 5. Disconnect stops new work | 9.4 | TODO | TODO |
| 6. Sign-out replay at API and agent | 9.1 | TODO | TODO |
| 7. No credential in a log or model request | 9.6 | TODO | TODO |

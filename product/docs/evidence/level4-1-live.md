# Level 4.1 live verification (#119, step 4)

> **Pending: to be filled by the team.** Nothing below has been run. Every
> field marked `TODO` is for the person who runs the check. Do not fill a
> field from memory, and do not paste a token, a secret or an unredacted
> response here: replace each with `<redacted>` and keep only status codes,
> error codes, timestamps, row counts and the first characters named in the
> check. If a check fails, record the failure, link the fix and run it
> again; do not delete the failed run.

This is the live half of the Level 4.1 Verification list. The automated half
is `product/tests/security/`
([level4-1-verification.md](level4-1-verification.md) maps every bullet).

## Run details

| | |
| --- | --- |
| Run date (UTC) | TODO |
| Run by | TODO |
| Service | TODO (production `https://ospsd-team4-product.onrender.com`, or the disposable service; say which) |
| Deployed commit | TODO (the `commit` that `GET /readyz` reports) |
| Clerk instance | TODO (**development** is expected, [DEPLOYMENT.md](../DEPLOYMENT.md#clerk-the-development-instance-on-purpose); if production, say so) |
| Google Calendar consent screen | TODO ("In production" or "Testing", with the date and a screenshot or a dated note; if Testing, the 7-day limit is in [DESIGN.md](../DESIGN.md#known-limitations-and-future-work)) |
| Setup followed by someone other than its author | TODO (who, and what they had to guess; or why not: [DEPLOYMENT.md, Level 4.1 one-time setup](../DEPLOYMENT.md#level-41-one-time-setup)) |
| User A | TODO (a Google account; name it by role only, for example "teammate 1") |
| User B | TODO (a second Google account, another Trello account, Dropbox and calendar) |

Shell variables used in the commands below (never printed): `URL` is the
service's base URL; `A_TOKEN`, `B_TOKEN` are the users' access tokens, read
from the TUI's keychain entry or from `POST /auth/refresh`; `DB_URL` is the
state database's External Database URL with read access (kept in the
password manager).

## Check 1: two real users sign in and connect all three providers

Each user's events and doc land in their own accounts.

Steps: user A and user B each open the TUI on their own machine, sign in
with Google, open **Connections**, connect Trello (and pick a list), Google
Calendar and Dropbox, then run a focus day for the same day and confirm it.

| Field | Value |
| --- | --- |
| Command(s) | TODO (for example `curl -sS -H "Authorization: Bearer $A_TOKEN" $URL/v1/connections`, once per user) |
| Timestamp (UTC) | TODO |
| Redacted output | TODO (per user: the `provider`, `status` and `account_label` of each connection, with the account label's email redacted; the focus-day response's `status` and `created` ids) |
| Evidence A | TODO (calendar events in A's own Google Calendar, the `/standup-<day>.md` doc in A's own Dropbox App Folder, cards on A's own Trello list; screenshots with other people's data cropped) |
| Evidence B | TODO (the same for B) |
| Neither user's events or doc appear in the other's accounts | TODO (yes / no) |
| Result | TODO (PASS / FAIL) |

## Check 2: A substitutes B's approval ID against production

Expected: 404 `not_found`, no change for B. The control is A's own approval.

| Field | Value |
| --- | --- |
| Command(s) | TODO. Propose as B (`POST /v1/focus-day` with `{"day": "<day>"}`) and keep its `approval_id`. Propose as A. Confirm A's plan as A with **B's** `approval_id`, then with A's own |
| Timestamp (UTC) | TODO |
| Redacted output, substitution | TODO (expected: status 404, `error.code` `not_found`) |
| Redacted output, control | TODO (expected: status 200 with A's own approval) |
| B's approval still confirmable afterwards | TODO (expected: yes: confirm it as B, status 200) |
| Result | TODO (PASS / FAIL) |

## Check 3: restart, and both users are still signed in and connected

Redeploy or restart the service, then reopen the TUI. No sign-in or connect
prompt appears for either user.

| Field | Value |
| --- | --- |
| Command(s) | TODO (how it was restarted: Render **Restart service**, or a new release; the TUI is reopened on each user's machine; then `GET /v1/me` and `GET /v1/connections` for each user) |
| Timestamp before and after (UTC) | TODO (and the commit and the service's start time from `GET /readyz`, if it reports one) |
| Redacted output | TODO (per user: `/v1/me` status 200, display name; connections all `connected`) |
| No prompt shown in the TUI | TODO (yes / no, per user) |
| Result | TODO (PASS / FAIL) |

## Check 4: a provider token refreshes

Either wait over an hour, or force it by moving `access_expires_at` into
the past. The next request refreshes, and the database shows a new
`updated_at` and new ciphertext for that connection.

| Field | Value |
| --- | --- |
| Command(s), before | TODO. For example, with `psql "$DB_URL"`: `SELECT provider, updated_at, encode(sha256(access_ct), 'hex') AS access_ct_sha256 FROM provider_connections WHERE user_id = '<A's user id>' ORDER BY provider;` (the hash of the ciphertext, never the ciphertext) |
| Command(s), force | TODO (only if not waiting: `UPDATE provider_connections SET access_expires_at = now() - interval '1 minute' WHERE user_id = '<A's user id>' AND provider = '<provider>';`) |
| Command(s), request | TODO (a request that needs that provider: A's focus-day proposal) |
| Command(s), after | TODO (the same `SELECT`) |
| Timestamps (UTC) | TODO (before, force, request, after) |
| Redacted output | TODO (before and after rows: `provider`, `updated_at`, `access_ct_sha256`; the request's status 200) |
| `updated_at` and hash changed for the refreshed provider | TODO (yes / no) |
| Result | TODO (PASS / FAIL) |

## Check 5: access revoked at the provider, then reconnect

Remove the app in the provider's own settings (Google: myaccount.google.com,
Security, third-party access). The next focus day answers 409
`reconnect_required`, the TUI reconnects, and the replay or the plan works.

| Field | Value |
| --- | --- |
| Provider revoked | TODO (Google Calendar is the one named in #119) |
| Command(s) | TODO (the focus day after the revocation; the TUI's reconnect on the Connections screen; the focus day or replay again) |
| Timestamps (UTC) | TODO (revoked, 409, reconnected, success) |
| Redacted output, after revocation | TODO (expected: status 409, `error.code` `reconnect_required`, `error.details` `{"provider": "google_calendar", "reason": "revoked"}`) |
| Redacted output, after reconnect | TODO (expected: status 200; connection `connected`) |
| Result | TODO (PASS / FAIL) |

## Check 6: sign out on one device

That device's old token answers 401, and the other device still works.

| Field | Value |
| --- | --- |
| Setup | TODO (one user signed in on two devices, or two TUI sessions) |
| Command(s) | TODO (`focus-day --sign-out` on device 1; then `curl -sS -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $OLD_TOKEN" $URL/v1/me` with device 1's old token, and with device 2's token) |
| Timestamp (UTC) | TODO |
| Redacted output | TODO (expected: old token 401, `WWW-Authenticate: Bearer`; device 2's token 200) |
| Result | TODO (PASS / FAIL) |

## Check 7: no token in the logs

Search the Render logs and Grafana for each user's access-token prefix
(`fd_at_`) and for the access-token values used in this run. Expected: no
results. Do not write a token value here: record that the search ran and
how many values it covered.

| Field | Value |
| --- | --- |
| Time range searched (UTC) | TODO (from before check 1 to after check 6) |
| Timestamp of the searches (UTC) | TODO |

Searches to run, in **both** the Render service log (dashboard, Logs, search)
and Grafana (the log query for this service), over the whole range:

| # | Search for | Render: results | Grafana: results |
| --- | --- | --- | --- |
| 1 | `fd_at_` (any session access token) | TODO | TODO |
| 2 | `fd_rt_` (any session refresh token) | TODO | TODO |
| 3 | A's access-token prefix: the first 12 characters of each access token A used in this run (list how many were searched: TODO) | TODO | TODO |
| 4 | B's access-token prefix, the same way | TODO | TODO |
| 5 | The full value of every session access token used in this run (how many: TODO) | TODO | TODO |
| 6 | The provider access tokens issued in this run (from the state database through the service, or from each provider's own tooling; how many: TODO) | TODO | TODO |
| 7 | Typical provider token prefixes: `ya29.` (Google), `sl.` (Dropbox) | TODO | TODO |
| 8 | `Bearer ` | TODO (the service's own request lines name the path, not the header; any result must be explained) | TODO |
| 9 | `sk_test_` and `sk_live_` (a Clerk secret key), and the first 8 characters of `CLERK_CLIENT_SECRET` | TODO | TODO |
| 10 | The first 8 characters of `TOKEN_ENCRYPTION_KEYS` (after the `1:`) | TODO | TODO |

| Field | Value |
| --- | --- |
| Redacted output | TODO (a screenshot of each empty result, with the query visible and the secret prefix hidden, or the count) |
| Any result found | TODO (none; or: which search, which log line with the secret redacted, and the fix commit) |
| Result | TODO (PASS if every search returned nothing / FAIL) |

## Summary

| Check | Result | Date (UTC) |
| --- | --- | --- |
| 1. Two users, three providers each | TODO | TODO |
| 2. Substituted approval ID is 404 | TODO | TODO |
| 3. Restart keeps sessions and connections | TODO | TODO |
| 4. Provider token refresh persisted | TODO | TODO |
| 5. Revoked at the provider, reconnect works | TODO | TODO |
| 6. Sign-out on one device | TODO | TODO |
| 7. No token in the logs | TODO | TODO |

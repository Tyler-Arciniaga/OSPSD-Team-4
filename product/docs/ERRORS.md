# Errors

This is the single reference for every error the product service can report:
startup failures, the error bodies of `POST /v1/focus-day`,
`GET /v1/issue-status` and `POST /v1/progress`, and how each provider's
failures map to them. Code that maps errors links here instead of
repeating the tables.

## Codes and HTTP statuses

The operations reuse the HW1 error codes from `issue_tracker_contract.errors`
(`ErrorCode`, `STATUS_FOR_CODE`), so callers branch on the same codes as for
the HW2 service. Sign-in adds its own codes, listed after this table.

| Code                     | HTTP status |
| ------------------------ | ----------- |
| `invalid_input`          | 422         |
| `not_found`              | 404         |
| `access_denied`          | 403         |
| `service_not_configured` | 503         |
| `precondition_failed`    | 412         |
| `provider_error`         | 502         |
| `internal_error`         | 500         |

`idempotency_key_reused` (422) exists in the HW1 model but the product does
not use it. `request_in_progress` (409) is used since #109, for a second
write by the same user ([below](#request_in_progress)).

Level 4.1 adds product-level codes in the same `{"error": {"code",
"message"}}` shape (the agreed list is in issue #106). Implemented so far:

| Code              | HTTP status | When |
| ----------------- | ----------- | ---- |
| `unauthenticated` | 401         | A missing, malformed, unknown, expired or revoked credential: no or a non-`Bearer` `Authorization` header, an unknown or expired access token, a revoked session; also a rejected login code (`POST /auth/token`) or refresh token (`POST /auth/refresh`) |
| `reconnect_required` | 409      | A provider connection the operation needs is missing, expired or revoked ([below](#reconnect_required)) |
| `reauthentication_required` | 403 | A sensitive action (`PATCH /v1/me`, `DELETE /v1/me`) on a session whose sign-in with Clerk was more than 15 minutes ago. Refreshing the session does not reset this; only signing in again does ([Account errors](#account-errors)) |
| `request_in_progress` | 409     | The same user has another write operation running ([below](#request_in_progress)) |

`unauthenticated` is one response for every case, so a caller cannot tell
which check failed: the message is always `Sign in again.`, and the
response sets `WWW-Authenticate: Bearer` and `Cache-Control: no-store`. The
reason is logged (`event: unauthenticated`, a fixed `reason`), never the
credential.

| Code | HTTP status | When |
| ---- | ----------- | ---- |
| `rate_limited` | 429 | Over a rate limit (#117, DESIGN.md "Rate limits"). `Retry-After` gives the seconds left in the one-minute window (1 to 60). On `/auth/start` and `/auth/callback` the body is an HTML page |
| `agent_busy` | 429 | Agent service only: `POST /v1/agent/messages` when all `AGENT_MAX_CONCURRENT_RUNS` slots (default 3 per instance) are taken. Nothing is read or changed. The `Retry-After-Sec` header is 5 (not the standard `Retry-After`). The body is `{"error": {"code", "message"}, "detail": message}` with the message "The planner is busy; nothing was changed. Try again in 5 s." |
| `invalid_input` | 413 | A body over 64 KiB (`Content-Length` or chunked), rejected before parsing |
| `invalid_input` | 414 | A query string over 2 KiB |
| `service_not_configured` | 503 | The rate-limit counter (state database) is unavailable on a fail-closed route: `/auth/*` and writes (focus-day, progress, connection create/delete). Reads fail open |

### `agent_busy`

The agent service runs at most `AGENT_MAX_CONCURRENT_RUNS` model runs at once
per instance (default 3). A request that finds no free slot is refused at
once, before it reads or saves any state, so nothing changed and the user can
simply ask again after `Retry-After-Sec` seconds. Confirming, resuming and
cancelling a review do not use a slot.

### `request_in_progress`

One user runs one write operation at a time, on every instance: a focus-day
confirm (or replay) or a progress confirm takes the user's write lock
(`StateStore.user_write_lock`) before it starts. A second one by the same
user does not wait: it fails the `validate` step with 409
`request_in_progress`, `retryable: true`, `may_have_applied: false`, before
any provider is called and with nothing applied. Message: `Another request of
yours that changes data is still running. Wait for it to finish, then retry.`
Proposals, issue-status and the other users' requests never get it. If the
lock cannot be taken because the state store is unavailable, the step fails
with a retryable 500 `internal_error` instead.

### `reconnect_required`

`POST /v1/focus-day` needs all three connections, `GET /v1/issue-status`
needs Trello's and `POST /v1/progress` needs Trello's and Google Calendar's.
Before any provider is called, each needed connection is checked (and its
access token refreshed if it expires within 120 seconds). If one is
unusable, the operation fails its first step (`validate` for focus-day and
progress, `find_issue` for issue-status) with 409, in the step error body
below, and calls no provider and no other user's account:

```json
{"code": "reconnect_required", "message": "Connect trello again, then retry.",
 "details": {"provider": "trello", "reason": "revoked"},
 "step": "find_issue", "retryable": false, "may_have_applied": false}
```

`details.provider` is the first unusable connection in the order `trello`,
`google_calendar`, `dropbox`. `details.reason`:

| Reason | When |
| ------ | ---- |
| `not_connected` | The user never connected it, or disconnected it |
| `expired` | The access token expired and the provider gave no refresh token |
| `revoked` | The provider refused the refresh token (`invalid_grant`, or a 401 on refresh; for Trello also a 403 `unauthorized_client`, its answer to a used refresh token). The connection is marked `reconnect_required`, its tokens are deleted, and a security event is logged (provider and user ID, never a token). Also: the stored tokens no longer decrypt (their key was lost or removed from `TOKEN_ENCRYPTION_KEYS`); the row is left as it is and `connection_undecryptable` is logged |

A provider can also reject a token **during** an operation, after the
connection checked out. Dropbox is the first: an auth error from Dropbox
(an expired or revoked access token) during `check_doc` or
`write_standup_doc` fails that step with the same 409 body
(`details.provider: dropbox`, `reason` `expired` when Dropbox says the
access token expired, otherwise `revoked`), `retryable: false` and
`may_have_applied: false`. The connection is also marked
`reconnect_required` and its tokens deleted (as for a rejected refresh
token, with the same security event), so the next request fails fast at its
first step. Events already booked stay in `created`, and the run is
`partial` as for any later step; after reconnecting, replay it. Any other
Dropbox permission error keeps today's `access_denied` mapping and does not
mark the connection.

Trello (#112) works the same way for the tracker: a 401 from Trello during
`list_issues` or `find_issue` (cards read), or during `delete_issues`, fails
that step with the 409 body above (`details.provider: trello`, `reason:
revoked`), marks the connection and deletes its tokens. A 403 is
`access_denied` and does not mark the connection, and a 429 or 5xx is a
retryable `provider_error`; no Trello response text is ever returned or
logged, only the status code (as `cause`, in logs).

The fix is `POST /v1/connections/{provider}` and retrying. If refreshing
failed transiently (an outage, a timeout, or another request for the same
connection refreshing it for longer than the lock wait), the operation
instead fails the same step with 502 `provider_error`, `retryable: true`,
and the stored connection is unchanged. If the state database cannot be
read, it fails the same step with 500 `internal_error`, `retryable: true`
(`Your connections could not be read. Try again later.`).

## Connection errors

`GET /v1/connections/{provider}/callback` is a browser page
(`connections/flow.py`). A problem shows a 400 HTML page and stores nothing:

| Page message | Cause |
| ------------ | ----- |
| `This connect link has expired or was already used. Start again from the terminal.` | `state` is missing, unknown, already used, or more than 10 minutes old |
| `Connecting failed. Start again from the terminal.` | the `state` was issued for another provider; no `code`; or the provider refused the code (unknown, used, or a PKCE mismatch) |
| `You signed out after starting this connect. Sign in and start again.` | the session that started the connect has been revoked since |
| `Access was not granted. Start again from the terminal to connect.` | the provider returned `error` (e.g. `access_denied`) |
| `Calendar access was not granted. Connect again and allow calendar access.` | Google Calendar only (#113): the user unticked `calendar.events` on Google's consent screen; the grant is revoked, best effort. Other providers show the generic message below |
| `Not every permission Focus Day needs was granted. Start again from the terminal and allow all of them.` | the granted scopes do not include the connector's `required_scopes`; the grant is revoked, best effort |

If the provider is unavailable while the code is exchanged or the account
is read, the page says `The provider is unavailable. Try again from the
terminal.` with 503. Each failure logs `connect_rejected` (or
`connect_denied`) with the provider and a fixed `reason`, never a code,
`state` or token. Whose connection it is comes only from the `state`: a
session sent with the callback is ignored.

`POST`, `GET` and `DELETE` on `/v1/connections` need a session (401
`unauthenticated` otherwise); an unknown provider is 404 `not_found`.
`DELETE` returns 200 even if revoking at the provider fails, with
`revoked_at_provider: false` and a `revoke_url` where the user can remove
access by hand: the connection was already deleted, so no usable token
remains.

### Trello list errors

`GET /v1/connections/trello/lists` and `PUT /v1/connections/trello/settings`
return the plain error shape `{"error": {"code", "message", "details"?,
"retryable"?}}`:

| Status | Code | When |
| ------ | ---- | ---- |
| 401 | `unauthenticated` | no session |
| 409 | `reconnect_required` | no Trello connection (`details.reason: not_connected`), or Trello rejected the token (401; the connection is marked, as above) |
| 403 | `access_denied` | Trello answered 403; the connection is not marked |
| 502 | `provider_error`, `retryable: true` | Trello answered 429 or 5xx, timed out, or the refresh failed transiently; the connection and settings are unchanged |
| 404 | `not_found` | `PUT`: `list_id` is not in the caller's own `/lists` result (another user's list and a list that does not exist look the same) |
| 422 | `invalid_input` | `PUT`: the body is not exactly `{"list_id": "<1 to 64 characters>"}` |

### `precondition_failed` for a missing list

Focus-day (`validate`), progress (`validate`) and issue-status
(`find_issue`) need the Trello connection's `list_id`. If the user has not
chosen one, the step fails with 412 before any provider is built or called
(so no calendar, storage or Trello call is made):

```json
{"code": "precondition_failed", "message": "Choose a Trello list",
 "details": [{"field": "list_id", "message": "Choose a Trello list"}],
 "step": "validate", "retryable": false, "may_have_applied": false}
```

The fix is `PUT /v1/connections/trello/settings`. Reconnecting the same
Trello account keeps the list; connecting a different account clears it.

## Sign-in errors

After the TUI handles the callback, the browser follows a 302 to
`GET /auth/done?result=signed_in|cancelled|failed`. This public page displays
a fixed message and can be reloaded after the TUI closes its listener. A missing
or unknown result displays a generic message. Responses use `Cache-Control: no-store`.

`GET /auth/start` and `GET /auth/callback` are browser pages
(`src/ospsd_team4_product/auth/`). A problem returns a 400 HTML page and
never redirects:

| Page message | Cause |
| ------------ | ----- |
| `This sign-in request is not valid. Start again from the terminal.` | `/auth/start`: `redirect_uri` is not exactly `http://127.0.0.1:<1024-65535>/callback`, `state` is not 16 to 128 URL-safe characters, `code_challenge` is not 43 base64url characters, or `code_challenge_method` is not `S256` |
| `This sign-in link has expired. Start again from the terminal.` | `/auth/callback`: `state` is unknown, already used, or more than 10 minutes old |
| `Sign-in failed. Start again from the terminal.` | `/auth/callback`: no `code`, Clerk's token endpoint failed, or the ID token failed verification (signature, `alg`, `iss`, `aud`, `exp`/`iat`, `nonce`, or `email_verified` not true) |

If Clerk returns `error` for a known `state`, the browser is redirected to
the terminal with `error=access_denied&state=<the terminal's state>`.

Each failure logs `sign_in_rejected` (or `sign_in_denied`) with a fixed
`reason`, never a code, token, nonce or email. A malformed JSON body on
`POST /auth/token` or `/auth/refresh` is 422 `invalid_input`.

If the state database cannot be reached (a `StoreError`):

| Where | Response | Logged |
| ----- | -------- | ------ |
| `GET /auth/start`, `GET /auth/callback` | 503 HTML page `Sign-in is temporarily unavailable. Try again from the terminal in a minute.`, no redirect | `sign_in_unavailable` with the database error's class as `cause` |
| `POST /auth/token`, `/auth/refresh`, `/auth/logout`, `/auth/logout-all`, and every request that checks the bearer token (`GET /v1/me`) | 500 `internal_error`, `The service is temporarily unavailable. Try again later.`, `Cache-Control: no-store` | `store_unavailable` with `cause` |

Both are retryable: nothing was changed. They are logged as an outage,
without a stack trace, not as `unexpected_error`. A login code whose
exchange failed this way can be retried within its 60 seconds.

## Account errors

`GET`, `PATCH` and `DELETE /v1/me` (`src/ospsd_team4_product/auth/account.py`)
use the plain `{"error": {"code", "message"}}` shape, with
`Cache-Control: no-store`. A missing or bad credential is the 401
`unauthenticated` response above, checked before anything else.

| Status | Code | When | Changed |
| ------ | ---- | ---- | ------- |
| 422 | `invalid_input` | `PATCH`: `display_name` is missing, not a string, contains a control character (Unicode category `C*`, e.g. `\n`, `\x00`, a zero-width space), or is not 1 to 40 characters after trimming; or the body has another field (such as a user ID). `details` names the field. `DELETE`: the body is not exactly `{"confirm": true}` | Nothing |
| 403 | `reauthentication_required` | The session's sign-in is more than 15 minutes old. Message: `Sign in again to confirm this change, then retry.` | Nothing |
| 500 | `internal_error` | The state database is unreachable ([Sign-in errors](#sign-in-errors)) | `DELETE`: provider connections may already be disconnected; the account and its data are not deleted, and retrying is safe |

`DELETE /v1/me` returns 204 even when part of the cleanup outside this
service fails, because the local deletion is what releases the user's data
and claims:

| Failure | Response | Logged |
| ------- | -------- | ------ |
| Revoking a provider token fails (or the provider does not confirm it) | 204; the connection row is already deleted | `account_delete_revoke_failed` (warning) with `user_id`, `provider` and `outcome` |
| Deleting the Clerk user fails (an error status, a network error or a timeout) | 204; the local deletion stands | `account_delete_clerk_failed` (error) with `user_id`, `clerk_user_id` and `outcome`, so the Clerk user can be deleted by hand from the Clerk dashboard |

Every deletion logs `account_deleted` with `user_id`, `revoke_failures`
and `clerk` (`deleted` or `failed`). No event holds a token, a secret or
a display name.

## Step errors

Every failure inside an operation is a `StepError`
(`src/ospsd_team4_product/errors.py`). Only the adapters create them from
provider failures, and the operations from a state store failure
(`save_plan`, `read_plan`, the progress workflow's state-store steps, and
reading the caller's connections at `validate` or `find_issue`); nothing
else from a provider or the database reaches an operation.

| Field              | Meaning                                                                    |
| ------------------ | -------------------------------------------------------------------------- |
| `step`             | Focus-day: `validate`, `check_doc`, `list_issues`, `plan`, `create_events`, `write_standup_doc` or `save_plan`. Issue-status: `find_issue` or `read_plan`. Progress: `validate`, `log_progress`, `mark_blocks_done`, `delete_issues` or `record_remaining`. |
| `code`             | An HW1 code from the table above; it sets the HTTP status                  |
| `message`          | Safe to show callers. Always written by this service, never a provider's   |
| `retryable`        | Repeating the same request later may succeed (a transient outage)          |
| `may_have_applied` | A write was sent but its outcome is unknown, so it may have taken effect  |
| `details`          | Optional per-field problems (`ErrorDetail`), for invalid input             |
| `cause`            | A short internal reason, written to logs only, never returned              |

Provider messages are never passed on because they can contain paths, IDs,
URLs or operator hints. The one exception is the tracker: its `ServiceError`
messages already follow the HW1 rule (written by our tracker package for
callers), so they pass through unchanged.

## Propose and confirm

`POST /v1/focus-day` is called twice per day (#90,
[DESIGN.md](DESIGN.md#propose-then-confirm)):

1. **Propose:** the request without `confirm` (or with `"confirm": false`).
   Only `validate`, `check_doc`, `list_issues` and `plan` run. Success is
   200 with `status: proposed`, `steps`, `plan`, `doc_preview`, `calendar_titles`,
   `approval_id`, `skipped_issues` and `issues_truncated`. The write steps are `skipped`.
   The `doc_preview` string gives the exact standup Markdown and
   `calendar_titles` maps planned issue IDs to exact event titles.
   Nothing is booked, written or saved, so a proposal that fails has
   `may_have_applied: false` and can simply be sent again. A proposal does
   save a pending approval (below), which is why it returns `approval_id`.
2. **Confirm:** the same request plus `"confirm": true`, `"approval_id"`
   (the proposal's) and `"approved_plan"`, the proposal's `plan` copied
   unchanged. The client omits `doc_preview` from confirmation. The service
   independently checks the standup content against the recorded approval
   and writes the same verified bytes.
   The approval is checked and used up first
   ([`validate`](#approvals)). The reads then run again, and the `plan` step
   books nothing unless the recomputed plan equals `approved_plan`
   ([`plan`](#plan-approval-check)). Success is 200 with `status: ok`.

So a 200 body's `status` is `proposed` or `ok`, and an error body's is
`partial` or `failed`. A request that does not mean to book is never
treated as a booking, and the reverse: `approved_plan`, `approval_id` or
`replay` without `confirm: true` is rejected in `validate` (below).

**Breaking change (#116):** a confirm without `approval_id` is now a 422.
Send the `approval_id` of the proposal with every confirm of focus-day and
progress; a replay needs `replay.connection_ids` (below) and no approval.

### Approvals

A proposal's `approval_id` belongs to the user and the session that
proposed it. It is used once, and it expires 30 minutes after the proposal.
Confirming checks, in this order and before any provider is called
(`src/ospsd_team4_product/approvals.py`):

| Case                                                                                       | Code                  | HTTP | Message                                                      |
| ------------------------------------------------------------------------------------------ | --------------------- | ---- | ------------------------------------------------------------ |
| no approval with this id for the signed-in user (a random id, another user's, one already used, one of a session that signed out, or one cancelled by a disconnect) | `not_found`           | 404  | `This approval does not exist or was cancelled`              |
| the approval is older than 30 minutes                                                      | `precondition_failed` | 412  | `This approval expired; propose again`                       |
| the request or `approved_plan` is not what was proposed                                    | `precondition_failed` | 412  | `The request changed since you reviewed this plan`           |
| a connection was reconnected (a new connection row) since the proposal                     | `precondition_failed` | 412  | `Your connections changed since you reviewed this plan`      |

All four fail the `validate` step, are not retryable, and book nothing.
`not_found` has no `details` and is identical for another user's id, a used
id and a random one, so an id reveals nothing about other users. An edited
request leaves the approval in place (confirm the proposal as it was);
every other case ends it. Nothing is called on a provider.

What cancels approvals:

- `POST /auth/logout` cancels that session's approvals, and
  `POST /auth/logout-all` all of the user's.
- `DELETE /v1/connections/{provider}` cancels all of the user's approvals,
  whichever provider it is.
- Reconnecting a provider does not cancel them, but gives the connection a
  new id, so confirming an older proposal is the 412 "connections changed".
- A store failure while saving a proposal's approval is 500 `internal_error`
  (retryable) on step `plan` (focus-day) or `validate` (progress); while
  checking one, on `validate`. Nothing was booked.

A confirm uses its approval up even if a later step fails (a calendar
outage, say), so after a failure that is not a replay, propose again.

## Error body of `POST /v1/focus-day`

Source: `src/ospsd_team4_product/models.py`, `orchestrator.py`. The body
extends the HW1 shape: `error.code`, `error.message` and `error.details` keep
their HW1 meaning, and the product adds `error.step`, `error.retryable` and
`error.may_have_applied`. The top level reports how far the operation got:

| Field         | Meaning                                                                 |
| ------------- | ----------------------------------------------------------------------- |
| `status`      | `partial` if `created` is not empty, otherwise `failed`                 |
| `steps`       | All seven steps, each `ok`, `failed` or `skipped`; the failed one has `error` |
| `plan`        | The plan, or `null` if planning did not finish                          |
| `created`     | Issue ID to event ID, for every event known to exist                    |
| `doc`         | Always `null` on failure                                                |
| `connection_ids` | The connection row id of each provider the run used (`trello`, `google_calendar`, `dropbox`), or `null` if the failure came before any provider was built (the approval and replay checks, a connection to reconnect). A replay sends them back as `replay.connection_ids` |
| `issues_truncated` | `true` if `list_issues` returned 100 issues (older ones may be missing), `false` if fewer, `null` if `list_issues` did not run (F6) |
| `skipped_issues` | The issues left out because another user planned them recently (see below), `[]` if none, `null` if `list_issues` did not run |
| `failed_step` | The step that failed (same as `error.step`)                             |
| `error`       | The fields above                                                        |

Example (calendar outage on block 2 of 3, HTTP 502):

```json
{
  "status": "partial",
  "steps": [
    {"name": "validate", "status": "ok", "error": null},
    {"name": "check_doc", "status": "ok", "error": null},
    {"name": "list_issues", "status": "ok", "error": null},
    {"name": "plan", "status": "ok", "error": null},
    {"name": "create_events", "status": "failed", "error": {"...": "same as error"}},
    {"name": "write_standup_doc", "status": "skipped", "error": null},
    {"name": "save_plan", "status": "skipped", "error": null}
  ],
  "plan": {"blocks": ["..."], "unscheduled": []},
  "created": {"demo-1": "fake-event-1"},
  "doc": null,
  "issues_truncated": false,
  "skipped_issues": [],
  "failed_step": "create_events",
  "error": {
    "code": "provider_error",
    "message": "The calendar is currently unavailable",
    "details": null,
    "step": "create_events",
    "retryable": true,
    "may_have_applied": false
  }
}
```

Rules:

- Any failed step returns the HTTP status of its code. A plan that leaves
  some issues unscheduled (`no_free_slot`) is not an error: it is 200 with
  `status: ok`.
- To retry a confirmed run, send the same request with `"confirm": true`
  and `replay: {"plan": ..., "created": ..., "connection_ids": ...}` copied
  from the failure body (`connection_ids` is the body's top-level field; no
  `approved_plan` or `approval_id`: use the plan from the original run).
  A replay runs only with the connections of the run it resumes: if
  `replay.connection_ids` differs from the user's current connections (any
  provider disconnected, or disconnected and connected again, even to the
  same account), it is 412 `precondition_failed` on `validate`, `Your
  connections changed since this run; propose the day again`, and nothing is
  called. Propose and confirm the day again instead. On replay
  `check_doc`, `list_issues` and `plan` are `skipped`, existing events are
  kept, and only missing ones are created. If a replay title still contains
  links or HTML markup, the service returns 422 before changing any event
  or document. Review the existing events before proposing the day again.
  A replay whose plan has blocks
  must name at least one event in `created`: replay skips the approval
  check, so it only resumes a run that booked something. With
  `created: {}` nothing was booked, so propose and confirm again instead.
  A failed proposal booked nothing; send the proposal again instead.
- A run without `replay` whose doc already exists stops at `check_doc` with
  412 `precondition_failed`, before anything is booked
  ([`check_doc`](#check_doc-storage)). Sending the same request twice
  therefore never books a second set of events.
- If `error.may_have_applied` is true for `create_events`, an event may exist
  that is not in `created`. A replay cannot know about it, so check the
  calendar first and delete any such event, then replay. Replaying without
  checking books a duplicate if the event exists, and still answers `ok`
  ([evidence](evidence/calendar-lost-response.md)).
- Each failure is logged as one JSON line (`event: focus_day_failed`) with
  the step, code, flags, number of created events and `cause`, never the
  message or any provider text.

## `list_issues` (tracker)

Source: `src/ospsd_team4_product/adapters/tracker.py`.

| Tracker failure                  | Code           | retryable                      | may_have_applied |
| -------------------------------- | -------------- | ------------------------------ | ---------------- |
| `ServiceError` with any code     | the same code  | yes only for `provider_error`  | no               |
| any other exception              | provider_error | no                             | no               |

A failed read changes nothing, so `may_have_applied` is always false. An
unexpected exception is logged by type name only (no traceback or message) and reported as "The issue
tracker returned an unusable response".

Not an error: the tracker contract returns at most `MAX_LIST_LIMIT` (100)
issues, newest first. When it returns 100, older issues may be missing from
the plan (they appear in neither `blocks` nor `unscheduled`), and the
response, success or failure, has `issues_truncated: true` (F6). A list of
exactly 100 also sets it, since the contract cannot tell the two apart.

## `validate` (request input)

Source: `src/ospsd_team4_product/models.py`, `orchestrator.py`, `planner.py`,
`doc.py`.

All input is checked in the first step, `validate`, before any provider is
called, so a rejected request has no side effect. Every problem is reported
as the `validate` step failing with `invalid_input` (422), message "The
request is invalid", and one `ErrorDetail` per problem naming the field
(`busy[0].start` style). The other steps are `skipped`. Not retryable,
nothing applied.

Schema errors (the request body itself, `models.py`):

| Field                                        | Problem                                     |
| -------------------------------------------- | ------------------------------------------- |
| `body`                                       | missing or not a JSON object                |
| `day`                                        | missing                                     |
| `day`                                        | not `YYYY-MM-DD`, or not a real date        |
| `working_window.start`, `working_window.end` | not `HH:MM` (00:00 to 23:59)                |
| `default_minutes`                            | not a whole number from 1 to 1440           |
| any unknown field                            | extra fields are rejected; a body naming `assignee` (removed in #109: the user comes from the session) is a 422 with the detail on `assignee` |

Planner and path rules (`PlanInputError(field, message)`):

| Field                                        | Problem                                         |
| -------------------------------------------- | ----------------------------------------------- |
| `timezone`                                   | not an IANA time zone name                      |
| `working_window`                             | start is not before end                         |
| `busy[i].start`, `busy[i].end`               | not RFC 3339 with whole seconds and an offset   |
| `busy[i]`                                    | start is not before end                         |
| `approved_plan`                              | the plan cannot be rendered as a standup document |
| `replay.plan.blocks[i].start`, `.end`        | not RFC 3339 with whole seconds and an offset   |
| `replay.plan.blocks[i]`                     | start is not before end                         |
| `replay.plan.blocks[i].issue_id`             | the same issue appears in two blocks            |
| `replay.plan.blocks[i].title`                | contains links or HTML markup                   |
| `replay.created`                             | names an issue with no block in `replay.plan`   |
| `replay.created`                             | empty while `replay.plan` has blocks (nothing was booked: confirm again) |
| `replay.connection_ids`                      | missing, or names a provider other than `trello`, `google_calendar` or `dropbox` |

Approval rules (#90, [Propose and confirm](#propose-and-confirm)):

| Field           | Problem                                                              |
| --------------- | -------------------------------------------------------------------- |
| `confirm`       | not a JSON boolean (`"yes"` and `1` are rejected, not converted)     |
| `confirm`       | `replay` is sent without `confirm: true`                             |
| `approved_plan` | missing when `confirm` is true (and there is no `replay`)            |
| `approved_plan` | sent without `confirm: true`; the request would otherwise be a proposal that books nothing |
| `approved_plan` | sent together with `replay`; `replay.plan` is the approved plan      |
| `approved_plan.*` | not a plan (`blocks` and `unscheduled`, as in a response)          |
| `approval_id`   | missing when `confirm` is true (and there is no `replay`), after `approved_plan` is present (#116) |
| `approval_id`   | sent without `confirm: true`, or together with `replay`; not a UUID  |

There is no "another user's day" check: a request names no user, so it can
only read and write the signed-in user's own plan and doc (#109).

## `check_doc` (storage)

Source: `src/ospsd_team4_product/adapters/storage.py` (`check_doc_absent`).
Runs on every request without `replay`, proposals included, after
`validate` and before any other provider call (F5). A proposal for a day
that is already booked is therefore rejected here before anyone reviews a
plan that could not be booked. It calls `get_metadata` on the doc path:

| Result of `get_metadata`        | Outcome                                                  |
| ------------------------------- | -------------------------------------------------------- |
| `NotFoundError`                 | No doc: the run continues                                |
| returns file info               | precondition_failed (412), not retryable, nothing applied |
| `ReconnectRequired` (the provider rejected the user's token) | reconnect_required (409), not retryable, nothing applied; the connection is marked ([above](#reconnect_required)) |
| any other error                 | the storage mapping below, with `may_have_applied` always false (it is a read) |

The 412 message is "A standup doc already exists for this day;
replay the earlier response instead". The doc is in the signed-in user's own
storage, so another user's doc for the same day never causes it. To plan that day again from scratch,
remove the earlier events and the doc by hand first.

What the check does not catch:

- A run that failed before writing its doc (for example the calendar failed
  on block 2 of 3) leaves no doc, so sending
  it again without `replay` books its events a second time. Replay instead.
- Two confirms by one user that start at the same time: the user's write
  lock refuses the second with 409 `request_in_progress` before it gets here
  ([below](#request_in_progress)).

## `plan` (approval check)

Source: `src/ospsd_team4_product/orchestrator.py` (`_check_approved`). On a
confirm only, after the planner has recomputed the plan from the request,
the whole plan is compared with `approved_plan`: every block's `issue_id`,
`title`, `start` and `end`, every unscheduled issue, and their order. Any
difference fails the step before the first write:

| Case                                      | Code                  | HTTP | retryable | may_have_applied |
| ----------------------------------------- | --------------------- | ---- | --------- | ---------------- |
| recomputed plan differs from `approved_plan` | `precondition_failed` | 412  | no        | no               |

Message: `The plan changed since you reviewed it`. `status` is `failed`,
`created` is `{}`, and `plan` is the **recomputed** plan, which the caller
shows the owner. Its approval was used up, so the caller proposes again
(getting a new `approval_id`) and, if the owner approves, confirms that
proposal. Typical cause: an issue was added to or closed on the tracker
after the proposal. A caller that edits a block of `approved_plan` is
refused earlier, by the [approval check](#approvals) (412 on `validate`),
because the request is no longer the proposed one. The comparison is on the exact strings, so `approved_plan` must be
sent back as received: the same instant written differently (`Z` instead
of `-05:00`) is a difference. The log line's `cause` is `plan_changed`.
Replaying this body is rejected (`created` is empty), since that would book
a plan nobody approved.

Repeating the same confirm gives the same 412 until the request or the
tracker changes, so it is not retryable.

### Skipped issues (`skipped_issues`)

Also in `plan`: after `list_issues` and before the planner, every listed
issue that another user has a saved plan for on or after the request `day`
minus `CLAIM_WINDOW_DAYS` (default 7) is left out, and reported rather than
dropped silently. The caller's own plans never count. One entry per issue,
in the tracker's order, for the other user's newest plan:

```json
"skipped_issues": [
  {"issue_id": "demo-2", "title": "Review the partner integration",
   "owner": "bob", "day": "2026-11-17"}
]
```

`owner` is a display name, never a user ID. A skipped issue is in neither
`blocks` nor `unscheduled`. `[]` means nothing was skipped; `null` means
`list_issues` did not run (a validation or `check_doc` failure, or a replay,
which does not read the tracker). If the claim lookup cannot read the state
store, the step fails with 500 `internal_error`, retryable (the same as the
remaining-work read), and `skipped_issues` is `null`. If another user claims
an issue after the proposal, the confirm's recomputed plan differs and fails
with the 412 above. The 7-day window is an estimate; see
[DESIGN.md](DESIGN.md#a-recent-plan-is-a-claim).

## `create_events` (calendar)

Source: `src/ospsd_team4_product/adapters/calendar.py`. Mapping from
calendar-contract v0.1.0 `CalendarError`. The calendar is the calling user's own
Google Calendar (#113):

| CalendarError                           | Code                   | retryable | may_have_applied            |
| --------------------------------------- | ---------------------- | --------- | --------------------------- |
| `INVALID_INPUT`                         | invalid_input          | no        | no                          |
| `NOT_FOUND`                             | not_found              | no        | no                          |
| `ACCESS_DENIED`                         | access_denied          | no        | no                          |
| `PROVIDER_UNAVAILABLE`, retryable=True  | provider_error         | yes       | no                          |
| `PROVIDER_UNAVAILABLE`, retryable=False | reconnect_required (409) | no      | no                          |
| `PROVIDER_ERROR` on create              | provider_error         | as given  | yes, unless retryable=True  |
| `PROVIDER_ERROR` on get (replay)        | provider_error         | as given  | no                          |
| any other exception on create           | provider_error         | no        | yes                         |
| any other exception on get              | provider_error         | no        | no                          |
| `CreateEvent` fails validation          | internal_error         | no        | no                          |

Notes:

- `PROVIDER_UNAVAILABLE` with retryable=False is how Team 5 reports a revoked
  or invalid OAuth grant. It is the user's own grant, so the user connects
  Google Calendar again: 409 `reconnect_required` with
  `details: {"provider": "google_calendar", "reason": "revoked"}`, on the
  failing step (`create_events`, and `mark_blocks_done` for progress). The
  connector also marks the connection `reconnect_required` and drops its
  tokens. The same mapping applies to `get` on replay. With retryable=True it
  is an outage: a retryable `provider_error`, and the connection stays
  `active`.
- An uncertain create (`PROVIDER_ERROR`, retryable=False, or any unexpected
  exception) is never retried, by the adapter or the orchestrator. Its message
  tells the caller to check the calendar before retrying.
- On replay, `get` returning `NOT_FOUND` is not an error: the event is
  recreated.
- The planner only produces valid times, so a `CreateEvent` validation
  failure is a bug in this service.

## `write_standup_doc` (storage)

Source: `src/ospsd_team4_product/adapters/storage.py`. The shared contract
(cloud-storage-api 0.3.1) has no upsert, so the doc is written as:

1. `replace`. Success: done.
2. `ConflictError` (the file changed while replacing): `replace` once more.
3. `NotFoundError`: `create`.
4. `ConflictError` from that `create` (someone created it in between):
   `replace` once more.
5. `NotFoundError` from that `create`: `not_found`, like any other
   failure below. The doc is at `/standup-<YYYY-MM-DD>.md`, at the root of
   the user's own storage (the Dropbox App Folder), which always exists, so
   no operator creates a folder and there is no "folder missing" failure
   (`storage_doc_folder_missing` was removed in #114).

If the storage raises `ReconnectRequired` (the provider rejected the user's
token), the step fails with 409 `reconnect_required` instead, not
retryable, `may_have_applied: false`, and the connection is marked
([`reconnect_required`](#reconnect_required)). Events already booked are in
`created` (`partial`).

Anything else fails the step with this mapping. The same plan always gives
the same bytes, so repeating the whole write is safe.

| Storage error                   | Code                | retryable | may_have_applied |
| ------------------------------- | ------------------- | --------- | ---------------- |
| `InvalidRequestError`           | invalid_input       | no        | no               |
| `PermissionDeniedError`         | access_denied       | no        | no               |
| `NotFoundError`                 | not_found           | no        | no               |
| `ConflictError`                 | precondition_failed | no        | no               |
| `FileTooLargeError`             | invalid_input       | no        | no               |
| `InvalidOperationError`         | invalid_input       | no        | no               |
| `ProviderUnavailableError`      | provider_error      | yes       | yes              |
| `ProviderError`                 | provider_error      | yes       | yes              |
| other `StorageError` / anything | provider_error      | yes       | yes              |

Every provider failure whose outcome is unknown is retryable, even though
it may have applied: rewriting the doc gives the same bytes, so repeating
it is safe. This differs from the calendar, where an uncertain create is not
retryable because repeating it can book a duplicate event.

Unexpected exceptions are logged by class name only.

## `save_plan` (state store)

Source: `src/ospsd_team4_product/orchestrator.py`, `store.py`. The step runs
only after every other step succeeded, and saves the plan with each block's
event ID as the signed-in user's approved plan for the day. A failed earlier step
skips it, so a `partial` or `failed` run never saves anything.

The save is one database transaction that replaces the day's plan, so a
failure leaves nothing saved and repeating it is safe. Any `StoreError`
(the database is down, unreachable, or rejected the write) fails the step
with:

| Store error  | Code             | HTTP | retryable | may_have_applied |
| ------------ | ---------------- | ---- | --------- | ---------------- |
| `StoreError` | `internal_error` | 500  | yes       | no               |

Message: `Your calendar blocks and standup doc are done, but the plan could
not be saved. Retry with replay to save it.` By then every event exists and
the doc is written, so `status` is `partial` (or `failed` when the plan has
no blocks). A replay with the response's `plan` and `created` confirms the
events with `get`, creates none, rewrites the doc with the same bytes, and
saves the plan. The log line's `cause` is the database error's class name;
the database's own message, which can name hosts or users, is never
logged or returned.

## `GET /v1/issue-status`

Source: `src/ospsd_team4_product/issue_status.py`, `models.py`, `main.py`.
`ambiguous` and `no_approved_plan` are 200 answers, not errors. A failed step
returns the HTTP status of its code and this body; `error` has the same fields
as focus-day's:

```json
{
  "status": "failed",
  "failed_step": "find_issue",
  "error": {
    "code": "not_found",
    "message": "No issue matches",
    "details": null,
    "step": "find_issue",
    "retryable": false,
    "may_have_applied": false
  }
}
```

The endpoint writes nothing, so `may_have_applied` is always false and a
request can always be repeated. Each failure is logged as one JSON line
(`event: issue_status_failed`) with the step, code, HTTP status, flags and
`cause`, never the message, the query or any provider text. As for
`list_issues` (and `focus-day`), an unexpected tracker exception logs only its type name.

### `find_issue` (query and tracker)

| Failure                                       | Code            | HTTP            | retryable                     |
| --------------------------------------------- | --------------- | --------------- | ----------------------------- |
| invalid query parameters (below)              | `invalid_input` | 422             | no                            |
| no issue has this `issue_id` or matches `title` | `not_found`   | 404             | no                            |
| tracker `ServiceError` with any code          | the same code   | that code's     | yes only for `provider_error` |
| any other tracker exception                   | `provider_error` | 502            | no                            |

The last two rows are the [`list_issues` table](#list_issues-tracker), since
the step reads the same list. Its message for no match is "No issue matches". When the tracker list was
truncated at 100 issues, it is "No issue matches among the newest 100 issues;
older issues are not searched" (cause `no_match_truncated`).

Query parameters are checked before the tracker is called. The message is
"The request is invalid", with one `ErrorDetail` per problem:

| Field               | Problem                                                                 |
| ------------------- | ----------------------------------------------------------------------- |
| `issue_id`, `title` | neither or both are given (one detail for each), or the one given is blank |
| `day`               | not `YYYY-MM-DD`, or not a real date                                    |
| any unknown parameter | extra parameters are rejected                                         |

### `read_plan` (state store)

| Store error  | Code             | HTTP | retryable | may_have_applied |
| ------------ | ---------------- | ---- | --------- | ---------------- |
| `StoreError` | `internal_error` | 500  | yes       | no               |

Message: `The saved plans could not be read. Try again later.` The log line's
`cause` is the database error's class name, as for `save_plan`.

## `POST /v1/progress`

Source: `src/ospsd_team4_product/progress.py`, `models.py`, `main.py`.

Report Progress uses the same error codes and step-based error structure as
focus-day. A proposal validates the reports and returns the actions without
changing provider or state-store data. A confirmation recomputes the actions
and compares them with the approved actions before performing any writes.

### Progress steps

| Step | Responsibility |
|---|---|
| `validate` | Validate reports, retrieve the approved plan and check confirmation actions |
| `log_progress` | Save progress entries with `applied: false` |
| `mark_blocks_done` | Update completed calendar blocks without changing their times |
| `delete_issues` | Delete completed issues from the tracker |
| `record_remaining` | Store remaining percentages, clear completed issues and mark progress entries as applied |

### `validate`

| Failure | Code | HTTP |
|---|---|---|
| Empty reports | `invalid_input` | 422 |
| Duplicate issue ID | `invalid_input` | 422 |
| Remaining percentage outside 0–99 or not an integer | `invalid_input` | 422 |
| Issue not in the approved plan | `invalid_input` | 422 |
| Confirmation without actions, or without `approval_id` (#116) | `invalid_input` | 422 |
| `approval_id` sent without `confirm: true` | `invalid_input` | 422 |
| The approval is missing, belongs to someone else, was used, or was cancelled by a sign-out or a disconnect | `not_found` | 404 |
| The approval expired, the request or `actions` changed, or a connection was reconnected | `precondition_failed` | 412 |
| No approved plan for the signed-in user and day | `not_found` | 404 |
| Confirmed actions differ from recomputed actions | `precondition_failed` | 412 |
| A needed connection (Trello, Google Calendar) is missing, expired or revoked | `reconnect_required` ([above](#reconnect_required)) | 409 |

A progress proposal returns `approval_id` next to its `actions`, and a
confirm sends it back; the approval rules are the focus-day ones
([Approvals](#approvals)), checked in `validate` before any provider call. A
confirm uses its approval up, so retrying after a failed confirm means
proposing again; the log makes the repeat safe.

Validation failures listed above do not modify external providers or stored
progress. These failures are not retryable without correcting the request
or changing the relevant state.

### `mark_blocks_done` (calendar)

Calendar provider failures follow the existing calendar error mapping,
with the failed step reported as `mark_blocks_done`. The operation uses
`get` to retrieve the existing event and `replace` to update its title.

| Calendar failure | Code | retryable | may_have_applied |
|---|---|---|---|
| `NOT_FOUND` | Successful no-op | N/A | N/A |
| `INVALID_INPUT` | `invalid_input` | as given | no |
| `ACCESS_DENIED` | `access_denied` | as given | no |
| `PROVIDER_UNAVAILABLE`, retryable=True | `provider_error` | yes | no |
| `PROVIDER_UNAVAILABLE`, retryable=False | `reconnect_required` (409, `details.provider` `google_calendar`) | no | no |
| `PROVIDER_ERROR` on replace | `provider_error` | as given | yes, unless retryable=True |
| `PROVIDER_ERROR` on get | `provider_error` | as given | no |
| Unexpected exception on replace | `provider_error` | no | yes |
| Unexpected exception on get | `provider_error` | no | no |

A missing calendar event (`NOT_FOUND`) is treated as a successful no-op.
A calendar event already marked done does not need to be updated again.

A failed calendar update prevents subsequent tracker deletions.

### `delete_issues` (tracker)

| Tracker failure | Code | retryable | may_have_applied |
|---|---|---|---|
| `NOT_FOUND` | Successful no-op | N/A | N/A |
| `ServiceError` with `provider_error` | `provider_error` | yes | yes |
| Other `ServiceError` | Same code | no | no |
| Unexpected exception | `provider_error` | yes | yes |

An already deleted issue does not prevent the remaining actions from being
applied.

### State store failures

A `StoreError` during progress processing returns `internal_error` (500)
with the corresponding failed step and `retryable: true`.

| Step | Code | HTTP | retryable | may_have_applied |
|---|---|---|---|---|
| `validate` | `internal_error` | 500 | yes | no |
| `log_progress` | `internal_error` | 500 | yes | yes |
| `record_remaining` | `internal_error` | 500 | yes | yes |

Failures during state-changing steps report `may_have_applied: true`.
A failure while reading the approved plan reports `may_have_applied: false`.

### Error response

A failed progress request returns the HTTP status associated with its
error code and a step-based response containing:

| Field | Meaning |
|---|---|
| `status` | `partial` if a step after validation succeeded or a write may have applied, otherwise `failed` |
| `steps` | All five progress steps, each `ok`, `failed` or `skipped`; the failed step includes its error |
| `actions` | Recomputed actions, or `null` if they could not be determined |
| `failed_step` | The step that failed, matching `error.step` |
| `error` | The same error fields used by focus-day |

A proposal that succeeds returns HTTP 200 with `status: proposed`, `steps`,
`actions`, `approval_id` and `issue_titles` (issue ID to card title for every
issue in `actions`; display only, not sent back on confirm).
A confirmation that succeeds returns HTTP 200 with `status: ok`.

### Recovery and logging

A failed confirmation can leave progress entries with `applied: false`.
The caller can retry the same confirmation to resume the pending work.

Previously applied identical reports are skipped. Calendar updates and
tracker deletions tolerate already completed operations, preventing duplicate
completion prefixes or failures caused by missing resources.

The operation does not roll back successful external writes when a later
step fails. Recovery relies on repeating the same confirmation after
addressing the failure.

Each handled progress failure is logged as one JSON line
(`event: progress_failed`) containing the status, HTTP status, failed step,
error code, retryable flag and may-have-applied flag. Provider messages
and credentials are not included in this log entry.

## Startup errors

Configuration is checked once at startup (`config.py`, `factories.py`). A
problem raises `ConfigError`, logs `startup_config_invalid`, and the process
exits before serving requests. Messages name the variable, never its value.

| Message                                                           | Cause                                                        |
| ----------------------------------------------------------------- | ------------------------------------------------------------ |
| `<VAR> is not set`                                                | `TRELLO_CONNECTOR`, `GOOGLE_CALENDAR_CONNECTOR` or `DROPBOX_CONNECTOR` is unset or blank |
| `<VAR> must have the form module:attr`                            | malformed connector path                                     |
| `<VAR> names a module that cannot be imported`                    | the module is not installed or fails to import               |
| `<VAR> names an attribute that does not exist`                    | wrong attribute in the connector path                        |
| `<VAR> must name a callable`                                      | the attribute is not a factory                               |
| `<VAR> names a connector that could not be built`                | the connector's factory raised something other than a `ConfigError` |
| `Missing required configuration: GOOGLE_CALENDAR_CLIENT_ID` or `GOOGLE_CALENDAR_CLIENT_SECRET` | `GOOGLE_CALENDAR_CONNECTOR` names the real connector (`ospsd_team4_product.connectors.google_calendar:from_env`) and the variable is unset or blank. A `PUBLIC_BASE_URL` problem is reported as for sign-in |
| `Missing required configuration: DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET` or `PUBLIC_BASE_URL` | `DROPBOX_CONNECTOR` names a real Dropbox connector and the variable is unset or blank. Its factory's message is shown as it is |
| `<VAR> does not name a <provider> connector`                      | the factory returned something without the `Connector` operations, or a connector for another provider |
| `<VAR> is set, but providers are connected per user (POST /v1/connections/{provider}); remove it` | `TRELLO_TOKEN`, `TRELLO_LIST_ID`, `CALENDAR_TOKEN_FILE` or `DROPBOX_REFRESH_TOKEN` is set: no request may fall back to one developer's account. Checked again after the connectors load, because Team 3's Dropbox package loads a `.env` file when it is imported |
| `<VAR> is no longer used; set the *_CONNECTOR variables instead and remove it` | `TRACKER_PROVIDER`, `CALENDAR_PROVIDER` or `STORAGE_PROVIDER` is set |
| `Missing required configuration: TOKEN_ENCRYPTION_KEYS`           | unset or blank                                               |
| `TOKEN_ENCRYPTION_KEYS entries must have the form <version>:<base64 key>, with a positive whole-number version` | an entry has no version or a bad one |
| `TOKEN_ENCRYPTION_KEYS has duplicate key versions`                | two entries share a version                                  |
| `TOKEN_ENCRYPTION_KEYS has a key that is not valid base64`        | a key does not decode                                        |
| `TOKEN_ENCRYPTION_KEYS keys must be 32 bytes`                     | a key is not 32 bytes (AES-256)                              |
| `DEFAULT_WORKING_WINDOW must have the form HH:MM-HH:MM with start before end` | bad default window                               |
| `DEFAULT_MINUTES must be a whole number from 1 to 1440`           | bad default block length                                     |
| `CLAIM_WINDOW_DAYS must be a whole number from 1 to 365`          | bad claim window                                             |
| `DEFAULT_TIMEZONE must be an IANA time zone name`                 | bad default zone                                             |
| `Missing required configuration: STATE_DB_URL`                    | `STATE_DB_URL` is unset or empty                             |
| `STATE_DB_URL must be a postgresql:// URL (or memory:// for the in-memory store)` | the value is not a `postgresql://` or `postgres://` URL with a host, nor exactly `memory://` |
| `Cannot connect to state database; check STATE_DB_URL`            | the database could not be reached within 5 seconds, rejected the credentials, or the tables could not be created |
| `Missing required configuration: <VAR>`                           | `PUBLIC_BASE_URL`, `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET` or `CLERK_SECRET_KEY` is unset or blank |
| `PUBLIC_BASE_URL must be an https:// URL (http:// only on localhost or 127.0.0.1)` | not an `https://` URL (or `http://` on a local host), or it has a query or fragment |
| `CLERK_ISSUER must be an https:// URL`                            | not an `https://` URL, or it has a query or fragment         |

No provider is built at startup: each request builds the caller's own from
their connection, so a user's missing or revoked connection fails only that
user's requests ([`reconnect_required`](#reconnect_required)). The service
does connect to the state database (and creates any
missing tables) before serving, so a wrong or unreachable `STATE_DB_URL`
stops startup. If the database goes down later, operations fail at their
first step (reading the caller's connections) or at the steps that access
the state store, sign-in fails ([Sign-in errors](#sign-in-errors)), and the
pool reconnects once it is back.

## Other HTTP errors

These are outside the operation, so they use the plain HW1 shape
(`{"error": {"code", "message"}}`) with no step:

| Case                         | Status | Code             | Message                 |
| ---------------------------- | ------ | ---------------- | ----------------------- |
| unknown path                 | 404    | `not_found`      | Resource not found      |
| wrong method                 | 405    | `invalid_input`  | Request not supported   |
| a bug (unexpected exception) | 500    | `internal_error` | Internal server error   |

A bug is logged with its traceback (`event: unexpected_error`). Provider
exceptions never reach this handler: the adapters translate all of them.

# Focus Day API

The HTTP contract of the product service: what each operation accepts, what
its response means, and how to call it. The main operation is
`POST /v1/focus-day`; the others are listed under [All
endpoints](#all-endpoints). Every error code is in [ERRORS.md](ERRORS.md),
and why the API is shaped this way is in [DESIGN.md](DESIGN.md).

- Deployed: `https://ospsd-team4-product.onrender.com` (free plan: the first
  request after a quiet period can take about a minute; wait until
  `GET /readyz` prints `"status":"ready"`).
- Local: `http://localhost:8000`, started as in the
  [README](../README.md#running-locally).

## Plan a focus day: `POST /v1/focus-day`

**The caller's goal:** "turn my open issues into a booked work day." One
request runs a fixed workflow across the three verticals:

| Step | Vertical (implementation) | What it contributes |
| --- | --- | --- |
| `validate` | none | Rejects bad input before any provider is called |
| `check_doc` | Cloud storage (Team 3's Dropbox) | Stops if this day was already booked (its standup doc exists) |
| `list_issues` | Issue tracker (our Trello) | The open issues to plan, from the caller's chosen Trello list |
| `plan` | none (pure function) | One focus block per issue, in the free time around `busy` |
| `create_events` | Calendar (Team 5's Google Calendar) | One `Focus: <issue title>` event per block |
| `write_standup_doc` | Cloud storage (Team 3's Dropbox) | `standup-<day>.md`, listing the booked blocks |
| `save_plan` | State store (Postgres) | Saves the booked plan, so progress and issue status can use it |

It is called twice for each day: once to **propose** (the first four steps
only; nothing is written anywhere) and once to **confirm** that exact plan
(all seven steps). A request without `"confirm": true` never writes
anything.

### Before calling it

- **A session.** Every `/v1/*` request needs `Authorization: Bearer
  <access token>`; without one it is 401 `unauthenticated`. Sign in with the
  terminal app (`focus-day --store-token-in-file`,
  [GETTING_STARTED.md](GETTING_STARTED.md#4-sign-in)), then read the token
  it saved (access tokens last one hour; the app refreshes them):

  ```sh
  API=https://ospsd-team4-product.onrender.com
  TOKEN=$(jq -r --arg api "$API" '.[$api].access_token' ~/.config/focus-day/credentials.json)
  ```

- **Connected accounts.** Trello, Google Calendar and Dropbox, each the
  caller's own (`POST /v1/connections/{provider}`, or the app's
  Connections screen), and a Trello list chosen
  (`PUT /v1/connections/trello/settings`). A missing connection is 409
  `reconnect_required`, and no list is 412 `precondition_failed` on
  `list_id`, both before any provider call.

### Request body

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `day` | `YYYY-MM-DD` | yes | The day to plan; must be a real date |
| `timezone` | IANA name | no, default `America/New_York` (`DEFAULT_TIMEZONE`) | Zone of `working_window` and the doc's times |
| `working_window` | `{"start": "HH:MM", "end": "HH:MM"}` | no, default `09:00`-`17:00` | Hours blocks may use; start before end |
| `busy` | list of `{"start", "end"}` | no, default `[]` | Times already taken. RFC 3339 with whole seconds and an offset, start before end. The calendar contract cannot list events, so the service trusts this list and never reads the calendar |
| `default_minutes` | integer 1 to 1440 | no, default `90` | Length of each block. An issue with reported remaining work gets that share of it, rounded up |
| `confirm` | JSON boolean | no, default `false` | `false` proposes; `true` books |
| `approved_plan` | the proposal's `plan` | with `confirm: true` | Sent back unchanged. If the recomputed plan differs, nothing is booked (412) |
| `approval_id` | UUID | with `confirm: true` | The proposal's `approval_id`. Single use, 30 minutes, this session and these connections only |
| `replay` | `{"plan", "created", "connection_ids"}` | no | Resume a confirmed run that failed part way ([Retrying](#retrying-a-run-that-failed-part-way)). Replaces `approved_plan` and `approval_id` |

Any other field is rejected with 422, including `assignee`: the user is
always the signed-in one, never a name in the request.

### Sample request

Propose, then confirm what was proposed:

```sh
BODY='{"day": "2026-11-18",
       "busy": [{"start": "2026-11-18T12:00:00-05:00", "end": "2026-11-18T13:00:00-05:00"}]}'

# 1. Propose: books nothing.
curl -s -X POST $API/v1/focus-day -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d "$BODY" | tee proposal.json

# 2. Confirm: the same body plus confirm, the proposal's plan and approval_id.
jq -c --argjson body "$BODY" \
  '$body + {confirm: true, approval_id: .approval_id, approved_plan: .plan}' proposal.json \
  | curl -s -X POST $API/v1/focus-day -H "Authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d @- | tee booked.json
```

(`jq` only copies the plan into the second body; pasting it by hand works
too.) The bodies below are real responses to these two requests, from the
service running with the fake providers (three issues on the list, `demo-1`
to `demo-3`). With real providers the IDs are Trello card IDs, Google event
IDs and a Dropbox file ID.

**1. Proposal, 200**

```json
{
  "status": "proposed",
  "steps": [
    {"name": "validate", "status": "ok", "error": null},
    {"name": "check_doc", "status": "ok", "error": null},
    {"name": "list_issues", "status": "ok", "error": null},
    {"name": "plan", "status": "ok", "error": null},
    {"name": "create_events", "status": "skipped", "error": null},
    {"name": "write_standup_doc", "status": "skipped", "error": null},
    {"name": "save_plan", "status": "skipped", "error": null}
  ],
  "plan": {
    "blocks": [
      {"issue_id": "demo-1", "title": "Draft the design doc",
       "start": "2026-11-18T09:00:00-05:00", "end": "2026-11-18T10:30:00-05:00"},
      {"issue_id": "demo-2", "title": "Review the partner integration",
       "start": "2026-11-18T10:30:00-05:00", "end": "2026-11-18T12:00:00-05:00"},
      {"issue_id": "demo-3", "title": "Write the standup summary",
       "start": "2026-11-18T13:00:00-05:00", "end": "2026-11-18T14:30:00-05:00"}
    ],
    "unscheduled": []
  },
  "doc_preview": "# Standup: tyler, 2026-11-18\n\nTimes are in America/New_York.\n\n## Focus blocks\n\n- 09:00-10:30 `demo-1` Draft the design doc\n- 10:30-12:00 `demo-2` Review the partner integration\n- 13:00-14:30 `demo-3` Write the standup summary\n\n## Unscheduled\n\nNone.\n",
  "calendar_titles": {
    "demo-1": "Focus: Draft the design doc",
    "demo-2": "Focus: Review the partner integration",
    "demo-3": "Focus: Write the standup summary"
  },
  "approval_id": "532a2652-1379-4f41-8633-e5b85597ee3e",
  "issues_truncated": false,
  "skipped_issues": []
}
```

**2. Confirm, 200**

```json
{
  "status": "ok",
  "steps": [
    {"name": "validate", "status": "ok", "error": null},
    {"name": "check_doc", "status": "ok", "error": null},
    {"name": "list_issues", "status": "ok", "error": null},
    {"name": "plan", "status": "ok", "error": null},
    {"name": "create_events", "status": "ok", "error": null},
    {"name": "write_standup_doc", "status": "ok", "error": null},
    {"name": "save_plan", "status": "ok", "error": null}
  ],
  "plan": {"blocks": ["... the same three blocks ..."], "unscheduled": []},
  "created": {
    "demo-1": "fake-event-1",
    "demo-2": "fake-event-2",
    "demo-3": "fake-event-3"
  },
  "doc": {"path": "/standup-2026-11-18.md", "id": "fake-file-1"},
  "issues_truncated": false,
  "skipped_issues": [],
  "connection_ids": {
    "trello": "7a87150e-dcff-4b37-b8f3-43c65930e181",
    "google_calendar": "8a4825b0-47b7-4a22-925f-4efcf2bd1e4d",
    "dropbox": "fb1ae4ac-29cd-426c-a883-8fdda3513d67"
  },
  "failed_step": null
}
```

### What the response means

| Field | Proposal (`proposed`) | Confirm (`ok`) |
| --- | --- | --- |
| `status` | `proposed`: nothing was written | `ok`: every step finished. Issues that did not fit are not a failure |
| `steps` | All seven, in order; the last three `skipped` | All seven `ok` |
| `plan.blocks` | The blocks to approve: issue ID, title, start and end | The blocks that were booked |
| `plan.unscheduled` | Issues that did not fit: `{"issue_id", "reason": "no_free_slot"}` | Same |
| `doc_preview`, `calendar_titles` | The doc and the event titles that a confirm would write | Not present |
| `approval_id` | Send it back to confirm | Not present |
| `created` | Not present | Tracker issue ID → calendar event ID, one per block: the events this run booked |
| `doc` | Not present | `path` and the storage provider's own `id` of the standup doc |
| `connection_ids` | Not present | The connections used; needed to replay |
| `issues_truncated` | `true` if the tracker returned its maximum of 100 issues, so older ones may be missing | Same |
| `skipped_issues` | Issues left out because a teammate planned them in the last 7 days: `{issue_id, title, owner, day}` | Same |
| `failed_step` | `null` | `null` (it is set only on an error body) |

### Checking the result in each provider

After the confirm, `booked.json` names every record the run touched:

| Vertical | Where to look | What to expect |
| --- | --- | --- |
| Issue tracker | The Trello list chosen in the connection settings | Read only, never changed. Each `plan.blocks[].issue_id` is the ID of a card on that list, with the same title |
| Calendar | The connected Google account's primary calendar, on `day` | One event per block, titled `Focus: <title>`, at the block's times, none during `busy`. Each event's ID is its value in `created` |
| Cloud storage | The connected Dropbox, `Apps/<app name>/` (the service's app folder) | `standup-<day>.md` (`doc.path`), whose contents equal the proposal's `doc_preview` |

The saved plan can be checked through the API:
`GET /v1/issue-status?issue_id=<id>&day=<day>` answers `scheduled` with that
block. [evidence/focus-day-live.md](evidence/focus-day-live.md) has the
same check done against the real providers, with screenshots.

### Errors

Every error has the HW1 error body (`error.code`, `message`, `details`) plus
where the workflow stopped: `failed_step` and `error.step`, `steps` with each
step `ok`, `failed` or `skipped`, `created` (the events that exist),
`status` (`partial` if any event was booked, otherwise `failed`), and the
flags `error.retryable` and `error.may_have_applied`. Every case, with its
HTTP status, is in [ERRORS.md](ERRORS.md#error-body-of-post-v1focus-day).

**Invalid input is rejected before any write.** The whole body is checked
in `validate`, before any provider is called. For example, a busy interval
that ends before it starts:

```sh
curl -s -X POST $API/v1/focus-day -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"day": "2026-11-19",
       "busy": [{"start": "2026-11-19T13:00:00-05:00", "end": "2026-11-19T12:00:00-05:00"}]}'
```

**422** (real response, `connection_ids` shortened):

```json
{
  "status": "failed",
  "steps": [
    {"name": "validate", "status": "failed", "error": {"...": "same as error"}},
    {"name": "check_doc", "status": "skipped", "error": null},
    {"name": "list_issues", "status": "skipped", "error": null},
    {"name": "plan", "status": "skipped", "error": null},
    {"name": "create_events", "status": "skipped", "error": null},
    {"name": "write_standup_doc", "status": "skipped", "error": null},
    {"name": "save_plan", "status": "skipped", "error": null}
  ],
  "plan": null,
  "created": {},
  "doc": null,
  "issues_truncated": null,
  "skipped_issues": null,
  "connection_ids": {"trello": "...", "google_calendar": "...", "dropbox": "..."},
  "failed_step": "validate",
  "error": {
    "code": "invalid_input",
    "message": "The request is invalid",
    "details": [{"field": "busy[0]", "message": "start must be before end"}],
    "step": "validate",
    "retryable": false,
    "may_have_applied": false
  }
}
```

Every step after `validate` is `skipped` and `created` is empty: nothing
was read or written. The rules `validate` enforces are listed in
[ERRORS.md, `validate`](ERRORS.md#validate-request-input).

Other errors a caller should expect:

| Situation | Response |
| --- | --- |
| No or expired token | 401 `unauthenticated` |
| A provider not connected, or its grant revoked | 409 `reconnect_required`, `details.provider` names it; nothing called |
| The day already has a standup doc (booked before) | 412 `precondition_failed` on `check_doc`; nothing booked |
| The plan changed between propose and confirm (an issue added or closed) | 412 `precondition_failed` on `plan`; nothing booked; the body's `plan` is the new plan to review |
| An `approval_id` that is used, expired, another user's or cancelled | 404 `not_found` or 412 on `validate`; propose again |
| A provider fails part way | That provider's code (usually 502 `provider_error`) on its step, `partial` if events exist: see the next section |

### Retrying a run that failed part way

If a confirm fails after booking some events (for example the calendar
fails on block 2 of 3, or Dropbox fails after every event exists), the body
says which step failed and lists in `created` every event that exists. To
finish the run, send the same body with `"confirm": true` and `replay`
copied from that response, without `approved_plan` or `approval_id`:

```sh
jq -c --argjson body "$BODY" \
  '$body + {confirm: true, replay: {plan: .plan, created: .created, connection_ids: .connection_ids}}' failed.json \
  | curl -s -X POST $API/v1/focus-day -H "Authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d @-
```

A replay skips `check_doc`, `list_issues` and `plan`, keeps every event in
`created` that still exists, creates only the missing ones, then writes the
doc and saves the plan. It is refused (412) if a provider was disconnected
or reconnected since the run. If `error.may_have_applied` is `true`, an
event may exist that is not in `created`: check the calendar before
replaying. Sending the same request again *without* `replay` after the doc
was written is caught by `check_doc` (412) and books nothing. How the
service recognises finished work is in [DESIGN.md, Recovery and
retry](DESIGN.md#recovery-and-retry); the controlled failure run is
[evidence/calendar-failure.md](evidence/calendar-failure.md).

## Report progress: `POST /v1/progress`

After confirming a focus-day plan, the caller reports progress on the
issues scheduled for that day. Like focus-day, it is a proposal followed by
a confirm.

```sh
PROGRESS='{"day": "2026-11-18",
           "reports": [
             {"issue_id": "demo-1", "remaining_percent": 0},
             {"issue_id": "demo-3", "remaining_percent": 25}
           ]}'

# 1. Propose: returns the actions without modifying any state.
curl -s -X POST $API/v1/progress -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d "$PROGRESS" | tee progress-proposal.json

# 2. Confirm: the same reports, the approved actions and the approval_id.
jq -c --argjson body "$PROGRESS" \
  '$body + {confirm: true, approval_id: .approval_id, actions: .actions}' progress-proposal.json \
  | curl -s -X POST $API/v1/progress -H "Authorization: Bearer $TOKEN" \
      -H 'content-type: application/json' -d @-
```

- `remaining_percent: 0` marks an issue completed: its calendar block is
  renamed `Done: <issue title>` without changing its times, and the issue
  is deleted from the tracker.
- 1 to 99 records unfinished work. Later focus-day plans size that issue's
  block from it: 25 percent of 90 minutes is a 23-minute block, rounded
  up.
- Issues left out of the report are unchanged. Reported issues must be in
  the caller's saved plan for that day.
- Besides `actions`, a proposal carries `issue_titles` (issue ID to card
  title for every issue in `actions`) so a client can show names. It is
  display only: do not send it back on confirm.
- A confirm needs the returned actions unchanged; modified, reordered or
  removed actions are 412 `precondition_failed`.
- A successful confirm returns `status: ok` with five steps: `validate`,
  `log_progress`, `mark_blocks_done`, `delete_issues`,
  `record_remaining`. If a provider fails, the body names the failed step;
  the same confirmed request can be retried without duplicating applied
  entries.

Workflow and recovery: [DESIGN.md, Report
progress](DESIGN.md#report-progress). Errors:
[ERRORS.md](ERRORS.md#post-v1progress).

## Ask about an issue: `GET /v1/issue-status`

Read-only. Exactly one of `issue_id` and `title` (a case-insensitive
substring), and an optional `day`:

```sh
curl -s "$API/v1/issue-status?title=design&day=2026-11-18" -H "Authorization: Bearer $TOKEN"
```

The answer says whether the issue is scheduled on `day`, how much is left,
whether its block passed with no report, and the plan owner's display name
(`owner_is_you` says whether that is the caller). Without `day`, the block
and `day` are those of the newest plan, whether that day is today, earlier
or later. An issue that is not on the caller's own Trello list is a 404, as if it did
not exist. See [DESIGN.md, Issue status](DESIGN.md#issue-status) and
[ERRORS.md](ERRORS.md#get-v1issue-status).

## All endpoints

| Method and path | Purpose |
| --- | --- |
| `GET /healthz` | Liveness: the process is serving |
| `GET /readyz` | Readiness: configuration loaded; reports the deployed commit |
| `POST /v1/focus-day` | Propose a plan, then confirm it to book it ([above](#plan-a-focus-day-post-v1focus-day)) |
| `POST /v1/progress` | Propose and confirm progress reports ([above](#report-progress-post-v1progress)) |
| `GET /v1/issue-status` | Whether an issue is scheduled, how much is left, and whether its block passed with no report ([above](#ask-about-an-issue-get-v1issue-status)) |
| `GET /auth/start` | Browser: begins "Continue with Google" through Clerk. Query: `redirect_uri=http://127.0.0.1:<port>/callback`, `state`, `code_challenge`, `code_challenge_method=S256` (the terminal's PKCE). Redirects to Clerk |
| `GET /auth/callback` | Browser: Clerk's redirect back. Redirects to the terminal's `redirect_uri` with a one-time `code` (60 seconds) and its `state` |
| `POST /auth/token` | `{code, code_verifier, redirect_uri}` → `{access_token, access_expires_in, refresh_token, refresh_expires_in, user: {id, display_name}}`. Access tokens (`fd_at_…`) last 1 hour |
| `POST /auth/refresh` | `{refresh_token}` → new tokens, same shape. The refresh token (`fd_rt_…`) rotates on every use; reusing an old one revokes the session. Sessions end after 30 days without a refresh, 90 days at most |
| `POST /auth/logout`, `POST /auth/logout-all` | `Authorization: Bearer <access token>`. Revoke this session, or every session of the user. 204. Signing out this session is idempotent (for 7 days after the session ends; a sign-in then deletes ended sessions); signing out everywhere needs a valid (unexpired, unrevoked) session, so a revoked token cannot sign the user out elsewhere |
| `GET /v1/me` | `Authorization: Bearer <access token>` → `{id, display_name, created_at, connections}`. `connections` has the same entries as `GET /v1/connections` |
| `PATCH /v1/me` | `{display_name}`: 1 to 40 characters after trimming, no control characters → the account, as for `GET`. Needs a sign-in in the last 15 minutes, otherwise 403 `reauthentication_required` (refreshing does not count) |
| `DELETE /v1/me` | `{"confirm": true}` → 204. Deletes the account and everything stored for it, and the Clerk user. Needs a sign-in in the last 15 minutes ([DESIGN.md, Account lifecycle and data removal](DESIGN.md#account-lifecycle-and-data-removal)) |
| `POST /v1/connections/{provider}` | Signed in. Start connecting `trello`, `google_calendar` or `dropbox` → `{authorize_url, expires_at}` (10 minutes). Unknown provider: 404 |
| `GET /v1/connections/{provider}/callback` | Browser: the provider's redirect back (`code`, `state`). Stores the connection under the user who started it and shows "Connected as <account>"; any problem shows a 400 page and stores nothing ([ERRORS.md](ERRORS.md#connection-errors)) |
| `GET /v1/connections` | Signed in. For each provider: `{provider, status: connected \| reconnect_required \| not_connected, account_label, scopes, connected_at, settings}`. Never tokens |
| `GET /v1/connections/trello/lists` | Signed in, Trello connected. The caller's open boards and lists, read with their own token: `[{board_id, board_name, lists: [{list_id, list_name}]}]`. 409 `reconnect_required` if Trello is not connected or rejects the token; retryable 502 `provider_error` on a 429 or 5xx |
| `PUT /v1/connections/trello/settings` | Signed in, Trello connected. `{"list_id"}` (nothing else: 422) chooses the list to plan from; only a list in the caller's own `/lists` is accepted (404 otherwise). Returns the connection (`settings.list_id`). Until a list is chosen, focus-day, issue-status and progress answer 412 `precondition_failed` with a detail on `list_id` |
| `DELETE /v1/connections/{provider}` | Signed in. Disconnect: deletes the connection (and, for `trello` or `google_calendar`, the user's saved plans), then revokes it at the provider → 200 `{revoked_at_provider}` (plus `revoke_url` if revoking failed); 204 if there was no connection |

Sign-in errors and the 401 `unauthenticated` response are in
[ERRORS.md](ERRORS.md#sign-in-errors), the account errors in
[ERRORS.md](ERRORS.md#account-errors). `/v1/focus-day`, `/v1/progress`,
`/v1/issue-status` and the connection endpoints (except the browser
callback) require a session.

```sh
curl -s -X PATCH $API/v1/me -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"display_name": "Tyler A."}'
curl -s -X DELETE $API/v1/me -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"confirm": true}'
```

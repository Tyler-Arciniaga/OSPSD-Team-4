# Focus Day Product Service: Technical Design

#### Team 4

#### Tyler, Chan, Turki, Vanchi, Joseph

#### Reviewers: Team 3 (ashik-ece), and within Team 4 (TurkiAlmejhed), on [PR #72](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/72) ([Design review](#design-review))

#### Status: Implemented (HW3 Milestone 1); every review comment resolved ([Design review](#design-review))

#### Last Update Date: 12/09/2026

#### Relevant Links

- The API contract, with a sample request and response: [API.md](API.md)
- Errors, in full: [ERRORS.md](ERRORS.md)
- Deployment and the human-only setup: [DEPLOYMENT.md](DEPLOYMENT.md)
- Evidence, with what each file shows: [README, Evidence](../README.md#evidence)
  - [Partner package installs](evidence/partner-installs.md)
  - [Live focus-day run with all three real providers](evidence/focus-day-live.md)
  - [Provider switch: Team 1's storage package](evidence/storage-swap.md)
  - [Controlled calendar failure](evidence/calendar-failure.md)
- Contracts consumed:
  - [`issue-tracker-contract-v1.1.0`](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/tree/issue-tracker-contract-v1.1.0/contract) (ours)
  - [`calendar-contract` `v0.1.0`](https://github.com/Airbus-A330/OSPSD-Calendar/tree/v0.1.0)
  - [`cloud-storage-api` `0.3.1`](https://github.com/Dayana20/ospsd26-cloud-storage/tree/0.3.1/src/cloud_storage_api)

---

## Overview

`ospsd-team4-product` is a separate service, in the same repository as our
HW2 issue service, with three operations. `GET /v1/issue-status` answers a
question about one issue ([Issue status](#issue-status)).
`POST /v1/progress` records completed and unfinished work against an
approved plan ([Report progress](#report-progress)).
`POST /v1/focus-day` is called twice for each day
([Propose, then confirm](#propose-then-confirm), #90): first to **propose**
a plan, which books nothing, and then, once the owner has approved that
plan, to **confirm** it. Every operation needs a session: the acting user
is the signed-in user, never a name in the request (#109). Given a day and
the times that user is busy, it:

1. checks that no standup doc exists yet for that user and day, so the
   same request sent twice does not book the day twice,
2. reads the issues in our tracker (our Trello implementation),
3. plans one focus block per issue in the available free time. A proposal
   stops here and returns the plan and its `approval_id` with `status:
   proposed`. A confirm first uses up that approval (it must be the
   caller's own, from this session, unexpired and for the same connections,
   #116), then checks that the plan still equals the `approved_plan` it was
   sent, and books nothing if it does not,
4. books each block in a calendar (i.e. Team 5's Google Calendar implementation),
5. writes a standup doc listing the plan to cloud storage (i.e. Team 3's Dropbox
   implementation),
6. saves the booked plan as the user's approved plan for the day, in a
   Postgres state store shared by every service instance
   ([State store](#state-store)),
7. returns the status of every step.

Currently, the steps are fixed and there is no LLM. Each implementation is reached only
through its shared contract package, built per request from the calling
user's own connection, with a connector chosen by configuration
(`TRELLO_CONNECTOR`, `GOOGLE_CALENDAR_CONNECTOR`, `DROPBOX_CONNECTOR`, each a
`module:attr` import path; [Provider connections](#provider-connections)).
Fake connectors are selected through the same variables for tests and the
disposable environment. The state database is
chosen by `STATE_DB_URL`.

**The service cannot see the real calendar.** The calendar contract has
create, get, replace and delete, but no way to list or search events. The
service never reads anyone's schedule: it trusts the `busy` intervals the
caller sends, and conflict avoidance is only as good as that list.

## 4.1 Architecture and one request trace

### Components

| Component | Responsibility |
| --- | --- |
| HTTP layer | Startup (lifespan), request schema, `/healthz` and `/readyz`, JSON responses, the HW1-shaped handlers for `404`, `405` and `500`, one log line per failed request |
| Orchestrator | Validates all input first, runs the steps in order, handles replay, builds the response from what happened |
| Progress | `progress.py`: validates progress reports, proposes actions, applies confirmed calendar and tracker changes, and records remaining work |
| Planner | Pure function: inputs are issues, day, window, and busy intervals ; outputs are event blocks and unscheduled issues |
| Standup doc | Pure: the doc path from validated input and the doc bytes from the plan |
| Adapters | The only code that knows contract exceptions. Turns each provider failure into a HW1 compatible `StepError` naming its step |
| Configuration | Reads the environment once, resolves the `module:attr` paths, applies any defaults |
| Connectors | `connectors/`: one per provider, chosen by `*_CONNECTOR`. The only code that imports an implementation package or SDK, runs that provider's OAuth flow, and builds its contract provider from one user's tokens ([Provider connections](#provider-connections)) |
| Connection service | `connections/`: per request, reads the caller's connection rows, decrypts and refreshes their tokens, and asks each connector to build that user's provider |
| Factories | `factories.py`: at startup, connects the state store, the sign-in store and the connection repository to `STATE_DB_URL`. Builds no provider |
| State store | `store.py`: approved plans, remaining work and the completion log in a Postgres database shared by every instance. The only code that knows the database ([State store](#state-store)) |
| Fakes | In-memory tracker, calendar, storage and state store with failure injection, for tests and the disposable service |
| Agent service | `ospsd_team4_agent`, a separate FastAPI app (`POST /v1/agent/messages`, `POST /v1/agent/approvals/{approval_id}/confirm`). Asks Gemini to pick one of three fixed tools, validates its arguments and calls the product routes above with the user's forwarded bearer token. Holds the Gemini key and no product credential; its conversation and controls live in the product's Postgres store ([Agent request trace](#agent-request-trace-plan-the-day)) |

### Diagram

**Components, configuration and credentials.** Letters mark where each
configuration value or credential goes.

```
 CONFIGURATION: environment variables, read once at startup by config.py. In production they
 come from the Render environment group ospsd-team4-product-secrets, locally from the shell.
 Never in the repository or the image.
   [A] TRELLO_CONNECTOR, GOOGLE_CALENDAR_CONNECTOR, DROPBOX_CONNECTOR   which implementation
   [B] TRELLO_CLIENT_ID/_SECRET, GOOGLE_CALENDAR_CLIENT_ID/_SECRET,     the service's own OAuth
       DROPBOX_APP_KEY/_SECRET                                          clients (not a user's)
   [C] TOKEN_ENCRYPTION_KEYS   [D] STATE_DB_URL   [E] CLERK_ISSUER, CLERK_CLIENT_ID/_SECRET, ...

 Caller: focus-day TUI, or curl           Agent service (ospsd_team4_agent): the TUI's Agent tab
   |                                         posts the question here; Gemini picks a tool, and the
   |                                         agent calls the routes below with the same bearer token
   |  Authorization: Bearer <access token>, issued by POST /auth/token after
   |  "Continue with Google" through Clerk [E]
   v
 +--------------------------------- Product API (FastAPI) ----------------------------------+
 |  main.py         schema validation, current_user (session row in Postgres), HW1 errors  |
 |  orchestrator.py / progress.py / issue_status.py    our fixed workflow steps             |
 |  planner.py, doc.py                                  pure: no I/O                        |
 |  connections/    providers_for(user): the user's connection rows -> tokens decrypted     |
 |                  with [C], refreshed with the OAuth client [B] -> connector.build(tokens)|
 |  connectors/     one per provider, chosen by [A]; the only code that imports an          |
 |                  implementation package or SDK                                           |
 |  adapters/       tracker.py, calendar.py, storage.py: call the contract, map its errors  |
 +-------+------------------------------+--------------------------------+-----------------+
         |                              |                                |
   SHARED CONTRACTS (tagged HW2 packages, pinned in pyproject.toml)      |
         | IssueProvider                | CalendarService                | DocumentStorage
         | issue-tracker-contract       | calendar-contract v0.1.0       | cloud-storage-api 0.3.1
         | v1.1.0 (ours)                | (Airbus-A330/OSPSD-Calendar)   | (Dayana20/ospsd26-cloud-storage)
         v                              v                                v
   IMPLEMENTATIONS (selected by [A])
   team_4_issue_tracker_trello    team5_calendar                  dropbox_client_impl (Team 3)
   (ours)                         (Team 5)                        or team1_dropbox (Team 1)
         |                              |                                |
         v                              v                                v
   Trello: the user's chosen      Google Calendar: the user's     Dropbox: the user's App Folder
   list                           primary calendar                (Apps/<app name>/)

 STATE STORE: Postgres at [D] (store.py; every instance shares it)
   users, sessions            sign-in
   provider_connections       each user's tokens, AES-GCM ciphertext under [C]
   pending_approvals          proposals awaiting confirm
   approved_plans, plan_blocks, remaining_work, progress_log    product state
```

**Test credentials.** No user credential is configured on the server.
Each tester signs in with their own Google account and connects their own
Trello, Google Calendar and Dropbox test accounts on each provider's consent
screen. The provider sends the grant to
`/v1/connections/{provider}/callback`, which stores the tokens encrypted
under [C] against that user. Every request then builds that user's
providers from their own tokens, with no fallback to another account.
Startup refuses the old shared credentials (`TRELLO_TOKEN`,
`DROPBOX_REFRESH_TOKEN`, `CALENDAR_TOKEN_FILE`). Automated tests and the
disposable environment set [A] to the fake connectors and [D] to
`memory://`, so they need no credentials at all. Where each secret is
entered: [DEPLOYMENT.md](DEPLOYMENT.md).

**Request flow** of one focus-day confirm, step by step:

```
Caller
  |  POST /v1/focus-day  Authorization: Bearer <access token>
  |                      {day, timezone, working_window, busy, default_minutes,
  |                       confirm, approval_id, approved_plan, replay}
  v
main.py  (schema validation, HW1-shaped errors, failure log line;
  |       confirm: Approvals.take_focus_day, replay: Approvals.check_replay,
  |       both before any provider is built; proposal: Approvals.record_focus_day)
  v
orchestrator.FocusDay.run
  |  0. validate everything (planner rules, doc path, replay plan)
  |
  |-- 0b. check_doc ---------> StorageAdapter  --> DocumentStorage.get_metadata  (not on replay; 412 if the doc exists)
  |-- 1. list_issues --------> TrackerAdapter  --> IssueProvider    (issue-tracker-contract v1.1.0)
  |                                                 '-> team_4_issue_tracker_trello  -> Trello REST
  |-- 2. plan ---------------> planner.plan_day    (pure function, no I/O)
  |        no confirm:  return status "proposed" with the plan and approval_id (nothing below runs)
  |        confirm:     412 unless the plan equals approved_plan
  |-- 3. create_events ------> CalendarAdapter --> CalendarService  (calendar-contract v0.1.0)
  |                                                 '-> team5_calendar  -> Google Calendar, primary calendar
  |-- 4. write_standup_doc --> StorageAdapter  --> DocumentStorage  (cloud-storage-api 0.3.1)
  |                                                 '-> dropbox_client_impl  -> Dropbox
  |-- 5. save_plan ----------> StateStore      --> PostgresStateStore -> Postgres approved_plans + plan_blocks
  v
6. response: status (proposed or ok), steps (7 in total, validate first), plan, issues_truncated,
   and on ok also created, doc  (or the error body with failed_step details)

Startup (lifespan): config.py refuses shared developer credentials and checks STATE_DB_URL ->
load_connectors builds the three connectors from *_CONNECTOR, TOKEN_ENCRYPTION_KEYS is parsed ->
factories.py connects to the state database (creating its tables); no provider is built -> any
problem exits before serving, naming the variable (ERRORS.md, Startup errors)
Per request: current_user -> providers_for(user, needs) builds the caller's own providers, or
409 reconnect_required before any provider call
```

### Request trace

A real run on 2026-11-16, with the three real implementations (product
commit `ae94c6a`). Full output and screenshots are in
[evidence/focus-day-live.md](evidence/focus-day-live.md). The provider
calls, IDs and the doc below are from that recording. Three things were
added after it, and each is traced here as the current code runs it,
marked *not in this recording*: the approval check (#90, #116), the
`check_doc` step, and the `save_plan` step that writes to Postgres (#85).
Today the same body is sent twice. The first call returns the three blocks
below with `status: proposed` and writes nothing. The call traced here is
the second one: the same body plus `"confirm": true`, that `plan` as
`"approved_plan"`, and the proposal's `"approval_id"`.

**Request**

```json
{"day": "2026-11-19", "timezone": "America/New_York",
 "working_window": {"start": "09:00", "end": "17:00"},
 "busy": [{"start": "2026-11-19T12:00:00-05:00", "end": "2026-11-19T13:00:00-05:00"}]}
```

**0. `validate` (owner: `main.py` and the orchestrator; before any
provider call).** The body matches the schema
(`models.FocusDayRequest`, extra fields rejected: a body naming `assignee`,
or any user, is a 422 on that field). The caller was identified before this
step, from the session (`current_user`). On a confirm, `main.py` takes the
user's write lock (a second confirm by the same user is 409
`request_in_progress`) and `Approvals.take_focus_day` (through the store's
`take_approval`) finds the approval row by its id and this user, checks it is unexpired and that the request and
connections match the proposal, and deletes it, so it is used once (*not in
this recording*). Then `providers_for` checks the caller's own connections:
a missing or expired one is 409 `reconnect_required` here, before any
provider call. `default_minutes` is
absent, so the configured default, 90, applies. The planner checks its
inputs with no issues: `America/New_York` is a valid zone, 09:00 is before
17:00, and the busy interval is RFC 3339 with whole seconds, an offset, and
start before end. The doc path is built now, `/standup-2026-11-19.md`, from
the validated `day` alone: it is in the root of the user's own Dropbox App
Folder, so it needs no name or folder (#114, and #109 removed the assignee
it used to hold; this recorded run, from before #114, wrote
`/standups/2026-11-19/tyler.md`, as the steps below show). There is no
`replay`.

**0b. `check_doc` (owner: `StorageAdapter`; *not in this recording*).** Because there is no
`replay`, `StorageAdapter.check_doc_absent` calls `get_metadata` on the doc
path. It raises `NotFoundError` (no doc for this user and day yet), so
the run continues. Had the doc existed, the run would stop here with 412
`precondition_failed` and book nothing.

**1. `list_issues` (owner: `TrackerAdapter`, through the tracker
contract).** `TrackerAdapter.list_issues` calls
`IssueProvider.list_issues(limit=MAX_LIST_LIMIT)` on
`TrelloIssueProvider`, built from the caller's own Trello token and the
list they chose (`settings.list_id`; this recorded run read the
`HW3-Product` list named by the old shared `TRELLO_LIST_ID`). It returns
three issues, reduced to `id` and `title`. Three is below the contract's
maximum of 100, so `issues_truncated` is `false`. Today the claim filter
then drops any issue a teammate planned in the last `CLAIM_WINDOW_DAYS`
(none here, so `skipped_issues` is `[]`):

| id | title |
| --- | --- |
| `6afbc544721ea7f145ad1445` | fix auth bug |
| `6afbc54ac1bb3fbab0aa7860` | update deployment docs |
| `6afbc55430fecf9043bc30e4` | fix flaky idempotency test |

**2. `plan` (owner: `planner.plan_day`, a pure function).** `plan_day` clips the busy interval to the window, which
leaves two free gaps, 09:00-12:00 and 13:00-17:00. Issues are ordered by ID.
Each gets the earliest gap that fits 90 minutes; blocks are never split.
On a confirm the orchestrator then compares this recomputed plan with
`approved_plan`; any difference is 412 `precondition_failed` and nothing
is booked (*not in this recording*).

| issue | start | end |
| --- | --- | --- |
| `6afbc544...` | `2026-11-19T09:00:00-05:00` | `2026-11-19T10:30:00-05:00` |
| `6afbc54a...` | `2026-11-19T10:30:00-05:00` | `2026-11-19T12:00:00-05:00` |
| `6afbc554...` | `2026-11-19T13:00:00-05:00` | `2026-11-19T14:30:00-05:00` |

**3. `create_events` (owner: `CalendarAdapter`, through the calendar
contract).** For each block, in order,
`CalendarAdapter.create_block` sends `CreateEvent(title="Focus: fix auth bug",
start=..., end=...)` to Calendar provider's `create`, which inserts the event into the
test account's primary calendar. The result is the response's
`created` map, from each tracker issue ID (the Trello card) to the calendar
event ID booked for it:

```json
{"6afbc544721ea7f145ad1445": "cnrnufjai4cf8av9rip72uk3sk",
 "6afbc54ac1bb3fbab0aa7860": "5b5a1mlvvijdrbu3652cv707q4",
 "6afbc55430fecf9043bc30e4": "jrvuc224n5m4hcejog2uva9egg"}
```

**4. `write_standup_doc` (owner: `StorageAdapter`, through the storage
contract).** `render_doc` builds the Markdown from the plan
(not from the calendar), and `StorageAdapter.write_doc` upserts it: it
tries `replace` first, and when the file does not exist yet (`NotFoundError`)
it calls `create`. On this run Dropbox also created the missing
`/standups/2026-11-19` folder, but the storage contract does not promise
that, so the design no longer relies on it: after Team 3's review the path
was first made flat in a folder the operator created, and #114 put the doc at the root of each user's
own App Folder, `/standup-2026-11-19.md`, which always exists, so there is
no folder to create or to miss. Result of this recorded run: path
`/standups/2026-11-19/tyler.md`, id `id:oinkehfsr60AAAAAAAAADA`.

```markdown
# Standup: tyler, 2026-11-19

Times are in America/New_York.

## Focus blocks

- 09:00-10:30 `6afbc544721ea7f145ad1445` fix auth bug
- 10:30-12:00 `6afbc54ac1bb3fbab0aa7860` update deployment docs
- 13:00-14:30 `6afbc55430fecf9043bc30e4` fix flaky idempotency test

## Unscheduled

None.
```

**5. `save_plan` (owner: `StateStore`, `store.py`; *not in this
recording*).** Runs only after every earlier step succeeded, so the store
never holds a draft or a half-booked day. The orchestrator pairs each block
with its event ID from `created` and calls
`PostgresStateStore.save_plan(user_id, day, blocks)`, which runs in **one
transaction** on the Postgres database at `STATE_DB_URL` that every
instance shares:

1. `INSERT INTO approved_plans (user_id, day) ... ON CONFLICT (user_id,
   day) DO UPDATE SET saved_at = now()`. This creates or locks the one row
   for this user and day, so two saves of the same day run one after the
   other.
2. `DELETE FROM plan_blocks WHERE user_id = ... AND day = ...`, then one
   `INSERT INTO plan_blocks` per block: `position`, `issue_id`, `title`,
   `start_at`, `end_at` and `event_id` (here the three Trello card IDs
   and the three Google event IDs from step 3).

Saving again replaces the day's plan instead of adding to it, so a replay
can repeat this step safely. Primary keys and `UNIQUE (user_id, day,
issue_id)` are database constraints, so concurrent requests on two
instances end with one whole plan. If the database fails, the transaction
rolls back and nothing is saved (an earlier plan for the day is kept).
The step then fails with 500 `internal_error`, `retryable: true`, and
status `partial`, because the events and the doc exist. A replay finishes
it. After this step, `GET /v1/issue-status` and `POST /v1/progress`, on
any instance, read these rows: the three blocks are tyler's approved plan
for 2026-11-19. Rows are keyed by the session's `user_id` and are deleted
with the user (`ON DELETE CASCADE`). The tables and migrations are under
[State store](#state-store).

**6. Response, 200.**

```json
{
  "status": "ok",
  "steps": [
    {"name": "list_issues", "status": "ok", "error": null},
    {"name": "plan", "status": "ok", "error": null},
    {"name": "create_events", "status": "ok", "error": null},
    {"name": "write_standup_doc", "status": "ok", "error": null}
  ],
  "plan": {
    "blocks": [
      {"issue_id": "6afbc544721ea7f145ad1445", "title": "fix auth bug",
       "start": "2026-11-19T09:00:00-05:00", "end": "2026-11-19T10:30:00-05:00"},
      {"issue_id": "6afbc54ac1bb3fbab0aa7860", "title": "update deployment docs",
       "start": "2026-11-19T10:30:00-05:00", "end": "2026-11-19T12:00:00-05:00"},
      {"issue_id": "6afbc55430fecf9043bc30e4", "title": "fix flaky idempotency test",
       "start": "2026-11-19T13:00:00-05:00", "end": "2026-11-19T14:30:00-05:00"}
    ],
    "unscheduled": []
  },
  "created": {
    "6afbc544721ea7f145ad1445": "cnrnufjai4cf8av9rip72uk3sk",
    "6afbc54ac1bb3fbab0aa7860": "5b5a1mlvvijdrbu3652cv707q4",
    "6afbc55430fecf9043bc30e4": "jrvuc224n5m4hcejog2uva9egg"
  },
  "doc": {"path": "/standup-2026-11-19.md", "id": "id:oinkehfsr60AAAAAAAAADA"},
  "failed_step": null
}
```

- `status` is `ok` only when every step of a confirmed request finished.
  A proposal returns only `status: proposed`, `steps`, `plan` and
  `issues_truncated` and `skipped_issues`, with `create_events`, `write_standup_doc` and
  `save_plan` `skipped`. A failure returns the error body instead, with `partial` or
  `failed` (4.3).
- `steps` always lists every step in order. Each is `ok`, `failed` or
  `skipped`, and `error` is set only on the step that failed. On a replay,
  `check_doc`, `list_issues` and `plan` are `skipped`. This recorded run
  has four steps; today there are seven: `validate` first (`ok` on success
  and on replay, `failed` for invalid input), then `check_doc`, the four
  above, and `save_plan` last.
- `issues_truncated` (not in this recording) is `true` when
  `list_issues` returned the contract maximum of 100, so older issues may
  be missing from the plan; `false` when it returned fewer; `null` when it
  did not run (replay, or a failure before it). It is on the error body
  too.
- `skipped_issues` (since the claim window, not in this recording) lists the
  listed issues left out because another user has a saved plan for them on
  or after the request day minus `CLAIM_WINDOW_DAYS` (default 7): `[]` when
  none, `null` when `list_issues` did not run (replay, or a failure before
  it). Each entry is `{issue_id, title, owner, day}`: `owner` is the other
  user's display name and `day` their newest plan's day. The filter runs
  after `list_issues` and before the planner, so a skipped issue is in
  neither `blocks` nor `unscheduled`. It is on the error body too. See
  [A recent plan is a claim](#a-recent-plan-is-a-claim).
- `plan.blocks` keeps each issue's title so a replay can recreate an event
  and rewrite the doc without reading the tracker again. `unscheduled` lists
  issues that did not fit, as `{"issue_id", "reason": "no_free_slot"}`.
- `created` is the issue-to-event map from step 3. Together with `plan`, it
  is what the caller sends back as `replay` to retry or resume.
- `doc.id` is the storage provider's own ID for the file (Dropbox's here),
  returned as is.
- `failed_step` is always `null` on success. It is there so success and
  failure bodies have the same top-level fields.

## Agent request trace: Plan the day

The same focus-day operation, started from the TUI's Agent tab instead of
`curl`. The agent service (`ospsd_team4_agent`) adds identity forwarding,
context and a review step in front of the routes traced above; the product
still decides who the user is and whether a write may happen. Tools and
limits: [AGENT_LEVEL3.md](AGENT_LEVEL3.md). Containment and threat model:
[AGENT_SECURITY.md](AGENT_SECURITY.md). Routes:
[API.md](API.md#all-endpoints).

The run traced here is the `normal-focus` row of
[evidence/agent-level42-scripted.jsonl](evidence/agent-level42-scripted.jsonl)
([what it shows](evidence/agent-level42-demo.md)): real agent and product
HTTP calls, a scripted model and fake providers. The question is "Plan my
focus day for 2026-12-01. Show me the preview." With the real connectors
the calls are the same and the records land in Google Calendar and Dropbox.

```
TUI Agent tab              Agent service (main.py, service.py)        Product API (main.py)
  | POST /v1/agent/messages   send_message
  |  Bearer <token>             product_client: forwards the header
  |                             read_controls  -------------------->  GET  /v1/agent-controls
  |                             conversation.load  ---------------->  GET  /v1/agent-context
  |                             conversation.save (phase thinking) ->  PUT  /v1/agent-context
  |                             run_agent -> ask_gemini -> Gemini
  |                               functionCall propose_focus_day
  |                             run_tool_call -> propose_focus_day ->  POST /v1/focus-day  confirm: false
  |                                                                      Approvals.record_focus_day
  |                             Conversation.remember, save (review) ->  PUT  /v1/agent-context
  |<-- answer + proposal
  | "Approve focus day"
  | POST /v1/agent/approvals/{approval_id}/confirm
  |                             confirm_review -> submit  --------->  POST /v1/focus-day  confirm: true
  |                                                                      Approvals.take_focus_day
  |                                                                      FocusDay.run (7 steps)
  |<-- "Booked 3 calendar blocks. Standup document: /standup-2026-12-01.md"
```

**1. Identity.** The TUI's `ask_agent` sends the question to
`POST /v1/agent/messages` with the user's bearer token. `send_message`
opens `product_client`, which refuses a request without a bearer token
(401) and puts the same `Authorization` header on every product call. The
agent has no product credential of its own. Each product route resolves
the user from the session with `current_user` (`write_user` for writes,
which adds the write rate limit). No user ID comes from Gemini or from a
request body: `FocusDayRequest` rejects unknown fields, and the tool
arguments (`FocusDayArgs`) have no user field. Before anything else,
`read_controls` reads `GET /v1/agent-controls`; a disabled agent or a
failed lookup is a 503 and nothing runs
([Kill switch](AGENT_SECURITY.md#kill-switch)).

**2. Context.** `conversation.load` reads `GET /v1/agent-context`, the
`agent_conversations` row keyed by the session's `session_id`, so another
session or user never sees it. A conversation in phase `executing` is a
409. The agent saves phase `thinking` and calls `run_agent` with the
`history`: at most six `Exchange` items, each the user's question and a
`summary` built by our code (`summary.py`), never model text
(`Conversation.remember`). `_run` replays each summary behind the
`[Agent service summary]` marker. `ask_gemini` sends the question, that
history, the system instruction and the three tool declarations in
`gemini.py` (`get_issue_status`, `propose_focus_day`, `propose_progress`).
Issue titles reach the model only inside tool results, which are labeled
`"trust": "untrusted_data"`, and the planner has already removed links
from them with `planner.sanitize_title`
([History replay](AGENT_SECURITY.md#history-replay),
[Tool results are labeled](AGENT_SECURITY.md#tool-results-are-labeled)).

**3. Proposal.** Gemini answers with
`functionCall propose_focus_day {"day": "2026-12-01"}`. `_run` counts the
call against `MAX_TOOL_CALLS`, checks the tool's flag (`check_tool`) and
that the run is still current (`check_active`), and calls
`run_tool_call`. It validates the arguments with `FocusDayArgs` (invalid
arguments go back to Gemini as an error, and nothing is sent to the
product), and `tools.propose_focus_day` builds the request with
`focus_day_request` and posts it to `POST /v1/focus-day` with
`confirm: false`. The product runs `validate`, `check_doc`, `list_issues`
and `plan`, skips the three writing steps, saves a `pending_approvals` row
through `Approvals.record_focus_day`, and returns `status: proposed`,
`plan` (three blocks, 09:00-13:30), `doc_preview`, `calendar_titles` and
`approval_id`. The agent keeps the full result as its `FocusDayProposal`
(`service.py`) for the TUI, but the tool result sent back to Gemini
leaves out `approval_id` and `calendar_titles` and carries
`"source": "product_plan"`. Gemini's final text goes through
`checks.redact`; `Conversation.remember` adds the exchange and sets phase
`review`, and `conversation.save` writes it against the revision it read
(409 if another request changed it in between). The TUI shows the blocks,
the exact calendar titles and the standup text from the saved proposal,
not from Gemini's answer.

**4. Approval.** The user presses **Approve focus day**. The TUI's
`confirm_agent_focus_day` posts the day and the reviewed plan to
`POST /v1/agent/approvals/{approval_id}/confirm`. `confirm_review` loads
the conversation and accepts only the proposal saved for this session in
phase `review` with the same `approval_id` (otherwise 404), and only the
same day, options and plan (otherwise 412 "The reviewed changes
differ"). It rechecks the `propose_focus_day` flag, saves phase
`executing`, checks the flag once more, and `submit` posts the confirm to
`POST /v1/focus-day` with `confirm: true`, `approved_plan` and
`approval_id`. In the product, `focus_day` takes the user's write lock,
renders the standup doc from `approved_plan`, and calls
`Approvals.take_focus_day`. Its store call, `take_approval`, finds the
`pending_approvals` row by id, this user and kind, joined to a session
that is not signed out, then checks expiry (`APPROVAL_TTL`, 30 minutes),
the `request_hash` (request, plan, calendar titles and doc text) and the
`connection_ids`, and deletes the row, so the approval is used once
([Approvals](#approvals-116)).

**5. Execution.** `providers_for` builds the user's own Trello, Google
Calendar and Dropbox providers from their connections, and
`FocusDay.run` runs the seven steps `validate`, `check_doc`,
`list_issues`, `plan`, `create_events`, `write_standup_doc` and
`save_plan`, as in the [request trace](#request-trace): the recomputed
plan must equal `approved_plan`, and the doc written is the one that was
approved. In the recorded run every step is `ok`. If a step fails, the
body has `status` `partial` or `failed`, `failed_step`, and the `created`
events so far; `submit` turns `partial` into "Partially applied.
Completed steps: ... Failed step: ...", and the agent never retries a
write by itself.

**6. Verification.** The `200` response's `created` map
(`demo-1` to `fake-event-1`, and so on) and `doc.path`
(`/standup-2026-12-01.md`) name the records written. The recording's
provider state after the run holds exactly those three events, titled
`Focus: Draft the design doc` and so on, and that doc. With real
providers the IDs are Google Calendar event IDs on the user's primary
calendar and the path is in the user's Dropbox App Folder
([Checking the result in each provider](API.md#checking-the-result-in-each-provider)).
`save_plan` stored the plan in `approved_plans` and `plan_blocks`, so
`GET /v1/issue-status?issue_id=demo-1&day=2026-12-01` (or the agent's
`get_issue_status` tool) reads the block back as `scheduled`. `submit`
returns "Booked 3 calendar blocks. Standup document:
/standup-2026-12-01.md", the agent saves phase `finished`, and the TUI
shows that answer.

## 4.2 Decisions

Contract quotes are from `calendar-contract` `v0.1.0`
(`calendar_contract/service.py`).

### Propose, then confirm

- **Constraint:** the RFD's first key scenario has the developer approve
  the plan before anything is created, and its Proposal says "nothing
  changes on the tracker, calendar or in storage until the owner confirms
  the specific plan". Every client (the TUI, the Level 3 agent, `curl`)
  must be held to that, not just one of them.
- **Approach:** the endpoint takes `confirm` (default `false`),
  `approval_id` and `approved_plan`. Without `confirm` it runs only the
  reads (`validate`, `check_doc`, `list_issues`, `plan`) and returns
  `status: proposed` with the plan and an `approval_id` (the approval is
  described under [Request and approval](#request-and-approval) and
  [Approvals](#approvals-116) below). With `confirm: true` it uses up the
  approval, runs the same reads, recomputes the
  plan from the same request, and books only if the result equals
  `approved_plan`, blocks and unscheduled issues alike, in order.
  Otherwise the `plan` step fails with 412 `precondition_failed` ("The
  plan changed since you reviewed it"), nothing is written, and the error
  body's `plan` is the new plan to show the owner. `replay` needs
  `confirm: true`, since only a confirmed run can have booked anything,
  and, when its plan has blocks, a non-empty `created`: replay skips the
  approval check, so it only resumes a run that booked at least one event.
  `check_doc` runs on the proposal too, so a day that is already booked is
  reported before anyone reviews a plan that cannot be booked.
- **Alternatives:**
  - *Ask for approval only in the TUI.* Rejected: it puts a product rule in
    one client, and any other caller could skip it.
  - *Store proposals server-side under an ID.* Rejected in #90, as for
    `POST /v1/progress` (#86): sending the plan back kept the instances
    stateless. **#116 reverses this** (see [Approvals](#approvals-116)):
    Level 4.1's isolation test substitutes another user's approval ID, and
    signing out and disconnecting must invalidate pending approvals, which
    needs approvals that have IDs. The plan is still sent back and
    compared, and a proposal is still confirmable on another instance,
    since the approval is in the shared database.
- **Tradeoff:** a booking is two calls and reads the tracker and storage
  twice. In return, an approved plan that has gone stale (an issue added
  or closed in between) is caught rather than booked. The approval costs
  one small row per proposal and the expiry rules below.
  Editing blocks before approving (the RFD's "edit individual blocks in
  plain language") is not supported yet: any edit is a mismatch. It needs
  the Level 3 agent.
- **Evidence:** `tests/test_focus_day.py` (Propose and Confirm sections):
  a proposal leaves the fake calendar, storage and state store empty; an
  edited time, a removed block, an edited title and a reordering are each
  rejected with 412 (the request is no longer the proposed one, #116), and
  an issue added or closed on the tracker with 412 on `plan`; none writes
  anything.
- **Revisit when:** blocks can be edited before approval; then the
  confirm step must accept the owner's edits instead of an exact match.

### Approvals (#116)

- **Constraint:** Level 4.1 isolates every user's data, and its isolation
  test substitutes **another user's approval ID**, so approvals need IDs.
  Signing out must cancel that session's pending approvals, signing out
  everywhere all of them, and disconnecting any provider too. A replay
  copied from a response made before a disconnect must not run against a
  newly connected account.
- **Approach:** a proposal (focus-day or progress) saves a row in
  `pending_approvals` (migration 7) and returns its `approval_id`: `id`,
  `user_id`, `session_id`, `kind`, `request_hash` (SHA-256 of the canonical
  request, without the fields only a confirm adds, and the proposed plan or
  actions), `connection_ids` (the connection row id of each provider the
  operation needs) and `expires_at`, 30 minutes after the proposal, from
  the service clock. A confirm sends the id back; `take_approval` finds the
  row by id **and** the signed-in user in one transaction, and answers, in
  this order: not found (including another user's id, a used one, and one
  whose session was signed out: 404 `not_found`, the same body as a random
  id), expired (412, row deleted), request changed (412), connections
  changed (412) or ok (row deleted: single use). It runs in `validate`,
  after the user's write lock and before any provider is built (`main.py`,
  `approvals.py`), and then #90's recompute-and-compare follows. Because
  the approval is checked before the providers are built, a disconnected
  provider is the 404 of its cancelled approval, not a 409.
  - Sessions are revoked, not deleted, so `/auth/logout` and
    `/auth/logout-all` delete the approvals in the revoking transaction
    (`auth/store.py`), as does reuse detection; the join with `sessions` in
    `take_approval` is a backstop. `DELETE /v1/connections/{provider}`
    deletes all the user's approvals in the same transaction as the
    connection (`connections/store.py`), whichever provider and whether or
    not it deletes plans. Reconnecting does not delete them: it gives the
    connection a new row id, so the confirm is the 412 "connections
    changed" (even for the same account).
  - A replay's `replay.connection_ids` (the response's top-level
    `connection_ids`, which the client copies in; responses have no `replay`
    object) is compared with the user's current ids in `validate`: any
    difference (a provider missing, extra or different) is a 412 and nothing
    is called. A replay needs no approval.
  - Account deletion removes the rows with the rest of the user's data
    (`schema.USER_DATA_TABLES`).
- **Alternatives:** *A stateless HMAC-signed token* bound to the session:
  sign-out would work, but disconnect and sign-out everywhere would still
  need a revocation list, so a table is simpler, and a test can inspect it.
  *Hashing the recomputed plan* instead of the one the caller sends back
  was rejected: it would let a changed tracker pass.
- **Tradeoff:** a proposal writes a row, a confirm uses its approval up even
  if a later step fails, and a failed confirm is followed by a new proposal
  (progress's repeat-safe log makes that harmless), instead of resending
  the same body. In return, approvals are per user and session, cancellable
  and expiring, and a replay cannot reach another account.
- **Evidence:** `tests/test_approvals.py` (two users, per-user fakes, a
  frozen clock, on both stores, for focus-day and progress) and the store
  tests in `tests/test_store.py` (also on Postgres).
- **Revisit when:** Level 4.2 lets the agent propose approvals on a user's
  behalf; it builds on this table.

### Caller-held state

- **Constraint:** "creation is not idempotent" and event IDs are
  "provider-assigned"; `CreateEvent` takes no ID or idempotency key. Knowing
  whether a block is booked means remembering the ID `create` returned.
- **Approach:** the service stores nothing about a run in progress. Every
  response carries `plan`, `created` and `connection_ids`; the caller sends
  them back as `replay` during retries, which run only with the same
  connections ([Approvals](#approvals-116)). (The [state store](#state-store) keeps only
  plans whose every step succeeded, for the progress and status scenarios;
  replay never reads it.)
- **Alternative:** store each run server-side under an `Idempotency-Key`, as
  our HW2 service does for `POST /issues`.
- **Another alternative (from Team 3's review):** keep a run record in the
  storage provider we already call, such as
  `/standup-<day>.run.json`, written before the first `create`
  and updated after each one. Still no database, and a caller that lost the
  response could replay from the day alone. The cost is an extra
  write per event, and a storage outage could then stop booking.
- **Tradeoff:** a caller that loses the response must check the calendar by
  hand. In return: no database, cleanup or key-reuse rules. Sending the same
  request again without `replay` is caught by the doc check, as long
  as the first run got as far as writing its doc.
- **Evidence:** the [live run](evidence/focus-day-live.md) replayed twice
  against Google Calendar: nothing duplicated, and only a deleted event was
  recreated.
- **Revisit when:** callers cannot keep the response, operators need run
  history, or the contract accepts client-chosen event IDs.

### A recent plan is a claim

- **Constraint:** several users share one Trello list, and the tracker
  contract has no assignee. Without a claim, two users can plan and book the
  same card, and issue-status's owner (the newest plan) flips between them.
- **Approach:** an approved plan counts as a claim for a limited time. After
  `list_issues` and before the planner, `plan` drops every listed issue that
  *another* user has a saved plan block for on or after the request day
  minus `CLAIM_WINDOW_DAYS` (default 7, 1 to 365). A plan dated in the
  future counts too. The caller's own plans never cause a skip, so carrying
  work over keeps working. The window is measured from the request's `day`,
  not the wall clock, so propose and confirm compute the same thing. The
  lookup is one query (`find_issues_planned_by_others`). Skipped issues come
  back in `skipped_issues` with the owner's display name, never silently. On
  confirm the same filter runs, so a card claimed between propose and
  confirm changes the recomputed plan and the existing `plan_changed` 412
  applies. A store failure in the lookup is the `plan` step's 500
  `internal_error`, retryable, as for the remaining-work read. No schema
  change: it reads the plans already saved.
- **Alternative:** a claims table with explicit claim, release and expiry;
  assigning cards in Trello (not in the contract); doing nothing.
- **Tradeoff:** 7 days is an estimate, chosen without usage data, and is
  subject to change if test users' behavior contradicts it (for example
  cards stuck behind abandoned plans, or people re-planning a teammate's card
  after it lapses). No override exists to take over a claimed card: the
  owner must let the window lapse, or the caller waits. Known gap: two users
  confirming plans that contain the same card at almost the same moment can
  both book it, because the per-user write lock does not cover it. Accepted
  for now; it will be handled if it is seen in production. Nothing checks who
  marks a card done in progress either.
- **Revisit when:** users report cards stuck behind plans nobody works, a
  double booking is seen, or the contract gains an assignee.

### Replay, not recompute

- **Constraint:** the service cannot see the calendar, so it cannot tell its
  own blocks from the caller's meetings. A retry must not move or duplicate
  booked blocks.
- **Approach:** replay skips `list_issues` and `plan` and reuses the
  returned plan. `get` checks each recorded event ("missing events use
  NOT_FOUND"); only missing issue-events are recreated.
- **Alternative:** re-plan, then reconcile with `replace` and `delete`.
- **Tradeoff:** a retry keeps a possibly stale plan (new issues are not
  scheduled, closed ones stay booked), but never moves, deletes, or duplicates an event.
  A retry is also refused (412) if any of the user's connections was
  disconnected or reconnected since the run (#116), so it never books into
  another account; the day is proposed again instead.
- **Evidence:** a planner experiment on the live run's input. With the three
  booked blocks added to `busy`, re-planning gave the first issue a second
  block at 14:30 and left the other two unscheduled.
- **Revisit when:** retries must pick up tracker changes, or the contract
  can list events.

### Caller-supplied `busy`

- **Constraint:** the contract has only `create`, `get`, `replace` and
  `delete`, and `get` needs a known ID. There is no list or free/busy read.
- **Approach:** the caller sends busy intervals and the service trusts them.
- **Alternative:** call calendar's free/busy API directly in our own adapter.
- **Tradeoff:** an unlisted meeting can be overlapped. In return the service
  stays contract-only, so the calendar can still be swapped by configuration.
- **Evidence:** in the [live run](evidence/focus-day-live.md), the listed
  12:00-13:00 busy hour was left free on the real calendar.
- **Revisit when:** the calendar contract gains a list or free/busy operation.

### State store

- **Constraint:** reporting progress and asking about an issue (the RFD's
  scenarios 2 and 3, [RFD, Proposal, "State"](RFD.md#proposal)) need state
  that outlives a request: each user's approved plan, the remaining
  share of unfinished issues, and a completion log. The service must also
  run as N >= 1 instances, so a plan saved through one instance must be
  readable through any other.
- **Approach:** `store.py` keeps that state in one Postgres database that
  every instance reaches through `STATE_DB_URL`; the instances themselves
  stay stateless. It holds three kinds of record, each keyed by `user_id`, the
  signed-in user's ID (`users.id`; #109 replaced the client-supplied
  `assignee`), with `ON DELETE CASCADE` from `users`:
  - **Approved plan:** `user_id`, `day`, and per block `issue_id`, `title`,
    `start`, `end`, `event_id`. One per (user_id, day); saving replaces it.
  - **Remaining share:** `user_id`, `issue_id`, `remaining_percent` (1 to 100).
  - **Completion log entry:** `user_id`, `day`, `issue_id`,
    `remaining_percent` (0 = finished), `recorded_at` (UTC), `applied`. One
    per (user_id, day, issue_id); recording it again updates it.

  Migration 6 (`schema.py`) created these keys. It dropped the four
  `assignee`-keyed tables and created the `user_id` ones, so every plan,
  remaining share and log entry saved before it is gone: those rows had an
  `assignee` string, not a user, so there is no one to attribute them to
  (deliberate; [DEPLOYMENT.md](DEPLOYMENT.md#state-database)). It runs once
  under the existing advisory lock, however many instances start together,
  and a second start changes nothing. Migrations are recorded in
  `schema_migrations`; the issue's "`schema_version` table, version 2" is
  that table's version 5.

  **One write per user.** A focus-day confirm (or replay) and a progress
  confirm take `StateStore.user_write_lock(user_id)`, a session-level
  Postgres advisory lock keyed by the user, on a connection of its own
  (outside the pool, so holding it never starves the pool; it adds one
  connection per write in flight). A second write by the same user, on any
  instance, does not wait: it fails at once with 409 `request_in_progress`
  on `validate`, before any provider call, `retryable`. Different users
  never block each other, and proposals take no lock. The lock goes with its
  connection, so a crashed instance never locks a user out. This stops two
  simultaneous runs by one user, which the doc check alone cannot catch.

  Focus-day saves its plan in a fifth step, `save_plan`, only after every
  other step succeeded, so the store never holds a draft ("answer only from
  approved plans"). The plan saved is the one the owner confirmed
  ([Propose, then confirm](#propose-then-confirm)). Every write is an upsert in one
  transaction, and uniqueness and ranges are database constraints, so
  concurrent requests on different instances converge on one row. Every
  table, the sign-in tables included, is defined in `schema.py` as an
  ordered, append-only list of migrations; at startup the store applies
  the ones the database has not had, records them in
  `schema_migrations`, and does it in one transaction under an advisory
  lock, so instances starting together do not race. A change to a table
  is a new migration, never an edit of a released one
  (`tests/test_schema.py` pins their text), and stays additive while the
  previous release can still be rolled back to. The in-memory `InMemoryStateStore`
  (`STATE_DB_URL=memory://`) follows the same rules for tests and the
  disposable service; `tests/test_store.py` runs the same tests on both.
- **Alternatives:**
  - *SQLite inside the service* (the first plan for #85): each instance
    would have its own file, so a second instance could not see the first
    one's plans, and Render's free filesystem is wiped on every redeploy.
  - *State in the client* (the TUI, #88): one user's client has only that
    user's plans, but scenario 3 asks about anyone's issue; the Level 3
    agent is a second client that cannot see the TUI's files; and the
    service could not enforce "approved plans only" if the client sent the
    plan. It would also put product state in the interface, which #88
    rules out.
  - *Reading the standup doc back:* it is Markdown for people, so parsing it
    is fragile, and it has no event IDs.
- **Tradeoff:** a database to run and secure, and one more dependency
  (`psycopg`). In return any instance can answer, and the state survives
  redeploys. A query costs a few milliseconds, small next to the tracker,
  calendar and storage calls every request already makes.
- **Evidence:** `tests/test_multi_instance.py` starts two service processes
  on one database: plans saved through each are visible to an independent
  store, and ten concurrent runs of the same plan through both leave one
  whole plan. `tests/test_store.py` shows 20 writers on separate
  connections converging and a failed save leaving the previous plan.
  `docker-compose.yml` runs two instances by hand.
- **Revisit when:** the free database's limits matter (see Known
  limitations), or the state grows beyond these three records.

## Report progress

`POST /v1/progress` (`progress.py`) implements the RFD's second key
scenario (#86). A developer reports completed or unfinished work against
their approved plan for a particular day.

Level 2 accepts structured input. Interpreting plain-language progress
reports is the responsibility of the Level 3 agent.

### Request and approval

```json
{
  "day": "2026-11-19",
  "reports": [
    {"issue_id": "card-a", "remaining_percent": 0},
    {"issue_id": "card-c", "remaining_percent": 25}
  ],
  "confirm": false,
  "actions": null
}
```

A remaining percentage of 0 means the issue is finished. Values from 1
to 99 represent unfinished work. Issues omitted from the report are
left unchanged.

The operation follows the same propose-then-confirm approach as focus-day:

1. A proposal validates the reports against the saved approved plan and
   returns the actions without modifying providers or stored state.
2. The caller reviews the proposed actions.
   The proposal also carries `issue_titles` (issue ID to card title, for
   every issue in `actions`) for display; confirmation neither sends nor
   compares it.
3. A confirmation sends the same reports with `confirm: true`, the
   returned `actions` unchanged and the proposal's `approval_id` (#116).
4. The service uses up the approval (the caller's own, from this session,
   unexpired, same connections: [Approvals](#approvals-116)), recomputes
   the actions and rejects any mismatch with 412 `precondition_failed`
   before performing writes.

### Architecture and execution

```
Caller
  | POST /v1/progress
  v
main.py
  |
  v
progress.Progress.run
  |
  |-- validate -----------> StateStore.get_plan
  |
  |   Proposal: return actions without writes
  |   Confirm: compare approved actions before writes
  |
  |-- log_progress -------> StateStore
  |-- mark_blocks_done ---> CalendarAdapter --> CalendarService
  |-- delete_issues ------> TrackerAdapter  --> IssueProvider
  |-- record_remaining ---> StateStore
  v
Response: status, steps, actions
```

The operation executes five steps:

| Step | Responsibility |
| --- | --- |
| `validate` | Validate reports, retrieve the approved plan and verify confirmed actions |
| `log_progress` | Record pending reports with `applied: false` |
| `mark_blocks_done` | Rename completed calendar blocks to `Done: <issue title>`, preserving their start and end times |
| `delete_issues` | Remove completed issues through the tracker contract |
| `record_remaining` | Save unfinished percentages, clear completed issues' remaining shares and mark pending reports as applied |

Completed issues produce a `mark_block_done` action followed by a
`delete_issue` action. Unfinished issues produce a `record_remaining`
action.

All calendar updates run before tracker deletions. This prevents
tracker deletions from proceeding when a calendar update has failed.

### Remaining-work scheduling

The remaining share of an unfinished issue is stored by user and
issue ID. Subsequent focus-day planning reads these shares and adjusts
each issue's block duration:

```
block_minutes = ceil(default_minutes * remaining_percent / 100)
```

For example, an issue with 25 percent remaining and a default duration
of 90 minutes receives a 23-minute block in a subsequent plan.

Issues without a stored remaining share receive the full default block
duration. Existing calendar blocks are not shortened retroactively.

The planner remains a pure function: the orchestrator reads the stored
remaining shares and passes the adjusted durations to the planner.

### Design decisions

- **Constraint:** progress must be approved before changing the calendar,
  tracker or stored progress.
- **Approach:** return structured actions and require the caller to send
  them back unchanged. The service validates approval independently of
  the client.
- **Alternative:** store proposals under server-generated identifiers.
  Rejected because this introduces additional proposal state and expiry
  rules.
- **Tradeoff:** two requests are required, but the service does not need
  to persist unapproved proposals.

Completed issues are deleted through the tracker contract rather than
through Trello-specific operations. Calendar updates use the existing
calendar contract's `get` and `replace` operations.

The remaining percentage is applied to the default block duration
rather than a separate per-issue estimate. This keeps the scheduling
rule simple without introducing provider-specific estimation fields.

### Partial failures and recovery

The operation does not provide a transaction across external providers.
Instead, it records pending progress before applying external changes.

If a step fails, subsequent steps are skipped. Progress entries that
have not been marked as applied remain pending.

The caller can retry the same confirmed request after addressing the
failure:

- Previously applied identical reports are skipped.
- Calendar blocks already marked done are not renamed again.
- Missing calendar events are treated as successful no-ops.
- Missing tracker issues are treated as successful no-ops.
- Progress log entries are updated rather than duplicated.

Successful external changes are not rolled back when a later step fails.

### Verification

The progress tests use the existing in-memory providers and state store,
without requiring external credentials or network access.

| Behavior | Evidence |
| --- | --- |
| Proposals perform no writes | `test_progress_proposal_has_no_side_effects` |
| Confirmation applies the approved actions | `test_confirm_progress_applies_all_actions` |
| Invalid reports are rejected | `test_invalid_progress_is_rejected` |
| Missing approved plans are rejected | `test_progress_requires_approved_plan` |
| Modified, reordered or removed actions are rejected | `test_changed_actions_are_rejected` |
| Identical confirmations can be retried | `test_identical_confirmation_is_safe_to_retry` |
| Calendar failures prevent tracker deletions | `test_calendar_failure_prevents_issue_deletion` |
| Partial tracker failures can be recovered | `test_tracker_failure_can_be_retried_safely` |
| Missing external resources do not block completion | `test_missing_calendar_event_does_not_block_progress`, `test_missing_tracker_issue_does_not_block_progress` |
| Failure logging does not expose credentials | `test_progress_failure_logging_does_not_expose_secrets` |

Progress tests are in `tests/test_progress.py`. The carry-over scheduling
regression test is in `tests/test_focus_day.py`.

Error mappings and response bodies:
[ERRORS.md](ERRORS.md#post-v1progress).

### Provider connections

- **Constraint:** Level 4.1 requires every provider call to use the calling
  user's own access, never a developer's shared account, with OAuth flows
  bound to the user who started them, tokens stored encrypted against the
  user, coordinated refreshes, and a disconnect that stops new work,
  deletes credentials and revokes at the provider (#106 decisions 8, 10, 12
  and 14; #111).
- **Approach:** `connections/`:
  - **`connector.py`:** one `Connector` per provider knows its OAuth flow
    (`authorize_url`, `exchange`, `identity`, `refresh`, `revoke`) and how
    to `build` its contract provider from one user's tokens. Real ones are
    #112 to #114, in `connectors/` (the only package that imports provider
    SDKs); nothing imports that package, so a connector loads only from its
    `*_CONNECTOR` path and importing the app loads no provider SDK.
    `fakes/connectors.py` has in-memory OAuth servers whose
    accounts each have their own tracker, calendar and storage. `build`
    also receives `ConnectionHooks` (#113): `save_tokens`, for tokens the
    provider's library refreshed during a call, and `grant_rejected`, which
    marks the connection `reconnect_required`. The Google Calendar connector
    (`connectors/google_calendar.py`) wraps team5-calendar's service so that
    both happen, even when the call itself fails. The Dropbox connector
    (`connectors/dropbox.py`, #114) builds an SDK client that cannot refresh
    on its own; an auth error during a storage call becomes `ReconnectRequired`
    and calls `grant_rejected`, which marks only the connection the client was
    built from (`ReportsRejectedGrant`). `StorageAdapter` then answers 409.
  - **Tables** (migrations 3 and 4 in `schema.py`): `provider_connections`, one row per (user,
    provider), with a new `id` on every connect, `status`
    (`active` | `reconnect_required`), the account, scopes, settings and
    the tokens as ciphertext ([Token encryption](#token-encryption)); and
    `connect_requests`, pending connects found by `sha256(state)`.
  - **Connect** (`flow.py`, `routes.py`): `POST /v1/connections/{provider}`
    saves `sha256(state)`, the PKCE verifier, the caller's user and session,
    for 10 minutes, and returns the consent URL. The callback consumes that
    row once (`DELETE … RETURNING`) and stores nothing if it is missing,
    expired, for another provider, from a session signed out since, if the
    provider returned `error`, or if the granted scopes are narrower than
    `required_scopes`. The connection is stored under the user who started
    the connect, whoever's browser finishes it, which defeats login CSRF.
  - **Reconnect** (`service.py`, `record_connection`): connecting a
    provider that is already connected replaces the row (new `id`).
    - The **same** account keeps the stored refresh token when the new
      exchange returned none, and keeps its settings. Google issues a
      refresh token only on an account's first consent, so without this a
      second connect would leave a connection that dies within the hour,
      and every later connect would fail the same way. The old grant is not
      revoked: Google revokes a whole grant, which would include the new
      tokens. (At Trello the earlier token stays valid until it expires.)
    - A **different** account is treated as a disconnect followed by a
      connect: for the calendar and tracker, the user's saved plans are
      deleted in the same transaction as the new row (their events and
      issues are in the old account), and the old grant is then revoked,
      best effort.
  - **Per request** (`service.py`): `providers_for(user, needs)` checks
    every needed connection, then builds only those providers. Focus-day
    needs all three; issue-status needs Trello; progress needs Trello and
    Google Calendar. An unusable connection
    fails the first step with 409 `reconnect_required` before any provider
    call, and there is no fallback to another account.
  - **Refresh:** an access token expiring within 120 seconds is refreshed
    under `SELECT … FOR UPDATE` on its row. The row is re-read under the
    lock, because another instance may have refreshed it meanwhile, so
    across N instances exactly one refresh reaches the provider. Every
    returned token, including a rotated refresh token (Trello), is saved in
    the same transaction. `invalid_grant` marks the row
    `reconnect_required`, deletes its ciphertext and logs a security event.
    A transient failure changes nothing and is retryable.
  - **Bounding the lock:** the refresh runs while its row is locked and a
    pooled database connection is held, and every waiter holds one too.
    Unbounded, one user's slow provider could take every connection in the
    pool (5) and fail other users' requests. So a connector's `refresh`
    must give up within `REFRESH_TIMEOUT` (3 s), and waiters give up after
    `REFRESH_LOCK_WAIT` (4 s, `lock_timeout`) with a retryable
    `provider_error`. Both are below the pool's 5-second wait, and a test
    keeps that order. The service does not cut a refresh short itself: a
    refresh abandoned after the provider rotated the refresh token would
    lose it.
  - **Alternative, if the timeouts prove flaky or don't hold up at our
    scale:** take the lock with `FOR UPDATE NOWAIT` (or `SKIP LOCKED`). A
    request that finds the row locked returns its connection to the pool,
    backs off briefly, and re-reads the row for the winner's new token, so
    no request holds a connection while it waits. It costs a retry loop
    and its tuning.
  - **Disconnect:** the row is deleted first, so new work stops at once,
    together with the user's saved plans if the provider was the calendar
    or the tracker (decision 12: their events and issues belong to those
    accounts), in one transaction. If that fails, nothing is deleted and
    nothing is revoked, so the user's retry does all of it; a partial
    disconnect would otherwise answer the retry with 204 and leave the
    plans and the grant behind. Only then is the grant revoked, best
    effort. A failed revoke still returns 200, with a `revoke_url` for
    doing it by hand.
  - **Dropbox** (`connectors/dropbox.py`, #114): a Scoped App with **App
    Folder** access and only `files.content.read` and `files.content.write`
    (least privilege: docs land in `Apps/<app>/` of each user's own Dropbox).
    The authorize URL asks for offline access, PKCE S256 and exactly those
    scopes, and the exchange is rejected, and its grant revoked, if Dropbox
    returns no refresh token or either scope is missing. `build` makes a
    `dropbox.Dropbox` from the access token and a naive UTC expiry only, with
    no refresh token or app secret, so the SDK cannot refresh behind the
    lock above (rejected alternative: letting the SDK refresh, whose new
    token would never be saved). Disconnect calls `auth_token_revoke()`,
    refreshing an expired access token first (Dropbox's last about four
    hours), without saving it.
  - **Trello** (`connectors/trello.py`, #112): OAuth 2.0 (3LO) with PKCE
    S256, `prompt=consent` and exactly `read:board:trello write:board:trello
    offline_access` (the live check is in
    [evidence/trello-oauth.md](evidence/trello-oauth.md) and the
    [limitations below](#trello-oauth-20-limitations)). The account is read
    from `GET /1/members/me`; the label is `@username`. Refresh tokens
    rotate, so every refresh saves the new one under the lock above.
    `build` returns our Trello package's `TrelloIssueProvider(access_token=,
    list_id=)` and raises `SettingsRequired` when the user has chosen no
    list, which fails the operation with 412 `precondition_failed` and a
    detail on `list_id` before any provider is built. The list is chosen
    with `GET /v1/connections/trello/lists` and `PUT
    /v1/connections/trello/settings`: only a list in the caller's own
    `/lists` result is accepted (anything else is 404), and the save names
    the connection that was read, so a reconnect in between is not changed.
    Reconnecting the same Trello account keeps the list; connecting another
    account clears it. Changing the list keeps the saved plans. A 401 during
    an operation becomes `ReconnectRequired` (the tracker adapter, like the
    storage adapter above), a 403 stays `access_denied` and does not mark
    the connection, and a 429 is a retryable `provider_error`.
  - **A token rejected during an operation:** the refresh logic above only
    sees a token the provider rejects *at refresh*. Dropbox can also reject
    one mid-call, so the connector's storage wrapper turns an `AuthError`
    anywhere in a call's exception chain into `ReconnectRequired`, for
    Team 3's and Team 1's package alike (each translates it differently, but
    both keep it as the cause). The storage adapter then returns 409
    `reconnect_required` on `check_doc` or `write_standup_doc`, and
    `ConnectionService.mark_reconnect_required` marks the connection, the
    same state a rejected refresh leaves. A failure while marking is logged
    and never replaces the 409. Other Dropbox errors keep their mapping.
  - **Team 3's `.env` loading:** their package calls `load_dotenv()` on
    import. Startup therefore re-checks the removed variables after the
    connectors are loaded, and the image excludes `.env` files.
  - No endpoint takes a connection or user ID, so a user can only name
    their own connections.
- **Plans belong to a user (#109):** plans are keyed by `user_id`, which is
  what disconnecting deletes by (`WHERE user_id = ...`). A request names no
  user, so one user can never save over, report on or delete another's
  plan; the interim owner checks and `approved_plans.user_id` of #111 are
  gone. Other users' plans are readable only through issue-status, under
  its visibility rule ([Issue status](#issue-status)).
  Pending approvals are deleted on any disconnect (#116,
  [Approvals](#approvals-116)).

### Token encryption

- **Constraint:** a database leak or backup must not expose users'
  provider tokens, and the key must never be in the database (decision 10).
- **Approach (option 1):** AES-256-GCM (`cryptography`'s `AESGCM`,
  `connections/crypto.py`). Each token is encrypted with a fresh 12-byte
  random nonce, stored as `nonce ‖ ciphertext` in `access_ct` and
  `refresh_ct`, and the row records the `key_version` used. Keys come only
  from `TOKEN_ENCRYPTION_KEYS` (`<version>:<base64 32 bytes>`, the first one
  current). Startup refuses a missing value, a key that is not 32 bytes or
  not base64, and duplicate versions, naming the variable but never the
  value.
- **Associated data:** `{user_id}:{provider}:{field}` (`field` is `access`
  or `refresh`). A ciphertext copied into another user's row, the other
  provider or the other field fails to decrypt instead of being used.
- **Rotation:** put the new key first, keeping the old one after it, and
  deploy. Then run `scripts/rotate_token_key.py`, which re-encrypts every
  row under the current key, each under its row lock, and remove the old
  key. Rows written with a key that is no longer listed fail to decrypt.
- **A lost key:** every stored token is unrecoverable. Every user must
  reconnect each provider; nothing else is lost. A row that does not
  decrypt is read as `reconnect_required` (409, `reason: revoked`, and
  `GET /v1/connections` shows it), and `connection_undecryptable` is
  logged. The row itself is not changed, so a key that was only left out of
  `TOKEN_ENCRYPTION_KEYS` by mistake restores every connection once it is
  added back. Key rotation reads strictly and stops at such a row. Keep the key in the secret
  store with a backup separate from the database's backups.
- **Upgrade path:** envelope encryption with a cloud KMS (Google Cloud KMS
  or AWS KMS). A per-row data key is wrapped by a KMS key that never leaves
  the KMS, so rotation and access are audited and a stolen environment
  variable is not enough. The row format already carries a `key_version`
  for that change.

## Issue status

`GET /v1/issue-status` (`issue_status.py`) is the RFD's scenario 3: is this
issue scheduled, how much is left, and did its block pass with no report? The
input is structured; turning a plain-language question into a query is the
Level 3 agent's job.

**Lookup order.** Parameters are validated first, then:

1. `find_issue` reads the **caller's own** tracker list (their Trello
   connection), as `list_issues` does, and keeps the
   issue whose ID is `issue_id`, or every issue whose title contains `title`
   (ignoring case). Nothing: 404. Several: `ambiguous`, sorted by title, and
   the store is not read. An ID is also looked up in the list, not with
   `get_issue`, because Trello's `get_issue` returns archived cards and cards
   of any list the token can read, and the configured list is what defines
   "same team". The cost is the list's limit: only the 100 newest issues can
   be found.
2. `read_plan` reads every user's saved plan containing the issue, newest
   day first, with each owner's display name (a join on `users`).
   None: `no_approved_plan`. Otherwise the answer comes from the newest plan's
   owner: their block for `day`, the remaining share, and the completion
   log. Without `day`, the block is the newest plan's, and the response's
   `day` equals `last_planned_day`, whether that day is today, earlier or
   later. With `day`, there is a block only if the owner planned that day. The issue's title comes from the
   tracker, so a renamed issue shows its current title.

**Visibility (#109).** A caller sees an issue only if their own Trello
connection lists it. An ID that is missing, or is on a list the caller cannot
read, gets exactly the response of a nonexistent ID (same status and body),
and the store is not queried until `find_issue` has succeeded, so the answer
never shows that someone else planned an issue the caller cannot see. A title
search only matches the caller's list, so `ambiguous` never lists such an
issue. Teammates on the same list see each other's plans for it.

**Owner.** The user of the newest saved plan containing the issue, by plan
day; two plans for the same day give the most recently saved one. The
response's `owner` is that user's display name (never the user ID, which is
also what logs use). Since the claim window, an approved plan is a time-limited
claim ([A recent plan is a claim](#a-recent-plan-is-a-claim)): focus-day
leaves out an issue another user planned within `CLAIM_WINDOW_DAYS`, so the
owner is stable within the window. Only the owner's blocks are reported: another user's block on
`day` gives `scheduled: null`.

**`owner_is_you`.** True when the newest plan's owner is the authenticated
caller, so a client can say "you" instead of the display name. It reveals
nothing new: the store is still read only after `find_issue` succeeded.

**`passed_without_report`.** True when the issue's block on
`last_planned_day` (the owner's newest planned day) ended before now and the
completion log has no entry for (owner, that day, issue). It does not depend
on the queried `day`. Now comes from `app.state.clock`, set at startup and
read on each request, so tests replace it.

**Why it is read-only.** The answer uses only the tracker list and the state
store, and nothing is recorded about the question, so there is nothing to
approve and any request can be repeated. The store holds only approved plans
([State store](#state-store)), so a draft is never published.
`test_queries_write_nothing` checks that no provider or store write happens.

| Case | HTTP, status | Test |
| --- | --- | --- |
| Invalid query | 422 `invalid_input`, step `find_issue`, tracker not called | `test_invalid_input_is_rejected_before_any_call` |
| No match, including an issue deleted from the tracker | 404 `not_found`, step `find_issue` | `test_no_match_is_not_found`, `test_a_planned_issue_deleted_from_the_tracker_is_not_found` |
| Tracker fails | Tracker's code, step `find_issue` | `test_tracker_failure` |
| State database down | 500 `internal_error`, `retryable: true`, step `read_plan` | `test_store_read_failure` |

Error bodies: [ERRORS.md](ERRORS.md#get-v1issue-status).

## Boundaries, validation, credentials and invariants

**Boundaries.** Three layers, and each one imports only the layer below it:

| Layer | Code | Knows about |
| --- | --- | --- |
| Our API | `main.py`, `models.py`, `orchestrator.py`, `progress.py`, `issue_status.py`, `planner.py`, `doc.py` | Our own models, `StepError` and the HW1 error codes (`issue_tracker_contract.errors`); never a provider interface or type |
| Adapters | `adapters/` | The shared contracts (`issue-tracker-contract`, `calendar-contract`, `cloud-storage-api`); they translate contract results and errors into our types |
| Implementations | Trello, Team 5, Team 3 packages | Reached only through the contract interfaces; never imported by name |

The state store sits beside the adapters: the operations use the
`StateStore` protocol and `StoreError`, and only `store.py` and the
sign-in store (`auth/store.py`) import the database driver. `schema.py`
is plain SQL that only `store.py` runs.

`tests/test_import_boundary.py` fails the build if any module imports an
implementation or SDK, if anything other than the adapters, factories and
fakes imports a provider interface, if the planner or doc builder imports
anything but a few pure standard-library modules (and the doc builder, the
planner), or if anything but `store.py` imports a database driver.

**Where input is validated.** Everything is checked before the first provider
call, so a rejected request has no side effect:

1. The request schema (`models.py`): types, `HH:MM` and `YYYY-MM-DD`
   formats, ranges; unknown fields rejected.
2. The orchestrator: the time zone, the window, the busy intervals and any
   replayed plan, using the planner's own rules. The doc path holds only the
   validated day, so there is no name to validate (#109 deleted
   `validate_assignee` and the lowercase rule).
3. The contracts check again on the way out (`CreateEvent`'s title and time
   rules, the storage path rule). Our input always passes, so a failure there
   is a bug in this service (`internal_error`).

A problem found in stages 1 or 2 is reported as its own step, `validate`,
so the response shows the request never reached the planner.

**How implementations are selected.** `TRELLO_CONNECTOR`,
`GOOGLE_CALENDAR_CONNECTOR` and `DROPBOX_CONNECTOR` each name a
`module:attr`. At startup, `config.py` imports the module and
`connections/connector.py` (`load_connectors`) builds each connector once
and checks that it is a `Connector` for that provider. No provider is built
at startup: each request builds the caller's own from their connection
([Provider connections](#provider-connections)). The fake connectors are
selected through the same variables, so tests and the disposable service
exercise the same path.

**How credentials stay out of the repository.** Credentials exist only as
environment variables and one mounted secret file:

- Locally they are exported in the shell or kept in `~/.config/ospsd-team4/`.
  In production they are in the Render environment group
  `ospsd-team4-product-secrets`, entered by hand, with the Google token as
  a secret file mounted at `/etc/secrets/`.
- Terraform links the environment group by ID only, so state holds no
  values. For the same reason the state database is created by hand and
  its URL (which contains its password) is entered in the environment
  group as `STATE_DB_URL`, rather than managed by Terraform.
- `.gitignore` catches stray token and client-secret files. `.dockerignore`
  keeps every `*.json` and `.env` out of the image, and `disposable_env.sh`
  fails the release if a credential file is found in it.
- Startup errors name the variable, never its value.

**Rules that hold even when a dependency fails:**

1. No provider text reaches a caller or a log.
2. Every failure names its step and uses an HW1 code and status.
3. Steps fail fast: nothing runs after the failed step, and the doc is
   written only after every event exists.
4. `created` lists only events known to exist.
5. An uncertain write is never retried automatically, and is reported with
   `may_have_applied: true`.
6. Invalid input never reaches a provider.
7. Bad configuration, a connector that cannot be built, a shared
   developer credential, or an unreachable state database stops startup. The service never serves requests
   half-configured.
8. A run without `replay` books nothing if the doc for its user and day
   exists, or if storage cannot say whether it does. The check is in the
   user's own storage, so another user's doc never blocks it.
9. Only a run whose every other step succeeded saves a plan, and a plan is
   saved whole or not at all.
10. Nothing is booked, written or saved without `confirm: true`, and a
    confirmed request books only a plan equal to its `approved_plan` (or,
    on replay, its `replay.plan`, which must name at least one booked
    event unless it has no blocks) (#90). A confirm also needs its own,
    unused, unexpired approval, and a replay the connections of the run it
    resumes (#116).
11. Identity comes only from the session (#109). No request field names a
    user (`assignee` is a 422), every state key is the session's `user_id`,
    and each operation builds the caller's own providers from their own
    connections; there is no fallback to anyone else's.
12. One write operation per user at a time, across instances: a focus-day
    confirm or replay, or a progress confirm, holds the user's write lock, and
    a second one gets 409 `request_in_progress` before any provider call.
13. Issue-status shows an issue only when the caller's own tracker list
    does, and answers an invisible issue exactly as a nonexistent one without
    reading the store.
    A test lists every route and fails if one is neither public nor behind
    `current_user` (`tests/test_routes_protected.py`).

## Level 4.2 agent threat model

| Threat | Enforcement | Residual risk |
| --- | --- | --- |
| Tracker text instructs the model to write or share data | Fixed preview-only tools, strict arguments, link stripping, and explicit session-bound approval | Untrusted text can still influence a valid preview or the model's answer. |
| A caller supplies another user's issue or approval ID | Caller-visible tracker lookup, session-scoped context, and product approval ownership checks | Issue Status intentionally shows plan information for caller-visible issues. |
| An answer replays instructions or exposes credentials | Code-built history summaries and sensitive-pattern redaction. Product credentials stay off the model request. | Filters and model refusals are imperfect. User questions can contain sensitive data. |
| A caller alters a reviewed plan or retries a write | The product verifies the canonical hash, connections, expiry, and single use before writing | Caller-supplied replay is subject to connection and title checks. Its full payload is not bound to the original approval. |
| A run floods tools or continues after a pause | Bounded turns, calls, time and input, with fresh PostgreSQL-backed control checks | An admitted operation can finish. A compromised agent retains the forwarded token's ordinary product authority. |

See the [enforcement map and evaluation](AGENT_SECURITY.md#evaluation).

## Hardening (#117)

### Rate limits

Fixed one-minute windows counted in the shared `rate_limits` table
(migration 5), one `INSERT ... ON CONFLICT DO UPDATE ... RETURNING count`
per check, so N instances share one count. Keys: `ip:<ip>:auth` (20),
`session:<id>:refresh` (10; unknown tokens count under the IP key),
`user:<id>:api` (120, applied in `current_user` to every `/v1/*` request),
`user:<id>:write` (20, applied in `write_user` to `POST /v1/focus-day`,
`POST /v1/progress` (proposals and confirms alike, so a booking costs two),
`POST /v1/connections/{provider}` and `DELETE /v1/connections/{provider}`).
Every check runs before any provider call or state
write. Over the limit: 429 `rate_limited` with `Retry-After`. Rows older than
an hour are deleted at startup and on 1% of checks.

**Fail closed / fail open.** If the counter query fails, `/auth/*` and write
routes get 503 (no session or write happens); reads are allowed and
`rate_limit_unavailable` is logged.

### Client IP

uvicorn runs with `--proxy-headers --forwarded-allow-ips
"$FORWARDED_ALLOW_IPS"` (image default `10.0.0.0/8`, Render's private
network). uvicorn then takes the rightmost `X-Forwarded-For` entry that is
not a trusted proxy, which a client cannot spoof. `*` must not be used: it
takes the leftmost entry, which the client controls. **Trust assumption, not
yet verified:** Render's docs do not say which address its proxy connects
from or how it builds `X-Forwarded-For`. Verify after deploying by signing
in and comparing the `client_ip` of the `sign_in` security event with your
public IP.

### Request limits and headers

Bodies over 64 KiB get 413 and query strings over 2 KiB get 414, both
before parsing (`hardening.py`). `/auth/*` and `/v1/*` responses carry HSTS,
`Cache-Control: no-store` and `nosniff`. HTML pages also get `CSP: default-src
'none'; style-src 'unsafe-inline'`, and `/auth/*` responses get
`Referrer-Policy: no-referrer`. Every HTML page escapes interpolated values
(`pages.py`). With `ENVIRONMENT=production` (the default) there are no API
docs, and there are no administrative routes.

### Security event log

Logger `ospsd_team4_product.security` (`security_log.py`): `event`, `actor`
(user ID or `anonymous`), `action`, `outcome` (`success`/`denied`/`failed`),
`reason`, `trace_id` (from `traceparent` or new), and `client_ip` for sign-in
events only. Never tokens, codes, verifiers, `state`, emails, display names
or provider text. Events emitted today: `sign_in`, `sign_in_failed`,
`token_exchange_failed`, `session_refreshed`, `refresh_reuse_detected`,
`sign_out`, `sign_out_all`, `rate_limited`. Defined for later issues:
`connect_*`, `disconnect`, `reconnect_required` (#111),
`access_denied_cross_user` (#109), `display_name_changed`, `account_deleted`,
`account_delete_clerk_failed` (#110). The product has no OpenTelemetry
exporter, so records go through standard logging (stdout).

## Account lifecycle and data removal

The account endpoints (`GET`, `PATCH`, `DELETE /v1/me`, #110) act only on
the caller's own account: no route takes a user ID, and the request bodies
reject unknown fields (`tests/auth/test_account.py`).

**Proof of control and recent authentication.** Changing the display name
and deleting the account need a valid session *and* a sign-in with Clerk
(Google) in the last 15 minutes: the session's `authenticated_at`, set when
the user signed in and kept by every refresh. A stolen refresh token can
therefore keep a session alive, but cannot rename or delete the account.
An older sign-in gets 403 `reauthentication_required`; the terminal signs in
again and retries.

**Display name.** 1 to 40 characters after trimming, no control characters
(Unicode `C*`), not unique. It is read from `users` whenever it is shown, so
a change is visible at once everywhere it appears (#109 shows it as the
issue-status `owner`). Logs carry the user ID, never the name.

**What deleting an account removes** (`DELETE /v1/me` with `{"confirm":
true}`; #106, decision 12), in this order:

1. Each provider connection (Trello, Google Calendar, Dropbox): the row is
   deleted first, so no new work can use it, then the token is revoked at
   the provider, best effort. A failed revoke is logged
   (`account_delete_revoke_failed`) and the deletion continues; the user can
   also remove the app's access in the provider's own account settings.
2. In one database transaction, every row of the user in every table of
   `schema.USER_DATA_TABLES` (today pending connects, connections, the
   plans the user booked with their blocks, login codes and sessions; then
   remaining work, progress log and pending approvals as #109 and #116 key
   them by user), then the `users` row.
   Every session goes with it, so all the user's devices are signed out. A
   Postgres test checks that every table referencing `users` is in the list.
3. The Clerk user. If Clerk cannot be reached, the local deletion still
   stands, and `account_delete_clerk_failed` names the Clerk user ID so an
   operator can delete it by hand.

Clerk is deleted last on purpose: had it gone first and the local deletion
then failed, the user could no longer sign in to retry. Deleting releases
all the user's claims: once #109 keys plans by user, their issues no longer
show them as owner in issue-status (`no_approved_plan`). Until then, only
plans booked since #111 (`approved_plans.user_id`) are removed; older plans
have no user and stay. There is no soft delete and nothing is kept for later.

**What stays.** Calendar events and standup docs the service created are in
the user's *own* Google Calendar and Dropbox App Folder, not in this
service, so they stay there; the user removes them with those apps. Server
logs keep the user's ID (never their name, email or tokens) for their usual
retention. Pending sign-ins (`auth_requests`) hold no user and expire after
10 minutes.

**Recovery paths.**

- **Sign-in recovery** (a forgotten password, a locked Google account) is
  delegated to Google's own account recovery: this service and Clerk hold no
  password.
- **Lost device:** sign in on another device and use "Sign out everywhere"
  (`POST /auth/logout-all`), which revokes every session, including the lost
  device's.
- **Every device lost:** sign in again on a new device (a new sign-in needs
  only the Google account), then "Sign out everywhere".
- **Deleted account:** signing in again with the same Google account creates
  a brand-new, empty account with a new ID. Nothing from the deleted account
  comes back.

## 4.3 Failure modes

Every failure response has the body described in
[ERRORS.md](ERRORS.md#error-body-of-post-v1focus-day): the failed step, an
HW1 code and status, `retryable`, `may_have_applied`, and the `plan` and
`created` known so far. `status` is `partial` if any event exists, otherwise
`failed`. "Replay" below means sending the same request with
`"confirm": true` and `replay: {plan, created, connection_ids}` copied from
the response (`connection_ids` is the response's top-level field).
Rows from "Same request sent again" down describe the confirm call; a
failure of a read step during the proposal has the same body.

| Case | HTTP, status | What exists afterwards | What the caller should do | Test |
| --- | --- | --- | --- | --- |
| Invalid input (bad zone, window, busy interval, a field the request does not have such as `assignee`, or replay plan) | 422 `invalid_input`, `failed`, step `validate` | Nothing: rejected before any provider call | Fix the field named in `error.details` | `test_invalid_input_is_rejected_before_any_call`, `test_invalid_replay_is_rejected_before_any_call` |
| `confirm: true` without `approved_plan` or `approval_id`, `replay` without `confirm: true`, `approved_plan` or `approval_id` without `confirm: true` or together with `replay`, or a `confirm` that is not a JSON boolean | 422 `invalid_input`, `failed`, step `validate`, detail on `approved_plan`, `approval_id` or `confirm` (#90, #116) | Nothing | Send the proposal's plan as `approved_plan` and its `approval_id` with `confirm: true` | `test_confirm_without_approved_plan_is_rejected`, `test_replay_without_confirm_is_rejected`, `test_invalid_approval_fields_are_rejected`, `test_a_confirm_needs_its_approval_id` |
| A confirm whose `approval_id` is another user's, random, used, cancelled (sign-out, sign-out everywhere, any disconnect) (#116) | 404 `not_found`, `failed`, step `validate`: `This approval does not exist or was cancelled`, the same body for every one of those | Nothing: no provider is called | Propose again | `test_another_users_approval_is_a_404_identical_to_a_random_one`, `test_control_confirming_twice_with_the_same_approval_is_a_404`, `test_signing_out_cancels_that_sessions_approvals`, `test_signing_out_of_one_session_leaves_the_others_and_logout_all_cancels_all`, `test_disconnecting_any_provider_cancels_the_approvals` |
| A confirm after the approval's 30 minutes (#116) | 412 `precondition_failed`, step `validate`: `This approval expired; propose again` | Nothing | Propose again | `test_an_expired_approval_is_a_412_and_books_nothing` |
| A confirm after a provider was reconnected since the proposal, or a replay after a provider was disconnected or reconnected since the run (#116) | 412 `precondition_failed`, step `validate`: `Your connections changed since you reviewed this plan` (replay: `Your connections changed since this run; propose the day again`) | Nothing: no provider is called | Propose the day again | `test_reconnecting_changes_the_connections_and_is_a_412`, `test_a_replay_after_disconnecting_and_reconnecting_dropbox_is_a_412` |
| A confirm that differs from its proposal (an edited `approved_plan`, `day` or other field) (#116) | 412 `precondition_failed`, step `validate`: `The request changed since you reviewed this plan` | Nothing; the approval is kept | Confirm the proposal as it was, or propose again | `test_an_edited_approved_plan_is_rejected`, `test_a_confirm_that_differs_from_the_proposal_is_a_412_and_keeps_the_approval` |
| The approval cannot be saved (proposal) or checked (confirm) because the state store fails (#116) | 500 `internal_error`, retryable, step `plan` (focus-day proposal) or `validate` | Nothing | Send the request again | `test_a_proposal_that_cannot_save_its_approval_fails_retryably`, `test_a_confirm_that_cannot_check_its_approval_changes_nothing` |
| Proposal (no `confirm`) | 200, `proposed` | Nothing: no event, doc or saved plan | Show the plan; confirm it to book | `test_a_request_without_confirm_is_a_proposal`, `test_a_proposal_books_writes_and_saves_nothing` |
| The plan changed between proposal and confirm (an issue added or closed on the tracker) | 412 `precondition_failed`, `failed`, step `plan`, not retryable (#90) | Nothing: checked before the first write. The approval was used up. The body's `plan` is the new plan | Show the new plan, propose again, and confirm that proposal if the owner approves it | `test_an_issue_added_after_the_proposal_is_rejected`, `test_the_plan_in_a_412_can_be_reviewed_and_confirmed` |
| Same request sent again without `replay` after a run that wrote its doc (for example after a timeout or a lost response), or a new proposal for that day | 412 `precondition_failed`, `failed`, step `check_doc`, not retryable | Nothing new: no tracker read, no event, the earlier doc untouched | Replay with the earlier response, or remove the earlier events and doc by hand to plan the day again | `test_same_request_again_is_rejected_before_any_event`, `test_proposing_a_booked_day_is_rejected`, `test_a_doc_written_by_anyone_stops_the_run` |
| Same request sent again without `replay` after a run that failed before writing its doc | 200 `ok` (not caught: there is no doc to find) | A second set of events for the blocks the first run booked | Replay instead; if it was sent anyway, remove the duplicate events by hand | Known gap, documented in ERRORS.md |
| Two confirms by the same user at the same time (#109) | 409 `request_in_progress`, `failed`, step `validate`, `retryable: true` for the second | The first run's events, doc and plan only: the second never reached a provider | Wait for the first to finish, then retry (or replay it) | `test_two_simultaneous_confirms_by_A_one_succeeds_and_one_is_request_in_progress` |
| Storage fails during `check_doc` | Storage's code (for example 502 `provider_error`, retryable), `failed`, step `check_doc`, `may_have_applied: false` | Nothing: fails closed, before the tracker or calendar are called | Retry the same request later if `retryable` | `test_doc_check_failure_books_nothing`, `test_check_failures_are_reads_that_applied_nothing` |
| 100 or more issues in the list | 200, `ok`, `issues_truncated: true` | Only the 100 newest issues are planned (`list_issues(limit=MAX_LIST_LIMIT)`, newest first). Older ones are in neither `blocks` nor `unscheduled`. Exactly 100 also sets the flag: the contract cannot tell it from more | Close or move issues so the list is under 100 | `test_more_than_100_issues_plans_the_newest_100_and_says_so`, `test_a_full_page_is_reported_as_truncated` |
| Another user planned a listed issue within `CLAIM_WINDOW_DAYS` of the request day | 200, `skipped_issues` lists it with the owner's display name and day | The issue is in neither `blocks` nor `unscheduled`. A confirm that was approved before the claim gets 412 `plan_changed` | Work on something else, ask the owner, or wait for the window to lapse. No override | `test_an_issue_another_user_planned_recently_is_skipped`, `test_confirm_after_another_user_claims_an_issue_is_rejected` |
| The claim lookup fails because the state store fails | 500 `internal_error`, retryable, `failed`, step `plan` | Nothing | Send the request again | `test_a_store_failure_in_the_claim_lookup_fails_the_plan_step` |
| Unauthenticated caller | 401 `unauthenticated` | Nothing: refused before any provider or the store is touched | Sign in, then retry with the access token | `test_each_protected_route_returns_401_unauthenticated_with_no_credential` |
| A connection the operation needs is missing, expired or revoked | 409 `reconnect_required`, `failed`, step `validate` (`find_issue` for issue-status) | Nothing: no provider is called | Connect the provider again, then retry | `test_with_As_calendar_needing_a_reconnect_confirm_is_409_on_validate_and_nothing_is_called` |
| Tracker fails | Tracker's code (for example 502 `provider_error`, retryable), `failed`, step `list_issues` | Nothing | Retry the same request later if `retryable` | `test_tracker_failure`, `test_unexpected_tracker_exception_does_not_leak` |
| Partial fit: some issues do not fit | 200, `ok` | All fitting blocks booked, doc written; the rest in `plan.unscheduled` with `no_free_slot` | Nothing; not an error | `test_partial_fit_is_a_success` |
| Calendar fails on the first block | 502 `provider_error` (or another mapped code), `failed`, step `create_events` | No events, no doc | Replay if `retryable` | Same path as the next row with an empty `created`; `status` is `failed` because no event exists |
| Calendar fails on block k of n | 502 `provider_error`, `partial` | Blocks 1 to k-1 booked and in `created`; no doc | Replay: existing events are kept, only the missing ones are created, then the doc is written. If k is 1, `created` is empty and nothing was booked: confirm again instead | `test_calendar_failure_on_block_two_of_three`, `test_replay_after_a_calendar_failure_creates_only_the_missing_events`, `test_a_run_that_booked_nothing_is_confirmed_again_not_replayed` |
| Uncertain create | 502 `provider_error`, `may_have_applied: true`, not retryable | Events before it in `created`; this one may exist with no known ID | Check the calendar first. Replaying anyway can create a duplicate | `test_uncertain_create_is_reported_and_not_retried` |
| Calendar grant revoked or expired (Google rejects the user's refresh token, or team5-calendar reports `PROVIDER_UNAVAILABLE`, retryable=False) | 409 `reconnect_required` (`details.provider: google_calendar`) on the failing step (`create_events`, or `mark_blocks_done` for progress); `created` lists only the events that exist. The connection is marked `reconnect_required` and its tokens dropped | Events booked before the failure stay | The user reconnects (`POST /v1/connections/google_calendar`), then replays, or confirms again if `created` is empty. A temporary Google outage (`retryable=True`) is a retryable `provider_error` and leaves the connection `active` | `test_revoked_calendar_grant_needs_a_reconnect`, `test_ac7_ac9_a_revoked_grant_during_create_events_is_409_reconnect_required`, `test_ac6_a_revoked_refresh_token_needs_a_reconnect_and_calls_no_calendar`, `test_ac8_a_retryable_calendar_outage_keeps_the_connection` |
| Doc write fails after all events exist | Storage's code (for example 502 `provider_error`, `retryable: true`), `partial`, step `write_standup_doc` | Every event booked and in `created`; no doc, or possibly the doc (`may_have_applied`), which is harmless because rewriting it gives the same bytes | Replay: every event is confirmed with `get`, none recreated, and only the doc is written | `test_doc_failure_after_events_is_partial`, `test_replay_after_a_doc_failure_only_writes_the_doc` |
| ~~Doc folder missing (the operator has not created it)~~ | Retired by #114 (was 503 `service_not_configured`). The doc is at the root of the user's own App Folder, which always exists, so the failure cannot happen and `storage_doc_folder_missing` was removed | None | None: no operator step | Root writes: `test_no_doc_folder_is_needed`, `test_no_doc_folder_is_needed_and_none_is_created` |
| Dropbox rejects the user's token while the doc is checked or written (revoked, or expired between the refresh check and the call) | 409 `reconnect_required`, `details {provider: dropbox, reason}`, step `check_doc` (`failed`, no events) or `write_standup_doc` (`partial`: every event booked is in `created`), `may_have_applied: false` | The connection is marked `reconnect_required` and its tokens deleted, so the next request fails fast; other users unaffected | The user reconnects Dropbox (`POST /v1/connections/dropbox`), then replays | `test_an_auth_error_while_writing_the_doc_is_a_partial_409_reconnect`, `test_an_auth_error_while_checking_the_doc_fails_before_any_event`, `test_a_rejected_token_during_the_doc_write_is_a_partial_409`; control: `test_a_denied_path_is_still_access_denied_and_does_not_mark_the_connection` |
| Doc write fails with no events (empty plan) | Storage's code, `failed` | Nothing | Replay or retry | `test_storage_failure_with_no_events_is_failed` |
| Any step before `save_plan` fails | That step's error | No plan saved for the day (an earlier saved plan is kept) | As in that step's row; a successful replay saves the plan | `test_partial_run_saves_nothing`, `test_failed_run_saves_nothing`, `test_successful_replay_saves_the_plan` |
| Saving the plan fails (database down or unreachable) | 500 `internal_error`, `retryable: true`, `may_have_applied: false`, step `save_plan`; `partial` if any event exists | Every event booked and the doc written; no plan saved (the save is one transaction) | Replay: events are confirmed with `get`, none recreated, the doc is rewritten and the plan saved | `test_save_failure_is_a_retryable_internal_error`, `test_replay_after_a_save_failure_saves_without_new_events` |
| Replay, recorded events all exist | 200, `ok` | No new events; doc rewritten with the same bytes | Nothing | `test_replay_skips_events_that_exist`; live in the evidence |
| Replay after an event was deleted (NOT_FOUND) | 200, `ok` | That event recreated with a new ID in `created`; others unchanged | Keep the new response | `test_replay_recreates_an_event_that_was_not_found`; live in the evidence |
| Replay, but `get` itself fails | The calendar's code, step `create_events` | Unchanged; nothing created after the failed check | Replay again later | `test_replay_stops_when_an_event_cannot_be_checked` |
| Bad configuration (missing or malformed `*_CONNECTOR`, bad `TOKEN_ENCRYPTION_KEYS`, a shared developer credential set, bad default) | Service does not start | No service: logs `startup_config_invalid` naming the variable, exits | Operator fixes the variable; the release's disposable check catches this before deploy | `test_startup_fails_on_bad_config`, `test_config.py`, `disposable_env.sh` |
| A connector cannot be built (for example missing OAuth client credentials) | Service does not start | As above, naming the provider | Operator sets the credentials in the Render environment group | `test_startup_fails_when_a_connector_cannot_be_built` |
| A user's connection is missing, expired or revoked | That user's operations | 409 `reconnect_required` before any provider call; other users unaffected | The user reconnects (`POST /v1/connections/{provider}`) | `tests/connections/test_endpoints.py`, `test_refresh_and_storage.py` |
| `STATE_DB_URL` missing or not a `postgresql://` URL, or its database unreachable | Service does not start | As above, naming `STATE_DB_URL`; the URL is never printed | Operator sets the Internal Database URL in the environment group, or brings the database back (DEPLOYMENT.md, State database) | `test_startup_fails_on_bad_state_db_url`, `test_startup_fails_when_the_state_database_is_unreachable`, `disposable_env.sh` |
| A bug in this service | 500 `internal_error`, plain HW1 shape | Whatever ran before it | Report it; the log has the traceback | Handler in `main.py` |

Each failed request is logged as one JSON line (`event: focus_day_failed`)
with the step, code, HTTP status, flags, the number of created events and a
short internal cause, never the message, issue titles or provider text.

A rollback to an earlier release does not undo calendar events or docs a
faulty release created; they have to be removed by hand
([DEPLOYMENT.md, Roll back](DEPLOYMENT.md#roll-back)).

### Recovery and retry

There is no transaction across Trello, Google Calendar, Dropbox and
Postgres, so a confirm can stop part way. This section walks through one
partial failure: what is left behind, how a retry recognises the work that
already succeeded, and how the behaviour is checked.

**The failure.** A confirm of the three-block plan from the [request
trace](#request-trace), where the calendar fails on block 2 with a
retryable outage.

**The state left behind.**

| Where | State |
| --- | --- |
| Trello | Unchanged: focus-day only reads the tracker |
| Google Calendar | Event 1 exists. Events 2 and 3 do not |
| Dropbox | No standup doc: `write_standup_doc` runs only after every event exists |
| Postgres | No saved plan for the day: `save_plan` runs last. The approval was used up when the confirm started |
| Response (502) | `status: partial`, `failed_step: create_events`, `retryable: true`, `may_have_applied: false`; `created` = `{issue 1: event 1}`; `plan` and `connection_ids` of this run; `write_standup_doc` and `save_plan` `skipped` |

The response is the only record of the run. The calendar contract has no
idempotency key and cannot list events ([Caller-held
state](#caller-held-state)), so `created` is what lets a retry tell its own
events apart.

**How a retry recognises finished work.** The caller sends the same body
with `"confirm": true` and `replay: {plan, created, connection_ids}` copied
from the response:

1. `validate` checks that `replay.connection_ids` still equals the user's
   current connections. A disconnect or reconnect since the run is a 412,
   so a replay never books into another account. It also checks that the
   replayed plan is valid and that `created` names at least one booked
   event.
2. `check_doc`, `list_issues` and `plan` are `skipped`: the replay reuses
   the plan it was sent ([Replay, not recompute](#replay-not-recompute)),
   so a tracker change since the run cannot move or duplicate a block.
3. `create_events` walks the blocks in order (`orchestrator._create_events`).
   A block with an event ID in `created` is checked with the calendar's
   `get`. If it exists, it is kept and not created again (event 1). If it
   is `NOT_FOUND` (deleted by hand), it is dropped from `created` and
   created again. If the check itself fails, the replay stops there. A
   block with no event ID is created (events 2 and 3).
4. `write_standup_doc` upserts the doc. The bytes depend only on the plan,
   so writing it twice gives the same file.
5. `save_plan` replaces the day's plan in one transaction, so repeating it
   is safe.

Each step is therefore safe to repeat given `created`. The same replay
finishes the other partial failures: a doc write that failed after every
event exists (every event is kept and only the doc is written), and a
`save_plan` that failed (no event is created, the doc is rewritten, and
the plan is saved).

**Effects that make a retry uncertain.**

- An uncertain `create` (for example a timeout after the request was sent)
  is `may_have_applied: true` and `retryable: false`. The event may exist
  without being in `created`, so a replay could duplicate it. The caller
  checks the calendar first.
- A doc write can also be `may_have_applied`. That is harmless, since
  rewriting it gives the same bytes.
- Sending the request again *without* `replay` is not a retry. If the doc
  exists, `check_doc` stops it with 412 before anything is booked. If the
  failed run never wrote its doc, it books a second set of events (a known
  gap, in 4.3 and Known limitations).
- A `created` that is empty means nothing was booked. The caller confirms
  again instead of replaying.

**How the behaviour is checked.**

| Kind of evidence | What it is good for | Where |
| --- | --- | --- |
| Controlled behaviour, automated | Making a provider fail at an exact point (block k of n, the doc write, the save, an uncertain create, a failed `get`), repeatably, and checking the error body, the provider state and the replay. Runs in CI with no credentials | `tests/test_focus_day.py`: `test_calendar_failure_on_block_two_of_three`, `test_replay_after_a_calendar_failure_creates_only_the_missing_events`, `test_doc_failure_after_events_is_partial`, `test_replay_after_a_doc_failure_only_writes_the_doc`, `test_save_failure_is_a_retryable_internal_error`, `test_replay_after_a_save_failure_saves_without_new_events`, `test_uncertain_create_is_reported_and_not_retried`, `test_replay_stops_when_an_event_cannot_be_checked` |
| Controlled behaviour through a running service | Showing the same failure end to end over HTTP, with the real tracker and storage, by swapping only the calendar by configuration | [evidence/calendar-failure.md](evidence/calendar-failure.md): the outage calendar fails on its second `create`; the replay created only the missing events |
| Real providers | Confirming what the fakes only assume: that Google's `get` returns `NOT_FOUND` for a deleted event, and that Dropbox accepts rewriting the doc with the same bytes. A real provider cannot be made to fail on demand, so these runs check the replay, not the failure | [evidence/focus-day-live.md](evidence/focus-day-live.md): a replay changed nothing, and a replay after deleting one event by hand recreated only that one. [evidence/storage-swap.md](evidence/storage-swap.md): a replay rewrote the doc and Dropbox kept a single revision |

After a change to the workflow, rerun the automated tests above, and
repeat the live replay if the change touches an adapter or a provider
package.

### Trello OAuth 2.0 limitations

Threat-model notes for the Trello connection. None is a known exploit; each
is a place where Trello's behaviour is new or undocumented.

| Limitation | Effect | Mitigation |
| --- | --- | --- |
| Trello's OAuth 2.0 (3LO) is new (2026-09-15) and its documentation is inconsistent (two token URLs, no scope-to-endpoint mapping) | A documented default could be wrong | Each URL and scope is one named constant, and each was checked live on 2026-11-30 and 2026-12-01 ([evidence/trello-oauth.md](evidence/trello-oauth.md)): the token URL, bearer host and scopes held, and the second documented token URL answers 404 |
| `state` handling is undocumented | A callback could be forgeable if Trello dropped `state` | The service requires its own random, single-use, 10-minute `state` bound to the session, and PKCE S256, whatever Trello does |
| Revocation (`DELETE /1/tokens/{token}`) does not work for 3LO tokens: the live check got a 400 and the token kept working | A disconnected grant stays valid at Trello until the user removes it | The connection and its tokens are deleted first; a failed revoke tells the user to remove the app under Applications at `trello.com/u/<username>/account` |
| Refresh tokens rotate and last 90 days. Live, a used one was still accepted minutes later and refused the next day with 403 `unauthorized_client`; the documentation says a reuse "can be flagged as a breach" | Two requests refreshing with the same token could get the account flagged or lose the new token | One refresh per connection at a time under the shared row lock, the rotated token saved in the same transaction; a timeout or 5xx changes nothing, so the old token is retried; a rejected one (400, 401 or 403) marks the connection `reconnect_required` and deletes the tokens |
| Scope includes `write:board:trello` | The service may change any board the user can see, not only the chosen list | Needed: live, a card delete with only `read:board:trello` was a 403. The service writes only by deleting cards the user's own approved progress report marks done, on the chosen list; a 403 is reported as `access_denied` without marking the connection |
| Power-Up clients may only be authorized by members of the Power-Up's workspace (Trello's client configuration page) | A user outside that workspace cannot connect | Documented in [DEPLOYMENT.md](DEPLOYMENT.md#4-trello-the-oauth-20-client); the demo uses members of the owning workspace |
| A user chooses the list | A forged `list_id` could read another user's list | `PUT /v1/connections/trello/settings` accepts only a list in the caller's own `/lists` result (404 otherwise) and every read uses the caller's token, so Trello itself refuses a list the caller cannot see |
| Trello error bodies are provider text | Could leak into a response or log | They are never copied: only the status code is kept, and a scanning test checks every response and log |

## Known limitations and future work

- The service cannot see the calendar; overlap avoidance depends on `busy`
  (4.2). Use a provider read if the contract gains one.
- No delete: the service never removes events, so a plan that changes after
  booking needs manual cleanup. A replay keeps the original plan.
- A retry after an uncertain `create` books a duplicate if Google had accepted
  the event and the user did not delete it first
  ([evidence](evidence/calendar-lost-response.md), #190). Preventing it needs
  an idempotency key in the shared calendar contract.
- The tracker contract has no assignee, so an issue's owner is whoever
  planned it most recently; a product-side issue-to-user mapping is future
  work. Until then a plan is a time-limited claim
  ([A recent plan is a claim](#a-recent-plan-is-a-claim)); two simultaneous
  confirms of the same card can both book it.
- Block durations use `default_minutes`, adjusted by any stored remaining
  percentage. Independent per-issue time estimates are not supported,
  since the tracker contract has none.
- Progress recovery supports sequential retries of identical confirmations.
  Concurrent or conflicting progress reports are not guaranteed to be
  atomic across external providers.
- Team 5's Google app runs in Testing mode, whose refresh tokens can expire
  after 7 days. The token must be renewed before demos and grading.
  **Level 4.1 (#119): the service's own Google Calendar OAuth client had the
  same limit while its consent screen was in Testing.** Its consent screen
  has been **"In production" since 2026-12-01**, so refresh tokens issued
  from then on do not expire after 7 days, and any Google account can
  connect. Tokens issued before that date can still expire 7 days after
  they were issued (the next request is a 409 `reconnect_required`), so
  those connections must be reconnected (#158). The app is **unverified**: `calendar.events` is a
  sensitive scope and the team did not submit it for Google's review. Users
  therefore see Google's "unverified app" screen and continue with
  **Advanced → Go to …**, and at most 100 users can ever grant the scope
  (Google's lifetime user cap for unverified apps). Verification would
  remove both and is the path if the product grows past a course project
  ([DEPLOYMENT.md](DEPLOYMENT.md#google-calendar)).
- The storage contract has no folder operation and does not promise that
  `create` makes missing parent folders, so the doc is written at the root
  of the user's own storage (`/standup-<YYYY-MM-DD>.md`, #114), which always
  exists. The doc is therefore one per user and day (#109 removed
  `assignee`): a user who already has a doc for a day stops at `check_doc`
  unless the request replays.
- **Team 1's storage is per-user too, but its evidence is single-account.**
  `Team1DropboxConnector` builds `Team1DropboxStorage(client=...)` over the
  same per-user client as Team 3's, and the connector tests run both. The
  [storage-swap evidence](evidence/storage-swap.md), a live run of Team 1's
  package, predates #114: it used one account's environment credentials
  (`from_env`), which the product no longer reads.
- At most 100 issues are read per request, the newest first; when the
  limit is reached the response sets `issues_truncated`.
- The doc check catches a repeated request only once its doc exists: a
  repeat without `replay` of a run that failed before writing the doc can
  still book a day twice. (Two runs by one user at the same time are stopped
  by the per-user write lock.) A run record in storage (Team 3's alternative
  in 4.2) would close this gap.
- **Clerk development instance in production (#119).** The launch signs
  users in through the Clerk **development** instance
  ([evidence/clerk-setup.md](evidence/clerk-setup.md)), not a production
  instance, because a production instance needs a domain the team owns for
  Clerk's DNS records and the team decided on 2026-11-29 not to buy one
  (an `onrender.com` URL cannot hold them). Clerk intends development
  instances for development and testing, not for production traffic, so its
  usage limits and support for them can differ from a production instance's
  (check Clerk's current documentation before relying on them). On our side
  nothing changes: sessions, tokens and users are our own, and Clerk holds
  only the Google login. Consequences: a user's Clerk `sub` is
  instance-specific, so moving to a production instance later makes every
  existing user a new user, without their saved plans and connections; and
  every secret from this instance (`CLERK_CLIENT_SECRET`,
  `CLERK_SECRET_KEY`) is a development secret that must be replaced when the
  team moves. The steps are in
  [DEPLOYMENT.md](DEPLOYMENT.md#clerk-the-development-instance-on-purpose).
- A proposal cannot be edited before it is confirmed (#90): any change to
  `approved_plan` is a 412. Editing blocks in plain language is left to
  the Level 3 agent. Approval proves that the signed-in user's session was
  shown this plan (#116), not that a person read it.
- **Follow-up work: a failed agent request leaves the conversation in
  `thinking` and drops the pending preview.** Found in launch week
  ([LAUNCH_REPORT.md, Report progress](LAUNCH_REPORT.md#report-progress)):
  Team 3 had a progress preview waiting for approval, sent another
  question, and that question failed. The preview was gone, so no report
  was applied. Cause: `send_message` (`ospsd_team4_agent/main.py`) saves
  `phase = "thinking"` and `result = None` *before* the run starts, so a
  new question replaces any review that was waiting. It restores nothing
  when the run ends in an error. Only a limit stop (`AgentLimit`) saves an
  answer. Every other error leaves that saved state as it is: an invalid
  model response (returned as 502), a product HTTP error, a Gemini error or
  a timeout to the product. After that, **Resume conversation**
  shows "No proposal is ready. Ask again or cancel the pending request."
  until the user asks again.
  - **What is safe:** no write happens. A preview is only a proposal, and
    every write still needs an approval the product checks
    (`Approvals.take_focus_day` and `take_progress` in `approvals.py`).
    Nothing is lost on the provider side; the user asks again for a fresh
    preview.
  - **What it costs the user:** the approval they were about to give is
    lost without a message saying so, and the next question's error can
    look as if the whole session broke. In a key scenario (Report
    progress), that is where a launch user stopped.
  - **The fix we would make with more time:** keep a waiting review when a
    new question fails. Wrap the run in `try`/`except` (or `finally`) that,
    on any error, writes the previous `phase` and `result` back unless the
    conversation's revision changed. Also return the error as an answer
    ("That request failed: … Your earlier preview is still waiting"), not
    only an HTTP status. Add a scripted-model test: preview, then a failing
    question, then **Resume** still shows the preview and **Approve** works.
  - **Why it is not fixed for this release:** the team found it from the
    launch-week database on the last day of the window. We gave priority to
    the fixes users reported directly (#199, #200, #202, #207). We accept
    the cost above because no change is ever applied without approval. The
    user can recover by asking again.
- **Possible follow-up, Google refresh tokens (#113):** reconnecting the
  same Google account keeps the stored refresh token (Provider connections,
  Reconnect). One case is left: after `invalid_grant` the stored tokens are
  deleted, so there is nothing to keep, and if Google still holds the grant
  (a Testing-mode refresh token expiring after 7 days, above) the next
  consent may again return no refresh token. If that happens, the Google
  connector can ask for `access_type=offline&prompt=consent` on every
  connect, so Google always returns a refresh token. The cost is the
  consent screen on every connect.
- **The free state database is temporary.** Render's free Postgres
  [expires 30 days after creation](https://render.com/docs/free), and is
  deleted after a further 14-day grace period unless it is upgraded to a
  paid plan. A workspace may have only one free database at a time; it has
  1 GB of storage, no backups and no managed connection pooling
  ([Render: Deploy for Free](https://render.com/docs/free), checked
  2026-11-23). Recreating it loses every saved plan, remaining share and
  log entry (DEPLOYMENT.md, State database). Render may change these
  terms, so check that page before relying on them.
- **The deployment runs one instance.** Render's free web plan runs a
  single instance, so N > 1 is shown locally (`docker-compose.yml`,
  `tests/test_multi_instance.py`) rather than on Render.
- The disposable service uses the in-memory state store
  (`STATE_DB_URL=memory://`), since the one free database is production's.
  Its state is lost on restart and is not shared between instances.

## What changed during implementation

Changes from the first plan, in the order they merged. The sections linked
hold the full reasoning.

| Merged | What changed | Why | Link |
| --- | --- | --- | --- |
| 2026-11-25 | The state store was planned as SQLite inside the service; it is a Postgres database every instance shares (`STATE_DB_URL`) | The product must run as N >= 1 instances, so a plan saved on one must be readable on another, and Render's free filesystem is wiped on each redeploy ([State store](#state-store)) | [#85](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/85), [PR #94](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/94) |
| 2026-11-29 | The Level 2 interface was planned as a CLI; it is a Textual TUI (`focus-day`) | Users stay in the terminal, a focus day reads best as a timeline, and a form is easier to fill in than many flags | [#88](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/88), [PR #95](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/95) |
| 2026-11-29 | `POST /v1/focus-day` stopped booking in one call: it proposes, then books only on `confirm: true` with the `approved_plan` | The RFD requires the owner to approve the plan before anything is created, for every client ([Propose, then confirm](#propose-then-confirm)) | [#90](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/90), [PR #100](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/100) |
| 2026-12-01 | The doc moved from `/standups/<day>/<name>.md` to `/standup-<day>.md` at the root of each user's Dropbox App Folder | The storage contract does not promise to create folders, and each user now has their own App Folder | [#114](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/114), [PR #135](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/135) |
| 2026-12-01 | The `assignee` field was removed; every operation acts for the session's user (`current_user`) | A name in the body let any caller act as anyone; the user now comes from the session | [#109](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/109), [PR #138](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/138) |
| 2026-12-01 | Approvals became server-side `pending_approvals` rows returned as `approval_id`, reversing #90's choice of no server state (#90's plan comparison still runs) | Level 4.1 tests another user's approval ID, and sign-out or a disconnect must cancel pending approvals ([Approvals](#approvals-116)) | [#116](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/116), [PR #145](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/145) |
| 2026-12-02 | The agent's history keeps only the user's questions and code-built summaries, not the model's answers; tool results are labeled `untrusted_data` | A tracker title the model repeated would otherwise be saved and replayed on every later turn ([History replay](AGENT_SECURITY.md#history-replay)) | [#149](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/149), [PR #154](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/154) |
| 2026-12-02 | An agent kill switch with per-tool flags, in the Postgres `agent_controls` table | Every instance must see the same flags without a restart ([Kill switch](AGENT_SECURITY.md#kill-switch)) | [#150](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/150), [PR #168](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/168) |

## Design review

**Where.** [PR #72](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/72)
(merged 2026-11-18) holds the review of the first version of this document.

- **Another team:** ashik-ece, for Team 3, the maintainers of the Dropbox
  implementation we call through `cloud-storage-api`. Seven inline comments
  and a summary.
- **Within Team 4:** TurkiAlmejhed approved PR #72, and reviewed and
  approved each follow-up pull request below (#78, #79, #81).

**What the reviewers examined.** Team 3 read the document as someone who
had not seen our code. They checked the request trace, the boundaries
table, the failure-mode table (4.3) and the tests each row cites. They
compared `adapters/storage.py`'s error mapping with the 4.3 rows. They also
tested two behaviours the design relied on against their implementation
on real Dropbox: `create` making missing parent folders, and
case-insensitive paths.

**How each comment was resolved.** Every comment that asked for a change
became an issue, F1 to F7, and was implemented:

| ID | Comment | What we did | Issue, PR | Status |
| --- | --- | --- | --- | --- |
| F1 | Assignee case on Dropbox: `Tyler` and `tyler` overwrite each other's doc | `validate_assignee` accepted only lowercase, so every storage provider behaves the same | [#74](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/74), [#78](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/78) | Done; later superseded by #109: the doc path has no name |
| F2 | Parent folders aren't part of the storage contract | Stopped relying on `create` making folders: a flat path in one folder made at setup, a missing folder reported as `service_not_configured` | #74, #78 | Done; since #114 the doc is at the root of each user's App Folder, so no folder exists to miss |
| F3 | Invalid input is reported as step `plan`, while 4.1 calls it "validate" | Invalid input is now its own first step, `validate` | #74, #78 | Done |
| F4 | `retryable: false` on doc-write errors contradicts "Replay" in 4.3 | Storage errors in `write_standup_doc` are `retryable: true`, since rewriting the doc gives the same bytes | [#75](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/75), [#79](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/79) | Done |
| F5 | Case to add: the same request sent again without `replay` books twice | New step `check_doc`: a run without `replay` returns 412 if the day's doc exists | [#76](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/76), [#81](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/81) | Done; the remaining gap is in [Known limitations](#known-limitations-and-future-work) |
| F6 | Case to add: more than 100 issues are dropped silently | `issues_truncated` reports when the tracker returned its maximum | #76, #81 | Done |
| F7 | Case to add: no caller authentication | Sign-in, and a session required on every operation | [#107](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/107), [#109](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/109) | Done |

**Suggestions we did not adopt, and why.**

- **Keep a run record in storage** (`/standup-<day>.run.json`, written
  before the first event and after each one) so a caller that lost the
  response could still replay. We kept caller-held replay state and listed
  this as an alternative under [Caller-held state](#caller-held-state). It
  costs a storage write per event, and a storage outage would then stop
  booking, not just the doc. `check_doc` (F5) and the per-user write lock
  now catch a repeated request once its doc exists, and two runs at the
  same time. The case left, a repeat without `replay` of a run that failed
  before writing its doc, is listed in Known limitations. We would revisit
  this if callers report lost responses.
- **Open an issue on the shared calendar contract asking for a list or
  free/busy operation.** Not opened. The service works within the contract
  as it is, by trusting the caller's `busy` intervals
  ([Caller-supplied `busy`](#caller-supplied-busy)), which keeps the
  calendar swappable by configuration. The decision's "Revisit when" names
  this contract change.

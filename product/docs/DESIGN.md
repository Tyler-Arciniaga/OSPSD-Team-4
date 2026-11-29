# Focus Day Product Service: Technical Design

#### Team 4

#### Tyler, Chan, Turki, Vanchi, Joseph

#### Reviewers: Team 3 (ashik-ece)

#### Status: Implemented (HW3 Milestone 1); review follow-ups F1 to F6 implemented, F7 in progress as Level 4.1 ([Level 4.1: Security](#level-41-security), [#106](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/106))

#### Last Update Date: 11/29/2026

#### Relevant Links

- Errors, in full: [ERRORS.md](ERRORS.md)
- Deployment and the human-only setup: [DEPLOYMENT.md](DEPLOYMENT.md)
- Getting started (signing in and connecting providers): [GETTING_STARTED.md](GETTING_STARTED.md)
- Evidence:
  - [Partner package installs](evidence/partner-installs.md)
  - [Dropbox live round trip](evidence/dropbox-roundtrip.md)
  - [Live focus-day run with all three real providers](evidence/focus-day-live.md)
- Contracts consumed:
  - [`issue-tracker-contract-v1.1.0`](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/tree/issue-tracker-contract-v1.1.0/contract) (ours)
  - [`calendar-contract` `v0.1.0`](https://github.com/Airbus-A330/OSPSD-Calendar/tree/v0.1.0)
  - [`cloud-storage-api` `0.3.1`](https://github.com/Dayana20/ospsd26-cloud-storage/tree/0.3.1/src/cloud_storage_api)

---

## Overview

`ospsd-team4-product` is a separate service, in the same repository as our
HW2 issue service, with two operations. `GET /v1/issue-status` answers a
question about one issue ([Issue status](#issue-status)).
`POST /v1/focus-day`, given an assignee, a day and the times they are busy:

1. checks that no standup doc exists yet for that assignee and day, so the
   same request sent twice does not book the day twice (F5),
2. reads the issues in our tracker (our Trello implementation),
3. plans one focus block per issue in the available free time,
4. books each block in a calendar (i.e. Team 5's Google Calendar implementation),
5. writes a standup doc listing the plan to cloud storage (i.e. Team 3's Dropbox
   implementation),
6. saves the booked plan as the assignee's approved plan for the day, in a
   Postgres state store shared by every service instance
   ([State store](#state-store)),
7. returns the status of every step.

Currently, the steps are fixed and there is no LLM. Each implementation is reached only
through its shared contract package and is chosen by configuration
(`TRACKER_PROVIDER`, `CALENDAR_PROVIDER`, `STORAGE_PROVIDER`, each a
`module:attr` import path). In-memory fakes are selected through the same
variables for tests and the disposable environment. The state database is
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
| Planner | Pure function: inputs are issues, day, window, and busy intervals ; outputs are event blocks and unscheduled issues |
| Standup doc | Pure: the doc path from validated input and the doc bytes from the plan |
| Adapters | The only code that knows contract exceptions. Turns each provider failure into a HW1 compatible `StepError` naming its step |
| Configuration | Reads the environment once, resolves the `module:attr` paths, applies any defaults |
| Factories | The only code that calls a provider constructor, and the only place provider-specific arguments are supplied (i.e. Team 5's `token_file`) |
| State store | `store.py`: approved plans, remaining work and the completion log in a Postgres database shared by every instance. The only code that knows the database ([State store](#state-store)) |
| Fakes | In-memory tracker, calendar, storage and state store with failure injection, for tests and the disposable service |

### Diagram

```
Caller
  |  POST /v1/focus-day  {assignee, day, timezone, working_window, busy, default_minutes, replay}
  v
main.py  (schema validation, HW1-shaped errors, failure log line)
  |
  v
orchestrator.FocusDay.run
  |  0. validate everything (planner rules, doc path, replay plan)
  |
  |-- 0b. check_doc ---------> StorageAdapter  --> DocumentStorage.get_metadata  (not on replay; 412 if the doc exists)
  |-- 1. list_issues --------> TrackerAdapter  --> IssueProvider    (issue-tracker-contract v1.1.0)
  |                                                 '-> team_4_issue_tracker_trello  -> Trello REST
  |-- 2. plan ---------------> planner.plan_day    (pure function, no I/O)
  |-- 3. create_events ------> CalendarAdapter --> CalendarService  (calendar-contract v0.1.0)
  |                                                 '-> team5_calendar  -> Google Calendar, primary calendar
  |-- 4. write_standup_doc --> StorageAdapter  --> DocumentStorage  (cloud-storage-api 0.3.1)
  |                                                 '-> dropbox_client_impl  -> Dropbox
  |-- 5. save_plan ----------> StateStore      --> PostgresStateStore -> Postgres (shared by all instances)
  v
6. response: status, steps (7 in total, validate first), plan, created, doc, issues_truncated  (or the error body with failed_step details)

Startup (lifespan): config.py resolves *_PROVIDER paths and checks STATE_DB_URL -> factories.py
builds the three providers once and connects to the state database (creating its tables) -> any
problem exits before serving, naming the variable (ERRORS.md, Startup errors)
```

### Request trace

A real run on 2026-11-16, with the three real implementations (product
commit `ae94c6a`). Full output and screenshots are in
[evidence/focus-day-live.md](evidence/focus-day-live.md). The run predates
the `save_plan` step ([#85](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/85)),
so it shows four steps; a run today ends with a fifth,
`{"name": "save_plan", "status": "ok", "error": null}`, after which
the three blocks and their event IDs are tyler's approved plan for
2026-11-19.

**Request**

```json
{"assignee": "tyler", "day": "2026-11-19", "timezone": "America/New_York",
 "working_window": {"start": "09:00", "end": "17:00"},
 "busy": [{"start": "2026-11-19T12:00:00-05:00", "end": "2026-11-19T13:00:00-05:00"}]}
```

**0. Validate (before any provider call).** The body matches the schema
(`models.FocusDayRequest`, extra fields rejected). `default_minutes` is
absent, so the configured default, 90, applies. The planner checks its
inputs with no issues: `America/New_York` is a valid zone, 09:00 is before
17:00, and the busy interval is RFC 3339 with whole seconds, an offset, and
start before end. The assignee `tyler` is lowercase, as required (F1). The
doc path is built now, `/standups/2026-11-19/tyler.md`, from the validated
`day` and `assignee`. There is no `replay`.

**0b. `check_doc` (since F5, not in this recording).** Because there is no
`replay`, `StorageAdapter.check_doc_absent` calls `get_metadata` on the doc
path. It raises `NotFoundError` (no doc for this assignee and day yet), so
the run continues. Had the doc existed, the run would stop here with 412
`precondition_failed` and book nothing.

**1. `list_issues`.** `TrackerAdapter.list_issues` calls
`IssueProvider.list_issues(limit=MAX_LIST_LIMIT)` on
`TrelloIssueProvider`, which reads the list named by `TRELLO_LIST_ID` (our
`HW3-Product` list). It returns three issues, reduced to `id` and `title`. Three is below the
contract's maximum of 100, so (since F6) `issues_truncated` is `false`:

| id | title |
| --- | --- |
| `6afbc544721ea7f145ad1445` | fix auth bug |
| `6afbc54ac1bb3fbab0aa7860` | update deployment docs |
| `6afbc55430fecf9043bc30e4` | fix flaky idempotency test |

**2. `plan`.** `plan_day` clips the busy interval to the window, which
leaves two free gaps, 09:00-12:00 and 13:00-17:00. Issues are ordered by ID.
Each gets the earliest gap that fits 90 minutes; blocks are never split.

| issue | start | end |
| --- | --- | --- |
| `6afbc544...` | `2026-11-19T09:00:00-05:00` | `2026-11-19T10:30:00-05:00` |
| `6afbc54a...` | `2026-11-19T10:30:00-05:00` | `2026-11-19T12:00:00-05:00` |
| `6afbc554...` | `2026-11-19T13:00:00-05:00` | `2026-11-19T14:30:00-05:00` |

**3. `create_events`.** For each block, in order,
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

**4. `write_standup_doc`.** `render_doc` builds the Markdown from the plan
(not from the calendar), and `StorageAdapter.write_doc` upserts it: it
tries `replace` first, and when the file does not exist yet (`NotFoundError`)
it calls `create`. On this run Dropbox also created the missing
`/standups/2026-11-19` folder, but the storage contract does not promise
that, so the design no longer relies on it: since F2 the path is flat
(`/standups/2026-11-19-tyler.md`), the operator creates `/standups` once
during setup, and a missing folder is reported as an error. Result: path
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

**5. Response, 200.**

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
  "doc": {"path": "/standups/2026-11-19/tyler.md", "id": "id:oinkehfsr60AAAAAAAAADA"},
  "failed_step": null
}
```

- `status` is `ok` only when every step finished. A failure returns the
  error body instead, with `partial` or `failed` (4.3).
- `steps` always lists every step in order. Each is `ok`, `failed` or
  `skipped`, and `error` is set only on the step that failed. On a replay,
  `check_doc`, `list_issues` and `plan` are `skipped`. This run, recorded
  before F3, has four steps. Since F3 `validate` comes first (`ok` on
  success and on replay, `failed` for invalid input), since F5 `check_doc`
  follows it, and since #85 `save_plan` comes last, for seven steps.
- `issues_truncated` (since F6, not in this recording) is `true` when
  `list_issues` returned the contract maximum of 100, so older issues may
  be missing from the plan; `false` when it returned fewer; `null` when it
  did not run (replay, or a failure before it). It is on the error body
  too.
- `plan.blocks` keeps each issue's title so a replay can recreate an event
  and rewrite the doc without reading the tracker again. `unscheduled` lists
  issues that did not fit, as `{"issue_id", "reason": "no_free_slot"}`.
- `created` is the issue-to-event map from step 3. Together with `plan`, it
  is what the caller sends back as `replay` to retry or resume.
- `doc.id` is the storage provider's own ID for the file (Dropbox's here),
  returned as is.
- `failed_step` is always `null` on success. It is there so success and
  failure bodies have the same top-level fields.

## 4.2 Decisions

Contract quotes are from `calendar-contract` `v0.1.0`
(`calendar_contract/service.py`).

### Caller-held state

- **Constraint:** "creation is not idempotent" and event IDs are
  "provider-assigned"; `CreateEvent` takes no ID or idempotency key. Knowing
  whether a block is booked means remembering the ID `create` returned.
- **Approach:** the service stores nothing about a run in progress. Every
  response carries `plan` and `created`; the caller sends them back as
  `replay` during retries. (The [state store](#state-store) keeps only
  plans whose every step succeeded, for the progress and status scenarios;
  replay never reads it.)
- **Alternative:** store each run server-side under an `Idempotency-Key`, as
  our HW2 service does for `POST /issues`.
- **Another alternative (from Team 3's review):** keep a run record in the
  storage provider we already call, such as
  `/standups/<day>/<assignee>.run.json`, written before the first `create`
  and updated after each one. Still no database, and a caller that lost the
  response could replay from `{day, assignee}` alone. The cost is an extra
  write per event, and a storage outage could then stop booking.
- **Tradeoff:** a caller that loses the response must check the calendar by
  hand. In return: no database, cleanup or key-reuse rules. Sending the same
  request again without `replay` is caught by the doc check (F5), as long
  as the first run got as far as writing its doc.
- **Evidence:** the [live run](evidence/focus-day-live.md) replayed twice
  against Google Calendar: nothing duplicated, and only a deleted event was
  recreated.
- **Revisit when:** callers cannot keep the response, operators need run
  history, or the contract accepts client-chosen event IDs.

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
  that outlives a request: each assignee's approved plan, the remaining
  share of unfinished issues, and a completion log. The service must also
  run as N >= 1 instances, so a plan saved through one instance must be
  readable through any other.
- **Approach:** `store.py` keeps that state in one Postgres database that
  every instance reaches through `STATE_DB_URL`; the instances themselves
  stay stateless. It holds three kinds of record, each keyed by `assignee`:
  - **Approved plan:** `assignee`, `day`, and per block `issue_id`, `title`,
    `start`, `end`, `event_id`. One per (assignee, day); saving replaces it.
  - **Remaining share:** `assignee`, `issue_id`, `remaining_percent` (1 to 100).
  - **Completion log entry:** `assignee`, `day`, `issue_id`,
    `remaining_percent` (0 = finished), `recorded_at` (UTC), `applied`. One
    per (assignee, day, issue_id); recording it again updates it.

  Focus-day saves its plan in a fifth step, `save_plan`, only after every
  other step succeeded, so the store never holds a draft ("answer only from
  approved plans"). Until focus-day has its own approval step, a fully
  booked plan counts as approved. Every write is an upsert in one
  transaction, and uniqueness and ranges are database constraints, so
  concurrent requests on different instances converge on one row. Tables
  are created at startup if missing (under an advisory lock, so instances
  starting together do not race). The in-memory `InMemoryStateStore`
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

## Issue status

`GET /v1/issue-status` (`issue_status.py`) is the RFD's scenario 3: is this
issue scheduled, how much is left, and did its block pass with no report? The
input is structured; turning a plain-language question into a query is the
Level 3 agent's job.

**Lookup order.** Parameters are validated first, then:

1. `find_issue` reads the tracker list, as `list_issues` does, and keeps the
   issue whose ID is `issue_id`, or every issue whose title contains `title`
   (ignoring case). Nothing: 404. Several: `ambiguous`, sorted by title, and
   the store is not read. An ID is also looked up in the list, not with
   `get_issue`, because Trello's `get_issue` returns archived cards and cards
   of any list the token can read, and the configured list is what defines
   "same team". The cost is the list's limit: only the 100 newest issues can
   be found (F6).
2. `read_plan` reads every saved plan containing the issue, newest day first.
   None: `no_approved_plan`. Otherwise the answer comes from the newest plan's
   owner: their block for `day` (default: today in `DEFAULT_TIMEZONE`), the
   remaining share, and the completion log. The issue's title comes from the
   tracker, so a renamed issue shows its current title.

**Owner.** The assignee of the newest saved plan containing the issue, by plan
day; two plans for the same day give the most recently saved one.
Claims do not exist yet, so this stands in for "who claimed it". Only the
owner's blocks are reported: another assignee's block on `day` gives
`scheduled: null`.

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
| Our API | `main.py`, `models.py`, `orchestrator.py`, `issue_status.py`, `planner.py`, `doc.py` | Our own models, `StepError` and the HW1 error codes (`issue_tracker_contract.errors`); never a provider interface or type |
| Adapters | `adapters/` | The shared contracts (`issue-tracker-contract`, `calendar-contract`, `cloud-storage-api`); they translate contract results and errors into our types |
| Implementations | Trello, Team 5, Team 3 packages | Reached only through the contract interfaces; never imported by name |

The state store sits beside the adapters: the operations use the
`StateStore` protocol and `StoreError`, and only `store.py` imports the
database driver.

`tests/test_import_boundary.py` fails the build if any module imports an
implementation or SDK, if anything other than the adapters, factories and
fakes imports a provider interface, if the planner or doc builder imports
anything but a few pure standard-library modules (and the doc builder, the
planner), or if anything but `store.py` imports a database driver.

**Where input is validated.** Everything is checked before the first provider
call, so a rejected request has no side effect:

1. The request schema (`models.py`): types, `HH:MM` and `YYYY-MM-DD`
   formats, ranges; unknown fields rejected.
2. The orchestrator: the time zone, the window, the busy intervals, the
   assignee (which also builds the doc path) and any replayed plan, using the
   planner's own rules. `validate_assignee` accepts only lowercase, so two
   assignees can never map to one doc on a case-insensitive provider (such as
   Dropbox) and to two on a case-sensitive one (F1).
3. The contracts check again on the way out (`CreateEvent`'s title and time
   rules, the storage path rule). Our input always passes, so a failure there
   is a bug in this service (`internal_error`).

A problem found in stages 1 or 2 is reported as its own step, `validate`,
so the response shows the request never reached the planner (F3).

**How implementations are selected.** `TRACKER_PROVIDER`, `CALENDAR_PROVIDER`
and `STORAGE_PROVIDER` each name a `module:attr`. At startup, `config.py`
imports the module and `factories.py` builds each provider once and checks
that it implements its contract interface. Provider-specific arguments
(`token_file`) are supplied only there. The fakes are selected through the
same variables, so tests and the disposable service exercise the same path.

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
7. Bad configuration, a provider that cannot be built, or an unreachable
   state database stops startup. The service never serves requests
   half-configured.
8. A run without `replay` books nothing if the doc for its assignee and day
   exists, or if storage cannot say whether it does (F5).
9. Only a run whose every other step succeeded saves a plan, and a plan is
   saved whole or not at all.

## 4.3 Failure modes

Every failure response has the body described in
[ERRORS.md](ERRORS.md#error-body-of-post-v1focus-day): the failed step, an
HW1 code and status, `retryable`, `may_have_applied`, and the `plan` and
`created` known so far. `status` is `partial` if any event exists, otherwise
`failed`. "Replay" below means sending the same request with
`replay: {plan, created}` copied from the response.

| Case | HTTP, status | What exists afterwards | What the caller should do | Test |
| --- | --- | --- | --- | --- |
| Invalid input (bad zone, window, busy interval, assignee including upper case (F1), or replay plan) | 422 `invalid_input`, `failed`, step `validate` (F3) | Nothing: rejected before any provider call | Fix the field named in `error.details` | `test_invalid_input_is_rejected_before_any_call`, `test_invalid_replay_is_rejected_before_any_call` |
| Same request sent again without `replay` after a run that wrote its doc (for example after a timeout or a lost response) | 412 `precondition_failed`, `failed`, step `check_doc`, not retryable (F5) | Nothing new: no tracker read, no event, the earlier doc untouched | Replay with the earlier response, or remove the earlier events and doc by hand to plan the day again | `test_same_request_again_is_rejected_before_any_event`, `test_a_doc_written_by_anyone_stops_the_run` |
| Same request sent again without `replay` after a run that failed before writing its doc | 200 `ok` (not caught: there is no doc to find) | A second set of events for the blocks the first run booked | Replay instead; if it was sent anyway, remove the duplicate events by hand | Known gap (F5), documented in ERRORS.md |
| Two runs for the same assignee and day at the same time | Both pass `check_doc` | Two sets of events; the doc lists the later run's | Do not run concurrently; remove the duplicates by hand | Known gap (F5) |
| Storage fails during `check_doc` | Storage's code (for example 502 `provider_error`, retryable), `failed`, step `check_doc`, `may_have_applied: false` | Nothing: fails closed, before the tracker or calendar are called | Retry the same request later if `retryable` | `test_doc_check_failure_books_nothing`, `test_check_failures_are_reads_that_applied_nothing` |
| 100 or more issues in the list | 200, `ok`, `issues_truncated: true` (F6) | Only the 100 newest issues are planned (`list_issues(limit=MAX_LIST_LIMIT)`, newest first). Older ones are in neither `blocks` nor `unscheduled`. Exactly 100 also sets the flag: the contract cannot tell it from more | Close or move issues so the list is under 100 | `test_more_than_100_issues_plans_the_newest_100_and_says_so`, `test_a_full_page_is_reported_as_truncated` |
| Unauthenticated caller | Accepted until Level 4.1 lands: there is no caller authentication yet (F7) | Anyone who can reach the endpoint can book events on the test calendar and, through `assignee`, overwrite any assignee's doc | Nothing yet. Level 4.1 rejects it with 401 `unauthenticated` ([Level 4.1: Security](#level-41-security), #107, #109) | Planned in #109 (route-inventory test) |
| Tracker fails | Tracker's code (for example 502 `provider_error`, retryable), `failed`, step `list_issues` | Nothing | Retry the same request later if `retryable` | `test_tracker_failure`, `test_unexpected_tracker_exception_does_not_leak` |
| Partial fit: some issues do not fit | 200, `ok` | All fitting blocks booked, doc written; the rest in `plan.unscheduled` with `no_free_slot` | Nothing; not an error | `test_partial_fit_is_a_success` |
| Calendar fails on the first block | 502 `provider_error` (or another mapped code), `failed`, step `create_events` | No events, no doc | Replay if `retryable` | Same path as the next row with an empty `created`; `status` is `failed` because no event exists |
| Calendar fails on block k of n | 502 `provider_error`, `partial` | Blocks 1 to k-1 booked and in `created`; no doc | Replay: existing events are kept, only the missing ones are created, then the doc is written | `test_calendar_failure_on_block_two_of_three`, `test_replay_after_a_calendar_failure_creates_only_the_missing_events` |
| Uncertain create | 502 `provider_error`, `may_have_applied: true`, not retryable | Events before it in `created`; this one may exist with no known ID | Check the calendar first. Replaying anyway can create a duplicate | `test_uncertain_create_is_reported_and_not_retried` |
| Calendar token missing, expired or revoked | 503 `service_not_configured`, step `create_events` | Nothing new | Operator re-authorizes and replaces the secret file (DEPLOYMENT.md, step 2); then replay | `test_expired_calendar_token_is_a_configuration_failure` |
| Doc write fails after all events exist | Storage's code (for example 502 `provider_error`, `retryable: true` (F4)), `partial`, step `write_standup_doc` | Every event booked and in `created`; no doc, or possibly the doc (`may_have_applied`), which is harmless because rewriting it gives the same bytes | Replay: every event is confirmed with `get`, none recreated, and only the doc is written | `test_doc_failure_after_events_is_partial`, `test_replay_after_a_doc_failure_only_writes_the_doc` |
| Doc folder missing (the operator has not created it) | 503 `service_not_configured`, `partial`, step `write_standup_doc`, not retryable (F2) | Every event booked and in `created`; no doc | Operator creates the folder (DEPLOYMENT.md, step 3); then replay | `test_missing_doc_folder_is_a_configuration_failure` |
| Doc write fails with no events (empty plan) | Storage's code, `failed` | Nothing | Replay or retry | `test_storage_failure_with_no_events_is_failed` |
| Any step before `save_plan` fails | That step's error | No plan saved for the day (an earlier saved plan is kept) | As in that step's row; a successful replay saves the plan | `test_partial_run_saves_nothing`, `test_failed_run_saves_nothing`, `test_successful_replay_saves_the_plan` |
| Saving the plan fails (database down or unreachable) | 500 `internal_error`, `retryable: true`, `may_have_applied: false`, step `save_plan`; `partial` if any event exists | Every event booked and the doc written; no plan saved (the save is one transaction) | Replay: events are confirmed with `get`, none recreated, the doc is rewritten and the plan saved | `test_save_failure_is_a_retryable_internal_error`, `test_replay_after_a_save_failure_saves_without_new_events` |
| Replay, recorded events all exist | 200, `ok` | No new events; doc rewritten with the same bytes | Nothing | `test_replay_skips_events_that_exist`; live in the evidence |
| Replay after an event was deleted (NOT_FOUND) | 200, `ok` | That event recreated with a new ID in `created`; others unchanged | Keep the new response | `test_replay_recreates_an_event_that_was_not_found`; live in the evidence |
| Replay, but `get` itself fails | The calendar's code, step `create_events` | Unchanged; nothing created after the failed check | Replay again later | `test_replay_stops_when_an_event_cannot_be_checked` |
| Bad configuration (missing or malformed `*_PROVIDER`, unreadable `CALENDAR_TOKEN_FILE`, bad default) | Service does not start | No service: logs `startup_config_invalid` naming the variable, exits | Operator fixes the variable; the release's disposable check catches this before deploy | `test_startup_fails_on_bad_config`, `test_config.py`, `disposable_env.sh` |
| A provider cannot be built (for example missing Dropbox credentials) | Service does not start | As above, naming `STORAGE_PROVIDER` | Operator sets the credentials in the Render environment group | `test_startup_fails_when_a_provider_cannot_be_built` |
| `STATE_DB_URL` missing or not a `postgresql://` URL, or its database unreachable | Service does not start | As above, naming `STATE_DB_URL`; the URL is never printed | Operator sets the Internal Database URL in the environment group, or brings the database back (DEPLOYMENT.md, State database) | `test_startup_fails_on_bad_state_db_url`, `test_startup_fails_when_the_state_database_is_unreachable`, `disposable_env.sh` |
| A bug in this service | 500 `internal_error`, plain HW1 shape | Whatever ran before it | Report it; the log has the traceback | Handler in `main.py` |

Each failed request is logged as one JSON line (`event: focus_day_failed`)
with the step, code, HTTP status, flags, the number of created events and a
short internal cause, never the message, issue titles or provider text.

A rollback to an earlier release does not undo calendar events or docs a
faulty release created; they have to be removed by hand
([DEPLOYMENT.md, Roll back](DEPLOYMENT.md#roll-back)).

## Level 4.1: Security

**Status: designed, being implemented.** The work is tracked in
[#106](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/106) and its
sub-issues; #106 holds the agreed contract (endpoints, tokens, tables, error
codes, configuration). This section describes the design those issues
implement. Where a test does not exist yet, the threat model names the issue
that adds it, and the name is filled in when that issue merges.

### Security model

**Goals.**

- **Confidentiality:** a user sees only their own plans, approvals,
  connections and provider data, plus other users' plans for issues they can
  already see in their own tracker.
- **Integrity:** only the signed-in user can change their plans, approvals,
  connections, display name or account, and only through their own provider
  accounts.
- **Availability:** one user cannot exhaust the service, the database or a
  provider's limits for everyone else.

**What we assume an attacker can do.**

- Send any HTTP request to any route, with any body, headers and IDs,
  bypassing the TUI entirely.
- Substitute another user's object IDs (approvals, issues, Trello lists).
- Replay old requests, sign-in codes, `state` values and credentials.
- Steal a TUI's credential from a lost or shared machine.
- Put arbitrary text in tracker issue titles, which the service renders into
  docs and the TUI shows.
- Later (Level 4.2), put malicious instructions in content the agent reads.

**What we do not defend against.** A compromise of Render, of Clerk's
infrastructure, or of a user's Google account (see "Lost sign-in method").

### Trust boundaries

```
                 (browser, sign-in and connect pages only)
                     |                         |
  TUI --- HTTPS, Bearer session ---> API --- OAuth/OIDC ---> Clerk (dev instance) ---> Google sign-in
  (keychain)                         |  \
                                     |   `-- OAuth tokens --> Trello / Google Calendar / Dropbox
                                     |                        (each user's own account)
                                     `-- SQL (parameterized) --> Render Postgres
  Agent (Level 4.2) --- forwards the user's Bearer session ---> API
```

| Component | Authenticates | Authorizes | Secrets it can reach | Records |
| --- | --- | --- | --- | --- |
| TUI | Nothing (it proves the user to the API by holding the session) | Nothing: hiding a button enforces nothing | Its own session tokens only | No logs with tokens |
| API | The caller, on every request, by looking up `sha256(token)` in `sessions` (`current_user`); Clerk's ID token at sign-in; each provider's code exchange | Every operation, object and field, scoped to `current_user` in the query itself | Clerk client secret and secret key, provider client secrets, `TOKEN_ENCRYPTION_KEYS`, `STATE_DB_URL` | Security events: actor, action, outcome, never secrets |
| Clerk | The person, through Google | Nothing in our product | Its own keys | Its own sign-in logs |
| Postgres | The API, by the password in `STATE_DB_URL` | Nothing per user: the API scopes every query | Hashes and ciphertext only | Nothing |
| Providers | Each user's own OAuth token | That user's own data, within the granted scopes | Nothing of ours | Their own logs |
| Agent (Level 4.2) | Nothing of its own: it forwards the user's session | Nothing: the API decides as for the TUI | The user's session for the length of a conversation | Level 4.2 |

A shared service credential would prove only which service called, not which
user authorized the call, so the API accepts no such credential as user
authority. The agent therefore carries the user's own session, and revoking
that session ends the agent's access on its next call.

### Secrets

| Secret | Where it lives | Who can read it | Protection |
| --- | --- | --- | --- |
| Session access and refresh tokens | The TUI's OS keychain (or memory, or an opt-in `0600` file); the server stores only `sha256` | The TUI process | 256 bits of randomness, 1-hour access token, rotating refresh token with reuse detection |
| One-time login codes, sign-in and connect `state` | In flight only; the server stores `sha256` | The browser in between | Single use, 60 seconds (codes) and 10 minutes (`state`) |
| Pending sign-in PKCE verifier (`verifier_C`) | `auth_requests`, as is | The API | 10 minutes, single use, and useless without the code that only Clerk's redirect delivers |
| `CLERK_CLIENT_SECRET`, `CLERK_SECRET_KEY` | Render environment group | The API only | Never in the TUI, never logged |
| Provider client secrets (`TRELLO_CLIENT_SECRET`, `GOOGLE_CALENDAR_CLIENT_SECRET`, `DROPBOX_APP_SECRET`) | Render environment group | The API only | Same |
| Provider access and refresh tokens | `provider_connections`, AES-256-GCM | The API, which needs both the key and the database | Associated data binds each ciphertext to its user, provider and field |
| `TOKEN_ENCRYPTION_KEYS` | Render environment group, separate from the database; the team password manager | The API only | Versioned, with a rotation script |
| `STATE_DB_URL` | Render environment group | The API only | As before ([How credentials stay out of the repository](#boundaries-validation-credentials-and-invariants)) |

No endpoint returns a provider token or ciphertext, and no secret enters the
model's context (Level 4.2).

### Signing in

**Decision: "Continue with Google" (OpenID Connect), through Clerk.**

- **Why Google:** every user already needs a Google account for the calendar,
  so there is no new credential to create. Password storage, recovery and
  guessing protection are Google's, not ours.
- **Why a hosted service:** the team chose not to run its own OIDC client.
  Clerk keeps only the login; our Render Postgres keeps the account, so no
  data moves. Supabase Auth was the other candidate, rejected because its
  users live in its own Postgres and free projects pause after 7 days of low
  activity.
- **Alternative considered: passkeys (WebAuthn).**
  - For: resistant to phishing, no dependency on Google or Clerk, and a
    private key that never leaves the user's authenticator.
  - Against: it needs a browser page we host plus the WebAuthn registration
    and sign-in ceremonies on our backend, and we would own recovery for a
    lost authenticator (a second method, or an email fallback that brings its
    own risks). That is not justified for five testers by 2026-12-02.
- **Why the backend is Clerk's client, not the TUI.** The backend holds the
  client secret and checks `state`, `nonce` and PKCE itself, so it never
  trusts the TUI to have done so. Clerk redirects only to one fixed HTTPS
  URL. The TUI then proves, with its own PKCE verifier, that it is the client
  that started the sign-in.
- **What Clerk could do if compromised:** sign in as any user, since we trust
  its ID tokens for identity. It could not read provider tokens, because none
  is sent to it and no endpoint returns one.
- **Development instance.** We run on Clerk's development instance
  (`*.clerk.accounts.dev`), because a production instance needs a domain we
  own and `onrender.com` cannot hold Clerk's DNS records. See Known
  limitations.

**Flow.** The TUI listens on `127.0.0.1:<random port>`, makes a PKCE pair and
`state_T`, and opens `GET /auth/start`. The API stores a pending sign-in and
redirects to Clerk, where the user picks Google. Clerk redirects to
`GET /auth/callback`. The API consumes the pending sign-in once, exchanges
the code with its own PKCE verifier, and verifies the ID token: RS256 only,
`iss`, `aud`, `exp`, `nonce` and `email_verified`. It then finds or creates
the user **by Clerk `sub` only, never by email**, and redirects to the TUI's
loopback with a 60-second one-time code. The TUI checks `state_T` and trades
the code plus its verifier at `POST /auth/token` for a session.

**Accounts are never merged on email.** Clerk links accounts that share an
email, and has no documented way to turn this off. With Google as the only
method this rarely matters, and our `users` table matches only on `sub`.

### Sessions and revocation

| Credential | Lifetime |
| --- | --- |
| Access token | 1 hour |
| Refresh token | Rotates on every use. 30 days without use ends the session, and 90 days ends it regardless |
| Reused refresh token | Revokes the whole session |
| Reused one-time login code | Revokes the session that code created |
| "Recent authentication" for renaming or deleting the account | Session signed in within the last 15 minutes |

Every request looks the session up in Postgres, so revoking a session takes
effect on the next request, on every instance. There is no cache to expire.

**What stays valid after each event:**

| Event | Sessions | Pending approvals | Provider connections | Saved plans |
| --- | --- | --- | --- | --- |
| Sign out (this device) | That session's access and refresh tokens stop working immediately. Other devices keep working | That session's are deleted | Unchanged | Unchanged |
| Sign out everywhere | Every session stops working immediately | All deleted | Unchanged | Unchanged |
| Refresh token reuse detected | That session stops working immediately. Other sessions are unaffected | That session's are deleted | Unchanged | Unchanged |
| Account deleted | All stop working immediately | All deleted | Deleted, then revoked at each provider where supported | All deleted; the user's claims are released |
| Provider disconnected | Unchanged | All deleted; replays in progress are rejected | That connection's tokens are deleted immediately, then revoked at the provider where supported | Deleted for calendar or tracker, kept for storage |
| Access revoked at the provider's side | Unchanged | Unchanged until the next use | Stays usable only until the provider rejects it, which is at most the provider's access-token lifetime (Trello 1 hour, Google about 1 hour, Dropbox about 4 hours) if the provider does not reject it at once. The first rejected call marks the connection `reconnect_required` and deletes its tokens | Unchanged |

Signing out of the product does not sign the browser out of Clerk. On a
shared computer, the next person to sign in may be offered the previous
user's Google session, as on any site using Google sign-in. GETTING_STARTED.md
tells users on shared machines to sign out of Google in the browser too.

### Provider connections

Each user connects their own accounts. A shared developer account is never
used: startup refuses to start if `TRELLO_TOKEN`, `TRELLO_LIST_ID`,
`CALENDAR_TOKEN_FILE` or `DROPBOX_REFRESH_TOKEN` is set.

1. **Connect.** An authenticated `POST /v1/connections/{provider}` creates a
   `state` bound to the user and session, plus a PKCE pair, and returns the
   provider's authorize URL.
2. **Callback.** The callback lands on our HTTPS backend. It consumes `state`
   once, and rejects it if it has expired, belongs to another provider, or
   belongs to a session that has since been revoked. It rejects the
   connection if the user granted narrower scopes than required. Otherwise it
   exchanges the code, reads the account identity, and stores the tokens
   encrypted.
3. **Use.** Providers are built per request from the caller's connection.
4. **Refresh.** When an access token is near expiry, the row is locked
   (`SELECT … FOR UPDATE`) and re-read, in case another instance already
   refreshed it. It is refreshed only if still needed, and every replacement
   token is saved in the same transaction. This matters most for Trello,
   whose refresh tokens can be used only once.
5. **Reconnect.** A refresh rejected with `invalid_grant`, or a 401 from the
   provider, marks the connection `reconnect_required` and deletes its tokens.
   Operations then return 409 `reconnect_required` before calling any
   provider, and the TUI offers Reconnect.

| Provider | Flow | Scopes, and why they are the minimum | Refresh | Revoke |
| --- | --- | --- | --- | --- |
| Trello | OAuth 2.0 (3LO) at `auth.atlassian.com`, code + PKCE, confidential client | `read:board:trello offline_access`: the product only reads a list's cards, and `offline_access` gives the refresh token | 1-hour access token, 90-day refresh token that rotates and can be used once | `DELETE /1/tokens/{token}` if it works for 3LO tokens (to be confirmed in #112). Otherwise the user revokes the app at trello.com |
| Google Calendar | Google web OAuth, code + PKCE, `access_type=offline` | `calendar.events` (the only scope Team 5's package accepts), plus `openid email` to show which account is connected; never the full `calendar` scope | Our own pre-refresh under the lock. Tokens Team 5's package refreshes mid-call are saved afterwards | `oauth2.googleapis.com/revoke` |
| Dropbox | Dropbox OAuth, code + PKCE, `token_access_type=offline` | App Folder access with `files.content.read` and `files.content.write`: the service only writes and checks its own docs | About 4-hour access token; the refresh token does not rotate. The SDK is given no refresh token, so only our lock refreshes | `/2/auth/token/revoke` |

**Known provider gaps** (from the research for #106, confirmed in each
provider's spike):

- Trello's 3LO is new (2026-09-15). Its docs disagree on the token URL and the
  API host, and do not document `state` or 3LO token revocation.
- While Google's consent screen is in "Testing", refresh tokens expire after
  7 days. It must be switched to "In production" before launch.
- An unverified Google app shows a warning screen and allows at most 100
  users.

### Token encryption

- **Chosen: AES-256-GCM in the application** (`cryptography`'s `AESGCM`).
  - Each value gets a random 12-byte nonce.
  - The associated data is `user_id:provider:field`, so a ciphertext copied
    into another user's row, another provider's row or the other token field
    fails to decrypt.
  - The key comes from `TOKEN_ENCRYPTION_KEYS` (`<version>:<base64 key>`,
    current key first), held in Render's environment and never in the
    database. Each row records its `key_version`.
  - `scripts/rotate_token_key.py` re-encrypts every row under the current
    key, after which the old key can be removed.
- **What it protects against:** a database dump, a backup or anyone with SQL
  access sees only ciphertext.
- **What it does not protect against:** anyone who controls the running API
  has both the key and the database.
- **If the key is lost,** every stored token is unreadable and every user
  must reconnect their providers. No product data is lost.
- **Upgrade path: envelope encryption with a cloud KMS** (AWS KMS or GCP
  KMS).
  - How it works: the master key never leaves the KMS, and each row gets its
    own data key encrypted by the KMS.
  - What it adds: an audit log of every decryption, and the ability to cut
    off access centrally.
  - What it costs: a cloud account, IAM credentials on Render, a network call
    per decryption, and the KMS as a new dependency.
  - Worth doing when the service has real users beyond the course.
- **Rejected:** Fernet (it has no associated data); HashiCorp Vault (another
  service to run); `pgcrypto` (the key would travel in the SQL and could
  reach query logs, next to the ciphertext); storing tokens in Clerk (it
  mixes sign-in with provider connections, and Clerk has no Trello support);
  Render's disk encryption alone (a dump or SQL access still sees plaintext).

### Identity on every request

- The acting user is `current_user`, taken from the session. No request
  field names a user: `assignee` is removed, and the user's display name from
  `users` is shown wherever `assignee` was.
- Every store query filters by the caller's `user_id`.
- Every provider is built from the caller's own connection.
- An object that belongs to another user returns the same 404 as one that
  does not exist, so a caller cannot tell the two apart.
- **Issue-status** first finds the issue in the **caller's own** Trello
  list. Only then does it read anyone's plans for that issue. Users who share
  a list are treated as one team.
- **Approvals** are rows bound to the user and the session that proposed
  them. They are single-use, expire after 30 minutes, and are deleted on sign
  out or disconnect.
- **Replays** carry the connection IDs they ran with. A replay after any
  connection changed is rejected.
- **Abuse limits.** Each user can run one write operation at a time, and
  bodies over 64 KiB are rejected. Postgres-backed rate limits are shared by
  every instance: 20 sign-in requests per minute per IP, 120 API requests per
  minute per user, and 20 writes per minute per user.

### Request trace with identity

One focus-day confirm, TUI to providers. Module names are those planned in
#106 and are updated as each issue merges.

1. **TUI.** The TUI sends `POST /v1/focus-day` with `Authorization: Bearer
   fd_at_…` and `approval_id`. If the access token is about to expire, it
   refreshes first.
2. **API, before the handler.** The body-size limit and the per-user rate
   limit run first (#117).
3. **Identity.** `current_user` (`auth/dependencies.py`, #107) hashes the
   token and loads a session that is not revoked and not expired, together
   with its user. **Identity is verified here.**
4. **Ownership.**
   - The approval is consumed by `id` **and** the caller's `user_id`, in the
     same transaction (#116).
   - The connections are loaded by the caller's `user_id`
     (`connections/service.py`, #111).
   - **Permissions are checked here.** Nothing is looked up by a client-sent
     user.
5. **Secrets.** Provider tokens are decrypted only inside `ConnectionService`
   (#111), refreshed under the lock if needed, and passed to the per-request
   providers. They are never logged or returned.
6. **Providers.** `list_issues` reads the caller's Trello list,
   `create_events` writes to the caller's Google Calendar, and
   `write_standup_doc` writes `/standup-<day>.md` in the caller's Dropbox App
   Folder.
7. **Records.** `save_plan` stores the plan under `user_id`, and the
   security log records the actor, the action and the outcome.

### Threat model

Each row has a valid request as its control, so a test that rejected
everything would fail.

| # | Protected resource | Attacker action | Rule that must hold | Enforced by | Test (control) |
| --- | --- | --- | --- | --- | --- |
| 1 | A's pending approval | B confirms with A's `approval_id` | An approval is found only by `id` and the caller's `user_id`; anything else gets 404, with a body identical to a random ID's, and nothing is booked | Approval consume (#116) | Planned in #116 (control: A confirms A's own approval) |
| 2 | B's plans | A asks issue-status about an issue on a list A cannot see | The issue must be found in the caller's own tracker before any plan is read; otherwise the response is the same as for a nonexistent issue | `issue_status.find_issue` with the caller's Trello connection (#109) | Planned in #109 (control: A and B share a list; A sees B's plan) |
| 3 | Any user's plans and docs | A sends `assignee`, or B's identity, in a body | The acting user comes only from the session. `assignee` is rejected with 422 | Request models, `current_user` (#109) | Planned in #109 (control: a request without `assignee` books as A) |
| 4 | A's account | Replaying an access token after sign-out | A revoked session gets 401 on the next request, on every instance | `current_user` session lookup (#107) | Planned in #107 (control: A's other session still works) |
| 5 | A's account | A stolen refresh token is used after the real client has already refreshed | Reusing a rotated refresh token revokes the whole session | `/auth/refresh` (#107) | Planned in #107 (control: a normal rotation works) |
| 6 | A's account | An intercepted one-time login code is replayed | A code works once. A second use gets 401 and revokes the session the first use created | `/auth/token` (#107) | Planned in #107 (control: the first exchange succeeds) |
| 7 | A's account (login CSRF) | A forged or mismatched `state` at sign-in or connect | An unknown, expired, reused or other-provider `state` creates nothing | `/auth/callback`, connection callback (#107, #111) | Planned in #107 and #111 (control: the matching `state` succeeds) |
| 8 | A's provider account | A connect callback completed after A signed out | A callback whose initiating session was revoked is rejected | Connection callback (#111) | Planned in #111 (control: a callback from a live session connects) |
| 9 | A's data, with a stolen TUI token | Using A's stolen token | It works for at most 1 hour (access token). With the refresh token as well, it works until A uses "Sign out everywhere" or until reuse detection fires when both parties refresh. Provider tokens can never be extracted, and the rate limits bound use | Sessions (#107), rate limits (#117) | Planned in #107 (control: A's own refresh works) |
| 10 | A's work | The provider connection is revoked at the provider | The next use marks the connection `reconnect_required` and calls nothing else. There is no fallback to any other account | `ConnectionService` (#111) | Planned in #111 (control: an active connection works) |
| 11 | A's account | A loses a device or their sign-in method | Recovery is delegated to Google. A lost device is handled with "Sign out everywhere" from another device, or after signing in again | Sessions (#107), account (#110) | Planned in #107 (control: sign-out-all leaves B's sessions working) |
| 12 | Every user's credentials | A database dump | Session tokens are SHA-256 hashes of 256-bit random values; provider tokens are AES-GCM ciphertext. Plans and display names in the dump are readable | Hashing (#107), encryption (#111) | Planned in #107 and #111 (control: the same rows still authenticate and decrypt in the app) |
| 13 | A's provider tokens | A ciphertext is copied into the attacker's own row | Associated data binds each ciphertext to its user, provider and field, so decryption fails | `crypto.py` (#111) | Planned in #111 (control: an unmodified row decrypts) |
| 14 | Availability, sign-in | Flooding or guessing at sign-in or the API | Postgres-backed per-IP and per-user limits shared across instances; a denied request changes nothing | `ratelimit.py` (#117) | Planned in #117 (control: requests under the limit succeed) |
| 15 | Availability | An oversized body | Bodies over 64 KiB get 413 before parsing | Body-size middleware (#117) | Planned in #117 (control: 64 KiB is accepted) |
| 16 | Every secret | Secrets leaking through logs or error bodies | No token, code, verifier, `state`, client secret, key, email or display name appears in a log record or response | Security log (#117), handlers | Planned in #117 and #119 (the leak-scan fixture over the whole suite) |
| 17 | The TUI and docs | Markup in an issue title or an account label | Rendered as text: HTML pages escape values, the Markdown doc and the TUI show the text as it is | Callback pages (#117), `doc.py`, TUI | Planned in #117 (control: plain labels render) |
| 18 | Every user's data | A developer credential left in the environment | Startup refuses to start, so the service never silently uses one account for everyone | Startup guard (#111) | Planned in #111 (control: startup without those variables succeeds) |
| 19 | Any user's data, through the agent | The agent passes a user ID in a tool argument (Level 4.2) | The API ignores identity in bodies; the agent carries the user's own session | `current_user` | Level 4.2 |

### Account lifecycle and data removal

- **Account.** A stable internal ID (`users.id`), created at first sign-in
  and linked to one Clerk `sub`. The display name can be changed only after a
  recent sign-in (#110).
- **Deletion** (`DELETE /v1/me`, after a recent sign-in), in this order:
  1. Delete each provider connection, then revoke it at the provider.
  2. In one transaction, delete the user's approvals, plans, remaining work,
     progress log, sessions and the `users` row.
  3. Delete the Clerk user. If that call fails, the local deletion still
     stands, and a security event is logged so it can be retried by hand.
- **What deletion does not remove:** events already in the user's own Google
  Calendar and docs already in their own Dropbox. Those are theirs, in their
  accounts.
- **Recovery:**
  - Sign-in recovery is Google's.
  - Lost device: "Sign out everywhere" from another device.
  - Every device lost: sign in on a new device, then "Sign out everywhere".
  - Signing in after deleting the account creates a new, empty account.
- **Data we keep.** Only what the scenarios need: plans with issue IDs,
  titles, times and event IDs; remaining shares; the completion log; and the
  connection metadata (account label, scopes, list ID). No issue bodies,
  calendar contents or doc contents are stored.

## Known limitations and future work

- The service cannot see the calendar; overlap avoidance depends on `busy`
  (4.2). Use a provider read if the contract gains one.
- No delete: the service never removes events, so a plan that changes after
  booking needs manual cleanup. A replay keeps the original plan.
- The assignee is a label; a product-side issue-to-assignee mapping is future
  work.
- One fixed block length per request (`default_minutes`); no per-issue
  estimates, since the tracker contract has none.
- Team 5's Google app runs in Testing mode, whose refresh tokens can expire
  after 7 days. The token must be renewed before demos and grading.
- The storage contract has no folder operation and does not promise that
  `create` makes missing parent folders. The doc folder must be created once
  during setup (F2).
- At most 100 issues are read per request, the newest first; when the
  limit is reached the response sets `issues_truncated` (F6).
- The doc check (F5) catches a repeated request only once its doc exists:
  a run that failed before writing the doc, or two runs at the same time,
  can still book a day twice. A run record in storage (Team 3's
  alternative in 4.2) would close both gaps.
- No caller authentication until Level 4.1 lands (F7, [#106](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/106)).
- **Clerk runs on its development instance.** A production instance needs a
  domain we own, and `onrender.com` cannot hold Clerk's DNS records
  ([Clerk: Deploy to production](https://clerk.com/docs/guides/development/deployment/production)).
  The development instance shows a "Development mode" notice, uses Clerk's
  shared Google credentials (so Google's consent screen names Clerk), may
  limit the number of users, and is not meant for production. Moving to
  production means buying a domain and changing `CLERK_ISSUER`,
  `CLERK_CLIENT_ID` and `CLERK_CLIENT_SECRET`; no code changes.
- **Linux without a keychain.** The TUI then keeps its session in memory
  only, so the user signs in on each launch, unless they opt in to
  `--store-token-in-file`, which any process running as that user can read.
- **Signing out of the product does not sign the browser out of Google or
  Clerk.** Users of shared computers must sign out of Google too.
- **Trello revocation may be manual.** If Trello's token deletion does not
  work for OAuth 2.0 tokens (#112), disconnecting deletes our copy and the
  user revokes the app at trello.com.
- **The Team 1 storage swap is single-account.** Team 1's package reads one
  account from the environment, so per-user connections use Team 3's
  package only (#114).
- **The Google app is unverified,** so Google shows a warning screen and
  allows at most 100 users.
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

## Follow-up work from design review

Changes agreed after Team 3's review of this document. Each becomes a
GitHub issue; the IDs F1 to F7 are used above.

| ID | Change | Comment it answers | Status |
| --- | --- | --- | --- |
| F1 | `validate_assignee` accepts only lowercase, so every storage provider gives the same result | Assignee case on Dropbox | Done |
| F2 | Stop relying on `create` making parent folders: the doc path becomes flat, `/standups/<YYYY-MM-DD>-<assignee>.md`, in one folder created at setup, and a missing folder is reported as `service_not_configured` | Parent folders aren't part of the contract | Done |
| F3 | Report invalid input as a separate first step, `validate`, instead of `plan` | Small clarity point | Done |
| F4 | Storage provider errors in `write_standup_doc` are `retryable: true`, since rewriting the doc is safe | `retryable` seems inconsistent with this row | Done |
| F5 | A run without `replay` checks the doc path first (new step `check_doc`) and returns 412 `precondition_failed` if the doc exists | Cases to add: same request without `replay` | Done |
| F6 | Report when `list_issues` returned the full 100 (`issues_truncated`), so dropped issues are visible | Cases to add: more than 100 issues | Done |
| F7 | Caller authentication (Level 4) | Cases to add: no caller authentication | In progress: [Level 4.1: Security](#level-41-security), #106 |

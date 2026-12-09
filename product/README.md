# OSPSD Team 4 Product Service

`ospsd-team4-product` (import package `ospsd_team4_product`) is our HW3
product service. `POST /v1/focus-day` reads issues from our tracker and
proposes focus blocks around the caller's busy times. Once the caller
confirms that exact plan, it books the blocks in a calendar and writes a
standup doc to cloud storage. `GET /v1/issue-status` answers whether an
issue is scheduled, from its owner's approved plan.
`POST /v1/progress` records completed and unfinished work against an
approved plan after the caller reviews and confirms the proposed actions.
The tracker is our
Trello package, the calendar is Team 5's Google Calendar package, and the
storage is Team 3's Dropbox package, each chosen by configuration.

| Document | What it covers |
| --- | --- |
| [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) | New users: sign in, connect accounts and run a scenario on the deployed product |
| [docs/AGENT_LEVEL3.md](docs/AGENT_LEVEL3.md) | Agent workflows, review controls, test evidence and the Gemini evaluation command |
| [docs/DESIGN.md](docs/DESIGN.md) | Architecture, a real request trace, decisions, failure modes |
| [docs/AGENT.md](docs/AGENT.md) | Level 3 model choice for workflow selection, estimates, progress reports and issue matching |
| [docs/ERRORS.md](docs/ERRORS.md) | Every error the service can return, and every startup error |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | The release pipeline, Terraform and the one-time human setup |
| [docs/evidence/](docs/evidence/) | Partner installs, the Dropbox round trip, a live focus-day run, a storage swap to Team 1's package, a controlled calendar failure, the TUI walkthrough, the Clerk setup |
| [tui/README.md](tui/README.md) | `focus-day`, the terminal interface: [installation matrix](tui/README.md#installation) (Homebrew, Scoop, PyPI, binaries), screens, key bindings |
| [docs/INSTALL.md](docs/INSTALL.md) | Install `focus-day` on Windows, macOS or Linux, step by step: checksums, security warnings, upgrade, uninstall |

This service is separate from the HW2 issue service at the repository root:
it has its own dependencies, image and deployment. Everything below runs from
`product/`.

## Setup

Requires [uv](https://docs.astral.sh/uv/) 0.12.17 or newer (CI uses
0.12.22). Python 3.14 is required by Team 5's package; uv downloads it if it
is not installed.

```sh
cd product
uv sync --locked
```

Every contract and implementation is installed from an immutable git tag
(`pyproject.toml`, `[tool.uv.sources]`); `uv.lock` records the exact commits.

## Configuration

All configuration comes from environment variables, read once at startup. A
missing or malformed value stops the service before it serves requests, with
a log line naming the variable, never its value (see
[ERRORS.md, Startup errors](docs/ERRORS.md#startup-errors)).

| Variable | Required | Meaning |
| --- | --- | --- |
| `TRELLO_CONNECTOR` | yes | `module:attr` of a no-argument callable returning the Trello connector (`connections/connector.py` `Connector`) |
| `GOOGLE_CALENDAR_CONNECTOR` | yes | The same, for Google Calendar. The real one is `ospsd_team4_product.connectors.google_calendar:from_env` (#113) |
| `GOOGLE_CALENDAR_CLIENT_ID` | with the real Google Calendar connector | The client ID of the **Web application** OAuth client users connect their own Google Calendar through. Separate from Clerk's client. Not read when a fake connector is selected ([DEPLOYMENT.md, Google Calendar OAuth client](docs/DEPLOYMENT.md#2-google-calendar-oauth-client)) |
| `GOOGLE_CALENDAR_CLIENT_SECRET` | with the real Google Calendar connector | Its client secret. A secret: never logged or printed. The client's redirect URI is `<PUBLIC_BASE_URL>/v1/connections/google_calendar/callback` |
| `TRELLO_CLIENT_ID`, `TRELLO_CLIENT_SECRET` | with the real Trello connector | The identity of the Trello **OAuth 2.0 client** users connect through ([DEPLOYMENT.md, step 4](docs/DEPLOYMENT.md#4-trello-the-oauth-20-client)). Not one user's credentials. The secret is never logged or printed. The old `TRELLO_API_KEY` is no longer used, and `TRELLO_TOKEN` and `TRELLO_LIST_ID` stop startup |
| `DROPBOX_CONNECTOR` | yes | The same, for Dropbox. Real: `ospsd_team4_product.connectors.dropbox:DropboxConnector` (Team 3's package) or `...:Team1DropboxConnector` (Team 1's) |
| `DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET` | with the real Dropbox connector | The identity of the Dropbox **OAuth app** users connect through (a Scoped App with App Folder access and only `files.content.read` and `files.content.write`, [DEPLOYMENT.md, step 3](docs/DEPLOYMENT.md#3-dropbox-the-oauth-app)). They are not one user's credentials. The secret is never logged or printed |
| `TOKEN_ENCRYPTION_KEYS` | yes | Keys that encrypt users' provider tokens at rest: `<version>:<base64 of 32 bytes>`, comma-separated, the first one current, e.g. `2:<new>,1:<old>` during a rotation. A secret: never logged or printed. Generate one with `uv run python -c "from ospsd_team4_product.connections.crypto import new_key_entry; print(new_key_entry(1))"`. Losing it means every user must reconnect ([DESIGN.md, Token encryption](docs/DESIGN.md#token-encryption)) |
| `STATE_DB_URL` | yes | The state database every instance shares: a `postgresql://user:password@host:port/database` URL, or `memory://` for the in-memory store (one process only, for tests and the disposable service). Holds a password: treat it as a secret ([DESIGN.md, State store](docs/DESIGN.md#state-store)) |
| `DEFAULT_WORKING_WINDOW` | no, default `09:00-17:00` | Used when a request has no `working_window` |
| `DEFAULT_MINUTES` | no, default `90` | Block length when a request has no `default_minutes` (1 to 1440) |
| `CLAIM_WINDOW_DAYS` | no, default `7` | How long another user's approved plan keeps an issue out of focus-day proposals, counted back from the request's `day` (1 to 365). An estimate that may change with real usage ([DESIGN.md](docs/DESIGN.md#a-recent-plan-is-a-claim)) |
| `DEFAULT_TIMEZONE` | no, default `America/New_York` | Used when a request has no `timezone` |
| `GIT_SHA` | no | The commit `/readyz` reports (the image sets it) |
| `PUBLIC_BASE_URL` | yes | This service's public URL, e.g. `https://<service>.onrender.com`. Must be `https://`, except `http://localhost` or `http://127.0.0.1` for local runs. Clerk redirects to `<PUBLIC_BASE_URL>/auth/callback` |
| `CLERK_ISSUER` | yes | The Clerk instance's Frontend API URL, e.g. `https://<slug>.clerk.accounts.dev` (`https://` only). Must equal the ID token's `iss` ([evidence/clerk-setup.md](docs/evidence/clerk-setup.md)) |
| `CLERK_CLIENT_ID` | yes | The Clerk OAuth application's client ID (the ID token's `aud`) |
| `CLERK_CLIENT_SECRET` | yes | The Clerk OAuth application's client secret. A secret: never logged or printed |
| `CLERK_SECRET_KEY` | yes | The same Clerk instance's Backend API secret key (`sk_...`), used only to delete the Clerk user when an account is deleted (`DELETE /v1/me`). A secret: never logged or printed |
| `GOOGLE_SITE_VERIFICATION` | no | The token of Google Search Console's HTML meta tag method (1 to 128 letters, digits, `-` or `_`). When set, `GET /` renders `<meta name="google-site-verification" content="...">`; startup refuses any other value. Not a secret: the home page publishes it. Terraform sets it from the `google_site_verification` variable, empty by default ([DEPLOYMENT.md, Google Calendar OAuth client](docs/DEPLOYMENT.md#2-google-calendar-oauth-client)) |
| `ENVIRONMENT` | no, default `production` | `production` or `development`. Only `development` serves `/docs`, `/redoc` and `/openapi.json` |
| `RATE_LIMIT_AUTH_PER_MINUTE` | no, default `20` | Per client IP: `/auth/start`, `/auth/callback`, `/auth/token`, `/auth/refresh` with an unknown token |
| `RATE_LIMIT_REFRESH_PER_MINUTE` | no, default `10` | Per session: `/auth/refresh` |
| `RATE_LIMIT_API_PER_MINUTE` | no, default `120` | Per user: every authenticated `/v1/*` request |
| `RATE_LIMIT_WRITE_PER_MINUTE` | no, default `20` | Per user: focus-day, progress, and connection create/delete |
| `FORWARDED_ALLOW_IPS` | no, image default `10.0.0.0/8` | Proxy addresses uvicorn trusts for `X-Forwarded-For` (the client IP used by the per-IP limit). See DESIGN.md "Client IP" |

Each user connects their own Trello, Google Calendar and Dropbox accounts
(`POST /v1/connections/{provider}`), and every request uses only the
caller's connections, built per request ([DESIGN.md, Provider
connections](docs/DESIGN.md#provider-connections)). Connector values:

| | Real connector | Fake (tests, disposable service) |
| --- | --- | --- |
| Trello | `ospsd_team4_product.connectors.trello:TrelloConnector` ([evidence](docs/evidence/trello-oauth.md)) | `ospsd_team4_product.fakes.connectors:FakeTrelloConnector` |
| Google Calendar | `ospsd_team4_product.connectors.google_calendar:from_env` (#113) | `ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector` |
| Dropbox | `ospsd_team4_product.connectors.dropbox:DropboxConnector`, or `...:Team1DropboxConnector` for Team 1's package (#114) | `ospsd_team4_product.fakes.connectors:FakeDropboxConnector` |

Each fake connector has an in-memory OAuth server whose accounts each have
their own in-memory tracker, calendar or storage, so two users really see
different data. `ospsd_team4_product.fakes.connectors:FakeGoogleCalendarOutageConnector`
is a calendar whose second `create` reports an outage, for showing the
documented `create_events` error through a running service
([evidence/calendar-failure.md](docs/evidence/calendar-failure.md)).

**Removed (#111):** `TRACKER_PROVIDER`, `CALENDAR_PROVIDER`,
`STORAGE_PROVIDER`, and the shared developer credentials `TRELLO_TOKEN`,
`TRELLO_LIST_ID`, `CALENDAR_TOKEN_FILE` and `DROPBOX_REFRESH_TOKEN` (one
developer's Dropbox login: each user now connects their own, #114). Startup
refuses to start, naming the variable, if any of them is set, so no request
can fall back to one developer's account. Keep `TOKEN_ENCRYPTION_KEYS` and
the production `STATE_DB_URL` outside the repository.

Team 3's package loads a `.env` file from the repository root on import,
which is the HW2 service's. Export every variable above so nothing is picked
up from it by accident. Startup checks for the removed variables again after
the connectors are loaded, so a `.env` that brings back
`DROPBOX_REFRESH_TOKEN` stops the service (the image leaves `.env` files out:
`.dockerignore`).

## Running locally

With the fakes and the in-memory state store, which need no credentials or
database:

```sh
export TRELLO_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeTrelloConnector
export GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector
export DROPBOX_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeDropboxConnector
export TOKEN_ENCRYPTION_KEYS="$(uv run python -c 'from ospsd_team4_product.connections.crypto import new_key_entry; print(new_key_entry(1))')"
export STATE_DB_URL=memory://
# Sign-in: placeholders start the service; signing in needs the real Clerk
# values (docs/evidence/clerk-setup.md).
export PUBLIC_BASE_URL=http://127.0.0.1:8000
export CLERK_ISSUER=https://example.clerk.accounts.dev
export CLERK_CLIENT_ID=placeholder CLERK_CLIENT_SECRET=placeholder
export CLERK_SECRET_KEY=placeholder
uv run uvicorn ospsd_team4_product.main:app --port 8000
```

To keep plans in Postgres instead, start the local database from
`docker-compose.yml` and point at it:

```sh
docker compose up -d db
export STATE_DB_URL=postgresql://focus_day:focus_day@localhost:55432/focus_day
```

Then, from another shell, signed in (`$TOKEN` is the access token from
`POST /auth/token`, which needs the real Clerk values) and with each
provider connected (open each `authorize_url` and approve):

```sh
curl -s localhost:8000/readyz
curl -s -X POST localhost:8000/v1/connections/trello -H "Authorization: Bearer $TOKEN"
# {"authorize_url": "https://...", "expires_at": "..."}
curl -s localhost:8000/v1/connections -H "Authorization: Bearer $TOKEN"

BODY='{"day": "2026-11-19",
       "busy": [{"start": "2026-11-19T12:00:00-05:00", "end": "2026-11-19T13:00:00-05:00"}]}'

# 1. Propose: returns {"status": "proposed", "approval_id": "...", "plan": {...}}
#    and books nothing.
curl -s -X POST localhost:8000/v1/focus-day -H "Authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' \
  -d "$BODY" | tee proposal.json

# 2. Confirm: the same body plus "confirm": true, and the approval_id and plan
#    from step 1.
jq -c --argjson body "$BODY" \
  '$body + {confirm: true, approval_id: .approval_id, approved_plan: .plan}' proposal.json \
  | curl -s -X POST localhost:8000/v1/focus-day -H "Authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d @-
```

(`jq` only copies the plan into the second body; pasting it by hand works
too.) Issues a teammate planned within the last `CLAIM_WINDOW_DAYS` days are
left out of the plan and listed in `skipped_issues` with their owner.
Without a needed connection, focus-day, issue-status and progress
return 409 `reconnect_required` before any provider call
([ERRORS.md](docs/ERRORS.md#reconnect_required)).

The proposal runs `validate`, `check_doc`, `list_issues` and `plan`
and marks the other steps `skipped`. The confirm lists all seven steps
(`validate`, `check_doc`, `list_issues`, `plan`, `create_events`,
`write_standup_doc`, `save_plan`) as `ok`, and the doc is written to
`/standup-2026-11-19.md`, at the root of the caller's own Dropbox App
Folder. If the plan changed in between (for
example an issue was added to the tracker), the confirm returns 412
`precondition_failed` on `plan`, books nothing, and carries the new plan to
review and propose again (its approval was used up). **A confirm needs its
`approval_id`** (a breaking change in #116): an approval belongs to the user and
session that proposed it, is used once and expires after 30 minutes, and
signing out, signing out everywhere or disconnecting a provider cancels it
(404 `not_found`); reconnecting a provider since the proposal is a 412
([ERRORS.md](docs/ERRORS.md#approvals)). **A request without `"confirm": true` never
books anything** (a breaking change in #90: before it, the first call
booked the day). **There is no `assignee` field** (#109, a breaking
change): the service takes the user from the session, so a body that still
sends one is rejected with 422 on `assignee`, and every operation without a
valid `Authorization` header returns 401 `unauthenticated`. A second
confirm by the same user while one is running returns 409
`request_in_progress`. No folder is needed: the doc is at the root of each user's own
storage, so nobody creates one ([DESIGN.md, Provider
connections](docs/DESIGN.md#provider-connections)).

To retry or resume a confirmed run, send the same request with
`"confirm": true` and `"replay": {"plan": ..., "created": ..., "connection_ids": ...}`
copied from the response (`connection_ids` is the response's own top-level
field; the replay is refused with 412 if a connection was disconnected or
reconnected since)
([DESIGN.md, 4.2](docs/DESIGN.md#replay-not-recompute)). Sending the same
request again without `replay` once its doc exists returns 412
`precondition_failed` on `check_doc` and books nothing.

### Reporting progress

After confirming a focus-day plan, the caller can report progress on
the issues scheduled for that day.

With the in-memory providers and the approved plan from the previous
example:

```sh
PROGRESS='{"day": "2026-11-19",
           "reports": [
             {"issue_id": "demo-1", "remaining_percent": 0},
             {"issue_id": "demo-3", "remaining_percent": 25}
           ]}'

# 1. Propose: returns the actions without modifying any state.
curl -s -X POST localhost:8000/v1/progress -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d "$PROGRESS" | tee progress-proposal.json

# 2. Confirm: send the same reports, the approved actions and the approval_id.
jq -c --argjson body "$PROGRESS" \
  '$body + {confirm: true, approval_id: .approval_id, actions: .actions}' progress-proposal.json \
  | curl -s -X POST localhost:8000/v1/progress -H "Authorization: Bearer $TOKEN" \
      -H 'content-type: application/json' -d @-
```

A remaining percentage of 0 marks an issue as completed. Its calendar
block is renamed to `Done: <issue title>` without changing its times,
and the issue is deleted from the tracker.

Values from 1 to 99 record unfinished work. Issues omitted from the
report remain unchanged. Reported issues must belong to the saved
approved plan for your own plan on the supplied day.

A proposal performs no writes. Besides `actions`, it carries
`issue_titles` (issue ID to card title for every issue in `actions`) so a
client can show names. It is display only: do not send it back on confirm.
Confirmation requires the returned
actions unchanged; modified, reordered or removed actions are rejected
with 412 `precondition_failed`.

A successful confirmation returns `status: ok` with all five steps:

- `validate`
- `log_progress`
- `mark_blocks_done`
- `delete_issues`
- `record_remaining`

Subsequent focus-day plans adjust block durations using the stored
remaining percentage. For example, 25 percent remaining with a default
duration of 90 minutes produces a 23-minute block, rounded up.

If a provider fails during confirmation, the response identifies the
failed step and whether the operation partially succeeded. After
addressing the failure, the caller can retry the same confirmed request
without duplicating applied progress entries.

See [DESIGN.md, Report progress](docs/DESIGN.md#report-progress) and
[ERRORS.md](docs/ERRORS.md#post-v1progress) for the workflow, recovery
behavior and error mappings.


### Several instances

`docker-compose.yml` runs two service instances (ports 8001 and 8002, with
the fakes) sharing one Postgres database, which shows the service running as
N = 2. Its header has the commands to post a focus day to each instance and
see both plans in the one database:

```sh
docker compose up --build -d
docker compose down -v   # when done
```

### Run the agent locally with Docker

From `product/`, export `GEMINI_API_KEY` in your shell, then start the agent:

```bash
docker compose --profile agent up --build -d agent
```

Open http://localhost:8003/docs and send `{"question": "What is the status of issue demo-1?"}` to `POST /v1/agent/messages`. The answer depends on the approved plans in your local database. To use a different Gemini model, set `GEMINI_MODEL` before starting the container. `AGENT_MAX_CONCURRENT_RUNS` (default 3) limits how many runs one agent instance handles at once; the next request gets 429 `agent_busy`.

To load test the stack with a fake Gemini, see [docs/LAUNCH.md](docs/LAUNCH.md#103-declared-load-tested).

### Real providers

Or use the terminal interface, `focus-day`, which fills in the request
from a form, shows the proposed plan on a day timeline, books it when you
press `b` and retries with `replay` for you: see [tui/README.md](tui/README.md).

Real providers are connected per user once their connectors exist
(#112 Trello, #113 Google Calendar, #114 Dropbox): set the three real
`*_CONNECTOR` values and each user connects their own accounts. The run
recorded in [evidence/focus-day-live.md](docs/evidence/focus-day-live.md)
predates per-user connections (#111) and used shared developer credentials,
which the service now refuses.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `GET /healthz` | Liveness: the process is serving |
| `GET /readyz` | Readiness: configuration loaded; reports the deployed commit |
| `POST /v1/focus-day` | The operation: propose a plan, then confirm it to book it; request, response and errors in [DESIGN.md](docs/DESIGN.md) and [ERRORS.md](docs/ERRORS.md) |
| `POST /v1/progress` | Propose and confirm progress reports, complete issues and record remaining work; see [DESIGN.md](docs/DESIGN.md#report-progress) |
| `GET /v1/issue-status` | Whether an issue is scheduled, how much is left, and whether its block passed with no report. The issue is looked up in your own Trello list (one you cannot see is a 404, as if it did not exist), and `owner` is the plan owner's display name (`owner_is_you` says whether that is you). Without `day`, the block and `day` are those of the newest plan. Read-only; exactly one of `issue_id` and `title`, and an optional `day` ([DESIGN.md](docs/DESIGN.md#issue-status), [ERRORS.md](docs/ERRORS.md#get-v1issue-status)) |
| `GET /auth/start` | Browser: begins "Continue with Google" through Clerk. Query: `redirect_uri=http://127.0.0.1:<port>/callback`, `state`, `code_challenge`, `code_challenge_method=S256` (the terminal's PKCE). Redirects to Clerk |
| `GET /auth/callback` | Browser: Clerk's redirect back. Redirects to the terminal's `redirect_uri` with a one-time `code` (60 seconds) and its `state` |
| `POST /auth/token` | `{code, code_verifier, redirect_uri}` → `{access_token, access_expires_in, refresh_token, refresh_expires_in, user: {id, display_name}}`. Access tokens (`fd_at_…`) last 1 hour |
| `POST /auth/refresh` | `{refresh_token}` → new tokens, same shape. The refresh token (`fd_rt_…`) rotates on every use; reusing an old one revokes the session. Sessions end after 30 days without a refresh, 90 days at most |
| `POST /auth/logout`, `POST /auth/logout-all` | `Authorization: Bearer <access token>`. Revoke this session, or every session of the user. 204. Signing out this session is idempotent (for 7 days after the session ends; a sign-in then deletes ended sessions); signing out everywhere needs a valid (unexpired, unrevoked) session, so a revoked token cannot sign the user out elsewhere |
| `GET /v1/me` | `Authorization: Bearer <access token>` → `{id, display_name, created_at, connections}`. `connections` has the same entries as `GET /v1/connections` |
| `PATCH /v1/me` | `{display_name}`: 1 to 40 characters after trimming, no control characters → the account, as for `GET`. Needs a sign-in in the last 15 minutes, otherwise 403 `reauthentication_required` (refreshing does not count) |
| `DELETE /v1/me` | `{"confirm": true}` → 204. Deletes the account and everything stored for it, and the Clerk user. Needs a sign-in in the last 15 minutes ([DESIGN.md, Account lifecycle and data removal](docs/DESIGN.md#account-lifecycle-and-data-removal)) |
| `POST /v1/connections/{provider}` | Signed in. Start connecting `trello`, `google_calendar` or `dropbox` → `{authorize_url, expires_at}` (10 minutes). Unknown provider: 404 |
| `GET /v1/connections/{provider}/callback` | Browser: the provider's redirect back (`code`, `state`). Stores the connection under the user who started it and shows "Connected as <account>"; any problem shows a 400 page and stores nothing ([ERRORS.md](docs/ERRORS.md#connection-errors)) |
| `GET /v1/connections` | Signed in. For each provider: `{provider, status: connected \| reconnect_required \| not_connected, account_label, scopes, connected_at, settings}`. Never tokens |
| `GET /v1/connections/trello/lists` | Signed in, Trello connected. The caller's open boards and lists, read with their own token: `[{board_id, board_name, lists: [{list_id, list_name}]}]`. 409 `reconnect_required` if Trello is not connected or rejects the token; retryable 502 `provider_error` on a 429 or 5xx |
| `PUT /v1/connections/trello/settings` | Signed in, Trello connected. `{"list_id"}` (nothing else: 422) chooses the list to plan from; only a list in the caller's own `/lists` is accepted (404 otherwise). Returns the connection (`settings.list_id`). Until a list is chosen, focus-day, issue-status and progress answer 412 `precondition_failed` with a detail on `list_id` |
| `DELETE /v1/connections/{provider}` | Signed in. Disconnect: deletes the connection (and, for `trello` or `google_calendar`, the user's saved plans), then revokes it at the provider → 200 `{revoked_at_provider}` (plus `revoke_url` if revoking failed); 204 if there was no connection |

Sign-in errors and the 401 `unauthenticated` response are in
[ERRORS.md](docs/ERRORS.md#sign-in-errors), the account errors in
[ERRORS.md](docs/ERRORS.md#account-errors). `/v1/focus-day`,
`/v1/progress`, `/v1/issue-status` and the connection endpoints (except the
browser callback) require a session.

```sh
curl -s -X PATCH $API/v1/me -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"display_name": "Tyler A."}'
curl -s -X DELETE $API/v1/me -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"confirm": true}'
```

After the focus-day request above, with the fakes:

```sh
curl -s 'localhost:8000/v1/issue-status?title=design&day=2026-11-19' \
  -H "Authorization: Bearer $TOKEN"
```

## Checks

The same checks run in CI (`.github/workflows/ci-product.yml`):

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests scripts
uv run pytest
```

The tests use the fakes and need no credentials or network. They include
the planner, every adapter error mapping, propose and confirm (including
a plan that changed in between), every focus-day failure and replay path
(including `save_plan`), the startup configuration errors, the
import boundary (`tests/test_import_boundary.py`) and the post-deploy smoke
check against the app in process. The sign-in tests (`tests/auth/`) use a
fake Clerk (a test RSA key, its JWKS and a token endpoint behind
`httpx.MockTransport`) and run on both the in-memory and the Postgres store.

The security suite (`tests/security/`, #119) is the Level 4.1 Verification
list as tests, one module per heading, with two users on the real app and
a log and response-body secret scan on every test. Run it alone with
`uv run pytest tests/security -v`; [docs/evidence/level4-1-verification.md](docs/evidence/level4-1-verification.md)
maps each bullet to its test or evidence.

Progress tests (`tests/test_progress.py`) cover read-only proposals,
confirmed actions, input validation, approval mismatches, identical
retries, partial provider failures, recovery, missing external resources
and safe failure logging. The focus-day tests also cover scheduling
adjustments based on stored remaining percentages.

The state store, migration and multi-instance tests (`tests/test_store.py`,
`tests/test_schema.py`, `tests/test_multi_instance.py`, the Postgres half of `tests/auth/`, and a
few in `tests/test_health.py`) also
need a Postgres they can wipe. Without `TEST_STATE_DB_URL` they are
skipped; CI always runs them. To run them locally, use a separate database
on the compose server:

```sh
docker compose up -d db
docker compose exec db createdb -U focus_day focus_day_test   # once
TEST_STATE_DB_URL=postgresql://focus_day:focus_day@localhost:55432/focus_day_test uv run pytest
```

Other checks:

| Check | Command | Needs |
| --- | --- | --- |
| Image and startup checks, as in a release | `product/scripts/disposable_env.sh` (from the repository root) | Docker |
| Terraform | `cd infra && terraform init -backend=false && terraform validate && terraform test` | Terraform 1.17.1 |
| Dropbox live round trip | `uv run python scripts/dropbox_roundtrip.py` | Dropbox test credentials ([evidence](docs/evidence/dropbox-roundtrip.md)) |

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

New to Focus Day? Start at the
[landing page](https://tyler-arciniaga.github.io/OSPSD-Team-4/): a demo,
install commands for each OS and the first steps. Its source is in
[site/](../site/README.md).

| Document | What it covers |
| --- | --- |
| [Landing page](https://tyler-arciniaga.github.io/OSPSD-Team-4/) ([source](../site/README.md)) | Public page for new users: demo, install per OS, getting started, what's new |
| [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) | New users: sign in, connect accounts and run a scenario on the deployed product |
| [docs/API.md](docs/API.md) | The API contract: request fields, a sample request and its response, the invalid-input error, where to check each provider, every endpoint |
| [docs/AGENT_LEVEL3.md](docs/AGENT_LEVEL3.md) | Agent workflows, review controls, test evidence and the Gemini evaluation command |
| [docs/DESIGN.md](docs/DESIGN.md) | Architecture, a real request trace, decisions, failure modes |
| [docs/AGENT.md](docs/AGENT.md) | Level 3 model choice for workflow selection, estimates, progress reports and issue matching |
| [docs/ERRORS.md](docs/ERRORS.md) | Every error the service can return, and every startup error |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | The release pipeline, Terraform and the one-time human setup |
| [docs/evidence/](docs/evidence/) | Recorded runs and checks; what each file shows is in [Evidence](#evidence) below |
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
is a calendar whose second `create` reports an outage, the documented
`create_events` error ([evidence/calendar-failure.md](docs/evidence/calendar-failure.md)
recorded it through a running service, before #111; see
[Evidence](#evidence) for repeating it now).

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

Then, signed in (`$TOKEN`, see [API.md, Before calling
it](docs/API.md#before-calling-it); signing in needs the real Clerk values)
and with each provider connected, set `API=http://localhost:8000` and run
the requests in [docs/API.md](docs/API.md): propose and confirm a focus day,
report progress, ask an issue's status, and replay a run that failed part
way.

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

Every endpoint, with its request, response and errors, is in
[docs/API.md](docs/API.md#all-endpoints).

## Evidence

Recorded runs and checks, in [docs/evidence/](docs/evidence/). Each file
names the commit it ran on, its setup and inputs, and what was expected and
observed. Files marked *historical* were recorded before per-user sign-in
and connections (#109, #111): they name an `assignee` and use shared
developer credentials that the service now refuses. Their result still
holds, but follow the current steps below to repeat them.

**The three Milestone 1 runs**

| Run | File | Commit | What it shows |
| --- | --- | --- | --- |
| Success | [focus-day-live.md](docs/evidence/focus-day-live.md) (historical) | `ae94c6a` | One `POST /v1/focus-day` against real Trello, Google Calendar and Dropbox, with screenshots of each provider; then a replay that changed nothing, and a replay after deleting one event by hand that recreated only that event |
| Provider switch | [storage-swap.md](docs/evidence/storage-swap.md) (historical) | `d18a415` | The same request with storage switched by configuration from Team 3's to Team 1's Dropbox package, no workflow code changed; the doc lands in Dropbox and a replay rewrites it with no new revision |
| Controlled failure | [calendar-failure.md](docs/evidence/calendar-failure.md) (historical) | `d18a415` | A calendar that fails on its second `create`, swapped in by configuration: the 502 names `create_events`, `created` holds the first event, the doc is not written, and a replay creates only the missing events |

**Other evidence**

| File | What it shows |
| --- | --- |
| [partner-installs.md](docs/evidence/partner-installs.md) | The three contracts and three implementations install together from their tags and resolve to the expected commits |
| [dropbox-roundtrip.md](docs/evidence/dropbox-roundtrip.md) (historical) | Team 3's package against a real Dropbox: create, read, replace and delete, and that `create` makes missing folders |
| [tui-walkthrough.md](docs/evidence/tui-walkthrough.md) (historical), [tui-focus-day-partial.svg](docs/evidence/tui-focus-day-partial.svg), [tui-focus-day-retry.svg](docs/evidence/tui-focus-day-retry.svg) | The terminal app with the in-memory fakes: a calendar outage on block 2 shown on screen, then finished with Retry without booking anything twice. (Its teammate-walkthrough section is still pending) |
| [clerk-setup.md](docs/evidence/clerk-setup.md), [clerk-signin.png](docs/evidence/clerk-signin.png) | The real Clerk instance's settings and one real Google sign-in, checked against the fake Clerk the tests use |
| [trello-oauth.md](docs/evidence/trello-oauth.md) | Trello OAuth 2.0 checked live: token URL, scopes, refresh rotation, and that revocation does not work for these tokens |
| [level4-1-verification.md](docs/evidence/level4-1-verification.md) | Each Level 4.1 security requirement mapped to the test or evidence that checks it |
| [agent-scripted.jsonl](docs/evidence/agent-scripted.jsonl), `agent-gemini-*.jsonl` | Level 3 agent evaluation records: the scripted scenarios, and the live Gemini runs with the failed retry and the fix ([AGENT_LEVEL3.md](docs/AGENT_LEVEL3.md)) |
| [load-2026-12-02/](docs/evidence/load-2026-12-02/) | The Locust load test on the compose stack: request counts, latency percentiles, failures ([LAUNCH.md](docs/LAUNCH.md#103-declared-load-tested)) |
| [alert-google-chat.md](docs/evidence/alert-google-chat.md) | The production Grafana alert firing and resolving in the team's Google Chat space |

**Repeating the three runs on the current code**

- **Success:** sign in, connect the three real accounts, choose a Trello
  list, and run the sample request in
  [API.md](docs/API.md#sample-request). Check each provider as in
  [API.md, Checking the result](docs/API.md#checking-the-result-in-each-provider).
- **Provider switch:** restart the service with
  `DROPBOX_CONNECTOR=ospsd_team4_product.connectors.dropbox:Team1DropboxConnector`,
  reconnect Dropbox, and send the same request for another day. Both storage
  connectors are also tested in `tests/connections/test_dropbox_connector.py`.
- **Controlled failure:** run
  `uv run pytest tests/test_focus_day.py -k "calendar_failure_on_block_two or replay_after_a_calendar_failure or doc_failure_after_events or save_failure"`.
  They make the calendar fail on block 2 of 3, the doc write fail after
  every event, and the plan save fail, then check the error body and that a
  replay creates only the missing events.
  `FakeGoogleCalendarOutageConnector` fails the same way, but its OAuth
  server is in memory, so it can only be connected from tests.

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
| Security scanning (`.github/workflows/security.yml`) | `uvx semgrep --config p/python --error product/src app` and `gitleaks detect --source . --redact --verbose` (from the repository root) | `uv` and `gitleaks` |

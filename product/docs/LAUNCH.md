# Level 5 readiness record

This is the readiness record for HW3 Level 5 (issue #163). It follows one launch target from its declared load to a launch decision. Section 10.6 records the alert drill and the pending independent backup restore.

## Launch target

### Audience

The launch is progressive. Tyler decides when to move to the next cohort.

1. **Team 4.**
2. **Graders and sister teams.** Each sister team shares one Google account. This keeps us under the Clerk development instance's 100-user cap and under Google's 100-test-user cap for an unverified app.
3. **The class**, each person signing in individually.

How a cohort is advanced and stopped is in [10.5](#105-a-release-can-be-stopped).

### Declared load

The load test uses **10 simulated users for 15 minutes**. Each user does three things.

| Activity | Rate per user | Requests |
| --- | --- | --- |
| Browse | One request every 10 s, rotating through `GET /v1/me`, `GET /v1/connections` and `GET /v1/issue-status` | 6 per minute |
| Agent task | One task every 3 minutes (`POST /v1/agent/messages`) | See [the trace](#1-the-request-path-per-journey) |
| Direct focus day | One `POST /v1/focus-day` propose and one confirm every 5 minutes, each time for a different day | 0.4 per minute |

Resulting rates:

- Users' clients send about **1.1 requests per second**: 1.0 browse, 0.07 direct focus day and 0.06 agent.
- The product API sees about **1.5 requests per second** (87 per minute), because each agent task makes about 7 product API requests of its own.
- The agent service receives **3.3 tasks per minute** (10 users, one task per 3 minutes).
- Over 15 minutes that is about 900 browse requests, 50 agent tasks, 30 propose and confirm pairs and 1,310 product API requests.

Traffic mix at the product API. The agent split is an assumption: half of the tasks are lookups, a quarter are focus-day previews and a quarter are progress previews.

| Request | Per minute | Share |
| --- | ---: | ---: |
| `GET /v1/me` (browse) | 20.0 | 22.9 % |
| `GET /v1/connections` (browse) | 20.0 | 22.9 % |
| `GET /v1/issue-status` (browse 20.0, agent lookups 1.7) | 21.7 | 24.8 % |
| `GET /v1/agent-context` (agent) | 13.3 | 15.3 % |
| `PUT /v1/agent-context` (agent) | 6.7 | 7.6 % |
| `POST /v1/focus-day` (direct propose 2.0, confirm 2.0, agent preview 0.8) | 4.8 | 5.5 % |
| `POST /v1/progress` (agent preview) | 0.8 | 1.0 % |
| **Total** | **87.3** | **100 %** |

The test runs for 15 minutes at this load. It is followed by a burst stage with 3 times the users (30) arriving at once. The burst is tested in [10.3](#103-declared-load-tested).

## 10.1 Launch criteria

Each target is a number, a window and a method. Status comes from the 10.3 run.

| Metric | Target | Justification | How measured | Status |
| --- | --- | --- | --- | --- |
| API latency, ordinary requests (`/v1/me`, `/v1/connections`, `/v1/issue-status`, `/v1/agent-context`) | p95 at most 500 ms, p99 at most 1.5 s, over the 15-minute declared stage. Cold starts on Render's free plan are excluded and reported separately (#162). | User need. The TUI shows these in screens a person is waiting on, and 0.5 s feels immediate. A request makes 3 to 15 short Postgres statements ([trace](#1-the-request-path-per-journey)), so tens of milliseconds are expected. | Locust, per operation, against the local compose stack. | **Met** in the local test: p95 70 ms and p99 125 ms over 898 requests ([10.3](#103-declared-load-tested)). Not yet measured against Render. |
| Agent task completion time, excluding human approval | p95 at most 10 s, over the declared stage. Every run is bounded by `RUN_SECONDS = 50`. | Measured model-side p95 is 2.36 s for a whole task ([below](#2-measured-model-usage-per-task)). Add about 7 product requests at the 0.5 s API target (3.5 s at most if they were all sequential and all at p95) for 5.9 s, and leave about 40 % for Gemini variance. | Locust, time from `POST /v1/agent/messages` to its response. | **Met** with the fake Gemini: p95 2.24 s over 44 tasks. A small real-Gemini pass agrees: 4 of 4 tasks answered, the slowest in 1.65 s ([10.3](#real-gemini-pass)). |
| Unexpected error rate | Fewer than 1 % of requests at the declared load (13 of 1,310) are 5xx or time out, excluding 429s. | User need: a signed-in user should rarely see a failure that is not their own doing. At the declared load every per-user limit has more than 10 times headroom, so any failure is unexpected. | Locust failure count, with 429 responses recorded as their own result. | **Met**: 0 failures in 1,222 requests at the declared load, and 0 in the whole run (2,140). |
| 429 rejections | Reported separately. At the declared load, 0 `rate_limited`, which means no user is near their own limit. Under the burst, a 429 is acceptable if it has a clear message and a `Retry-After` header. | Capacity estimate: per-user demand is about 9 requests per minute against 120 ([below](#3-demand-at-the-declared-load-against-the-limits)). The burst exceeds what the free Gemini quota can serve, so refusing early is the intended behavior. | Locust counts `rate_limited` and, from 10.3, `agent_busy` as their own results, and checks the header and message. | **Met** for what was tested: 0 `rate_limited` and 0 `agent_busy` at the declared load. In the burst, 15 `agent_busy` rejections, each with `Retry-After-Sec` and the message. Known gap, not covered by the test: today a Gemini 429 reaches the user without `Retry-After` or a clear message ([below](#5-the-tightest-constraint-and-the-code-that-enforces-it)). |
| Task correctness | 100 % of the 20 live agent evaluation cases pass on a run with no Gemini 429s (20 of 20), and 4 of 4 scripted scenarios pass. | Measured: all 4 scripted scenarios passed, and every one of the 20 live trial IDs has a passing run, with two separate 11 of 11 runs after the routing fix ([AGENT_LEVEL3.md](AGENT_LEVEL3.md#results)). Of the 32 tasks in which Gemini answered every call, 31 passed. The target is not lower than this. | `scripts/evaluate_agent.py` (`--live` for Gemini), as in [AGENT_LEVEL3.md](AGENT_LEVEL3.md#running-the-evaluation). | Met at Level 3. Re-run on the release candidate. |
| Isolation and approval | 0 cross-user reads and 0 confirms without a valid approval, during and after the load. | The rubric's section 9 checks must hold under load, not only in a quiet test. | Locust assertions, plus `tests/security/` re-run against the same stack. | **Met**: 0 breaches in 497 checks, and the security suite passed during and after the burst. |

### Launch-week outcomes

These are the three outcomes of the product brief ([RFD](RFD.md#success-metrics-and-guardrails), [#189](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/189)). The product API counts them, so the TUI and the agent are both covered. A target is judged only once the sample is at least 10. Read them in the Grafana row "Launch-week outcomes" ([observability](../observability/README.md)).

What users did in launch week (2026-12-03 to 2026-12-09) is in the [launch-week report](LAUNCH_REPORT.md). Production did not export these metrics that week, so the report rebuilds them from the database.

| Metric | Target | Justification | How measured | Status |
| --- | --- | --- | --- | --- |
| Plan the day: proposals confirmed | At least 60 % of proposals are confirmed | RFD assumption 1: if title-only estimates are good enough, users approve plans without heavy edits and without asking again. The brief is a first launch with no baseline, so most proposals should be approved, but the bar leaves room for people who only look. | `focus_day_confirms` over `focus_day_proposals`, on the dashboard row. | Not yet measured |
| Report progress: confirmed unchanged | At least 70 % of progress proposals are confirmed with the actions unchanged | The parsed actions come from a short, structured report, so they should be right more often than a whole day's plan. A confirm with edited actions is `changed` and does not count. | `progress_confirms` over `progress_proposals`, on the dashboard row. | Not yet measured |
| Ask about an issue: answered from a plan | At least 70 % of questions are answered from an approved plan | Users mostly ask about issues they have already planned for the day, so most questions should find an approved plan. A question about an unplanned issue gets "no approved plan", and an unclear title is ambiguous. Both are correct answers, which is why the bar is not higher. | `issue_status_answers{status="answered"}` over all `issue_status_answers`, on the dashboard row. | Not yet measured |

Failed live tasks, checked against the data with the command in [section 2](#2-measured-model-usage-per-task): 13 of the 44 logged tasks failed. 12 of them contain a Gemini 429 and no passing task does, so those failures were the free-tier quota. The 13th is trial `progress-4`, where Gemini looked up the issue before proposing progress. It got all four answers (HTTP 200) and failed on the unneeded lookup. The routing instruction was changed, and the trial passed afterward.

## 10.2 Capacity across the request path

### 1. The request path per journey

One agent task goes through these hops:

1. The TUI sends `POST /v1/agent/messages` to the agent service ([main.py](../src/ospsd_team4_agent/main.py#L77-L116)). The agent holds no state of its own and forwards the user's bearer token.
2. The agent loads and saves the conversation through the product API (`GET` and `PUT /v1/agent-context`, [conversation.py](../src/ospsd_team4_agent/conversation.py#L39-L69)). It also does a `GET` before each model call and each tool call, to check that the run was not cancelled (`check_active`, [main.py](../src/ospsd_team4_agent/main.py#L93-L95)).
3. The agent calls Gemini `generateContent` ([gemini.py](../src/ospsd_team4_agent/gemini.py#L131)), up to 4 times per task.
4. A tool call goes to the product API (`/v1/issue-status`, `/v1/focus-day` or `/v1/progress`).
5. The product API calls Trello, Google Calendar or Dropbox with the user's own tokens, and reads and writes Postgres.

Counts per journey, read from the code. A task with `T` model calls and `C` tool calls makes `3 + T + 2C` product API requests: one load and one save at the start, one `check_active` per model call and per tool call, one tool request per tool call, and one final save. Every product API request counts against the `api` scope (120 per minute per user). A request that goes through `write_user` also counts against `write` (20 per minute per user): `PUT /v1/agent-context`, `POST /v1/focus-day` and `POST /v1/progress`, whether they propose or confirm ([dependencies.py](../src/ospsd_team4_product/auth/dependencies.py#L46-L62)).

| Journey | Model calls | Product API requests (`api` / `write`) | Trello | Calendar | Dropbox | Postgres statements (each its own pooled transaction) |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| Agent lookup (`get_issue_status`) | 2 | 7 (7 / 2) | 1 | 0 | 0 | 26 to 28 |
| Agent focus-day preview | 2 | 7 (7 / 3) | 1 | 0 | 1 | about 36 |
| Agent progress preview | 2 | 7 (7 / 3) | 0 | 0 | 0 | about 33 |
| Direct focus-day propose | 0 | 1 (1 / 1) | 1 | 0 | 1 | about 16 |
| Focus-day confirm | 0 | 1 (1 / 1) | 1 | one per block, about 3 | about 3 | about 17, plus one extra connection |
| Browse: `/v1/me` | 0 | 1 (1 / 0) | 0 | 0 | 0 | about 15 |
| Browse: `/v1/connections` | 0 | 1 (1 / 0) | 0 | 0 | 0 | about 14 |
| Browse: `/v1/issue-status` | 0 | 1 (1 / 0) | 1 | 0 | 0 | 6 to 8 |

How the columns were counted:

- **Model calls** are the typical two: one that chooses a tool and one that writes the answer. The measured mean over all tasks is 2.09 and the maximum is 4 ([below](#2-measured-model-usage-per-task)). A task that needs more tool calls makes more requests by the formula above.
- **Product API requests** use `T = 2` and `C = 1`. That is 4 `GET /v1/agent-context`, 2 `PUT /v1/agent-context` and the tool request. Measured over the 44 evaluation tasks the tool requests average 1.1 per task, so 7 is the typical count.
- **Postgres statements.**
  - Every authenticated `/v1/*` request starts with a session lookup and an `api` counter upsert (2 statements). A write route adds a `write` counter upsert (3). The session's `last_used_at` is also updated, at most once a minute per session ([auth/store.py](../src/ospsd_team4_product/auth/store.py#L339-L365)).
  - `GET /v1/agent-context` adds 1 read, and `PUT` adds 1 write.
  - Each connection read is one statement. `GET /v1/connections` reads each of 3 providers once for its record and 3 more times for `status()`, so 12 reads. `GET /v1/me` adds the account read.
  - Building the providers for an operation reads each needed connection 3 times (`_build`, [connections/service.py](../src/ospsd_team4_product/connections/service.py#L201-L211)): 3 for issue-status, 6 for progress, 9 for focus day. A token refresh adds a locked transaction, but only when a token is about to expire.
  - Issue-status adds 3 reads when an approved plan exists (plans, progress log, remaining percent) and 1 when it does not.
  - A proposal saves its approval (`create_approval`, one transaction with a delete and an insert). A confirm uses it up (`take_approval`, one transaction).
  - Focus-day confirm saves the plan (`save_plan`, one transaction: the plan row, a delete, and one insert per block) and takes a per-user advisory lock on its own connection outside the pool ([store.py](../src/ospsd_team4_product/store.py#L631-L660)).
  - The agent journeys add 4 context reads (3 statements each) and 2 saves (4 each) to the tool request's own count.
- **Calendar and Dropbox on confirm** depend on the data. Calendar gets one `create` per planned block. The eval fixtures plan 3. Dropbox gets a metadata check, then a `replace` that falls back to a `create` for a new document, so 2 to 3 calls.
- A preview is read-only for Calendar: the agent sends no busy intervals, so the planner makes no Calendar call.
- Counts are approximate where noted. They are not instrumented. 10.3 will check them against Postgres and request logs on the compose stack.

### 2. Measured model usage per task

Level 3 evaluation logs are the only measured Gemini data so far: 5 files, `product/docs/evidence/agent-gemini-*.jsonl`, run sequentially with model `gemini-3.5-flash-lite` on the free tier. Reproduce the numbers from `product/`:

```sh
uv run python -m scripts.agent_usage docs/evidence/agent-gemini-*.jsonl
```

Result over all 5 files (44 tasks, 92 model calls):

| Measure | Value |
| --- | --- |
| Tasks, successes | 44, 31 |
| Model calls per task | mean 2.09, max 4 |
| Input tokens per task | mean 1,318, max 3,081 |
| Output tokens per task | mean 85, max 174 |
| Task elapsed time | p50 1.36 s, p95 2.36 s, max 2.50 s |
| Model call latency (92 calls) | p50 0.92 s, p95 2.16 s |
| Gemini 429 turns | 12 |
| Product requests by path | `/v1/issue-status` 35, `/v1/progress` 8, `/v1/focus-day` 5 |

The script prints the same figures per scenario (focus, lookup, injected lookup, progress). Percentiles use the nearest-rank method. A turn with a 429 has no usage, so it counts as 0 tokens but still counts as a model call and as latency.

**Logging in the agent.** From this change, the agent logs token counts for every Gemini call, so the numbers above can be re-measured from real runs without the evaluation harness. Example lines:

```
agent_model turn=1 prompt_tokens=976 output_tokens=28 elapsed_ms=640
agent_stop reason=answer turns=2 calls=1 model_calls=2 prompt_tokens=1551 output_tokens=121 elapsed_ms=1900
```

Counts come from Gemini's `usageMetadata`. A missing count is logged as 0. `thoughtsTokenCount` is added to the output tokens, since Gemini bills thinking tokens as output. The logs hold only numbers, never prompt or model text.

**Approximate cost if we moved to the paid tier** (at $0.30 per 1M input tokens and $2.50 per 1M output tokens). The free tier costs $0.

| | Input | Output | Total |
| --- | ---: | ---: | ---: |
| Mean task (1,318 in, 85 out) | $0.00040 | $0.00021 | **about $0.0006** |
| Largest task (3,081 in, 174 out) | $0.00092 | $0.00044 | about $0.0014 |
| One 15-minute declared-load test (50 tasks) | | | about $0.03 |

### 3. Demand at the declared load against the limits

Declared load: 3.3 tasks per minute and 87 product API requests per minute. Burst: 30 users start a task at once. Per-task figures come from [sections 1](#1-the-request-path-per-journey) and [2](#2-measured-model-usage-per-task).

| Resource | Limit | Demand at declared load | Demand in the burst (30 tasks at once) | Verdict |
| --- | --- | --- | --- | --- |
| Gemini requests per minute | 15 RPM (AI Studio, `gemini-3.5-flash-lite`) | 3.3 x 2.09 = **7 per minute**, 47 % of the limit | 30 x 2.09 = **63 calls** within a few seconds, 4 times the limit | Quota binds. The declared load fits with about 2 times headroom. The burst does not. See [section 4](#4-gemini-free-tier-limits). |
| Gemini tokens per minute | 250K TPM (AI Studio) | 3.3 x 1,318 = 4.4k input and 0.3k output per minute | 30 x 1,318 = 39.5k input tokens at once | Far below, even in the burst (about 17 %). Not a constraint. |
| Gemini requests per day | 500 RPD (AI Studio) | About 105 calls per 15-minute test, 21 % of the limit | Same order again | Binds over a day: about 4 declared-load runs use the whole day's quota. A day of use by the class also counts against it. |
| Trello | 100 requests per 10 s per token (as stated in #163) | 26 per minute for all users, about 2.7 per minute per user (their own token) | One or two requests per user | Far below. |
| Google Calendar | 600 requests per minute per user (as stated in #163) | Only on confirm: about 3 per block, 6 to 10 per minute for all users | One user's confirms only | Far below. A shared Google account per sister team puts several people on one user's limit, but still far below. |
| Dropbox | No fixed number published | About 9 per minute for all users | One or two per user | Not a constraint at this load. |
| Postgres pool | `POOL_MAX_SIZE = 5` connections per instance ([store.py](../src/ospsd_team4_product/store.py#L50)) | 890 statements per minute, 15 per second. At an assumed 10 ms each: about 0.15 connections busy on average | About 30 tasks x 15 statements per second at the same assumed 10 ms: 4 to 5 connections busy | Declared load is fine. The burst can fill the pool and queue statements. Statement time is an assumption that 10.3 measures. |
| Render free plan | 1 instance each for the product, the agent and the database | Mostly idle | Same instance serves all 30 | Cold start after idle (#162), not a throughput limit here. |
| Per-user limits | `api` 120 per minute, `write` 20 per minute | About 9 `api` and 1.2 `write` per user per minute | 7 `api` and 2 to 3 `write` per user in the burst | More than 10 times headroom. Not a constraint. |

Little's law, L = λ·W (average work in flight = arrival rate x time in the system):

- **Agent tasks in flight.** λ = 3.3 tasks per minute = 0.056 per second. W is about 2 s (the measured task p95 is 2.36 s). L = 0.056 x 2 = **about 0.1 task** in flight on average. If every task took the 10 s p95 target, L would be 0.6. If every task hit the 50 s bound, L would be 2.8.
- **Product API requests in flight.** λ = 1.46 per second. Taking an assumed mean of 0.2 s per request (to be measured in 10.3): L = **about 0.3 request**.
- **Postgres connections in use.** λ = 15 statements per second, assumed 10 ms each: L = **about 0.15**.

All of these are far below one instance's capacity. Concurrency is not the bottleneck at the declared load. The Gemini free-tier quota is, because it counts requests and tokens per minute and per day, whatever the concurrency.

### 4. Gemini free-tier limits

Google does not publish the free-tier limits. They are visible only in the AI Studio console for our project. The values below were read from the console for `gemini-3.5-flash-lite` on 2026-12-02.

| Limit | Value | Declared load needs | Burst needs |
| --- | --- | --- | --- |
| Requests per minute (RPM) | 15 | 7 | 63 |
| Tokens per minute (TPM) | 250K | 4.7k (4.4k input, 0.3k output) | 42k |
| Requests per day (RPD) | 500 | About 105 per test run | |

**Evidence that the quota binds.** In the sequential Level 3 evaluation, **12 of 92 model calls (13 %)** were answered with HTTP 429. That run had one task at a time, with no concurrency at all. No other part of the path rejected a request. This fits the 15 RPM limit: a task takes about 2 s and makes about 2 calls, so back-to-back tasks can reach far more than 15 calls in a minute.

RPM is the limit that binds within a test, and RPD binds across a day. A 15-minute declared-load run uses about a fifth of the daily 500, so 10.3 must budget its runs and avoid running on the same day as heavy class use. TPM is not a constraint.

### 5. The tightest constraint, and the code that enforces it

**The tightest constraint is the Gemini free-tier quota.** It was the only limit hit in measured runs, and the burst needs 63 calls where the sequential evaluation already hit it.

Code that enforces limits today:

- **Per user:** the `api` and `write` limits in [`DEFAULT_LIMITS`](../src/ospsd_team4_product/ratelimit.py#L70), counted in Postgres so that every instance shares one count, and applied in [`current_user` and `write_user`](../src/ospsd_team4_product/auth/dependencies.py#L46-L62) through [`enforce`](../src/ospsd_team4_product/ratelimit.py#L186). Over the limit the user gets 429 `rate_limited` with `Retry-After`.
- **Per agent run:** [`RUN_SECONDS`, `MAX_MODEL_INPUT_BYTES` and `MAX_TOOL_CALLS`](../src/ospsd_team4_agent/service.py#L61-L63), and the [4-turn loop](../src/ospsd_team4_agent/service.py#L230), which bound one task to at most 4 Gemini calls, 8 tool calls, 48,000 bytes of input and 50 s.
- **Per Gemini call:** a [30 s timeout](../src/ospsd_team4_agent/gemini.py#L148) and [`maxOutputTokens` of 1,024](../src/ospsd_team4_agent/gemini.py#L137).
- **Postgres:** [`POOL_MAX_SIZE = 5`](../src/ospsd_team4_product/store.py#L50) per instance.

Before 10.3 nothing limited how many agent runs happen at once (the cap is below). When Gemini answers 429 or 5xx, the run ends at once without a retry (`run_agent` in [`service.py`](../src/ospsd_team4_agent/service.py), since commit `38a3d18`). The user gets the answer "The model is busy. Nothing was changed; try again in a minute.", and any preview from that run is dropped (`test_gemini_busy_ends_run_even_after_preview`). The answer has no `Retry-After`. A Gemini timeout still becomes 504. (Before `38a3d18`, a Gemini 429 was passed through as HTTP 429 "The upstream request did not complete successfully.")

**The agent concurrency cap** is `AGENT_MAX_CONCURRENT_RUNS` ([`run_slot`](../src/ospsd_team4_agent/main.py)), added in 10.3, default **3**. The reasoning:

- Declared load needs 0.1 runs in flight on average, and 0.6 if every run took 10 s.
- In the worst case a run holds its slot for the whole `RUN_SECONDS = 50`. A cap of 3 still finishes 3 x 60 / 50 = **3.6 tasks per minute** then, which is above the declared 3.3. A cap of 2 would not (2.4).
- Beyond 3, extra runs add Gemini and Postgres load that the free quota cannot serve anyway. In the 30-user burst it admits 3 tasks, which is about 6 Gemini calls, within the 15 RPM limit, and refuses 27 at once with a clear message.
- The cap limits concurrent runs, not requests per minute. It reduces the burst but does not guarantee the free-tier RPM: 3 runs that each finish in about 2 s and restart at once could make up to about 180 calls a minute, far above 15. The Gemini 429 handling above still matters.

### 6. Limitations

- The 44 tasks are a small sample, run one at a time, on the free tier, with 12 of them cut short by 429s.
- Evaluation latency (`elapsed_s`, `latency_s`) covers the model and local fake providers. It excludes real Trello, Calendar and Dropbox latency, the network between our Render services, and cold starts.
- The evaluation logs predate the new token logging. The numbers come from `usageMetadata` recorded by the evaluation harness, not from the agent's own logs.
- The product API request and Postgres counts come from reading the code. They are approximate where they depend on data (plan size, whether a plan exists, token refresh) and are not yet instrumented.
- The agent split (50 % lookups, 25 % each preview) and the 10 ms statement time are assumptions. The browse rotation and the 5-minute direct focus day are choices, made to give enough samples in 15 minutes.
- Tokens per task depend on prompt size. The system instruction has grown since these logs were recorded, so recent tasks use more input tokens.
- Gemini's quota limits were read once from the AI Studio console (15 RPM, 250K TPM, 500 RPD). Google can change free-tier limits without notice, so 10.3 re-reads them before the test.
- The 7-day claim window (`CLAIM_WINDOW_DAYS`), after which a teammate's plan no longer hides a card from focus-day, is an estimate chosen without usage data. It may change if test users' behavior contradicts it. There is no override to take over a claimed card.
- Two users confirming plans that contain the same card at almost the same moment can both book it, because the per-user write lock does not cover it. This is accepted for now and will be handled if it is seen in production.
- Third-party limits (Trello, Calendar) are taken from the issue text and not re-verified here.

## 10.3 Declared load tested

The declared load ran for 15 minutes against the local compose stack, followed by the burst and a short return to the declared load. Every number below comes from one run on 2026-12-02. The raw data is in [evidence/load-2026-12-02](evidence/load-2026-12-02/).

### How to reproduce

From `product/`. The stack uses the fake Gemini and connectors that accept the seeded users ([loadtest/](../loadtest/)).

```sh
docker compose --env-file loadtest/loadtest.env --profile agent --profile loadtest up -d --build
docker compose exec db psql -U focus_day -c "CREATE DATABASE security_test"
uv run python -m loadtest.seed --users 40          # writes loadtest/.tokens.json (gitignored)
LOCUST_REQUEST_LOG=loadtest/.results/requests.csv \
  uv run --group loadtest locust -f loadtest/locustfile.py --headless \
  --csv loadtest/.results/full --only-summary      # 15 + 3 + 2 minutes
uv run python -m loadtest.summarize loadtest/.results/requests.csv
# while the burst runs (minutes 15 to 18), and again afterwards:
TEST_STATE_DB_URL=postgresql://focus_day:focus_day@localhost:55432/security_test \
  uv run --group loadtest pytest tests/security
docker compose --env-file loadtest/loadtest.env --profile agent --profile loadtest down -v
```

Use `uv run --group loadtest` for every command in the run: a plain `uv run` removes Locust. If another compose project named `product` is running (for example from another checkout), set `COMPOSE_PROJECT_NAME` first. This run used `loadtest163` after a shared project name let another checkout's `docker compose up` replace the API containers in an earlier attempt; that attempt was discarded and is not reported here.

The security suite creates and truncates its own tables, so it runs against a second database (`security_test`) on the same Postgres server. It starts its own application in the test process. It does not call the running API instances.

### Environment

| Item | Value |
| --- | --- |
| Commit | `717e9da` (branch `feat/163-load-test`). Later commits change documentation only. |
| Host | MacBook with Apple M2, 8 cores, 8 GB memory, macOS 15.7.9 |
| Docker | Docker Desktop, engine 28.0.4. The VM has 8 CPUs and 3.8 GiB. |
| Stack | Postgres 17, two product API instances (ports 8001 and 8002), one agent instance (8003, `AGENT_MAX_CONCURRENT_RUNS` = 3), the fake Gemini. All on the same machine as Locust 2.48.0. |
| Providers | In-memory fake Trello, Calendar and Dropbox, one account per user ([loadtest/connectors.py](../loadtest/connectors.py)). |
| Gemini | The fake: 900 ms per call (plus or minus 20 %), 650 prompt and 40 output tokens per call, no faults ([loadtest/fake_gemini.py](../loadtest/fake_gemini.py)). Real Gemini is [below](#real-gemini-pass). |
| Users | 40 seeded users. Declared stage: 10 users (8 journey, 1 browse-only, 1 retry). Burst: 30 users, 20 more arriving in the same second. |
| Stages | Declared 15 minutes, burst 3 minutes, back to 10 users for 2 minutes. |

What each user class does (all with their own token; API calls alternate between the two instances):

- **Journey user:** browses every 10 s (`/v1/me`, `/v1/connections`, `/v1/issue-status`), asks the agent every 3 minutes (50 % lookup, 25 % focus-day preview, 25 % progress preview), proposes on one instance and confirms on the other every 5 minutes (a different day each time, with a 20 s review in between), and runs the Section 9 checks every minute.
- **Browse-only user:** browses only.
- **Retry user:** browses and asks the agent. On `agent_busy` it waits `Retry-After-Sec` and tries once more.
- Users who arrive in the burst ask the agent at once.

Differences from the plan in [Declared load](#declared-load): only the 8 journey users book focus days (24 propose and confirm pairs, not 30), their first booking is in the first minute, and 44 agent tasks ran in the declared stage (not 50) because the browse-only user asks nothing, so 9 users ask. A progress question uses a day the user has already booked, and a user who has booked nothing yet asks a lookup instead.

### Results

Latency is in milliseconds, from Locust's request log with exact nearest-rank percentiles ([summary.md](evidence/load-2026-12-02/summary.md) has every row). With 44 agent tasks, the p99 is the largest or second largest value. Read it as a maximum, not as a stable percentile.

**Declared stage (15 minutes, 10 users)**

| Operation | Count | Failures | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/me` | 282 | 0 | 28 | 68 | 157 |
| `GET /v1/connections` | 284 | 0 | 26 | 60 | 112 |
| `GET /v1/issue-status` | 284 | 0 | 24 | 71 | 108 |
| `POST /v1/focus-day` (propose) | 24 | 0 | 28 | 80 | 84 |
| `POST /v1/focus-day` (confirm) | 24 | 0 | 20 | 29 | 162 |
| **All API requests** | 898 | 0 | 26 | 70 | 125 |
| `agent task` (lookup) | 24 | 0 | 2,056 | 2,284 | 2,423 |
| `agent task` (focus-day preview) | 15 | 0 | 1,977 | 2,199 | 2,199 |
| `agent task` (progress preview) | 5 | 0 | 1,976 | 2,067 | 2,067 |
| **All agent tasks** | 44 | 0 | 2,004 | 2,238 | 2,423 |

An agent task is about 2 s because the fake Gemini takes 0.9 s per call and a task makes 2 calls. The product API time inside a task is small next to that. The measured mean per product API request was 31 ms for the browse and focus-day operations, against the 200 ms assumed in [10.2](#3-demand-at-the-declared-load-against-the-limits). The agent log shows 126 model calls for 63 answered tasks, exactly 2 per task as assumed.

**Burst stage (3 minutes, 30 users)**

| Operation | Count | Failures | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **All API requests** | 543 | 0 | 26 | 79 | 147 |
| `GET /v1/me` | 153 | 0 | 30 | 117 | 190 |
| **All agent tasks that were admitted** | 14 | 0 | 2,010 | 2,460 | 2,460 |
| `429 agent_busy` (rejected at once) | 15 | 0 | 266 | 369 | 369 |

After the burst (2 minutes, 10 users): 120 API requests, 0 failures, p95 75 ms and p99 139 ms. 5 agent tasks completed, 0 failures.

**Failures and 429s, counted separately**

| Result | Declared | Burst | After | Whole run |
| --- | ---: | ---: | ---: | ---: |
| Failures (5xx, timeouts, any other unexpected status) | 0 of 1,222 requests | 0 of 757 | 0 of 161 | 0 of 2,140 |
| `rate_limited` (429) | 0 | 0 | 0 | 0 |
| `agent_busy` (429) | 0 | 15 | 4 | 19 |

The 4 `agent_busy` responses counted under "After" arrived within 0.3 s of the stage change. They came from burst users whose 3-minute timer fired as the burst ended. All 19 had `Retry-After: 5` (the header has since been renamed `Retry-After-Sec`, same value; the run recorded it under the old name) and the exact message "The planner is busy; nothing was changed. Try again in 5 s.", and Locust failed the run on any 429 without both. The agent log agrees: 19 `agent_busy` lines and 19 responses with status 429 on `POST /v1/agent/messages`, and 63 `agent_stop` lines for the 63 answered tasks ([counts.txt](evidence/load-2026-12-02/counts.txt)).

**Effect on task completion**

| | Tasks attempted | Completed | Rejected `agent_busy` |
| --- | ---: | ---: | ---: |
| Declared | 44 | 44 (100 %) | 0 |
| Burst | 27 | 14 (12 first try, 2 after a retry) | 15, of which 2 retried successfully |
| After | 9 | 5 | 4 |
| Whole run | 80 | 63 (79 %) | 19 |

A rejected task changes nothing: the agent takes its slot before it reads or saves any state, and the unit test checks that the product API sees no request. In the burst the cap refused 15 task requests, each in under half a second (p99 369 ms). The two retries after the header wait both succeeded. Journey users do not retry, so their rejected task was simply not asked again until their next one. The product API stayed fast during the burst (p95 79 ms against 70 ms before), because the agent shed the work before it reached the API.

**Section 9 under load**

| Check | Declared | Burst | After |
| --- | ---: | ---: | ---: |
| User A asks for user B's issue and gets the same 404 as for a missing issue, with no title in the body | 119 | 69 | 16 |
| User A's `/v1/agent-context` holds none of the approval IDs other users have open | 119 | 69 | 16 |
| Confirm with a random approval ID is refused (404) | 24 | 24 | 0 |
| Confirm with another user's open approval ID is refused (404) | 18 | 23 | 0 |
| Breaches | 0 | 0 | 0 |

Every real confirm that followed a refused one succeeded, so a refused attempt did not use up the other user's approval. After the run, Postgres held 48 approved plans on 48 distinct user and day pairs, which equals the 48 confirms Locust saw succeed. `tests/security/` ran twice against the same Postgres server (own database): during the burst, 143 passed and 4 skipped, and after the run, 143 passed and 4 skipped. The skips are the cases that need the in-memory store to restart ([security-burst.txt](evidence/load-2026-12-02/security-burst.txt), [security-after.txt](evidence/load-2026-12-02/security-after.txt)).

The API containers and the agent did not restart during the run.

### Real Gemini pass

**Real Gemini, labelled as real.** Run on 2026-12-02 at commit `5425341` by Tyler, on the same compose stack with the real Gemini endpoint (`gemini-3.5-flash-lite`, free tier) and the load-test fake providers. One user sent 4 questions in sequence, 10 s apart: two lookups and two focus-day previews. Raw log lines: [real-gemini.txt](evidence/load-2026-12-02/real-gemini.txt).

| Measure | Real Gemini (4 tasks, 8 calls) | Fake Gemini used in the load test |
| --- | --- | --- |
| Tasks answered correctly | 4 of 4 (2 lookups, 2 focus-day previews), 0 Gemini 429s | |
| Model calls per task | 2 for every task | 2 |
| Model call latency | p50 0.59 s, mean 0.70 s, max 1.08 s | 0.9 s plus or minus 20 % |
| Agent run time per task (`agent_stop`) | 1.17 s, 1.34 s, 1.64 s, 1.65 s | p50 about 2.0 s end to end |
| Prompt tokens | 1,030 per call, 2,060 per task (mean) | 650 per call |
| Output tokens | 52 per call, 104 per task (mean) | 40 per call |
| Approximate cost at paid rates | about $0.0009 per task (2,060 x $0.30 + 104 x $2.50 per 1M) | |

What this anchors:

- **Latency.** Real calls were faster than the fake's 0.9 s, so the fake did not flatter the task-time result. Four sequential tasks say nothing about the free-tier quota under load: the burst would still exceed 15 requests per minute ([10.2](#4-gemini-free-tier-limits)).
- **Tokens.** Prompts are about 1.6 times the fake's 650 tokens and 1.6 times the Level 3 mean of 1,318 per task, because the system instruction has grown since then ([10.2 limitations](#6-limitations)). At 2,060 tokens per task the declared load needs about 7k input tokens per minute, still far below the 250K TPM limit.
- **Sample.** Four tasks, run once, on one day. They are an anchor, not a percentile.

To repeat it, from `product/`, with the key in the shell:

```sh
GEMINI_BASE_URL=https://generativelanguage.googleapis.com GEMINI_API_KEY="$GEMINI_API_KEY" \
  docker compose --env-file loadtest/loadtest.env --profile agent up -d --build
uv run python -m loadtest.seed --users 5
TOKEN=$(python3 -c "import json;print(json.load(open('loadtest/.tokens.json'))[0]['token'])")
for q in "What is the status of lt01-1?" "Plan my focus day for 2027-03-01" \
         "What is the status of lt01-2?" "Plan my focus day for 2027-03-02"; do
  curl -s -X POST localhost:8003/v1/agent/messages -H "Authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d "{\"question\": \"$q\"}" | head -c 200; echo
  sleep 10    # 15 requests per minute on the free tier, 2 to 4 calls per task
done
docker compose logs agent | grep -E "agent_model|agent_stop"
```

The shell value of `GEMINI_BASE_URL` overrides the fake endpoint in `loadtest.env`. The log lines give each call's latency and tokens and each task's total. The loop leaves out a progress question, which needs a booked day. Tear down with `docker compose --profile agent down -v` and delete `loadtest/.tokens.json`. Without `--profile agent` the agent container, which holds the real key, keeps running.

### Limitations

- **Simulated providers.** Trello, Calendar and Dropbox are in-memory fakes. They add no network time and never fail. The product code, Postgres, sessions, rate limiting and approvals are the real ones.
- **Simulated Gemini.** Apart from the 4-task [real pass](#real-gemini-pass), the fake answers in a fixed 0.9 s with fixed token counts and no faults, so task time is a floor. It does not exercise the free-tier quota of 15 requests per minute, which is the tightest constraint in [10.2](#5-the-tightest-constraint-and-the-code-that-enforces-it). The known gap for a Gemini 429 (no `Retry-After`, no clear message) was not tested and is not fixed here.
- **Local hardware.** One 8 GB laptop runs Postgres, both API instances, the agent, the fake Gemini and Locust. Locust competes for the same CPUs. Render's free instances are slower, have a cold start, and sit on a network, so these latencies are a lower bound for the deployed service.
- **Two API instances on one machine.** This shows that Postgres sharing works and gives a rough latency, but not the behavior of separate hosts.
- **Sample size.** The declared stage has 44 agent tasks and 48 booking requests. The burst has 27 task attempts. Percentiles for them, and every p99, are rough.
- **Light users.** The load is the declared 10 users. It does not test more than 3 concurrent agent runs, longer runs, or users who retry in a loop.
- **The Section 9 checks are black-box probes.** They cover reading another user's issue, another user's open approval, and an unknown approval. The full security suite is the broader check, and it runs in its own process.

## 10.4 Dependency failures and recovery

| Dependency failure | What the user sees | How to detect it | How to recover |
| --- | --- | --- | --- |
| Gemini rate-limits (429) or fails (5xx) | The agent answers "The model is busy. Nothing was changed; try again in a minute." No preview is shown. | The agent's model-call metric counts `http_429` and other `http_<status>` outcomes (Grafana, "Gemini calls by outcome"). | Wait and ask again. If 429s persist, reduce traffic or move to a paid tier ([10.7](#remaining-risks)). Covered by `test_gemini_busy_ends_run_even_after_preview`, not by the controlled tests below. |
| Gemini stalls before returning a tool call | The agent answers “Time limit reached. No changes were submitted.” Resuming the conversation shows the same answer. | The agent records a time-limit stop. In the controlled test, the product received zero workflow requests. | Retry the question once Gemini responds. If Gemini is rate-limiting requests, reduce traffic before retrying. |
| Google Calendar fails while confirming a Focus Day | The booking reports partial completion and lists the events already created. | Check `failed_step`, `created`, `retryable`, and `may_have_applied` in the response. | When Calendar recovers, replay the returned plan with its created-event IDs and connection IDs so the product can finish the missing blocks. |
| Postgres becomes unavailable | Operations that need a session or stored state can fail. The outcome of an interrupted confirmation may be uncertain. | Check product logs for database connection errors. Authentication store failures are recorded as `store_unavailable`. | Restore database connectivity and verify a signed-in read. For an interrupted write, inspect the plan and provider records before retrying. |
| A provider token is revoked | The affected workflow asks the user to reconnect and reports HTTP 409 with `reconnect_required`. | Check the provider and reason in the error response. | Reconnect the affected account, inspect any partial result, and request a fresh preview before approving another change. |
| A Render free service wakes from a cold start | The first request can be slow or time out while the product API or agent starts. | Check `/readyz` on each service, then try a signed-in read. | Once both services are ready, retry the read or preview. If a confirmation timed out, check its outcome before submitting another write. |

### Controlled test results

Both tests passed in 0.30 seconds on macOS with Python 3.14.7 and pytest 9.2.0. The test file was added locally on top of commit `8a7a18880b0efcba875fb62d2b27adf92b07d54d`. The tests exercised the application routes with fake dependencies and in-memory state.

- **Gemini timeout.** We expected the user to receive a timeout answer before the agent dispatched a workflow. The test shortened the deadline to 0.1 seconds and delayed the model response beyond it. The agent returned HTTP 200 with the timeout answer and no proposal. Resuming showed the same answer. The test recorded one model request and zero product workflow requests.
- **Calendar outage.** We expected the first event to survive a failure while creating the second. Confirmation returned HTTP 502 with `status: partial` at `create_events`. The response recorded `demo-1` as `fake-event-1`, and the standup document was still absent. Replay returned HTTP 200, preserved the first event ID, finished with exactly three calendar events, and wrote the document.

The Postgres, revoked-token, and Render cold-start rows describe expected behavior and recovery steps. They were not exercised in this run.

From `product/`, reproduce the two controlled failures with:

```sh
uv run --locked pytest -v tests/test_launch_dependency_failures.py
```

[Controlled tests](../tests/test_launch_dependency_failures.py) · [Earlier Calendar replay evidence](evidence/calendar-failure.md) · [Product error reference](ERRORS.md)

## 10.5 A release can be stopped

### Rollout plan

Tyler (final release coordinator) is the only person who advances a cohort. The support channel is a GitHub Discussions thread.

| Cohort | Who | How they get in | Advance when |
| --- | --- | --- | --- |
| 1 | Team 4, the 5 teammates | Already test users | The release candidate is deployed and the team has used it for at least one day |
| 2 | Graders and sister teams, one shared Google account per sister team | Tyler adds each account as a Google test user and shares the sign-in instructions | The gates below hold for cohort 1 |
| 3 | The class, each person signs in individually | Tyler announces the URL | The gates hold for cohort 2, and only while the Clerk (100 users) and Google (100 test users) caps leave room (see [10.7 risks](#remaining-risks)) |

### Gates

All of these must hold for the current cohort before Tyler advances.

- Unexpected error rate is below the [10.1](#101-launch-criteria) target (fewer than 1 % 5xx or timeouts, 429s excluded), read from the product and agent logs on Render.
- No correctness regression. Tyler spot-checks at least 5 completed agent tasks from the cohort (the proposal matches the request and nothing is written without approval). Tyler also re-runs `scripts/evaluate_agent.py` on the release candidate as in 10.1.
- No sustained Gemini 429s in the agent logs over the last day of the cohort. The Gemini free tier is the tightest constraint (see [section 5](#5-the-tightest-constraint-and-the-code-that-enforces-it)).
- No open support thread reports lost or wrong calendar or plan data.
- Each [launch-week outcome](#launch-week-outcomes) ratio with at least 10 samples is at or above its target on the dashboard row. A ratio with fewer than 10 samples is reported but does not block.

### Stop action

1. Stop advancing and tell the current cohort in the Discussions thread.
2. If the agent misbehaves (bad proposals, Gemini quota exhausted), flip the agent kill switch so new agent runs are refused while reads keep working. Even with the switch on, users can still plan a focus day and check issue status by hand in the TUI's **Focus day** and **Status** tabs, which call the product API directly.
3. If the product API itself is bad, roll back to the known-good release with `uv run python -m scripts.release known-good --repo Tyler-Arciniaga/OSPSD-Team-4 --environment product-production`. Then run **Release (product)** with that commit and digest, per [DEPLOYMENT.md, Roll back](DEPLOYMENT.md#roll-back). A rollback does not undo calendar events or docs that a faulty release created.
4. Resume the rollout only after the gates hold again.

### Stop switch

PR #168 added the shared PostgreSQL control. Follow the
[operator instructions](DEPLOYMENT.md#operate-the-agent-kill-switch).
Check the flags with `--list`, pause with `--disable agent --reason "Investigating"`,
and inspect work already admitted before using `--enable agent`. Check the flags
again and verify a signed-in lookup before resuming rollout.

The [two-instance drill](../tests/test_agent_kill_switch.py) ran on base
`7ed3dd1` with disposable PostgreSQL 16.2, scripted Gemini and fake providers.
The operator CLI entry point disabled and re-enabled the shared flag.

| Phase | Observed result |
| --- | --- |
| Enabled | A signed-in user booked a test plan. The second instance reported the agent enabled. |
| Paused | A new agent message returned 503 with “The agent is turned off. Use the Focus day or Status tabs.” Direct `/v1/me` and `/v1/issue-status` returned 200. The lookup answered for the saved plan. |
| Resumed | The same question returned 200. With progress separately disabled, only lookup ran. Re-enabling progress restored the action preview without restarting either instance. |

From `product/`, set `TEST_STATE_DB_URL` to a disposable test database.
The fixture empties its tables. Run
`uv run --locked pytest -q tests/test_agent_kill_switch.py tests/test_agent_switch.py`.
All 13 tests passed with zero skips.
A second run on macOS with a disposable Docker Compose database passed all 13 tests in 0.94 seconds with zero skips. This rehearsal exercised the API routes
in process. Deployment and cohort advancement remain separate decisions.

## 10.6 Detection and recovery

### Runbook: service down

#### Disposable environment (local Docker)

The disposable Focus Day API runs locally in Docker and exposes
its `/readyz` endpoint through a temporary Cloudflare Tunnel.
Production is unaffected by this drill.

**Detection**

- Grafana Synthetic Monitoring checks `/readyz` every 5 minutes
  from North Virginia with a 10-second timeout.
- The check expects HTTP 200.
- Grafana evaluates the latest probe result every minute and
  fires when it falls below 0.5, with no pending period.
- Notifications are sent to the OSPSD Team 4 Alerts Google Chat
  space, including this runbook link.

**Recovery**

1. Confirm the Cloudflare Tunnel and health check proxy are running.
2. From the `product/` directory, check the container status:

   ```bash
   docker compose --env-file /dev/null -p focus-drill ps -a
   ```

3. Restart the stopped API service:

   ```bash
   docker compose --env-file /dev/null -p focus-drill start api-a
   ```

4. Verify readiness:

   ```bash
   curl -i http://localhost:8001/readyz
   ```

5. Confirm HTTP 200, verify the Grafana check returns to UP,
   and confirm the resolved notification arrives in Google Chat.

#### Disposable environment (Render)

**Target:** the disposable product service. Find its `SERVICE_URL` in the
`product-disposable` GitHub environment. Confirm the service name in Render
before starting the drill.

1. In Grafana Cloud Synthetic Monitoring, create an HTTP check for the
   disposable service's `/readyz` endpoint. Expect HTTP 200. Record the probe,
   interval, timeout, and how long the check must fail before alerting.
2. Route the alert to a contact point the responder can receive. Enable
   resolved notifications. Include this runbook's URL in the alert:
   `https://github.com/Tyler-Arciniaga/OSPSD-Team-4/blob/main/product/docs/LAUNCH.md#runbook-service-down`.
   While this change is under review, use the branch link.
3. Confirm the check is passing. Record the current UTC time, deployed commit,
   and service name. Announce the start of the disposable-service drill.
4. Suspend the **disposable** service in Render. Record when you suspended it,
   when Grafana reported the failure, and when the responder actually received
   the notification. A red dashboard alone does not establish delivery.
5. Resume the same service. For this suspension drill, resuming it is the
   recovery action. If readiness still fails, inspect the service events and
   startup logs. For a release regression, use the rollback procedure in
   [DEPLOYMENT.md](DEPLOYMENT.md) with the disposable target.
6. Verify `/readyz` returns 200 and reports the expected commit. Confirm the
   synthetic check passes again and the resolved notification arrives. Record
   both times. Report the recovery in the same channel used to announce the drill.

### Runbook: back up and restore product state

**Prerequisites:** authorized access to the production state database's
External URL, a compatible `pg_dump` client, Docker Compose, and `uv`.
Use an approved machine for handling production data. Record the database's
creation and expiry dates from Render. Choose a time when an approved plan
with at least one block exists so the restored application has something to read.

Run the block below from `product/` in **zsh**. It prompts privately for the
source URL, creates a custom-format dump outside the repository, and restores
it into a fresh local Compose database container on a random loopback port.
The container and temporary dump are removed when the block exits. The source
database is used only by `pg_dump`.

```sh
(
  set -eu
  set -o pipefail
  umask 077
  command -v pg_dump >/dev/null
  docker compose config --services | grep -qx db

  drill_dir=$(mktemp -d)
  drill_container=""
  cleanup() {
    if [[ -n "$drill_container" ]]; then
      docker rm -fv "$drill_container" >/dev/null || echo "Remove drill container: $drill_container"
    fi
    rm -f "$drill_dir/state.dump"
    rmdir "$drill_dir"
  }
  trap cleanup EXIT

  read -rs 'source_url?Paste the production Postgres External URL, then press Enter: '
  echo
  [[ -n "$source_url" ]]
  date -u '+Backup started %Y-%m-%dT%H:%M:%SZ'
  PGDATABASE="$source_url" PGSSLMODE=require pg_dump \
    --format=custom --no-owner --no-privileges --file="$drill_dir/state.dump"
  unset source_url
  date -u '+Backup finished %Y-%m-%dT%H:%M:%SZ'

  date -u '+Recovery started %Y-%m-%dT%H:%M:%SZ'
  drill_container=$(docker compose run -d --no-deps -p '127.0.0.1::5432' db)
  for attempt in {1..60}; do
    docker exec "$drill_container" pg_isready -h 127.0.0.1 -U focus_day -d focus_day >/dev/null && break
    sleep 1
  done
  docker exec "$drill_container" pg_isready -h 127.0.0.1 -U focus_day -d focus_day
  docker exec -i "$drill_container" pg_restore \
    --username=focus_day --dbname=focus_day --no-owner --no-privileges \
    --single-transaction --exit-on-error < "$drill_dir/state.dump"

  drill_port=$(docker port "$drill_container" 5432/tcp | awk -F: '/^127\.0\.0\.1:/ {print $NF}')
  [[ -n "$drill_port" ]]
  DRILL_URL="postgresql://focus_day:focus_day@127.0.0.1:$drill_port/focus_day" \
    uv run --locked python - <<'PY'
import os

import psycopg
from ospsd_team4_product.store import PostgresStateStore

url = os.environ["DRILL_URL"]
with psycopg.connect(url) as conn:
    row = conn.execute(
        "SELECT user_id, day, count(*) FROM plan_blocks "
        "GROUP BY user_id, day ORDER BY day DESC, user_id LIMIT 1"
    ).fetchone()
if row is None:
    raise SystemExit("No saved plan blocks in the backup. Record this and repeat with a known plan.")

user_id, day, expected_count = row
store = PostgresStateStore.connect(url)
try:
    plan = store.get_plan(user_id, day)
    if plan is None or len(plan) != expected_count:
        raise SystemExit("The application could not read the expected restored plan.")
    print(f"Restored plan read through the product store: {len(plan)} block(s).")
finally:
    store.close()
PY
  date -u '+Recovery verified %Y-%m-%dT%H:%M:%SZ'
)
```

Record the verified recovery duration from **Recovery started** through
**Recovery verified**. The dump captures a database snapshot. Changes committed
after that snapshot can be lost. For the drill, use the backup start time as a
conservative reference and report the gap to the simulated incident.
Record only elapsed times, counts, and errors with sensitive details removed.

### Rehearsal evidence

#### Disposable Docker alert drill (December 16, 2026)

Chan Kang stopped only the Focus Day API with `docker compose --env-file /dev/null -p focus-drill stop api-a` from `product/`. The proxy and tunnel stayed up. The public readiness check returned HTTP 503. Chan restarted the API using the [Docker recovery procedure](#runbook-service-down). The drill did not affect production.

The North Virginia probe (`focus-day-disposable-readyz`, 10-second timeout) checked `/readyz` every five minutes. Grafana evaluated the latest result from the previous ten minutes every minute. A value below 0.5 triggered the alert without a pending period. The OSPSD Team 4 Alerts Google Chat space received both messages. The firing message included recovery instructions and linked to the Docker runbook on `chanyoung-kang-patch-1` during review.

| Observation | Result (UTC) |
| --- | --- |
| Service and source revision | `focus-drill-api-a-1` built locally. Git HEAD was `1842139b2853ed437a27b7f78de2c146e917294d`. The API reported `commit: unknown`, so the running image did not independently confirm the revision. |
| Failure | Stop command bracketed by 05:50:25 and 05:50:35. Public HTTP 503 at 05:50:46. |
| Detection and delivery | [Grafana firing](evidence/drill-grafana-firing.webp) and [Google Chat firing message](evidence/drill-chat-firing.webp) around 05:55, roughly 4–5 minutes after the stop. |
| Restart | 06:02:14–06:02:22. The database was healthy and the API started. |
| Service recovery | Local HTTP 200 at 06:02:26 and public HTTP 200 at 06:02:30, 16 seconds after the pre-restart timestamp. |
| Alert clearance | [Grafana returned to Normal](evidence/drill-grafana-normal.webp) and [Google Chat received the resolution](evidence/drill-chat-resolved.webp) around 06:05, roughly three minutes after restart. The probe value returned to 1. |

The notification times use the minute shown in Grafana's message footers. Exact rule transition and Chat delivery times were not measured separately.

The [December 2 production alert](evidence/alert-google-chat.md) documented an earlier notification. The December 16 drill used a separate disposable service.

#### Independent backup restore

| Observation | Result |
| --- | --- |
| Production database creation and expiry dates | Pending |
| Backup start and finish / restore start and verification (UTC) | Pending |
| Restored plan read, recovery duration, potential data-loss window | Pending |
| Independent operator, unclear instructions, fixes and retest | Pending |

## 10.7 Launch decision

### Decision

**Ready with restrictions** for the release candidate.

Restrictions:

- Progressive rollout only, per [10.5](#105-a-release-can-be-stopped). The class cohort waits until the gates hold for graders and sister teams.
- At most the declared load (10 active users). The Gemini free tier cannot serve the burst (see [10.2 section 3](#3-demand-at-the-declared-load-against-the-limits)).
- Sister teams share one Google account each, to stay under the Clerk and Google 100-user caps.
- Users must be members of the Trello workspace.
- The agent kill switch (#150) must be on `main` before the class cohort.

The release candidate commit is recorded when Turki tags the review prerelease. The [10.3 load test](#103-declared-load-tested) supports this decision. At the declared load there were 0 unexpected failures, every agent task completed and API p95 was 70 ms against a 500 ms target. In the burst the concurrency cap refused extra agent work at once with a clear message, and the Section 9 checks held. A small real-Gemini pass agrees: 4 of 4 tasks answered, each in under 1.7 s, with no Gemini 429s. It does not test the free-tier quota under load, which stays the first restriction above.

### Remaining risks

| Risk | User impact | Mitigation | Owner | Follow-up date |
| --- | --- | --- | --- | --- |
| Gemini free-tier quota (15 RPM, 500 RPD) | Under bursts or on heavy days the agent answers "The model is busy. Nothing was changed; try again in a minute." instead of a result, with no `Retry-After` ([10.2 section 5](#5-the-tightest-constraint-and-the-code-that-enforces-it)) | Concurrency cap `AGENT_MAX_CONCURRENT_RUNS` (10.3); gate on Gemini 429s; paid Tier 1 as fallback | Chan | 2026-12-09 |
| Render free-plan cold starts (#162) | First request after idle is slow or times out | Wake both services first (#162); retry once `/readyz` is ready | Tyler | 2026-12-09 |
| Free Postgres expires 30 days after creation and has no backups | All plans, sessions and connections lost at expiry or on failure | Check creation date; `pg_dump` backup runbook (10.6); upgrade or recreate before expiry, per the renewal note in [DEPLOYMENT.md](DEPLOYMENT.md) | Tyler | 2026-12-09 |
| Clerk development instance: 100-user cap and per-IP sign-in limit | Sign-in refused past 100 users, or for many users behind one IP (e.g. a classroom network) | Shared account per sister team; move to a Clerk production instance before the class cohort grows | Tyler | 2026-12-09 |
| Trello OAuth restricted to the workspace | Users outside the Trello workspace cannot connect Trello | Add cohort members to the workspace before they start | Joseph and Vanchi | 2026-12-09 |
| Google unverified-app screen and 100-user cap | Users see a warning screen; new users refused past 100 | Shared account per sister team; Google verification if the class cohort needs more | Joseph and Vanchi | 2026-12-09 |
| Dropbox production review after 50 linked users | New Dropbox connections refused past 50 users | Stay under 50 linked users; apply for production review before the class cohort | Turki | 2026-12-09 |

### Release

To do (see #163): Turki tags the review prerelease on the release candidate, a teammate verifies a fresh checkout, Tyler publishes the final release.

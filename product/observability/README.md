# Focus Day dashboard (Grafana Cloud)

The product API and the agent push metrics to Grafana Cloud over OTLP
(`src/ospsd_team4_product/telemetry.py`). `focus-day-dashboard.json` is the
dashboard: import it into the stack. Rubric 10.6, issue #163.

## What it shows

| Rubric asks for | Panel | Metric |
| --- | --- | --- |
| Task success | Agent task success, Agent runs by outcome | `agent_runs_total{kind, outcome}` |
| Errors | API unexpected errors (5xx), 429 rejections (separate) | `focus_day_http_requests_total{route, method, status}` |
| Latency, with sample size | API p50/p95/p99 next to API requests; p95 by route | `focus_day_http_request_duration_seconds` |
| Time to useful feedback vs completion | Time to proposal p95 (`kind="message"`), Time to completion p95 (`kind="confirm"`) | `agent_run_duration_seconds{kind, outcome}` |
| Active and queued work | Agent runs in progress. Nothing queues: the agent is synchronous | `agent_runs_active{kind}` |
| Launch-week outcomes (#189): proposals confirmed, progress confirmed unchanged, issues answered from a plan, each with its sample size | Launch-week outcomes row | `focus_day_proposals_total`, `focus_day_confirms_total`, `progress_proposals_total`, `progress_confirms_total` (all by `outcome`), `issue_status_answers_total{status}` |
| Model and provider usage | Gemini calls by outcome (`http_429` = quota), tokens, tool calls | `agent_model_calls_total`, `agent_model_tokens_total`, `agent_tool_calls_total` |

The summary row computes each value over the dashboard's whole time range, so
a percentile always sits next to its sample size. Set the range to the load
test's window to read its results. A p99 from a few dozen requests isn't
reliable.

The launch-week row counts at the product API, so the TUI and the agent are both included. A ratio shows "No data" until there is a proposal or question, and its sample size sits beside it. Judge it only at 10 or more samples (targets in [the RFD](../docs/RFD.md#success-metrics-and-guardrails)). Outcomes: a proposal is `proposed` or `failed`; a confirm is `ok`, `partial` or `failed` once the approval was accepted, `changed` when the request differs from the proposal (412), or `rejected` for any other refusal. Replays are not counted. Issue status is `answered`, `no_approved_plan`, `ambiguous` or `not_found`.

Every series carries `env` (`production`, `disposable`, `local`, `loadtest`)
and `job` (`focus-day-api` or `focus-day-agent`). Health checks (`/healthz`,
`/readyz`) are excluded from the API panels.

**Kept out of telemetry:** labels are route templates (`/v1/plans/{day}`,
never the raw path or query string), status codes, outcomes, model and tool
names. No user IDs, questions, issue titles or tokens.

## Configuration

| Variable | Value |
| --- | --- |
| `OTEL_ENABLED` | `true` to export; anything else records nothing remotely |
| `OTEL_ENVIRONMENT` | `production`, `disposable`, `local` or `loadtest` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | The stack's OTLP endpoint, e.g. `https://otlp-gateway-prod-us-east-2.grafana.net/otlp` (no `/v1/metrics`) |
| `OTEL_EXPORTER_OTLP_HEADERS` | **Secret.** `Authorization=Basic%20<base64 of instanceID:token>`, exactly as Grafana shows it |

If `OTEL_ENABLED=true` but the endpoint is missing, the service still starts
and logs a warning. Metrics are exported every 60 s.

## Setup

1. **Grafana Cloud stack.** Sign in at grafana.com and open (or create) the
   free stack.
2. **OTLP credentials.** On the stack's page: **OpenTelemetry → Configure**.
   Generate an API token (scope `metrics:write` is enough) and copy the
   **endpoint** and the **`OTEL_EXPORTER_OTLP_HEADERS`** value.
3. **Send data.**
   - **Local or load test:** put the four variables in `product/.env`
     (gitignored) and start compose:
     `docker compose up --build -d` (add `--profile agent` for the agent).
     Make a few requests and wait about a minute.
   - **Render production:** add the four variables to the product's secrets
     environment group (the one `secrets_env_group_id` names), with
     `OTEL_ENVIRONMENT=production`, then redeploy. The agent's environment
     group gets the same four. Terraform doesn't manage these values.
4. **Check that data arrives.** **Explore** → the `grafanacloud-<stack>-prom`
   data source → run `focus_day_http_requests_total`. You should see series
   with `job="focus-day-api"`.
5. **Import the dashboard.** **Dashboards → New → Import** → upload
   `focus-day-dashboard.json` → choose the Prometheus data source → **Import**.

If a panel is empty while Explore shows data, compare the metric names in
Explore's metrics browser with the queries. Grafana's OTLP translation adds
`_total`, `_seconds` and `_bucket` suffixes.

## Still to do (#163, 10.6)

- Synthetic Monitoring check and alert on the disposable service's `/readyz`,
  with the runbook link (`LAUNCH.md#runbook-service-down`, branch
  `feat/163-detection-recovery`).
- A run identifier that links an agent run to its product API calls.
- A fallback for when Grafana itself is down: Render's service logs and
  `/readyz`, and the team chat.

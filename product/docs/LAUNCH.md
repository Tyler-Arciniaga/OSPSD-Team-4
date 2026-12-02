## 10.4 Dependency failures and recovery

| Dependency failure | What the user sees | How to detect it | How to recover |
| --- | --- | --- | --- |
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

# RFD Test B: retry after a lost calendar response (real Google Calendar)

Status: run on 2026-12-16 (#190). **The belief was disproved:** retrying after
a lost response booked duplicate events. The other half held: the service
reported the uncertain create correctly both times.

- Script: [live_check.py](calendar-lost-response/live_check.py)
- Every response, Google event ID and calendar listing:
  [transcript.json](calendar-lost-response/transcript.json)

## Setup

| | |
| --- | --- |
| Product code | `0850729` (`main`), unmodified, run in process through FastAPI's `TestClient` |
| Calendar | Real: `GoogleCalendarConnector`, `team5-calendar` v0.2.0, the primary calendar of a Google test account |
| Sign-in, Trello, Dropbox, database | The test suite's in-memory fakes. They play no part in the calendar retry |
| Fault | On the second `events.insert` of a confirm, the real request is sent and Google's 200 is received. Then the HTTP client (`httplib2`) raises `TimeoutError` |

The fault sits below `team5-calendar`, so its own error handling decides what
to report. Wrapping `create` from outside, as #190 first suggested, would have
skipped that code. The second insert is the one lost because a replay is
refused when `created` is empty.

Each day has three 90-minute blocks. Events were counted by listing the day
through `team5-calendar` after each call.

## What the service reported

Both lost responses gave the same 502, with `status: partial` and only block 1
in `created`, while Google held events for blocks 1 and 2:

```json
{"code": "provider_error",
 "message": "The calendar did not confirm whether the event was created. Check the calendar before retrying",
 "details": null, "step": "create_events", "retryable": false, "may_have_applied": true}
```

The lost event's ID is not in the response, because the service never received it.

## What a retry did

| Day | Call | HTTP | Events on the calendar |
| --- | --- | --- | --- |
| 2026-12-21 | Confirm, reply to insert 2 lost | 502 | 2 |
| | Replay | 200 `ok` | **4 for 3 blocks**: block 2 twice |
| 2026-12-22 | Confirm, reply to insert 2 lost | 502 | 2 |
| | The same confirm again | 404, approval already used | 2 (nothing booked) |
| | Propose again | 200 `proposed` | 2 |
| | Confirm the new proposal | 200 `ok` | **5 for 3 blocks**: blocks 1 and 2 twice |

On 2026-12-21 block 2 has two events with the same title and times:
`fhtbnn31qtrvn2nv04uvbljumc` (the lost response) and
`rg239234ro8rm40kgdl66jugkg` (the replay).

- The replay answers 200 `ok` and lists only the second event. Nothing after
  the first 502 tells the user that a duplicate exists.
- Replay is the less harmful retry: it keeps the events it knows about. A new
  proposal knows about none of them.

## Decision

- Keep never retrying an uncertain create automatically, and keep telling the
  user to check the calendar first. That warning is the only protection.
- Make the recovery step explicit ([ERRORS.md](../ERRORS.md)): delete the event
  that is not in `created`, then replay.
- Accept duplicates after a retry without that check as a
  [known limitation](../DESIGN.md#known-limitations-and-future-work). A fix
  needs an idempotency key, or a caller-chosen event ID, in the shared
  calendar contract, which other teams also use.

## Not covered

- A real network timeout: the fault was injected after Google's reply arrived.
- The deployed service on Render.
- The recovery step itself (delete, then replay). It follows from replay
  creating only the blocks missing from `created`, but was not run here.

## Cleanup

`live_check.py delete TOKEN` removes the nine events listed in the transcript.

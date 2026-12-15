# Launch-week report

What users did with Focus Day during launch week, measured against the success metrics of the [product brief](RFD.md#success-metrics-and-guardrails) (issue #189).

**Dates covered:** 2026-12-03 00:00 UTC to 2026-12-09 23:59:59 UTC (seven days). Both outside teams used the product on the last two days: Team 7 on 2026-12-08 and Team 3 on 2026-12-09.

**Sources behind each number:**

| Source | What it gives | Link |
| --- | --- | --- |
| Product database, read-only query run 2026-12-09 | One row per person with a session in the window: sessions, active days, connected providers, approved plans, applied progress reports, and agent exchanges with code-built summaries | [Query](../scripts/launch_week_report.sql), [result (names replaced by cohort)](evidence/launch-week-2026-12/people.csv) |
| Grafana dashboard "Focus Day: product health", same window | The brief's three ratios, if they had been exported | [Screenshot](evidence/launch-week-2026-12/grafana-launch-week.png) |
| Launch-feedback issues | What users said | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) (Team 7), [#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207) (Team 3) |

## Summary

- **2 people outside our team used Focus Day**: one from Team 7 and one from Team 3. Both offered to try it. Neither was asked to come back.
- **Plan the day:** 2 of 2 people finished it.
- **Report progress:** 1 of 2 finished. 1 of 2 got a preview on a second try but never applied it.
- **Ask about an issue:** 2 of 2 people got answers from an approved plan (4 of 4 questions). One answer left out the block time and the amount left.
- **Returns:** 0 of 2 people came back on a later day. The window closed one day or less after each first visit, so this sample cannot show whether people return.
- **Telemetry:** the brief's three ratios were **not measured by telemetry**. Production never exported metrics to Grafana (see [Telemetry gap](#telemetry-gap)). Every number below comes from the database or from what users wrote.

## Who is counted

The query found 4 accounts with a session in the window.

| Person | Cohort | Counted as a launch user? |
| --- | --- | --- |
| P1 | Team 7 (author of #198) | Yes |
| P2 | Team 3 (feedback in #207) | Yes |
| I1 | Team 4 shared account: signed in on 2026-12-09, connected nothing, did nothing | No, internal |
| I2 | Team 4 (Tyler): verified the #199 and #200 fixes on 2026-12-06 and 2026-12-09 | No, internal |

All counts below are out of the **2 launch users (people)**, unless another unit is named. I1 and I2 are listed in the CSV for completeness and left out of every ratio.

## What users did

### Plan the day

Brief metric: share of proposed plans that are approved (target 60 %, judged only at 10 or more proposals).

| | People | Evidence |
| --- | ---: | --- |
| Started | 2 of 2 | P1: 1 agent focus-day preview. P2: 2 approved plans. |
| Finished (approved a plan) | 2 of 2 | P2: 2 plans saved on 2026-12-09. P1: see below. |
| Gave up | 0 of 2 | P1 left no agent proposal unconfirmed. |

P1's approved plan is no longer in the database, because disconnecting Trello or Google Calendar deletes the user's saved plans ([connections/service.py](../src/ospsd_team4_product/connections/service.py)). P1 tested disconnecting (#198: "Disconnect confirmations default to Cancel"). Two facts show the plan was approved before that:

- P1 has an applied progress report, and a progress report needs a booked plan for its date.
- #198 says the calendar events and standup doc "matched it exactly".

**Approved plans per proposal (tasks):** cannot be measured. Plans proposed in the TUI form leave no record: pending approvals are deleted on confirm and on expiry. So the brief's ratio has no denominator for this launch. P2's 2 plans have no agent preview in the database, so they were most likely booked through the **Focus day** form.

### Report progress

Brief metric: share of progress proposals confirmed with the actions unchanged (target 70 %).

| | People | Evidence |
| --- | ---: | --- |
| Started | 2 of 2 | P1: 1 agent progress preview. P2: 1 failed request ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)), then 1 agent progress preview. |
| Finished (confirmed, applied) | 1 of 2 | P1: 1 report applied, actions unchanged. |
| Gave up | 1 of 2 | P2 stopped **after the preview, at approval**: no progress report was recorded. |

What P2's session shows:

1. P2 got a progress preview for 2026-12-10: 25 % remaining on one card.
2. P2 did not confirm it. P2 sent another agent request, and that request failed. The session is still in the `thinking` phase with no result. The agent sets that phase, and clears the pending preview, when a message starts ([main.py](../src/ospsd_team4_agent/main.py)). Nothing restores it when the run fails with an HTTP error.
3. #207 reports the failure P2 saw: "On 2026-12-09 I am 75% with game dev final project", for a day with no booked plan, returned "Agent request failed (HTTP 404)". The agent saves an exchange only when it completes, so the failed request itself left no record.
4. The database has no progress-log row for P2, so no report was applied.

So P2 stopped at **approval**. The preview they could have confirmed was erased by a later request that failed, and they did not ask again.

Two follow-ups:

- The 404 itself is fixed: the app now tells users to use the date the card was scheduled for ([#207 reply](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)).
- A failed request still erases a pending preview and leaves the session in `thinking`. That needs its own fix, recorded as follow-up work in [DESIGN.md, Known limitations](DESIGN.md#known-limitations-and-future-work).

P1's approval was confirmed unchanged, but it was not an informed approval: the preview named the card only by its ID (#198). The fix shipped in #199.

### Ask about an issue

Brief metric: share of questions answered from an approved plan (target 70 %).

| | People | Questions (tasks) |
| --- | ---: | ---: |
| Started | 2 of 2 | 4 (2 each) |
| Answered from an approved plan | 2 of 2 | 4 of 4 |
| Gave up | 0 of 2 | 0 |

All 4 answers count as "answered" under the brief's metric. P1 reported that one answer gave only the day, with no block time and no amount left (#198). That metric counts the answer as a success, but the user did not get what the guide promises. The fix shipped in #200. The [decision record](DECISION_RECORD.md) explains the change to the no-date default.

Questions asked on the **Status** tab leave no record for each person, so only agent questions are counted.

### Requests that ended in a change the user approved

| Person | Write requests seen | Ended in an approved change |
| --- | ---: | ---: |
| P1 | 2 (1 focus day, 1 progress) | 2 |
| P2 | 4 (2 focus days, 2 progress) | 2 |
| **Total** | **6 requests** | **4 of 6** |

P2's two progress requests are the preview that was never applied and the request that failed with the 404. P2's focus-day requests are counted only through their approved plans, because a form proposal that was not approved leaves no record. If P2 opened form proposals and abandoned them, the real denominator is larger than 6.

### Return visits

| | People |
| --- | ---: |
| Had a second session | 1 of 2 (P1: 2 sessions, both on 2026-12-08) |
| Came back on a later day, without being asked | 0 of 2 |

P1's second session was on the same day as the first. It is most likely a second sign-in after the "127.0.0.1 refused" error page in #198, not a return visit. Neither team was asked to come back. Both first sessions fell on the last two days of the window (P2's on the very last), so P1 had one more day to return and P2 had none. **This sample cannot show whether people return.** We will re-run the [query](../scripts/launch_week_report.sql) with a later end date before the final release.

## Launch week compared with the pre-launch evaluation

| Scenario | Pre-launch evaluation (tasks) | Launch week (people) |
| --- | --- | --- |
| Plan the day | Level 3 live: 5 of 5 trials passed on the first run ([AGENT_LEVEL3.md](AGENT_LEVEL3.md#results)). Level 4.2 live `normal-focus`: 5 of 5 ([AGENT_SECURITY.md](AGENT_SECURITY.md#live-evaluation-results)). | 2 of 2 finished |
| Report progress | Level 3 live: 3 of 5 on the first run, 5 of 5 after retries (the failures were Gemini 429s and one routing error). Level 4.2 `normal-progress`: 5 of 5. `ambiguous-date`: 0 of 5, then 5 of 5 after a prompt fix. | 1 of 2 finished |
| Ask about an issue | Level 3 live: 0 of 5 on the first run (Gemini 429s), 5 of 5 after retries. Level 4.2 `ambiguous-title`: 5 of 5. | 2 of 2 answered, 1 of 2 complete |

How differences in who ran the task affect the comparison:

- **Wording and data.** The evaluation driver used fixed wording against fake providers whose fixtures always had a plan on the date asked about. P2 used their own wording and a date with no plan, a case no evaluation trial covered. That gap explains the first progress failure: the evaluation tested a missing date (`ambiguous-date`), but never a date with nothing booked. The evaluation driver also confirmed every preview. A real user can stop at approval, as P2 did, and the evaluation has no measure for that.
- **What counts as success.** The evaluation checked the answer against expected IDs and times, and the driver confirmed every preview. Real users judged answers by reading them. They caught two problems that the assertions pass: a card shown only by ID, and a status answer with no time. Both were fixed in #199 and #200.
- **Who the users were.** Both users are classmates who offered to review the product and followed GETTING_STARTED.md closely. They probed edges (disconnecting, wrong dates) more than a typical user would, but they also knew the product was new. So they may have been more patient with errors.
- **Sample size.** 2 people against 5 trials per scenario. No launch-week ratio reaches the brief's threshold of 10, so no target is judged as passed or failed.

## What users said

Reported apart from what they did. Praise is marked as praise, not as evidence of value.

**Praise:**

- "Installation (via manual download of binary from releases) and sign-in (through browser using Google account) was flawless" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207))
- "Signing in and connecting the accounts worked well and was very intuitive" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207))
- "The Status screen is excellent: owner, block time and \"25% left\" at a glance." ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198))

**Observations and problems:**

- "Planning took ~15 s, booking ~5 s. The preview says nothing is booked yet, the three blocks avoided my busy time, and the calendar events and `standup-2026-12-10.md` matched it exactly." ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198))
- "I approved without seeing which card." ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), fixed in #199)
- "\"When am I working on the flaky login test?\" only said I'm scheduled on Thursday, December 10 (in the third person): no block time, no amount left." ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), fixed in #200)
- "After the workspace invite, **Choose a Trello list** listed only my own board" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), documented in #201)
- "the browser showed \"This site can't be reached (127.0.0.1 refused)\"" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), open as #202)
- "Specifying a wrong date when asking the agent to update progress shows a opaque error message \"Agent request failed (HTTP 404)\"" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207))
- "I kept trying to switch tabs by clicking on the top bar" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207), deferred)

## Evidence of value, separated from praise

- Both users finished Plan the day, the scenario that uses all three providers, on their first visit: 2 of 2 people.
- Neither user came back on a later day: 0 of 2, with at most one day in which to return.
- So the evidence shows the product **works** for a first-time user. It does not yet show that the product is **valuable** enough to return to. The praise above is consistent with either answer.

## Telemetry gap

On the dashboard for this window, every panel shows 0 or "No data", and the **Environment** filter offers only `local`. No `production` series exists ([screenshot](evidence/launch-week-2026-12/grafana-launch-week.png)). The production services did not export metrics to Grafana Cloud. The likely cause is that `OTEL_ENABLED=true` and `OTEL_ENVIRONMENT=production` were never set on the Render services ([observability setup](../observability/README.md)). The counters themselves are recorded by the API handlers and covered by tests.

Consequences:

- None of the brief's three ratios has a measured value for launch week.
- The database can rebuild the numerator for each ratio (approved plans, applied reports, answered agent questions), but not the denominator for the TUI form path.
- The rollout gate in [LAUNCH.md](LAUNCH.md#gates), "each launch-week outcome ratio with at least 10 samples", could not have been checked.

Fix: set the variables on both Render services, redeploy, and confirm that a `production` series appears before the next cohort.

## What this sample cannot show

- Whether people return. Only one day or less was left after each first visit.
- Whether the brief's targets hold. There are 2 people, and the threshold is 10 proposals per ratio.
- How often a TUI form proposal is abandoned. Unconfirmed proposals leave no record, and telemetry was not exported.
- How typical users behave. Both users are classmates reviewing a sister team's product, following the guide step by step.

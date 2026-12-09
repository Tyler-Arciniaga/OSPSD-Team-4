# Launch retrospective

A short, blameless look at launch week (2026-12-03 to 2026-12-09). Each cause is named in the plan, the process or the system, not in a person. The numbers come from the [launch-week report](LAUNCH_REPORT.md) and the two launch-feedback issues, [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) (Team 7) and [#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207) (Team 3). P1 and P2 are the two launch users, as in the report's [per-person result](evidence/launch-week-2026-12/people.csv).

## 1. Which assumptions in the brief held, and which were wrong

The five assumptions numbered in the brief ([RFD, Assumptions, risks and tests](RFD.md#assumptions-risks-and-tests)), then two that the brief relied on without stating them.

| Assumption | Verdict | Launch-week evidence |
| --- | --- | --- |
| 1. A retry after a calendar timeout creates no duplicate events | **Not tested** | Test B was never run ([#190](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/190)). No user saw a duplicate, and P1's events "matched it exactly" (#198). One booking per person cannot test a retry. |
| 2. Developers report progress most days | **Not shown** | 1 of 2 users applied a progress report. 0 of 2 came back on a later day, so "most days" cannot be judged. |
| 3. Teammates ask about each other's issues | **Not shown** | 4 of 4 questions were about the asker's **own** card, for example "When am I working on the flaky login test?" (#198). The cross-team case could not be reached: the class board never appeared in the list picker (#198, item 3). |
| 4. Standups are frequent enough for a daily plan | **Held** | 2 of 2 users planned a single day and approved it, and no request asked for more than one day. See below. |
| 5. Launch week fits Google's OAuth limits | **Held** | The consent screen was published on 2026-12-01. Both outside users signed in with Google without being added as test users, and both reviews praised sign-in: "Installation ... and sign-in (through browser using Google account) was flawless" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)). |
| 6. *(Unstated)* Users plan, report and ask about **today** | **Wrong** | See below. |
| 7. *(Unstated)* The product API measures the brief's outcomes during launch week | **Wrong** | See below. |

### Held: standups are frequent enough for a daily plan (assumption 4)

Our interviews found that teams hold standups weekly or twice a week, not daily. So the brief kept the one-day plan as a risk to watch ([Test A](RFD.md#assumptions-risks-and-tests)). Launch week supports the one-day unit:

- 2 of 2 users planned a single day and approved the plan ([report, Plan the day](LAUNCH_REPORT.md#plan-the-day)).
- Of their 5 agent exchanges, every preview covered a single day. No exchange asked for a longer horizon, and the agent turned none away ([people.csv](evidence/launch-week-2026-12/people.csv): 0 failed, 0 no-action).
- P1's standup doc for the planned day matched the plan: "the calendar events and `standup-2026-12-10.md` matched it exactly" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198)).
- Neither review asked for a plan covering more than one day.

The day users chose was not always today (see [assumption 6](#wrong-users-work-on-today-assumption-6)). No standup was held with one of these docs during the window, so this sample cannot show whether a doc shortened a meeting.

### Wrong: users work on today (assumption 6)

The brief and the design took "the day" to mean today. Issue status without a date looked only at today ([DESIGN.md, Issue status](DESIGN.md#issue-status), since [#87](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/87)). The progress example in the brief is an end-of-day report on the planned day. Real users worked on other days:

- P1 planned Thursday 2026-12-10 on Tuesday 2026-12-08, two days ahead. Asked the same day about a card in that plan, status answered only "scheduled on Thursday", with no block time and no amount left (#198, item 2). P1 also reported 75 % progress before the planned day had started.
- P2 reported progress "On 2026-12-09" for a card that was booked on another day. The agent answered "Agent request failed (HTTP 404)" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)).

**Earliest point we could have noticed:**

- On 2026-11-23, when issue status shipped with "default: today" in DESIGN.md. Nobody asked whether a user would ask about a plan for a later day.
- On 2026-12-06 at the latest. The live ambiguous-date trials went 0 of 5 because "Gemini assumed today's date" ([AGENT_SECURITY.md](AGENT_SECURITY.md#live-evaluation-results)). The fix changed only the prompt, not the server's today-only lookup, so the same assumption stayed in the product API.

Status now returns the newest planned block ([#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205)). An unbooked progress date now gets a clear error ([#208](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/208)).

### Wrong: the product API measures the brief's outcomes (assumption 7)

The brief says, "The product API counts them, so the TUI form path and the agent path are both covered." During launch week, nothing was counted. The dashboard shows only the `local` environment, and every panel reads 0 or "No data" ([screenshot](evidence/launch-week-2026-12/grafana-launch-week.png)). Two causes:

- The OTEL variables were never set on Render. [#171](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/171) listed "Set the OTEL variables in the Render env groups" as remaining work on 2026-12-02, and no step before launch checked that it was done.
- The first counters could not measure the brief's metrics. They could not tell focus-day confirms from progress confirms, they missed the TUI form path, and they counted a "no approved plan" answer the same as a real answer. The counters that do measure them ([#194](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/194)) merged at 14:53 UTC on 2026-12-08, about six hours before Team 7 filed their feedback.

**Earliest point we could have noticed:** 2026-12-02, when #171 merged. One scenario run against production, followed by a look at the dashboard for a `production` series, would have shown that it was empty. Most per-person numbers could be rebuilt from the database afterwards. The brief's ratios could not, because a form proposal that is never confirmed leaves no record.

## 2. What users did that we did not expect

| What users did | Record | What it caused | Status |
| --- | --- | --- | --- |
| **Planned and asked about days other than today.** They planned two days ahead, asked about a plan before its day, and reported progress for a day with no plan. | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) item 2, [#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207) | A status answer with no time or amount left, and an opaque 404. Our evaluation fixtures always asked about the planned date, so no trial covered this. | Fixed in #205, #208 in review |
| **Came back to the sign-in browser tab** after the app had finished signing in | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) item 4, [#202](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/202) | The one-time local callback was already closed, so the browser showed "127.0.0.1 refused" after a successful sign-in. P1's second session that day was most likely a second sign-in. | [#206](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/206) in review |
| **Disconnected every provider** during the first visit | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) ("Disconnect confirmations default to Cancel"), [people.csv](evidence/launch-week-2026-12/people.csv) (P1: 0 providers left) | Disconnecting Trello or Calendar deletes the user's approved plans, so P1's plan disappeared. It also disappeared for any teammate asking about those cards, and from our launch counts. | Open question, see [section 4](#4-captain-reflection-sign-in-and-provider-connections) |
| **Asked about their own cards, not a teammate's** | [people.csv](evidence/launch-week-2026-12/people.csv) (4 of 4 questions on the asker's own cards) | Status was used as a personal schedule lookup, not as the lead's visibility tool that the brief describes. | Not acted on |
| **Sent another request instead of confirming a pending preview** | [Report, Report progress](LAUNCH_REPORT.md#report-progress) | The later request failed, and the failure erased P2's preview, so no progress was recorded. | Needs its own fix |
| **Clicked the top tab bar** to switch screens | [#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207) | Nothing happens. Only the bottom bar is clickable. | Deferred |

## 3. What we would change about how we plan and build

### Make telemetry a launch gate that is checked in production

**What happened:** launch week produced no measured value for any of the brief's three ratios ([section 1](#wrong-the-product-api-measures-the-briefs-outcomes-assumption-7)). The dashboard was built on 2026-12-02 and checked only against local and load-test runs. The counters for the brief's metrics merged on the first launch day. The step that turns production export on stayed as "remaining work" in a PR description.

**Change:**

- Write the counters in the same PR that sets the brief's targets.
- Before launch, a teammate runs each scenario once against production on a fresh account. The team then checks that the dashboard shows a `production` series and that each counter moved by exactly one.
- Each metric's definition in the brief names the record it leaves. If a step leaves no record, such as a form proposal that is never confirmed, that gap is found before launch, not when the report is written.

### Every team member runs the getting-started guide before launch

**What happened:** the plan had no step where every member confirmed they had run [GETTING_STARTED.md](GETTING_STARTED.md) end to end on the deployed product. At least one member did. Whether the others did was never asked, so it is unknown. Our checks before launch were the test suite and the evaluation driver. They check IDs and times, use fixed dates, and confirm every preview. The outside users found problems that those checks pass but a person reading the screen sees:

- a progress approval that names the card only by its ID ([#199](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/199));
- a status answer with no block time ([#200](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/200));
- the sign-in tab error ([#202](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/202)).

**Change:**

- Every member runs the guide on a fresh account against production before a release, and files what they hit.
- Each run uses at least one date that is not today and one action that is not on the guide's happy path: reload a tab, disconnect a provider, or send a new request with a preview pending.
- Evaluation fixtures add a case that asks about a plan for a later day.

## 4. Captain reflection: sign-in and provider connections

**Decision:** sign in with Google through Clerk, with sessions issued by our backend and a loopback PKCE flow in the TUI. Each user connects their own Trello, Google Calendar and Dropbox, and sees each connection's status and reconnect prompts on a Connections screen. Decided 2026-11-29 and tracked in [#106](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/106) (#107 to #119).
**Informed captain:** Tyler Arciniaga.

**What worked.** Sign-in and connecting providers took a large share of the time before launch: 13 sub-issues, a Connections tab and reconnect prompts. It was worth it. It was the one strength both reviews named:

- "Signing in and connecting the accounts worked well and was very intuitive" ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)).
- "Disconnect confirmations default to Cancel and tell you to revoke Trello yourself" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198)).

2 of 2 outside users signed in and connected their providers on the first visit. Publishing the consent screen before launch meant no tester list to keep up to date.

**What did not work:**

- The sign-in flow assumed the user closes the browser tab once the app says they are signed in. The TUI's local callback serves its page once and then shuts down. A reload or a later visit to that tab shows a browser error, even though sign-in succeeded ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) item 4). We tested the path where the tab is closed, not the one where a new user leaves it open and comes back to it.
- The Trello list picker shows only boards the account has joined. A workspace member who had not joined the class board could not reach the cross-team scenario ([#201](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/201)).

**What I would decide differently:**

- Design sign-in around how a new user treats a browser tab. End the flow on a hosted "Signed in" page that does not depend on the TUI still running, as [#206](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/206) now does. Add "reload the tab" and "come back to the tab later" to the sign-in tests.
- **To revisit:** disconnecting Trello or Calendar deletes the user's approved plans. We chose this so that a disconnect leaves no plan that points at a provider the user has revoked. P1's disconnect shows the cost: the plan teammates would ask about, and our record that P1 approved it, both disappeared. The next version should weigh keeping the plan record and stopping only the provider calls.

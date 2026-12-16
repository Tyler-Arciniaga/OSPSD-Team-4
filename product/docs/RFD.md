# RFD: Standup and Focus-Time Planning Agent

## Summary

A planning agent for student project teams that turns the issues on a developer's Trello list into a daily plan on their own calendar and a standup doc. The developer tells the agent, in plain language, which day to plan and when they are busy; code places focus blocks around that. The developer approves the exact plan before anything is created. Later the developer reports progress in plain language, and the agent proposes updates to the tracker, calendar and plan that apply only after confirmation. Teammates on the same list can ask about any issue and get its owner's approved plan, which gives the team lead visibility into who is working on what, and when it will land.

## Problem

On a student project the lead knows who owns each ticket but not whether work has started or when it will land. Asking costs a message and a wait, and the answer is a guess. Developers also carry the planning in their heads: when to do each ticket and how long it will take. That planning is almost always completely invisible to the team.

- Without a shared, current plan, the team finds out a ticket slipped once it is already late.  
- The workaround is asking people, or long standups where some people are not direct about the work they must do. Developers also spend time away from coding preparing for the standup, going over their assigned issues and remembering what they worked on yesterday and for how long.

## User, customer and who we are not building for

- **User:** a developer on a student project team who claims issues in the team's tracker. The agent plans their day and writes their standup talking points, so they no longer plan and rehearse by hand.  
- **Customer:** the team lead, who wants to see who is working on what and when, without chasing people.  
- **Segment:** student teams building a shared project and hold daily (or just generally frequent) standup meetings to go individual contributions/updates. They use an issue tracker, online personal calendars, and shared documents.  
- **Not building for:**  
  - Industry teams with formal process.  
  - Team members who are unwilling to report progress. Enforcing diligence is the lead's job, not the product's.  
  - Performance evaluation. The product shows declared plans and progress and never scores or ranks team members.

## Evidence

Answers from teammates, gathered in a team meeting and paraphrased from notes.

Interview questions:

1. How did you know who was working on what, and how far along they were?  
2. Tell me about a time you needed to know whether something would be done by a deadline. What did you do?  
3. What have you tried to do in order to keep the team in sync?  
4. Who did that tracking, and how did it go?

**What we heard**

- Q1, knowing who does what: teams read GitHub (“commit history shows what changed since I last looked”) and talk over Slack or iMessage. Confusion is raised at the weekly standup or by direct message.  
- Q2, meeting a deadline: they first establish a realistic expectation by having everyone open a PR of current work so progress is “completely visible”. They estimate from previously completed work, communicate so nobody “bottlenecks”, and keep a plan B in case the "realistic deadline” cannot be achieved.  
- Q3, staying in sync: weekly/”every other day” standups. Oftentimes one person keeps everyone aligned.  
- Q4, who tracks: usually one or two people become the group leaders. They make sure work finishes on time and people work on what they should.  
- Standup length: a big complaint was that standups run long, because much of the time goes to aligning everyone on what each person is working on. People felt that time is “better spent” coding and wished standups were shorter.  
- Team visibility: people are often unsure who is expected to do what beyond the work they’re actively completing(i.e. the PR they currently have open).  
- Uneven preparation: some people plan what to present in standups to keep things streamlined and efficient (i.e. findings and implications from their work), while others arrive less prepared. The effort is not equal, so the standup is only as strong as its weakest link. Aligning still takes long because the unprepared person's work needs heavy clarification.

Do student teams hold daily standups? Not always daily, but often once or twice a week.

**What this means for the brief**

- Supports the customer: one or two leads already chase team progress manually.  
- Supports estimating from history: teams estimate from previously completed work. Our completion log and remaining shares are the same signal, so duration estimates (a Should) can use them when they are added.  
- Challenges the daily horizon: standups are weekly or twice a week, so a daily plan may be more frequent than teams are used to. We keep daily planning for now and treat the cadence as a risk ([Test A](#assumptions-risks-and-tests)).  
- Supports the standup pain: a big complaint was long standups spent aligning everyone on who does what, with people wishing they were shorter. This backs the Problem bullet on long standups. Preparation was also raised: those who prepare lose time to it, and uneven preparation by teammates still result in long standup meetings. An agent-written standup doc could give every person a readable update, which is a hypothesis to test.  
- Supports the shared plan: GitHub commits and PRs show what each person is currently working on but people are unsure who is doing what beyond these single PRs. A plan everyone can read shows who works on what, and when, so the standup can be shorter.

## Key scenarios

Each scenario names the outcome we measure during launch week and the guardrail the agent must never break. How each outcome is measured is under [Success metrics and guardrails](#success-metrics-and-guardrails).

**1\. Plan the day (uses all three verticals)**

1. A developer asks the agent to plan a day, in plain language, naming any busy times, working hours or block length, for example "Plan my focus day for tomorrow. I'm busy from noon to 2pm."  
2. The agent reads the issues on the developer's chosen Trello list, leaves out issues a teammate planned in the last 7 days, and carries over any partly finished work at its remaining share.  
3. Code places one focus block per issue around the busy times, at the default length (90 minutes, or the length the developer named).  
4. The agent shows the proposed plan, the calendar event titles and the standup doc. The developer approves that exact plan, or asks again with different inputs.  
5. Only after approval, the service creates the events on the developer's own Google Calendar, writes the standup doc to their own Dropbox, and saves the plan as approved.

- **Outcome:** the share of proposed plans that are approved.  
- **Guardrail:** nothing is created on the calendar, in storage or in the plan store unless the owner confirmed that exact plan. The API enforces this, not the client.

**2\. Report progress**

1. At the end of the day the developer tells the agent, for example, "On 2026-12-04 I finished the login page and I'm about 75% through the docs."  
2. The model parses this into proposed actions: delete the finished issue from the tracker, mark its block done, and record 25% remaining on the other.  
3. The developer confirms. The service records each report in its own log first, then applies the changes.  
4. The next day's plan gives the unfinished issue a shorter block for the 25% left.

- **Outcome:** the share of progress reports whose parsed actions the user confirms unchanged.  
- **Guardrail:** never delete an issue or change a calendar block without the owner's explicit confirmation of those exact actions.

**3\. Ask about an issue**

1. A user asks in plain language, for example "what's the status of the login page issue?" The model finds the issue by its title, and asks which one is meant if several match.  
2. The service confirms the issue is on the asker's own Trello list, then looks up who planned it in its own database.  
3. It reports from the owner's approved plan: whether the issue is scheduled that day and when, how much is left from earlier work, and whether its block passed with no report. Two users are on the same team if they share the same Trello list.  
4. It answers only from approved plans, never from drafts. This workflow changes nothing, so it needs no approval step.

- **Outcome:** the share of questions answered from an approved plan, rather than "no approved plan" or no match.  
- **Guardrail:** never show a plan its owner has not approved, and never reveal an issue (or who planned it) that is not on the asker's own list.

## Proposal

The agent builds on the Milestone 1 service. It composes our Trello issue tracker, the shared calendar contract, and the shared storage contract, and adds a model and a database.

- **The model does three jobs:** choose which workflow to call from a plain-language request and fill in its inputs (day, busy times, working hours, block length); parse a progress report into proposed actions; and match a user's question to an issue by its title.  
- **Code does the rest:** place blocks around the busy times, size carried-over work from its remaining share, enforce the approval policy, execute only approved actions, answer questions only from approved plans, and make retries safe.  
- **Approval:** nothing changes on the tracker, calendar or in storage until the owner confirms the specific plan or actions shown. Questions about an issue only read, so they need no confirmation.  
- **State:** the database holds each user's approved plans with their calendar event IDs, the remaining share of unfinished issues, a completion log, pending approvals, sessions, and each user's provider tokens, encrypted. The tracker holds only the issue title and ID, so claims and remaining work live in the database.  
- **Accounts:** each user signs in with Google and connects their own Trello, Google Calendar and Dropbox. Every provider call uses that user's own access.  
- **Calendars:** each person's blocks go on their own calendar. The shared calendar contract cannot read events, so the user states busy times with each request.  
- **Storage:** one standup doc per person per day, in that person's own Dropbox app folder. Teammates see each other's plans through "Ask about an issue".  
- **Progress is self-reported.** Removing an issue from the tracker is the done signal, because the tracker has no status field to use.

## Scope

**Must**

- Plan from the issues on the user's chosen Trello list. An approved plan claims its issues for 7 days, so teammates' plans skip them.  
- Propose a daily plan around the busy times the user states.  
- Approve the exact plan before anything is created.  
- After approval, create blocks on the user's own calendar and write the standup doc.  
- Report progress in plain language and confirm the proposed actions before they apply.  
- Carry the remaining share of unfinished work into the next day's plan.  
- Answer plain-language questions about an issue from its owner's approved plan, for teammates on the same tracker list. Read-only.  
- Isolate each user's data.

**Should**

- Estimate each issue's duration with the model from its title, instead of one default length. Deferred for time: blocks use the default length, or the remaining share of it.  
- Edit individual blocks of a proposed plan in plain language, for example "the first block needs another hour". Deferred with estimation: today any change means asking for a new proposal.  
- Save weekly availability once, instead of stating busy times with each request.  
- List the issues you have claimed.  
- Flag blocks whose time passed with no report in the standup doc. Today, "Ask about an issue" reports it.  
- Log duration corrections as an estimate signal.

**Won't, and why**

- Enforce diligence or score people. That is the lead's or instructor's job, and a score would make the product read as a performance/surveillance tool.  
- Read the user's real calendar. The shared calendar contract has no read operation, so busy times are stated by the user.  
- Plan beyond one day. Daily planning is the chosen horizon, which keeps the first version small enough to ship and test in launch week.  
- Verify reported progress. Progress is self-reported by design.  
- Write standup docs to a shared team folder. Each user connects Dropbox with app-folder access only (least privilege), which cannot reach a shared folder. Teammates read plans through "Ask about an issue" instead.  
- Serve industry teams. Our evidence and launch users are students.  
- Run as a hand-off background agent. That is extra credit and the key scenarios do not need it.

## Success metrics and guardrails

One primary outcome per scenario, measured during launch week. The product API counts them, so the TUI form path and the agent path are both covered ([#189](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/189)). A target is judged only once the sample is at least 10; below that the dashboard shows the ratio and its sample size, and it does not pass or fail.

| Scenario | Metric | Target | How measured |
| :---- | :---- | :---- | :---- |
| Plan the day | Share of proposed plans approved. The size of duration edits is not measured yet: an edited plan has to be proposed again (412), so it needs its own follow-up. | 60 % | `focus_day_confirms` (`ok`, `partial` or `failed`: the approval was accepted) over `focus_day_proposals` (`proposed`). Replays are not counted. The Grafana row "Launch-week outcomes". |
| Report progress | Share of reports where the user confirms the parsed actions unchanged | 70 % | `progress_confirms` (accepted) over `progress_proposals` (`proposed`). A confirm that edited the actions is `changed` (412) and does not count. Same dashboard row. |
| Ask about an issue | Share of questions answered from an approved plan, rather than "no approved plan", ambiguous or no match | 70 % | `issue_status_answers{status="answered"}` over all `issue_status_answers` (`answered`, `no_approved_plan`, `ambiguous`, `not_found`). Same dashboard row. |

**Guardrails the agent must never break.** These are the scenario guardrails above, collected, plus two that apply everywhere:

- Never publish a teammate's schedule that its owner has not approved.  
- Never be read as a performance score. It does not rank or score people.  
- Keep each user's data isolated from other users.  
- Never change anything outside the plan or actions the owner approved.  
- Never delete an issue without explicit confirmation.

## Assumptions, risks and tests

Ranked by the damage a wrong assumption would cause.

1. A retry after a calendar timeout does not create duplicate events. The calendar contract's create is not idempotent. If wrong, users see double blocks. **Disproved by Test B on 2026-12-16.**  
2. Developers will report progress most days. If wrong, plans drift from reality and the standup doc goes stale.  
3. Teammates will ask about each other's issues. If wrong, the lead gets no visibility.  
4. Student teams hold standups often enough that a per-day plan and standup doc are useful. If wrong, the daily horizon is the wrong product.  
5. Launch week fits Google's limits for the OAuth app, including the user cap and token lifetime. Resolved: the consent screen has been in production since 2026-12-01, so refresh tokens no longer expire after 7 days. The unverified-app cap of 100 users remains ([DESIGN.md, Known limitations](DESIGN.md#known-limitations-and-future-work)).

Title-only duration estimates were the riskiest assumption in the first draft. They are deferred with the feature (a Should), so their test was dropped.

**Test A: standup cadence (assumption 4). Done.**

- Belief: student teams hold standups often enough that a daily plan and standup doc fit how they work.  
- Test: the interviews above, question 3 ("What have you tried to do in order to keep the team in sync?") and a direct question on standup frequency.  
- What would have disproved it: teams that rarely or never hold standups, or that sync only in writing, so a standup doc has no meeting to serve.  
- Observed: standups happen weekly, twice a week or "every other day", rarely daily. Long standups and uneven preparation were the main complaints.  
- Decision: keep the standup doc, which answers the main complaint. Keep the daily plan horizon for now, although it is more frequent than teams meet, and treat the cadence as a risk. "Plan beyond one day" stays a Won't. The launch metrics show whether daily plans get approved.

**Test B: retry after a timeout (assumption 1). Done 2026-12-16: disproved.**

- Belief: the workflow can retry safely after the calendar times out.  
- Test: with the real calendar implementation, let a create succeed, interrupt the response, then retry. Record whether a duplicate event appears and what the implementation reports.  
- What would have disproved it: a duplicate event after the retry, or a response that does not flag the uncertain create.  
- Observed: duplicates appeared. We dropped Google's reply to the second of three creates, after Google had accepted it. A replay then left 4 events for 3 blocks, and a new proposal and confirm left 5. The response did flag the uncertain create (`may_have_applied: true`, `retryable: false`, "Check the calendar before retrying"), but the replay itself answered `ok` with no sign of the duplicate ([evidence/calendar-lost-response.md](evidence/calendar-lost-response.md)).  
- Decision: never retry an uncertain create automatically, and tell the user to delete any event missing from `created` before replaying. Duplicates after an unchecked retry are a known limitation, because a fix needs an idempotency key in the shared calendar contract.

## Open questions

| Question | Owner | Date |
| :---- | :---- | :---- |
| **Resolved.** A card someone deletes in the tracker themselves does not count as done: issue-status no longer finds it (404), and progress treats it as already handled ([DESIGN.md, Issue status](DESIGN.md#issue-status)). | Chan | Nov 22 |
| **Resolved.** Google Gemini Developer API free tier, `gemini-3.5-flash-lite`. See the [agent model decision](AGENT.md). | Turki | Nov 23 |
| **Resolved.** Availability is stated with each request: busy times and optional working hours ([DESIGN.md, Caller-supplied `busy`](DESIGN.md#caller-supplied-busy)). Saving weekly availability is a Should. | Turki | Nov 22 |
| **Resolved.** Each user's own Dropbox, in the app's folder (#114). | Vanchi | Nov 23 |
| **Resolved.** Numeric targets are 60 %, 70 % and 70 %, in [Success metrics and guardrails](#success-metrics-and-guardrails) ([#189](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/189)). | Tyler | Nov 22 |
| **Resolved.** Google's limits: the consent screen has been in production since 2026-12-01 (assumption 5). | Joseph | Nov 23 |

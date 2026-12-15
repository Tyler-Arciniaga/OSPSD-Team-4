# Decision record: issue status without a date answers from the newest plan

The launch-feedback decision that changed core behavior the most (issue [#213](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/213)).

| | |
| --- | --- |
| **Request** | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) item 2 (Team 7): "\"When am I working on the flaky login test?\" only said I'm scheduled on Thursday, December 10 (in the third person): no block time, no amount left." |
| **Decision** | Planned, then shipped ([disposition](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198#issuecomment-7532697120)). Without a `day`, `GET /v1/issue-status` returns the block from the newest approved plan, whether that day is today, earlier or later, and adds `owner_is_you`. The agent always states the block time and the amount left, or "no progress reported yet". Tracked in [#200](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/200), shipped in [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205) (merged 2026-12-09). |
| **Owner** | Tyler Arciniaga |

## The request against the discovery notes

The [Evidence section of the RFD](RFD.md#evidence) supports the need, but not the old default:

- **It supports the need.** "People are often unsure who is expected to do what beyond the work they're actively completing", and the brief's answer is "a plan everyone can read shows who works on what, and when". A status answer that leaves out *when* does not do that.
- **It argues against "today".** "Do student teams hold daily standups? Not always daily, but often once or twice a week." A team that meets weekly or twice a week asks about the next planned block, which is often not today. The today default came from the design, not from anything the interviews said.
- **What the notes do not cover.** Nobody was asked how they would phrase a status question, or whether "status" means today or the next block. The notes cannot settle the default on their own.

## The request against what the most engaged users did

From the [launch-week report](LAUNCH_REPORT.md) and the [retrospective](RETROSPECTIVE.md#wrong-users-work-on-today-assumption-6):

- Both launch users worked on days other than today. P1 planned Thursday 2026-12-10 on Tuesday 2026-12-08 and asked about a card in that plan the same day. P2 reported progress "On 2026-12-09" for a card booked on another day ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207)).
- Ask about an issue was the scenario both users used most: 2 of 2 people, 4 of 4 questions answered from an approved plan ([report](LAUNCH_REPORT.md#ask-about-an-issue)). The brief's metric counted all 4 as successes, but "one answer left out the block time and the amount left".
- 4 of 4 questions were about the asker's own card ([retrospective, section 2](RETROSPECTIVE.md#2-what-users-did-that-we-did-not-expect)). Users treated status as a personal schedule lookup, so "when is my block?" is the question the default has to answer.

## The trade-off

- **A no-date answer no longer means "today".** Before, a lead asking without a date learned whether the issue was scheduled today. Now they get the newest block, which may be on another day. To ask about today, the user has to name the day, and the agent has to pass it on: the prompt tells the agent to leave `day` out unless the user names one ([#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205)). If the model drops a day the user named, the answer is about the wrong day, and nothing in the API catches it.
- **Same request, different answer.** Existing clients get the new meaning without opting in. We accepted this because the explicit-`day` path is unchanged, so a client that needs a given day can still ask for it, and the Status screen already rendered a `day` other than today correctly ([#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205)).
- **The newest plan may be in the past.** A card planned last week and never re-planned shows last week's block. `passed_without_report` already flags a block that passed with no report, so the answer stays honest about it.
- **Not done instead:** keeping the today default and only changing the agent's wording. That would have kept the API stable, but P1's question would still have come back with no block, because the server had none to give.

## Opposing view and strongest objection

No disagreement was recorded on [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), [#200](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/200) or [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205), so Tyler asked a teammate, Chan Young Kang, for an opposing view in a conversation (not written down, so there is no link or quote).

**Strongest objection (summarized):** the newest plan can be in the past. If a card was planned last week and never re-planned, a team lead who asks about it sees that old block. The lead may not realize the block is old and read it as the current plan.

**Response:** `passed_without_report` already covers this case. It flags a block that passed with no report, and the Status screen shows it as "⚠ Block passed, no report" with a warning under the card ([TUI README](../tui/README.md)). The answer stays honest about an old block, and the lead can see the current status of that task.

## Why the decision stands

The objection is the third trade-off above, and that trade-off was accepted for a reason. An old block is flagged as passed, so the lead is not misled. The old today default could not give a block for work planned on another day. That is the question both launch users asked, and the interviews describe weekly or twice-weekly standups. A lead who does want today can still name the day. The fix was verified live against the deployed service on 2026-12-09 ([#209](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/209)). The TUI side ("You" on the Status screen) reaches users with focus-day 1.0.1.

## Priority of the shipped fixes

The fixes that most affected key scenarios shipped first, and the cosmetic request was deferred:

1. 2026-12-09, 17:47 UTC: [#204](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/204) (#199) and [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205) (#200). Report progress let P1 approve "without seeing which card", and Ask about an issue left out the block. Both are key scenarios.
2. 17:48 UTC: [#203](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/203) (#201), a docs-only fix that makes the cross-team case reachable.
3. 21:19–21:20 UTC: [#208](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/208) (#207, an opaque 404 when reporting progress for an unbooked day) and [#206](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/206) (#202, the sign-in tab error after a successful sign-in).
4. Deferred: clickable top tabs ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207#issuecomment-7549667005)), "a minor UI change rather than core functionality".

The reporter rated item 2 "low" and item 1 "medium" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198)). We shipped both together because each blocked a key scenario from giving the user what the guide promises.

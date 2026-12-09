# Decision record: issue status without a date answers from the newest plan

The launch-feedback decision that changed core behavior the most (issue [#213](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/213)).

| | |
| --- | --- |
| **Request** | [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198) item 2 (Team 7): "\"When am I working on the flaky login test?\" only said I'm scheduled on Thursday, December 10 (in the third person): no block time, no amount left." |
| **Decision** | Planned, then shipped ([disposition](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198#issuecomment-7532697120)). Without a `day`, `GET /v1/issue-status` returns the block from the newest approved plan, whether that day is today, earlier or later, and adds `owner_is_you`. The agent always states the block time and the amount left, or "no progress reported yet". Tracked in [#200](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/200), shipped in [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205) (merged 2026-12-09). |
| **Owner** | Tyler Arciniaga |

## Why this decision and not #199

Both fixes came from #198. [#199](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/199) (card titles in the progress preview, [#204](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/204)) is additive: a new `issue_titles` field, and `actions` and the confirm check are unchanged. #200 changes what an existing request returns. The same no-date question gave "today's block" since issue status shipped with a today default ([#87](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/87), [retrospective](RETROSPECTIVE.md#wrong-users-work-on-today-assumption-6)). It now gives the newest planned block. That changes Ask about an issue, one of the three key scenarios, for every client, including the released TUI's Status screen with an empty **Day**.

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
- P1 praised the Status screen for showing "owner, block time and \"25% left\" at a glance" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198)). The agent's answer should give the same three facts.

## The trade-off

- **A no-date answer no longer means "today".** Before, a lead asking without a date learned whether the issue was scheduled today. Now they get the newest block, which may be on another day. To ask about today, the user has to name the day, and the agent has to pass it on: the prompt tells the agent to leave `day` out unless the user names one ([#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205)). If the model drops a day the user named, the answer is about the wrong day, and nothing in the API catches it.
- **Same request, different answer.** Existing clients get the new meaning without opting in. We accepted this because the explicit-`day` path is unchanged, so a client that needs a given day can still ask for it, and the Status screen already rendered a `day` other than today correctly ([#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205)).
- **The newest plan may be in the past.** A card planned last week and never re-planned shows last week's block. `passed_without_report` already flags a block that passed with no report, so the answer stays honest about it.
- **Not done instead:** keeping the today default and only changing the agent's wording. That would have kept the API stable, but P1's question would still have come back with no block, because the server had none to give.

## Opposing view and strongest objection

No disagreement with this decision is recorded on [#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198), [#200](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/200) or [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205). The only review on #205 is an approval with "lgtm". The opposing view below has to come from a teammate, the reporter or another user, and be linked.

> TODO (Tyler): opposing view sought from <teammate / reporter (Team 7, @-mention the #198 author) / another user>, on <date>, at <link to the chat message, comment or note>.

> TODO (Tyler): strongest objection, quoted or summarized with the link: <...>.

> TODO (Tyler): why the decision stands despite that objection: <...>. (If the objection is the trade-off above, the answer can point to the evidence: both users worked on days other than today, the interviews describe weekly or twice-weekly standups, and asking about today still works by naming the day.)

## Why the decision stands

> TODO (Tyler): complete once the objection above is recorded. Keep or change the decision based on it.

Evidence so far: the old default answered a question neither launch user asked (today) and failed the one they did ask (when is my block). The fix was verified live against the deployed service on 2026-12-09 ([#209](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/209)). The TUI side ("You" on the Status screen) reaches users with focus-day 1.0.1.

## Priority of the shipped fixes

The fixes that most affected key scenarios shipped first, and the cosmetic request was deferred:

1. 2026-12-09, 17:47 UTC: [#204](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/204) (#199) and [#205](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/205) (#200). Report progress let P1 approve "without seeing which card", and Ask about an issue left out the block. Both are key scenarios.
2. 17:48 UTC: [#203](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/203) (#201), a docs-only fix that makes the cross-team case reachable.
3. 21:19–21:20 UTC: [#208](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/208) (#207, an opaque 404 when reporting progress for an unbooked day) and [#206](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/pull/206) (#202, the sign-in tab error after a successful sign-in).
4. Deferred: clickable top tabs ([#207](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/207#issuecomment-7549667005)), "a minor UI change rather than core functionality".

The reporter rated item 2 "low" and item 1 "medium" ([#198](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/198)). We shipped both together because each blocked a key scenario from giving the user what the guide promises.

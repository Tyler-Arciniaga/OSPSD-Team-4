# Level 4.1 outside-tester walkthrough (#119, step 5)

> **Pending: to be filled by the team.** No walkthrough has been done. Every
> field marked `TODO` is for the person who watches the run. Record what
> happened, including every confusing or broken step; do not tidy it up. Do
> not record a token, a secret, or the tester's email address or other
> personal details: refer to them by a code such as "tester 1".

Level 4.1 requires someone **outside Team 4** to create an account, connect
all three providers, complete a scenario, come back later and disconnect a
provider, using **only** `GETTING_STARTED.md` (written in #118). The
observer may not explain, hint or fix anything during the run: they write down
where the tester got stuck, and fix it afterwards.

## Run details

| | |
| --- | --- |
| Tester | TODO (a code, for example "tester 1"; not on Team 4; say how they relate to the course) |
| Observer | TODO |
| Date of the first session (UTC) | TODO |
| Service | TODO (the URL the tester was given) |
| Deployed commit | TODO |
| `GETTING_STARTED.md` version | TODO (the commit it was read at, and its link) |
| Added as a Google test user beforehand | TODO (yes / no / not needed because the consent screen is "In production", with the date) |
| Added to the Trello workspace beforehand | TODO (the Trello app only accepts members of its owning workspace, [DEPLOYMENT.md](../DEPLOYMENT.md#4-trello-the-oauth-20-client)) |
| Clerk instance | TODO (development is expected) |
| Tester's setup | TODO (operating system, terminal, how they installed the TUI) |
| Rule kept: the tester used only `GETTING_STARTED.md` | TODO (yes / no, and every exception) |

## Steps the tester took

One row per step, in order, as the tester did it (not as the page lists it).

| # | What the tester did | What happened | Time taken | Stuck or confused? | Observer's note |
| --- | --- | --- | --- | --- | --- |
| 1 | TODO | TODO | TODO | TODO | TODO |
| 2 | TODO | TODO | TODO | TODO | TODO |

The run has these parts; each needs at least one row above.

- [ ] Installed and started the TUI.
- [ ] Signed in with Google (**account created**).
- [ ] Connected Trello and chose a list.
- [ ] Connected Google Calendar.
- [ ] Connected Dropbox.
- [ ] **Completed a scenario**: proposed a focus day, confirmed it, and saw
      the events in their own calendar and the doc in their own Dropbox.
- [ ] Total time from opening the page to the finished scenario: TODO.

## Where the tester got stuck

| # | Step | What went wrong | Tester's words | Cause |
| --- | --- | --- | --- | --- |
| 1 | TODO | TODO | TODO | TODO (missing instruction / wrong instruction / product bug / provider behaviour / setup on our side) |

## What we changed

Every confusing or broken step above is either fixed, with a commit that
fixes it, or listed under "Remaining".

| Stuck point | Fix | Commit | Re-checked by | Status |
| --- | --- | --- | --- | --- |
| TODO | TODO | TODO (link to the commit) | TODO | TODO (fixed / remaining) |

### Remaining

TODO (each problem not fixed, why not, and the issue that tracks it; or
"none")

## Return visit

The tester comes back later (not the same sitting; at least one day later is
expected) and opens the TUI again.

| Field | Value |
| --- | --- |
| Date and time of the return visit (UTC) | TODO (and the time since the first session) |
| Still signed in, with no sign-in prompt | TODO (yes / no) |
| Connections still `connected`, with no connect prompt | TODO (yes / no, per provider) |
| Their earlier plan or doc still there | TODO (yes / no) |
| Anything unexpected | TODO |

If the tester's session or a provider grant expired in between (a Google
consent screen in Testing expires a refresh token after 7 days), record that
here and what the TUI showed.

## Disconnecting a provider

| Field | Value |
| --- | --- |
| Provider disconnected | TODO |
| How the tester found how to do it | TODO (from `GETTING_STARTED.md`, or by looking around) |
| What the TUI showed | TODO |
| Connection now `not_connected` (`GET /v1/connections`, or the Connections screen) | TODO (yes / no) |
| Revoked at the provider | TODO (the response said whether it was; and the provider's own settings no longer list the app: yes / no) |
| The next focus day answers `reconnect_required` for that provider | TODO (yes / no) |
| Other providers unaffected | TODO (yes / no) |

## Outcome

| | |
| --- | --- |
| Completed by someone outside Team 4 | TODO (yes / no) |
| Every stuck point fixed or listed as remaining | TODO (yes / no) |
| Signed off by | TODO (observer, and date) |

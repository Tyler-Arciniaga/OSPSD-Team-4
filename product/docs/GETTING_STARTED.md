# Getting started with Focus Day

Focus Day plans focus blocks for the cards on your Trello list around your
busy times. After you approve a plan, it books the blocks in your Google
Calendar and writes a standup note to your Dropbox. You use it from a
terminal app called `focus-day`. You mainly use its **Agent** tab: type what
you want in plain English, review the preview, and approve it. Screens for
doing the same things by hand are there as a fallback.

This guide takes you from nothing to three things:

1. **Plan a focus day**: propose, review and book it.
2. **Ask an issue's status**: when is a card scheduled, and who planned it?
3. **Report progress**: tell Focus Day how much of a card is done.

You never need any of the team's passwords or keys.

## 1. Before you start

You need:

- A computer with a terminal and a web browser on that same computer.
- Nothing else to install first: section 2 installs a ready-made `focus-day`
  program for Windows, macOS or Linux. You do not need `git`, `uv` or Python.
- **Your group's shared Google account.** Each group uses one Google account
  for signing in and for Google Calendar.
- **A Trello account** for your group.
- **A Dropbox account** for your group (the free plan is enough).

Because your group shares one Google account, everyone in the group sees the
same plans, connections and agent conversation. Take turns, and do not run
two steps at once.

### Warnings you should expect

- The sign-in page says it is in **development mode**. That is expected.
- When you connect Google Calendar, Google shows **"Google hasn't verified
  this app"**. That is expected for a course project. Choose **Continue**.
  If Google shows only an **Advanced** link instead, choose **Advanced**,
  then **Go to ...**. If Google shows a checkbox for calendar events, leave
  it checked, or the connection is refused.

### Joining the shared class list

Section 7 uses a Trello list called **OSPSD-class-list** that every group can
add cards to. Your group's Trello account must be a member of the board that
holds it.

The list is on this board: <https://trello.com/b/IAnpbGRl/my-trello-board>.

- **Graders** have already been added. Nothing to do.
- **Sister teams:** email [ta2585@nyu.edu](mailto:ta2585@nyu.edu) to
  request an invite. Include your group name and your group's Trello
  username or email. Accept the invite, then open the board link above and
  click **Join board**. An invite alone is not enough: Focus Day lists only
  boards your Trello account has joined, so OSPSD-class-list appears under
  **Choose list** only after you join.

A free Trello workspace allows at most 10 members, so the class board can
hold only a limited number of accounts. Use one Trello account per group.

### Support

Our support channel is a GitHub Discussions thread:
<https://github.com/Tyler-Arciniaga/OSPSD-Team-4/discussions/175>.

[Section 11](#11-getting-help) says what to include when you ask for help.

## 2. Install the app

Follow the step-by-step guide for your computer: [INSTALL.md](INSTALL.md).
It installs `focus-day`, checks that the download is ours, and explains the
warning your computer shows the first time. When `focus-day --version`
prints a version, come back here.

Developers who want to run from source: see
[tui/README.md](../tui/README.md#build-from-source).

## 3. Wake the services and start the app

The product runs as two services on Render's free plan. They go to sleep
after about 15 minutes without use, and waking one can take up to a minute.
Wake both first, then start the app:

```sh
curl -sS https://ospsd-team4-product.onrender.com/readyz; echo
curl -sS https://ospsd-team4-product-agent.onrender.com/readyz; echo
focus-day
```

Wait until both `curl` commands print `"status":"ready"`. If one hangs or
fails, run it again after a few seconds. On Windows, use `curl.exe` in
PowerShell (plain `curl` is a different command there).

`focus-day` uses these two services by default; you set nothing.

## 4. Sign in

The first time, the app shows a sign-in screen.

1. Press **Sign in with Google** (or `Enter`). Your browser opens. If it
   does not, copy the address shown in the terminal into your browser.
2. Choose your **group's shared Google account**.
3. When the browser says **Signed in, you can close this tab**, go back to
   the terminal. The tab line now says `Signed in as <your name>`.

You have 5 minutes to finish in the browser. `Esc` stops waiting.

The app keeps you signed in using your system keychain (Keychain on macOS,
Credential Manager on Windows, Secret Service on Linux), so you do not sign
in again next time. If your Linux machine has no keychain, the app says so
once at startup and you sign in each time it starts. To keep the sign-in in
a file that only you can read instead, start the app with:

```sh
focus-day --store-token-in-file
```

Add that flag every time you start the app.

## 5. Connect your accounts

Press `n` to open **Connections**. It has one row each for Trello, Google
Calendar and Dropbox. Each row says `Connected`, `Needs reconnecting` or
`Not connected`.

1. On the **Trello** row, press **Connect**. Your browser opens. Approve
   access. The app also shows the address on screen
   (`Open this address to connect Trello: ...`) in case the browser does not
   open. The row changes to `Connected` within a few seconds of your
   approval.
2. When Trello connects, a **Choose a Trello list** window opens by itself.
   Use `Up` and `Down` to pick the list your cards are read from, then press
   `Enter`. Lists are grouped by board. The row then shows `Board / List`.
   For now, pick **your group's own list** (set it up in section 6 first if
   you have not, then press **Choose list** on the Trello row).
3. On the **Google Calendar** row, press **Connect** and approve access with
   your group's Google account. See [the warnings](#warnings-you-should-expect).
4. On the **Dropbox** row, press **Connect** and approve access. Focus Day
   can use only its own app folder in your Dropbox.

`Esc` stops waiting for a connection. After 10 minutes the screen says
`Not connected. Try again.`: press **Connect** again.

## 6. Prepare your group's Trello list

In Trello, create a board and a list in your group's Trello account, and add
three or four cards. Short titles work best, for example `Write release
notes`. Then choose that list in Focus Day (section 5, part 2).

## 7. Two Trello lists: your group's list and OSPSD-class-list

You will use two lists.

**Your group's own list.** You have full control here. Use it to try
everything freely, including marking cards done (which deletes them from
Trello).

**OSPSD-class-list.** A shared list that every group can add cards to. Use it
to see how Focus Day works *between* people:

- Issue status shows another group's plan for a card, because users on the
  same list see each other's plans.
- Focus day skips cards that another group planned recently. It lists them
  as `Skipped (a teammate planned it recently):` with the planner's name and
  the day they planned it.

### How to switch lists

1. Press `n` for Connections.
2. On the Trello row, press **Choose list**.
3. Pick the other list and press `Enter`.

Switching keeps your saved plans.

If OSPSD-class-list is missing from **Choose list**, join the board on Trello
first (open <https://trello.com/b/IAnpbGRl/my-trello-board> and click **Join
board**), then reopen **Choose list**.

### Rules of the road

1. **Book or discard a proposed plan before you switch lists.** A plan you
   proposed on one list will not book after the list changes. The app shows
   a new plan to review instead: `The plan changed since you reviewed it:
   here is the new one. Submit the form again to approve it.`
2. **Use a different day for each list.** Each account can book only one
   focus day per calendar day. A second run for the same day stops with
   `A standup doc already exists for this day; replay the earlier response
   instead`. For example, plan your own list for tomorrow and the class list
   for the day after. To redo a day, first delete that day's calendar events
   (titled `Focus: ...`) and the note `standup-<day>.md` from your Dropbox.
3. **On the class list, start each card title with your group name**, for
   example `[Team 2] Write release notes`. Then everyone can find cards by
   title in issue status.
4. **You can report progress only on cards in your own booked plan.** Focus
   Day refuses a report on any other card (`not in your approved plan for
   this day`), so you cannot mark another group's planned card done through
   the app. Reporting 0% remaining (100% done) deletes the card from Trello
   for everyone, so on the class list plan and finish only your own group's
   cards. Do not edit or delete other groups' cards in Trello directly:
   Trello itself lets any board member do that.
5. **A card another group planned recently is skipped in your focus day.**
   "Recently" means another group has it planned for a day no more than 7
   days before the day you are planning, or any later day. That is expected,
   and it is one of the behaviors to look at. Your own earlier plans never
   cause a skip. Once that window passes, the card can be planned (and
   finished) by anyone on the list.

## 8. Sample tasks

Focus Day is agent-first: type what you want on the **Agent** tab (`a`),
review the preview, and approve it. Each task below starts with the agent.
The screens (`f`, `s`) are the manual fallback, if the agent is unavailable
or you want to fill in every detail yourself.

Do these on your group's own list first.

### A. Plan a focus day

**With the agent:**

1. Press `a` for the **Agent** tab.
2. Type a request that names a busy time, and press `Enter`. For example:

   ```text
   Plan my focus day for tomorrow. I'm busy from noon to 2pm, so nothing then.
   ```

   You can also name your working hours (`I work 9 to 5`) or a block length
   (`45-minute blocks`). Times are read in New York time.
3. Read the preview. It starts with `Preview: nothing has been booked or
   changed yet.` and shows the blocks and the standup note. Check that no
   block overlaps your busy time.
4. Press the **Approve focus day** button.

If the agent asks for a date, answer with `YYYY-MM-DD`.

While the agent works, the answer area shows `Asking the agent…`. To stop
it, press **Clear conversation**. The agent stops before its next step and
replies `Conversation cleared. Previously completed changes remain.` Until
you approve, the agent only previews, so nothing was booked or changed. A
request also stops on its own after 4 model turns, 8 tool requests or 50
seconds, with a reply saying which limit it reached; as with Clear, nothing
was changed. Once you press **Approve**, the change is sent and cannot be
cancelled; if the outcome is unclear, **Resume conversation** says so, and
you should check your calendar and Trello before trying again.

**With the form (manual fallback):**

1. Press `f` for the **Focus day** screen. It says `Planning as <your name>`.
2. Fill in:
   - **Day**: the day to plan, as `YYYY-MM-DD`. Use tomorrow.
   - **Window**: your working hours, for example `09:00` to `17:00`.
   - **Block min**: minutes per focus block, for example `45`. Leave empty
     for the default.
   - **Time zone**: your own, for example `America/New_York`.
   - **Busy**: press **+ add busy time** for each meeting and enter its
     start and end as `HH:MM`, for example `12:00` to `14:00`. Focus Day does
     not read your calendar, so list your meetings here.
3. Press **Submit**. Nothing is booked yet. The timeline shows the proposed
   blocks (`▚▚`) and the standup note as plain text. The panel says
   `Press b to book these blocks, or change the form and submit again.`
4. Press `b` to book exactly that plan. If a text box has focus, press `Esc`
   first, or the `b` is typed into the box.

On this screen, the timeline then shows each booked block (`██`) with its
time and card title. The step list shows `✓ Read your issues`,
`✓ Planned your day`, `✓ Booked calendar blocks` and `✓ Wrote standup doc`.
Cards that did not fit are listed under `Not scheduled (no free slot)`. Press
`c` to copy the standup note's path.

**Check the results (either way):**

- In Google Calendar, on that day, there are events titled
  `Focus: <card title>`, and none during your busy time.
- In your Dropbox app folder (under `Apps`) there is `standup-<day>.md`.

### B. Ask an issue's status

**With the agent:** on the Agent tab, type
`When am I working on <card title>?`. The agent answers with the card's
day and block time, its owner ("you" if it is yours) and how much is left
(or "no progress reported yet"). If several cards match, it lists them
so you can pick one.

**With the Status screen (manual fallback):**

1. Press `Esc` if a text box has focus, then `s`.
2. In **Ask about an issue**, type part of a card title (any case), or
   `id:<id>` for a card ID. Press `Enter`. **Day** is optional
   (`YYYY-MM-DD`); empty means the day the card was last planned,
   whether that is today, earlier or later.
3. If several titles match, choose one with the arrow keys and `Enter`.

You get a card showing the title, a badge, who owns it, when its block is,
and how much is left, plus a timeline.

| Badge | Means |
| --- | --- |
| `● Scheduled` | It has a block on the day you asked about |
| `⚠ Block passed, no report` | Its last planned block has ended and no progress was reported |
| `○ Not scheduled <day>` | You set a **Day** its owner's plan has no block for it; the card says when it was last planned |
| `◌ Not planned` | No approved plan includes it yet |

Leave **Day** empty to see the block of the card's newest plan. If you set a
day the card was not planned for, you will see `Not scheduled` for that day.

**On the class list**, also ask about another group's card. You should see
that group's plan for it and its owner's name.

### C. Report progress

Progress is reported from the **Agent** tab only. There is no manual screen
for it. Do this after you have booked a day (task A), and name that day.

1. Press `a`.
2. Type, for example, `On 2026-12-04 I'm 75% done with <card title>`. To say
   it is finished, type `On 2026-12-04 <card title> is finished`.
3. Read the preview: `Progress changes for <day>` and the list of actions.
4. Press **Approve progress update**.

**What happens:**

- 75% done records 25% remaining. The next plan gives that card a shorter
  block.
- 0% remaining (finished) renames the calendar block to `Done: <card title>`
  and **deletes the card from Trello**. You can report only on cards in
  your own booked plan for that day; on the class list, keep to your own
  group's cards.

If the agent asks for the date or the card, answer and continue.

### Try it between groups

This uses OSPSD-class-list and a day that neither list has booked yet, for
example the day after tomorrow.

1. In Trello, add a card to OSPSD-class-list with your group prefix, for
   example `[Team 2] Try the class list`.
2. In Focus Day, press `n`, press **Choose list** on the Trello row, and pick
   OSPSD-class-list.
3. Press `a` and type, for example,
   `Plan my focus day for the day after tomorrow. I have a meeting from 10 to 11am.`
   Review the preview, then press **Approve focus day** (or use the `f`
   screen, **Submit**, then `b`).
4. On the Agent tab, ask about another group's card by its title, for
   example `When is [Team 3] Write release notes scheduled?`. You see that
   group's plan and its owner. (Manual: press `s` and type the title.)
5. Once another group has planned some cards, plan again for a new day. Their
   recently planned cards are listed as skipped, with the planner's name
   (`Skipped (a teammate planned it recently):` on the `f` screen).
6. When done, switch back to your group's list the same way.

## 9. If something goes wrong

| What you see | What to do |
| --- | --- |
| “You don’t have a booked focus day for …” | The card can exist in Trello even if you have no booked plan for that date. Submit the progress report with the date the card was scheduled for. If it has never been scheduled, book a focus day containing the card first. |
| `Agent request failed (HTTP 503).` or `(HTTP 504)` | A service was asleep. Run the two `curl` commands from section 3 until both print `"status":"ready"`, then send your request again. |
| `Agent request failed (HTTP ...)` with another number | Check the request details and use the Focus day and Status screens, which do not use the agent. |
| `<Provider> needs reconnecting` | Press **Reconnect** and approve again. Then press `f` and submit again; your form values are kept. |
| OSPSD-class-list is not in **Choose list** | Accepting the invite is not enough. Open <https://trello.com/b/IAnpbGRl/my-trello-board>, click **Join board**, then reopen **Choose list**. |
| `Choose a Trello list, then try again.` | Press `n`, then **Choose list** on the Trello row, and pick a list. |
| `A standup doc already exists for this day; replay the earlier response instead` | That day is already booked. Pick another day, or delete that day's events and `standup-<day>.md` and try again (rule 2 in section 7). |
| `The plan changed since you reviewed it: here is the new one. Submit the form again to approve it.` | Cards or the list changed since you proposed. Submit again, review, then press `b`. |
| `Submit the form again to see a new plan.` | Your approval expired or was already used. Submit again. |
| `Your session ended. Sign in again.` | Sign in again (section 4). Your form keeps its values. |
| `Cannot reach the service at ...` | Check your internet connection, then run the `curl` commands from section 3. If you set `FOCUS_DAY_API_URL` earlier, unset it. The app stays open. |
| `Press r to finish booking.` | A run stopped partway. Press `r` and only the missing blocks are booked. |
| `Check the spelling, or search by ID with id:<issue id>.` | No card matched. Try part of the title, or `id:<id>`. |

## 10. Finishing up

- **Disconnect** a service: press `n`, press **Disconnect** on its row, and
  confirm. For Google Calendar or Trello this removes your saved plans and
  pending approvals; events already in your calendar stay. For Dropbox it
  cancels pending approvals; your saved plans stay.
- **Sign out** on this computer: `focus-day --sign-out`, or press
  `Ctrl+P` and choose **Sign out**.
- **Sign out everywhere**: `focus-day --sign-out-all`.
- **Delete your account**: press `u`, type your display name exactly, and
  press **Delete account**. It deletes everything Focus Day saved for you and
  cannot be undone.

Your calendar events and Dropbox notes stay in your own accounts. Delete them
there if you want them gone. Signing out of Focus Day does not sign you out
of Google in your browser.

## 11. Getting help

Post in the support thread (see [Support](#support) above). Include:

- The section and step you were on.
- The exact message you saw, and any trace ID it shows.
- What you had typed or chosen.

**Never share a code or an address from your browser's address bar.**

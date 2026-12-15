# focus-day TUI

`focus-day` is the terminal interface to the [product service](../README.md).
You fill in a form and it proposes focus blocks around your busy times on a
day timeline. Once you approve that plan, it books the blocks in your
calendar and writes a standup doc.

It talks to the product API over HTTP only. Every product decision (what to
plan, book or retry) stays in the API; the TUI turns your input into the
API's request and shows what comes back.

Screens available now:

| Key | Screen | API call |
| --- | --- | --- |
| `f` | Focus day | `POST /v1/focus-day` |
| `s` | Status | `GET /v1/issue-status` |
| `a` | Agent | `POST /v1/agent/messages` on the agent service (`--agent-url`) |
| `n` | Connections | `GET /v1/connections`, `POST` and `DELETE /v1/connections/{provider}`, `GET /v1/connections/trello/lists`, `PUT /v1/connections/trello/settings` |
| `u` | Account | `GET`, `PATCH` and `DELETE /v1/me` |

The Progress screen comes with its endpoint (#86).

## Installation

Pick the row for your computer. Every method installs the same `focus-day`,
which talks to the deployed product by default, so it needs no flags or
setup. The first sign-in is in [GETTING_STARTED.md](../docs/GETTING_STARTED.md);
a step-by-step guide for each OS, with checksum verification and the
first-run security warnings, is in [INSTALL.md](../docs/INSTALL.md).

| OS | Method | Command |
| --- | --- | --- |
| macOS, Linux | Homebrew | `brew install tyler-arciniaga/tap/focus-day` |
| Windows | Scoop | `scoop bucket add team4 https://github.com/Tyler-Arciniaga/scoop-bucket` then `scoop install focus-day` |
| Any | [uv](https://docs.astral.sh/uv/) | `uv tool install focus-day-tui` |
| Any | pipx (needs Python 3.14) | `pipx install focus-day-tui` |
| Any | Download the binary | Get `focus-day-<os>-<arch>` and `SHA256SUMS` from the [latest release](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases?q=focus-day-v), then `shasum -a 256 -c SHA256SUMS --ignore-missing` (Windows: `Get-FileHash`). See [INSTALL.md](../docs/INSTALL.md) |
| Any | Build from source | [Build from source](#build-from-source) |

Release assets: `focus-day-windows-x64.exe`, `focus-day-macos-arm64`,
`focus-day-macos-x64`, `focus-day-linux-x64`. The binaries are not code
signed, so macOS and Windows warn the first time you run one
([INSTALL.md](../docs/INSTALL.md) shows what to click). Check the installed
version with `focus-day --version`; what changed is in
[CHANGELOG.md](CHANGELOG.md), which also states the backwards-compatibility
policy between releases of the TUI and the service.

## Local development

To use the deployed product, follow [GETTING_STARTED.md](../docs/GETTING_STARTED.md);
the sections below run `focus-day` against an API on your own machine.

### Build from source

You need [uv](https://docs.astral.sh/uv/) 0.12.17 or newer. uv downloads
Python 3.14 if you do not have it. From the repository root:

```sh
cd product/tui
uv sync
```

### Start the API with the fakes

In a second terminal, start the product service with its in-memory
providers and state store. They need no credentials or database, and the
fake tracker holds three demo issues ("Draft the design doc", "Review the
partner integration", "Write the standup summary"):

```sh
cd product
uv sync --locked
export TRELLO_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeTrelloConnector
export GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector
export DROPBOX_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeDropboxConnector
export TOKEN_ENCRYPTION_KEYS="$(uv run python -c 'from ospsd_team4_product.connections.crypto import new_key_entry; print(new_key_entry(1))')"
export STATE_DB_URL=memory://
# Sign-in (#107): Clerk dev-instance values; see ../README.md#configuration.
export PUBLIC_BASE_URL=http://127.0.0.1:8000
export CLERK_ISSUER=https://<slug>.clerk.accounts.dev
export CLERK_CLIENT_ID=<client id> CLERK_CLIENT_SECRET=<client secret>
uv run uvicorn ospsd_team4_product.main:app --port 8000
```

**Since #111 the API needs a signed-in user with connected providers**
(`POST /v1/focus-day` and `GET /v1/issue-status` return 401 without a
session, 409 `reconnect_required` without a connection). focus-day signs in
(see [Signing in](#signing-in)) and connects the providers on its
Connections screen ([Connect your accounts](#connect-your-accounts)).

Wait for `Application startup complete.` The Clerk values belong to the API
only; the TUI never sees them. With placeholder values the API starts, but
signing in fails at Clerk.

### Launch `focus-day`

With no options `focus-day` uses the deployed service. To use the API you
just started, point it at your machine (`FOCUS_DAY_AGENT_URL` is only needed
for the agent screen, which needs the agent service from `product/`):

Back in the first terminal (`product/tui`):

```sh
export FOCUS_DAY_API_URL=http://localhost:8000
export FOCUS_DAY_AGENT_URL=http://localhost:8003
uv run focus-day
```

The first time, focus-day asks you to sign in: press **Sign in with
Google** and finish in your browser (see [Signing in](#signing-in)). After
that the bottom panel says `Connected to http://localhost:8000.` (or the deployed
URL, if you set no option). If it says
`Cannot reach the service at …`, the API you started is not running or
listens on another port; the app stays open, so start the API and submit.

Launch options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--api-url URL` | `$FOCUS_DAY_API_URL`, else `https://ospsd-team4-product.onrender.com` | Where the product API runs |
| `--agent-url URL` | `$FOCUS_DAY_AGENT_URL`, else `https://ospsd-team4-product-agent.onrender.com` | Where the agent service runs |
| `--timeout SECONDS` | `60` | How long to wait for each request |
| `--store-token-in-file` | off | Keep your sign-in in `~/.config/focus-day/credentials.json` instead of the system keychain ([details](#no-keychain-linux)) |
| `--sign-out` | | End this device's sessions and delete its stored sign-ins (keychain and file), then exit without opening the screen |
| `--sign-out-all` | | End every session of your account, on every device, then exit |
| `--version` | | Print the version and exit |

A bad option (for example `--timeout soon`) prints the usage and exits with
code 2 before the screen opens.

### Connect your accounts

Press `n` for the Connections screen. It has one row per provider (Trello,
Google Calendar and Dropbox) with its status, the connected account and,
for Trello, the list your focus blocks come from:

![Connections: all three connected](docs/connections-connected.svg)

| Status | Means | Actions |
| --- | --- | --- |
| `Connected` | The provider is linked to your account | **Disconnect**; for Trello also **Choose list** |
| `Needs reconnecting` | The provider no longer accepts the saved connection (for example you revoked it there) | **Reconnect**, **Disconnect** |
| `Not connected` | Not linked yet | **Connect** |

![Connections: Google Calendar needs reconnecting](docs/connections-reconnect.svg)

![Connections: nothing connected yet](docs/connections-none.svg)

**Connect all three:**

1. Click **Connect** on the Trello row. focus-day asks the API for the
   provider's authorize address (`POST /v1/connections/trello`), opens it
   in your browser and also shows it on the screen (`Open this address to
   connect Trello: …`), in case your browser does not open. Approve access
   in the browser.
2. focus-day checks `GET /v1/connections` every 2 seconds, for up to 10
   minutes, and the row changes to `Connected` as soon as the provider
   answers. `Esc` (or **Cancel**) stops waiting. If the 10 minutes pass, the
   screen says `Not connected. Try again.`: click **Connect** again.
3. When Trello connects, **Choose list** opens by itself: pick the list your
   issues are read from (the lists are grouped by board; `Up`/`Down` and
   `Enter` choose, `Esc` closes without choosing). The row then shows
   `Board / List`. Click **Choose list** to change it later.
4. Repeat for Google Calendar and Dropbox.

**Disconnect** asks first and says what it removes:

- Google Calendar or Trello: `This removes your saved plans and pending
  approvals, and cancels any unfinished replay. Events already in your
  calendar stay there.`
- Dropbox: `This cancels pending approvals and any unfinished replay. Your
  saved plans stay.`

**Cancel** sends nothing. If the provider could not be told to revoke
focus-day's access, the screen adds `Also revoke Focus Day at <address>`:
open that address to finish it yourself.

**Reconnect prompts.** When the API answers 409 `reconnect_required` to a
request (booking, a status question, or choosing a list), the screen shows a
banner, `<Provider> needs reconnecting`, with a **Reconnect** button. It
takes you to the Connections screen and runs the connect above. Nothing you
typed is lost: press `f` to return to the form with its values and submit
again (focus-day does not retry by itself). When the API answers 412 because
no Trello list was chosen, **Choose list** opens instead.

focus-day never writes the authorize address, a token or the address's
`state` to a log or a notification: the address goes to your browser and to
that screen only.

### Plan a focus day

![The Focus day screen after a successful run](docs/focus-day.svg)

There is no field for who you are: the form says `Planning as <your name>`,
and the service takes that from your signed-in session and plans your own
issues, calendar and standup doc.

1. **Day**: today by default, as `YYYY-MM-DD`.
2. **Window**: your working hours as `HH:MM` – `HH:MM`, for example
   `09:00` – `17:00`. Leave both empty to use the service's default.
3. **Block min**: how long each focus block is, in minutes. Leave empty to
   use the service's default.
4. **Time zone**: your system time zone by default, as an IANA name such
   as `America/New_York`.
5. **Busy**: press **+ add busy time** for each meeting and enter its start
   and end as `HH:MM` on that day. **remove** deletes a row; an empty row
   is ignored.
6. Press **Submit** (or `Enter` in any field).

The timeline on the right shows your window and busy times while you type.
While the request runs, the bottom panel says `Planning your focus blocks…`;
press `Esc` to stop waiting or `q` to quit.

Submit only proposes a plan: nothing is booked yet. The timeline shows each
proposed block (`▚▚`). The panel shows the exact standup Markdown as plain
text and says
`Press b to book these blocks, or change the form and submit again.`
Press `b` to book exactly that plan (the API's propose-then-confirm, see
[ERRORS.md](../docs/ERRORS.md#propose-and-confirm)). Changing any field
drops the proposal, so you never book a plan for a form you have since
edited; submit again to see the new one. If the issues changed between the
two steps, the API refuses to book, and the TUI shows the new plan for you
to review. Submit again for a fresh proposal before pressing `b`.
The Agent tab also shows the standup Markdown when it proposes a focus day.

When the booking finishes:

- The **timeline** shows each booked block with its time and issue title.
  The legend explains the marks: `▚▚` proposed, `██` booked, `░░` failed,
  `··` skipped, `▒▒` busy.
- Issues that did not fit are listed under the timeline as
  `Not scheduled (no free slot)`.
- Issues a teammate planned recently (the service's `skipped_issues`,
  [DESIGN.md](../docs/DESIGN.md)) are listed under them as
  `Skipped (a teammate planned it recently)`, one per line with the
  teammate's name and the day they planned it. The Agent tab's preview
  lists them the same way.
- The **step list** shows ✓ done, ✗ failed (with why), or – skipped for
  "Read your issues", "Planned your day", "Booked calendar blocks" and
  "Wrote standup doc".
- The **standup doc** path is shown; press `c` to copy it.

A problem with the form (an empty day, a time that is not `HH:MM`, an
end before its start, …) is shown next to the field and nothing is sent.
Problems the API finds are shown the same way when they belong to a field.
Every error message says what to do next.

### Finish a run that stopped partway (Retry)

If the calendar or storage fails partway, the timeline shows which blocks
were booked, which one failed and which were skipped, and the panel says
`Press r to finish booking.` Press `r`: the TUI sends the API the plan and
the events it already booked (`replay`), so only the missing blocks are
booked and nothing is booked twice. This also works after you close and
reopen the app, as long as the same account is signed in: a saved run is
never offered to another account. With nothing to retry, `r` says
`Nothing to retry.`

To try it, restart the API with a calendar that fails on its
second booking:

```sh
export GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeGoogleCalendarOutageConnector
uv run uvicorn ospsd_team4_product.main:app --port 8000
```

Submit, press `b`, then press `r`. The run is recorded in
[docs/evidence/tui-walkthrough.md](../docs/evidence/tui-walkthrough.md).

### Ask about an issue (Status)

After a focus day is booked, press `Esc` then `s`. Type into
**Ask about an issue** and press `Enter`:

- `design`: any part of an issue's title, in any case.
- `id:demo-1`: an issue ID.

**Day** is optional (`YYYY-MM-DD`); empty means the day the
issue was last planned, whether that is today, earlier or later. This box is a
stand-in: the product's language box will replace it, and the answer below
will look the same.

The answer is a card for the issue: its title and ID, a badge, who owns
it ("You" when it is yours), when its block is (in your time zone, with "today", "tomorrow" and so
on), and how much is left. A timeline beside the card (under it in a narrow
terminal) marks the block. The same answer as one sentence is under the card.

![Status: a scheduled block](docs/status-scheduled.svg)

| Badge | Means |
| --- | --- |
| `● Scheduled` | It has a block on the day you asked about |
| `⚠ Block passed, no report` | Its last planned block has ended and no progress was reported; a warning under the card says when |
| `○ Not scheduled <day>` | You set a **Day** its owner's plan has no block for it; the card says when it was last planned |
| `◌ Not planned` | No approved plan includes it yet |

![Status: a block that passed with no report](docs/status-passed.svg)

![Status: planned for another day, not today](docs/status-unscheduled.svg)

![Status: in no approved plan yet](docs/status-unplanned.svg)

When several titles match, pick one from the list with the arrow keys and
`Enter`; `Esc` goes back to the box.

![Status: several matches](docs/status-ambiguous.svg)

Nothing on this screen changes anything: the endpoint only reads. Every
error says what to do next, for example
`Check the spelling, or search by ID with id:<issue id>.` when nothing
matches.

### Signing in

![The sign-in screen](docs/sign-in.svg)

focus-day shows the sign-in screen when it has no stored sign-in, or when
the stored one no longer works. Press **Sign in with Google** (or `Enter`):

1. focus-day starts a one-time listener on `127.0.0.1` (on a free port) and
   opens your browser at the API's `/auth/start` page. The address is also
   shown on the screen, in case your browser does not open.
2. Pick your Google account. The browser comes back to focus-day's
   listener and shows `Signed in, you can close this tab`.
3. focus-day shows the Focus day screen, with `Signed in as <your name>` on
   the tab line.

![Signed in](docs/signed-in.svg)

You have 5 minutes to finish in the browser; `Esc` stops waiting. A
cancelled sign-in shows `Sign-in cancelled.`, and nothing is stored.

Under the hood this is an OAuth authorization-code flow with PKCE
(`S256`) and a `state` check. focus-day holds no client secret and never
talks to Clerk: it knows only the API's address.

**Staying signed in.** An hour-long access token is refreshed
automatically, a minute before it expires or after the API rejects it, so
you sign in again only after 30 days without use (or 90 days in all). If
the session has ended (for example, you signed out everywhere from another
device), focus-day shows `Your session ended. Sign in again.` over the
screen you were on: your form keeps its values, and the request you made
goes through once you are signed in, if you sign in to the same account
(with another account, focus-day does not send it; repeat it yourself if
you mean to). Several focus-days running on one device share the stored
sign-in, and a refresh by one is picked up by the others. When the API asks
for a recent sign-in (403 `reauthentication_required`, for sensitive
account actions, #110), focus-day asks you to sign in again the same way and
then repeats the action once.

#### Where your sign-in is kept

| Where | When |
| --- | --- |
| The system keychain (macOS Keychain, Windows Credential Manager, the Secret Service on Linux), as one entry under service `focus-day` and your API's address | By default |
| Memory only: you sign in each time focus-day starts | When there is no keychain; focus-day says so once at startup |
| `~/.config/focus-day/credentials.json`, mode `0600` | Only with `--store-token-in-file` |

focus-day reads and writes the keychain directly, so if the keychain stops
to ask you something (macOS asking to allow access, a locked Secret Service
asking for its password), focus-day does not respond until you answer.
This is rare: usually only the first time after you install or upgrade
focus-day.

#### No keychain (Linux)

On a Linux box without a Secret Service (a server, a container, WSL),
focus-day says:

> No system keychain found; you will need to sign in each time you start
> focus-day. Use --store-token-in-file to keep it in a file readable only by
> you.

`focus-day --store-token-in-file` writes your sign-in to
`~/.config/focus-day/credentials.json`, created readable and writable only
by you (`0600`, in a `0700` folder), and shows a warning naming the file.
Pass the flag every time: without it, focus-day does not look at the file.
Anyone who can read the file can use focus-day as you, so focus-day refuses
a file that other users can read, and exits with:

```
focus-day: /home/you/.config/focus-day/credentials.json can be read by other users, so focus-day did not use it. Delete it (rm /home/you/.config/focus-day/credentials.json) and sign in again.
```

#### Signing out

| How | What it does |
| --- | --- |
| **Sign out** in the command palette (`Ctrl+P`), or `focus-day --sign-out` | Ends this device's sessions (`POST /auth/logout`) and deletes the stored sign-ins |
| **Sign out everywhere** in the command palette, or `focus-day --sign-out-all` | Ends every session of your account on every device (`POST /auth/logout-all`), for example after losing a laptop |

The stored sign-in is deleted even when the API cannot be reached; then
focus-day says `Signed out on this device; the server could not be reached
to revoke the session.` Sign out again once the API is back if you need the
session revoked on the server.

Both look in the system keychain **and** in
`~/.config/focus-day/credentials.json`, with or without
`--store-token-in-file`, so a sign-in kept by an earlier run in the other
place is ended too. A credentials file that other users can read is not
used to sign in, but signing out still revokes its session and deletes it.

Signing out also clears what the previous account left on the screens: a
plan waiting to be booked (`b`), a run to retry (`r`) and Status answers.
The same happens when a session ends and a different account signs in;
signing in again as the same account keeps them.

```sh
focus-day                         # no sign-in yet: Sign in with Google -> browser -> back
focus-day --store-token-in-file   # on a Linux box with no keychain
focus-day --sign-out              # or --sign-out-all after losing a device
```

### Account

Press `u` for the Account screen:

- **Display name**: the name from `GET /v1/me`. Type a new one next to
  **Rename** and press the button (or `Enter`): `PATCH /v1/me`. The name on
  the tab line of every screen and `Planning as …` on the form change at
  once, and the stored sign-in keeps it for the next start. A name the API
  refuses (422) is explained under the box, and nothing changes.
- **Sign out** and **Sign out everywhere**: the same as the command palette
  entries (see [Signing out](#signing-out)).
- **Delete account**: type your display name exactly, as shown, in the box;
  only then does **Delete account** turn on. It sends `DELETE /v1/me`
  (confirmed), deletes the stored sign-in from this device and returns to
  the sign-in screen with `Your account was deleted.`

For sensitive actions (rename, delete) the API may ask for a recent
sign-in (403 `reauthentication_required`): focus-day shows the sign-in
screen, and once you have signed in it repeats the action once.

### Key bindings

| Key | Action | When |
| --- | --- | --- |
| `f` | Go to the Focus day form | always |
| `s` | Go to Status (or back to its box) | always |
| `a` | Go to Agent | always |
| `n` | Go to Connections | always |
| `u` | Go to Account | always |
| `Enter` | Submit / ask / pick a match / choose a list | in a form field, the match list or Choose list |
| `b` | Book: approve and book the proposed plan | a plan is proposed |
| `r` | Retry: finish the last run that stopped partway | a run is saved |
| `c` | Copy the standup doc path | after a successful booking |
| `Esc` | Stop waiting / leave a text field so single-key shortcuts work / from the match list back to the box | always |
| `q` | Quit | outside a text field |
| `Tab` / `Shift+Tab` | Next / previous field | always |
| `Enter` | Sign in with Google | on the sign-in screen |
| `Esc` | Stop waiting for the browser | while signing in |
| `Esc` | Cancel connecting a provider | while Connections waits |
| `Esc` | Close Choose list or Disconnect without doing anything | in either dialog |
| `Ctrl+P` | Command palette: Sign out, Sign out everywhere | when signed in |

`f`, `s`, `a`, `n`, `u`, `b`, `r`, `c` and `q` type into a text field when one is focused; press
`Esc` first. The footer always lists the keys that work right now.

## What it saves

In `~/.focus-day/` (or `$FOCUS_DAY_STATE_DIR`):

| File | Contents | When |
| --- | --- | --- |
| `preferences.json` | window, block minutes, time zone | after each successful booking; used as the form's defaults next time |
| `last-focus-day.json` | the request, `plan` and `created` of a run that stopped partway, and the ID of the account that ran it | after a run fails at booking or the doc; offered only to that account; deleted after any successful booking (a proposal keeps it) |

Both are conveniences on your machine; deleting them is safe. Your sign-in
is kept separately (see [Where your sign-in is kept](#where-your-sign-in-is-kept)).

## Development

Same checks as CI (`.github/workflows/ci-product.yml`, job `tui`), from
`product/tui`:

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests packaging
uv run pytest
```

### Releasing

A version tag `focus-day-vX.Y.Z` builds the binaries, publishes the release,
PyPI package, Homebrew formula and Scoop manifest
(`.github/workflows/release-tui.yml`). The steps are in
[DEPLOYMENT.md](../docs/DEPLOYMENT.md#releasing-the-tui); the helpers are
`packaging/release.py` (tested in `tests/test_release_packaging.py`). To
build the binary for your own OS with the release workflow's command, from
`product/tui`:

```sh
uv run --locked --with "pyinstaller==6.22.3" pyinstaller --onefile --clean --noconfirm \
  --name focus-day-local --collect-data focus_day_tui --collect-data textual \
  --collect-submodules keyring --copy-metadata keyring --copy-metadata focus-day-tui \
  packaging/entry.py
./dist/focus-day-local --version
```

The tests drive the app with Textual's `App.run_test()` and fake the API
with `httpx.MockTransport` (injected through `FocusDayApp(transport=…)`),
using response bodies from [DESIGN.md](../docs/DESIGN.md) and
[ERRORS.md](../docs/ERRORS.md). `tests/test_terminal.py` also starts the app
in a pseudo-terminal, which catches startup problems the headless harness
cannot. `tests/test_import_boundary.py` keeps the TUI off the product's
code, databases and provider packages, and fails if the TUI's source names
a Clerk setting, `client_secret` or any `*_SECRET`.

The sign-in tests (`tests/test_sign_in.py`, `tests/test_session.py`) use an
in-memory keychain (`keyring.set_keyring`), a fake of the API's `/auth/*`
endpoints and a fake browser (`tests/fake_auth.py`), and the real loopback
listener on a local socket. They never touch your keychain or your home
folder. `FOCUS_DAY_UPDATE_SCREENSHOTS=1 uv run pytest tests/test_sign_in.py`
rewrites `docs/sign-in.svg` and `docs/signed-in.svg`.

The connections and account tests (`tests/test_connections.py`,
`tests/test_reconnect.py`, `tests/test_account.py`) fake `/v1/connections*`
and `/v1/me` with a mutable state that records every request
(`tests/fake_connections.py`). Their screenshots, `docs/connections-*.svg`
and `docs/focus-day.svg`, are compared with the screen's text on every run;
`FOCUS_DAY_UPDATE_SCREENSHOTS=1 uv run pytest` rewrites them (and the
sign-in ones) when a screen changes on purpose.

| Module | Role |
| --- | --- |
| `cli.py` | `focus-day` launch options |
| `app.py` | The Textual app and the Focus day screen |
| `status_screen.py` | The Status screen |
| `connections_screen.py` | The Connections screen: one row per provider, connect and disconnect |
| `connect_flow.py` | Connect a provider: the authorize URL, the browser, then polling until it is connected |
| `choose_list_screen.py` | Choose list: the Trello list picker, grouped by board |
| `confirm_disconnect.py` | The Disconnect dialog and what it invalidates |
| `reconnect_banner.py` | The `<Provider> needs reconnecting` banner and its Reconnect button |
| `account_screen.py` | The Account screen: rename, sign out, delete the account |
| `status_query.py` | The Status box's text to query parameters (the placeholder the language box replaces) |
| `status_view.py` | An issue-status answer as a card, badge, sentence and timeline; pure, no app or HTTP |
| `tabs.py` | The tab line at the top of each screen (Focus day, Status, Connections, Account) |
| `form.py` | Form input to the API request; form-level checks |
| `client.py` | HTTP calls and response parsing; the bearer token, refresh and sign-out |
| `credentials.py` | Where the sign-in is kept: keychain, memory or the `0600` file |
| `signin.py` | The browser sign-in: PKCE and the loopback listener |
| `signin_screen.py` | The sign-in screen |
| `signout.py` | Sign out wherever a sign-in is kept: the session in use, the keychain and the file |
| `messages.py` | Steps and errors in user terms |
| `timeline.py` | The day timeline |
| `state.py` | `preferences.json` and `last-focus-day.json` |

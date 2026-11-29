# Getting started with Focus Day

> **Draft.** This page describes the flow being built in
> [#106](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues/106).
> Steps marked *(pending #NNN)* are not available until that issue merges.
> Before the outside-tester review (#119), a teammate who did not write this
> page walks through it from a fresh clone, and each step is checked against
> the running service.

Focus Day plans focus blocks for the issues on your Trello list, books them
in your Google Calendar, and writes a standup note to your Dropbox. You use
it from a terminal app, `focus-day`. It acts only through your own accounts,
which you connect once and can disconnect at any time.

You need:

- A computer with a terminal, and a web browser on that same computer.
- [uv](https://docs.astral.sh/uv/) 0.12.17 or newer. uv downloads Python
  3.14 if you do not have it.
- A Google account. Your Google address must have been added as a tester by
  the team: ask them before you start.
- A Trello account with a board and a list of cards you want to plan.
- A Dropbox account (the free plan is enough).

You never need any of the team's passwords or keys.

## 1. Install the app

```sh
git clone https://github.com/Tyler-Arciniaga/OSPSD-Team-4.git
cd OSPSD-Team-4/product/tui
uv sync
```

## 2. Sign in *(pending #108)*

```sh
uv run focus-day --api-url https://ospsd-team4-product.onrender.com
```

The first request can take up to a minute while the free service wakes up.

1. Choose **Sign in with Google**. Your browser opens. If it does not, copy
   the address shown in the terminal into your browser.
2. The sign-in page says it is in **development mode**. That is expected:
   we use Clerk's development setup.
3. Pick your Google account. When the browser says **"Signed in, you can
   close this tab"**, go back to the terminal. It now shows your name.

Your session is saved in your system keychain (Keychain on macOS, the
Credential Manager on Windows, the Secret Service on Linux). If your Linux
machine has no keychain, the app tells you so and keeps you signed in only
until you quit. Add `--store-token-in-file` to keep the session in a file
only your user can read.

**Shared computer?** Signing out of Focus Day does not sign your browser out
of Google. Sign out of Google in the browser too.

## 3. Connect your accounts *(pending #115)*

Open the **Connections** tab. Each of the three accounts shows **Not
connected**. For each one, choose **Connect**. Your browser opens that
service's own sign-in and permission page, so Focus Day never sees your
password. Approve it, wait for **"Connected as …"**, then return to the
terminal. The row turns **Connected** within a few seconds.

1. **Trello.** Approve read access to your boards. The app then asks you to
   **choose a list**: pick the one whose cards you want planned.
2. **Google Calendar.** Google shows a warning that **"Google hasn't verified
   this app"**. Choose **Continue**. That is expected for a course project.
   Focus Day asks only to view and edit events, never to manage your
   calendars. If Google shows a checkbox for calendar events, leave it
   checked, or the connection is refused.
3. **Dropbox.** Approve access to an app folder. Focus Day can read and write
   only inside `Apps/<app name>/`, nothing else in your Dropbox.

## 4. Plan a day *(pending #109, #116)*

1. Open the **Focus day** tab (`f`). It shows **Planning as <your name>**.
2. Pick the day, adjust your working hours, and add any busy times. Focus
   Day cannot see your existing calendar events, so list your meetings.
3. Submit. The app shows the **proposed** plan on a timeline. Nothing is
   booked yet.
4. Choose **Book these blocks**. The events appear in your Google Calendar,
   titled `Focus: <card name>`, and a note `standup-<date>.md` appears in your
   Dropbox app folder.

If you wait more than 30 minutes between proposing and booking, the app asks
you to propose again.

## 5. Come back later

Quit the app (`q`) and start it again with the same command. You are still
signed in, and your connections are still there, with no new sign-in or
approval needed. This keeps working for 30 days of inactivity, and for at
most 90 days.

## 6. When something needs attention

- **"Your session ended. Sign in again."** This happens after 30 days unused,
  or after you signed out everywhere. Sign in again; your form is kept.
- **"<Service> needs reconnecting"** means you removed Focus Day's access in
  that service, or its permission expired. Choose **Reconnect** and approve
  again, then retry what you were doing.
- **"Choose a Trello list"**: pick a list in the Connections tab.

## 7. Disconnect an account *(pending #115)*

In **Connections**, choose **Disconnect** next to an account and confirm.

- **Calendar or Trello:** your saved plans and any plan waiting for your
  approval are removed. Events already in your calendar stay there.
- **Dropbox:** plans waiting for approval are cancelled. Your saved plans
  stay.

Focus Day deletes its copy of the access at once and asks the service to
revoke it. If the app shows a link instead, open it and remove **Focus Day**
there yourself (Trello: *Account → Applications*).

## 8. Sign out, or delete your account *(pending #108, #115)*

- **Sign out** (Account tab, or `focus-day --sign-out`) signs out this
  computer only.
- **Sign out everywhere** (`--sign-out-all`) signs out every computer. Use it
  if you lose a laptop: sign in on another computer and choose it.
- **Delete account** (Account tab) removes everything Focus Day stores about
  you, and disconnects all three services. Events and notes already in your
  own calendar and Dropbox stay there. If you signed in more than 15 minutes
  ago, you are asked to sign in again first.

## Getting help

If any step does not match what you see, note the step number and the
message, and tell the team. Never send anyone a code or address from your
browser's address bar.

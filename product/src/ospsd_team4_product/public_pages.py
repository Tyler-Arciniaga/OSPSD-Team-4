"""The public home page (`GET /`) and privacy policy (`GET /privacy`).

Google's OAuth branding review needs both at a verified domain. They are
static HTML with no script, style, image or font, so their
Content-Security-Policy allows none of them. The only interpolated value is
GOOGLE_SITE_VERIFICATION (config.py), HTML-escaped.

Every claim in the privacy policy was checked against the code (schema.py,
security_log.py, access_log.py, auth/account.py, connectors/, adapters/
calendar.py, ospsd_team4_agent/). Change the code and this text together.
"""

import html

from fastapi.responses import HTMLResponse

REPO_URL = "https://github.com/Tyler-Arciniaga/OSPSD-Team-4"
GETTING_STARTED_URL = f"{REPO_URL}/blob/main/product/README.md"
ISSUES_URL = f"{REPO_URL}/issues"
# The landing page with the demo and install steps (site/, GitHub Pages).
LANDING_URL = "https://tyler-arciniaga.github.io/OSPSD-Team-4/"
GOOGLE_POLICY_URL = "https://developers.google.com/terms/api-services-user-data-policy"
GOOGLE_PERMISSIONS_URL = "https://myaccount.google.com/permissions"

LIMITED_USE_STATEMENT = (
    "Focus Day's use and transfer to any other app of information received "
    "from Google APIs will adhere to the Google API Services User Data Policy, "
    "including the Limited Use requirements."
)

PUBLIC_PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _document(title: str, body: str, *, verification: str | None = None) -> str:
    meta = ""
    if verification:
        meta = (
            '<meta name="google-site-verification" '
            f'content="{html.escape(verification, quote=True)}">'
        )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"{meta}<title>{html.escape(title)}</title></head>"
        f"<body>{body}</body></html>"
    )


def home_page(verification: str | None = None) -> str:
    """The home page. `verification` is GOOGLE_SITE_VERIFICATION, if set."""
    return _document(
        "Focus Day",
        "<main><h1>Focus Day</h1>"
        "<p>Focus Day plans your day. It reads the issues on your Trello list, "
        "proposes focus blocks in the free time of your working day and, "
        "only after you approve the plan, adds each block to your Google "
        "Calendar and writes a standup document to your Dropbox. You can use "
        "it from a terminal client (a TUI) or ask its assistant to propose "
        "a plan.</p>"
        "<p>Each person signs in with Google (through Clerk) and connects "
        "their own Trello, Google Calendar and Dropbox accounts. You can "
        "disconnect any of them, or delete your account, at any time.</p>"
        "<p>Focus Day is run by Team 4 as a course project for NYU CS-3943, "
        "Open Source Production Software Development (OSPSD). It is not a "
        "commercial product.</p>"
        "<ul>"
        f'<li><a href="{LANDING_URL}">Install Focus Day and watch the '
        "demo</a></li>"
        '<li><a href="/privacy">Privacy policy</a></li>'
        f'<li><a href="{GETTING_STARTED_URL}">Getting started and '
        "documentation (GitHub)</a></li>"
        f'<li><a href="{REPO_URL}">Source code (GitHub)</a></li>'
        "</ul></main>",
        verification=verification,
    )


def _section(heading: str, *paragraphs: str, items: tuple[str, ...] = ()) -> str:
    out = f"<section><h2>{heading}</h2>"
    out += "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
    if items:
        out += "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
    return out + "</section>"


def privacy_page() -> str:
    """The privacy policy."""
    body = (
        "<main><h1>Focus Day privacy policy</h1>"
        "<p>Effective date: 2026-12-01</p>"
        + _section(
            "Who we are and how to contact us",
            "Focus Day is run by Team 4 as a project for the NYU course "
            "CS-3943, Open Source Production Software Development. The "
            "service is hosted at https://ospsd-team4-product.onrender.com. "
            "To ask a question, request a correction or raise a privacy "
            f'concern, open an issue at <a href="{ISSUES_URL}">{ISSUES_URL}</a>. '
            "Please do not put secrets or personal details in a public issue.",
        )
        + _section(
            "Information we collect",
            "When you sign in with Google through Clerk, we receive your "
            "Clerk user ID, your name and your email address. We store your "
            "Clerk user ID and a display name (your name or, if there is "
            "none, the part of your email before the @; you can change it). "
            "We use your email only while you sign in, to check that it is "
            "verified and to choose the default display name. We do not store "
            "it in our user table. Clerk keeps your account details itself.",
            "We also store:",
            items=(
                (
                    "Provider connections: for each of Trello, Google Calendar and "
                    "Dropbox that you connect, the OAuth access and refresh tokens "
                    "(encrypted; see Storage and security), the permissions "
                    "granted, the provider's account ID, an account label shown "
                    "to you (your Google account email, your Dropbox account "
                    "email or your Trello username) and your settings (such as "
                    "the Trello list you chose)."
                ),
                (
                    "Product state: the plans you approve for each day (for each "
                    "block, the issue ID and title, the start and end time and "
                    "the ID of the calendar event we created), the share of work "
                    "remaining on each issue, the progress you report, and "
                    "records of proposals waiting for your approval (valid for 30 "
                    "minutes)."
                ),
                (
                    "Sessions: when you sign in, a session with its creation, "
                    "last-use and expiry times. The access and refresh tokens "
                    "that identify it are stored only as SHA-256 hashes."
                ),
                (
                    "Assistant conversation: if you use the assistant, your last "
                    "few questions, its answers and its latest proposal, kept "
                    "with your session so that you can resume it."
                ),
                (
                    "Sign-in bookkeeping: while a sign-in or a connection is in "
                    "progress (10 minutes at most), temporary one-time values "
                    "such as a hashed state value and a PKCE verifier."
                ),
            ),
        )
        + _section(
            "Logs and rate-limit data",
            "The service writes request logs (method, path, status and the "
            "client IP address) and security event logs (an event name, your "
            "user ID, the action, the outcome, a fixed reason word, a trace ID "
            "and, for sign-in and session events, the client IP address). "
            "Query strings are removed from request logs, because they can "
            "hold authorization codes and issue titles. Logs do not contain "
            "tokens, authorization codes, your email address, your display "
            "name or text returned by a provider. Logs are kept by our "
            "hosting provider, Render.",
            "To limit abuse, the state database keeps per-minute request "
            "counters keyed by client IP address (for sign-in routes) or by "
            "user ID or session ID. Counters older than one hour are deleted "
            "periodically.",
        )
        + _section(
            "Google user data we request",
            "Focus Day asks for these Google permissions:",
            items=(
                (
                    "Sign-in through Clerk: <code>openid</code>, <code>email</code> "
                    "and <code>profile</code>, to identify you and show your name."
                ),
                (
                    "Calendar connection: "
                    "<code>https://www.googleapis.com/auth/calendar.events</code>, "
                    "plus <code>openid</code> and <code>email</code> to show which "
                    "Google account is connected. We do not ask for the broader "
                    "calendar permission."
                ),
            ),
        )
        + _section(
            "How we use your Google Calendar data",
            "Focus Day uses calendar access only for the focus blocks you "
            "approve. After you approve a plan, it creates one event per "
            'block, titled "Focus: " followed by the issue title, with the '
            "start and end time of the block. It reads back only events it "
            "created (by event ID), to avoid creating a duplicate when a "
            "request is retried and before renaming one, and it renames an "
            'event to "Done: " followed by the issue title when you report '
            "the work finished. It does not list, search or read your other "
            "events, and it does not read your busy times from Google: any "
            "busy times used for planning are entered by you in the client. "
            "Focus Day does not delete calendar events: events it created "
            "stay in your calendar until you delete them.",
        )
        + _section(
            "The assistant and AI",
            "Focus Day includes an optional assistant that uses the Google "
            "Gemini API. When you use it, we send Google Gemini your "
            "question, your last few questions and answers from the "
            "conversation, today's date and time zone, and the results of "
            "the tools it calls. Those results can include issue IDs and "
            "titles from your Trello list; the focus blocks it proposes "
            "(issue IDs, titles, start and end times) and the progress "
            "updates it previews; and the status of an issue (the scheduled "
            "block, the remaining percentage, and the display name of the "
            "person who planned it, who may be another user).",
            "The assistant does not read your Google Calendar, so your "
            "calendar's events and busy times are not sent to Gemini. It is "
            "sent the times of focus blocks that are proposed for, or were "
            "saved in, approved plans; these are the same blocks that Focus "
            "Day writes to your calendar. We send this data only to answer "
            "your request. The assistant can only preview changes: writes "
            "happen only when you approve them through the review controls. "
            "We do not use your data to train generalized AI models. Google "
            "handles what it receives under its own terms for the Gemini API.",
        )
        + _section(
            "Google API Services User Data Policy",
            f'{LIMITED_USE_STATEMENT} (<a href="{GOOGLE_POLICY_URL}">'
            f"{GOOGLE_POLICY_URL}</a>)",
            "We do not sell your data, use it for advertising or show ads, "
            "and do not use Google user data to train generalized AI models "
            "or for any purpose other than providing the features you "
            "request.",
        )
        + _section(
            "Storage and security",
            "Data is stored in a PostgreSQL database hosted on Render. Your "
            "Trello, Google Calendar and Dropbox tokens are encrypted with "
            "AES-256-GCM before they are stored, under a key that is kept "
            "apart from the database. Session tokens are stored only as "
            "SHA-256 hashes. The service is served over HTTPS. No system is "
            "perfectly secure, and this is a course project.",
        )
        + _section(
            "Retention",
            items=(
                (
                    "Sessions: an access token lasts 1 hour, a refresh token 30 "
                    "days from its last use, and a session ends 90 days after "
                    "sign-in at the latest. You can sign out of one session or "
                    "of all of them. Ended sessions are deleted by a later "
                    "sign-in once they have been over for 7 days."
                ),
                (
                    "Provider connections are kept until you disconnect them or "
                    "delete your account."
                ),
                (
                    "Approved plans, progress records and the assistant "
                    "conversation are kept until you disconnect Trello or Google "
                    "Calendar (plans), delete your account, or (for the "
                    "conversation) its session is deleted."
                ),
            ),
        )
        + _section(
            "Deleting your data",
            "You can disconnect a provider at any time from the terminal "
            "client. Disconnecting deletes our stored connection and tokens "
            "and, for Trello and Google Calendar, your saved plans, and then "
            "asks the provider to revoke the token. You can also revoke "
            f'access at Google at <a href="{GOOGLE_PERMISSIONS_URL}">'
            f"{GOOGLE_PERMISSIONS_URL}</a>.",
            "You can delete your account from the Account screen of the "
            "terminal client or with <code>DELETE /v1/me</code>; this needs "
            "a sign-in within the last 15 minutes. Deleting it disconnects "
            "every provider (deleting our copy of the connection and then "
            "asking the provider to revoke the token), deletes all of your "
            "rows, including your user record and all of your sessions, and "
            "then deletes your user in Clerk. If a provider cannot be "
            "reached to revoke a token, our copy is still deleted, and you "
            "can revoke the token from your provider account.",
            "Calendar events and standup documents already written to your "
            "own Google Calendar and Dropbox stay there; delete them "
            "yourself. Account deletion does not remove log lines held by "
            "Render. For help with deletion, open an issue at "
            f'<a href="{ISSUES_URL}">{ISSUES_URL}</a>.',
        )
        + _section(
            "Other parties that handle data",
            items=(
                "Clerk: sign-in and your account identity.",
                (
                    "Google: sign-in (through Clerk), Google Calendar and the "
                    "Gemini API."
                ),
                "Render: hosting, the database and logs.",
                ("Trello (Atlassian): your issues, through your Trello connection."),
                ("Dropbox: your standup documents, in the app folder of your Dropbox."),
            ),
        )
        + _section(
            "Children",
            "Focus Day is not directed at children under 13, and we do not "
            "knowingly collect their data.",
        )
        + _section(
            "Changes to this policy",
            "We will post changes on this page and update the effective date. "
            "Effective date: 2026-12-01.",
        )
        + "</main>"
    )
    return _document("Focus Day privacy policy", body)


def public_html(content: str) -> HTMLResponse:
    return HTMLResponse(content, headers=PUBLIC_PAGE_HEADERS)

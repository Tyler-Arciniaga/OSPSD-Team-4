"""The minimal HTML pages the browser sees (sign-in and connection pages).

Every interpolated value is escaped with `html.escape`. The only values a
page interpolates are fixed messages, the account label and the provider
name (#117 "Safe rendering"). The middleware in hardening.py adds the
Content-Security-Policy and Referrer-Policy headers.
"""

import html

from fastapi.responses import HTMLResponse

TITLE = "Focus Day"


def render(message: str, *, title: str = TITLE) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title></head>"
        f"<body><p>{html.escape(message)}</p></body></html>"
    )


def html_page(
    message: str,
    *,
    status_code: int = 400,
    title: str = TITLE,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    return HTMLResponse(
        render(message, title=title), status_code=status_code, headers=headers
    )

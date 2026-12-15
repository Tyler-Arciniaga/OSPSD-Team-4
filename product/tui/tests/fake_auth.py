"""The API's sign-in endpoints, faked, and a fake browser (#108).

`FakeAuth.install(api)` answers `/auth/token`, `/auth/refresh`,
`/auth/logout` and `/auth/logout-all` on the fake API, following the
contract in product/docs/ERRORS.md and #107:

- `/auth/token` accepts a login code once, for the `redirect_uri` it was
  issued for, and only with the verifier whose S256 is the challenge that
  `/auth/start` received;
- `/auth/refresh` rotates: the refresh token it was given stops working.

`FakeAuth.open_browser` stands in for `webbrowser.open`: it reads the
`/auth/start` URL, plays the API's part (a login code for that challenge),
and sends the browser's request to the TUI's real loopback listener.
"""

import asyncio
import base64
import hashlib
import json
from dataclasses import dataclass, field
from email.parser import BytesHeaderParser
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from tests.conftest import DISPLAY_NAME, USER_ID, FakeApi

Browser = Literal["approve", "deny", "ignore", "wrong_state_then_approve"]
UNAUTHENTICATED = {
    "error": {
        "code": "unauthenticated",
        "message": "Sign in to continue.",
        "retryable": False,
    }
}


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@dataclass
class Page:
    status: int
    text: str
    location: str | None
    referrer_policy: str | None


@dataclass
class FakeAuth:
    browser: Browser = "approve"
    display_name: str = DISPLAY_NAME
    user_id: str = USER_ID  # who signs in through this fake
    # What happened, for the tests to check.
    opened: list[str] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    refresh_requests: list[dict[str, str]] = field(default_factory=list)
    logouts: list[str | None] = field(default_factory=list)
    logout_alls: list[str | None] = field(default_factory=list)
    # Every token value handed out, so a test can look for leaks.
    issued: list[str] = field(default_factory=list)
    # code -> (challenge, redirect_uri)
    codes: dict[str, tuple[str, str]] = field(default_factory=dict)
    refresh_tokens: set[str] = field(default_factory=set)
    access_expires_in: int = 3600
    refresh_status: int | None = None  # force /auth/refresh to answer this
    browser_done: asyncio.Event = field(default_factory=asyncio.Event)
    _counter: int = 0

    def install(self, api: FakeApi) -> FakeAuth:
        api.routes["/auth/token"] = self.token
        api.routes["/auth/refresh"] = self.refresh
        api.routes["/auth/logout"] = self.logout
        api.routes["/auth/logout-all"] = self.logout_all
        return self

    def _new(self, prefix: str) -> str:
        self._counter += 1
        value = f"{prefix}{self._counter:04d}secret"
        self.issued.append(value)
        return value

    def tokens(self) -> httpx.Response:
        access, refresh = self._new("fd_at_"), self._new("fd_rt_")
        self.refresh_tokens.add(refresh)
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "access_expires_in": self.access_expires_in,
                "refresh_token": refresh,
                "refresh_expires_in": 30 * 24 * 3600,
                "user": {
                    "id": self.user_id,
                    "display_name": self.display_name,
                },
            },
        )

    # The API

    def token(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.token_requests.append(body)
        issued = self.codes.pop(body.get("code"), None)
        if issued is None:
            return httpx.Response(401, json=UNAUTHENTICATED)
        challenge, redirect_uri = issued
        if (
            s256(body.get("code_verifier", "")) != challenge
            or body.get("redirect_uri") != redirect_uri
        ):
            return httpx.Response(401, json=UNAUTHENTICATED)
        return self.tokens()

    async def refresh(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.refresh_requests.append(body)
        await asyncio.sleep(0.05)  # long enough for a second request to queue
        if self.refresh_status is not None:
            return httpx.Response(self.refresh_status, json=UNAUTHENTICATED)
        if body.get("refresh_token") not in self.refresh_tokens:
            return httpx.Response(401, json=UNAUTHENTICATED)
        self.refresh_tokens.discard(body["refresh_token"])
        return self.tokens()

    def logout(self, request: httpx.Request) -> httpx.Response:
        self.logouts.append(request.headers.get("Authorization"))
        return httpx.Response(204)

    def logout_all(self, request: httpx.Request) -> httpx.Response:
        self.logout_alls.append(request.headers.get("Authorization"))
        return httpx.Response(204)

    # The browser

    async def open_browser(self, url: str) -> bool:
        self.opened.append(url)
        if self.browser != "ignore":
            asyncio.get_running_loop().create_task(self._visit(url))
        return True

    async def _visit(self, url: str) -> None:
        query = {
            key: values[0] for key, values in parse_qs(urlsplit(url).query).items()
        }
        redirect_uri, state = query["redirect_uri"], query["state"]
        try:
            if self.browser == "deny":
                await self.get(redirect_uri, error="access_denied", state=state)
                return
            code = self._new("login_code_")
            self.codes[code] = (query["code_challenge"], redirect_uri)
            if self.browser == "wrong_state_then_approve":
                await self.get(redirect_uri, code=code, state=state[::-1])
            await self.get(redirect_uri, code=code, state=state)
        finally:
            self.browser_done.set()

    async def get(self, redirect_uri: str, **params: str) -> Page:
        """What a browser sends to the loopback listener, over a real socket.

        Raw HTTP rather than httpx, so the browser's own request (which
        carries the login code) is not in the logs the tests scan for the
        TUI's.
        """
        url = urlsplit(redirect_uri)
        assert url.hostname is not None and url.port is not None
        reader, writer = await asyncio.open_connection(url.hostname, url.port)
        writer.write(
            f"GET {url.path}?{urlencode(params)} HTTP/1.1\r\n"
            f"Host: {url.netloc}\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        async with asyncio.timeout(5):
            answer = await reader.read()
        writer.close()
        head, _, body = answer.partition(b"\r\n\r\n")
        status_line, _, fields = head.partition(b"\r\n")
        headers = BytesHeaderParser().parsebytes(fields)
        page = Page(
            int(status_line.split()[1]),
            body.decode(),
            headers.get("Location"),
            headers.get("Referrer-Policy"),
        )
        self.pages.append(page)
        return page

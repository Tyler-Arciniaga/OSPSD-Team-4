"""Sign in with the system browser: loopback redirect with PKCE (#106, #108).

1. Make a PKCE verifier, its S256 challenge and a `state`.
2. Listen on `127.0.0.1`, on a port the OS picks, for one `GET /callback`.
3. Open `<API>/auth/start?redirect_uri=http://127.0.0.1:<port>/callback&…`
   in the browser. The API sends the person through Google (via Clerk) and
   back to the listener with a one-time `code` and our `state`.
4. Check `state` (a mismatch gets an error page and the listener keeps
   waiting), exchange `code` plus the verifier at `POST /auth/token`, answer
   the browser with a redirect to the hosted result page, and close the listener.

The TUI holds no client secret and never talks to Clerk: it only knows the
API's base URL. Nothing here logs.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from focus_day_tui.client import ApiClient, RequestFailure
from focus_day_tui.credentials import Credential

LOOPBACK_HOST = "127.0.0.1"
CALLBACK_PATH = "/callback"
SIGN_IN_TIMEOUT = 300.0  # 5 minutes in the browser
# How long a browser may take to send its request once connected.
REQUEST_TIMEOUT = 10.0
MAX_REQUEST = 16 * 1024

CANCELLED = "Sign-in cancelled."
TIMED_OUT = (
    "Sign-in timed out: nothing came back from the browser. Sign in again to retry."
)
REJECTED = "Sign-in failed: the service did not accept it. Sign in again to retry."
FAILED_PAGE = "Sign-in failed. Go back to focus-day and try again."
WRONG_STATE_PAGE = (
    "This sign-in response does not match the sign-in focus-day started. "
    "Go back to focus-day and try again."
)
DONE_PAGE = "This sign-in was already handled. Go back to focus-day."


def s256(verifier: str) -> str:
    """`base64url(sha256(verifier))` without padding (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str
    state: str

    def __repr__(self) -> str:
        return "Pkce(...)"

    @classmethod
    def new(cls) -> Pkce:
        verifier = secrets.token_urlsafe(64)
        return cls(verifier, s256(verifier), secrets.token_urlsafe(32))


def start_url(api_url: str, redirect_uri: str, pkce: Pkce) -> str:
    query = urlencode(
        {
            "redirect_uri": redirect_uri,
            "state": pkce.state,
            "code_challenge": pkce.challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{api_url.rstrip('/')}/auth/start?{query}"


@dataclass(frozen=True)
class Callback:
    """What the browser brought back with the right `state`."""

    code: str | None
    error: str | None


class LoopbackListener:
    """A one-shot HTTP listener on 127.0.0.1 for `GET /callback`.

    Requests with the wrong `state`, another path or another method get an
    error page and the listener keeps waiting. The first one with the right
    `state` is handed to `callback()`; its browser is redirected to the hosted result page.
    """

    def __init__(self, state: str) -> None:
        self._state = state.encode("ascii")
        self._server: asyncio.Server | None = None
        self._callback: asyncio.Future[Callback] = (
            asyncio.get_running_loop().create_future()
        )
        self._page: asyncio.Future[tuple[int, str]] = (
            asyncio.get_running_loop().create_future()
        )
        self._answered = asyncio.Event()
        self.port = 0

    @classmethod
    async def start(cls, state: str) -> LoopbackListener:
        listener = cls(state)
        listener._server = await asyncio.start_server(
            listener._handle, host=LOOPBACK_HOST, port=0, limit=MAX_REQUEST
        )
        listener.port = listener._server.sockets[0].getsockname()[1]
        return listener

    @property
    def redirect_uri(self) -> str:
        return f"http://{LOOPBACK_HOST}:{self.port}{CALLBACK_PATH}"

    async def callback(self) -> Callback:
        return await asyncio.shield(self._callback)

    def redirect(
        self, api_url: str, result: Literal["signed_in", "cancelled", "failed"]
    ) -> None:
        if not self._page.done():
            location = httpx.URL(
                f"{api_url.rstrip('/')}/auth/done", params={"result": result}
            )
            self._page.set_result((302, str(location)))

    async def close(self) -> None:
        """Stop listening; the browser waiting for its page gets it first."""
        if self._callback.done() and not self._page.done():
            self._page.set_result((400, FAILED_PAGE))
        if self._callback.done():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._answered.wait(), REQUEST_TIMEOUT)
        if self._server is not None:
            self._server.close()
            self._server.close_clients()
            await self._server.wait_closed()
            self._server = None

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            status, page = await self._route(reader)
            body = b"" if status == 302 else _html(page).encode("utf-8")
            location = f"Location: {page}\r\n" if status == 302 else ""
            writer.write(
                (
                    f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\n"
                    f"{location}"
                    "Content-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Cache-Control: no-store\r\n"
                    "Referrer-Policy: no-referrer\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                + body
            )
            await writer.drain()
        except OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            pass
        except TimeoutError:
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _route(self, reader: asyncio.StreamReader) -> tuple[int, str]:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            head = await reader.readuntil(b"\r\n\r\n")
        try:
            method, target, _ = head.split(b"\r\n", 1)[0].decode("ascii").split(" ")
        except UnicodeDecodeError, ValueError:
            return 400, FAILED_PAGE
        url = urlsplit(target)
        if method != "GET" or url.path != CALLBACK_PATH:
            return 404, "Not found."
        query = parse_qs(url.query)
        state = (query.get("state") or [""])[0]
        if not hmac.compare_digest(state.encode("utf-8"), self._state):
            return 400, WRONG_STATE_PAGE
        if self._callback.done():
            return 409, DONE_PAGE
        codes, errors = query.get("code"), query.get("error")
        self._callback.set_result(
            Callback(
                code=codes[0] if codes else None, error=errors[0] if errors else None
            )
        )
        try:
            return await self._page
        finally:
            self._answered.set()


def _html(message: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>focus-day sign-in</title></head>"
        f"<body><p>{html.escape(message)}</p></body></html>"
    )


class SignInFailed(Exception):
    """Sign-in did not finish; the message says why, in the person's terms."""


OpenBrowser = Callable[[str], Awaitable[object]]


async def sign_in(
    client: ApiClient,
    *,
    open_browser: OpenBrowser,
    show_url: Callable[[str], None],
    timeout: float = SIGN_IN_TIMEOUT,
) -> Credential:
    """Run the browser sign-in; the session's credential, not yet stored.

    Raises SignInFailed for a cancelled, timed-out or refused sign-in.
    """
    pkce = Pkce.new()
    listener = await LoopbackListener.start(pkce.state)
    try:
        url = start_url(client.base_url, listener.redirect_uri, pkce)
        show_url(url)
        await open_browser(url)
        try:
            async with asyncio.timeout(timeout):
                callback = await listener.callback()
        except TimeoutError:
            raise SignInFailed(TIMED_OUT) from None
        if callback.error is not None or callback.code is None:
            if callback.error == "access_denied":
                listener.redirect(client.base_url, "cancelled")
                raise SignInFailed(CANCELLED)
            listener.redirect(client.base_url, "failed")
            raise SignInFailed(REJECTED)
        outcome = await client.exchange_code(
            callback.code, pkce.verifier, listener.redirect_uri
        )
        if isinstance(outcome, RequestFailure):
            listener.redirect(client.base_url, "failed")
            if outcome.kind in ("unreachable", "timeout"):
                raise SignInFailed(
                    f"Sign-in failed: cannot reach the service at {client.base_url}. "
                    "Check that it is running, then sign in again."
                )
            raise SignInFailed(REJECTED)
        listener.redirect(client.base_url, "signed_in")
        return outcome
    finally:
        await listener.close()

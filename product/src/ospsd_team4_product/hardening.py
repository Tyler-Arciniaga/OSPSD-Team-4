"""Request limits and security headers (#117), as pure ASGI middleware.

`RequestLimits` rejects, before any parsing or handler:

- a body over 64 KiB with 413 `invalid_input`: a `Content-Length` above it
  is rejected unread; a body without one (chunked) is counted as it
  arrives, and rejected as soon as it passes the limit;
- a query string over 2 KiB with 414 `invalid_input`.

A body within the limit is buffered (at most 64 KiB) and handed on whole.

`SecurityHeaders` adds, to every `/auth/*` and `/v1/*` response:
`Strict-Transport-Security` (Render terminates TLS; browsers ignore it over
plain http), `Cache-Control: no-store` and `X-Content-Type-Options:
nosniff`. HTML responses there (the sign-in and connection pages) also get
`Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'`,
and every `/auth/*` response gets `Referrer-Policy: no-referrer`, so the
code and `state` in a callback URL never leak through `Referer`.
"""

import json
from collections.abc import Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 64 * 1024
MAX_QUERY_BYTES = 2 * 1024

HSTS = "max-age=31536000"
CSP = "default-src 'none'; style-src 'unsafe-inline'"
PROTECTED_PREFIXES = ("/auth/", "/v1/")

BODY_TOO_LARGE = "Request body is too large"
QUERY_TOO_LONG = "Query string is too long"


async def _send_error(send: Send, status: int, message: str) -> None:
    body = json.dumps({"error": {"code": "invalid_input", "message": message}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return bytes(value)
    return None


class RequestLimits:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body: int = MAX_BODY_BYTES,
        max_query: int = MAX_QUERY_BYTES,
    ) -> None:
        self.app = app
        self.max_body = max_body
        self.max_query = max_query

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if len(scope.get("query_string", b"")) > self.max_query:
            await _send_error(send, 414, QUERY_TOO_LONG)
            return
        length = _header(scope, b"content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                declared = -1
            if declared < 0:
                await _send_error(send, 400, "Content-Length is not valid")
                return
            if declared > self.max_body:
                await _send_error(send, 413, BODY_TOO_LARGE)
                return

        # Read the body (at most max_body bytes) before the app sees it.
        chunks: list[bytes] = []
        total = 0
        first: Message | None = None
        while True:
            message = await receive()
            if message["type"] != "http.request":
                first = message  # the client disconnected
                break
            chunk: bytes = message.get("body", b"")
            total += len(chunk)
            if total > self.max_body:
                await _send_error(send, 413, BODY_TOO_LARGE)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        if first is None:
            first = {
                "type": "http.request",
                "body": b"".join(chunks),
                "more_body": False,
            }
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return first
            return await receive()

        await self.app(scope, replay, send)


def _with(
    headers: Iterable[tuple[bytes, bytes]], extra: dict[bytes, bytes]
) -> list[tuple[bytes, bytes]]:
    """`headers` with each of `extra` set, replacing any existing value."""
    kept = [(k, v) for k, v in headers if k.lower() not in extra]
    return kept + list(extra.items())


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path: str = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(PROTECTED_PREFIXES):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                extra = {
                    b"strict-transport-security": HSTS.encode(),
                    b"cache-control": b"no-store",
                    b"x-content-type-options": b"nosniff",
                }
                content_type = next(
                    (v for k, v in headers if k.lower() == b"content-type"), b""
                )
                if content_type.startswith(b"text/html"):
                    extra[b"content-security-policy"] = CSP.encode()
                    extra[b"referrer-policy"] = b"no-referrer"
                if path.startswith("/auth/"):
                    extra[b"referrer-policy"] = b"no-referrer"
                message = {**message, "headers": _with(headers, extra)}
            await send(message)

        await self.app(scope, receive, send_with_headers)

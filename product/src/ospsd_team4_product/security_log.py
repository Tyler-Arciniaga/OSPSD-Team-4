"""The security event log (#117, #106 "Bound abuse and make failures visible").

One structured record per security-relevant action, on the logger
`ospsd_team4_product.security`, through the same logging setup as every
other record (JSON in the message, plus the fields as a `security` record
attribute for structured handlers):

    {"event": "sign_in", "actor": "<user id>", "action": "POST /auth/token",
     "outcome": "success", "reason": null, "trace_id": "<32 hex>",
     "client_ip": "203.0.113.7"}

- `actor` is the user ID, or `anonymous` when no user is known.
- `outcome` is `success`, `denied` (a rule refused it) or `failed` (it
  could not be completed).
- `reason` is a fixed internal word, never a value from the request or a
  provider.
- `trace_id` is the request's (from a valid W3C `traceparent`, else new).
- `client_ip` is only recorded for sign-in events.

A record never holds a token, code, verifier, `state`, email, display name
or provider response text: `emit` takes only the fields above, and callers
pass fixed words (tests/test_security_log.py scans every flow's logs).
"""

import json
import logging
import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from starlette.types import ASGIApp, Receive, Scope, Send

SECURITY_LOGGER = "ospsd_team4_product.security"
logger = logging.getLogger(SECURITY_LOGGER)

ANONYMOUS = "anonymous"
Outcome = Literal["success", "denied", "failed"]


class Event(StrEnum):
    SIGN_IN = "sign_in"
    SIGN_IN_FAILED = "sign_in_failed"
    TOKEN_EXCHANGE_FAILED = "token_exchange_failed"
    SESSION_REFRESHED = "session_refreshed"
    REFRESH_REUSE_DETECTED = "refresh_reuse_detected"
    SIGN_OUT = "sign_out"
    SIGN_OUT_ALL = "sign_out_all"
    # Connections (#111).
    CONNECT_STARTED = "connect_started"
    CONNECT_COMPLETED = "connect_completed"
    CONNECT_FAILED = "connect_failed"
    DISCONNECT = "disconnect"
    RECONNECT_REQUIRED = "reconnect_required"
    # Any 404 returned for another user's object (#109).
    ACCESS_DENIED_CROSS_USER = "access_denied_cross_user"
    RATE_LIMITED = "rate_limited"
    # Account (#110).
    DISPLAY_NAME_CHANGED = "display_name_changed"
    ACCOUNT_DELETED = "account_deleted"
    ACCOUNT_DELETE_CLERK_FAILED = "account_delete_clerk_failed"
    # Agent (#148).
    AGENT_INPUT_BLOCKED = "agent_input_blocked"
    AGENT_OUTPUT_REDACTED = "agent_output_redacted"


# Events that record the client IP.
AUTH_EVENTS = frozenset(
    {
        Event.SIGN_IN,
        Event.SIGN_IN_FAILED,
        Event.TOKEN_EXCHANGE_FAILED,
        Event.SESSION_REFRESHED,
        Event.REFRESH_REUSE_DETECTED,
        Event.SIGN_OUT,
        Event.SIGN_OUT_ALL,
    }
)


@dataclass(frozen=True)
class RequestContext:
    trace_id: str
    client_ip: str | None


_context: ContextVar[RequestContext | None] = ContextVar(
    "security_request_context", default=None
)

# traceparent: version-traceid-parentid-flags (W3C Trace Context).
_TRACEPARENT = re.compile(
    r"[0-9a-f]{2}-(?P<trace>[0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}"
)
_INVALID_TRACE = "0" * 32


def trace_id_from(traceparent: str | None) -> str:
    """The trace ID of a valid `traceparent` header, else a new one."""
    if traceparent:
        match = _TRACEPARENT.fullmatch(traceparent.strip())
        if match and match["trace"] != _INVALID_TRACE:
            return match["trace"]
    return secrets.token_hex(16)


def current_trace_id() -> str | None:
    context = _context.get()
    return context.trace_id if context else None


class RequestContextMiddleware:
    """Sets each request's trace ID and client IP for `emit` (pure ASGI, so
    the context reaches handlers run in the thread pool)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        traceparent = next(
            (
                value.decode("latin-1")
                for name, value in scope.get("headers", [])
                if name == b"traceparent"
            ),
            None,
        )
        client = scope.get("client")
        token = _context.set(
            RequestContext(
                trace_id=trace_id_from(traceparent),
                client_ip=client[0] if client else None,
            )
        )
        try:
            await self.app(scope, receive, send)
        finally:
            _context.reset(token)


def emit(
    event: Event,
    *,
    actor: str | None,
    action: str,
    outcome: Outcome,
    reason: str | None = None,
    auth: bool | None = None,
) -> None:
    """Write one security record. `auth` overrides whether the client IP is
    recorded (by default, for AUTH_EVENTS only)."""
    context = _context.get()
    record: dict[str, str | None] = {
        "event": event.value,
        "actor": actor or ANONYMOUS,
        "action": action,
        "outcome": outcome,
        "reason": reason,
        "trace_id": context.trace_id if context else trace_id_from(None),
    }
    if (event in AUTH_EVENTS if auth is None else auth) and context:
        record["client_ip"] = context.client_ip
    level = logging.INFO if outcome == "success" else logging.WARNING
    logger.log(level, json.dumps(record), extra={"security": record})

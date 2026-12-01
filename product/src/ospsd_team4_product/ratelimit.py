"""Rate limits shared by every instance (#117, #106 decision 13).

Each limit is a counter per key and fixed one-minute window, kept in the
state database (`rate_limits`, schema.py), so N instances share one count.
An in-process limiter would let each instance allow the full limit.

| Scope     | Key                    | Default | Applies to                            |
| --------- | ---------------------- | ------- | ------------------------------------- |
| `auth`    | `ip:<client ip>:auth`  | 20/min  | `/auth/start`, `/auth/callback`,      |
|           |                        |         | `/auth/token`, and `/auth/refresh`    |
|           |                        |         | with an unknown token                 |
| `refresh` | `session:<id>:refresh` | 10/min  | `/auth/refresh`                       |
| `api`     | `user:<id>:api`        | 120/min | every authenticated `/v1/*` request   |
| `write`   | `user:<id>:write`      | 20/min  | focus-day, progress, connect/disconnect |

Each check is one statement (`INSERT ... ON CONFLICT ... DO UPDATE ...
RETURNING count`) and runs before any provider call or state write. Over
the limit, the request gets 429 `rate_limited` with `Retry-After` set to the
seconds left in the window.

If the counter cannot be read (a database outage), `auth`, `refresh` and
`write` fail closed (503) and `api` fails open: a read is allowed, logged as
`rate_limit_unavailable`. A write route checks `write` too, so it fails
closed.

Windows older than an hour are deleted at startup and, on 1% of checks,
opportunistically.
"""

import json
import logging
import math
import os
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from fastapi import Request

from ospsd_team4_product import security_log
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.store import StoreError

logger = logging.getLogger("ospsd_team4_product.ratelimit")

WINDOW = timedelta(minutes=1)
RETENTION = timedelta(hours=1)
CLEANUP_PROBABILITY = 0.01


class Scope(StrEnum):
    AUTH = "auth"
    REFRESH = "refresh"
    API = "api"
    WRITE = "write"


# Fail closed (503) when the counter is unavailable; `api` fails open.
FAIL_CLOSED = frozenset({Scope.AUTH, Scope.REFRESH, Scope.WRITE})

LIMIT_VARIABLES = {
    Scope.AUTH: "RATE_LIMIT_AUTH_PER_MINUTE",
    Scope.REFRESH: "RATE_LIMIT_REFRESH_PER_MINUTE",
    Scope.API: "RATE_LIMIT_API_PER_MINUTE",
    Scope.WRITE: "RATE_LIMIT_WRITE_PER_MINUTE",
}
DEFAULT_LIMITS = {Scope.AUTH: 20, Scope.REFRESH: 10, Scope.API: 120, Scope.WRITE: 20}
MAX_LIMIT = 100_000


@dataclass(frozen=True)
class RateLimits:
    """Requests allowed per key per one-minute window."""

    per_minute: Mapping[Scope, int]

    def __getitem__(self, scope: Scope) -> int:
        return self.per_minute[scope]


def load_rate_limits(environ: Mapping[str, str] = os.environ) -> RateLimits:
    """The limits, each from its variable or its default; raises ConfigError."""
    limits: dict[Scope, int] = {}
    for scope, variable in LIMIT_VARIABLES.items():
        value = environ.get(variable, "").strip()
        if not value:
            limits[scope] = DEFAULT_LIMITS[scope]
            continue
        if not value.isdigit() or not 1 <= int(value) <= MAX_LIMIT:
            raise ConfigError(
                f"{variable} must be a whole number from 1 to {MAX_LIMIT}"
            )
        limits[scope] = int(value)
    return RateLimits(per_minute=limits)


class RateCounter(Protocol):
    def hit(self, key: str, window_start: datetime) -> int:
        """Add one to the key's count in this window; return the new count."""
        ...

    def delete_before(self, cutoff: datetime) -> None:
        """Delete every window that started before `cutoff`."""
        ...


@dataclass(frozen=True)
class Decision:
    allowed: bool
    count: int
    limit: int
    # Seconds until the window ends: 1 to 60.
    retry_after: int


def window_start(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0)


class RateLimiter:
    """Counts requests per key and decides whether each is allowed."""

    def __init__(
        self,
        counter: RateCounter,
        limits: RateLimits,
        *,
        chance: Callable[[], float] = random.random,
    ) -> None:
        self.counter = counter
        self.limits = limits
        self.chance = chance

    def check(self, scope: Scope, subject: str, now: datetime) -> Decision:
        """Count one request for `<subject>:<scope>`. Raises StoreError if
        the counter is unavailable."""
        start = window_start(now)
        count = self.counter.hit(f"{subject}:{scope}", start)
        if self.chance() < CLEANUP_PROBABILITY:
            self.cleanup(now)
        limit = self.limits[scope]
        remaining = (start + WINDOW - now).total_seconds()
        return Decision(
            allowed=count <= limit,
            count=count,
            limit=limit,
            retry_after=min(60, max(1, math.ceil(remaining))),
        )

    def cleanup(self, now: datetime) -> None:
        """Delete windows older than RETENTION. A failure is only logged."""
        try:
            self.counter.delete_before(now - RETENTION)
        except StoreError as exc:
            logger.warning(
                json.dumps({"event": "rate_limit_cleanup_failed", "cause": exc.cause})
            )


class RateLimited(Exception):
    """Over the limit: 429 `rate_limited` (main.py)."""

    def __init__(self, scope: Scope, retry_after: int) -> None:
        super().__init__(scope.value)
        self.scope = scope
        self.retry_after = retry_after


class RateLimitUnavailable(Exception):
    """The counter is unavailable on a fail-closed scope: 503 (main.py)."""

    def __init__(self, scope: Scope) -> None:
        super().__init__(scope.value)
        self.scope = scope


def client_ip(request: Request) -> str:
    """The client's address, as uvicorn's proxy-header handling set it
    (DESIGN.md, "Client IP")."""
    return request.client.host if request.client else "unknown"


def enforce(
    request: Request, scope: Scope, subject: str, *, actor: str | None = None
) -> None:
    """Count this request; raise RateLimited or RateLimitUnavailable.

    `subject` is `ip:<address>`, `session:<id>` or `user:<id>`. `actor` is the
    user ID for the security log, if known.
    """
    limiter: RateLimiter = request.app.state.rate_limiter
    try:
        decision = limiter.check(scope, subject, request.app.state.clock())
    except StoreError as exc:
        fail_closed = scope in FAIL_CLOSED
        logger.warning(
            json.dumps(
                {
                    "event": "rate_limit_unavailable",
                    "scope": scope.value,
                    "outcome": "rejected" if fail_closed else "allowed",
                    "cause": exc.cause,
                }
            )
        )
        if fail_closed:
            raise RateLimitUnavailable(scope) from None
        return
    if not decision.allowed:
        security_log.emit(
            security_log.Event.RATE_LIMITED,
            actor=actor,
            action=f"{request.method} {request.url.path}",
            outcome="denied",
            reason=f"{scope.value}_limit",
            auth=scope in (Scope.AUTH, Scope.REFRESH),
        )
        raise RateLimited(scope, decision.retry_after)


def enforce_ip(request: Request) -> None:
    """The `auth` limit for this client address (a route dependency)."""
    enforce(request, Scope.AUTH, f"ip:{client_ip(request)}")

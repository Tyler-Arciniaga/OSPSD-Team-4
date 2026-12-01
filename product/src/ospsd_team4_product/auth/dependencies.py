"""The `current_user` dependency: the acting user, from a verified bearer
token only (never from a request field).

    @app.get("/v1/thing")
    def thing(user: Annotated[CurrentUser, Depends(current_user)]) -> ...

Each authenticated `/v1/*` request also counts against the user's `api`
rate limit (ratelimit.py), which fails open. `write_user` adds the `write`
limit, which fails closed, for operations that change data.

Every failure raises Unauthenticated, which the app turns into the one 401
`unauthenticated` response (`unauthenticated_response`). A database failure
raises StoreError, which becomes a 500 `internal_error`
(`store_unavailable_response`).
"""

import json
import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from ospsd_team4_product import ratelimit
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.auth.service import AuthService, Unauthenticated
from ospsd_team4_product.store import StoreError

logger = logging.getLogger("ospsd_team4_product.auth")

UNAUTHENTICATED_MESSAGE = "Sign in again."
REAUTHENTICATION_MESSAGE = "Sign in again to confirm this change, then retry."
STORE_UNAVAILABLE_MESSAGE = "The service is temporarily unavailable. Try again later."


def bearer_token(request: Request) -> str:
    """The token of `Authorization: Bearer <token>`; raises Unauthenticated."""
    header = request.headers.get("authorization")
    if header is None:
        raise Unauthenticated("missing_authorization")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthenticated("not_bearer")
    return token.strip()


def current_user(request: Request) -> CurrentUser:
    service: AuthService = request.app.state.auth
    user = service.authenticate(bearer_token(request), request.app.state.clock())
    if request.url.path.startswith("/v1/"):
        ratelimit.enforce(
            request, ratelimit.Scope.API, f"user:{user.id}", actor=str(user.id)
        )
    return user


def write_user(request: Request) -> CurrentUser:
    """`current_user`, plus the user's `write` limit (fails closed)."""
    user = current_user(request)
    ratelimit.enforce(
        request, ratelimit.Scope.WRITE, f"user:{user.id}", actor=str(user.id)
    )
    return user


def unauthenticated_response(request: Request, exc: Exception) -> JSONResponse:
    """The same 401 for every credential problem; the reason is only logged."""
    reason = exc.reason if isinstance(exc, Unauthenticated) else "unknown"
    logger.info(json.dumps({"event": "unauthenticated", "reason": reason}))
    return JSONResponse(
        status_code=401,
        content={
            "error": {"code": "unauthenticated", "message": UNAUTHENTICATED_MESSAGE}
        },
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )


def reauthentication_response(request: Request, exc: Exception) -> JSONResponse:
    """403 `reauthentication_required`: a sensitive action (#110) on a session
    signed in more than 15 minutes ago. Logged by auth/account.py."""
    return JSONResponse(
        status_code=403,
        content={
            "error": {
                "code": "reauthentication_required",
                "message": REAUTHENTICATION_MESSAGE,
            }
        },
        headers={"Cache-Control": "no-store"},
    )


def store_unavailable_response(request: Request, exc: Exception) -> JSONResponse:
    """A StoreError no operation handled itself: the sign-in endpoints and
    `current_user` (every signed-in request). A database outage, not a bug,
    so it is logged by `cause` only, without a trace (ERRORS.md)."""
    cause = exc.cause if isinstance(exc, StoreError) else None
    logger.error(
        json.dumps({"event": "store_unavailable", "cause": cause or "store_error"})
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": {"code": "internal_error", "message": STORE_UNAVAILABLE_MESSAGE}
        },
        headers={"Cache-Control": "no-store"},
    )

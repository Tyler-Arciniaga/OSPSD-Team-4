"""The `current_user` dependency: the acting user, from a verified bearer
token only (never from a request field).

    @app.get("/v1/thing")
    def thing(user: Annotated[CurrentUser, Depends(current_user)]) -> ...

Every failure raises Unauthenticated, which the app turns into the one 401
`unauthenticated` response (`unauthenticated_response`).
"""

import json
import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.auth.service import AuthService, Unauthenticated

logger = logging.getLogger("ospsd_team4_product.auth")

UNAUTHENTICATED_MESSAGE = "Sign in again."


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
    return service.authenticate(bearer_token(request), request.app.state.clock())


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

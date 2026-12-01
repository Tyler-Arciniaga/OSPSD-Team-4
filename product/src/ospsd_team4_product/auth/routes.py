"""The sign-in endpoints and `GET /v1/me` (#106 "Endpoints", #107).

`/auth/start` and `/auth/callback` are browser pages: a 302 redirect, or a
minimal HTML page for a problem (never a redirect to an unchecked address),
including a database outage (503). The rest are JSON. Every credential
problem is the one 401 `unauthenticated` response, and a database outage
the 500 `internal_error` response (dependencies.py).
"""

import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from ospsd_team4_product import ratelimit
from ospsd_team4_product.auth.dependencies import bearer_token, current_user
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.auth.service import AuthService, SignInError, Tokens
from ospsd_team4_product.pages import html_page
from ospsd_team4_product.store import StoreError

logger = logging.getLogger("ospsd_team4_product.auth")

router = APIRouter()

UNAVAILABLE_PAGE = (
    "Sign-in is temporarily unavailable. Try again from the terminal in a minute."
)

NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# Long enough for any valid value; anything longer is rejected unread.
MAX_FIELD = 512


class TokenRequest(BaseModel):
    code: str = Field(max_length=MAX_FIELD)
    code_verifier: str = Field(max_length=MAX_FIELD)
    redirect_uri: str = Field(max_length=MAX_FIELD)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(max_length=MAX_FIELD)


class UserBody(BaseModel):
    id: str
    display_name: str


class TokenResponse(BaseModel):
    access_token: str
    access_expires_in: int
    refresh_token: str
    refresh_expires_in: int
    user: UserBody


def _service(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth
    return service


PAGE_TITLE = "Focus Day sign-in"

# The `auth` limit per client address, checked before anything else
# (ratelimit.py).
IP_LIMITED = [Depends(ratelimit.enforce_ip)]


def _page(message: str, status_code: int = 400) -> HTMLResponse:
    return html_page(
        message, status_code=status_code, title=PAGE_TITLE, headers=NO_STORE
    )


def _unavailable_page(exc: StoreError) -> HTMLResponse:
    """The database could not be reached: a page, never JSON, in the browser."""
    logger.error(
        json.dumps(
            {"event": "sign_in_unavailable", "cause": exc.cause or "store_error"}
        )
    )
    return _page(UNAVAILABLE_PAGE, status_code=503)


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=302, headers=NO_STORE)


def _tokens(tokens: Tokens) -> Response:
    body = TokenResponse(
        access_token=tokens.access_token,
        access_expires_in=tokens.access_expires_in,
        refresh_token=tokens.refresh_token,
        refresh_expires_in=tokens.refresh_expires_in,
        user=UserBody(id=str(tokens.user.id), display_name=tokens.user.display_name),
    )
    return Response(
        body.model_dump_json(), media_type="application/json", headers=NO_STORE
    )


@router.get("/auth/start", response_class=HTMLResponse, dependencies=IP_LIMITED)
def auth_start(
    request: Request,
    redirect_uri: str | None = None,
    state: str | None = None,
    code_challenge: str | None = None,
    code_challenge_method: str | None = None,
) -> Response:
    """Begin a sign-in from the TUI: redirects to Clerk."""
    try:
        url = _service(request).start(
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            now=request.app.state.clock(),
        )
    except SignInError as exc:
        return _page(exc.page)
    except StoreError as exc:
        return _unavailable_page(exc)
    return _redirect(url)


@router.get("/auth/callback", response_class=HTMLResponse, dependencies=IP_LIMITED)
def auth_callback(
    request: Request,
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
) -> Response:
    """Clerk's redirect back: redirects to the TUI with a one-time code."""
    try:
        url = _service(request).callback(
            state=state, code=code, error=error, now=request.app.state.clock()
        )
    except SignInError as exc:
        return _page(exc.page)
    except StoreError as exc:
        return _unavailable_page(exc)
    return _redirect(url)


@router.post("/auth/token", response_model=TokenResponse, dependencies=IP_LIMITED)
def auth_token(body: TokenRequest, request: Request) -> Response:
    """Exchange the one-time login code (with the TUI's PKCE verifier)."""
    return _tokens(
        _service(request).exchange(
            code=body.code,
            code_verifier=body.code_verifier,
            redirect_uri=body.redirect_uri,
            now=request.app.state.clock(),
        )
    )


@router.post("/auth/refresh", response_model=TokenResponse)
def auth_refresh(body: RefreshRequest, request: Request) -> Response:
    """Rotate the session's tokens.

    Limited per session (an unknown token counts against the client
    address), before anything is written.
    """
    session_id = _service(request).refresh_session(body.refresh_token)
    if session_id is None:
        ratelimit.enforce_ip(request)
    else:
        ratelimit.enforce(request, ratelimit.Scope.REFRESH, f"session:{session_id}")
    return _tokens(
        _service(request).refresh(
            refresh_token=body.refresh_token, now=request.app.state.clock()
        )
    )


@router.post("/auth/logout", status_code=204)
def auth_logout(request: Request) -> Response:
    """Revoke this session. Idempotent."""
    _service(request).logout(
        bearer_token(request), request.app.state.clock(), everywhere=False
    )
    return Response(status_code=204)


@router.post("/auth/logout-all", status_code=204)
def auth_logout_all(request: Request) -> Response:
    """Revoke every session of this user. Needs a valid session."""
    _service(request).logout(
        bearer_token(request), request.app.state.clock(), everywhere=True
    )
    return Response(status_code=204)


@router.get("/v1/me", response_model=UserBody)
def me(user: Annotated[CurrentUser, Depends(current_user)]) -> UserBody:
    """The signed-in user. #110 extends this."""
    return UserBody(id=str(user.id), display_name=user.display_name)

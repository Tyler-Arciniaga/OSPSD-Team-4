"""The sign-in endpoints (#106 "Endpoints", #107) and the account
endpoints, `GET`, `PATCH` and `DELETE /v1/me` (#110, auth/account.py).

`/auth/start` and `/auth/callback` are browser pages: a 302 redirect, or a
minimal HTML page for a problem (never a redirect to an unchecked address),
including a database outage (503). `/auth/done` displays the final browser message.
The rest are JSON. Every credential
problem is the one 401 `unauthenticated` response, and a database outage
the 500 `internal_error` response (dependencies.py).
"""

import json
import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, Strict, field_validator

from ospsd_team4_product import ratelimit
from ospsd_team4_product.auth.account import AccountService, display_name_problem
from ospsd_team4_product.auth.dependencies import bearer_token, current_user
from ospsd_team4_product.auth.models import Account, CurrentUser
from ospsd_team4_product.auth.service import AuthService, SignInError, Tokens
from ospsd_team4_product.connections.routes import ConnectionBody, connection_bodies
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


@router.get("/auth/done", response_class=HTMLResponse)
def auth_done(result: str = "") -> HTMLResponse:
    """A reloadable browser message after the TUI has finished signing in."""
    messages = {
        "signed_in": "Signed in, you can close this tab and go back to focus-day.",
        "cancelled": "Sign-in cancelled. You can close this tab.",
        "failed": "Sign-in failed. Go back to focus-day and try again.",
    }
    return _page(
        messages.get(result, "Go back to focus-day to check your sign-in."), 200
    )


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


# Account (#110). Every route acts on the caller's own account only: none
# takes a user ID (tests/auth/test_account.py checks the whole app).


class AccountBody(BaseModel):
    id: str
    display_name: str
    created_at: datetime
    # The same entries as `GET /v1/connections` (#111).
    connections: list[ConnectionBody]


class RenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(max_length=MAX_FIELD)

    @field_validator("display_name")
    @classmethod
    def _valid(cls, value: str) -> str:
        problem = display_name_problem(value)
        if problem is not None:
            raise ValueError(problem)
        return value.strip()


class DeleteAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Exactly `true`: a guard against deleting by accident.
    confirm: Annotated[bool, Strict()]

    @field_validator("confirm")
    @classmethod
    def _confirmed(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("must be true to delete the account")
        return value


def _account(request: Request) -> AccountService:
    service: AccountService = request.app.state.account
    return service


def _account_body(request: Request, account: Account) -> Response:
    body = AccountBody(
        id=str(account.id),
        display_name=account.display_name,
        created_at=account.created_at,
        connections=connection_bodies(request.app.state.connect_flow, account.id),
    )
    return Response(
        body.model_dump_json(), media_type="application/json", headers=NO_STORE
    )


@router.get("/v1/me", response_model=AccountBody)
def me(
    request: Request, user: Annotated[CurrentUser, Depends(current_user)]
) -> Response:
    """The signed-in user's account."""
    return _account_body(request, _account(request).get(user))


@router.patch("/v1/me", response_model=AccountBody)
def rename(
    body: RenameRequest,
    request: Request,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> Response:
    """Change the display name. Needs a sign-in in the last 15 minutes."""
    account = _account(request).rename(
        user, body.display_name, request.app.state.clock()
    )
    return _account_body(request, account)


@router.delete("/v1/me", status_code=204)
def delete_account(
    body: DeleteAccountRequest,
    request: Request,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> Response:
    """Delete the account and everything stored for it. Needs `{"confirm":
    true}` and a sign-in in the last 15 minutes."""
    _account(request).delete(user, request.app.state.clock())
    return Response(status_code=204, headers=NO_STORE)

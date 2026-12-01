"""The connection endpoints (#111, step 4). Flows are in flow.py.

- `POST /v1/connections/{provider}`: start a connect, signed in (counts
  against the `write` rate limit, #117).
- `GET /v1/connections/{provider}/callback`: the provider's redirect back, a
  browser page (an HTML message, never a redirect). It takes no session:
  the `state` decides whose connection it is.
- `GET /v1/connections`: every provider's status. Never tokens.
- `DELETE /v1/connections/{provider}`: disconnect, signed in. Idempotent.
  Also a `write`.

No route takes a connection ID or user ID: a user can only ever name their
own connections (tests/connections asserts it).
"""

import html
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from ospsd_team4_product.auth.dependencies import current_user, write_user
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.connections.connector import PROVIDERS, Provider
from ospsd_team4_product.connections.flow import ConnectFailed, ConnectFlow
from ospsd_team4_product.connections.service import (
    ConnectionService,
    ConnectionStatus,
)

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class StartedBody(BaseModel):
    authorize_url: str
    expires_at: datetime


class ConnectionBody(BaseModel):
    provider: Provider
    status: ConnectionStatus
    account_label: str | None
    scopes: list[str]
    connected_at: datetime | None
    settings: dict[str, object]


class ConnectionsBody(BaseModel):
    connections: list[ConnectionBody]


class DisconnectedBody(BaseModel):
    revoked_at_provider: bool
    revoke_url: str | None = None


def _flow(request: Request) -> ConnectFlow:
    flow: ConnectFlow = request.app.state.connect_flow
    return flow


def _not_found() -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"error": {"code": "not_found", "message": "Resource not found"}},
    )


def _provider(name: str) -> Provider | None:
    return next((provider for provider in PROVIDERS if provider == name), None)


def _page(message: str, status_code: int) -> HTMLResponse:
    body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Focus Day connections</title></head>"
        f"<body><p>{html.escape(message)}</p></body></html>"
    )
    return HTMLResponse(body, status_code=status_code, headers=NO_STORE)


def connection_body(
    service: ConnectionService, user_id: uuid.UUID, provider: Provider
) -> ConnectionBody:
    """One provider's status, account label, scopes and settings."""
    record = service.record(user_id, provider)
    return ConnectionBody(
        provider=provider,
        status=service.status(user_id)[provider],
        account_label=record.account_label if record else None,
        scopes=sorted(record.scopes) if record else [],
        connected_at=record.created_at if record else None,
        settings=dict(record.settings) if record else {},
    )


def connection_bodies(flow: ConnectFlow, user_id: uuid.UUID) -> list[ConnectionBody]:
    """Every provider's entry, as `GET /v1/connections` and `GET /v1/me` show."""
    return [connection_body(flow.service, user_id, p) for p in PROVIDERS]


@router.get("/v1/connections", response_model=ConnectionsBody)
def list_connections(
    request: Request, user: Annotated[CurrentUser, Depends(current_user)]
) -> ConnectionsBody:
    """Each provider's status, account label, scopes and settings."""
    return ConnectionsBody(connections=connection_bodies(_flow(request), user.id))


@router.post("/v1/connections/{provider}", response_model=StartedBody)
def start_connect(
    provider: str,
    request: Request,
    user: Annotated[CurrentUser, Depends(write_user)],
) -> Response:
    """Begin connecting `provider`: returns the consent URL to open."""
    known = _provider(provider)
    if known is None:
        return _not_found()
    started = _flow(request).start(user.id, user.session_id, known)
    body = StartedBody(
        authorize_url=started.authorize_url, expires_at=started.expires_at
    )
    return Response(
        body.model_dump_json(), media_type="application/json", headers=NO_STORE
    )


@router.get("/v1/connections/{provider}/callback", response_class=HTMLResponse)
def connect_callback(
    provider: str,
    request: Request,
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
) -> Response:
    """The provider's redirect back after consent."""
    known = _provider(provider)
    if known is None:
        return _not_found()
    try:
        label = _flow(request).callback(known, state=state, code=code, error=error)
    except ConnectFailed as exc:
        return _page(exc.page, exc.status)
    return _page(f"Connected as {label}. You can return to the terminal.", 200)


@router.delete(
    "/v1/connections/{provider}",
    response_model=DisconnectedBody,
    responses={204: {"description": "There was no connection"}},
)
def disconnect(
    provider: str,
    request: Request,
    user: Annotated[CurrentUser, Depends(write_user)],
) -> Response:
    """Stop using `provider`: delete the connection, then revoke it."""
    known = _provider(provider)
    if known is None:
        return _not_found()
    result = _flow(request).disconnect(user.id, known)
    if result is None:
        return Response(status_code=204)
    body = DisconnectedBody(
        revoked_at_provider=result.revoked_at_provider, revoke_url=result.revoke_url
    )
    return Response(
        body.model_dump_json(exclude_none=True), media_type="application/json"
    )

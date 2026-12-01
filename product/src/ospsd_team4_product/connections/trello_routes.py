"""Choosing the Trello list to plan from (#112, step 7).

- `GET /v1/connections/trello/lists`: the caller's own open boards and their
  open lists, read with the caller's own (refreshed) token.
- `PUT /v1/connections/trello/settings {"list_id"}`: save the chosen list.
  Only a list in the caller's own `/lists` result is accepted: any other ID
  (another user's, or one that does not exist) is 404 and changes nothing.

Both need a session and a Trello connection (409 `reconnect_required`
otherwise). A Trello 401 marks the connection and is also 409; a 429 or 5xx
is a retryable 502 `provider_error`. The routes reach the connector through
`TrelloLists`, so this package never imports `connectors/`.
"""

import json
import logging
from typing import Annotated, Protocol, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from issue_tracker_contract.errors import STATUS_FOR_CODE, ServiceError
from pydantic import BaseModel, ConfigDict, Field

from ospsd_team4_product.auth.dependencies import current_user
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.connections.connector import (
    RECONNECT_MESSAGE,
    Board,
    ConnectorSet,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    TokenSet,
)
from ospsd_team4_product.connections.routes import ConnectionBody, connection_body
from ospsd_team4_product.connections.service import ConnectionService

logger = logging.getLogger("ospsd_team4_product.connections")

router = APIRouter()

UNAVAILABLE_MESSAGE = "Trello is unavailable. Try again later."
LIST_NOT_FOUND = "That list is not one of your Trello lists"


class TrelloLists(Protocol):
    def boards(self, tokens: TokenSet) -> list[Board]: ...


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    list_id: Annotated[str, Field(min_length=1, max_length=64)]


def _error(
    status: int,
    code: str,
    message: str,
    *,
    details: dict[str, str] | None = None,
    retryable: bool | None = None,
) -> JSONResponse:
    error: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    if retryable is not None:
        error["retryable"] = retryable
    return JSONResponse(
        status_code=status,
        content={"error": error},
        headers={"Cache-Control": "no-store"},
    )


def _reconnect(exc: ReconnectRequired) -> JSONResponse:
    return _error(
        409,
        "reconnect_required",
        RECONNECT_MESSAGE.format(provider=exc.provider),
        details=exc.details,
    )


def _unavailable() -> JSONResponse:
    return _error(502, "provider_error", UNAVAILABLE_MESSAGE, retryable=True)


def _boards(
    request: Request, user: CurrentUser
) -> tuple[ConnectionService, list[Board]] | JSONResponse:
    """The caller's boards, or the failure response."""
    service: ConnectionService = request.app.state.connections
    connectors: ConnectorSet = request.app.state.connectors
    trello = cast(TrelloLists, connectors.trello)
    try:
        # The id before the token, like the connector hooks: if the user
        # reconnects while Trello is called, the old grant's 401 must not
        # mark the new connection.
        before = service.record(user.id, "trello")
        tokens = service.tokens(user.id, "trello")
        try:
            return service, trello.boards(tokens)
        except ReconnectRequired:
            # Trello rejected the token: mark the connection, so the next
            # request fails fast. A failure to mark it never replaces the 409.
            if before is not None:
                try:
                    service.mark_reconnect_required(
                        user.id, "trello", connection_id=before.id
                    )
                except Exception as hook_error:  # noqa: BLE001
                    logger.error(
                        json.dumps(
                            {
                                "event": "mark_reconnect_required_failed",
                                "provider": "trello",
                                "cause": getattr(hook_error, "cause", None)
                                or type(hook_error).__name__,
                            }
                        )
                    )
            raise
    except ReconnectRequired as exc:
        return _reconnect(exc)
    except ProviderTemporarilyUnavailable:
        return _unavailable()
    except ServiceError as exc:
        # Trello's 403: our own message, never Trello's.
        return _error(STATUS_FOR_CODE[exc.code], exc.code.value, exc.message)


@router.get("/v1/connections/trello/lists", response_model=list[Board])
def trello_lists(
    request: Request, user: Annotated[CurrentUser, Depends(current_user)]
) -> JSONResponse | list[Board]:
    """The caller's open boards and their open lists."""
    found = _boards(request, user)
    if isinstance(found, JSONResponse):
        return found
    return found[1]


@router.put("/v1/connections/trello/settings", response_model=ConnectionBody)
def trello_settings(
    body: SettingsBody,
    request: Request,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> JSONResponse | ConnectionBody:
    """Choose the list to plan from."""
    found = _boards(request, user)
    if isinstance(found, JSONResponse):
        return found
    service, boards = found
    if not any(
        item.list_id == body.list_id for board in boards for item in board.lists
    ):
        return _error(404, "not_found", LIST_NOT_FOUND)
    record = service.record(user.id, "trello")
    updated = (
        None
        if record is None
        else service.update_settings(
            user.id, "trello", record.id, {**record.settings, "list_id": body.list_id}
        )
    )
    if updated is None:  # disconnected while the lists were read
        return _reconnect(ReconnectRequired("trello", "not_connected"))
    return connection_body(service, user.id, "trello")

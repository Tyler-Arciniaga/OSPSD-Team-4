"""The API's connection and account endpoints, faked (#115).

`FakeConnections.install(api)` answers `/v1/connections*` and `/v1/me` on the
fake API with a mutable state, following the shapes in product/docs
(DESIGN.md, ERRORS.md) and issues #110 to #112:

- `GET /v1/connections` lists the three providers; after a `POST
  /v1/connections/{provider}` it reports that provider `connected` once
  `polls_until_connected` lists have been asked for;
- `DELETE /v1/connections/{provider}` disconnects it and answers
  `disconnect_body`;
- `PUT /v1/connections/trello/settings` stores the chosen list;
- `GET`, `PATCH` and `DELETE /v1/me`.

Every request is recorded in `FakeApi.requests`; `calls` filters them.
"""

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from tests.conftest import DISPLAY_NAME, USER_ID, FakeApi, Handler

# A distinctive `state`, so a test can look for it in the logs.
STATE = "st4te-s3cret-0f-the-authorize-url"
AUTHORIZE_URL = f"https://provider.example/authorize?client_id=x&state={STATE}"
REVOKE_URL = "https://trello.example/settings/applications"

BOARDS: list[dict[str, Any]] = [
    {
        "board_id": "b1",
        "board_name": "Team board",
        "lists": [
            {"list_id": "l1", "list_name": "To do"},
            {"list_id": "l2", "list_name": "Doing"},
        ],
    },
    {
        "board_id": "b2",
        "board_name": "Side project",
        "lists": [{"list_id": "l3", "list_name": "Backlog"}],
    },
]

PROVIDERS = ("trello", "google_calendar", "dropbox")
LABELS = {
    "trello": "@tyler",
    "google_calendar": "tyler@example.com",
    "dropbox": "tyler@dropbox.example",
}


def connection_body(
    provider: str,
    status: str = "not_connected",
    list_id: str | None = None,
) -> dict[str, Any]:
    connected = status != "not_connected"
    return {
        "provider": provider,
        "status": status,
        "account_label": LABELS[provider] if connected else None,
        "scopes": [],
        "connected_at": "2026-11-20T10:00:00Z" if connected else None,
        "settings": {"list_id": list_id} if list_id else {},
    }


def error_body(code: str, message: str, details: object = None) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "step": None,
            "retryable": False,
            "may_have_applied": False,
        }
    }


@dataclass
class FakeConnections:
    states: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {p: connection_body(p) for p in PROVIDERS}
    )
    boards: list[dict[str, Any]] = field(default_factory=lambda: list(BOARDS))
    authorize_url: str = AUTHORIZE_URL
    # How many `GET /v1/connections` after the POST before it shows connected.
    polls_until_connected: int = 1
    disconnect_body: httpx.Response = field(
        default_factory=lambda: httpx.Response(
            200, json={"revoked_at_provider": True, "revoke_url": None}
        )
    )
    display_name: str = DISPLAY_NAME
    # What `PATCH /v1/me` answers, one per call, before the default success.
    rename_answers: list[httpx.Response] = field(default_factory=list)
    _connecting: str | None = None
    _polls: int = 0

    def install(self, api: FakeApi) -> FakeConnections:
        handlers: dict[str, Handler] = {
            "/v1/connections": self.list_connections,
            "/v1/connections/trello/lists": self.lists,
            "/v1/connections/trello/settings": self.settings,
            "/v1/me": self.me,
        }
        for provider in PROVIDERS:
            handlers[f"/v1/connections/{provider}"] = self.provider
        api.routes.update(handlers)
        return self

    def connected(self, provider: str, list_id: str | None = None) -> None:
        self.states[provider] = connection_body(provider, "connected", list_id)

    def needs_reconnecting(self, provider: str) -> None:
        self.states[provider] = connection_body(provider, "reconnect_required")

    # The API

    def list_connections(self, request: httpx.Request) -> httpx.Response:
        if self._connecting is not None:
            self._polls += 1
            if self._polls >= self.polls_until_connected:
                self.connected(self._connecting)
                self._connecting = None
        return httpx.Response(200, json={"connections": list(self.states.values())})

    def provider(self, request: httpx.Request) -> httpx.Response:
        provider = request.url.path.rsplit("/", 1)[1]
        if request.method == "POST":
            self._connecting, self._polls = provider, 0
            return httpx.Response(
                200,
                json={
                    "authorize_url": self.authorize_url,
                    "expires_at": "2026-11-20T10:10:00Z",
                },
            )
        self.states[provider] = connection_body(provider)
        return self.disconnect_body

    def lists(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=self.boards)

    def settings(self, request: httpx.Request) -> httpx.Response:
        list_id = json.loads(request.content)["list_id"]
        self.states["trello"] = connection_body("trello", "connected", list_id)
        return httpx.Response(200, json=self.states["trello"])

    def me(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            if self.rename_answers:
                return self.rename_answers.pop(0)
            self.display_name = json.loads(request.content)["display_name"]
        elif request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "id": USER_ID,
                "display_name": self.display_name,
                "created_at": "2026-11-01T09:00:00Z",
                "connections": list(self.states.values()),
            },
        )


def calls(api: FakeApi, method: str, path: str) -> list[httpx.Request]:
    """The requests the API got with this method and path."""
    return [
        request
        for request in api.requests
        if request.method == method and request.url.path == path
    ]

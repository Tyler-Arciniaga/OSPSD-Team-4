"""Account management (#110): `GET`, `PATCH` and `DELETE /v1/me`.

Every test taking `auth` runs on the in-memory store and on Postgres, with
the fake Clerk and a frozen clock (conftest.py), and ends with the log scan
for secrets. Two users, A and B, both signed in.

Provider connections come from `FakeConnections`, standing in for #111's
connection framework through the `AccountConnections` seam
(auth/account.py), until #111's connect flow is wired in. #111's tables
(`provider_connections`, `connect_requests`, `approved_plans.user_id`) are
in `USER_DATA_TABLES`. The other state tables (remaining work, progress
log) are not keyed by user until #109, and `pending_approvals` arrives with
#116: they join `USER_DATA_TABLES` then, and
`test_the_table_list_covers_every_table_that_references_users` fails until
they do.
"""

import json
import logging
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest

from ospsd_team4_product.auth.routes import DeleteAccountRequest, RenameRequest
from ospsd_team4_product.main import app
from ospsd_team4_product.schema import USER_DATA_TABLES
from tests.auth.conftest import Auth

PROVIDERS = ("trello", "google_calendar", "dropbox")


@dataclass
class FakeConnections:
    """Each user's connections, with a token each. `disconnect` deletes the
    connection, then records a revoke (or fails as `failures` says)."""

    tokens: dict[tuple[uuid.UUID, str], str] = field(default_factory=dict)
    revoked: list[tuple[uuid.UUID, str, str]] = field(default_factory=list)
    # provider -> "raise" (the revoke call fails) or "refuse" (not confirmed)
    failures: dict[str, str] = field(default_factory=dict)
    # Whether the row was already gone when each revoke happened.
    row_gone_at_revoke: list[bool] = field(default_factory=list)

    def connect(self, user_id: uuid.UUID, auth: Auth) -> None:
        for provider in PROVIDERS:
            token = f"fake-{provider}-token-{secrets.token_urlsafe(16)}"
            self.tokens[user_id, provider] = token
            auth.secrets.add(token)

    def of(self, user_id: uuid.UUID) -> dict[str, str]:
        return {p: t for (u, p), t in self.tokens.items() if u == user_id}

    def providers(self, user_id: uuid.UUID) -> Sequence[str]:
        return list(self.of(user_id))

    def disconnect(self, user_id: uuid.UUID, provider: str) -> bool:
        token = self.tokens.pop((user_id, provider))
        self.row_gone_at_revoke.append((user_id, provider) not in self.tokens)
        failure = self.failures.get(provider)
        if failure == "raise":
            raise RuntimeError(f"revoke failed for {token}")
        self.revoked.append((user_id, provider, token))
        return failure != "refuse"


@dataclass
class Person:
    id: uuid.UUID
    sub: str
    tokens: list[str]  # access tokens, one per session

    @property
    def token(self) -> str:
        return self.tokens[0]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def sign_in(auth: Auth, sub: str, sessions: int = 2) -> Person:
    bodies = [
        auth.sign_in(sub=sub, email=f"{sub}@example.com") for _ in range(sessions)
    ]
    return Person(
        id=uuid.UUID(bodies[0]["user"]["id"]),
        sub=sub,
        tokens=[body["access_token"] for body in bodies],
    )


def rename(auth: Auth, token: str, body: Any) -> Any:
    return auth.client.patch("/v1/me", headers=_bearer(token), json=body)


def delete(auth: Auth, token: str, body: Any = None) -> Any:
    kwargs: dict[str, Any] = {} if body is None else {"json": body}
    return auth.client.request("DELETE", "/v1/me", headers=_bearer(token), **kwargs)


def name_of(auth: Auth, person: Person) -> str:
    response = auth.me(person.token)
    assert response.status_code == 200, response.text
    name: str = response.json()["display_name"]
    return name


@pytest.fixture
def connections(auth: Auth) -> FakeConnections:
    fake = FakeConnections()
    auth.client.app.state.account.connections = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def a(auth: Auth) -> Person:
    return sign_in(auth, "user_a")


@pytest.fixture
def b(auth: Auth) -> Person:
    return sign_in(auth, "user_b")


# GET /v1/me


def test_me_returns_the_account(auth: Auth, a: Person) -> None:
    response = auth.me(a.token)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "display_name", "created_at", "connections"}
    assert body["id"] == str(a.id)
    assert body["display_name"] == "Test User"
    assert (
        body["connections"]
        == auth.client.get("/v1/connections", headers=_bearer(a.token)).json()[
            "connections"
        ]
    )
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
def test_every_account_route_needs_a_session(auth: Auth, method: str) -> None:
    response = auth.client.request(method, "/v1/me", json={"confirm": True})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


# Display name


def test_rename_trims_and_others_see_it_at_once(
    auth: Auth, a: Person, b: Person
) -> None:
    response = rename(auth, a.token, {"display_name": "  Tyler A.  "})

    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Tyler A."
    assert [row["display_name"] for row in auth.rows("users") if row["id"] == a.id] == [
        "Tyler A."
    ]
    # Joined from `users` at read time: A's other session sees it at once,
    # and so does a refresh. B is unchanged.
    assert auth.me(a.tokens[1]).json()["display_name"] == "Tyler A."
    assert name_of(auth, b) == "Test User"


@pytest.mark.parametrize(
    "name",
    ["", "   ", "x" * 41, "Tyler\nA.", "Tyler\x00A.", "Tyler A.\n", "\u200bTyler"],
    ids=[
        "empty",
        "whitespace",
        "41-chars",
        "newline",
        "nul",
        "trailing-newline",
        "zero-width",
    ],
)
def test_invalid_names_are_rejected_and_nothing_changes(
    auth: Auth, a: Person, name: str
) -> None:
    response = rename(auth, a.token, {"display_name": name})

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert [detail["field"] for detail in error["details"]] == ["display_name"]
    assert name_of(auth, a) == "Test User"


def test_a_40_character_name_is_accepted(auth: Auth, a: Person) -> None:
    response = rename(auth, a.token, {"display_name": " " + "x" * 40 + " "})

    assert response.status_code == 200, response.text
    assert name_of(auth, a) == "x" * 40


@pytest.mark.parametrize("body", [{}, {"display_name": 5}, {"display_name": None}])
def test_a_malformed_rename_body_is_rejected(
    auth: Auth, a: Person, body: dict[str, Any]
) -> None:
    assert rename(auth, a.token, body).status_code == 422
    assert name_of(auth, a) == "Test User"


def test_rename_needs_recent_authentication(auth: Auth, a: Person) -> None:
    auth.clock.advance(minutes=15)
    assert rename(auth, a.token, {"display_name": "Fresh"}).status_code == 200

    auth.clock.advance(minutes=1)  # 16 minutes after signing in
    response = rename(auth, a.token, {"display_name": "Stale"})

    assert response.status_code == 403
    assert response.json() == {
        "error": {
            "code": "reauthentication_required",
            "message": "Sign in again to confirm this change, then retry.",
        }
    }
    assert name_of(auth, a) == "Fresh"


def test_refreshing_does_not_count_as_recent_authentication(auth: Auth) -> None:
    body = auth.sign_in(sub="user_a", email="user_a@example.com")
    auth.clock.advance(minutes=16)
    refreshed = auth.refresh(body["refresh_token"]).json()

    response = rename(auth, refreshed["access_token"], {"display_name": "New"})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "reauthentication_required"


def test_b_cannot_rename_a(auth: Auth, a: Person, b: Person) -> None:
    # A user ID in the body is an unknown field: rejected, nothing changes.
    response = rename(auth, b.token, {"display_name": "Mallory", "user_id": str(a.id)})

    assert response.status_code == 422
    assert name_of(auth, a) == "Test User"
    assert name_of(auth, b) == "Test User"


def test_no_route_takes_a_user_id() -> None:
    """The account routes act only on the caller: none has a path or query
    parameter, and their bodies hold no user field. No route anywhere in
    the app takes a user ID. (Read from the OpenAPI schema, which lists
    every route of every included router with its parameters.)"""
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    assert set(paths["/v1/me"]) == {"get", "patch", "delete"}
    assert paths, "no routes found"
    for path, operations in paths.items():
        assert "user" not in path.lower(), path
        for method, operation in operations.items():
            names = {p["name"].lower() for p in operation.get("parameters", [])}
            assert not {n for n in names if "user" in n or n in ("id", "sub")}, (
                method,
                path,
            )
            if path == "/v1/me":
                assert names == set(), method
    assert set(RenameRequest.model_fields) == {"display_name"}
    assert set(DeleteAccountRequest.model_fields) == {"confirm"}
    assert RenameRequest.model_config.get("extra") == "forbid"
    assert DeleteAccountRequest.model_config.get("extra") == "forbid"


# Account deletion


# In memory, connections and plans are kept by other fakes, not the auth
# store, so only Postgres holds every table of USER_DATA_TABLES.
IN_MEMORY_AUTH_TABLES = ("login_codes", "sessions")


def _snapshot(auth: Auth) -> dict[str, list[dict[str, Any]]]:
    tables = [
        table
        for table in USER_DATA_TABLES
        if auth.db_url is not None or table in IN_MEMORY_AUTH_TABLES
    ]
    return {table: auth.rows(table) for table in ("users", *tables)}


def _without_last_used(
    snapshot: dict[str, list[dict[str, Any]]],
) -> dict[str, list[str]]:
    """Every row, in a fixed order (Postgres reorders updated rows)."""
    return {
        table: sorted(
            _key({k: v for k, v in row.items() if k != "last_used_at"}) for row in rows
        )
        for table, rows in snapshot.items()
    }


def _owner(table: str, row: dict[str, Any]) -> uuid.UUID:
    owner = row["id"] if table == "users" else row["user_id"]
    assert isinstance(owner, uuid.UUID)
    return owner


def _key(row: dict[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, default=str)


def _rows_of(
    snapshot: dict[str, list[dict[str, Any]]], user: uuid.UUID
) -> dict[str, list[str]]:
    return {
        table: sorted(_key(r) for r in rows if _owner(table, r) == user)
        for table, rows in snapshot.items()
    }


def test_deleting_an_account_removes_everything_of_its_user_only(
    auth: Auth, a: Person, b: Person, connections: FakeConnections
) -> None:
    connections.connect(a.id, auth)
    connections.connect(b.id, auth)
    a_tokens, b_tokens = connections.of(a.id), connections.of(b.id)
    before = _snapshot(auth)
    # Control: A and B each have a user row, two sessions, two login codes
    # and three connections.
    for person in (a, b):
        rows = _rows_of(before, person.id)
        assert {t: len(r) for t, r in rows.items() if r} == {
            "users": 1,
            "sessions": 2,
            "login_codes": 2,
        }
    assert len(a_tokens) == len(b_tokens) == 3

    response = delete(auth, a.token, {"confirm": True})

    assert response.status_code == 204, response.text
    after = _snapshot(auth)
    # Table by table: nothing of A's is left, and B's rows are unchanged.
    for table in after:
        assert _rows_of(after, a.id)[table] == [], table
        assert _rows_of(after, b.id)[table] == _rows_of(before, b.id)[table], table
    # Both of A's sessions are dead; B's still work.
    for token in a.tokens:
        assert auth.me(token).status_code == 401
    for token in b.tokens:
        assert auth.me(token).status_code == 200
    # Each of A's connections was deleted, then revoked; B's are untouched.
    assert sorted(connections.revoked) == sorted(
        (a.id, provider, token) for provider, token in a_tokens.items()
    )
    assert connections.row_gone_at_revoke == [True] * 3
    assert connections.of(a.id) == {}
    assert connections.of(b.id) == b_tokens
    # And the Clerk user is gone.
    assert auth.clerk.deleted_users == [a.sub]


def test_the_table_list_covers_every_table_that_references_users(
    postgres_url: str,
) -> None:
    """Every table with a foreign key to `users` must be in USER_DATA_TABLES,
    so a table added later cannot be left out of account deletion."""
    with psycopg.connect(postgres_url) as conn:
        rows = conn.execute(
            "SELECT DISTINCT conrelid::regclass::text FROM pg_constraint"
            " WHERE contype = 'f' AND confrelid = 'users'::regclass"
        ).fetchall()
    assert {row[0] for row in rows} == set(USER_DATA_TABLES)


@pytest.mark.parametrize(
    "body",
    [None, {}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}],
    ids=["no-body", "empty", "false", "string", "one"],
)
def test_deleting_needs_confirm_true(
    auth: Auth, a: Person, connections: FakeConnections, body: Any
) -> None:
    connections.connect(a.id, auth)
    before = _snapshot(auth)

    response = delete(auth, a.token, body)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid_input"
    assert _without_last_used(_snapshot(auth)) == _without_last_used(before)
    assert connections.revoked == [] and len(connections.of(a.id)) == 3
    assert auth.clerk.deleted_users == []


def test_deleting_needs_recent_authentication(
    auth: Auth, a: Person, connections: FakeConnections
) -> None:
    connections.connect(a.id, auth)
    auth.clock.advance(minutes=16)
    before = _snapshot(auth)

    response = delete(auth, a.token, {"confirm": True})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "reauthentication_required"
    # Only A's sessions' last_used_at may have moved: compare without it.
    assert _without_last_used(_snapshot(auth)) == _without_last_used(before)
    assert connections.revoked == [] and len(connections.of(a.id)) == 3
    assert auth.clerk.deleted_users == []


def _events(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    found = []
    for record in caplog.records:
        try:
            line = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(line, dict) and line.get("event") == event:
            found.append(line)
    return found


@pytest.mark.parametrize(
    "failure",
    [500, httpx.ConnectError("unreachable")],
    ids=["status-500", "network-error"],
)
def test_a_clerk_failure_still_deletes_locally_and_is_logged(
    auth: Auth,
    a: Person,
    b: Person,
    caplog: pytest.LogCaptureFixture,
    failure: int | Exception,
) -> None:
    auth.clerk.delete_user_failure = failure

    response = delete(auth, a.token, {"confirm": True})

    assert response.status_code == 204
    for table, rows in _rows_of(_snapshot(auth), a.id).items():
        assert rows == [], table
    assert auth.me(a.token).status_code == 401
    assert auth.me(b.token).status_code == 200
    [event] = _events(caplog, "account_delete_clerk_failed")
    assert event["user_id"] == str(a.id)
    assert event["clerk_user_id"] == a.sub  # what a retry by hand needs
    assert event["outcome"].startswith("delete_user_")
    [done] = _events(caplog, "account_deleted")
    assert done["clerk"] == "failed"
    # No token in any record: the conftest scan, plus the secret key here.
    assert "sk_test_" not in caplog.text


def test_a_failed_revoke_still_deletes_and_is_logged(
    auth: Auth,
    a: Person,
    connections: FakeConnections,
    caplog: pytest.LogCaptureFixture,
) -> None:
    connections.connect(a.id, auth)
    connections.failures = {"trello": "raise", "dropbox": "refuse"}

    response = delete(auth, a.token, {"confirm": True})

    assert response.status_code == 204
    assert connections.of(a.id) == {}
    assert auth.me(a.token).status_code == 401
    assert auth.clerk.deleted_users == [a.sub]
    failed = _events(caplog, "account_delete_revoke_failed")
    assert sorted((e["provider"], e["outcome"]) for e in failed) == [
        ("dropbox", "provider_did_not_confirm"),
        ("trello", "RuntimeError"),
    ]
    assert all(e["user_id"] == str(a.id) for e in failed)
    [done] = _events(caplog, "account_deleted")
    assert done["revoke_failures"] == 2 and done["clerk"] == "deleted"


def test_signing_in_again_after_deletion_is_a_new_empty_account(
    auth: Auth, a: Person
) -> None:
    assert rename(auth, a.token, {"display_name": "Old name"}).status_code == 200
    assert delete(auth, a.token, {"confirm": True}).status_code == 204

    again = sign_in(auth, a.sub, sessions=1)

    assert again.id != a.id
    assert name_of(auth, again) == "Test User"  # not the old name
    rows = _rows_of(_snapshot(auth), again.id)
    assert {table: len(r) for table, r in rows.items() if r} == {
        "users": 1,
        "sessions": 1,
        "login_codes": 1,
    }
    assert _rows_of(_snapshot(auth), a.id) == {t: [] for t in rows}


def test_deleting_twice_is_unauthenticated(auth: Auth, a: Person) -> None:
    assert delete(auth, a.token, {"confirm": True}).status_code == 204

    response = delete(auth, a.tokens[1], {"confirm": True})

    assert response.status_code == 401
    assert auth.clerk.deleted_users == [a.sub]


def test_deletion_logs_name_no_display_name(
    auth: Auth, a: Person, caplog: pytest.LogCaptureFixture
) -> None:
    assert rename(auth, a.token, {"display_name": "Very Private"}).status_code == 200
    assert delete(auth, a.token, {"confirm": True}).status_code == 204

    assert "Very Private" not in caplog.text
    assert _events(caplog, "display_name_changed") == [
        {"event": "display_name_changed", "user_id": str(a.id)}
    ]


def test_logging_is_at_the_expected_levels(
    auth: Auth, a: Person, caplog: pytest.LogCaptureFixture
) -> None:
    auth.clerk.delete_user_failure = 503
    assert delete(auth, a.token, {"confirm": True}).status_code == 204

    levels = {
        json.loads(r.getMessage())["event"]: r.levelno
        for r in caplog.records
        if r.name == "ospsd_team4_product.auth" and r.getMessage().startswith("{")
    }
    assert levels["account_delete_clerk_failed"] == logging.ERROR
    assert levels["account_deleted"] == logging.WARNING

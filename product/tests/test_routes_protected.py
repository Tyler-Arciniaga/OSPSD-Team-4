"""Every route needs a session, unless it is on the public list (#109).

`unprotected_routes` walks the app's routes and names each one that is
neither public nor behind the `current_user` dependency, so adding a route
without deciding who may call it fails `test_every_route_is_public_or_needs_a_session`.
"""

from collections.abc import Sequence
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts

from ospsd_team4_product.auth.dependencies import current_user, write_user
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.auth.routes import router as auth_router
from ospsd_team4_product.connections.routes import router as connections_router
from ospsd_team4_product.main import app
from tests.test_focus_day import REQUEST, Service

pytest_plugins = ("tests.test_focus_day",)

# Anyone may call these: probes, the public home page and privacy policy
# (Google's OAuth branding review needs both), FastAPI's own docs, and the sign-in and
# connect round trips, which carry their own proof (a `state` value and PKCE
# verifier or login code) instead of a session.
PUBLIC_PATHS = frozenset(
    {
        "/",
        "/privacy",
        "/healthz",
        "/readyz",
        "/auth/start",
        "/auth/callback",
        "/auth/done",
        "/auth/token",
        "/auth/refresh",
        "/v1/connections/{provider}/callback",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    }
)
# Sign-out reads the bearer token itself (`bearer_token`), so it can end a
# session `current_user` would already refuse (expired, or already revoked).
# They still answer 401 with no credential (tested below).
SELF_AUTHENTICATED_PATHS = frozenset({"/auth/logout", "/auth/logout-all"})
# The dependencies that require a session. `write_user` (#117) calls
# `current_user` itself, not through `Depends`, so it is named here.
SESSION_DEPENDENCIES = (current_user, write_user)


def _needs_current_user(dependant: Dependant) -> bool:
    return any(
        sub.call in SESSION_DEPENDENCIES or _needs_current_user(sub)
        for sub in dependant.dependencies
    )


def route_table(application: FastAPI) -> list[tuple[str, str, bool]]:
    """(method, path, behind `current_user`) for every route of the app,
    through every included router."""
    table = []
    for context in iter_route_contexts(application.routes):
        dependant = getattr(context.original_route, "dependant", None)
        protected = dependant is not None and _needs_current_user(dependant)
        methods = sorted((context.methods or set()) - {"HEAD"})
        table += [(method, context.path or "", protected) for method in methods]
    return table


def unprotected_routes(application: FastAPI) -> list[str]:
    """Every route that is neither public nor behind `current_user`."""
    return [
        f"{method} {path}"
        for method, path, protected in route_table(application)
        if not protected
        and path not in PUBLIC_PATHS
        and path not in SELF_AUTHENTICATED_PATHS
    ]


def test_every_route_is_public_or_needs_a_session() -> None:
    assert unprotected_routes(app) == []


def test_the_inventory_sees_every_router_and_the_operations() -> None:
    table = {(method, path) for method, path, _ in route_table(app)}

    assert {
        ("POST", "/v1/focus-day"),
        ("GET", "/v1/issue-status"),
        ("POST", "/v1/progress"),
        ("GET", "/v1/me"),
        ("GET", "/v1/connections"),
        ("POST", "/auth/token"),
        ("GET", "/healthz"),
    } <= table
    protected = {(m, p) for m, p, is_protected in route_table(app) if is_protected}
    assert {
        ("POST", "/v1/focus-day"),
        ("GET", "/v1/issue-status"),
        ("POST", "/v1/progress"),
    } <= protected
    assert ("GET", "/healthz") not in protected


def test_the_inventory_fails_when_an_unprotected_route_is_added() -> None:
    """The same check, on an app with the real routers plus one dummy route
    that forgot `current_user`, and one that has it."""
    candidate = FastAPI()
    candidate.include_router(auth_router)
    candidate.include_router(connections_router)
    assert unprotected_routes(candidate) == []

    @candidate.get("/v1/forgotten")
    def forgotten() -> dict[str, str]:
        return {"secret": "anyone can read this"}

    @candidate.get("/v1/careful")
    def careful(user: Annotated[CurrentUser, Depends(current_user)]) -> dict[str, str]:
        return {"user": str(user.id)}

    assert unprotected_routes(candidate) == ["GET /v1/forgotten"]


def test_a_dependency_of_a_dependency_counts() -> None:
    candidate = FastAPI()

    def indirect(user: Annotated[CurrentUser, Depends(current_user)]) -> CurrentUser:
        return user

    @candidate.get("/v1/indirect")
    def read(user: Annotated[CurrentUser, Depends(indirect)]) -> dict[str, str]:
        return {"user": str(user.id)}

    assert unprotected_routes(candidate) == []


# With and without a credential


def protected_routes() -> Sequence[tuple[str, str]]:
    return [
        (method, path.replace("{provider}", "trello"))
        for method, path, protected in route_table(app)
        if protected
    ]


def call(service: Service, method: str, path: str, *, signed_in: bool) -> Any:
    """`method path` as the signed-in user, or with no credential."""
    headers = service.session.headers if signed_in else {}
    json: dict[str, Any] | None = {} if method == "POST" else None
    # The client's own default header is the session: send without it.
    saved = dict(service.client.headers)
    service.client.headers.pop("Authorization", None)
    try:
        return service.client.request(method, path, json=json, headers=headers)
    finally:
        service.client.headers.clear()
        service.client.headers.update(saved)


@pytest.mark.parametrize(("method", "path"), protected_routes())
def test_each_protected_route_returns_401_unauthenticated_with_no_credential(
    service: Service, method: str, path: str
) -> None:
    response = call(service, method, path, signed_in=False)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert response.headers["www-authenticate"] == "Bearer"
    # Nothing was done: no provider call, nothing stored.
    assert service.tracker.failures.total_calls() == 0
    assert service.calendar.failures.total_calls() == 0
    assert service.storage.failures.total_calls() == 0
    assert service.store.failures.total_calls() == 0


@pytest.mark.parametrize("path", sorted(SELF_AUTHENTICATED_PATHS))
def test_sign_out_with_no_credential_is_401(service: Service, path: str) -> None:
    response = call(service, "POST", path, signed_in=False)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "request_for",
    [
        pytest.param(("POST", "/v1/focus-day", REQUEST), id="focus-day"),
        pytest.param(
            ("GET", "/v1/issue-status?issue_id=demo-1&day=2026-11-18", None),
            id="issue-status",
        ),
        pytest.param(
            (
                "POST",
                "/v1/progress",
                {
                    "day": "2026-11-18",
                    "reports": [{"issue_id": "demo-1", "remaining_percent": 50}],
                },
            ),
            id="progress",
        ),
        pytest.param(("GET", "/v1/me", None), id="me"),
        pytest.param(("GET", "/v1/connections", None), id="connections"),
    ],
)
def test_each_protected_operation_returns_its_normal_200_with_a_credential(
    service: Service, request_for: tuple[str, str, Any]
) -> None:
    method, path, body = request_for
    # The progress report needs a booked plan; every other route ignores it.
    assert service.book(REQUEST).status_code == 200
    # The booked day's doc now exists: propose another day for focus-day.
    if path == "/v1/focus-day":
        body = body | {"day": "2026-11-19", "busy": []}

    signed_out = call(service, method, path, signed_in=False)
    signed_in = service.client.request(
        method, path, json=body, headers=service.session.headers
    )

    assert signed_out.status_code == 401
    assert signed_in.status_code == 200, signed_in.text

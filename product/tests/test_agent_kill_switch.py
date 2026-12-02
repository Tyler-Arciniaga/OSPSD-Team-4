"""The product and agent enforce the same persisted controls."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ospsd_team4_agent.main import app as agent_app
from ospsd_team4_product.errors import AGENT_CONTROLS_UNAVAILABLE, AGENT_DISABLED
from ospsd_team4_product.main import app as product_app
from ospsd_team4_product.store import AGENT_CONTROL_NAMES, StateStore, StoreError
from tests import app_support

CONTROLS = "/v1/agent-controls"
CONTEXT = "/v1/agent-context"
MESSAGES = "/v1/agent/messages"
CONVERSATION = "/v1/agent/conversation"
DAY = "2026-12-01"


def book_day(product: TestClient, headers: dict[str, str]) -> None:
    preview = product.post("/v1/focus-day", headers=headers, json={"day": DAY})
    assert preview.status_code == 200
    assert (
        product.post(
            "/v1/focus-day",
            headers=headers,
            json={
                "day": DAY,
                "confirm": True,
                "approved_plan": preview.json()["plan"],
                "approval_id": preview.json()["approval_id"],
            },
        ).status_code
        == 200
    )


@pytest.fixture
def product(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    with TestClient(product_app) as client:
        yield client


def route_agent(
    monkeypatch: pytest.MonkeyPatch, product: FastAPI
) -> list[httpx.Request]:
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setenv("GEMINI_API_KEY", "scripted")
    monkeypatch.setenv("GEMINI_MODEL", "scripted")
    calls: list[httpx.Request] = []

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        calls.append(request)
        assert request.url.host == "product", "unexpected Gemini request"
        return await httpx.ASGITransport(app=product).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    return calls


def test_controls_require_a_session_and_expose_only_flags(product: TestClient) -> None:
    assert product.get(CONTROLS).status_code == 401
    assert (
        product.get(CONTROLS, headers={"Authorization": "Bearer fake"}).status_code
        == 401
    )
    session = app_support.sign_in(product.app)
    store: StateStore = product_app.state.store
    store.set_agent_control("agent", False, reason="internal maintenance note")

    response = product.get(CONTROLS, headers=session.headers)
    expected = dict.fromkeys(AGENT_CONTROL_NAMES, True) | {"agent": False}
    assert response.status_code == 200
    assert response.json() == expected
    assert response.headers["Cache-Control"] == "no-store"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (
            product.request(
                method, CONTROLS, headers=session.headers, json={"agent": True}
            ).status_code
            == 405
        )
    assert (
        product.get(CONTROLS, headers=session.headers, params={"agent": "true"}).json()
        == expected
    )


def test_global_disable_blocks_every_agent_request_and_product_context(
    product: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = app_support.sign_in(product.app)
    app_support.connect_all(product.app, session.user_id, "tyler")
    calls = route_agent(monkeypatch, product_app)
    store: StateStore = product_app.state.store
    store.set_agent_control("agent", False)
    context = {"revision": 0, "document": {"phase": "idle"}}

    with TestClient(agent_app) as agent:
        requests: list[tuple[str, str, dict[str, Any]]] = [
            ("POST", MESSAGES, {"json": {"question": "Plan my day"}}),
            ("GET", CONVERSATION, {}),
            ("DELETE", CONVERSATION, {}),
            (
                "POST",
                f"/v1/agent/approvals/{uuid4()}/confirm",
                {
                    "json": {
                        "day": DAY,
                        "approved_plan": {"blocks": [], "unscheduled": []},
                    }
                },
            ),
        ]
        for method, path, kwargs in requests:
            response = agent.request(method, path, headers=session.headers, **kwargs)
            assert response.status_code == 503
            assert response.json() == {"detail": AGENT_DISABLED}
        assert [(r.method, r.url.path) for r in calls] == [("GET", CONTROLS)] * 4

        for response in (
            product.get(CONTEXT, headers=session.headers),
            product.put(CONTEXT, headers=session.headers, json=context),
        ):
            assert response.status_code == 503
            assert response.json() == {
                "error": {"code": "agent_disabled", "message": AGENT_DISABLED}
            }
        book_day(product, session.headers)
        assert (
            product.get(
                "/v1/issue-status",
                headers=session.headers,
                params={"issue_id": "demo-1"},
            ).status_code
            == 200
        )

        store.set_agent_control("agent", True)
        assert agent.get(CONVERSATION, headers=session.headers).status_code == 200
        assert product.get(CONTEXT, headers=session.headers).json() == {
            "revision": 0,
            "document": {},
        }
        assert (
            product.put(CONTEXT, headers=session.headers, json=context).status_code
            == 204
        )


@pytest.mark.parametrize("failure", ["database", "transport", "malformed"])
def test_control_retrieval_fails_closed(
    product: TestClient, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    session = app_support.sign_in(product.app)
    calls = route_agent(monkeypatch, product_app)

    if failure == "database":

        def unavailable() -> dict[str, bool]:
            raise StoreError("internal database details")

        monkeypatch.setattr(product_app.state.store, "get_agent_controls", unavailable)
        for response in (
            product.get(CONTROLS, headers=session.headers),
            product.get(CONTEXT, headers=session.headers),
            product.put(
                CONTEXT, headers=session.headers, json={"revision": 0, "document": {}}
            ),
        ):
            assert response.status_code == 503
            assert response.json() == {
                "error": {
                    "code": "agent_controls_unavailable",
                    "message": AGENT_CONTROLS_UNAVAILABLE,
                }
            }
    else:

        async def broken_controls(
            self: httpx.AsyncHTTPTransport, request: httpx.Request
        ) -> httpx.Response:
            calls.append(request)
            if failure == "transport":
                raise httpx.ConnectError("internal transport details", request=request)
            return httpx.Response(200, json={"agent": True})

        monkeypatch.setattr(
            httpx.AsyncHTTPTransport, "handle_async_request", broken_controls
        )

    with TestClient(agent_app) as agent:
        response = agent.post(
            MESSAGES, headers=session.headers, json={"question": "Plan"}
        )
    assert response.status_code == 503
    assert response.json() == {"detail": AGENT_CONTROLS_UNAVAILABLE}
    assert [r.url.path for r in calls] == [CONTROLS]


@pytest.mark.parametrize("switch", ["tool", "global", "lookup_failure"])
def test_controls_are_rechecked_between_model_and_tool(
    product: TestClient, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    session = app_support.sign_in(product.app)
    app_support.connect_all(product.app, session.user_id, "tyler")
    if switch == "tool":
        book_day(product, session.headers)
    route_agent(monkeypatch, product_app)
    store: StateStore = product_app.state.store
    tool_requests: list[str] = []
    model_turns = 0

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        nonlocal model_turns
        if request.url.host == "product":
            if request.url.path in ("/v1/progress", "/v1/issue-status"):
                tool_requests.append(request.url.path)
            if (
                switch == "lookup_failure"
                and model_turns
                and request.url.path == CONTROLS
            ):
                return httpx.Response(503)
            return await httpx.ASGITransport(app=product_app).handle_async_request(
                request
            )

        model_turns += 1
        parts: list[dict[str, object]]
        if model_turns in (1, 3):
            if model_turns == 1 and switch != "lookup_failure":
                store.set_agent_control(
                    "agent" if switch == "global" else "propose_progress", False
                )
            parts = [
                {
                    "functionCall": {
                        "name": "propose_progress",
                        "args": {
                            "day": DAY,
                            "reports": [
                                {"issue_id": "demo-1", "remaining_percent": 50}
                            ],
                        },
                    }
                },
                {
                    "functionCall": {
                        "name": "get_issue_status",
                        "args": {"issue_id": "demo-1"},
                    }
                },
                {
                    "functionCall": {
                        "name": "set_agent_control",
                        "args": {"name": "propose_progress", "enabled": True},
                    }
                },
            ]
        else:
            feedback = json.loads(request.content)["contents"][-1]["parts"]
            rejected = feedback[2]["functionResponse"]["response"]["data"]
            assert rejected["error"].startswith("Unknown tool.")
            progress = feedback[0]["functionResponse"]["response"]["data"]
            if model_turns == 2:
                assert progress == {
                    "code": "tool_disabled",
                    "error": "The propose_progress tool is turned off. This action is unavailable.",
                }
            else:
                assert progress.get("code") != "tool_disabled"
            parts = [{"text": "Progress is unavailable."}]
        return httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": parts}}]}
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    with TestClient(agent_app) as agent:
        question = {"question": "Check status and preview progress."}
        response = agent.post(MESSAGES, headers=session.headers, json=question)
        if switch != "tool":
            assert response.status_code == 503
            assert response.json() == {
                "detail": AGENT_DISABLED
                if switch == "global"
                else AGENT_CONTROLS_UNAVAILABLE
            }
            assert model_turns == 1
            assert tool_requests == []
            return

        assert response.status_code == 200
        assert tool_requests == ["/v1/issue-status"]
        assert store.get_agent_controls()["propose_progress"].enabled is False
        store.set_agent_control("propose_progress", True)
        assert (
            agent.post(MESSAGES, headers=session.headers, json=question).status_code
            == 200
        )
        assert tool_requests == ["/v1/issue-status", "/v1/progress", "/v1/issue-status"]


def test_disabled_tool_does_not_consume_pending_agent_approval(
    product: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = app_support.sign_in(product.app)
    app_support.connect_all(product.app, session.user_id, "tyler")
    calls = route_agent(monkeypatch, product_app)
    preview = product.post("/v1/focus-day", headers=session.headers, json={"day": DAY})
    assert preview.status_code == 200
    data = preview.json()
    proposal = {key: data[key] for key in ("plan", "doc_preview", "approval_id")}
    assert (
        product.put(
            CONTEXT,
            headers=session.headers,
            json={
                "revision": 0,
                "document": {
                    "phase": "review",
                    "result": {"answer": "Review", "proposal": proposal | {"day": DAY}},
                },
            },
        ).status_code
        == 204
    )
    store: StateStore = product_app.state.store
    store.set_agent_control("propose_focus_day", False)
    path = f"/v1/agent/approvals/{data['approval_id']}/confirm"
    body = {"day": DAY, "approved_plan": data["plan"]}

    with TestClient(agent_app) as agent:
        refused = agent.post(path, headers=session.headers, json=body)
        assert refused.status_code == 503
        assert refused.json()["detail"] == (
            "The propose_focus_day tool is turned off. This action is unavailable."
        )
        assert not any(
            r.method == "PUT" or r.url.path == "/v1/focus-day" for r in calls
        )
        assert product.get(CONTEXT, headers=session.headers).json()["revision"] == 1
        assert (
            product.post(
                "/v1/focus-day", headers=session.headers, json={"day": "2026-12-02"}
            ).status_code
            == 200
        )

        store.set_agent_control("propose_focus_day", True)
        assert agent.post(path, headers=session.headers, json=body).status_code == 200
        assert agent.post(path, headers=session.headers, json=body).status_code == 404


def test_global_disable_is_visible_on_a_second_postgres_app(
    monkeypatch: pytest.MonkeyPatch, postgres_url: str
) -> None:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("STATE_DB_URL", postgres_url)
    second_app = FastAPI(
        lifespan=product_app.router.lifespan_context,
        middleware=product_app.user_middleware,
    )
    second_app.exception_handlers.update(product_app.exception_handlers)
    second_app.include_router(product_app.router)
    calls = route_agent(monkeypatch, second_app)

    with (
        TestClient(product_app) as first,
        TestClient(second_app) as second,
        TestClient(agent_app) as agent,
    ):
        session = app_support.sign_in(first.app)
        store: StateStore = product_app.state.store
        assert store is not second_app.state.store
        assert second.get(CONTROLS, headers=session.headers).json()["agent"] is True
        store.set_agent_control("agent", False, reason="maintenance")
        assert second.get(CONTROLS, headers=session.headers).json()["agent"] is False
        denied = second.get(CONTEXT, headers=session.headers)
        assert denied.status_code == 503
        assert denied.json() == {
            "error": {"code": "agent_disabled", "message": AGENT_DISABLED}
        }
        context = {"revision": 0, "document": {"phase": "idle"}}
        assert (
            second.put(CONTEXT, headers=session.headers, json=context).status_code
            == 503
        )
        assert agent.get(CONVERSATION, headers=session.headers).json() == {
            "detail": AGENT_DISABLED
        }
        assert [r.url.path for r in calls] == [CONTROLS]

        store.set_agent_control("agent", True)
        assert (
            second.put(CONTEXT, headers=session.headers, json=context).status_code
            == 204
        )
        assert agent.get(CONVERSATION, headers=session.headers).status_code == 200

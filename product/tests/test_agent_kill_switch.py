"""The product and agent enforce the same persisted controls."""

import json
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scripts.agent_switch import main as switch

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
    monkeypatch: pytest.MonkeyPatch,
    product: FastAPI,
    model: Callable[[httpx.Request], httpx.Response] | None = None,
) -> list[httpx.Request]:
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setenv("GEMINI_API_KEY", "scripted")
    monkeypatch.setenv("GEMINI_MODEL", "scripted")
    calls: list[httpx.Request] = []

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host != "product":
            assert model is not None, "unexpected Gemini request"
            return model(request)
        calls.append(request)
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


@pytest.mark.parametrize("disable_during_save", [False, True])
def test_disabled_tool_does_not_consume_pending_agent_approval(
    product: TestClient, monkeypatch: pytest.MonkeyPatch, disable_during_save: bool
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
    if disable_during_save:
        update = store.update_agent_context

        def update_then_disable(
            session_id: UUID, revision: int, document: dict[str, Any]
        ) -> bool:
            updated = update(session_id, revision, document)
            if updated and document["phase"] == "executing" and revision == 1:
                store.set_agent_control("propose_focus_day", False)
            return updated

        monkeypatch.setattr(store, "update_agent_context", update_then_disable)
    else:
        store.set_agent_control("propose_focus_day", False)
    path = f"/v1/agent/approvals/{data['approval_id']}/confirm"
    body = {"day": DAY, "approved_plan": data["plan"]}

    with TestClient(agent_app) as agent:
        refused = agent.post(path, headers=session.headers, json=body)
        assert refused.status_code == 503
        assert refused.json()["detail"] == (
            "The propose_focus_day tool is turned off. This action is unavailable."
        )
        assert not any(r.url.path == "/v1/focus-day" for r in calls)
        assert sum(r.method == "PUT" for r in calls) == (
            2 if disable_during_save else 0
        )
        context = product.get(CONTEXT, headers=session.headers).json()
        assert context["revision"] == (3 if disable_during_save else 1)
        assert context["document"]["phase"] == "review"
        assert (
            context["document"]["result"]["proposal"]["approval_id"]
            == data["approval_id"]
        )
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
    progress_disabled = True

    def model(request: httpx.Request) -> httpx.Response:
        parts = json.loads(request.content)["contents"][-1]["parts"]
        if "functionResponse" in parts[0]:
            progress, status = [
                part["functionResponse"]["response"]["data"] for part in parts
            ]
            assert "error" not in status
            if progress_disabled:
                assert progress["code"] == "tool_disabled"
            else:
                assert progress["status"] == "proposed"
            reply: list[dict[str, object]] = [{"text": "Checked progress and status."}]
        else:
            reply = [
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
            ]
        return httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": reply}}]}
        )

    calls = route_agent(monkeypatch, second_app, model=model)

    with (
        TestClient(product_app) as first,
        TestClient(second_app) as second,
        TestClient(agent_app) as agent,
    ):
        session = app_support.sign_in(first.app)
        store: StateStore = product_app.state.store
        assert store is not second_app.state.store
        assert second.get(CONTROLS, headers=session.headers).json()["agent"] is True
        app_support.connect_all(first.app, session.user_id, "tyler")
        book_day(first, session.headers)
        question = {"question": "Check status and preview progress."}
        assert switch(["--disable", "agent", "--reason", "launch drill"]) == 0
        blocked = agent.post(MESSAGES, headers=session.headers, json=question)
        assert blocked.status_code == 503
        assert blocked.json() == {"detail": AGENT_DISABLED}
        assert second.get("/v1/me", headers=session.headers).status_code == 200
        lookup = second.get(
            "/v1/issue-status", headers=session.headers, params={"issue_id": "demo-1"}
        )
        assert lookup.status_code == 200
        assert lookup.json()["status"] == "answered"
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
        assert [r.url.path for r in calls] == [CONTROLS, CONTROLS]

        assert switch(["--enable", "agent"]) == 0
        assert (
            second.put(CONTEXT, headers=session.headers, json=context).status_code
            == 204
        )
        assert agent.get(CONVERSATION, headers=session.headers).status_code == 200
        tool_paths = {"/v1/progress", "/v1/issue-status"}
        store.set_agent_control("propose_progress", False)
        assert (
            agent.post(MESSAGES, headers=session.headers, json=question).status_code
            == 200
        )
        assert [r.url.path for r in calls if r.url.path in tool_paths] == [
            "/v1/issue-status"
        ]

        calls.clear()
        store.set_agent_control("propose_progress", True)
        progress_disabled = False
        restored = agent.post(MESSAGES, headers=session.headers, json=question)
        assert restored.status_code == 200
        assert restored.json()["proposal"]["actions"]
        assert [r.url.path for r in calls if r.url.path in tool_paths] == [
            "/v1/progress",
            "/v1/issue-status",
        ]

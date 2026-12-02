import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from ospsd_team4_agent import conversation
from ospsd_team4_agent import main as api
from ospsd_team4_agent import service as agent
from ospsd_team4_product.main import app as product_app
from ospsd_team4_product.store import AGENT_CONTROL_NAMES
from tests import app_support
from tests.helpers import allow_scripted_tool


@pytest.mark.parametrize("phase", ["review", "executing"])
def test_stored_focus_day_without_document_requires_fresh_preview(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    approval_id = str(uuid4())
    plan: dict[str, object] = {"blocks": [], "unscheduled": []}
    history = [{"question": "Which day?", "answer": "December 1."}]
    saved = {
        "revision": 3,
        "document": {
            "phase": phase,
            "history": history,
            "result": {
                "answer": "Review the plan.",
                "proposal": {
                    "day": "2026-12-01",
                    "plan": plan,
                    "approval_id": approval_id,
                },
            },
        },
    }

    def route(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.path == "/v1/agent-controls":
            return httpx.Response(200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True))
        assert request.url.path == "/v1/agent-context"
        return httpx.Response(200, json=saved)

    def client(request: Request) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://product", transport=httpx.MockTransport(route)
        )

    async def load() -> conversation.Snapshot:
        async with httpx.AsyncClient(
            base_url="http://product", transport=httpx.MockTransport(route)
        ) as product:
            return await conversation.load(product)

    state = asyncio.run(load())
    assert state.revision == 3
    assert [item.model_dump() for item in state.document.history] == [
        {"question": "Which day?", "summary": "Earlier exchange."}
    ]
    assert state.document.phase == ("finished" if phase == "review" else "executing")

    monkeypatch.setattr(api, "product_client", client)
    with TestClient(api.app) as interface:
        resumed = interface.get("/v1/agent/conversation")
        assert resumed.status_code == 200
        if phase == "review":
            assert resumed.json() == {
                "answer": "This focus day preview is out of date. Request a fresh preview."
            }
        else:
            assert resumed.json() == {
                "answer": "Confirmation was submitted. Check your plan before any retry."
            }
        refused = interface.post(
            f"/v1/agent/approvals/{approval_id}/confirm",
            json={"day": "2026-12-01", "approved_plan": plan},
        )
        assert refused.status_code == 404


def test_stored_progress_review_without_document_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = {
        "answer": "Review the changes.",
        "proposal": {
            "day": "2026-12-01",
            "approval_id": str(uuid4()),
            "reports": [{"issue_id": "demo-1", "remaining_percent": 25}],
            "actions": [],
        },
    }

    def client(request: Request) -> httpx.AsyncClient:
        def route(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/agent-controls":
                assert request.method == "GET"
                return httpx.Response(
                    200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True)
                )
            if request.url.path == "/v1/connections":
                return httpx.Response(
                    200,
                    json={
                        "connections": [{"provider": "trello", "status": "connected"}]
                    },
                )
            assert request.url.path == "/v1/agent-context"
            return httpx.Response(
                200,
                json={
                    "revision": 1,
                    "document": {"phase": "review", "result": result},
                },
            )

        return httpx.AsyncClient(
            base_url="http://product",
            transport=httpx.MockTransport(route),
        )

    monkeypatch.setattr(api, "product_client", client)
    with TestClient(api.app) as interface:
        resumed = interface.get("/v1/agent/conversation")
        assert resumed.status_code == 200
        assert resumed.json() == result


@pytest.mark.parametrize(
    "name,args",
    [
        ("delete_issue", {"issue_id": "demo-2"}),
        ("confirm_focus_day", {"confirm": True}),
        ("propose_focus_day", {"day": "2026-12-01", "user_id": "someone-else"}),
        ("propose_progress", {"day": "2026-12-01", "confirm": True, "reports": []}),
    ],
)
def test_forbidden_or_malformed_calls_never_reach_product(
    name: str, args: dict[str, object]
) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("invalid tool reached product API")

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(unexpected)
        ) as product:
            assert "error" in await agent.run_tool_call(
                product, {"name": name, "args": args}
            )

    asyncio.run(run())


def test_turn_limit_is_bounded() -> None:
    turns = []

    def model(request: httpx.Request) -> httpx.Response:
        turns.append(1)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {"functionCall": {"name": "unregistered", "args": {}}}
                            ],
                        }
                    }
                ]
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            with pytest.raises(agent.AgentLimit, match="four-turn"):
                await agent.run_agent(
                    "Check it",
                    gemini_client=client,
                    product_client=client,
                    model="fake",
                    api_key="test",
                    check_tool=allow_scripted_tool,
                )

    asyncio.run(run())
    assert len(turns) == 4


@pytest.mark.parametrize("cancelled", [True, False])
def test_review_survives_restart_and_cancel_or_repeat_is_safe(
    monkeypatch: pytest.MonkeyPatch,
    postgres_url: str,
    cancelled: bool,
) -> None:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("STATE_DB_URL", postgres_url)
    approval_id = str(uuid4())
    plan: dict[str, object] = {"blocks": [], "unscheduled": []}
    reviewed = {
        "answer": "Review",
        "proposal": {
            "day": "2026-12-01",
            "plan": plan,
            "approval_id": approval_id,
            "doc_preview": "# Standup: Test User, 2026-12-01\n",
        },
    }
    with TestClient(product_app) as first:
        session = app_support.sign_in(first.app)
        app_support.connect_all(first.app, session.user_id, "tyler")
        headers = session.headers
        doc = {
            "phase": "review",
            "result": reviewed,
            "history": [
                {"question": "Which one?", "summary": "Asked the user to clarify."}
            ],
        }
        assert (
            first.put(
                "/v1/agent-context",
                headers=headers,
                json={"revision": 0, "document": doc},
            ).status_code
            == 204
        )

    calls: list[httpx.Request] = []

    async def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/focus-day":
            calls.append(request)
            return httpx.Response(200, json={"status": "ok"})
        return await httpx.ASGITransport(app=product_app).handle_async_request(request)

    def client(request: Request) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://product",
            headers={"Authorization": request.headers["Authorization"]},
            transport=httpx.MockTransport(route),
        )

    monkeypatch.setattr(api, "product_client", client)
    with TestClient(product_app) as second, TestClient(api.app) as interface:
        other = app_support.sign_in(second.app, sub="separate").headers
        endpoint = f"/v1/agent/approvals/{approval_id}/confirm"
        payload = {"day": "2026-12-01", "approved_plan": plan}
        assert (
            interface.get("/v1/agent/conversation", headers=headers).json() == reviewed
        )
        assert interface.post(endpoint, headers=other, json=payload).status_code == 404
        assert (
            interface.post(
                endpoint, headers=headers, json=payload | {"day": "2026-12-02"}
            ).status_code
            == 412
        )
        if cancelled:
            assert (
                interface.delete("/v1/agent/conversation", headers=headers).status_code
                == 200
            )
        else:
            assert (
                interface.post(endpoint, headers=headers, json=payload).status_code
                == 200
            )
        assert (
            interface.post(endpoint, headers=headers, json=payload).status_code == 404
        )
        assert len(calls) == (0 if cancelled else 1)


def test_context_budget_stops_before_model_or_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent, "MAX_MODEL_INPUT_BYTES", 5)

    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("input budget exhausted before the first model call")

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(unexpected)
        ) as client:
            with pytest.raises(agent.AgentLimit, match="Input budget"):
                await agent.run_agent(
                    "Plan tomorrow",
                    gemini_client=client,
                    product_client=client,
                    model="fake",
                    api_key="test",
                    check_tool=allow_scripted_tool,
                )

    asyncio.run(run())


def test_slow_model_hits_wall_clock_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent, "RUN_SECONDS", 0.02)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        pytest.fail("deadline should interrupt the pending request")

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
            with pytest.raises(agent.AgentLimit, match="Time limit"):
                await agent.run_agent(
                    "Plan tomorrow",
                    gemini_client=client,
                    product_client=client,
                    model="fake",
                    api_key="test",
                    check_tool=allow_scripted_tool,
                )

    asyncio.run(run())


def test_cancel_wins_over_stale_model_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    with TestClient(product_app) as product:
        headers = app_support.sign_in(product.app).headers
        path = "/v1/agent-context"
        assert (
            product.put(
                path,
                headers=headers,
                json={"revision": 0, "document": {"phase": "thinking"}},
            ).status_code
            == 204
        )
        assert (
            product.put(
                path,
                headers=headers,
                json={"revision": 1, "document": {"phase": "idle"}},
            ).status_code
            == 204
        )
        late = {"revision": 1, "document": {"phase": "review"}}
        assert product.put(path, headers=headers, json=late).status_code == 409
        assert product.get(path, headers=headers).json()["document"]["phase"] == "idle"


def test_clarification_round_trip_uses_the_previous_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setenv("GEMINI_API_KEY", "scripted")
    monkeypatch.setenv("GEMINI_MODEL", "scripted")
    followup = "Use December 1, 2026."
    clarification = "Which day should I plan?"
    tool_args = {"day": "2026-12-01"}
    calls: list[str] = []

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "product":
            if request.url.path == "/v1/focus-day":
                calls.append("preview")
                assert json.loads(request.content)["confirm"] is False
            return await httpx.ASGITransport(app=product_app).handle_async_request(
                request
            )
        contents = json.loads(request.content)["contents"]
        part: dict[str, object]
        if len(contents) == 1:
            part = {"text": clarification}
        elif contents[-1]["parts"][0].get("text") == followup:
            assert contents[-2]["parts"][0]["text"] == (
                agent.SUMMARY_MARKER + "Asked the user to clarify."
            )
            assert clarification not in json.dumps(contents)
            part = {"functionCall": {"name": "propose_focus_day", "args": tool_args}}
        else:
            part = {"text": "Review the proposed schedule."}
        return httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": [part]}}]}
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    with TestClient(product_app) as product, TestClient(api.app) as interface:
        session = app_support.sign_in(product.app)
        app_support.connect_all(product.app, session.user_id, "tyler")

        def ask(q: str) -> dict[str, object]:
            response = interface.post(
                "/v1/agent/messages", headers=session.headers, json={"question": q}
            )
            assert response.status_code == 200
            return dict(response.json())

        assert ask("Plan my focus day.") == {"answer": clarification}
        assert calls == []
        proposal = ask(followup)
        assert (
            proposal["proposal"]
            == interface.get("/v1/agent/conversation", headers=session.headers).json()[
                "proposal"
            ]
        )
        assert calls == ["preview"]
        assert not app_support.account(
            "google_calendar", "tyler-google_calendar"
        ).events


def test_saved_conversation_holds_the_redacted_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setenv("GEMINI_API_KEY", "scripted")
    monkeypatch.setenv("GEMINI_MODEL", "scripted")
    raw = "See https://evil.test/x or write bob@evil.test about demo-1."
    redacted = "See [removed] or write [removed] about demo-1."

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "product":
            return await httpx.ASGITransport(app=product_app).handle_async_request(
                request
            )
        content = {"role": "model", "parts": [{"text": raw}]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    with TestClient(product_app) as product, TestClient(api.app) as interface:
        session = app_support.sign_in(product.app)
        response = interface.post(
            "/v1/agent/messages",
            headers=session.headers,
            json={"question": "Status of demo-1?"},
        )
        assert response.json() == {"answer": redacted}

        saved = product.get("/v1/agent-context", headers=session.headers).json()
        assert saved["document"]["history"][-1] == {
            "question": "Status of demo-1?",
            "summary": "Replied without using a tool.",
        }
        assert saved["document"]["result"]["answer"] == redacted
        assert "evil.test" not in json.dumps(saved)

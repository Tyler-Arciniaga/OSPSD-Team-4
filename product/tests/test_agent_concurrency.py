import asyncio

import httpx
import pytest

from ospsd_team4_agent import main as agent
from ospsd_team4_agent.service import AgentResult
from ospsd_team4_product.store import AGENT_CONTROL_NAMES

TOKEN = "Bearer test-session-token"
BUSY = "The planner is busy; nothing was changed. Try again in 5 s."


def setup(monkeypatch: pytest.MonkeyPatch, cap: int = 1) -> list[httpx.Request]:
    """Point the agent at a recording product stub and give it `cap` slots."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setattr(agent, "run_slots", asyncio.Semaphore(cap))
    seen: list[httpx.Request] = []

    async def product(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/agent-controls":
            assert request.method == "GET"
            return httpx.Response(200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True))
        if request.method == "PUT":
            return httpx.Response(204)
        return httpx.Response(200, json={"revision": 0, "document": {}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", product)
    return seen


async def ask(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(
        "/v1/agent/messages",
        headers={"Authorization": TOKEN},
        json={"question": "What is the status of demo-1?"},
    )


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent.app), base_url="http://agent"
    )


def test_busy_agent_rejects_at_once_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = setup(monkeypatch)
    started = asyncio.Event()
    release = asyncio.Event()

    async def held_run(*args: object, **kwargs: object) -> AgentResult:
        started.set()
        await release.wait()
        return AgentResult(answer="Done.")

    monkeypatch.setattr(agent, "run_agent", held_run)

    async def scenario() -> None:
        async with client() as http:
            first = asyncio.create_task(ask(http))
            await started.wait()
            requests_before = len(seen)

            busy = await ask(http)
            assert busy.status_code == 429
            assert busy.headers["Retry-After-Sec"] == "5"
            assert busy.json()["error"] == {"code": "agent_busy", "message": BUSY}
            assert busy.json()["detail"] == BUSY
            assert len(seen) == requests_before

            release.set()
            assert (await first).status_code == 200
            assert (await ask(http)).status_code == 200

    asyncio.run(scenario())


def test_slot_is_released_after_a_failed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    setup(monkeypatch)
    calls = 0

    async def run(*args: object, **kwargs: object) -> AgentResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("bad model output")
        return AgentResult(answer="Done.")

    monkeypatch.setattr(agent, "run_agent", run)

    async def scenario() -> None:
        async with client() as http:
            assert (await ask(http)).status_code == 502
            assert (await ask(http)).status_code == 200

    asyncio.run(scenario())


def test_unsigned_request_does_not_take_a_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup(monkeypatch)

    async def scenario() -> None:
        async with client() as http:
            response = await http.post(
                "/v1/agent/messages", json={"question": "Anything?"}
            )
            assert response.status_code == 401
        assert not agent.run_slots.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("value,expected", [(None, 3), ("1", 1), ("8", 8)])
def test_cap_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: int
) -> None:
    if value is None:
        monkeypatch.delenv("AGENT_MAX_CONCURRENT_RUNS", raising=False)
    else:
        monkeypatch.setenv("AGENT_MAX_CONCURRENT_RUNS", value)
    assert agent.max_concurrent_runs() == expected


@pytest.mark.parametrize("value", ["0", "-2"])
def test_cap_below_one_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_RUNS", value)
    with pytest.raises(ValueError, match="at least 1"):
        agent.max_concurrent_runs()

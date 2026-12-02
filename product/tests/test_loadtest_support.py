"""The load-test helpers (product/loadtest/): the fake Gemini and the
connectors that accept seeded tokens."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from loadtest.connectors import (
    LoadTestTrelloConnector,
    issue_ids,
    token_for,
)
from loadtest.fake_gemini import app

from ospsd_team4_product.connections.connector import TokenSet

URL = "/v1beta/models/test-model:generateContent"


def ask(client: TestClient, *contents: dict[str, object]) -> dict[str, object]:
    body: dict[str, object] = client.post(URL, json={"contents": list(contents)}).json()
    return body


def question(text: str) -> dict[str, object]:
    return {"role": "user", "parts": [{"text": text}]}


def first_part(reply: dict[str, object]) -> dict[str, object]:
    candidates: list[dict[str, dict[str, list[dict[str, object]]]]] = reply[
        "candidates"
    ]  # type: ignore[assignment]
    return candidates[0]["content"]["parts"][0]


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_GEMINI_LATENCY_MS", "0")
    monkeypatch.delenv("FAKE_GEMINI_FAULT", raising=False)


@pytest.mark.parametrize(
    "text,tool",
    [
        ("What is the status of lt01-2?", "get_issue_status"),
        ("Plan my focus day for 2026-12-14", "propose_focus_day"),
        ("I have 25% left on lt01-2 for 2026-12-14", "propose_progress"),
    ],
)
def test_first_call_chooses_a_tool_from_the_question(text: str, tool: str) -> None:
    with TestClient(app) as client:
        reply = ask(client, question(text))
    call = first_part(reply)["functionCall"]
    assert call["name"] == tool  # type: ignore[index]
    assert reply["usageMetadata"]["promptTokenCount"] == 650  # type: ignore[index]


def test_call_after_a_tool_result_answers_in_text() -> None:
    result: dict[str, object] = {
        "role": "user",
        "parts": [{"functionResponse": {"name": "x"}}],
    }
    with TestClient(app) as client:
        reply = ask(client, question("What is the status of lt01-2?"), result)
    assert "text" in first_part(reply)


@pytest.mark.parametrize("fault", ["429", "500"])
def test_fault_mode_returns_the_status(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    monkeypatch.setenv("FAKE_GEMINI_FAULT", fault)
    with TestClient(app) as client:
        response = client.post(URL, json={"contents": [question("hi")]})
    assert response.status_code == int(fault)


def test_seeded_tokens_give_each_account_its_own_issues() -> None:
    connector = LoadTestTrelloConnector()
    tokens = TokenSet(
        access_token=token_for("lt01"),
        refresh_token=None,
        access_expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        scopes=frozenset(),
    )
    other = TokenSet(token_for("lt02"), None, tokens.access_expires_at, frozenset())
    settings = {"list_id": "list-lt01"}
    mine = connector.build(tokens, settings)
    theirs = connector.build(other, {"list_id": "list-lt02"})
    assert [issue.id for issue in mine.issues] == issue_ids("lt01")
    assert [issue.id for issue in theirs.issues] == issue_ids("lt02")
    assert connector.identity(tokens).external_account_id == "lt01"

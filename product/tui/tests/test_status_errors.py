"""Every issue-status error gets a message with a next step (#102, Errors).

Bodies follow product/docs/ERRORS.md, `GET /v1/issue-status`. After each
error the person asks again in the same app, which then answers: the app
never crashes and needs no restart.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import httpx
import pytest
from textual.widgets import Input

from focus_day_tui.app import FocusDayApp
from tests.bodies import ANSWERED, STATUS_DAY, status_failed
from tests.conftest import API_URL, FakeApi, settle
from tests.test_status import ask, open_status, shown, visible

MakeApp = Callable[..., FocusDayApp]

NO_MATCH = "No issue matches"
TRUNCATED = (
    "No issue matches among the newest 100 issues; older issues are not searched"
)
STORE_DOWN = "The saved plans could not be read. Try again later."


def _raise(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


@dataclass(frozen=True)
class Case:
    answer: httpx.Response | Callable[[httpx.Request], httpx.Response]
    expected: list[str]
    fields: dict[str, str] = field(default_factory=dict)
    absent: list[str] = field(default_factory=list)


CASES = {
    "404 no match": Case(
        httpx.Response(404, json=status_failed("find_issue", "not_found", NO_MATCH)),
        [
            "No issue matches.",
            "Check the spelling, or search by ID with id:<issue id>.",
        ],
    ),
    "404 no match, list truncated": Case(
        httpx.Response(404, json=status_failed("find_issue", "not_found", TRUNCATED)),
        # IDs are searched among the same 100 issues, so no id: hint.
        [
            f"{TRUNCATED}.",
            "Check the spelling. Older issues cannot be found here, by title or by ID.",
        ],
        absent=["id:<issue id>"],
    ),
    "422 invalid_input with details": Case(
        httpx.Response(
            422,
            json=status_failed(
                "find_issue",
                "invalid_input",
                "The request is invalid",
                details=[
                    {"field": "title", "message": "must not be blank"},
                    {"field": "day", "message": "not a real date"},
                    {"field": "extra", "message": "unknown parameter"},
                ],
            ),
        ),
        ["extra: unknown parameter", "Fix these and submit again."],
        {"#error-query": "must not be blank", "#error-status-day": "not a real date"},
    ),
    "403 tracker access_denied": Case(
        httpx.Response(
            403,
            json=status_failed("find_issue", "access_denied", "Access denied"),
        ),
        [
            "The issue tracker denied access.",
            "Ask the account owner to check permissions.",
        ],
    ),
    "503 tracker not configured": Case(
        httpx.Response(
            503,
            json=status_failed(
                "find_issue", "service_not_configured", "Not configured"
            ),
        ),
        [
            "The issue tracker is not configured.",
            "Ask the operator to re-authorize or configure it.",
        ],
    ),
    "502 tracker down, retryable": Case(
        httpx.Response(
            502,
            json=status_failed(
                "find_issue",
                "provider_error",
                "The issue tracker is currently unavailable",
                retryable=True,
            ),
        ),
        ["The issue tracker is currently unavailable.", "Try again in a minute."],
    ),
    "502 unexpected tracker failure, not retryable": Case(
        httpx.Response(
            502,
            json=status_failed(
                "find_issue",
                "provider_error",
                "The issue tracker returned an unexpected error",
            ),
            headers={"X-Trace-ID": "trace-502"},
        ),
        [
            "The issue tracker returned an unexpected error.",
            "If it keeps happening, report it with trace ID trace-502.",
        ],
        absent=["Try again"],
    ),
    "500 read_plan, with trace ID": Case(
        httpx.Response(
            500,
            json=status_failed(
                "read_plan", "internal_error", STORE_DOWN, retryable=True
            ),
            headers={"X-Trace-ID": "trace-123"},
        ),
        # The API's message already says to try again; it is not repeated.
        [STORE_DOWN, "If it keeps happening, report it with trace ID trace-123."],
        absent=["Try again in a minute."],
    ),
    "500 read_plan, no trace ID": Case(
        httpx.Response(
            500,
            json=status_failed(
                "read_plan", "internal_error", STORE_DOWN, retryable=True
            ),
        ),
        [STORE_DOWN],
        absent=["trace ID", "Try again in a minute."],
    ),
    "connection refused": Case(
        _raise(httpx.ConnectError("refused")),
        [f"Cannot reach the service at {API_URL}. Is it running?"],
    ),
    "timeout": Case(
        _raise(httpx.ReadTimeout("slow")),
        # Nothing was written, so unlike focus-day there is nothing to check.
        [
            "The service did not answer within 5s.",
            "Asking again is safe: this only reads.",
        ],
        absent=["check before retrying"],
    ),
    "200 of an unknown shape": Case(
        httpx.Response(200, json={"status": "maybe"}),
        [
            "The service returned an unexpected response (HTTP 200).",
            "If it keeps happening, report it with the time it happened.",
        ],
    ),
    "500 that is not JSON": Case(
        httpx.Response(500, text="oops", headers={"X-Trace-ID": "trace-500"}),
        [
            "The service returned an unexpected response (HTTP 500).",
            "If it keeps happening, report it with trace ID trace-500.",
        ],
    ),
}


@pytest.mark.parametrize("case", CASES.values(), ids=list(CASES))
async def test_error_then_ask_again(
    make_app: MakeApp, api: FakeApi, case: Case
) -> None:
    api.responses.append(case.answer)
    api.reply(200, ANSWERED)
    app = make_app(today=date.fromisoformat(STATUS_DAY))
    async with app.run_test(size=(120, 40)) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        message = shown(app, "#status-messages")
        for line in case.expected:
            assert line in message, message
        for line in case.absent:
            assert line not in message, message
        for selector, text in case.fields.items():
            assert shown(app, selector) == text
        assert "Traceback" not in message
        assert not visible(app, "#result")

        await ask(pilot, "login")
        assert shown(app, "#card-title") == "Login page"
        assert not visible(app, "#status-messages")
        for selector in case.fields:
            assert not visible(app, selector)
    assert len(api.status_queries) == 2


async def test_an_error_after_an_answer_clears_the_card(
    make_app: MakeApp, api: FakeApi
) -> None:
    api.reply(200, ANSWERED)
    api.reply(404, status_failed("find_issue", "not_found", NO_MATCH))
    app = make_app(today=date.fromisoformat(STATUS_DAY))
    async with app.run_test(size=(120, 40)) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert visible(app, "#result")
        app.screen.query_one("#query", Input).value = "nothing"
        await pilot.press("enter")
        await settle(pilot)
        assert "No issue matches." in shown(app, "#status-messages")
        assert not visible(app, "#result")
        assert not visible(app, "#summary")

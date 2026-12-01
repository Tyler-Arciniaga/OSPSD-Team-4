"""Reconnect prompts: a 409 `reconnect_required` shows a banner, and a 412
for a missing Trello list opens Choose list, from any screen (#115).

Bodies follow product/docs/ERRORS.md: `details` of a 409 is an object naming
the provider; that of the 412 is a list with a `list_id` field.
"""

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.choose_list_screen import ChooseListScreen
from focus_day_tui.connections_screen import ConnectionsScreen
from focus_day_tui.reconnect_banner import ReconnectBanner
from focus_day_tui.status_screen import StatusScreen
from tests.bodies import DAY, PROPOSED, failed, status_failed
from tests.conftest import FakeApi, screen_of, settle
from tests.fake_connections import (
    AUTHORIZE_URL,
    FakeConnections,
    calls,
    error_body,
)
from tests.screens import screen_text, until, until_text
from tests.test_focus_day import book, fill, submit
from tests.test_status import ask, open_status

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 50)
NEVER = 10**9  # polls until a fake provider connects: it does not

CALENDAR = {"provider": "google_calendar", "reason": "revoked"}
MISSING_LIST = [{"field": "list_id", "message": "Choose a Trello list first"}]


def calendar_409() -> dict[str, Any]:
    return failed(
        "create_events",
        "reconnect_required",
        "Connect google_calendar again, then retry.",
        details=CALENDAR,
    )


def validate_failed(code: str, details: object) -> dict[str, Any]:
    """A focus-day body whose first step, `validate`, failed."""
    error = {
        "code": code,
        "message": "Choose a Trello list first",
        "details": details,
        "step": "validate",
        "retryable": False,
        "may_have_applied": False,
    }
    return {
        "status": "failed",
        "steps": [{"name": "validate", "status": "failed", "error": error}],
        "plan": None,
        "created": {},
        "doc": None,
        "failed_step": "validate",
        "error": error,
    }


def banner(app: FocusDayApp) -> ReconnectBanner:
    return app.screen.query_one(ReconnectBanner)


def recording_browser() -> tuple[list[str], Callable[[str], object]]:
    opened: list[str] = []

    async def open_browser(url: str) -> bool:
        opened.append(url)
        return True

    return opened, open_browser


def status_of(app: FocusDayApp, provider: str) -> str:
    return str(app.screen.query_one(f"#status-{provider}").render())


# 409 reconnect_required


async def test_a_409_on_confirm_shows_the_banner_and_keeps_the_form(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections(polls_until_connected=NEVER).install(api)
    api.reply(200, PROPOSED)
    api.reply(409, calendar_409())
    opened, open_browser = recording_browser()
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        fill(app, window_start="09:00", window_end="17:00", block_minutes="60")
        await submit(pilot)
        before = screen_of(app).form_values()
        assert not banner(app).display

        await book(pilot)

        assert banner(app).display
        assert "Google Calendar needs reconnecting" in screen_text(app)
        assert "Press Reconnect, then try again." in screen_text(app)
        assert screen_of(app).form_values() == before
        assert before.day == DAY

        await pilot.click(".reconnect-button")
        await until(pilot, lambda: isinstance(app.screen, ConnectionsScreen))
        await until(
            pilot,
            lambda: len(calls(api, "POST", "/v1/connections/google_calendar")) == 1,
        )
        await until_text(pilot, app, "Open this address to connect Google Calendar")
        assert opened == [AUTHORIZE_URL]


async def test_after_reconnecting_the_form_is_as_it_was_and_submit_works_again(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections(polls_until_connected=1).install(api)
    fake.needs_reconnecting("google_calendar")
    api.reply(200, PROPOSED)
    api.reply(409, calendar_409())
    api.reply(200, PROPOSED)
    _, open_browser = recording_browser()
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        fill(app, block_minutes="60")
        await submit(pilot)
        await book(pilot)
        await pilot.click(".reconnect-button")
        await until(
            pilot,
            lambda: (
                isinstance(app.screen, ConnectionsScreen)
                and status_of(app, "google_calendar") == "Connected"
            ),
        )

        await pilot.press("escape", "f")
        await settle(pilot)
        assert isinstance(app.screen, FocusDayScreen)
        assert screen_of(app).form_values().block_minutes == "60"
        await submit(pilot)
    assert len(api.posts) == 3


async def test_a_409_on_status_shows_the_banner_and_reconnect_connects_trello(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections(polls_until_connected=NEVER).install(api)
    api.reply(
        409,
        status_failed(
            "find_issue",
            "reconnect_required",
            "Connect trello again, then retry.",
            details={"provider": "trello", "reason": "not_connected"},
        ),
    )
    _, open_browser = recording_browser()
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert isinstance(app.screen, StatusScreen)
        assert banner(app).display
        assert "Trello needs reconnecting" in screen_text(app)

        await pilot.click(".reconnect-button")
        await until(pilot, lambda: isinstance(app.screen, ConnectionsScreen))
        await until(
            pilot, lambda: len(calls(api, "POST", "/v1/connections/trello")) == 1
        )


async def test_choose_list_shows_the_banner_when_trello_needs_reconnecting(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections(polls_until_connected=NEVER).install(api)
    fake.needs_reconnecting("trello")  # the token was revoked since the page opened
    app = make_app(connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        app.call_later(app.choose_list)  # on the app's own task, as a screen does
        await until(pilot, lambda: isinstance(app.screen, ChooseListScreen))
        await until(pilot, lambda: app.screen.query_one("#lists").display)

        # Trello rejects the token while the list is saved.
        rejected = httpx.Response(
            409,
            json=error_body(
                "reconnect_required",
                "Connect trello again, then retry.",
                {"provider": "trello", "reason": "revoked"},
            ),
        )
        api.routes["/v1/connections/trello/settings"] = lambda request: rejected
        await pilot.press("enter")
        await until(pilot, lambda: banner(app).display)
        assert "Trello needs reconnecting" in screen_text(app)

        await pilot.click(".reconnect-button")
        await until(pilot, lambda: isinstance(app.screen, ConnectionsScreen))
        await until(
            pilot, lambda: len(calls(api, "POST", "/v1/connections/trello")) == 1
        )


# 412 for a missing Trello list


async def test_a_412_with_a_list_id_detail_opens_choose_list(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("trello")
    api.reply(412, validate_failed("precondition_failed", MISSING_LIST))
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.click("#submit")
        await until(pilot, lambda: isinstance(app.screen, ChooseListScreen))
        await until_text(pilot, app, "Team board")

        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, FocusDayScreen)
        # The list is not a form field: no stray message by an input.
        assert "Choose a Trello list, then try again." in screen_text(app)
        assert "list_id" not in screen_text(app)


async def test_a_412_on_status_with_a_list_id_detail_opens_choose_list(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("trello")
    api.reply(
        412,
        status_failed(
            "find_issue",
            "precondition_failed",
            "Choose a Trello list first",
            details=MISSING_LIST,
        ),
    )
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        await until(pilot, lambda: isinstance(app.screen, ChooseListScreen))


@pytest.mark.parametrize("details", [None, [{"field": "plan", "message": "stale"}]])
async def test_a_412_without_a_list_id_detail_does_not_open_choose_list(
    make_app: MakeApp, api: FakeApi, details: object
) -> None:
    FakeConnections().install(api)
    api.reply(412, validate_failed("precondition_failed", details))
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.click("#submit")
        await settle(pilot)
        assert isinstance(app.screen, FocusDayScreen)

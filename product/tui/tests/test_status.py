"""The Status screen in the app (#102): input, answers, responsiveness, layout.

The API is faked with `httpx.MockTransport`; today is 2026-11-20 and the
display zone America/New_York, as in the product's issue-status tests.
"""

import asyncio
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Input, OptionList

from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.status_query import DAY_FORMAT, EMPTY_ID, EMPTY_QUERY, NOT_A_DAY
from focus_day_tui.status_screen import StatusScreen
from tests.bodies import AMBIGUOUS, ANSWERED, NO_PLAN, STATUS_DAY, answered
from tests.conftest import FakeApi, settle

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 40)


@pytest.fixture
def make_status_app(make_app: MakeApp) -> MakeApp:
    def make(**overrides: object) -> FocusDayApp:
        return make_app(**{"today": date.fromisoformat(STATUS_DAY), **overrides})

    return make


def screen(app: FocusDayApp) -> StatusScreen:
    assert isinstance(app.screen, StatusScreen)
    return app.screen


def widget(app: FocusDayApp, selector: str) -> Widget:
    return screen(app).query_one(selector)


def shown(app: FocusDayApp, selector: str) -> str:
    return str(widget(app, selector).render())


def visible(app: FocusDayApp, selector: str) -> bool:
    return widget(app, selector).display


async def open_status(pilot: Pilot[None]) -> None:
    await settle(pilot)
    await pilot.press("escape", "s")
    await pilot.pause()


async def ask(pilot: Pilot[None], text: str, day: str = "") -> None:
    app = pilot.app
    assert isinstance(app, FocusDayApp)
    screen(app).query_one("#status-day", Input).value = day
    query = screen(app).query_one("#query", Input)
    query.value = text
    query.focus()
    await pilot.press("enter")
    await settle(pilot)


# Input


async def test_s_opens_status_and_f_goes_back_keeping_the_form(
    make_status_app: MakeApp,
) -> None:
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        app.screen.query_one("#block-minutes", Input).value = "45"
        await open_status(pilot)
        assert isinstance(app.screen, StatusScreen)
        assert app.focused is widget(app, "#query")
        await pilot.press("escape")
        keys = {
            key for key, active in app.active_bindings.items() if active.binding.show
        }
        assert {"f", "s", "q"} <= keys
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, FocusDayScreen)
        assert app.screen.query_one("#block-minutes", Input).value == "45"
        await pilot.press("escape", "s")
        await pilot.pause()
        assert isinstance(app.screen, StatusScreen)


async def test_a_title_query(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, ANSWERED)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
    assert api.status_queries == [{"title": "login"}]


async def test_an_id_query_with_a_day(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, ANSWERED)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "id: card-a", day="2026-11-20")
    assert api.status_queries == [{"issue_id": "card-a", "day": "2026-11-20"}]


@pytest.mark.parametrize(
    ("text", "day", "selector", "message"),
    [
        ("", "", "#error-query", EMPTY_QUERY),
        ("id:", "", "#error-query", EMPTY_ID),
        ("login", "20-11-2026", "#error-status-day", DAY_FORMAT),
        ("login", "2026-02-30", "#error-status-day", NOT_A_DAY),
    ],
)
async def test_form_problems_send_nothing(
    make_status_app: MakeApp,
    api: FakeApi,
    text: str,
    day: str,
    selector: str,
    message: str,
) -> None:
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, text, day=day)
        assert shown(app, selector) == message
        assert visible(app, selector)
    assert api.status_queries == []


# Answers


async def test_an_answered_card(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, ANSWERED)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert shown(app, "#card-title") == "Login page"
        assert shown(app, "#card-id") == "card-c"
        assert shown(app, "#badge") == "● Scheduled"
        assert widget(app, "#badge").has_class("badge-scheduled")
        rows = shown(app, "#card-rows")
        assert "Owner      tyler" in rows
        assert "today · 09:00–09:23 (23 min)" in rows
        assert "25% left" in rows
        assert not visible(app, "#callout")
        assert shown(app, "#summary") == (
            "Owned by tyler. Scheduled today 09:00–09:23. 25% left."
        )
        assert visible(app, "#status-timeline")
        drawn = shown(app, "#status-timeline")
        assert "09:00–09:23 Login page" in drawn and "this issue" in drawn


async def test_a_passed_block_shows_the_warning(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    api.reply(200, answered(passed_without_report=True))
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert shown(app, "#badge") == "⚠ Block passed, no report"
        assert widget(app, "#badge").has_class("badge-overdue")
        assert visible(app, "#callout")
        assert shown(app, "#callout") == (
            "Its block today ended at 09:23 with no progress report."
        )


async def test_no_block_no_timeline(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, answered(scheduled=None))
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert visible(app, "#card")
        assert not visible(app, "#status-timeline")


async def test_no_approved_plan(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, NO_PLAN)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "settings")
        assert shown(app, "#card-title") == "Settings page"
        assert shown(app, "#card-id") == "card-s"
        assert shown(app, "#badge") == "◌ Not planned"
        assert "No approved plan includes this issue yet." in shown(app, "#card-rows")
        assert not visible(app, "#status-timeline")
        assert not visible(app, "#callout")


async def test_ambiguous_then_pick_one(make_status_app: MakeApp, api: FakeApi) -> None:
    api.reply(200, AMBIGUOUS)
    api.reply(
        200, answered(issue={"issue_id": "card-r", "title": "Login page redesign"})
    )
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert shown(app, "#matches-header") == '3 issues match "login". Pick one:'
        options = screen(app).query_one("#matches", OptionList)
        assert app.focused is options
        prompts = [
            str(options.get_option_at_index(i).prompt)
            for i in range(options.option_count)
        ]
        assert prompts == [
            "Login page  (card-c)",
            "Login page redesign  (card-r)",
            "Login page tests  (card-t)",
        ]
        assert not visible(app, "#result")
        await pilot.press("down", "enter")
        await settle(pilot)
        assert shown(app, "#card-title") == "Login page redesign"
        assert not visible(app, "#matches")
        assert screen(app).query_one("#query", Input).value == "login"
    assert api.status_queries == [{"title": "login"}, {"issue_id": "card-r"}]


async def test_esc_in_the_list_goes_back_to_the_query(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    api.reply(200, AMBIGUOUS)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        await pilot.press("escape")
        await pilot.pause()
        query = screen(app).query_one("#query", Input)
        assert app.focused is query
        assert query.value == "login"
    assert len(api.status_queries) == 1


async def test_long_titles_fit_80_columns(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    api.reply(
        200,
        {
            "status": "ambiguous",
            "matches": [
                {"issue_id": "6afbc544721ea7f145ad1445", "title": "Login " * 30},
                {"issue_id": "6afbc54ac1bb3fbab0aa7860", "title": "Login page"},
            ],
        },
    )
    app = make_status_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        options = screen(app).query_one("#matches", OptionList)
        first = str(options.get_option_at_index(0).prompt)
        assert first.endswith("…  (6afbc544721ea7f145ad1445)")
        assert len(first) <= options.content_size.width
        assert options.max_scroll_x == 0


# Responsiveness


class Gate:
    """A handler that answers only once released."""

    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        self.release = asyncio.Event()
        self.answered = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        await self.release.wait()
        self.answered = True
        return self.response


async def test_esc_stops_waiting_and_a_late_answer_is_not_drawn(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    gate = Gate(httpx.Response(200, json=ANSWERED))
    api.responses.append(gate)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        screen(app).query_one("#query", Input).value = "login"
        await pilot.press("enter")
        await pilot.pause()
        assert visible(app, "#status-loading")
        assert shown(app, "#status-loading-text") == 'Looking up "login"…'
        await pilot.press("escape")
        await pilot.pause()
        assert shown(app, "#status-messages") == "Stopped waiting."
        assert not visible(app, "#status-loading")
        gate.release.set()
        await settle(pilot)
        assert not visible(app, "#result")
        assert shown(app, "#status-messages") == "Stopped waiting."
        await pilot.press("q")
    assert not app.is_running


async def test_a_new_question_replaces_one_in_flight(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    first = Gate(httpx.Response(200, json=ANSWERED))
    api.responses.append(first)
    api.reply(200, NO_PLAN)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        query = screen(app).query_one("#query", Input)
        query.value = "login"
        await pilot.press("enter")
        await pilot.pause()
        query.value = "settings"
        await pilot.press("enter")
        await settle(pilot)
        assert shown(app, "#card-title") == "Settings page"
        first.release.set()
        await settle(pilot)
        assert shown(app, "#card-title") == "Settings page"


async def test_a_new_question_clears_the_old_answer(
    make_status_app: MakeApp, api: FakeApi
) -> None:
    api.reply(200, ANSWERED)
    gate = Gate(httpx.Response(200, json=NO_PLAN))
    api.responses.append(gate)
    app = make_status_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        assert visible(app, "#result")
        screen(app).query_one("#query", Input).value = "settings"
        await pilot.press("enter")
        await pilot.pause()
        assert visible(app, "#status-loading")
        assert not visible(app, "#result")
        assert not visible(app, "#summary")
        gate.release.set()
        await settle(pilot)


# Layout

SRC = Path(__file__).parents[1] / "src" / "focus_day_tui"


def test_each_badge_has_a_style() -> None:
    css = (SRC / "app.tcss").read_text()
    for kind in ("scheduled", "overdue", "unscheduled", "unplanned"):
        assert f".badge-{kind}" in css


def test_no_hex_colors_in_the_screen() -> None:
    assert not re.search(r"#[0-9a-fA-F]{6}\b", (SRC / "status_screen.py").read_text())


def inside(app: FocusDayApp, selector: str) -> bool:
    region = widget(app, selector).region
    width, height = app.size
    return region.width > 0 and region.right <= width and region.bottom <= height - 1


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_the_card_fits(
    make_status_app: MakeApp, api: FakeApi, size: tuple[int, int]
) -> None:
    api.reply(200, answered(passed_without_report=True))
    app = make_status_app()
    async with app.run_test(size=size) as pilot:
        await open_status(pilot)
        await ask(pilot, "login")
        for selector in ("#card-title", "#card-id", "#badge", "#card-rows", "#callout"):
            assert inside(app, selector), selector
        assert widget(app, "#answer").max_scroll_x == 0
        card = widget(app, "#card").region
        drawn = widget(app, "#status-timeline").region
        if size[0] >= 100:
            assert drawn.x >= card.right and drawn.y == card.y  # beside
        else:
            assert drawn.y >= card.bottom  # under

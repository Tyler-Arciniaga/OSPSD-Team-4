"""Another account signs in: nothing of the previous one's work stays (#108).

The screens hold one account's work: a proposal `b` would book, a run `r`
would replay, answers on screen. After Sign out, or when the session ends
and someone else signs in, none of it may be booked, replayed or read by the
next account. Signing in again as the same account keeps it.
"""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
from textual.pilot import Pilot
from textual.widgets import Input

from focus_day_tui.agent_screen import AgentScreen
from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.client import SESSION_ENDED
from focus_day_tui.signin_screen import SignInScreen
from focus_day_tui.state import LastRun, LocalStateStore
from focus_day_tui.status_screen import StatusScreen
from tests.bodies import ANSWERED, DAY, DOC_PREVIEW, OK, PARTIAL, PROPOSED
from tests.conftest import USER_ID, FakeApi, settle
from tests.fake_auth import FakeAuth

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 50)
OTHER = "bbbbbbbb-0000-4000-8000-00000000000b"


def bindings(app: FocusDayApp) -> set[str]:
    return {b.binding.action for b in app.active_bindings.values()}


def focus_day_posts(api: FakeApi) -> list[dict[str, object]]:
    return [
        json.loads(request.content)
        for request in api.requests
        if request.url.path == "/v1/focus-day"
    ]


async def propose(pilot: Pilot[None]) -> FocusDayScreen:
    app = pilot.app
    screen = app.screen
    assert isinstance(screen, FocusDayScreen)
    screen.query_one("#block-minutes", Input).value = "60"
    await pilot.click("#submit")
    await settle(pilot)
    assert screen.proposal is not None
    return screen


async def sign_in_through_the_screen(pilot: Pilot[None]) -> None:
    while not isinstance(pilot.app.screen, SignInScreen):
        await pilot.pause()
    await pilot.pause()  # let it compose before clicking
    await pilot.click("#sign-in-button")
    await settle(pilot)


def session_ends(app: FocusDayApp) -> None:
    """What the client does when the API ends the session mid-run."""
    app.client.forget()
    app.request_sign_in(SESSION_ENDED)


# A proposal


async def test_after_sign_out_the_next_account_cannot_book_the_proposal(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth(user_id=OTHER, display_name="Sam").install(api)
    api.reply(200, PROPOSED)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        screen = await propose(pilot)
        assert "book" in bindings(app)  # control
        assert str(screen.query_one("#doc-preview").render())

        app.action_sign_out()
        await sign_in_through_the_screen(pilot)

        assert app.screen is screen
        assert app.account == OTHER
        assert screen.proposal is None
        assert "book" not in bindings(app)
        assert str(screen.query_one("#steps").render()) == ""
        assert str(screen.query_one("#doc-preview").render()) == ""
        assert "fix auth bug" not in str(screen.query_one("#timeline").render())
        await pilot.press("b")
        await settle(pilot)
        # The form keeps what was typed.
        assert screen.query_one("#block-minutes", Input).value == "60"
    assert len(focus_day_posts(api)) == 1  # the proposal only, never a confirm


async def test_after_sign_out_the_same_account_cannot_book_it_either(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth().install(api)
    api.reply(200, PROPOSED)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        screen = await propose(pilot)
        app.action_sign_out()
        await sign_in_through_the_screen(pilot)
        assert screen.proposal is None
        assert "book" not in bindings(app)


async def test_another_account_signing_in_after_the_session_ended_drops_it(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth(user_id=OTHER).install(api)
    api.reply(200, PROPOSED)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        screen = await propose(pilot)
        session_ends(app)
        await sign_in_through_the_screen(pilot)
        assert screen.proposal is None
        assert "book" not in bindings(app)


async def test_the_same_account_signing_in_after_the_session_ended_keeps_it(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth().install(api)
    api.reply(200, PROPOSED)
    api.reply(200, OK)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        screen = await propose(pilot)
        session_ends(app)
        await sign_in_through_the_screen(pilot)
        assert screen.proposal is not None
        assert "book" in bindings(app)
        await pilot.press("b")
        await settle(pilot)
    assert focus_day_posts(api)[-1]["confirm"] is True


async def test_a_request_still_running_at_sign_out_is_not_shown_after(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth(user_id=OTHER).install(api)
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        await release.wait()
        return httpx.Response(200, json=PROPOSED)

    api.routes["/v1/focus-day"] = slow
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        screen = app.screen
        assert isinstance(screen, FocusDayScreen)
        screen.query_one("#block-minutes", Input).value = "60"
        await pilot.click("#submit")
        while screen.loading_text is None:
            await pilot.pause()

        app.action_sign_out()
        # Signing in waits for the app's workers: it finishes only when the
        # running request was dropped (a timeout, not a hang, otherwise).
        async with asyncio.timeout(10):
            await sign_in_through_the_screen(pilot)
        release.set()
        await settle(pilot)

        assert screen.loading_text is None
        assert screen.proposal is None
        assert "book" not in bindings(app)


# A run to retry


def save_run(state_dir: Path, user_id: str) -> None:
    LocalStateStore(state_dir).save_last_run(
        LastRun(
            {"day": DAY},
            PARTIAL["plan"],
            PARTIAL["created"],
            user_id=user_id,
        )
    )


async def test_a_saved_run_is_offered_only_to_the_account_that_ran_it(
    make_app: MakeApp, state_dir: Path
) -> None:
    save_run(state_dir, OTHER)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert "retry" not in bindings(app)

    save_run(state_dir, USER_ID)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert "retry" in bindings(app)  # control


async def test_a_run_saved_before_sign_in_existed_is_not_offered(
    make_app: MakeApp, state_dir: Path
) -> None:
    state_dir.mkdir(parents=True)
    (state_dir / "last-focus-day.json").write_text(
        json.dumps(
            {
                "request": {"day": DAY},
                "plan": PARTIAL["plan"],
                "created": PARTIAL["created"],
            }
        )
    )
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert "retry" not in bindings(app)


async def test_a_run_that_stopped_partway_is_saved_with_its_account(
    make_app: MakeApp, api: FakeApi, state_dir: Path
) -> None:
    api.reply(200, PROPOSED)
    api.reply(502, PARTIAL)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await propose(pilot)
        await pilot.press("b")
        await settle(pilot)
    saved = json.loads((state_dir / "last-focus-day.json").read_text())
    assert saved["user_id"] == USER_ID


async def test_after_sign_out_the_next_account_cannot_retry_the_run(
    make_app: MakeApp, api: FakeApi, state_dir: Path
) -> None:
    auth = FakeAuth(user_id=OTHER).install(api)
    save_run(state_dir, USER_ID)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert "retry" in bindings(app)  # control
        app.action_sign_out()
        await sign_in_through_the_screen(pilot)
        assert "retry" not in bindings(app)
        await pilot.press("r")
        await settle(pilot)
    assert focus_day_posts(api) == []


async def test_a_saved_run_is_offered_once_its_account_signs_in(
    make_app: MakeApp, api: FakeApi, state_dir: Path
) -> None:
    # Started signed out: the run is offered once we know whose it is.
    auth = FakeAuth().install(api)
    save_run(state_dir, USER_ID)
    app = make_app(open_browser=auth.open_browser, credentials=None)
    async with app.run_test(size=SIZE) as pilot:
        await sign_in_through_the_screen(pilot)
        assert "retry" in bindings(app)


# Answers on the Status screen


async def test_after_sign_out_the_status_answer_is_gone(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth(user_id=OTHER).install(api)
    api.reply(200, ANSWERED)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.press("escape", "s")
        await pilot.pause()
        status = app.screen
        assert isinstance(status, StatusScreen)
        query = status.query_one("#query", Input)
        query.value = "login"
        query.focus()
        await pilot.press("enter")
        await settle(pilot)
        assert status.card is not None  # control

        app.action_sign_out()
        await sign_in_through_the_screen(pilot)

        back: object = app.screen
        assert back is status
        assert status.card is None
        assert not status.query_one("#result").display


async def test_after_sign_out_the_agent_document_preview_is_gone(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth(user_id=OTHER).install(api)
    api.reply(
        200,
        {
            "answer": "Review the focus day.",
            "proposal": {
                "day": DAY,
                "plan": PROPOSED["plan"],
                "approval_id": PROPOSED["approval_id"],
                "doc_preview": DOC_PREVIEW,
            },
        },
    )
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.press("escape", "a")
        await settle(pilot)
        screen = app.screen
        assert isinstance(screen, AgentScreen)
        await pilot.click("#agent-resume")
        await settle(pilot)
        preview = screen.query_one("#agent-doc-preview")
        assert str(preview.render()) == DOC_PREVIEW
        assert screen.pending is not None

        app.action_sign_out()
        await sign_in_through_the_screen(pilot)
        assert app.account == OTHER
        assert screen.pending is None
        assert str(preview.render()) == ""

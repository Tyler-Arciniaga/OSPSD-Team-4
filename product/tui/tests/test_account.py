"""The Account screen, and who the Focus day form plans as (#115).

`/v1/me` is faked (`tests/fake_connections.py`). Rename, delete and the
403 `reauthentication_required` retry are those of ERRORS.md and #110.
"""

import json
from collections.abc import Callable

import httpx
from textual.pilot import Pilot
from textual.widgets import Button, Input

from focus_day_tui.account_screen import AccountScreen
from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.signin_screen import SignInScreen
from tests.bodies import OK
from tests.bodies import PROPOSED as PROPOSAL
from tests.conftest import DISPLAY_NAME, FakeApi, screen_of, settle, text
from tests.fake_auth import FakeAuth
from tests.fake_connections import FakeConnections, calls, error_body
from tests.screens import check_snapshot, screen_text
from tests.test_account_switch import sign_in_through_the_screen
from tests.test_focus_day import add_busy, fill, submit_and_book

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 40)
NEW_NAME = "Tyler Arciniaga"


def account(app: FocusDayApp) -> AccountScreen:
    assert isinstance(app.screen, AccountScreen)
    return app.screen


def shown(app: FocusDayApp, selector: str) -> str:
    return str(account(app).query_one(selector).render())


async def open_account(pilot: Pilot[None]) -> None:
    await settle(pilot)
    await pilot.press("escape", "a")
    await settle(pilot)
    assert isinstance(pilot.app.screen, AccountScreen)


async def rename(pilot: Pilot[None], name: str) -> None:
    pilot.app.screen.query_one("#rename", Input).value = name
    await pilot.click("#rename-button")
    await settle(pilot)
    # A button ignores a click while its press effect shows (0.2 s).
    await pilot.pause(0.25)


def delete_button(app: FocusDayApp) -> Button:
    return account(app).query_one("#delete-account", Button)


# The screen


async def test_the_account_screen_shows_the_name_from_the_api(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections(display_name="Tyler from the API").install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        assert shown(app, "#account-name") == "Tyler from the API"
        assert "Sign out everywhere" in screen_text(app)


async def test_the_sign_out_buttons_sign_out(make_app: MakeApp, api: FakeApi) -> None:
    FakeConnections().install(api)
    auth = FakeAuth().install(api)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        await pilot.click("#sign-out-all")
        await settle(pilot)
        assert len(auth.logout_alls) == 1
        assert isinstance(app.screen, SignInScreen)
        assert app.client.credential is None


# Rename


async def test_rename_sends_the_new_name_and_every_header_updates(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        assert f"Signed in as {DISPLAY_NAME}" in screen_text(app)
        await rename(pilot, NEW_NAME)

        (patch,) = calls(api, "PATCH", "/v1/me")
        assert json.loads(patch.content) == {"display_name": NEW_NAME}
        assert shown(app, "#account-name") == NEW_NAME
        assert f"Signed in as {NEW_NAME}" in screen_text(app)
        assert DISPLAY_NAME not in screen_text(app)
        assert account(app).query_one("#rename", Input).value == ""

        await pilot.press("escape", "f")
        await settle(pilot)
        assert f"Signed in as {NEW_NAME}" in screen_text(app)
        assert text(app, "#planning-as") == f"Planning as {NEW_NAME}"
    # The stored sign-in carries it too, so a restart shows it.
    stored = app.client.credentials.load()
    assert stored is not None
    assert stored.display_name == NEW_NAME


async def test_a_422_on_rename_shows_the_validation_message_inline(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections().install(api)
    fake.rename_answers.append(
        httpx.Response(
            422,
            json=error_body(
                "invalid_input",
                "The request is invalid",
                [{"field": "display_name", "message": "Use 1 to 60 characters"}],
            ),
        )
    )
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        await rename(pilot, "x" * 61)

        assert shown(app, "#error-rename") == "Use 1 to 60 characters"
        assert shown(app, "#account-name") == DISPLAY_NAME
        assert f"Signed in as {DISPLAY_NAME}" in screen_text(app)

        await rename(pilot, NEW_NAME)  # the error clears, and the next try works
        assert shown(app, "#error-rename") == ""
        assert shown(app, "#account-name") == NEW_NAME


async def test_a_blank_name_is_not_sent(make_app: MakeApp, api: FakeApi) -> None:
    FakeConnections().install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        await rename(pilot, "   ")
        assert shown(app, "#error-rename") == "Enter a display name."
        assert calls(api, "PATCH", "/v1/me") == []


async def test_a_403_reauthentication_on_rename_signs_in_then_retries_once(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections().install(api)
    fake.rename_answers.append(
        httpx.Response(
            403,
            json=error_body("reauthentication_required", "Sign in again to do this."),
        )
    )
    auth = FakeAuth().install(api)
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        app.screen.query_one("#rename", Input).value = NEW_NAME
        await pilot.click("#rename-button")
        await sign_in_through_the_screen(pilot)

        assert len(auth.token_requests) == 1  # the fake sign-in ran
        patches = calls(api, "PATCH", "/v1/me")
        assert len(patches) == 2  # refused, then retried once
        assert [json.loads(p.content) for p in patches] == [
            {"display_name": NEW_NAME}
        ] * 2
        assert (
            patches[0].headers["Authorization"] != patches[1].headers["Authorization"]
        )
        assert isinstance(app.screen, AccountScreen)
        assert shown(app, "#account-name") == NEW_NAME
        assert f"Signed in as {NEW_NAME}" in screen_text(app)


# Delete account


async def test_delete_account_waits_for_the_typed_name_then_signs_out(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_account(pilot)
        typed = account(app).query_one("#delete-confirm", Input)
        assert delete_button(app).disabled

        typed.value = DISPLAY_NAME[:-1]
        await pilot.pause()
        assert delete_button(app).disabled
        typed.value = DISPLAY_NAME.lower()  # exactly: case counts
        await pilot.pause()
        assert delete_button(app).disabled
        await pilot.click(delete_button(app))  # a disabled button sends nothing
        await settle(pilot)
        assert calls(api, "DELETE", "/v1/me") == []

        typed.value = DISPLAY_NAME
        await pilot.pause()
        assert not delete_button(app).disabled
        await pilot.click("#delete-account")
        await settle(pilot)

        (delete,) = calls(api, "DELETE", "/v1/me")
        assert json.loads(delete.content) == {"confirm": True}
        assert app.client.credentials.load() is None  # the credential store is empty
        assert app.client.credential is None
        assert isinstance(app.screen, SignInScreen)
        assert "Your account was deleted." in screen_text(app)


# The Focus day form


async def test_the_form_has_no_assignee_and_says_who_it_plans_as(
    make_app: MakeApp, api: FakeApi
) -> None:
    api.reply(200, PROPOSAL)
    api.reply(200, OK)
    app = make_app()
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        screen = screen_of(app)
        assert isinstance(screen, FocusDayScreen)
        assert text(app, "#planning-as") == f"Planning as {DISPLAY_NAME}"
        assert list(screen.query("#assignee")) == []
        assert "Assignee" not in screen_text(app)
        assert {str(label.render()) for label in screen.query(".field-label")} == {
            "Day",
            "Window",
            "Block min",
            "Time zone",
        }

        fill(app, window_start="09:00", window_end="17:00", block_minutes="90")
        await add_busy(pilot, "12:00", "13:00")
        await submit_and_book(pilot)
        assert "Your focus day is booked." in text(app, "#messages")
        check_snapshot(app, "focus-day.svg")

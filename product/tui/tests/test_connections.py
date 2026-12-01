"""The Connections screen: rows, connect, choose list, disconnect (#115).

The API's connection endpoints are faked (`tests/fake_connections.py`).
Snapshots of the three states are in docs/connections-*.svg.
"""

import asyncio
import logging
import webbrowser
from collections.abc import Callable

import httpx
import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, OptionList

from focus_day_tui.app import FocusDayApp
from focus_day_tui.choose_list_screen import ChooseListScreen
from focus_day_tui.confirm_disconnect import ConfirmDisconnect
from focus_day_tui.connections_screen import ConnectionsScreen
from focus_day_tui.messages import (
    DISCONNECT_PLANS_GONE,
    DISCONNECT_PLANS_STAY,
)
from tests.conftest import FakeApi, settle
from tests.fake_connections import (
    AUTHORIZE_URL,
    REVOKE_URL,
    STATE,
    FakeConnections,
    calls,
)
from tests.screens import check_snapshot, screen_text, until, until_text

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 40)
NEVER = 10**9  # polls until a fake provider connects: it does not


def connections(app: FocusDayApp) -> ConnectionsScreen:
    assert isinstance(app.screen, ConnectionsScreen)
    return app.screen


async def open_connections(pilot: Pilot[None]) -> None:
    await settle(pilot)
    await pilot.press("escape", "n")
    await settle(pilot)
    assert isinstance(pilot.app.screen, ConnectionsScreen)


def shown(app: FocusDayApp, selector: str) -> str:
    return str(connections(app).query_one(selector).render())


def visible(app: FocusDayApp, selector: str) -> bool:
    return connections(app).query_one(selector).display


def recording_browser() -> tuple[list[str], Callable[[str], object]]:
    opened: list[str] = []

    async def open_browser(url: str) -> bool:
        opened.append(url)
        return True

    return opened, open_browser


async def test_the_tabs_switch_between_every_screen_and_keep_the_form(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        app.screen.query_one("#block-minutes", Input).value = "45"
        names = []
        for keys in (
            "escape,n",
            "escape,u",
            "escape,a",
            "escape,s",
            "escape,n",
            "escape,f",
        ):
            await pilot.press(*keys.split(","))
            await settle(pilot)
            names.append(type(app.screen).__name__)
        assert names == [
            "ConnectionsScreen",
            "AccountScreen",
            "AgentScreen",
            "StatusScreen",
            "ConnectionsScreen",
            "FocusDayScreen",
        ]
        assert len(app.screen_stack) == 1
        assert app.screen.query_one("#block-minutes", Input).value == "45"


# The three states, as snapshots


async def test_all_connected_shows_labels_and_the_trello_list(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections().install(api)
    fake.connected("trello", "l2")
    fake.connected("google_calendar")
    fake.connected("dropbox")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        assert shown(app, "#status-trello") == "Connected"
        assert shown(app, "#detail-trello") == "@tyler · Team board / Doing"
        assert shown(app, "#detail-google_calendar") == "tyler@example.com"
        assert shown(app, "#detail-dropbox") == "tyler@dropbox.example"
        assert [
            visible(app, f"#connect-{p}")
            for p in ("trello", "google_calendar", "dropbox")
        ] == [False, False, False]
        assert visible(app, "#disconnect-trello")
        assert visible(app, "#pick-list")
        check_snapshot(app, "connections-connected.svg")


async def test_one_needing_reconnect_offers_reconnect(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections().install(api)
    fake.connected("trello", "l1")
    fake.needs_reconnecting("google_calendar")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        assert shown(app, "#status-google_calendar") == "Needs reconnecting"
        assert shown(app, "#detail-google_calendar") == "tyler@example.com"
        button = connections(app).query_one("#connect-google_calendar", Button)
        assert button.display
        assert str(button.label) == "Reconnect"
        assert visible(app, "#disconnect-google_calendar")
        assert shown(app, "#status-dropbox") == "Not connected"
        assert str(connections(app).query_one("#connect-dropbox", Button).label) == (
            "Connect"
        )
        assert shown(app, "#detail-trello") == "@tyler · Team board / To do"
        check_snapshot(app, "connections-reconnect.svg")


async def test_none_connected_offers_connect(make_app: MakeApp, api: FakeApi) -> None:
    FakeConnections().install(api)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        for provider in ("trello", "google_calendar", "dropbox"):
            assert shown(app, f"#status-{provider}") == "Not connected"
            assert shown(app, f"#detail-{provider}") == ""
            assert visible(app, f"#connect-{provider}")
            assert not visible(app, f"#disconnect-{provider}")
        assert not visible(app, "#pick-list")
        check_snapshot(app, "connections-none.svg")


async def test_a_trello_connection_with_no_list_says_so(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("trello")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        assert shown(app, "#detail-trello") == "@tyler · List not chosen"


# Connect


async def test_connect_opens_the_url_shows_it_and_stops_polling_when_connected(
    make_app: MakeApp, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeConnections(polls_until_connected=NEVER).install(api)
    opened: list[str] = []

    def fake_open(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", fake_open)
    app = make_app(connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#connect-google_calendar")
        await until_text(pilot, app, "Open this address to connect Google Calendar")

        assert opened == [AUTHORIZE_URL]
        assert AUTHORIZE_URL in shown(app, "#connect-url")
        assert len(calls(api, "POST", "/v1/connections/google_calendar")) == 1
        assert "Waiting for you to finish in the browser" in shown(app, "#connect-text")
        await until(pilot, lambda: len(calls(api, "GET", "/v1/connections")) >= 4)

        fake.polls_until_connected = 0  # the person finished in the browser
        await until(pilot, lambda: shown(app, "#status-google_calendar") == "Connected")
        assert shown(app, "#detail-google_calendar") == "tyler@example.com"
        assert not visible(app, "#connect-waiting")
        assert not visible(app, "#connect-url")

        await settle(pilot)
        polls = len(calls(api, "GET", "/v1/connections"))
        await asyncio.sleep(0.3)  # six intervals
        assert len(calls(api, "GET", "/v1/connections")) == polls


async def test_connect_times_out_with_not_connected_and_stops_polling(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections(polls_until_connected=NEVER).install(api)
    _, open_browser = recording_browser()
    app = make_app(
        open_browser=open_browser, connect_poll_interval=0.05, connect_timeout=0.3
    )
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#connect-dropbox")
        await until_text(pilot, app, "Not connected. Try again.")
        await settle(pilot)

        assert shown(app, "#status-dropbox") == "Not connected"
        assert visible(app, "#cancel-connect")
        polls = len(calls(api, "GET", "/v1/connections"))
        await asyncio.sleep(0.3)
        assert len(calls(api, "GET", "/v1/connections")) == polls

        await pilot.click("#cancel-connect")
        await pilot.pause()
        assert "Not connected. Try again." not in screen_text(app)


async def test_escape_cancels_a_connect_and_polling_stops(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections(polls_until_connected=NEVER).install(api)
    _, open_browser = recording_browser()
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#connect-dropbox")
        await until(pilot, lambda: len(calls(api, "GET", "/v1/connections")) >= 3)
        await pilot.press("escape")
        await settle(pilot)

        assert not visible(app, "#connect-waiting")
        polls = len(calls(api, "GET", "/v1/connections"))
        await asyncio.sleep(0.3)
        assert len(calls(api, "GET", "/v1/connections")) == polls


# Choose list


async def test_after_trello_connects_choose_list_opens_and_saves_the_choice(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections(polls_until_connected=1).install(api)
    _, open_browser = recording_browser()
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#connect-trello")
        await until(pilot, lambda: isinstance(app.screen, ChooseListScreen))
        await until(pilot, lambda: app.screen.query_one("#lists").display)

        text = screen_text(app)
        assert text.index("Team board") < text.index("To do") < text.index("Doing")
        assert text.index("Doing") < text.index("Side project") < text.index("Backlog")
        lists = app.screen.query_one("#lists", OptionList)
        assert lists.highlighted == 1  # the first list, not a board's name

        await pilot.press("down", "enter")  # Doing
        await until(pilot, lambda: isinstance(app.screen, ConnectionsScreen))
        await settle(pilot)

        (put,) = calls(api, "PUT", "/v1/connections/trello/settings")
        assert put.content == b'{"list_id":"l2"}'
        assert shown(app, "#detail-trello") == "@tyler · Team board / Doing"
    assert fake.states["trello"]["settings"] == {"list_id": "l2"}


async def test_choose_list_button_changes_the_list_and_esc_closes_without_saving(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("trello", "l1")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#pick-list")
        await until(pilot, lambda: isinstance(app.screen, ChooseListScreen))
        await settle(pilot)
        await pilot.press("escape")
        await settle(pilot)

        assert isinstance(app.screen, ConnectionsScreen)
        assert calls(api, "PUT", "/v1/connections/trello/settings") == []
        assert shown(app, "#detail-trello") == "@tyler · Team board / To do"


async def test_choose_list_says_so_when_trello_has_no_lists(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections().install(api)
    fake.connected("trello")
    fake.boards = []
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#pick-list")
        await until_text(pilot, app, "Trello has no lists for you yet")


# Disconnect


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("trello", DISCONNECT_PLANS_GONE),
        ("google_calendar", DISCONNECT_PLANS_GONE),
        ("dropbox", DISCONNECT_PLANS_STAY),
    ],
)
async def test_disconnect_says_what_it_invalidates_and_cancel_sends_nothing(
    make_app: MakeApp, api: FakeApi, provider: str, expected: str
) -> None:
    fake = FakeConnections().install(api)
    fake.connected(provider)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click(f"#disconnect-{provider}")
        await pilot.pause()

        assert isinstance(app.screen, ConfirmDisconnect)
        assert str(app.screen.query_one("#confirm-text").render()) == expected
        await pilot.click("#confirm-disconnect-no")
        await settle(pilot)

        assert isinstance(app.screen, ConnectionsScreen)
        assert calls(api, "DELETE", f"/v1/connections/{provider}") == []
        assert shown(app, f"#status-{provider}") == "Connected"


async def test_confirming_a_disconnect_sends_delete(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("dropbox")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#disconnect-dropbox")
        await pilot.pause()
        await pilot.click("#confirm-disconnect-yes")
        await settle(pilot)

        assert len(calls(api, "DELETE", "/v1/connections/dropbox")) == 1
        assert shown(app, "#status-dropbox") == "Not connected"
        assert "Dropbox is disconnected." in shown(app, "#connections-message")
        assert "Also revoke" not in screen_text(app)


async def test_a_disconnect_not_revoked_at_the_provider_shows_the_revoke_url(
    make_app: MakeApp, api: FakeApi
) -> None:
    fake = FakeConnections(
        disconnect_body=httpx.Response(
            200, json={"revoked_at_provider": False, "revoke_url": REVOKE_URL}
        )
    ).install(api)
    fake.connected("trello", "l1")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#disconnect-trello")
        await pilot.pause()
        await pilot.click("#confirm-disconnect-yes")
        await settle(pilot)

        assert f"Also revoke Focus Day at {REVOKE_URL}" in shown(
            app, "#connections-message"
        )


# Secrets stay out of the logs


async def test_no_token_or_authorize_state_is_logged_while_connecting(
    make_app: MakeApp, api: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeConnections(polls_until_connected=2).install(api)
    fake.connected("dropbox")
    opened, open_browser = recording_browser()
    caplog.set_level(logging.DEBUG)
    app = make_app(open_browser=open_browser, connect_poll_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        await pilot.click("#connect-google_calendar")
        await until(pilot, lambda: shown(app, "#status-google_calendar") == "Connected")
        await pilot.click("#disconnect-dropbox")
        await pilot.pause()
        await pilot.click("#confirm-disconnect-yes")
        await settle(pilot)

        notifications = " ".join(n.message for n in app._notifications)
    assert opened == [AUTHORIZE_URL]  # the URL went to the browser
    logs = caplog.text
    assert logs  # the capture works
    for secret in (STATE, "state=", "fd_at_stored", "fd_rt_stored"):
        assert secret not in logs
        assert secret not in notifications


async def test_switching_account_drops_a_disconnect_still_on_its_way(
    make_app: MakeApp, api: FakeApi
) -> None:
    FakeConnections().install(api).connected("dropbox")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await open_connections(pilot)
        screen = connections(app)
        screen.run_disconnect("dropbox")
        screen.switch_account()
        await settle(pilot)

        assert "disconnected" not in shown(app, "#connections-message")

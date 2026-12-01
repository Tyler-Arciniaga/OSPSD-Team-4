"""Staying signed in: bearer tokens, refresh, session end, sign out (#108)."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from focus_day_tui import cli
from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.client import (
    NOT_SIGNED_IN,
    REAUTHENTICATE,
    SERVER_UNREACHED,
    SESSION_ENDED,
    SIGNED_OUT,
    SIGNED_OUT_EVERYWHERE,
    AgentReply,
    ApiClient,
    RequestFailure,
    StatusAnswered,
)
from focus_day_tui.credentials import (
    CREDENTIALS_FILE,
    FileStore,
    KeyringStore,
    MemoryStore,
)
from focus_day_tui.signin_screen import SignInScreen
from focus_day_tui.signout import other_stores
from tests.bodies import ANSWERED, OK
from tests.conftest import (
    API_URL,
    USER_ID,
    FakeApi,
    MemoryKeyring,
    settle,
    signed_in,
)
from tests.fake_auth import UNAUTHENTICATED, FakeAuth

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 40)
STORED = "Bearer fd_at_stored"


def bearer(request: httpx.Request) -> str | None:
    value = request.headers.get("Authorization")
    return None if value is None else str(value)


def only_for(
    token_prefix: str, body: object
) -> Callable[[httpx.Request], httpx.Response]:
    """200 with `body` for a token starting with `token_prefix`, else 401."""

    def handle(request: httpx.Request) -> httpx.Response:
        if (bearer(request) or "").startswith(f"Bearer {token_prefix}"):
            return httpx.Response(200, json=body)
        return httpx.Response(401, json=UNAUTHENTICATED)

    return handle


def sign_in_message(app: FocusDayApp) -> str:
    screen = app.screen
    assert isinstance(screen, SignInScreen)
    return str(screen.query_one("#sign-in-message").render())


# Bearer and refresh


async def test_agent_question_uses_agent_url_and_session_token(api: FakeApi) -> None:
    question = "When is demo-1 scheduled?"
    api.reply(200, {"answer": "Alice is scheduled for 9 AM."})
    client = ApiClient(API_URL, 5, api.transport, credentials=MemoryStore(signed_in()))

    answer = await client.ask_agent(question, agent_base_url="http://agent.test")

    assert answer == AgentReply(answer="Alice is scheduled for 9 AM.")
    [request] = api.requests
    assert request.method == "POST"
    assert str(request.url) == "http://agent.test/v1/agent/messages"
    assert bearer(request) == STORED
    assert json.loads(request.content) == {"question": question}


async def test_every_request_sends_the_bearer_token_but_readyz(
    api: FakeApi,
) -> None:
    api.reply(200, ANSWERED)
    client = ApiClient(API_URL, 5, api.transport, credentials=MemoryStore(signed_in()))
    assert await client.ready() is None
    assert isinstance(await client.issue_status(title="login"), StatusAnswered)
    assert [bearer(request) for request in api.requests] == [None, STORED]


async def test_a_401_refreshes_once_saves_the_tokens_and_retries(
    api: FakeApi,
) -> None:
    auth = FakeAuth().install(api)
    auth.refresh_tokens.add("fd_rt_stored")
    api.routes["/v1/issue-status"] = only_for("fd_at_0", ANSWERED)
    store = MemoryStore(signed_in())
    client = ApiClient(API_URL, 5, api.transport, credentials=store)

    outcome = await client.issue_status(title="login")

    assert isinstance(outcome, StatusAnswered)
    assert auth.refresh_requests == [{"refresh_token": "fd_rt_stored"}]
    access, refresh = auth.issued
    assert store.credential is not None
    assert (store.credential.access_token, store.credential.refresh_token) == (
        access,
        refresh,
    )
    calls = [bearer(r) for r in api.requests if r.url.path == "/v1/issue-status"]
    assert calls == [STORED, f"Bearer {access}"]


async def test_two_401s_at_once_cause_exactly_one_refresh(api: FakeApi) -> None:
    auth = FakeAuth().install(api)
    auth.refresh_tokens.add("fd_rt_stored")
    api.routes["/v1/issue-status"] = only_for("fd_at_0", ANSWERED)
    client = ApiClient(API_URL, 5, api.transport, credentials=MemoryStore(signed_in()))

    first, second = await asyncio.gather(
        client.issue_status(title="login"), client.issue_status(title="design")
    )

    assert isinstance(first, StatusAnswered) and isinstance(second, StatusAnswered)
    assert len(auth.refresh_requests) == 1
    calls = [bearer(r) for r in api.requests if r.url.path == "/v1/issue-status"]
    assert calls.count(STORED) == 2  # control: both got the 401
    assert len(calls) == 4


async def test_a_refresh_by_another_instance_is_used_not_replayed(
    api: FakeApi, memory_keyring: MemoryKeyring
) -> None:
    # Two focus-days on one device share the keyring entry. The API revokes
    # a session whose replaced refresh token is used again.
    auth = FakeAuth().install(api)
    auth.refresh_tokens.add("fd_rt_stored")
    api.routes["/v1/issue-status"] = only_for("fd_at_0", ANSWERED)
    KeyringStore(API_URL).save(signed_in())
    first, second = (
        ApiClient(API_URL, 5, api.transport, credentials=KeyringStore(API_URL))
        for _ in range(2)
    )

    assert isinstance(await first.issue_status(title="login"), StatusAnswered)
    assert isinstance(await second.issue_status(title="design"), StatusAnswered)

    assert auth.refresh_requests == [{"refresh_token": "fd_rt_stored"}]
    access, refresh = auth.issued
    stored = KeyringStore(API_URL).load()
    assert stored is not None
    assert (stored.access_token, stored.refresh_token) == (access, refresh)
    assert second.credential == stored
    calls = [bearer(r) for r in api.requests if r.url.path == "/v1/issue-status"]
    assert calls == [STORED, f"Bearer {access}", STORED, f"Bearer {access}"]


async def test_a_token_expiring_within_a_minute_is_refreshed_first(
    api: FakeApi,
) -> None:
    now = datetime(2026, 11, 19, 12, tzinfo=UTC)
    auth = FakeAuth().install(api)
    auth.refresh_tokens.add("fd_rt_stored")
    api.routes["/v1/issue-status"] = only_for("fd_at_0", ANSWERED)
    soon = signed_in(access_expires_at=now + timedelta(seconds=59))
    client = ApiClient(
        API_URL, 5, api.transport, credentials=MemoryStore(soon), clock=lambda: now
    )

    assert isinstance(await client.issue_status(title="login"), StatusAnswered)
    assert len(auth.refresh_requests) == 1
    calls = [bearer(r) for r in api.requests if r.url.path == "/v1/issue-status"]
    assert calls == [f"Bearer {auth.issued[0]}"]  # never sent the old one

    later = signed_in(access_expires_at=now + timedelta(seconds=61))  # control
    client = ApiClient(
        API_URL, 5, api.transport, credentials=MemoryStore(later), clock=lambda: now
    )
    api.routes["/v1/issue-status"] = only_for("fd_at_stored", ANSWERED)
    assert isinstance(await client.issue_status(title="login"), StatusAnswered)
    assert len(auth.refresh_requests) == 1


async def test_a_refused_refresh_without_a_screen_reports_signed_out(
    api: FakeApi,
) -> None:
    FakeAuth().install(api)  # knows no refresh token
    api.routes["/v1/issue-status"] = only_for("fd_at_0", ANSWERED)
    store = MemoryStore(signed_in())
    client = ApiClient(API_URL, 5, api.transport, credentials=store)
    outcome = await client.issue_status(title="login")
    assert isinstance(outcome, RequestFailure) and outcome.kind == "signed_out"
    assert store.credential is None


async def test_a_refused_refresh_clears_the_credential_and_keeps_the_form(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring
) -> None:
    auth = FakeAuth().install(api)  # the stored refresh token is unknown to it
    store = KeyringStore(API_URL)
    store.save(signed_in())
    api.routes["/v1/focus-day"] = only_for("fd_at_0", OK)
    app = make_app(credentials=store, open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        screen = app.screen
        assert isinstance(screen, FocusDayScreen)
        values = {"assignee": "tyler", "window-start": "09:00", "window-end": "17:00"}
        for widget_id, value in values.items():
            screen.query_one(f"#{widget_id}").value = value  # type: ignore[attr-defined]
        await pilot.click("#submit")
        while not isinstance(app.screen, SignInScreen):
            await pilot.pause()
        await pilot.pause()

        assert sign_in_message(app) == SESSION_ENDED
        assert memory_keyring.entries == {}
        assert len(auth.refresh_requests) == 1

        await pilot.click("#sign-in-button")
        await settle(pilot)
        current: object = app.screen
        assert current is screen  # back on the same Focus day screen
        for widget_id, value in values.items():
            assert screen.query_one(f"#{widget_id}").value == value  # type: ignore[attr-defined]
        # The run went through after signing in again.
        assert "Your focus day is booked." in str(
            screen.query_one("#messages").render()
        )
    assert ("focus-day", API_URL) in memory_keyring.entries


async def test_reauthentication_required_signs_in_again_and_retries_once(
    make_app: MakeApp, api: FakeApi
) -> None:
    auth = FakeAuth().install(api)
    reauth = {
        "error": {
            "code": "reauthentication_required",
            "message": "Sign in again to do this.",
            "retryable": False,
        }
    }
    api.responses += [
        httpx.Response(403, json=reauth),
        lambda request: httpx.Response(200, json=ANSWERED),
    ]
    app = make_app(open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        asked = asyncio.ensure_future(app.client.issue_status(title="login"))
        while not isinstance(app.screen, SignInScreen):
            await pilot.pause()
        assert sign_in_message(app) == REAUTHENTICATE
        await pilot.click("#sign-in-button")
        await settle(pilot)
        assert isinstance(await asked, StatusAnswered)
    calls = [bearer(r) for r in api.requests if r.url.path == "/v1/issue-status"]
    access = auth.issued[-2]  # after the login code
    assert access.startswith("fd_at_")
    assert calls == [STORED, f"Bearer {access}"]
    assert auth.logouts == [STORED]  # the replaced session is revoked


# Sign out


async def test_sign_out_calls_logout_and_removes_the_credential(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring
) -> None:
    auth = FakeAuth().install(api)
    store = KeyringStore(API_URL)
    store.save(signed_in())
    app = make_app(credentials=store, open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        commands = [command.title for command in app.get_system_commands(app.screen)]
        assert {"Sign out", "Sign out everywhere"} <= set(commands)
        app.action_sign_out()
        await settle(pilot)
        assert sign_in_message(app) == SIGNED_OUT
    assert auth.logouts == [STORED]
    assert auth.logout_alls == []
    assert memory_keyring.entries == {}


async def test_sign_out_with_the_api_unreachable_still_removes_the_credential(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    api.routes["/auth/logout"] = down
    store = KeyringStore(API_URL)
    store.save(signed_in())
    app = make_app(credentials=store)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        app.action_sign_out()
        await settle(pilot)
        assert sign_in_message(app) == SERVER_UNREACHED
        assert "could not be reached" in SERVER_UNREACHED
    assert memory_keyring.entries == {}


def test_cli_sign_out_all_calls_logout_all(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    KeyringStore(API_URL).save(signed_in())
    cli.main(["--api-url", API_URL, "--sign-out-all"], transport=api.transport)
    assert auth.logout_alls == [STORED]
    assert auth.logouts == []
    assert memory_keyring.entries == {}
    assert capsys.readouterr().out.strip() == SIGNED_OUT_EVERYWHERE


def test_cli_sign_out_calls_logout(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    KeyringStore(API_URL).save(signed_in())
    cli.main(["--api-url", API_URL, "--sign-out"], transport=api.transport)
    assert auth.logouts == [STORED]
    assert memory_keyring.entries == {}
    assert capsys.readouterr().out.strip() == SIGNED_OUT


def test_sign_out_and_sign_out_all_cannot_be_combined(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.parse_args(["--sign-out", "--sign-out-all"], environ={})
    assert exit_info.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


# Signing out looks in the keychain and the credentials file


def file_store() -> FileStore:
    # HOME is a temp dir (conftest.private_home).
    return FileStore(Path.home() / CREDENTIALS_FILE, API_URL)


IN_FILE = "Bearer fd_at_file"


def in_file(user_id: str = USER_ID) -> None:
    file_store().save(signed_in("fd_at_file", "fd_rt_file", user_id=user_id))


def test_cli_sign_out_without_the_flag_ends_a_sign_in_kept_in_the_file(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    # The file warning says `focus-day --sign-out` deletes it: no flag needed.
    auth = FakeAuth().install(api)
    in_file()
    cli.main(["--api-url", API_URL, "--sign-out"], transport=api.transport)
    assert auth.logouts == [IN_FILE]
    assert not file_store().path.exists()
    assert capsys.readouterr().out.strip() == SIGNED_OUT


def test_cli_sign_out_ends_the_keychain_and_the_file_sessions(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    KeyringStore(API_URL).save(signed_in())
    in_file()
    cli.main(
        ["--api-url", API_URL, "--store-token-in-file", "--sign-out"],
        transport=api.transport,
    )
    assert sorted(str(value) for value in auth.logouts) == [IN_FILE, STORED]
    assert memory_keyring.entries == {}
    assert not file_store().path.exists()
    assert capsys.readouterr().out.strip() == SIGNED_OUT  # said once


def test_cli_sign_out_all_signs_the_account_out_once(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    KeyringStore(API_URL).save(signed_in())
    in_file()  # the same account
    cli.main(["--api-url", API_URL, "--sign-out-all"], transport=api.transport)
    assert auth.logout_alls == [STORED]
    assert auth.logouts == [IN_FILE]  # already ended: revoked, not repeated
    assert memory_keyring.entries == {}
    assert not file_store().path.exists()
    assert capsys.readouterr().out.strip() == SIGNED_OUT_EVERYWHERE


def test_cli_sign_out_all_signs_each_account_out(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    KeyringStore(API_URL).save(signed_in())
    in_file(user_id="bbbbbbbb-0000-4000-8000-00000000000b")
    cli.main(["--api-url", API_URL, "--sign-out-all"], transport=api.transport)
    assert auth.logout_alls == [STORED, IN_FILE]
    assert capsys.readouterr().out.strip() == SIGNED_OUT_EVERYWHERE


@pytest.mark.usefixtures("fail_keyring")
def test_cli_sign_out_all_without_a_keychain_uses_the_file(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    in_file()
    cli.main(["--api-url", API_URL, "--sign-out-all"], transport=api.transport)
    assert auth.logout_alls == [IN_FILE]
    assert not file_store().path.exists()
    assert capsys.readouterr().out.strip() == SIGNED_OUT_EVERYWHERE


def test_cli_sign_out_revokes_and_deletes_a_file_others_can_read(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    # Refused for signing in, but its session must still end.
    auth = FakeAuth().install(api)
    in_file()
    file_store().path.chmod(0o640)
    cli.main(["--api-url", API_URL, "--sign-out"], transport=api.transport)
    assert auth.logouts == [IN_FILE]
    assert not file_store().path.exists()
    assert capsys.readouterr().out.strip() == SIGNED_OUT


def test_cli_sign_out_with_nothing_stored_says_so(
    api: FakeApi, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    auth = FakeAuth().install(api)
    cli.main(["--api-url", API_URL, "--sign-out"], transport=api.transport)
    assert auth.logouts == []
    assert capsys.readouterr().out.strip() == NOT_SIGNED_IN


async def test_sign_out_in_the_app_also_ends_a_sign_in_kept_in_the_file(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring
) -> None:
    auth = FakeAuth().install(api)
    store = KeyringStore(API_URL)
    store.save(signed_in())
    in_file()
    app = make_app(credentials=store, sign_out_stores=other_stores(store, API_URL))
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        app.action_sign_out()
        await settle(pilot)
        assert sign_in_message(app) == SIGNED_OUT
    assert auth.logouts == [STORED, IN_FILE]
    assert memory_keyring.entries == {}
    assert not file_store().path.exists()


# Secrets in logs


async def test_no_log_record_contains_a_token_or_verifier(
    make_app: MakeApp,
    api: FakeApi,
    memory_keyring: MemoryKeyring,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sign in, refresh, sign out, with every logger at DEBUG."""
    caplog.set_level(logging.DEBUG)
    auth = FakeAuth(access_expires_in=30).install(api)  # refresh ahead each time
    api.routes["/v1/issue-status"] = lambda request: httpx.Response(200, json=ANSWERED)
    app = make_app(credentials=KeyringStore(API_URL), open_browser=auth.open_browser)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.click("#sign-in-button")
        await settle(pilot)
        assert isinstance(await app.client.issue_status(title="login"), StatusAnswered)
        assert auth.refresh_requests  # control: a refresh happened
        app.action_sign_out()
        await settle(pilot)

    secrets = auth.issued + [
        request["code_verifier"] for request in auth.token_requests
    ]
    assert len(secrets) >= 5
    assert caplog.records  # control: something was logged (httpx)
    logged = "\n".join(
        record.getMessage() + json.dumps(record.args, default=str)
        for record in caplog.records
    )
    for secret in secrets:
        assert secret not in logged

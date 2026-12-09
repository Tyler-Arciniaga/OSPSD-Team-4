"""Signing in with the browser, and where the sign-in is kept (#108).

The loopback listener is real: the fake browser (tests/fake_auth.py) sends
its request over a local socket. The API is the fake on httpx.MockTransport.
"""

import asyncio
import html
import json
import os
import re
import socket
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from textual.pilot import Pilot

from focus_day_tui import cli, signin
from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.client import ApiClient
from focus_day_tui.credentials import (
    CREDENTIALS_FILE,
    NO_KEYCHAIN,
    FileStore,
    InsecureCredentialFile,
    KeyringStore,
    MemoryStore,
    open_store,
)
from focus_day_tui.signin import LoopbackListener, SignInFailed
from focus_day_tui.signin_screen import SignInScreen
from tests.conftest import API_URL, DISPLAY_NAME, FakeApi, MemoryKeyring, settle
from tests.fake_auth import FakeAuth, s256

MakeApp = Callable[..., FocusDayApp]
SIZE = (120, 40)
DOCS = Path(__file__).parents[1] / "docs"
# Set to rewrite docs/sign-in.svg and docs/signed-in.svg from the tests.
UPDATE_SCREENSHOTS = os.environ.get("FOCUS_DAY_UPDATE_SCREENSHOTS") == "1"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`HOME` (and so `~/.config/focus-day/`) in a temp dir."""
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.fixture
def listeners(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[LoopbackListener]]:
    """Every loopback listener the sign-in starts."""
    started: list[LoopbackListener] = []
    real_start = LoopbackListener.start.__func__  # type: ignore[attr-defined]

    async def start(cls: type[LoopbackListener], state: str) -> LoopbackListener:
        listener: LoopbackListener = await real_start(cls, state)
        started.append(listener)
        return listener

    monkeypatch.setattr(LoopbackListener, "start", classmethod(start))
    yield started


def screen_text(app: FocusDayApp) -> str:
    """The screen as a person sees it, from Textual's SVG screenshot."""
    svg = app.export_screenshot()
    shown = html.unescape(re.sub(r"<[^>]+>", "", svg)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", shown)


def notices(app: FocusDayApp) -> list[str]:
    return [notification.message for notification in app._notifications]


def port_accepts(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def signed_out_app(
    make_app: MakeApp, auth: FakeAuth, *, in_file: bool = False, **overrides: object
) -> FocusDayApp:
    opened = open_store(API_URL, in_file=in_file)
    return make_app(
        credentials=opened.store,
        notice=opened.notice,
        open_browser=auth.open_browser,
        **overrides,
    )


async def press_sign_in(pilot: Pilot[None]) -> None:
    await pilot.click("#sign-in-button")
    await settle(pilot)


def message(app: FocusDayApp) -> str:
    screen = app.screen
    assert isinstance(screen, SignInScreen)
    return str(screen.query_one("#sign-in-message").render())


# Sign-in


async def test_signing_in_stores_the_credential_and_shows_the_name(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring, home: Path
) -> None:
    auth = FakeAuth().install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        if UPDATE_SCREENSHOTS:
            app.save_screenshot("sign-in.svg", path=str(DOCS))
        await press_sign_in(pilot)

        assert isinstance(app.screen, FocusDayScreen)
        assert f"Signed in as {DISPLAY_NAME}" in screen_text(app)
        if UPDATE_SCREENSHOTS:
            app.save_screenshot("signed-in.svg", path=str(DOCS))

    stored = json.loads(memory_keyring.entries[("focus-day", API_URL)])
    access, refresh = auth.issued[-2:]
    assert stored["access_token"] == access
    assert stored["refresh_token"] == refresh
    assert stored["display_name"] == DISPLAY_NAME
    assert set(stored) == {
        "access_token",
        "access_expires_at",
        "refresh_token",
        "refresh_expires_at",
        "user_id",
        "display_name",
    }
    assert auth.pages[-1].status == 302
    assert auth.pages[-1].location == f"{API_URL}/auth/done?result=signed_in"
    assert auth.pages[-1].referrer_policy == "no-referrer"


async def test_the_start_url_carries_the_listeners_port_and_the_s256_challenge(
    make_app: MakeApp,
    api: FakeApi,
    memory_keyring: MemoryKeyring,
    home: Path,
    listeners: list[LoopbackListener],
) -> None:
    auth = FakeAuth().install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await press_sign_in(pilot)

    (listener,) = listeners
    url = urlsplit(auth.opened[0])
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{API_URL}/auth/start"
    assert query["redirect_uri"] == f"http://127.0.0.1:{listener.port}/callback"
    assert listener.port != 0
    assert query["code_challenge_method"] == "S256"
    (token_request,) = auth.token_requests
    assert query["code_challenge"] == s256(token_request["code_verifier"])
    assert len(query["code_challenge"]) == 43
    assert token_request["redirect_uri"] == query["redirect_uri"]
    assert 16 <= len(query["state"]) <= 128


async def test_a_callback_with_the_wrong_state_is_refused_and_the_listener_waits(
    api: FakeApi, listeners: list[LoopbackListener]
) -> None:
    auth = FakeAuth(browser="ignore").install(api)
    client = ApiClient(API_URL, 5, api.transport)
    flow = asyncio.create_task(
        signin.sign_in(client, open_browser=auth.open_browser, show_url=lambda _: None)
    )
    while not auth.opened:
        await asyncio.sleep(0.01)
    query = {k: v[0] for k, v in parse_qs(urlsplit(auth.opened[0]).query).items()}
    redirect_uri, state = query["redirect_uri"], query["state"]
    code = "login_code_x"
    auth.codes[code] = (query["code_challenge"], redirect_uri)

    # Change the last character (a random state may already end in "A").
    other = "B" if state.endswith("A") else "A"
    wrong = await auth.get(redirect_uri, code=code, state=state[:-1] + other)
    assert wrong.status == 400
    assert signin.WRONG_STATE_PAGE in wrong.text
    missing = await auth.get(redirect_uri, code=code)
    assert missing.status == 400
    assert auth.token_requests == []
    assert not flow.done()
    assert port_accepts(listeners[0].port)

    right = await auth.get(redirect_uri, code=code, state=state)
    credential = await flow
    assert right.status == 302
    assert not port_accepts(listeners[0].port)
    assert credential.display_name == DISPLAY_NAME
    assert len(auth.token_requests) == 1


async def test_the_app_finishes_signing_in_after_a_wrong_state(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring, home: Path
) -> None:
    auth = FakeAuth(browser="wrong_state_then_approve").install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await press_sign_in(pilot)
        assert isinstance(app.screen, FocusDayScreen)
    assert [page.status for page in auth.pages] == [400, 302]
    assert len(auth.token_requests) == 1


async def test_access_denied_shows_sign_in_cancelled_and_stores_nothing(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring, home: Path
) -> None:
    auth = FakeAuth(browser="deny").install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await press_sign_in(pilot)
        assert isinstance(app.screen, SignInScreen)
        assert message(app) == signin.CANCELLED
        assert app.client.credential is None
    assert memory_keyring.entries == {}
    assert auth.token_requests == []
    assert auth.pages[0].status == 302
    assert auth.pages[0].location == f"{API_URL}/auth/done?result=cancelled"


async def test_no_callback_in_time_shows_a_timeout_and_closes_the_listener(
    make_app: MakeApp,
    api: FakeApi,
    memory_keyring: MemoryKeyring,
    home: Path,
    listeners: list[LoopbackListener],
) -> None:
    auth = FakeAuth(browser="ignore").install(api)
    app = signed_out_app(make_app, auth, sign_in_timeout=0.3)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await pilot.click("#sign-in-button")
        await pilot.pause()
        (listener,) = listeners
        assert port_accepts(listener.port)  # control: it was listening
        await settle(pilot)
        assert message(app) == signin.TIMED_OUT
    assert not port_accepts(listener.port)
    assert memory_keyring.entries == {}
    assert auth.token_requests == []


async def test_esc_stops_waiting_and_closes_the_listener(
    make_app: MakeApp,
    api: FakeApi,
    memory_keyring: MemoryKeyring,
    home: Path,
    listeners: list[LoopbackListener],
) -> None:
    auth = FakeAuth(browser="ignore").install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle_until_listening(pilot, listeners)
        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        assert not port_accepts(listeners[0].port)
    assert memory_keyring.entries == {}


async def settle_until_listening(
    pilot: Pilot[None], listeners: list[LoopbackListener]
) -> None:
    await settle(pilot)
    await pilot.click("#sign-in-button")
    while not listeners:
        await pilot.pause()


async def test_only_the_first_valid_callback_gets_the_redirect() -> None:
    listener = await LoopbackListener.start("expected")
    browser = FakeAuth()
    try:
        wrong_path = await browser.get(
            listener.redirect_uri + "/other", state="expected"
        )
        assert wrong_path.status == 404
        first = asyncio.create_task(
            browser.get(listener.redirect_uri, state="expected", code="first")
        )
        assert (await listener.callback()).code == "first"
        repeated = await browser.get(
            listener.redirect_uri, state="expected", code="second"
        )
        assert repeated.status == 409
        assert repeated.location is None
        listener.redirect(API_URL, "signed_in")
        assert (await first).location == f"{API_URL}/auth/done?result=signed_in"
    finally:
        await listener.close()


async def test_the_listener_binds_only_to_127_0_0_1() -> None:
    listener = await LoopbackListener.start("s" * 32)
    try:
        server = listener._server
        assert server is not None
        addresses = [sock.getsockname() for sock in server.sockets]
        assert [sock.family for sock in server.sockets] == [socket.AF_INET]
        assert addresses == [("127.0.0.1", listener.port)]
    finally:
        await listener.close()


async def test_a_refused_login_code_fails_the_sign_in(api: FakeApi) -> None:
    auth = FakeAuth(browser="ignore").install(api)
    client = ApiClient(API_URL, 5, api.transport)
    flow = asyncio.create_task(
        signin.sign_in(client, open_browser=auth.open_browser, show_url=lambda _: None)
    )
    while not auth.opened:
        await asyncio.sleep(0.01)
    query = {k: v[0] for k, v in parse_qs(urlsplit(auth.opened[0]).query).items()}
    page = await auth.get(query["redirect_uri"], code="unknown", state=query["state"])
    with pytest.raises(SignInFailed, match="did not accept"):
        await flow
    assert page.status == 302
    assert page.location == f"{API_URL}/auth/done?result=failed"


# Storage


async def test_with_a_keychain_nothing_is_written_to_the_config_dir(
    make_app: MakeApp, api: FakeApi, memory_keyring: MemoryKeyring, home: Path
) -> None:
    opened = open_store(API_URL)
    assert isinstance(opened.store, KeyringStore)
    assert opened.notice is None
    auth = FakeAuth().install(api)
    app = signed_out_app(make_app, auth)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        await press_sign_in(pilot)
        assert isinstance(app.screen, FocusDayScreen)
    assert ("focus-day", API_URL) in memory_keyring.entries
    assert not (home / ".config" / "focus-day").exists()
    assert list(home.iterdir()) == []


@pytest.mark.usefixtures("fail_keyring")
async def test_without_a_keychain_the_sign_in_is_kept_in_memory_only(
    make_app: MakeApp, api: FakeApi, home: Path
) -> None:
    auth = FakeAuth().install(api)
    app = signed_out_app(make_app, auth)
    assert isinstance(app.client.credentials, MemoryStore)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert notices(app) == [NO_KEYCHAIN]
        await press_sign_in(pilot)
        assert isinstance(app.screen, FocusDayScreen)
        assert notices(app) == [NO_KEYCHAIN]  # once
    assert list(home.iterdir()) == []

    again = signed_out_app(make_app, auth)
    async with again.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert isinstance(again.screen, SignInScreen)


@pytest.mark.usefixtures("fail_keyring")
async def test_store_token_in_file_writes_a_0600_file_and_warns(
    make_app: MakeApp, api: FakeApi, home: Path
) -> None:
    path = home / CREDENTIALS_FILE
    auth = FakeAuth().install(api)
    app = signed_out_app(make_app, auth, in_file=True)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot)
        (warning,) = notices(app)
        assert str(path) in warning
        await press_sign_in(pilot)
        assert isinstance(app.screen, FocusDayScreen)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert json.loads(path.read_text())[API_URL]["access_token"] == auth.issued[-2]

    # The next start uses the file: no sign-in.
    reopened = signed_out_app(make_app, auth, in_file=True)
    async with reopened.run_test(size=SIZE) as pilot:
        await settle(pilot)
        assert isinstance(reopened.screen, FocusDayScreen)


@pytest.mark.usefixtures("fail_keyring")
def test_a_group_readable_credentials_file_is_refused(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / CREDENTIALS_FILE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({API_URL: {"access_token": "fd_at_x"}}))
    path.chmod(0o640)

    with pytest.raises(InsecureCredentialFile, match="Delete it"):
        FileStore(path, API_URL).load()
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--store-token-in-file", "--api-url", API_URL])
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert str(path) in err
    assert f"Delete it (rm {path})" in err
    assert path.read_text() == json.dumps({API_URL: {"access_token": "fd_at_x"}})

    path.chmod(0o600)  # control: the same file, private, is read
    assert FileStore(path, API_URL).load() is None  # (an incomplete entry)

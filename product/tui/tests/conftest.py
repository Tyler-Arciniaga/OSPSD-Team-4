"""A fake product API on `httpx.MockTransport`, and the app wired to it."""

import inspect
import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import keyring
import keyring.backend
import keyring.backends.fail
import keyring.errors
import pytest
from textual.pilot import Pilot

from focus_day_tui.app import FocusDayApp, FocusDayScreen
from focus_day_tui.credentials import Credential, MemoryStore
from tests.bodies import DAY, ZONE

API_URL = "http://api.test"
# A handler may be async, so a test can hold a response back.
Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


@dataclass
class FakeApi:
    """Answers `/readyz` with 200, a path in `routes` with its handler, and
    every other request from a queue.

    Every request is recorded; `posts` are the focus-day ones and
    `status_queries` the issue-status ones.
    """

    responses: list[Handler | httpx.Response] = field(default_factory=list)
    routes: dict[str, Handler] = field(default_factory=dict)
    ready: Handler | httpx.Response = field(
        default_factory=lambda: httpx.Response(200, json={"status": "ready"})
    )
    requests: list[httpx.Request] = field(default_factory=list)

    def reply(self, status: int, body: object, **headers: str) -> None:
        self.responses.append(httpx.Response(status, json=body, headers=headers))

    @property
    def posts(self) -> list[dict[str, Any]]:
        return [
            json.loads(request.content)
            for request in self.requests
            if request.url.path == "/v1/focus-day"
        ]

    @property
    def status_queries(self) -> list[dict[str, str]]:
        """The query parameters of each `GET /v1/issue-status`."""
        return [
            dict(request.url.params)
            for request in self.requests
            if request.url.path == "/v1/issue-status"
        ]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/readyz":
            answer = self.ready
        elif request.url.path in self.routes:
            answer = self.routes[request.url.path]
        else:
            assert self.responses, f"unexpected request {request.url.path}"
            answer = self.responses.pop(0)
        if isinstance(answer, httpx.Response):
            return answer
        result = answer(request)
        return await result if inspect.isawaitable(result) else result

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`HOME` in a temp dir for every test: signing out looks in
    `~/.config/focus-day/credentials.json`, which must never be the real one."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def make_app(api: FakeApi, state_dir: Path) -> Callable[..., FocusDayApp]:
    """The app against the fake API, signed in unless `credentials` says
    otherwise."""

    def make(**overrides: Any) -> FocusDayApp:
        options: dict[str, Any] = {
            "api_url": API_URL,
            "timeout": 5.0,
            "state_dir": state_dir,
            "transport": api.transport,
            "today": date.fromisoformat(DAY),
            "system_zone": ZONE,
            "credentials": MemoryStore(signed_in()),
        }
        options.update(overrides)
        return FocusDayApp(**options)

    return make


FAR_FUTURE = datetime(2099, 1, 1, tzinfo=UTC)
DISPLAY_NAME = "Tyler A."
USER_ID = "7d1c1f9e-0000-4000-8000-000000000001"


def signed_in(
    access_token: str = "fd_at_stored",
    refresh_token: str = "fd_rt_stored",
    access_expires_at: datetime = FAR_FUTURE,
    user_id: str = USER_ID,
) -> Credential:
    return Credential(
        access_token=access_token,
        access_expires_at=access_expires_at,
        refresh_token=refresh_token,
        refresh_expires_at=FAR_FUTURE,
        user_id=user_id,
        display_name=DISPLAY_NAME,
    )


class MemoryKeyring(keyring.backend.KeyringBackend):
    """A keychain in a dict, installed with `keyring.set_keyring`."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.entries.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError(username)


@pytest.fixture
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture
def fail_keyring() -> Iterator[None]:
    """No keychain, as on a Linux box without a Secret Service."""
    previous = keyring.get_keyring()
    keyring.set_keyring(keyring.backends.fail.Keyring())  # type: ignore[no-untyped-call]
    yield
    keyring.set_keyring(previous)


def screen_of(app: FocusDayApp) -> FocusDayScreen:
    screen = app.screen
    assert isinstance(screen, FocusDayScreen)
    return screen


def text(app: FocusDayApp, selector: str) -> str:
    """What a widget on the Focus day screen shows, without markup."""
    return str(screen_of(app).query_one(selector).render())


async def settle(pilot: Pilot[None]) -> None:
    """Let the pending messages start their workers, the workers finish, and
    the screen catch up."""
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()

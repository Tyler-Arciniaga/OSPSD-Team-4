"""The post-deployment smoke check, run against the app in process.

This proves the script's checks, not a deployment: the release workflow runs
it against the deployed service.
"""

import contextlib
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from scripts import smoke_check

from ospsd_team4_product.main import app
from tests.auth import conftest as auth_conftest
from tests.auth.conftest import Auth
from tests.test_focus_day import FAKES

# The app with a fake Clerk, on both stores (tests/auth/conftest.py).
smoke_auth = auth_conftest.auth

COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The app as a release sees it: running this commit, nobody signed in."""
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_SHA", COMMIT)
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    with TestClient(app) as test_client:
        yield test_client


def no_wait(_: float) -> None:
    raise AssertionError("must not wait")


def test_passes_against_a_working_service(client: TestClient) -> None:
    lines = smoke_check.run(client, commit=COMMIT, sleep=no_wait)

    assert lines == [
        f"ready with commit {COMMIT}",
        "signed-out POST /v1/focus-day: 401 unauthenticated",
        "signed-out GET /v1/connections: 401 unauthenticated",
        "signed-out GET /v1/me: 401 unauthenticated",
    ]


class _Answer:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        return self._body


def test_an_endpoint_that_answers_a_signed_out_caller_fails_the_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Against a service from before #111, which ran focus days for anyone."""
    monkeypatch.setattr(
        client, "post", lambda url, *, json: _Answer(200, {"status": "proposed"})
    )

    with pytest.raises(smoke_check.SmokeError, match="POST /v1/focus-day: HTTP 200"):
        smoke_check.run(client, commit=COMMIT, sleep=no_wait)


def test_a_non_json_answer_fails_the_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NotJson(_Answer):
        def json(self) -> Any:
            raise ValueError("not JSON")

    monkeypatch.setattr(client, "post", lambda url, *, json: NotJson(502, None))

    with pytest.raises(smoke_check.SmokeError, match="non-JSON"):
        smoke_check.run(client, commit=COMMIT, sleep=no_wait)


def test_a_different_commit_is_not_ready(client: TestClient) -> None:
    ticks = iter([0.0, 0.0, 1.0])

    with pytest.raises(smoke_check.SmokeError, match="not ready"):
        smoke_check.wait_until_ready(
            client,
            "f" * 40,
            timeout=0.5,
            clock=lambda: next(ticks),
            sleep=lambda _: None,
        )


def test_an_unreachable_service_is_reported() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    http = httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://x")
    ticks = iter([0.0, 1.0])

    with pytest.raises(smoke_check.SmokeError, match="ConnectError"):
        smoke_check.wait_until_ready(
            http, COMMIT, timeout=0.5, clock=lambda: next(ticks), sleep=lambda _: None
        )


# Signed in as a smoke user (#109): the session comes from the fake Clerk, as
# a live one would from Clerk (how that is provisioned live is #119's).


@pytest.fixture
def smoke_session(smoke_auth: Auth, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("GIT_SHA", COMMIT)
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    token: str = smoke_auth.sign_in(sub="user_smoke", email="smoke@example.com")[
        "access_token"
    ]
    return token


def test_the_signed_in_checks_pass_for_a_smoke_user_with_no_connections(
    smoke_auth: Auth, smoke_session: str
) -> None:
    lines = smoke_check.run(
        smoke_auth.client, commit=COMMIT, access_token=smoke_session, sleep=no_wait
    )

    assert lines[4:] == [
        "signed-in GET /v1/me: 200",
        "signed-in POST /v1/focus-day: 409 reconnect_required",
        "signed-in POST /v1/focus-day naming a user: 422 invalid_input",
    ]


def test_a_token_the_service_does_not_accept_fails_the_signed_in_check(
    smoke_auth: Auth, smoke_session: str
) -> None:
    with pytest.raises(smoke_check.SmokeError, match="GET /v1/me: HTTP 401"):
        smoke_check.run(
            smoke_auth.client, commit=COMMIT, access_token="fd_at_wrong", sleep=no_wait
        )


def test_the_script_reads_its_token_from_the_environment_and_never_prints_it(
    smoke_auth: Auth,
    smoke_session: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(smoke_check.TOKEN_VARIABLE, smoke_session)
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: contextlib.nullcontext(smoke_auth.client),
    )

    assert smoke_check.main(["--url", "http://service", "--commit", COMMIT]) == 0

    output = capsys.readouterr().out
    assert "signed-in GET /v1/me: 200" in output
    assert smoke_session not in output


def test_without_a_token_the_signed_in_checks_are_skipped(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(smoke_check.TOKEN_VARIABLE, raising=False)
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: contextlib.nullcontext(client)
    )

    assert smoke_check.main(["--url", "http://service", "--commit", COMMIT]) == 0

    assert "signed-in checks skipped" in capsys.readouterr().out

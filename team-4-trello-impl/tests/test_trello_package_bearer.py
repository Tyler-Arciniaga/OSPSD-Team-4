"""Bearer-token mode added in 1.2.0 (issue #112).

`TrelloIssueProvider(access_token=...)` sends `Authorization: Bearer` to the
OAuth host and puts no credentials in the URL. Trello is simulated by
replacing `urlopen`.
"""

import io
import json
from collections.abc import Callable, Iterator
from email.message import Message
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request

import pytest

from issue_tracker_contract.errors import ErrorCode, ServiceError
from issue_tracker_contract.models import IssueUpdate
from team_4_issue_tracker_trello import TrelloIssueProvider
from team_4_issue_tracker_trello import provider as provider_module
from team_4_issue_tracker_trello.provider import BEARER_API_BASE

ISSUE_ID = "64f1c0a2b3d4e5f607182930"
CREATED_ID = "64f1c0a2b3d4e5f607182931"
LIST_ID = "aaaaaaaaaaaaaaaaaaaaaaaa"
TOKEN = "a" * 64
SECRET = "sekret-bearer-value"
PROVIDER_TEXT = "invalid token sekret-provider-text"


@pytest.fixture(autouse=True)
def no_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_LIST_ID"):
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Request]:
    requests: list[Request] = []

    def fake_urlopen(request: Request, timeout: int) -> io.BytesIO:
        requests.append(request)
        url = urlparse(request.full_url)
        body: object
        if request.get_method() == "DELETE":
            body = {}
        elif url.path.endswith("/cards") and request.get_method() == "GET":
            body = [{"id": ISSUE_ID, "name": "Listed", "desc": ""}]
        elif url.path.startswith("/1/lists/"):
            body = {"id": url.path.rsplit("/", 1)[-1]}
        elif request.get_method() == "POST":
            body = {"id": CREATED_ID, "name": parse_qs(url.query)["name"][0]}
        else:
            body = {"id": ISSUE_ID, "name": "Fix login bug"}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(provider_module, "urlopen", fake_urlopen)
    return requests


def _provider() -> TrelloIssueProvider:
    return TrelloIssueProvider(access_token=SECRET, list_id=LIST_ID)


OPERATIONS: dict[str, Callable[[TrelloIssueProvider], object]] = {
    "ping": lambda p: p.ping(),
    "list_issues": lambda p: p.list_issues(limit=5),
    "get_issue": lambda p: p.get_issue(ISSUE_ID),
    "create_issue": lambda p: p.create_issue("New"),
    "create_tagged_issue": lambda p: p.create_tagged_issue("New", TOKEN),
    "find_tagged_issue": lambda p: p.find_tagged_issue(TOKEN),
    "update_issue": lambda p: p.update_issue(ISSUE_ID, IssueUpdate(title="Renamed")),
    "delete_issue": lambda p: p.delete_issue(ISSUE_ID),
}


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
def test_a1_bearer_header_host_and_clean_query(
    sent: list[Request], operation: str
) -> None:
    """A1: bearer header, spike host, no key/token in the URL, no OAuth header."""
    OPERATIONS[operation](_provider())

    assert len(sent) >= 1
    for request in sent:
        assert request.full_url.startswith(f"{BEARER_API_BASE}/")
        query = parse_qs(urlparse(request.full_url).query)
        assert "key" not in query
        assert "token" not in query
        assert SECRET not in request.full_url
        headers = {k.lower(): v for k, v in request.header_items()}
        assert headers["authorization"] == f"Bearer {SECRET}"
        assert "oauth" not in headers["authorization"].lower()


def test_a1_environment_key_and_token_are_not_used(
    sent: list[Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRELLO_API_KEY", "envkey")
    monkeypatch.setenv("TRELLO_TOKEN", "envtoken")
    _provider().list_issues(limit=1)
    headers = {k.lower(): v for k, v in sent[0].header_items()}
    assert headers["authorization"] == f"Bearer {SECRET}"


def test_empty_access_token_is_missing_credentials(sent: list[Request]) -> None:
    provider = TrelloIssueProvider(access_token="", list_id=LIST_ID)
    with pytest.raises(ServiceError) as caught:
        provider.list_issues(limit=1)
    assert caught.value.code is ErrorCode.SERVICE_NOT_CONFIGURED
    assert caught.value.cause == "missing_credentials"
    assert sent == []


@pytest.mark.parametrize(
    "extra", [{"api_key": "k"}, {"token": "t"}, {"api_key": "k", "token": "t"}]
)
def test_a2_access_token_with_key_or_token_is_rejected(extra: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="not both") as caught:
        TrelloIssueProvider(access_token=SECRET, **extra)
    assert SECRET not in str(caught.value)


def _failing(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    def fake_urlopen(request: Request, timeout: int) -> io.BytesIO:
        headers = Message()
        raise HTTPError(
            request.full_url,
            status,
            PROVIDER_TEXT,
            headers,
            io.BytesIO(PROVIDER_TEXT.encode()),
        )

    monkeypatch.setattr(provider_module, "urlopen", fake_urlopen)


@pytest.mark.parametrize("status", [401, 403])
def test_a4_denied_maps_to_access_denied_without_provider_text(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    _failing(monkeypatch, status)
    with pytest.raises(ServiceError) as caught:
        _provider().list_issues(limit=1)
    assert caught.value.code is ErrorCode.ACCESS_DENIED
    assert caught.value.cause == f"provider_status={status}"
    assert PROVIDER_TEXT not in str(caught.value)
    assert SECRET not in str(caught.value)


def test_429_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _failing(monkeypatch, 429)
    with pytest.raises(ServiceError) as caught:
        _provider().list_issues(limit=1)
    assert caught.value.code is ErrorCode.PROVIDER_ERROR
    assert caught.value.cause == "provider_status=429"

import json
import os
import re
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from issue_tracker_contract.errors import ServiceError
from issue_tracker_contract.models import Issue, IssueUpdate
from team_4_issue_tracker_trello._common import (
    RATE_LIMITED_MESSAGE,
    REJECTED_MESSAGE,
    REQUEST_TIMEOUT_SECONDS,
    TIMEOUT_MESSAGE,
    UNAVAILABLE_MESSAGE,
    UNEXPECTED_RESPONSE_MESSAGE,
    UNREACHABLE_MESSAGE,
    access_denied,
    credentials_not_configured,
    malformed_issue_id,
    not_found,
    provider_error,
    target_not_configured,
)
from team_4_issue_tracker_trello._tracing import provider_span

# The format of a full Trello card ID. Used to reject IDs that cannot name a
# card before contacting Trello, and to check the ID of a created card.
CARD_ID_PATTERN = r"[0-9a-f]{24}"

# Where requests go. The OAuth 2.0 (bearer) host is the only one the Trello
# docs show for `Authorization: Bearer`; it is unconfirmed against the live
# service (see the product's docs/evidence/trello-oauth.md).
KEY_TOKEN_API_BASE = "https://api.trello.com/1"
BEARER_API_BASE = "https://trello.com/1"


def _setting(given: str | None, variable: str) -> str | None:
    """Return a constructor argument, or its environment variable if omitted.

    `None` means "use the environment". Any string, including `""`, is used
    as given; the callers treat an empty value as missing.
    """
    return os.environ.get(variable) if given is None else given


def _require_card_id(issue_id: str) -> None:
    """Reject an ID that cannot be a full Trello card ID as a missing issue.

    Runs before the credential check, so no request is attempted.
    """
    if not re.fullmatch(CARD_ID_PATTERN, issue_id):
        raise malformed_issue_id()


# Written as a card's description to mark the card a creation produced.
TOKEN_MARKER_PREFIX = "issue-service-creation-token:"
CREATION_TOKEN_PATTERN = r"[0-9a-f]{64}"


def _require_creation_token(creation_token: str) -> None:
    """Reject a token the service could not have produced (a programming error)."""
    if not re.fullmatch(CREATION_TOKEN_PATTERN, creation_token):
        raise ValueError("Creation token must be 64 lowercase hexadecimal characters")


def _token_marker(creation_token: str) -> str:
    return f"{TOKEN_MARKER_PREFIX}{creation_token}"


def _never_sent(exc: Exception) -> bool:
    """Whether a failure happened before the request could reach Trello.

    Only a failed DNS lookup or a refused connection proves this. A timeout,
    reset, or unreadable response may follow a card Trello already created.
    """
    reason = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(reason, (socket.gaierror, ConnectionRefusedError))


def _trello_headers(key: str | None, token: str | None) -> dict[str, str]:
    """Return request headers carrying the Trello key and token.

    Fails with `missing_credentials` if either is missing or empty.
    Credentials go in the Authorization header rather than the query string,
    so they never appear in request URLs or in HTTPError.url.
    """
    if not key or not token:
        raise credentials_not_configured()
    return {
        "Accept": "application/json",
        "Authorization": f'OAuth oauth_consumer_key="{key}", oauth_token="{token}"',
    }


def _bearer_headers(access_token: str | None) -> dict[str, str]:
    """Return request headers carrying an OAuth 2.0 access token.

    Fails with `missing_credentials` if the token is empty.
    """
    if not access_token:
        raise credentials_not_configured()
    return {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }


def _translate_request_failure(exc: Exception) -> ServiceError:
    """Translate a network failure or unusable Trello response.

    Only the exception's class name is kept: its message may contain the
    request URL or other provider details.
    """
    # A timeout may be raised directly or wrapped in a URLError.
    if isinstance(exc, TimeoutError) or (
        isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)
    ):
        return provider_error(TIMEOUT_MESSAGE, "timeout")
    if isinstance(exc, OSError):
        return provider_error(UNREACHABLE_MESSAGE, type(exc).__name__)
    return provider_error(UNEXPECTED_RESPONSE_MESSAGE, type(exc).__name__)


def _translate_http_error(
    exc: HTTPError, *, missing_means_not_found: bool
) -> ServiceError:
    """Translate a Trello HTTP rejection into a service error.

    Only the status code is kept: the response body is provider data.
    """
    exc.close()
    cause = f"provider_status={exc.code}"
    if exc.code == 404 and missing_means_not_found:
        return not_found(cause)
    if exc.code in (401, 403):
        return access_denied(cause)
    if exc.code == 429:
        return provider_error(RATE_LIMITED_MESSAGE, cause)
    if exc.code >= 500:
        return provider_error(UNAVAILABLE_MESSAGE, cause)
    return provider_error(REJECTED_MESSAGE, cause)


def _created_card_to_issue(card: Any) -> Issue:
    """Convert a created, looked-up or listed card body into an Issue, checking its ID."""
    if not re.fullmatch(CARD_ID_PATTERN, card["id"]):
        raise ValueError("Unexpected card ID")
    if not isinstance(card["name"], str):
        raise TypeError("Unexpected card name")
    return Issue(id=card["id"], title=card["name"])


def _card_to_issue(card: Any, issue_id: str) -> Issue:
    """Convert a Trello card body into an Issue for the requested ID.

    A body that is not a card, or is a different card, is reported as an
    unusable provider response.
    """
    try:
        issue = Issue(id=card["id"], title=card["name"])
        if issue.id != issue_id:
            raise ValueError("Unexpected card ID")
    except (ValueError, KeyError, TypeError) as exc:
        raise _translate_request_failure(exc) from None
    return issue


class TrelloIssueProvider:
    """`IssueProvider` backed by Trello's REST API.

    Opens one connection per request, so it holds nothing to release.

    `api_key` and `token` identify the Trello account used for every request.
    `list_id` is the one list that `list_issues`, `create_issue`,
    `create_tagged_issue`, `find_tagged_issue` and `ping` work in;
    `get_issue`, `update_issue` and `delete_issue` address a card by ID and
    use only the credentials.

    An omitted argument (`None`) falls back to `TRELLO_API_KEY`,
    `TRELLO_TOKEN` or `TRELLO_LIST_ID`, read when each call runs, exactly as
    in 1.0.0. An empty string counts as missing and does not fall back.
    Nothing is checked at construction: a missing key or token fails when a
    call runs (`missing_credentials`), and a missing list when a
    list-dependent call runs (`missing_target_list`).

    `access_token` is an OAuth 2.0 access token, used instead of the key and
    token: every request then carries `Authorization: Bearer <token>` and goes
    to `BEARER_API_BASE`, and the key and token variables are never read.
    Passing it together with `api_key` or `token` raises `ValueError`.

    Providers built with different arguments share no state, so one process
    can serve several Trello accounts and lists at once.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        token: str | None = None,
        list_id: str | None = None,
        access_token: str | None = None,
    ) -> None:
        if access_token is not None and (api_key is not None or token is not None):
            raise ValueError("Pass either access_token or api_key and token, not both")
        self._access_token = access_token
        self._api_key = api_key
        self._token = token
        self._list_id = list_id

    @property
    def _base(self) -> str:
        """The API base for this provider's authentication mode."""
        return KEY_TOKEN_API_BASE if self._access_token is None else BEARER_API_BASE

    def _headers(self) -> dict[str, str]:
        """Request headers for this provider's account, or fail if unconfigured."""
        if self._access_token is not None:
            return _bearer_headers(self._access_token)
        return _trello_headers(
            _setting(self._api_key, "TRELLO_API_KEY"),
            _setting(self._token, "TRELLO_TOKEN"),
        )

    def _target_list_id(self) -> str:
        """Return this provider's list, or fail if it is missing."""
        list_id = _setting(self._list_id, "TRELLO_LIST_ID")
        if not list_id:
            raise target_not_configured("list")
        return list_id

    def close(self) -> None:
        """Nothing to release: each request opens and closes its own connection."""

    def ping(self) -> bool:
        """Read the configured list's ID; True only if Trello answers with it."""
        try:
            request = Request(
                f"{self._base}/lists/{self._target_list_id()}?fields=id",
                headers=self._headers(),
                method="GET",
            )
            with (
                provider_span("trello.request"),
                urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response,
            ):
                body = json.load(response)
            return isinstance(body, dict) and isinstance(body.get("id"), str)
        except (ServiceError, OSError, ValueError):
            # Missing configuration (ServiceError), an HTTP or network failure
            # (OSError, including HTTPError and timeouts) or a body that is not
            # JSON (ValueError) all count as unreachable. Nothing about the
            # failure is kept since it is provider data.
            return False

    def get_issue(self, issue_id: str, *, fresh: bool = False) -> Issue:
        """Retrieve a Trello card.

        This adapter saves no results, so every call reads from Trello and
        `fresh` needs no handling.
        """
        card = self._send_card_request("GET", issue_id, {"fields": "id,name"})
        return _card_to_issue(card, issue_id)

    def update_issue(self, issue_id: str, changes: IssueUpdate) -> Issue:
        """Update a Trello card and convert the result into an Issue."""
        params: dict[str, str] = {}
        if changes.title is not None:
            params["name"] = changes.title
        card = self._send_card_request("PUT", issue_id, params)
        return _card_to_issue(card, issue_id)

    def delete_issue(self, issue_id: str) -> None:
        """Permanently delete a Trello card."""
        self._send_card_request("DELETE", issue_id)

    def create_issue(self, title: str) -> Issue:
        """Create a Trello card in the configured list and convert it into an Issue."""
        return self._create_card(title)

    def create_tagged_issue(self, title: str, creation_token: str) -> Issue:
        """Create a card whose description carries the creation token.

        The marker is the card's whole description, so `find_tagged_issue()`
        can find the card again after a lost response or a restart.
        """
        _require_creation_token(creation_token)
        return self._create_card(title, desc=_token_marker(creation_token))

    def find_tagged_issue(self, creation_token: str) -> Issue | None:
        """Find the oldest card in the target list marked with the token.

        Archived cards are included: an archived card was still created.
        """
        _require_creation_token(creation_token)
        cards = self._list_cards(fields="id,name,desc", card_filter="all")
        marker = _token_marker(creation_token)
        try:
            matches = [
                _created_card_to_issue(card)
                for card in cards
                if isinstance(card, dict)
                and isinstance(card.get("desc"), str)
                and marker in card["desc"].splitlines()
            ]
        except (ValueError, KeyError, TypeError) as exc:
            raise _translate_request_failure(exc) from None
        if not matches:
            return None
        # Trello card IDs begin with their creation time, so the smallest ID
        # is the oldest card.
        return min(matches, key=lambda issue: issue.id)

    def list_issues(self, *, limit: int) -> list[Issue]:
        """List the open cards in the target list, newest first.

        Archived cards are left out. Trello returns the whole list in board
        order with no limit, so the cards are sorted and cut here.
        """
        cards = self._list_cards(fields="id,name", card_filter="open")
        try:
            issues = [_created_card_to_issue(card) for card in cards]
        except (ValueError, KeyError, TypeError) as exc:
            raise _translate_request_failure(exc) from None
        # Trello card IDs begin with their creation time, so sorting by ID
        # puts the newest card first.
        issues.sort(key=lambda issue: issue.id, reverse=True)
        return issues[:limit]

    def _list_cards(self, *, fields: str, card_filter: str) -> list[Any]:
        """Fetch the target list's cards as decoded JSON, unchecked beyond being a list.

        A Trello 404 here means the configured list is wrong, not a missing
        issue, so it is reported as a provider failure.
        """
        headers = self._headers()
        list_id = self._target_list_id()
        params = urlencode({"fields": fields, "filter": card_filter})
        request = Request(
            f"{self._base}/lists/{list_id}/cards?{params}",
            headers=headers,
            method="GET",
        )
        try:
            with (
                provider_span("trello.request"),
                urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response,
            ):
                cards = json.load(response)
            if not isinstance(cards, list):
                raise TypeError("Unexpected card list")
        except HTTPError as exc:
            raise _translate_http_error(exc, missing_means_not_found=False) from None
        except (URLError, OSError, ValueError, TypeError) as exc:
            raise _translate_request_failure(exc) from None
        return cards

    def _create_card(self, title: str, desc: str | None = None) -> Issue:
        """Send one card creation request and report whether a failure is certain."""
        headers = self._headers()
        list_id = self._target_list_id()

        fields = {"idList": list_id, "name": title}
        if desc is not None:
            fields["desc"] = desc
        params = urlencode(fields)

        request = Request(
            f"{self._base}/cards?{params}",
            headers=headers,
            method="POST",
        )
        try:
            with (
                provider_span("trello.request"),
                urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response,
            ):
                card = json.load(response)
            return _created_card_to_issue(card)
        except HTTPError as exc:
            # A Trello 404 here means the configured list is wrong, not a
            # missing issue, so it is reported as a provider failure.
            error = _translate_http_error(exc, missing_means_not_found=False)
            # Trello rejects a 4xx request without creating a card; after a
            # 5xx it is not known whether the card was stored.
            error.may_have_applied = exc.code >= 500
            raise error from None
        except (URLError, OSError, ValueError, KeyError, TypeError) as exc:
            error = _translate_request_failure(exc)
            error.may_have_applied = not _never_sent(exc)
            raise error from None

    def _send_card_request(
        self, method: str, issue_id: str, params: dict[str, str] | None = None
    ) -> Any:
        """Send one card request with shared authentication and error mapping.

        Returns the decoded JSON body, or None for DELETE (which has no card
        body). Send any returned cards to `_card_to_issue()` to turn a card body into an Issue.
        """
        _require_card_id(issue_id)
        headers = self._headers()

        url = f"{self._base}/cards/{issue_id}"
        if params:
            url += f"?{urlencode(params)}"
        request = Request(url, headers=headers, method=method)
        try:
            with (
                provider_span("trello.request"),
                urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response,
            ):
                if method == "DELETE":
                    return None
                return json.load(response)
        except HTTPError as exc:
            raise _translate_http_error(exc, missing_means_not_found=True) from None
        except (URLError, OSError, ValueError) as exc:
            raise _translate_request_failure(exc) from None

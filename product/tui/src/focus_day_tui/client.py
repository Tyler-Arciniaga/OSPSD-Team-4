"""The product API over HTTP, and its responses as plain values.

Response shapes are those documented in product/docs/DESIGN.md (4.1 and
Issue status) and product/docs/ERRORS.md. Anything else, a network failure or a timeout is
returned as a `RequestFailure`, never raised, so the UI always has
something to show.

Signed requests (#108): every request but `/readyz` and the sign-in
endpoints sends `Authorization: Bearer <access token>`. The access token is
refreshed ahead of time when it expires within a minute, and once after a
401; one refresh runs at a time, and requests that were waiting for it use
its result. When the session has ended (the refresh is refused too), the
stored credential is deleted and `sign_in_needed` is awaited: the app shows
the sign-in screen and returns once the person is signed in again, and the
request is retried once, unless another account signed in. A 403
`reauthentication_required` does the same.

Before refreshing, the stored entry is read again: another focus-day on the
same device shares it, and if it has already refreshed, its tokens are used
instead (replaying the replaced refresh token would revoke the session).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import httpx

from focus_day_tui.credentials import (
    Credential,
    CredentialStore,
    CredentialStoreError,
    InsecureCredentialFile,
    MemoryStore,
)

TRACE_HEADER = "X-Trace-ID"


class _Unexpected(Exception):
    """The body does not have the documented shape."""


@dataclass(frozen=True)
class ApiError:
    code: str
    message: str
    step: str | None = None
    retryable: bool = False
    may_have_applied: bool = False
    details: tuple[tuple[str, str], ...] = ()
    # For `reconnect_required` (ERRORS.md): `details` is an object naming the
    # provider and why, not a list of fields.
    provider: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Step:
    name: str
    status: str
    error: ApiError | None = None


@dataclass(frozen=True)
class Block:
    issue_id: str
    title: str
    start: str
    end: str


@dataclass(frozen=True)
class Skipped:
    """An issue the service left out because a teammate (`owner`, a display
    name) planned it on `day`, within the claim window."""

    issue_id: str
    title: str
    owner: str
    day: str


@dataclass(frozen=True)
class Plan:
    blocks: tuple[Block, ...]
    unscheduled: tuple[str, ...]
    # The plan exactly as received, sent back unchanged in `replay`.
    raw: dict[str, Any] = field(compare=False)


@dataclass(frozen=True)
class AgentProposal:
    approval_id: UUID | None
    day: str
    plan: Plan
    doc_preview: str
    calendar_titles: dict[str, str] | None = None
    skipped: tuple[Skipped, ...] = ()


@dataclass(frozen=True)
class ProgressReview:
    approval_id: UUID | None
    day: str
    reports: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    descriptions: tuple[str, ...]


def _issue_titles(value: object) -> dict[str, str]:
    """Display titles by issue ID. Older servers omit them: never an error."""
    if not isinstance(value, dict):
        return {}
    return {
        key: " ".join(title.split())
        for key, title in value.items()
        if isinstance(key, str) and isinstance(title, str) and title.strip()
    }


def _issue_label(issue: str, titles: dict[str, str]) -> str:
    title = titles.get(issue)
    if not title:
        return issue
    short = f"{issue[:8]}…" if len(issue) > 8 else issue
    return f"{title} ({short})"


def _describe_action(action: dict[str, Any], titles: dict[str, str]) -> str:
    issue = _issue_label(_str(action.get("issue_id")), titles)
    match action.get("type"):
        case "record_remaining":
            remaining = _optional_int(action.get("remaining_percent"))
            if remaining is None or not 1 <= remaining <= 99:
                raise _Unexpected
            return f"Record {remaining}% remaining on {issue}"
        case "mark_block_done":
            return f"Mark the calendar block done for {issue}"
        case "delete_issue":
            return f"Delete tracker card {issue}"
        case _:
            raise _Unexpected


@dataclass(frozen=True)
class AgentReply:
    answer: str
    proposal: AgentProposal | ProgressReview | None = None


@dataclass(frozen=True)
class FocusDayResult:
    """A documented focus-day body: a proposal or a booking (200), or a step
    failure."""

    http_status: int
    status: str  # proposed, ok, partial or failed
    steps: tuple[Step, ...]
    plan: Plan | None
    created: dict[str, str]
    doc_path: str | None
    failed_step: str | None
    error: ApiError | None
    trace_id: str | None = None
    # A proposal's approval, sent back with the confirm (#116).
    approval_id: str | None = None
    # The connections the run used, sent back in `replay` (#116).
    connection_ids: dict[str, str] | None = None
    doc_preview: str | None = None
    calendar_titles: dict[str, str] | None = None
    # Issues a teammate planned recently; empty when none or not listed.
    skipped: tuple[Skipped, ...] = ()

    @property
    def proposes(self) -> bool:
        """Whether `plan` is shown as waiting for approval: a proposal, or
        the recomputed plan of a confirm refused because the plan changed
        (ERRORS.md, 412 on `plan`; its approval was used up, so it is
        proposed again before it can be booked). Nothing of it is booked."""
        if self.status == "proposed":
            return True
        return (
            self.plan is not None
            and self.failed_step == "plan"
            and self.error is not None
            and self.error.code == "precondition_failed"
        )


def reconnect_provider(error: ApiError | None) -> str | None:
    """The provider to reconnect, when `error` is 409 `reconnect_required`."""
    if error is not None and error.code == "reconnect_required":
        return error.provider
    return None


def needs_trello_list(error: ApiError | None) -> bool:
    """Whether `error` is the 412 for a Trello list that was never chosen."""
    return (
        error is not None
        and error.code == "precondition_failed"
        and any(name == "list_id" for name, _ in error.details)
    )


FailureKind = Literal["error", "unreachable", "timeout", "unexpected", "signed_out"]


@dataclass(frozen=True)
class RequestFailure:
    """No focus-day body: a plain HW1 error, no answer, or an unknown shape.

    `signed_out`: the session ended and nobody was there to sign in again
    (`focus-day --sign-out-all`, or a client without `sign_in_needed`).
    """

    kind: FailureKind
    http_status: int | None = None
    error: ApiError | None = None
    trace_id: str | None = None


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise _Unexpected
    return value


def _calendar_titles(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    return {key: _str(title) for key, title in _dict(value).items()}


def _bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise _Unexpected
    return value


def _dict(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Unexpected
    return value


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Unexpected
    return value


def _day(value: object) -> date:
    try:
        return date.fromisoformat(_str(value))
    except ValueError:
        raise _Unexpected from None


def _moment(value: object) -> datetime:
    try:
        moment = datetime.fromisoformat(_str(value))
    except ValueError:
        raise _Unexpected from None
    if moment.tzinfo is None:
        raise _Unexpected
    return moment


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise _Unexpected
    return value


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def parse_error(value: object) -> ApiError:
    data = _dict(value)
    details = data.get("details") or []
    if isinstance(details, dict):
        return ApiError(
            code=_str(data.get("code")),
            message=_str(data.get("message")),
            step=None if data.get("step") is None else _str(data["step"]),
            retryable=_bool(data.get("retryable", False)),
            may_have_applied=_bool(data.get("may_have_applied", False)),
            provider=_optional_str(details.get("provider")),
            reason=_optional_str(details.get("reason")),
        )
    return ApiError(
        code=_str(data.get("code")),
        message=_str(data.get("message")),
        step=None if data.get("step") is None else _str(data["step"]),
        retryable=_bool(data.get("retryable", False)),
        may_have_applied=_bool(data.get("may_have_applied", False)),
        details=tuple(
            (_str(_dict(item).get("field")), _str(item.get("message")))
            for item in _list(details)
        ),
    )


def parse_plan(value: object) -> Plan:
    data = _dict(value)
    blocks = tuple(
        Block(
            issue_id=_str(_dict(item).get("issue_id")),
            title=_str(item.get("title")),
            start=_str(item.get("start")),
            end=_str(item.get("end")),
        )
        for item in _list(data.get("blocks"))
    )
    unscheduled = tuple(
        _str(_dict(item).get("issue_id")) for item in _list(data.get("unscheduled"))
    )
    return Plan(blocks=blocks, unscheduled=unscheduled, raw=data)


def parse_skipped(value: object) -> tuple[Skipped, ...]:
    """`skipped_issues`; null or absent (not listed, or an older service) is
    empty."""
    if value is None:
        return ()
    return tuple(
        Skipped(
            issue_id=_str(_dict(item).get("issue_id")),
            title=_str(item.get("title")),
            owner=_str(item.get("owner")),
            day=_str(item.get("day")),
        )
        for item in _list(value)
    )


def plan_or_none(value: object) -> Plan | None:
    """A plan, or None when `value` is not one (for plans read back from disk)."""
    try:
        return parse_plan(value)
    except _Unexpected:
        return None


def parse_focus_day(
    http_status: int, body: object, trace_id: str | None = None
) -> FocusDayResult | RequestFailure:
    """A focus-day body, a plain HW1 error, or an unexpected response."""
    try:
        data = _dict(body)
        if "steps" not in data:
            if http_status >= 400 and "error" in data:
                return RequestFailure(
                    "error", http_status, parse_error(data["error"]), trace_id
                )
            raise _Unexpected
        status = _str(data.get("status"))
        if (http_status == 200) != (status in ("proposed", "ok")) or status not in (
            "proposed",
            "ok",
            "partial",
            "failed",
        ):
            raise _Unexpected
        steps = tuple(
            Step(
                name=_str(_dict(item).get("name")),
                status=_str(item.get("status")),
                error=None if item.get("error") is None else parse_error(item["error"]),
            )
            for item in _list(data.get("steps"))
        )
        # A proposal has no `created` or `doc`: nothing was booked.
        proposed = status == "proposed"
        raw_created = data.get("created", {}) if proposed else data.get("created")
        created = {_str(key): _str(value) for key, value in _dict(raw_created).items()}
        plan = None if data.get("plan") is None else parse_plan(data["plan"])
        doc = data.get("doc")
        error = None if data.get("error") is None else parse_error(data["error"])
        if proposed and (plan is None or created or doc is not None):
            raise _Unexpected
        approval_id = _str(data.get("approval_id")) if proposed else None
        doc_preview = _str(data.get("doc_preview")) if proposed else None
        raw_ids = data.get("connection_ids")
        connection_ids = (
            None
            if raw_ids is None
            else {_str(key): _str(value) for key, value in _dict(raw_ids).items()}
        )
        if status == "ok" and doc is None:
            raise _Unexpected
        if status in ("partial", "failed") and error is None:
            raise _Unexpected
        return FocusDayResult(
            http_status=http_status,
            status=status,
            steps=steps,
            plan=plan,
            created=created,
            doc_path=None if doc is None else _str(_dict(doc).get("path")),
            failed_step=None
            if data.get("failed_step") is None
            else _str(data["failed_step"]),
            error=error,
            trace_id=trace_id,
            approval_id=approval_id,
            connection_ids=connection_ids,
            doc_preview=doc_preview,
            calendar_titles=_calendar_titles(data.get("calendar_titles"))
            if proposed
            else None,
            skipped=parse_skipped(data.get("skipped_issues")),
        )
    except _Unexpected:
        return RequestFailure("unexpected", http_status, trace_id=trace_id)


@dataclass(frozen=True)
class IssueRef:
    issue_id: str
    title: str


@dataclass(frozen=True)
class Scheduled:
    """The owner's block on the queried day; both ends carry an offset."""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class StatusAnswered:
    """200 `answered`: what the owner's saved plan says about the issue."""

    issue: IssueRef
    owner: str
    owner_is_you: bool
    day: date
    scheduled: Scheduled | None
    remaining_percent: int | None
    last_planned_day: date
    passed_without_report: bool


@dataclass(frozen=True)
class StatusNoPlan:
    """200 `no_approved_plan`: the issue exists, but no saved plan has it."""

    issue: IssueRef


@dataclass(frozen=True)
class StatusAmbiguous:
    """200 `ambiguous`: several titles matched, in the API's order."""

    matches: tuple[IssueRef, ...]


IssueStatus = StatusAnswered | StatusNoPlan | StatusAmbiguous


def _issue(value: object) -> IssueRef:
    data = _dict(value)
    return IssueRef(issue_id=_str(data.get("issue_id")), title=_str(data.get("title")))


def _scheduled(value: object) -> Scheduled:
    data = _dict(value)
    block = Scheduled(start=_moment(data.get("start")), end=_moment(data.get("end")))
    if block.end <= block.start:
        raise _Unexpected
    return block


def parse_issue_status(
    http_status: int, body: object, trace_id: str | None = None
) -> IssueStatus | RequestFailure:
    """One of the three 200 answers, an error body, or an unexpected response."""
    try:
        data = _dict(body)
        if http_status >= 400:
            if "error" not in data:
                raise _Unexpected
            return RequestFailure(
                "error", http_status, parse_error(data["error"]), trace_id
            )
        if http_status != 200:
            raise _Unexpected
        match data.get("status"):
            case "answered":
                scheduled = data.get("scheduled")
                passed = _bool(data.get("passed_without_report"))
                remaining = _optional_int(data.get("remaining_percent"))
                if remaining is not None and not 0 <= remaining <= 100:
                    raise _Unexpected
                return StatusAnswered(
                    issue=_issue(data.get("issue")),
                    owner=_str(data.get("owner")),
                    # Older servers do not send it.
                    owner_is_you=data.get("owner_is_you") is True,
                    day=_day(data.get("day")),
                    scheduled=None if scheduled is None else _scheduled(scheduled),
                    remaining_percent=remaining,
                    last_planned_day=_day(data.get("last_planned_day")),
                    passed_without_report=passed,
                )
            case "no_approved_plan":
                return StatusNoPlan(issue=_issue(data.get("issue")))
            case "ambiguous":
                return StatusAmbiguous(
                    matches=tuple(_issue(item) for item in _list(data.get("matches")))
                )
        raise _Unexpected
    except _Unexpected:
        return RequestFailure("unexpected", http_status, trace_id=trace_id)


@dataclass(frozen=True)
class Connection:
    """One provider's connection (`GET /v1/connections`)."""

    provider: str
    status: str  # connected, reconnect_required or not_connected
    account_label: str | None
    list_id: str | None  # Trello's chosen list; the API has no names


@dataclass(frozen=True)
class TrelloList:
    list_id: str
    list_name: str


@dataclass(frozen=True)
class TrelloBoard:
    board_id: str
    board_name: str
    lists: tuple[TrelloList, ...]


@dataclass(frozen=True)
class Disconnected:
    """What `DELETE /v1/connections/{provider}` answered."""

    revoked_at_provider: bool
    revoke_url: str | None


@dataclass(frozen=True)
class Account:
    id: str
    display_name: str


def parse_connection(value: object) -> Connection:
    data = _dict(value)
    settings = data.get("settings")
    list_id = _dict(settings).get("list_id") if settings else None
    return Connection(
        provider=_str(data.get("provider")),
        status=_str(data.get("status")),
        account_label=_optional_str(data.get("account_label")),
        list_id=_optional_str(list_id),
    )


def _parse_connections(status: int, body: object) -> tuple[Connection, ...]:
    if status != 200:
        raise _Unexpected
    return tuple(
        parse_connection(item) for item in _list(_dict(body).get("connections"))
    )


def _parse_authorize_url(status: int, body: object) -> str:
    if status != 200:
        raise _Unexpected
    return _str(_dict(body).get("authorize_url"))


def _parse_disconnected(status: int, body: object) -> Disconnected:
    if status == 204:
        return Disconnected(True, None)
    if status != 200:
        raise _Unexpected
    data = _dict(body)
    return Disconnected(
        _bool(data.get("revoked_at_provider")), _optional_str(data.get("revoke_url"))
    )


def _parse_boards(status: int, body: object) -> tuple[TrelloBoard, ...]:
    if status != 200:
        raise _Unexpected
    return tuple(
        TrelloBoard(
            board_id=_str(_dict(board).get("board_id")),
            board_name=_str(board.get("board_name")),
            lists=tuple(
                TrelloList(
                    _str(_dict(item).get("list_id")), _str(item.get("list_name"))
                )
                for item in _list(board.get("lists"))
            ),
        )
        for board in _list(body)
    )


def _parse_connection(status: int, body: object) -> Connection:
    if status != 200:
        raise _Unexpected
    return parse_connection(body)


def _parse_account(status: int, body: object) -> Account:
    if status != 200:
        raise _Unexpected
    data = _dict(body)
    return Account(_str(data.get("id")), _str(data.get("display_name")))


def _parse_deleted(status: int, body: object) -> None:
    if status != 204:
        raise _Unexpected


SESSION_ENDED = "Your session ended. Sign in again."
REAUTHENTICATE = "For this action, confirm it's you: sign in again."
NOT_SIGNED_IN = "You are not signed in on this device."
SIGNED_OUT = "Signed out."
SIGNED_OUT_EVERYWHERE = "Signed out everywhere: every session of your account ended."
SERVER_UNREACHED = (
    "Signed out on this device; the server could not be reached to revoke the session."
)
ALREADY_ENDED = (
    "Signed out on this device. Your session had already ended, so other "
    "devices were not signed out; sign in and choose Sign out everywhere again."
)
# Refresh ahead of time when the access token expires within this.
REFRESH_AHEAD = timedelta(seconds=60)

SignInNeeded = Callable[[str], Awaitable[None]]


def parse_tokens(body: object, now: datetime) -> Credential | None:
    """The `/auth/token` or `/auth/refresh` body as a credential."""
    try:
        data = _dict(body)
        user = _dict(data.get("user"))
        access_in = _optional_int(data.get("access_expires_in"))
        refresh_in = _optional_int(data.get("refresh_expires_in"))
        if access_in is None or refresh_in is None:
            raise _Unexpected
        return Credential(
            access_token=_str(data.get("access_token")),
            access_expires_at=now + timedelta(seconds=access_in),
            refresh_token=_str(data.get("refresh_token")),
            refresh_expires_at=now + timedelta(seconds=refresh_in),
            user_id=_str(user.get("id")),
            display_name=_str(user.get("display_name")),
        )
    except _Unexpected:
        return None


def _error_code(body: object) -> str | None:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code = body["error"].get("code")
        return code if isinstance(code, str) else None
    return None


Sent = tuple[int, object, str | None]


def _plain_failure(status: int, body: object, trace_id: str | None) -> RequestFailure:
    """A plain `{"error": {...}}` body, or an unexpected one."""
    try:
        return RequestFailure(
            "error", status, parse_error(_dict(_dict(body).get("error"))), trace_id
        )
    except _Unexpected:
        return RequestFailure("unexpected", status, trace_id=trace_id)


class ApiClient:
    """One short-lived HTTP client per call; `transport` is injected by tests.

    Holds the signed-in credential (loaded from `credentials` at start) and
    keeps `credentials` in step with it.
    """

    def __init__(
        self,
        base_url: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        credentials: CredentialStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self.credentials: CredentialStore = credentials or MemoryStore()
        self.credential: Credential | None = self.credentials.load()
        self.clock = clock
        # Set by the app: show the sign-in screen, return once signed in.
        self.sign_in_needed: SignInNeeded | None = None
        self._refresh_lock = asyncio.Lock()

    def for_store(self, credentials: CredentialStore) -> ApiClient:
        """Another client for the same API, holding `credentials`'s sign-in."""
        return ApiClient(
            self.base_url,
            self.timeout,
            self._transport,
            credentials=credentials,
            clock=self.clock,
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout, transport=self._transport
        )

    # The credential

    def adopt(self, credential: Credential) -> str | None:
        """Use and store `credential`; a warning when it could not be stored."""
        self.credential = credential
        try:
            self.credentials.save(credential)
        except CredentialStoreError as exc:
            return str(exc)
        return None

    def _stored(self) -> Credential | None:
        """What the store holds now; None when it cannot be read."""
        try:
            return self.credentials.load()
        except InsecureCredentialFile:
            return None

    def forget(self) -> None:
        self.credential = None
        self.credentials.clear()

    # Sending

    async def _raw(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        token: str | None = None,
    ) -> Sent | RequestFailure:
        """One request; the body is None when the response has none (204)."""
        headers = {"Authorization": f"Bearer {token}"} if token else None
        try:
            async with self._client() as client:
                response = await client.request(
                    method, path, json=body, params=params, headers=headers
                )
        except httpx.TimeoutException:
            return RequestFailure("timeout")
        except httpx.HTTPError:
            return RequestFailure("unreachable")
        trace_id = response.headers.get(TRACE_HEADER)
        if not response.content:
            return response.status_code, None, trace_id
        try:
            payload: object = response.json()
        except ValueError:
            return RequestFailure("unexpected", response.status_code, trace_id=trace_id)
        return response.status_code, payload, trace_id

    async def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        *,
        prompt: bool = True,
    ) -> Sent | RequestFailure:
        """A signed request: refreshed or signed in again as needed, and
        retried once after that. `prompt=False` never asks to sign in."""
        retried = False
        sender: str | None = None
        while True:
            token = await self._access_token(prompt)
            if isinstance(token, RequestFailure):
                return token
            assert self.credential is not None
            if sender is None:
                sender = self.credential.user_id
            elif self.credential.user_id != sender:
                # Another account signed in meanwhile: the request was made
                # as `sender`, so it is not repeated as someone else.
                return RequestFailure("signed_out", 401)
            sent = await self._raw(method, path, body, params, token)
            if retried or isinstance(sent, RequestFailure):
                return sent
            status, payload, _ = sent
            if status == 401:
                ended = await self._refresh(token, prompt)
                if ended is not None:
                    return ended
            elif status == 403 and _error_code(payload) == "reauthentication_required":
                if not prompt or self.sign_in_needed is None:
                    return sent
                await self._sign_in_again(REAUTHENTICATE, revoke=token)
            else:
                return sent
            retried = True

    async def _access_token(self, prompt: bool) -> str | RequestFailure:
        credential = self.credential
        if credential is None or credential.refresh_expires_at <= self.clock():
            if credential is not None:
                self.forget()  # the refresh token has expired too
            ended = await self._session_ended(prompt)
            if ended is not None:
                return ended
        elif credential.access_expires_at - self.clock() <= REFRESH_AHEAD:
            failure = await self._refresh(credential.access_token, prompt)
            if failure is not None:
                return failure
        assert self.credential is not None
        return self.credential.access_token

    async def _refresh(self, stale: str, prompt: bool) -> RequestFailure | None:
        """Replace the access token `stale`. None when there is a usable
        credential afterwards (refreshed here, by a request that got here
        first, or by signing in again)."""
        async with self._refresh_lock:
            credential = self.credential
            if credential is not None and credential.access_token != stale:
                return None  # another request already refreshed it
            if credential is not None:
                # Another focus-day on this device shares the stored entry and
                # may have refreshed it: refreshing again with our replaced
                # refresh token would make the API revoke the session.
                stored = self._stored()
                if (
                    stored is not None
                    and stored.user_id == credential.user_id
                    and stored.refresh_token != credential.refresh_token
                ):
                    self.credential = stored
                    return None
                sent = await self._raw(
                    "POST",
                    "/auth/refresh",
                    {"refresh_token": credential.refresh_token},
                )
                if isinstance(sent, RequestFailure):
                    return sent
                status, payload, trace_id = sent
                if status == 200:
                    renewed = parse_tokens(payload, self.clock())
                    if renewed is None:
                        return RequestFailure("unexpected", status, trace_id=trace_id)
                    self.adopt(renewed)
                    return None
                if status != 401:
                    error = _error_code(payload)
                    if error is None:
                        return RequestFailure("unexpected", status, trace_id=trace_id)
                    return RequestFailure(
                        "error", status, parse_error(_dict(payload)["error"]), trace_id
                    )
                self.forget()
        return await self._session_ended(prompt)

    async def _session_ended(self, prompt: bool) -> RequestFailure | None:
        if self.credential is not None:
            return None  # signed in again meanwhile
        self.forget()
        if not prompt or self.sign_in_needed is None:
            return RequestFailure("signed_out", 401)
        await self.sign_in_needed(SESSION_ENDED)
        if self.credential is not None:
            return None
        return RequestFailure("signed_out", 401)

    async def _sign_in_again(self, message: str, *, revoke: str) -> None:
        assert self.sign_in_needed is not None
        await self.sign_in_needed(message)
        if self.credential is not None and self.credential.access_token != revoke:
            # Best effort: the session this one replaces is not needed.
            await self._raw("POST", "/auth/logout", token=revoke)

    # Sign-in and sign-out

    async def exchange_code(
        self, code: str, code_verifier: str, redirect_uri: str
    ) -> Credential | RequestFailure:
        """`POST /auth/token`: the one-time login code for a session."""
        sent = await self._raw(
            "POST",
            "/auth/token",
            {
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
            },
        )
        if isinstance(sent, RequestFailure):
            return sent
        status, payload, trace_id = sent
        credential = parse_tokens(payload, self.clock()) if status == 200 else None
        if credential is not None:
            return credential
        if status >= 400 and _error_code(payload) is not None:
            return RequestFailure(
                "error", status, parse_error(_dict(payload)["error"]), trace_id
            )
        return RequestFailure("unexpected", status, trace_id=trace_id)

    async def sign_out(self, *, everywhere: bool = False) -> str:
        """Revoke this session (or all of the account's) and delete the local
        credential, whatever the server says. Returns what to tell the person."""
        credential = self.credential
        if credential is None:
            self.forget()
            return NOT_SIGNED_IN
        sent: Sent | RequestFailure
        if everywhere:
            # The server needs a valid session for this one: refresh if needed.
            sent = await self._send("POST", "/auth/logout-all", prompt=False)
        else:
            sent = await self._raw(
                "POST", "/auth/logout", token=credential.access_token
            )
        self.forget()
        if isinstance(sent, RequestFailure):
            if sent.kind in ("unreachable", "timeout"):
                return SERVER_UNREACHED
            status = sent.http_status
        else:
            status = sent[0]
            if status == 204:
                return SIGNED_OUT_EVERYWHERE if everywhere else SIGNED_OUT
        if everywhere and status == 401:
            return ALREADY_ENDED
        shown = "no answer" if status is None else f"HTTP {status}"
        return f"Signed out on this device; the server did not confirm it ({shown})."

    # Product endpoints

    async def ready(self) -> RequestFailure | None:
        """None when `GET /readyz` answers 200 (no sign-in needed)."""
        sent = await self._raw("GET", "/readyz")
        if isinstance(sent, RequestFailure):
            return sent
        status, _, trace_id = sent
        return (
            None
            if status == 200
            else RequestFailure("unexpected", status, None, trace_id)
        )

    async def focus_day(self, body: dict[str, Any]) -> FocusDayResult | RequestFailure:
        """Propose (no `confirm`), confirm, or replay: the body decides."""
        sent = await self._send("POST", "/v1/focus-day", body)
        if isinstance(sent, RequestFailure):
            return sent
        return parse_focus_day(*sent)

    async def issue_status(
        self,
        *,
        issue_id: str | None = None,
        title: str | None = None,
        day: str | None = None,
    ) -> IssueStatus | RequestFailure:
        """`GET /v1/issue-status` with the parameters that are given."""
        given = {"issue_id": issue_id, "title": title, "day": day}
        params = {name: value for name, value in given.items() if value is not None}
        sent = await self._send("GET", "/v1/issue-status", params=params)
        if isinstance(sent, RequestFailure):
            return sent
        return parse_issue_status(*sent)

    async def ask_agent(
        self,
        question: str,
        *,
        agent_base_url: str,
    ) -> AgentReply | RequestFailure:
        """Send a signed question and parse the answer and optional preview."""
        url = f"{agent_base_url.rstrip('/')}/v1/agent/messages"
        sent = await self._send("POST", url, {"question": question})
        return self._agent_reply(sent)

    async def review_state(
        self, *, agent_base_url: str, cancel: bool = False
    ) -> AgentReply | RequestFailure:
        url = f"{agent_base_url.rstrip('/')}/v1/agent/conversation"
        sent = await self._send("DELETE" if cancel else "GET", url, prompt=False)
        return self._agent_reply(sent)

    @staticmethod
    def _agent_reply(sent: Sent | RequestFailure) -> AgentReply | RequestFailure:
        if isinstance(sent, RequestFailure):
            return sent

        status, body, trace_id = sent
        if status != 200:
            return RequestFailure("error", status, trace_id=trace_id)

        try:
            data = _dict(body)
            answer = _str(data.get("answer"))
            if data.get("proposal") is None:
                return AgentReply(answer)

            proposal = _dict(data["proposal"])
            raw_id = proposal.get("approval_id")
            if "actions" in proposal:
                titles = _issue_titles(proposal.get("issue_titles"))
                actions = [_dict(a) for a in _list(proposal["actions"])]
                return AgentReply(
                    answer,
                    ProgressReview(
                        UUID(_str(raw_id)) if raw_id is not None else None,
                        _str(proposal.get("day")),
                        [_dict(r) for r in _list(proposal.get("reports"))],
                        actions,
                        tuple(_describe_action(a, titles) for a in actions),
                    ),
                )
            return AgentReply(
                answer,
                AgentProposal(
                    approval_id=UUID(_str(raw_id)) if raw_id is not None else None,
                    day=_str(proposal.get("day")),
                    plan=parse_plan(proposal.get("plan")),
                    doc_preview=_str(proposal.get("doc_preview")),
                    calendar_titles=_calendar_titles(proposal.get("calendar_titles")),
                    skipped=parse_skipped(proposal.get("skipped_issues")),
                ),
            )
        except _Unexpected, ValueError:
            return RequestFailure("unexpected", status, trace_id=trace_id)

    async def confirm_agent_focus_day(
        self, proposal: AgentProposal | ProgressReview, *, agent_base_url: str
    ) -> str | RequestFailure:
        """Submit the reviewed proposal through the signed agent client."""
        if proposal.approval_id is None:
            return RequestFailure("unexpected")

        url = f"{agent_base_url.rstrip('/')}/v1/agent/approvals/{proposal.approval_id}/confirm"
        body: dict[str, Any] = {"day": proposal.day}
        if isinstance(proposal, ProgressReview):
            body.update(reports=proposal.reports, actions=proposal.actions)
        else:
            body["approved_plan"] = proposal.plan.raw
        sent = await self._send("POST", url, body, prompt=False)
        if isinstance(sent, RequestFailure):
            return sent

        status, payload, trace_id = sent
        if status != 200:
            return RequestFailure("error", status, trace_id=trace_id)
        if isinstance(payload, dict) and isinstance(payload.get("answer"), str):
            return str(payload["answer"])
        return RequestFailure("unexpected", status, trace_id=trace_id)

    # Connections and account (#110, #111, #112)

    async def _call[T](
        self,
        method: str,
        path: str,
        parse: Callable[[int, object], T],
        body: dict[str, Any] | None = None,
    ) -> T | RequestFailure:
        """A signed request whose success body `parse` reads; a 4xx or 5xx
        is a plain error body."""
        sent = await self._send(method, path, body)
        if isinstance(sent, RequestFailure):
            return sent
        status, payload, trace_id = sent
        if status >= 400:
            return _plain_failure(status, payload, trace_id)
        try:
            return parse(status, payload)
        except _Unexpected:
            return RequestFailure("unexpected", status, trace_id=trace_id)

    async def connections(self) -> tuple[Connection, ...] | RequestFailure:
        return await self._call("GET", "/v1/connections", _parse_connections)

    async def connect(self, provider: str) -> str | RequestFailure:
        """`POST /v1/connections/{provider}`: the provider's authorize URL."""
        return await self._call(
            "POST", f"/v1/connections/{provider}", _parse_authorize_url
        )

    async def disconnect(self, provider: str) -> Disconnected | RequestFailure:
        return await self._call(
            "DELETE", f"/v1/connections/{provider}", _parse_disconnected
        )

    async def trello_lists(self) -> tuple[TrelloBoard, ...] | RequestFailure:
        return await self._call("GET", "/v1/connections/trello/lists", _parse_boards)

    async def choose_trello_list(self, list_id: str) -> Connection | RequestFailure:
        return await self._call(
            "PUT",
            "/v1/connections/trello/settings",
            _parse_connection,
            {"list_id": list_id},
        )

    async def me(self) -> Account | RequestFailure:
        return await self._call("GET", "/v1/me", _parse_account)

    async def rename(self, display_name: str) -> Account | RequestFailure:
        """`PATCH /v1/me`; the stored sign-in takes the new name."""
        account = await self._call(
            "PATCH", "/v1/me", _parse_account, {"display_name": display_name}
        )
        if not isinstance(account, RequestFailure) and self.credential is not None:
            self.adopt(replace(self.credential, display_name=account.display_name))
        return account

    async def delete_account(self) -> None | RequestFailure:
        """`DELETE /v1/me`; the caller forgets the credential."""
        return await self._call("DELETE", "/v1/me", _parse_deleted, {"confirm": True})

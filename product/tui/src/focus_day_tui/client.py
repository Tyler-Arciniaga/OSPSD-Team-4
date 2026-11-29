"""The product API over HTTP, and its responses as plain values.

Response shapes are those documented in product/docs/DESIGN.md (4.1 and
Issue status) and product/docs/ERRORS.md. Anything else, a network failure or a timeout is
returned as a `RequestFailure`, never raised, so the UI always has
something to show.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

import httpx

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
class Plan:
    blocks: tuple[Block, ...]
    unscheduled: tuple[str, ...]
    # The plan exactly as received, sent back unchanged in `replay`.
    raw: dict[str, Any] = field(compare=False)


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

    @property
    def proposes(self) -> bool:
        """Whether `plan` waits for approval: a proposal, or the recomputed
        plan of a confirm refused because the plan changed (ERRORS.md, 412 on
        `plan`). Nothing of it is booked."""
        if self.status == "proposed":
            return True
        return (
            self.plan is not None
            and self.failed_step == "plan"
            and self.error is not None
            and self.error.code == "precondition_failed"
        )


FailureKind = Literal["error", "unreachable", "timeout", "unexpected"]


@dataclass(frozen=True)
class RequestFailure:
    """No focus-day body: a plain HW1 error, no answer, or an unknown shape."""

    kind: FailureKind
    http_status: int | None = None
    error: ApiError | None = None
    trace_id: str | None = None


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise _Unexpected
    return value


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


def parse_error(value: object) -> ApiError:
    data = _dict(value)
    details = data.get("details") or []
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


class ApiClient:
    """One short-lived HTTP client per call; `transport` is injected by tests."""

    def __init__(
        self,
        base_url: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout, transport=self._transport
        )

    async def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, object, str | None] | RequestFailure:
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=body, params=params)
        except httpx.TimeoutException:
            return RequestFailure("timeout")
        except httpx.HTTPError:
            return RequestFailure("unreachable")
        trace_id = response.headers.get(TRACE_HEADER)
        try:
            payload: object = response.json()
        except ValueError:
            return RequestFailure("unexpected", response.status_code, trace_id=trace_id)
        return response.status_code, payload, trace_id

    async def ready(self) -> RequestFailure | None:
        """None when `GET /readyz` answers 200."""
        sent = await self._send("GET", "/readyz")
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

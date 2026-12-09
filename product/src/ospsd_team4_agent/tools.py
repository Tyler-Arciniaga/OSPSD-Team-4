"""Tools the agent can use to call the product API."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ospsd_team4_product.config import MAX_MINUTES
from ospsd_team4_product.models import (
    ClockTime,
    FocusDayRequest,
    IssueStatusQuery,
    ProgressErrorResponse,
)


async def get_issue_status(
    client: httpx.AsyncClient,
    query: IssueStatusQuery,
    timezone: str | None = None,
) -> dict[str, object]:
    """Look up an issue by ID or title, optionally for a specific day.

    For an answered status with a block, `scheduled_local` gives the block's
    day and start and end as HH:MM in `timezone`, so the model reads them
    instead of converting the UTC offsets."""
    if (query.issue_id is None) == (query.title is None):
        raise ValueError("Provide exactly one of issue_id or title.")

    response = await client.get(
        "/v1/issue-status",
        params=query.model_dump(exclude_none=True),
    )
    if not response.is_client_error or response.status_code in (401, 403, 409):
        response.raise_for_status()

    result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Expected an issue-status object from the product API.")
    scheduled = result.get("scheduled")
    if (
        timezone is not None
        and result.get("status") == "answered"
        and isinstance(scheduled, dict)
    ):
        result["scheduled_local"] = _local_block(scheduled, ZoneInfo(timezone))
    return result


def _local_block(scheduled: dict[str, object], zone: ZoneInfo) -> dict[str, str]:
    start = datetime.fromisoformat(str(scheduled["start"])).astimezone(zone)
    end = datetime.fromisoformat(str(scheduled["end"])).astimezone(zone)
    return {
        "day": start.date().isoformat(),
        "start": f"{start:%H:%M}",
        "end": f"{end:%H:%M}",
        "timezone": zone.key,
    }


class ProgressReportInput(BaseModel):
    """One issue's remaining work, as expected by the progress endpoint."""

    model_config = ConfigDict(extra="forbid")

    issue_id: str = Field(min_length=1)
    remaining_percent: int = Field(strict=True, ge=0, le=99)


class ClockRange(BaseModel):
    """A same-day span in the user's local time, as 24-hour HH:MM."""

    model_config = ConfigDict(extra="forbid")

    start: ClockTime
    end: ClockTime

    @model_validator(mode="after")
    def _ordered(self) -> ClockRange:
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class FocusDayOptions(BaseModel):
    """Optional planner inputs. Absent fields keep the product's defaults."""

    model_config = ConfigDict(extra="forbid")

    busy: list[ClockRange] | None = Field(default=None, max_length=20)
    working_window: ClockRange | None = None
    default_minutes: int | None = Field(default=None, ge=1, le=MAX_MINUTES)

    def is_set(self) -> bool:
        return any(
            value is not None
            for value in (self.busy, self.working_window, self.default_minutes)
        )


def _timestamp(day: date, clock: str, zone: ZoneInfo) -> str:
    hour, minute = clock.split(":")
    local = datetime.combine(day, time(int(hour), int(minute)), tzinfo=zone)
    return local.isoformat()


def focus_day_request(
    day: date,
    options: FocusDayOptions,
    timezone: str | None,
) -> FocusDayRequest:
    """The product request for a day and options.

    Propose and confirm both build it here, so the product sees the same
    fields and accepts the approval. Busy times become RFC 3339 timestamps
    with an offset from `day` in `timezone`.
    """
    fields: dict[str, object] = {"day": day.isoformat()}
    if options.is_set() and timezone is not None:
        fields["timezone"] = timezone
        zone = ZoneInfo(timezone)
        if options.busy:
            fields["busy"] = [
                {
                    "start": _timestamp(day, span.start, zone),
                    "end": _timestamp(day, span.end, zone),
                }
                for span in options.busy
            ]
    if options.working_window is not None:
        fields["working_window"] = options.working_window.model_dump()
    if options.default_minutes is not None:
        fields["default_minutes"] = options.default_minutes
    return FocusDayRequest.model_validate(fields)


async def _post_preview(
    client: httpx.AsyncClient,
    path: str,
    payload: dict[str, object],
) -> dict[str, object]:
    """Request a preview and return the product API's proposal."""
    response = await client.post(path, json={**payload, "confirm": False})
    response.raise_for_status()

    result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Expected a proposal object from the product API.")
    if result.get("status") != "proposed":
        raise ValueError("The product API did not return a proposal.")
    return result


async def propose_focus_day(
    client: httpx.AsyncClient,
    *,
    day: date,
    options: FocusDayOptions | None = None,
    timezone: str | None = None,
) -> dict[str, object]:
    """Preview a focus-day plan for the signed-in user."""
    request = focus_day_request(day, options or FocusDayOptions(), timezone)
    return await _post_preview(
        client,
        "/v1/focus-day",
        request.model_dump(mode="json", exclude_none=True),
    )


async def propose_progress(
    client: httpx.AsyncClient,
    *,
    day: date,
    reports: list[ProgressReportInput],
) -> dict[str, object]:
    """Preview progress updates for issues in the signed-in user's approved plan."""
    if not reports:
        raise ValueError("Provide at least one progress report.")

    try:
        return await _post_preview(
            client,
            "/v1/progress",
            {
                "day": day.isoformat(),
                "reports": [report.model_dump() for report in reports],
            },
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        try:
            failure = ProgressErrorResponse.model_validate_json(exc.response.content)
        except ValidationError:
            raise exc from None
        if (
            failure.failed_step != "validate"
            or failure.error.code != "not_found"
            or failure.error.message != "No approved plan for this day"
        ):
            raise
        return {
            "code": "no_approved_plan",
            "error": f"You don’t have a booked focus day for {day.isoformat()}. "
            "Use the date the card was scheduled for.",
        }

"""Tools the agent can use to call the product API."""

from datetime import date

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ospsd_team4_product.models import FocusDayRequest, IssueStatusQuery


async def get_issue_status(
    client: httpx.AsyncClient,
    query: IssueStatusQuery,
) -> dict[str, object]:
    """Look up an issue by ID or title, optionally for a specific day."""
    if (query.issue_id is None) == (query.title is None):
        raise ValueError("Provide exactly one of issue_id or title.")

    response = await client.get(
        "/v1/issue-status",
        params=query.model_dump(exclude_none=True),
    )
    if not response.is_client_error:
        response.raise_for_status()

    result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Expected an issue-status object from the product API.")
    return result


class ProgressReportInput(BaseModel):
    """One issue's remaining work, as expected by the progress endpoint."""

    model_config = ConfigDict(extra="forbid")

    issue_id: str = Field(min_length=1)
    remaining_percent: int = Field(strict=True, ge=0, le=99)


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
    assignee: str,
    day: date,
) -> dict[str, object]:
    """Preview a focus-day plan for the assignee."""
    request = FocusDayRequest(assignee=assignee, day=day.isoformat())
    return await _post_preview(
        client,
        "/v1/focus-day",
        request.model_dump(mode="json", exclude_none=True),
    )


async def propose_progress(
    client: httpx.AsyncClient,
    *,
    assignee: str,
    day: date,
    reports: list[ProgressReportInput],
) -> dict[str, object]:
    """Preview progress updates for issues in the assignee's approved plan."""
    if not reports:
        raise ValueError("Provide at least one progress report.")

    return await _post_preview(
        client,
        "/v1/progress",
        {
            "assignee": assignee,
            "day": day.isoformat(),
            "reports": [report.model_dump() for report in reports],
        },
    )

import asyncio
from datetime import date

import httpx
import pytest

from ospsd_team4_agent.tools import (
    ProgressReportInput,
    get_issue_status,
    propose_progress,
)
from ospsd_team4_product.models import IssueStatusQuery


def test_get_issue_status_by_title() -> None:
    def fake_api(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/issue-status"
        assert dict(request.url.params) == {"title": "login bug"}
        return httpx.Response(200, json={"status": "ambiguous"})

    async def run_lookup() -> dict[str, object]:
        async with httpx.AsyncClient(
            base_url="http://product",
            transport=httpx.MockTransport(fake_api),
        ) as client:
            return await get_issue_status(client, IssueStatusQuery(title="login bug"))

    assert asyncio.run(run_lookup()) == {"status": "ambiguous"}


@pytest.mark.parametrize(
    ("status", "code"),
    [(404, "no_match"), (422, "invalid_input"), (503, "unavailable")],
)
def test_issue_status_error_handling(status: int, code: str) -> None:
    error_body = {"error": {"code": code, "message": "Lookup failed."}}

    def fake_api(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=error_body)

    async def run_lookup() -> dict[str, object]:
        async with httpx.AsyncClient(
            base_url="http://product",
            transport=httpx.MockTransport(fake_api),
        ) as client:
            return await get_issue_status(client, IssueStatusQuery(title="login bug"))

    if status == 503:
        with pytest.raises(httpx.HTTPStatusError) as exc:
            asyncio.run(run_lookup())
        assert exc.value.response.status_code == 503
    else:
        assert asyncio.run(run_lookup()) == error_body


def test_unrelated_progress_404_keeps_its_http_status() -> None:
    async def run() -> None:
        transport = httpx.MockTransport(
            lambda _: httpx.Response(
                404,
                json={"error": {"code": "not_found", "message": "Resource not found"}},
            )
        )
        async with httpx.AsyncClient(
            base_url="http://product", transport=transport
        ) as client:
            await propose_progress(
                client,
                day=date(2026, 12, 9),
                reports=[ProgressReportInput(issue_id="demo-1", remaining_percent=25)],
            )

    with pytest.raises(httpx.HTTPStatusError) as exc:
        asyncio.run(run())
    assert exc.value.response.status_code == 404

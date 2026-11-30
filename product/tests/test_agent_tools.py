import asyncio

import httpx

from ospsd_team4_product.agent.tools import get_issue_status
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
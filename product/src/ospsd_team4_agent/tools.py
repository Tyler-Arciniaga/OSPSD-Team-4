"""Tools the agent can use to call the product API."""

import httpx

from ospsd_team4_product.models import IssueStatusQuery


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

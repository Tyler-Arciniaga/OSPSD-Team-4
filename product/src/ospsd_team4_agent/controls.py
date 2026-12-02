"""Read effective controls using the caller's authenticated product client."""

import httpx
from fastapi import HTTPException

from ospsd_team4_product.errors import AGENT_CONTROLS_UNAVAILABLE, AGENT_DISABLED
from ospsd_team4_product.store import AGENT_CONTROL_NAMES


async def read_controls(product: httpx.AsyncClient) -> dict[str, bool]:
    try:
        response = await product.get("/v1/agent-controls")
        response.raise_for_status()
        flags = response.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403, 429):
            raise
        raise HTTPException(503, AGENT_CONTROLS_UNAVAILABLE) from None
    except httpx.RequestError, ValueError:
        raise HTTPException(503, AGENT_CONTROLS_UNAVAILABLE) from None

    if not isinstance(flags, dict) or any(
        type(flags.get(name)) is not bool for name in AGENT_CONTROL_NAMES
    ):
        raise HTTPException(503, AGENT_CONTROLS_UNAVAILABLE)
    if not flags["agent"]:
        raise HTTPException(503, AGENT_DISABLED)
    return {name: flags[name] for name in AGENT_CONTROL_NAMES}


def tool_unavailable(name: str) -> str:
    return f"The {name} tool is turned off. This action is unavailable."

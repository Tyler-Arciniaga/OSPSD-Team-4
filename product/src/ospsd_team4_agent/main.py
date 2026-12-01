"""HTTP entry point for the agent service."""

import os

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from ospsd_team4_agent.service import run_agent

app = FastAPI(title="OSPSD Team 4 Agent")


class AgentRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class AgentResponse(BaseModel):
    answer: str


@app.post("/v1/agent/messages")
async def send_message(body: AgentRequest, request: Request) -> AgentResponse:
    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL")
    product_url = os.getenv("PRODUCT_API_URL")
    if not api_key or not model or not product_url:
        raise HTTPException(
            status_code=503, detail="Agent configuration is incomplete."
        )

    authorization = request.headers.get("Authorization")
    product_headers = {"Authorization": authorization} if authorization else {}

    try:
        async with (
            httpx.AsyncClient() as gemini,
            httpx.AsyncClient(base_url=product_url, headers=product_headers) as product,
        ):
            answer = await run_agent(
                body.question,
                gemini_client=gemini,
                product_client=product,
                model=model,
                api_key=api_key,
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504, detail="An upstream request timed out."
        ) from exc
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=502, detail="The agent could not complete the request."
        ) from exc

    return AgentResponse(answer=answer)

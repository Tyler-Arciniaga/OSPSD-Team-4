"""HTTP entry point for the agent service."""

import os
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from ospsd_team4_agent.service import AgentResult, FocusDayArgs, run_agent
from ospsd_team4_product.models import PlanModel

app = FastAPI(title="OSPSD Team 4 Agent")


class AgentRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class FocusDayConfirmation(FocusDayArgs):
    approved_plan: PlanModel


@app.post("/v1/agent/messages", response_model_exclude_none=True)
async def send_message(body: AgentRequest, request: Request) -> AgentResult:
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
            return await run_agent(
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


@app.post("/v1/agent/approvals/{approval_id}/confirm", response_model_exclude_none=True)
async def confirm_focus_day(
    approval_id: UUID, body: FocusDayConfirmation, request: Request
) -> AgentResult:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Sign in to confirm a plan.")

    product_url = os.getenv("PRODUCT_API_URL")
    if not product_url:
        raise HTTPException(status_code=503, detail="Product API URL is missing.")

    payload = body.model_dump(mode="json")
    payload.update(confirm=True, approval_id=str(approval_id))

    try:
        async with httpx.AsyncClient(base_url=product_url) as product:
            response = await product.post(
                "/v1/focus-day",
                json=payload,
                headers={"Authorization": authorization},
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Booking outcome unknown.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="Booking outcome unknown.") from exc

    if response.is_error:
        raise HTTPException(
            status_code=response.status_code, detail="Could not confirm booking."
        )

    if response.status_code == 200:
        try:
            result = response.json()
        except ValueError:
            result = None
        if isinstance(result, dict) and result.get("status") == "ok":
            return AgentResult(answer="Your focus day is booked.")

    raise HTTPException(status_code=502, detail="Booking outcome unknown.")

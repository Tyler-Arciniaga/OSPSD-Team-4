"""Session-scoped conversation state, versioned by the product database."""

from typing import Literal

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from ospsd_team4_agent.service import AgentResult
from ospsd_team4_agent.summary import INCOMPLETE


class Exchange(BaseModel):
    question: str
    # Built by our code from structured data, never model text. Old saved
    # documents with an `answer` field load without it (extra fields are ignored).
    summary: str = "Earlier exchange."


class Conversation(BaseModel):
    history: list[Exchange] = Field(default_factory=list)
    result: AgentResult | None = None
    phase: Literal["idle", "thinking", "review", "executing", "finished"] = "idle"

    def remember(self, question: str, result: AgentResult) -> None:
        self.history.append(
            Exchange(question=question[:1000], summary=result.summary or INCOMPLETE)
        )
        self.history = self.history[-6:]
        self.result = result
        self.phase = "review" if result.proposal else "finished"


class Snapshot(BaseModel):
    revision: int
    document: Conversation


async def load(product: httpx.AsyncClient) -> Snapshot:
    response = await product.get("/v1/agent-context")
    response.raise_for_status()
    payload = response.json()
    document = payload.get("document") if isinstance(payload, dict) else None
    result = document.get("result") if isinstance(document, dict) else None
    proposal = result.get("proposal") if isinstance(result, dict) else None
    if (
        isinstance(document, dict)
        and isinstance(proposal, dict)
        and "plan" in proposal
        and "doc_preview" not in proposal
    ):
        document["result"] = {
            "answer": "This focus day preview is out of date. Request a fresh preview."
        }
        if document.get("phase") == "review":
            document["phase"] = "finished"
    return Snapshot.model_validate(payload)


async def save(product: httpx.AsyncClient, state: Snapshot) -> None:
    response = await product.put(
        "/v1/agent-context", json=state.model_dump(mode="json")
    )
    if response.status_code == 409:
        raise HTTPException(
            409, "The conversation changed. Resume to see its current state."
        )
    response.raise_for_status()
    state.revision += 1

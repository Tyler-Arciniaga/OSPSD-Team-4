"""Approvals bound to a user and a session, and replays to connections (#116).

A proposal (focus-day or progress) saves a `pending_approvals` row and
returns its `approval_id`. Confirming sends the id back; `take_approval`
(store.py) finds it by id **and** the signed-in user, so another user's id is
a 404 `not_found`, exactly like a random one, and uses it up (single use).
It is also gone once its session signed out (`/auth/logout`), the user signed
out everywhere or disconnected any provider, and it expires after
APPROVAL_TTL.

What the owner reviewed is pinned by two values kept with the row:

- `request_hash`: SHA-256 of the canonical request (without the fields that
  only confirm adds) and the proposed plan or actions. A confirm that edits
  either hashes differently: 412 "The request changed".
- `connection_ids`: the connection row id of each provider the operation
  needs. Reconnecting gives a new id (even for the same account), so a
  confirm after a reconnect is a 412 "connections changed".

A replay (focus-day `replay`) carries the `connection_ids` of the response it
resumes and is checked against the current ones the same way
(`Approvals.check_replay`), so a replay never runs against another account.

`Approvals` is built per request, after the user's write lock is held and
before any provider is called.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from issue_tracker_contract.errors import ErrorCode

from ospsd_team4_product.adapters.calendar import event_title
from ospsd_team4_product.connections.connector import Provider
from ospsd_team4_product.errors import Step, StepError
from ospsd_team4_product.models import (
    FocusDayRequest,
    PlanModel,
    ProgressAction,
    ProgressRequest,
)
from ospsd_team4_product.store import (
    ApprovalKind,
    PendingApproval,
    StateStore,
    StoreError,
)

APPROVAL_TTL = timedelta(minutes=30)

NOT_FOUND = "This approval does not exist or was cancelled"
EXPIRED = "This approval expired; propose again"
CONNECTIONS_CHANGED = "Your connections changed since you reviewed this plan"
REQUEST_CHANGED = "The request changed since you reviewed this plan"
REPLAY_CONNECTIONS_CHANGED = (
    "Your connections changed since this run; propose the day again"
)
UNAVAILABLE = "Your approval could not be saved or checked. Try again later."

# The request fields only a confirm (or a response) adds: not part of what the
# owner reviewed.
_FOCUS_DAY_EXCLUDED = {"confirm", "approval_id", "approved_plan", "replay"}
_PROGRESS_EXCLUDED = {"confirm", "approval_id", "actions"}


def request_hash(
    kind: ApprovalKind, request: Mapping[str, Any], proposal: Any
) -> bytes:
    """SHA-256 of the canonical JSON of the request fields and the proposal."""
    canonical = json.dumps(
        {"kind": kind, "request": request, "proposal": proposal},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).digest()


def _focus_day_hash(
    request: FocusDayRequest,
    plan: PlanModel,
    doc_preview: str,
) -> bytes:
    return request_hash(
        "focus_day",
        request.model_dump(mode="json", exclude=_FOCUS_DAY_EXCLUDED),
        {
            "plan": plan.model_dump(mode="json"),
            "calendar_titles": {
                block.issue_id: event_title(block.title) for block in plan.blocks
            },
            "doc_preview": doc_preview,
        },
    )


def _progress_hash(
    request: ProgressRequest, actions: list[ProgressAction] | None
) -> bytes:
    return request_hash(
        "progress",
        request.model_dump(mode="json", exclude=_PROGRESS_EXCLUDED),
        None
        if actions is None
        else [action.model_dump(mode="json") for action in actions],
    )


class Approvals:
    def __init__(
        self,
        store: StateStore,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        connection_ids: dict[str, str],
        now: datetime,
    ) -> None:
        """`connection_ids`: the user's current connection row ids, by
        provider, for the providers the operation needs (a missing connection
        has no entry). `now`: the service clock, which expiry is judged by."""
        self._store = store
        self._user_id = user_id
        self._session_id = session_id
        self.connection_ids = connection_ids
        self._now = now

    # Propose

    def record_focus_day(
        self,
        request: FocusDayRequest,
        plan: PlanModel,
        doc_preview: str,
    ) -> str:
        """Save the approval for the exact plan and standup document."""
        return self._record(
            "focus_day",
            _focus_day_hash(request, plan, doc_preview),
            "plan",
        )

    def record_progress(
        self, request: ProgressRequest, actions: list[ProgressAction]
    ) -> str:
        """Save the approval for a progress proposal; raises StepError on the
        `validate` step if the store fails."""
        return self._record("progress", _progress_hash(request, actions), "validate")

    def _record(self, kind: ApprovalKind, digest: bytes, step: Step) -> str:
        approval = PendingApproval(
            id=uuid.uuid4(),
            user_id=self._user_id,
            session_id=self._session_id,
            kind=kind,
            request_hash=digest,
            connection_ids=self.connection_ids,
            created_at=self._now,
            expires_at=self._now + APPROVAL_TTL,
        )
        try:
            self._store.create_approval(approval)
        except StoreError as exc:
            raise _store_failure(step, exc) from None
        return str(approval.id)

    # Confirm

    def take_focus_day(
        self,
        request: FocusDayRequest,
        doc_preview: str,
    ) -> None:
        """Verify and consume approval for the exact plan and document."""
        assert request.approval_id is not None and request.approved_plan is not None
        self._take(
            "focus_day",
            request.approval_id,
            _focus_day_hash(request, request.approved_plan, doc_preview),
        )

    def take_progress(self, request: ProgressRequest) -> None:
        """As `take_focus_day`, for a progress confirm."""
        assert request.approval_id is not None
        self._take(
            "progress", request.approval_id, _progress_hash(request, request.actions)
        )

    def _take(self, kind: ApprovalKind, approval_id: uuid.UUID, digest: bytes) -> None:
        try:
            result = self._store.take_approval(
                approval_id,
                self._user_id,
                kind=kind,
                request_hash=digest,
                connection_ids=self.connection_ids,
                now=self._now,
            )
        except StoreError as exc:
            raise _store_failure("validate", exc) from None
        if result == "ok":
            return
        code, message = _FAILURES[result]
        raise StepError("validate", code, message, cause=f"approval_{result}")

    # Replay

    def check_replay(self, replayed: Mapping[Provider, str]) -> None:
        """A replay may only resume a run made with the connections the user
        still has; raises StepError (`validate`), before any provider call."""
        if dict(replayed) != self.connection_ids:
            raise StepError(
                "validate",
                ErrorCode.PRECONDITION_FAILED,
                REPLAY_CONNECTIONS_CHANGED,
                cause="replay_connections_changed",
            )


_FAILURES: dict[str, tuple[ErrorCode, str]] = {
    "not_found": (ErrorCode.NOT_FOUND, NOT_FOUND),
    "expired": (ErrorCode.PRECONDITION_FAILED, EXPIRED),
    "connections_changed": (ErrorCode.PRECONDITION_FAILED, CONNECTIONS_CHANGED),
    "request_changed": (ErrorCode.PRECONDITION_FAILED, REQUEST_CHANGED),
}


def _store_failure(step: Step, exc: StoreError) -> StepError:
    # Nothing was done yet, so the request can simply be sent again (a
    # proposal gets a new approval; a confirm's approval was not used).
    return StepError(
        step,
        ErrorCode.INTERNAL_ERROR,
        UNAVAILABLE,
        retryable=True,
        cause=exc.cause or "store_error",
    )

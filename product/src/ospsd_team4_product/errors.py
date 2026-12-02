"""The product's failure type: an HW1 error code plus the step that failed.

Codes and their HTTP statuses come from the HW1 error model
(`issue_tracker_contract.errors`), so callers branch on the same codes as for
the HW2 service. Adapters raise StepError; nothing else from a provider
crosses into the orchestrator.

`message` is safe to show callers. It is always written by this service,
never copied from a provider, because provider messages can contain paths,
IDs or operator hints. `cause` is a short internal reason for logs only.
"""

from enum import StrEnum
from typing import Literal

from issue_tracker_contract.errors import STATUS_FOR_CODE, ErrorCode, ErrorDetail

AGENT_DISABLED = "The agent is turned off. Use the Focus day or Status tabs."
AGENT_CONTROLS_UNAVAILABLE = "Agent controls are unavailable. Try again later."


class ProductErrorCode(StrEnum):
    """Level 4.1's product-level codes (#106), in the same error body."""

    # A provider connection the operation needs is missing, expired or
    # revoked. `details`: {"provider": ..., "reason": ...}.
    RECONNECT_REQUIRED = "reconnect_required"


PRODUCT_STATUS_FOR_CODE: dict[ProductErrorCode, int] = {
    ProductErrorCode.RECONNECT_REQUIRED: 409,
}

AnyErrorCode = ErrorCode | ProductErrorCode
# A list of field problems (invalid input), or a code's own details object
# (reconnect_required).
Details = list[ErrorDetail] | dict[str, str]

# The focus-day steps (STEPS), then the issue-status steps.
Step = Literal[
    "validate",
    "check_doc",
    "list_issues",
    "plan",
    "create_events",
    "write_standup_doc",
    "save_plan",
    "find_issue",
    "read_plan",
    "log_progress",
    "mark_blocks_done",
    "delete_issues",
    "record_remaining",
]
STEPS: tuple[Step, ...] = (
    "validate",
    "check_doc",
    "list_issues",
    "plan",
    "create_events",
    "write_standup_doc",
    "save_plan",
)

PROGRESS_STEPS: tuple[Step, ...] = (
    "validate",
    "log_progress",
    "mark_blocks_done",
    "delete_issues",
    "record_remaining",
)


class StepError(Exception):
    """A step failed.

    `retryable`: repeating the same request later may succeed (a transient
    outage). `may_have_applied`: a write was sent but its outcome is unknown,
    so it may have taken effect.
    """

    def __init__(
        self,
        step: Step,
        code: AnyErrorCode,
        message: str,
        *,
        retryable: bool = False,
        may_have_applied: bool = False,
        details: Details | None = None,
        cause: str | None = None,
    ) -> None:
        super().__init__(message)
        self.step = step
        self.code = code
        self.message = message
        self.retryable = retryable
        self.may_have_applied = may_have_applied
        self.details = details
        self.cause = cause

    @property
    def status(self) -> int:
        if isinstance(self.code, ProductErrorCode):
            return PRODUCT_STATUS_FOR_CODE[self.code]
        return STATUS_FOR_CODE[self.code]

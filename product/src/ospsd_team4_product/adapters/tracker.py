"""Issue tracker adapter for the `list_issues` and `find_issue` steps.

The error mapping is documented in product/docs/ERRORS.md ("list_issues
(tracker)").
"""

import logging
from dataclasses import dataclass
from typing import Final

from issue_tracker_contract.errors import ErrorCode, ServiceError
from issue_tracker_contract.interface import IssueProvider
from issue_tracker_contract.models import MAX_LIST_LIMIT

from ospsd_team4_product.connections.connector import (
    ReconnectRequired,
    reconnect_step_error,
)
from ospsd_team4_product.errors import Step, StepError
from ospsd_team4_product.planner import PlanIssue

logger = logging.getLogger(__name__)

STEP: Final[Step] = "list_issues"


@dataclass(frozen=True)
class IssueList:
    """The issues read, newest first.

    `truncated`: the tracker returned the contract maximum
    (`MAX_LIST_LIMIT`, 100), so older issues may have been left out (F6). A
    list of exactly 100 also sets it: the contract cannot tell the two apart.
    """

    issues: list[PlanIssue]
    truncated: bool


class TrackerAdapter:
    """A ReconnectRequired the tracker raises (Trello rejected the user's
    token, #112) is a 409 `reconnect_required`. Marking the connection is the
    connector's job (`ConnectionHooks.grant_rejected`)."""

    def __init__(self, provider: IssueProvider) -> None:
        self._provider = provider

    def list_issues(self, *, step: Step = STEP) -> IssueList:
        """Every issue in the configured collection, up to the contract's limit.

        The contract has no per-person filter, so this is every issue the
        caller's own connection can read in the configured list (product DESIGN.md 4.2).
        """
        try:
            issues = self._provider.list_issues(limit=MAX_LIST_LIMIT)
        except ReconnectRequired as exc:
            raise reconnect_step_error(exc, step) from None
        except ServiceError as exc:
            # Already in the HW1 model with a caller-safe message. A failed
            # read changes nothing; provider_error is worth retrying, as the
            # HW1 API documents for reads.
            raise StepError(
                step,
                exc.code,
                exc.message,
                retryable=exc.code == ErrorCode.PROVIDER_ERROR,
                cause=exc.cause,
            ) from None
        except Exception as exc:  # noqa: BLE001 - contract breach: never leak it
            logger.error(
                "tracker raised an unexpected exception: %s", type(exc).__name__
            )
            raise StepError(
                step,
                ErrorCode.PROVIDER_ERROR,
                "The issue tracker returned an unusable response",
                cause=type(exc).__name__,
            ) from None
        return IssueList(
            issues=[PlanIssue(id=issue.id, title=issue.title) for issue in issues],
            truncated=len(issues) >= MAX_LIST_LIMIT,
        )

    def delete_issue(self, issue_id: str) -> None:
        """Delete a completed issue. Missing issues are already applied."""
        try:
            self._provider.delete_issue(issue_id)
        except ReconnectRequired as exc:
            raise reconnect_step_error(exc, "delete_issues") from None
        except ServiceError as exc:
            if exc.code == ErrorCode.NOT_FOUND:
                return
            raise StepError(
                "delete_issues",
                exc.code,
                exc.message,
                retryable=exc.code == ErrorCode.PROVIDER_ERROR,
                may_have_applied=exc.code == ErrorCode.PROVIDER_ERROR,
                cause=exc.cause,
            ) from None
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "tracker raised an unexpected exception: %s",
                type(exc).__name__,
            )
            raise StepError(
                "delete_issues",
                ErrorCode.PROVIDER_ERROR,
                "The issue tracker did not confirm deletion",
                may_have_applied=True,
                cause=type(exc).__name__,
            ) from None

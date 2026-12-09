"""The issue-status operation: answer one question from approved plans.

Steps, in order:

1. `find_issue`: the issue in the caller's own tracker list, by ID or by a
   case-insensitive part of its title.
2. `read_plan`: its owner, block, remaining share and completion log entry
   from the state store (store.py).

Visibility: the caller sees an issue only if their own tracker connection
lists it. The store is not touched until `find_issue` has found one, and an
issue the caller cannot see (missing, or on a list they cannot read) gets
exactly the response of a nonexistent one, so the answer never reveals that
someone else planned it. Once found, plans from any user for that issue are
read, and the answer names the plan owner's display name and says whether
that owner is the caller (`owner_is_you`). Lookup is by the caller's list,
never the provider's `get_issue`, which also returns issues of other lists.

Without a `day`, the answer is the newest plan's block and `day` is its day
(`last_planned_day`), whether that is today, earlier or later. With a `day`,
there is a block only if the owner planned that day.

It writes nothing, so it has no approval step, and it reports only saved
plans, so a draft is never shown. All input is validated before the tracker
is called.
"""

import uuid
from datetime import date, datetime

from issue_tracker_contract.errors import ErrorCode, ErrorDetail

from ospsd_team4_product.adapters.tracker import TrackerAdapter
from ospsd_team4_product.errors import StepError
from ospsd_team4_product.models import (
    IssueModel,
    IssueStatusAmbiguous,
    IssueStatusAnswered,
    IssueStatusNoPlan,
    IssueStatusQuery,
    IssueStatusResponse,
    ScheduledModel,
)
from ospsd_team4_product.orchestrator import INVALID_REQUEST
from ospsd_team4_product.planner import PlanIssue
from ospsd_team4_product.store import CalendarBlock, StateStore, StoreError

NO_MATCH = "No issue matches"
NO_MATCH_TRUNCATED = (
    "No issue matches among the newest 100 issues; older issues are not searched"
)
READ_FAILED = "The saved plans could not be read. Try again later."


def invalid_query(details: list[ErrorDetail]) -> StepError:
    """The failure for invalid query parameters (`find_issue` step)."""
    return StepError(
        "find_issue",
        ErrorCode.INVALID_INPUT,
        INVALID_REQUEST,
        details=details,
        cause="invalid_input",
    )


def _issue(issue: PlanIssue) -> IssueModel:
    return IssueModel(issue_id=issue.id, title=issue.title)


class IssueStatus:
    def __init__(self, *, tracker: TrackerAdapter, store: StateStore) -> None:
        self._tracker = tracker
        self._store = store

    def run(
        self, query: IssueStatusQuery, *, now: datetime, caller: uuid.UUID
    ) -> IssueStatusResponse:
        """Answer the query for `caller`; raises StepError if a step fails."""
        if (query.issue_id is None) == (query.title is None):
            raise invalid_query(
                [
                    ErrorDetail(
                        field=name,
                        message="exactly one of issue_id and title is required",
                    )
                    for name in ("issue_id", "title")
                ]
            )
        found = self._find_issues(query)
        if len(found) > 1:
            found.sort(key=lambda issue: (issue.title.casefold(), issue.id))
            return IssueStatusAmbiguous(
                status="ambiguous", matches=[_issue(issue) for issue in found]
            )
        try:
            return self._read_plan(found[0], query.parsed_day(), now, caller)
        except StoreError as exc:
            raise StepError(
                "read_plan",
                ErrorCode.INTERNAL_ERROR,
                READ_FAILED,
                retryable=True,
                cause=exc.cause or "store_error",
            ) from None

    def _find_issues(self, query: IssueStatusQuery) -> list[PlanIssue]:
        """The matching issues, at least one.

        An ID is looked up in the list too: the provider's get_issue also
        returns archived issues and those of other lists (another team's).
        Every case where the caller cannot see the issue ends in the same
        NO_MATCH error, before the store is used.
        """
        listed = self._tracker.list_issues(step="find_issue")
        issues = listed.issues
        if query.title is not None:
            part = query.title.casefold()
            found = [issue for issue in issues if part in issue.title.casefold()]
        else:
            found = [issue for issue in issues if issue.id == query.issue_id]
        if not found:
            if listed.truncated:
                raise StepError(
                    "find_issue",
                    ErrorCode.NOT_FOUND,
                    NO_MATCH_TRUNCATED,
                    cause="no_match_truncated",
                )
            raise StepError(
                "find_issue", ErrorCode.NOT_FOUND, NO_MATCH, cause="no_match"
            )
        return found

    def _read_plan(
        self, issue: PlanIssue, day: date | None, now: datetime, caller: uuid.UUID
    ) -> IssueStatusResponse:
        plans = self._store.find_plans_with_issue(issue.id)
        if not plans:
            return IssueStatusNoPlan(status="no_approved_plan", issue=_issue(issue))
        newest = plans[0]
        owner = newest.user_id
        scheduled: CalendarBlock | None
        if day is None:
            day, scheduled = newest.day, newest.block
        else:
            scheduled = next(
                (p.block for p in plans if p.user_id == owner and p.day == day), None
            )
        reported = any(
            entry.issue_id == issue.id
            for entry in self._store.get_log(owner, newest.day)
        )
        return IssueStatusAnswered(
            status="answered",
            issue=_issue(issue),
            owner=newest.display_name,
            owner_is_you=owner == caller,
            day=day,
            scheduled=(
                ScheduledModel(start=scheduled.start, end=scheduled.end)
                if scheduled
                else None
            ),
            remaining_percent=self._store.get_remaining(owner).get(issue.id),
            last_planned_day=newest.day,
            passed_without_report=(
                not reported and datetime.fromisoformat(newest.block.end) < now
            ),
        )

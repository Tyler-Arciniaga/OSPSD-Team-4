"""Propose and apply progress reports against approved focus-day plans."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from issue_tracker_contract.errors import ErrorCode, ErrorDetail

from ospsd_team4_product.adapters.calendar import CalendarAdapter
from ospsd_team4_product.adapters.tracker import TrackerAdapter
from ospsd_team4_product.errors import PROGRESS_STEPS, Step, StepError
from ospsd_team4_product.models import (
    DeleteIssueAction,
    FocusDayErrorBody,
    MarkBlockDoneAction,
    ProgressAction,
    ProgressErrorResponse,
    ProgressProposal,
    ProgressRequest,
    ProgressResponse,
    RecordRemainingAction,
    StepModel,
    StepStatus,
)
from ospsd_team4_product.store import (
    CalendarBlock,
    ProgressEntry,
    StateStore,
    StoreError,
)


@dataclass(frozen=True)
class ProgressOutcome:
    status_code: int
    body: ProgressProposal | ProgressResponse | ProgressErrorResponse
    cause: str | None = None


def invalid_progress(field: str, message: str) -> StepError:
    return StepError(
        "validate",
        ErrorCode.INVALID_INPUT,
        "The request is invalid",
        details=[ErrorDetail(field=field, message=message)],
        cause="invalid_input",
    )


def check_approval_fields(request: ProgressRequest) -> StepError | None:
    """The `validate` failure for a `confirm` and `approval_id` that do not
    go together, or None. Checked before the approval is used up."""
    if request.confirm and request.actions is None:
        return invalid_progress("actions", "actions are required when confirming")
    if request.confirm and request.approval_id is None:
        return invalid_progress(
            "approval_id", "is required with confirm: send the proposal's approval_id"
        )
    if not request.confirm and request.approval_id is not None:
        return invalid_progress(
            "approval_id", "is only used with confirm: true; nothing was changed"
        )
    return None


def progress_failure(
    exc: StepError,
    statuses: dict[Step, StepStatus] | None = None,
    actions: list[ProgressAction] | None = None,
) -> ProgressOutcome:
    if statuses is None:
        statuses = dict.fromkeys(PROGRESS_STEPS, "skipped")

    statuses[exc.step] = "failed"

    error = FocusDayErrorBody(
        code=exc.code,
        message=exc.message,
        details=exc.details,
        step=exc.step,
        retryable=exc.retryable,
        may_have_applied=exc.may_have_applied,
    )

    partial = exc.may_have_applied or any(
        status == "ok" and step != "validate" for step, status in statuses.items()
    )

    return ProgressOutcome(
        exc.status,
        ProgressErrorResponse(
            status="partial" if partial else "failed",
            steps=[
                StepModel(
                    name=step,
                    status=status,
                    error=error if step == exc.step else None,
                )
                for step, status in statuses.items()
            ],
            actions=actions,
            failed_step=exc.step,
            error=error,
        ),
        cause=exc.cause,
    )


class Progress:
    def __init__(
        self,
        *,
        tracker: TrackerAdapter,
        calendar: CalendarAdapter,
        store: StateStore,
        user_id: uuid.UUID,
        record_approval: Callable[[list[ProgressAction]], str],
    ) -> None:
        """`user_id`: the signed-in user reporting. Every store key comes
        from it, never from the request. `record_approval` saves a proposal's
        approval and returns its id (approvals.py); it raises StepError if it
        cannot."""
        self._record_approval = record_approval
        self._tracker = tracker
        self._calendar = calendar
        self._store = store
        self._user_id = user_id

    def _validate(
        self,
        request: ProgressRequest,
    ) -> dict[str, CalendarBlock]:
        seen: set[str] = set()

        for index, report in enumerate(request.reports):
            if report.issue_id in seen:
                raise invalid_progress(
                    f"reports[{index}].issue_id",
                    "duplicate issue_id",
                )
            seen.add(report.issue_id)

        if request.confirm and request.actions is None:
            raise invalid_progress(
                "actions",
                "actions are required when confirming",
            )

        plan = self._store.get_plan(self._user_id, request.parsed_day())

        if plan is None:
            raise StepError(
                "validate",
                ErrorCode.NOT_FOUND,
                "No approved plan for this day",
                cause="no_approved_plan",
            )

        blocks = {block.issue_id: block for block in plan}

        for index, report in enumerate(request.reports):
            if report.issue_id not in blocks:
                raise invalid_progress(
                    f"reports[{index}].issue_id",
                    "not in your approved plan for this day",
                )

        return blocks

    def _actions(
        self,
        request: ProgressRequest,
        blocks: dict[str, CalendarBlock],
    ) -> list[ProgressAction]:
        actions: list[ProgressAction] = []

        for report in request.reports:
            if report.remaining_percent == 0:
                actions.append(
                    MarkBlockDoneAction(
                        type="mark_block_done",
                        issue_id=report.issue_id,
                        event_id=blocks[report.issue_id].event_id,
                    )
                )
                actions.append(
                    DeleteIssueAction(
                        type="delete_issue",
                        issue_id=report.issue_id,
                    )
                )

        for report in request.reports:
            if report.remaining_percent > 0:
                actions.append(
                    RecordRemainingAction(
                        type="record_remaining",
                        issue_id=report.issue_id,
                        remaining_percent=report.remaining_percent,
                    )
                )

        return actions

    def run(
        self,
        request: ProgressRequest,
        *,
        now: datetime,
    ) -> ProgressOutcome:
        statuses: dict[Step, StepStatus] = dict.fromkeys(PROGRESS_STEPS, "skipped")
        actions: list[ProgressAction] | None = None
        step: Step = "validate"

        try:
            blocks = self._validate(request)
            actions = self._actions(request, blocks)

            if request.confirm and request.actions != actions:
                raise StepError(
                    "validate",
                    ErrorCode.PRECONDITION_FAILED,
                    "The actions changed since you reviewed them",
                    cause="actions_changed",
                )

            if not request.confirm:
                approval_id = self._record_approval(actions)
                statuses[step] = "ok"
                return ProgressOutcome(
                    200,
                    ProgressProposal(
                        status="proposed",
                        steps=[
                            StepModel(name=s, status=v) for s, v in statuses.items()
                        ],
                        actions=actions,
                        issue_titles={
                            a.issue_id: blocks[a.issue_id].title for a in actions
                        },
                        approval_id=approval_id,
                    ),
                )

            statuses[step] = "ok"

            day = request.parsed_day()

            # Record progress before making external changes.
            step = "log_progress"

            existing = {
                entry.issue_id: entry
                for entry in self._store.get_log(self._user_id, day)
            }

            pending: set[str] = set()

            for report in request.reports:
                previous = existing.get(report.issue_id)

                if (
                    previous is not None
                    and previous.remaining_percent == report.remaining_percent
                ):
                    if not previous.applied:
                        pending.add(report.issue_id)
                    continue

                self._store.log_progress(
                    ProgressEntry(
                        user_id=self._user_id,
                        day=day,
                        issue_id=report.issue_id,
                        remaining_percent=report.remaining_percent,
                        recorded_at=now,
                        applied=False,
                    )
                )
                pending.add(report.issue_id)

            statuses[step] = "ok"

            # Mark completed calendar blocks before deleting issues.
            step = "mark_blocks_done"

            for action in actions:
                if (
                    isinstance(action, MarkBlockDoneAction)
                    and action.issue_id in pending
                ):
                    self._calendar.mark_block_done(
                        action.event_id,
                        blocks[action.issue_id].title,
                    )

            statuses[step] = "ok"

            # Delete completed tracker issues.
            step = "delete_issues"

            for action in actions:
                if isinstance(action, DeleteIssueAction) and action.issue_id in pending:
                    self._tracker.delete_issue(action.issue_id)

            statuses[step] = "ok"

            # Update remaining work and mark log entries applied.
            step = "record_remaining"

            for report in request.reports:
                if report.issue_id not in pending:
                    continue

                if report.remaining_percent == 0:
                    self._store.clear_remaining(
                        self._user_id,
                        report.issue_id,
                    )
                else:
                    self._store.set_remaining(
                        self._user_id,
                        report.issue_id,
                        report.remaining_percent,
                    )

            for report in request.reports:
                if report.issue_id in pending and not self._store.mark_applied(
                    self._user_id,
                    day,
                    report.issue_id,
                ):
                    raise StoreError("The progress log entry is missing")

            statuses[step] = "ok"

            return ProgressOutcome(
                200,
                ProgressResponse(
                    status="ok",
                    steps=[StepModel(name=s, status=v) for s, v in statuses.items()],
                    actions=actions,
                ),
            )

        except StepError as exc:
            return progress_failure(exc, statuses, actions)

        except StoreError as exc:
            return progress_failure(
                StepError(
                    step,
                    ErrorCode.INTERNAL_ERROR,
                    "The progress state could not be updated or read",
                    retryable=True,
                    may_have_applied=step != "validate",
                    cause=exc.cause or "store_error",
                ),
                statuses,
                actions,
            )

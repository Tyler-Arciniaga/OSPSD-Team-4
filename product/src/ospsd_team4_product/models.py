"""Request and response models of `POST /v1/focus-day` and `GET /v1/issue-status`.

A focus-day request is a proposal unless it has `confirm: true`. A proposal
returns the plan and its `approval_id` (FocusDayProposal) and books nothing; a
confirmed request names that `approval_id` (approvals.py) and books the plan
only if it still equals `approved_plan` (orchestrator.py).

The error bodies extend the HW1 shape (`issue_tracker_contract.errors`):
`error.code` and `error.message` keep their HW1 meaning, and the product adds
the failed step and whether retrying is useful or a write may have taken
effect. See product/docs/ERRORS.md.
"""

import uuid
from datetime import date
from typing import Annotated, Literal

from issue_tracker_contract.errors import ErrorCode, ErrorDetail
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
)

from ospsd_team4_product.config import MAX_MINUTES
from ospsd_team4_product.connections.connector import Provider
from ospsd_team4_product.errors import ProductErrorCode, Step
from ospsd_team4_product.planner import Block, Plan, Unscheduled

# Wall-clock time of day, 00:00 to 23:59.
ClockTime = Annotated[
    str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
]
IsoDay = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkingWindowModel(_Strict):
    start: ClockTime
    end: ClockTime


class BusyModel(_Strict):
    """Caller-supplied busy time. The planner checks the timestamp format."""

    start: str
    end: str


class BlockModel(_Strict):
    issue_id: str
    title: str
    start: str
    end: str

    @classmethod
    def of(cls, block: Block) -> BlockModel:
        return cls(
            issue_id=block.issue_id, title=block.title, start=block.start, end=block.end
        )

    def to_block(self) -> Block:
        return Block(
            issue_id=self.issue_id, title=self.title, start=self.start, end=self.end
        )


class UnscheduledModel(_Strict):
    issue_id: str
    reason: Literal["no_free_slot"]


class PlanModel(_Strict):
    blocks: list[BlockModel]
    unscheduled: list[UnscheduledModel]

    @classmethod
    def of(cls, plan: Plan) -> PlanModel:
        return cls(
            blocks=[BlockModel.of(block) for block in plan.blocks],
            unscheduled=[
                UnscheduledModel(issue_id=item.issue_id, reason=item.reason)
                for item in plan.unscheduled
            ],
        )

    def to_plan(self) -> Plan:
        return Plan(
            blocks=tuple(block.to_block() for block in self.blocks),
            unscheduled=tuple(
                Unscheduled(issue_id=item.issue_id, reason=item.reason)
                for item in self.unscheduled
            ),
        )


class ReplayModel(_Strict):
    """The `plan`, `created` and `connection_ids` of an earlier response, sent
    back to retry it. The replay runs only while the user's connections are
    still the ones in `connection_ids` (approvals.py)."""

    plan: PlanModel
    created: dict[str, str] = Field(default_factory=dict)
    connection_ids: dict[Provider, str]


class FocusDayRequest(_Strict):
    day: IsoDay
    timezone: str | None = None
    working_window: WorkingWindowModel | None = None
    busy: list[BusyModel] = Field(default_factory=list)
    default_minutes: int | None = Field(default=None, ge=1, le=MAX_MINUTES)
    # False: propose. True: book `approved_plan`, or retry with `replay`.
    confirm: StrictBool = False
    # The `plan` of the proposal the caller approved, sent back unchanged.
    approved_plan: PlanModel | None = None
    # The proposal's `approval_id`; required with `approved_plan`.
    approval_id: uuid.UUID | None = None
    replay: ReplayModel | None = None

    @field_validator("day")
    @classmethod
    def _real_day(cls, value: str) -> str:
        date.fromisoformat(value)  # rejects e.g. 2026-02-30
        return value

    def parsed_day(self) -> date:
        return date.fromisoformat(self.day)


StepStatus = Literal["ok", "failed", "skipped"]


class FocusDayErrorBody(BaseModel):
    """The HW1 error body (`code`, `message`, `details`) plus the product's
    fields. `code` may also be a product code (ProductErrorCode), whose
    `details` is an object instead of a list of field problems."""

    code: ErrorCode | ProductErrorCode
    message: str
    details: list[ErrorDetail] | dict[str, str] | None = None
    step: Step
    retryable: bool
    may_have_applied: bool


class StepModel(BaseModel):
    name: Step
    status: StepStatus
    error: FocusDayErrorBody | None = None


class DocModel(BaseModel):
    path: str
    id: str | None


class SkippedIssueModel(BaseModel):
    """An issue left out of the plan because another user planned it within
    the claim window. `owner` is that user's display name and `day` the day of
    their newest plan for it."""

    issue_id: str
    title: str
    owner: str
    day: date


class FocusDayProposal(BaseModel):
    """200 without `confirm`: the plan to approve. Nothing was booked: the
    steps after `plan` are `skipped`."""

    status: Literal["proposed"]
    steps: list[StepModel]
    plan: PlanModel
    doc_preview: str
    calendar_titles: dict[str, str]
    # Sent back with `confirm: true`; valid once, for 30 minutes, for this
    # session and these connections.
    approval_id: str
    issues_truncated: bool | None
    skipped_issues: list[SkippedIssueModel] | None


class FocusDayResponse(BaseModel):
    """200 with `confirm`: every step finished. Unscheduled issues are not a
    failure."""

    status: Literal["ok"]
    steps: list[StepModel]
    plan: PlanModel
    created: dict[str, str]
    doc: DocModel
    issues_truncated: bool | None
    skipped_issues: list[SkippedIssueModel] | None
    # The connection row ids this run used; None if it never got that far.
    connection_ids: dict[str, str] | None = None
    failed_step: None = None


class FocusDayErrorResponse(BaseModel):
    """A step failed. `plan`, `created` and `connection_ids` are what a replay
    sends back (as `replay.connection_ids`) once `created` names a booked
    event (or the plan has no blocks); before that, nothing was booked, so the
    caller proposes and confirms again instead."""

    status: Literal["partial", "failed"]
    steps: list[StepModel]
    plan: PlanModel | None
    created: dict[str, str]
    doc: None = None
    issues_truncated: bool | None
    skipped_issues: list[SkippedIssueModel] | None
    # The connection row ids the run used; None if no provider was built.
    connection_ids: dict[str, str] | None = None
    failed_step: Step
    error: FocusDayErrorBody


NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]


class IssueStatusQuery(_Strict):
    """Query parameters. The operation checks that exactly one of `issue_id`
    and `title` is given."""

    issue_id: NonBlank | None = None
    title: NonBlank | None = None
    day: IsoDay | None = None

    @field_validator("day")
    @classmethod
    def _real_day(cls, value: str) -> str:
        date.fromisoformat(value)  # rejects e.g. 2026-02-30
        return value

    def parsed_day(self) -> date | None:
        return date.fromisoformat(self.day) if self.day is not None else None


class IssueModel(BaseModel):
    issue_id: str
    title: str


class ScheduledModel(BaseModel):
    start: str
    end: str


class IssueStatusAmbiguous(BaseModel):
    """200: several titles matched; the client asks which one is meant."""

    status: Literal["ambiguous"]
    matches: list[IssueModel]


class IssueStatusNoPlan(BaseModel):
    """200: the issue exists, but no saved plan contains it."""

    status: Literal["no_approved_plan"]
    issue: IssueModel


class IssueStatusAnswered(BaseModel):
    """200: what the owner's saved plan says."""

    status: Literal["answered"]
    issue: IssueModel
    owner: str
    owner_is_you: bool
    day: date
    scheduled: ScheduledModel | None
    remaining_percent: int | None
    last_planned_day: date
    passed_without_report: bool


IssueStatusResponse = IssueStatusAmbiguous | IssueStatusNoPlan | IssueStatusAnswered


class IssueStatusErrorResponse(BaseModel):
    """A step failed. Nothing was written."""

    status: Literal["failed"]
    failed_step: Step
    error: FocusDayErrorBody


class ProgressReport(_Strict):
    issue_id: NonBlank
    remaining_percent: int = Field(strict=True, ge=0, le=99)


class MarkBlockDoneAction(_Strict):
    type: Literal["mark_block_done"]
    issue_id: str
    event_id: str


class DeleteIssueAction(_Strict):
    type: Literal["delete_issue"]
    issue_id: str


class RecordRemainingAction(_Strict):
    type: Literal["record_remaining"]
    issue_id: str
    remaining_percent: int = Field(strict=True, ge=1, le=99)


ProgressAction = Annotated[
    MarkBlockDoneAction | DeleteIssueAction | RecordRemainingAction,
    Field(discriminator="type"),
]


class ProgressRequest(_Strict):
    day: IsoDay
    reports: list[ProgressReport] = Field(min_length=1)
    confirm: StrictBool = False
    # The proposal's `approval_id`; required with `confirm: true`.
    approval_id: uuid.UUID | None = None
    actions: list[ProgressAction] | None = None

    @field_validator("day")
    @classmethod
    def _real_day(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    def parsed_day(self) -> date:
        return date.fromisoformat(self.day)


class ProgressProposal(BaseModel):
    status: Literal["proposed"]
    steps: list[StepModel]
    actions: list[ProgressAction]
    # Display only: issue_id -> card title for every issue in `actions`.
    # Never sent back on confirm.
    issue_titles: dict[str, str]
    approval_id: str


class ProgressResponse(BaseModel):
    status: Literal["ok"]
    steps: list[StepModel]
    actions: list[ProgressAction]
    failed_step: None = None


class ProgressErrorResponse(BaseModel):
    status: Literal["partial", "failed"]
    steps: list[StepModel]
    actions: list[ProgressAction] | None = None
    failed_step: Step
    error: FocusDayErrorBody

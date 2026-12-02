"""In-memory StateStore for tests and the disposable environment.

Select it with `STATE_DB_URL=memory://`. State lives only in this process,
so it is lost on restart and NOT shared between instances: never use it
where more than one instance runs. It follows the same rules as
PostgresStateStore (tests/test_store.py runs the same tests on both).

Postgres joins `users` for each plan owner's display name. This store has
no users table, so it asks `display_names`, which the app wires to the
in-memory sign-in store (factories.py `build_auth_store`) and a test sets to
its own users; with none set it answers with the user ID. Likewise
`session_active` (the sign-in store's) stands in for the join with `sessions`
that drops the approvals of a signed-out session; with none set every
session is active.
"""

import copy
import threading
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from ospsd_team4_product.fakes._failures import FailureSchedule
from ospsd_team4_product.store import (
    AGENT_CONTROL_NAMES,
    AgentControl,
    ApprovalCheck,
    ApprovalKind,
    CalendarBlock,
    PendingApproval,
    PlanBlock,
    ProgressEntry,
    UserBusy,
    check_agent_control_name,
    check_blocks,
    check_remaining,
)


class InMemoryStateStore:
    def __init__(
        self,
        *,
        always_fail: Exception | None = None,
        display_names: Callable[[uuid.UUID], str] | None = None,
        session_active: Callable[[uuid.UUID], bool] | None = None,
    ) -> None:
        self.failures = FailureSchedule(always_fail)
        self.display_names = display_names
        self.session_active = session_active
        self._lock = threading.Lock()
        self._plans: dict[tuple[uuid.UUID, date], tuple[CalendarBlock, ...]] = {}
        self._remaining: dict[tuple[uuid.UUID, str], int] = {}
        self._log: dict[tuple[uuid.UUID, date, str], ProgressEntry] = {}
        self._conversations: dict[uuid.UUID, tuple[int, dict[str, Any]]] = {}
        self._write_locks: dict[uuid.UUID, threading.Lock] = {}
        self._approvals: dict[uuid.UUID, PendingApproval] = {}
        self._agent_controls: dict[str, AgentControl] = {}

    def get_agent_controls(self) -> dict[str, AgentControl]:
        self.failures.check("get_agent_controls")
        with self._lock:
            return {
                name: self._agent_controls.get(name, AgentControl())
                for name in AGENT_CONTROL_NAMES
            }

    def set_agent_control(
        self, name: str, enabled: bool, *, reason: str | None = None
    ) -> None:
        check_agent_control_name(name)
        self.failures.check("set_agent_control")
        with self._lock:
            self._agent_controls[name] = AgentControl(
                enabled, reason, datetime.now(UTC)
            )

    def agent_context(self, session: uuid.UUID) -> tuple[int, dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._conversations.get(session, (0, {})))

    def update_agent_context(
        self, session: uuid.UUID, revision: int, document: dict[str, Any]
    ) -> bool:
        with self._lock:
            if self._conversations.get(session, (0, {}))[0] != revision:
                return False
            self._conversations[session] = (revision + 1, copy.deepcopy(document))
            return True

    def _display_name(self, user_id: uuid.UUID) -> str:
        if self.display_names is None:
            return str(user_id)
        return self.display_names(user_id)

    def save_plan(
        self, user_id: uuid.UUID, day: date, blocks: Sequence[CalendarBlock]
    ) -> None:
        self.failures.check("save_plan")
        check_blocks(blocks)
        with self._lock:
            self._plans.pop((user_id, day), None)  # re-insert: newest save last
            self._plans[(user_id, day)] = tuple(blocks)

    def delete_plans(self, user_id: uuid.UUID) -> None:
        self.failures.check("delete_plans")
        with self._lock:
            for key in [key for key in self._plans if key[0] == user_id]:
                del self._plans[key]

    def get_plan(
        self, user_id: uuid.UUID, day: date
    ) -> tuple[CalendarBlock, ...] | None:
        self.failures.check("get_plan")
        with self._lock:
            return self._plans.get((user_id, day))

    def find_plans_with_issue(self, issue_id: str) -> list[PlanBlock]:
        self.failures.check("find_plans_with_issue")
        with self._lock:
            found = [
                (user_id, day, block)
                for (user_id, day), blocks in reversed(self._plans.items())
                for block in blocks
                if block.issue_id == issue_id
            ]
        # Stable: same-day plans stay newest save first.
        found.sort(key=lambda match: match[1], reverse=True)
        return [
            PlanBlock(
                user_id=user_id,
                display_name=self._display_name(user_id),
                day=day,
                block=block,
            )
            for user_id, day, block in found
        ]

    def find_issues_planned_by_others(
        self, user_id: uuid.UUID, issue_ids: Sequence[str], since: date
    ) -> dict[str, PlanBlock]:
        self.failures.check("find_issues_planned_by_others")
        if not issue_ids:
            return {}
        wanted = set(issue_ids)
        with self._lock:
            found = [
                (owner, day, block)
                for (owner, day), blocks in reversed(self._plans.items())
                if owner != user_id and day >= since
                for block in blocks
                if block.issue_id in wanted
            ]
        # Stable: same-day plans stay newest save first.
        found.sort(key=lambda match: match[1], reverse=True)
        newest: dict[str, PlanBlock] = {}
        for owner, day, block in found:
            newest.setdefault(
                block.issue_id,
                PlanBlock(
                    user_id=owner,
                    display_name=self._display_name(owner),
                    day=day,
                    block=block,
                ),
            )
        return newest

    def set_remaining(self, user_id: uuid.UUID, issue_id: str, percent: int) -> None:
        self.failures.check("set_remaining")
        check_remaining(percent)
        with self._lock:
            self._remaining[(user_id, issue_id)] = percent

    def clear_remaining(self, user_id: uuid.UUID, issue_id: str) -> None:
        self.failures.check("clear_remaining")
        with self._lock:
            self._remaining.pop((user_id, issue_id), None)

    def get_remaining(self, user_id: uuid.UUID) -> dict[str, int]:
        self.failures.check("get_remaining")
        with self._lock:
            return {
                issue_id: percent
                for (owner, issue_id), percent in sorted(
                    self._remaining.items(), key=lambda item: item[0][1]
                )
                if owner == user_id
            }

    def log_progress(self, entry: ProgressEntry) -> None:
        self.failures.check("log_progress")
        with self._lock:
            self._log[(entry.user_id, entry.day, entry.issue_id)] = entry

    def mark_applied(self, user_id: uuid.UUID, day: date, issue_id: str) -> bool:
        self.failures.check("mark_applied")
        key = (user_id, day, issue_id)
        with self._lock:
            entry = self._log.get(key)
            if entry is None:
                return False
            self._log[key] = replace(entry, applied=True)
            return True

    def get_log(self, user_id: uuid.UUID, day: date) -> list[ProgressEntry]:
        self.failures.check("get_log")
        with self._lock:
            return [
                entry
                for (owner, entry_day, _), entry in sorted(
                    self._log.items(), key=lambda item: item[0][2]
                )
                if owner == user_id and entry_day == day
            ]

    def create_approval(self, approval: PendingApproval) -> None:
        self.failures.check("create_approval")
        with self._lock:
            for key in [
                key
                for key, kept in self._approvals.items()
                if kept.expires_at <= approval.created_at
            ]:
                del self._approvals[key]
            self._approvals[approval.id] = approval

    def take_approval(
        self,
        approval_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        kind: ApprovalKind,
        request_hash: bytes,
        connection_ids: dict[str, str],
        now: datetime,
    ) -> ApprovalCheck:
        self.failures.check("take_approval")
        with self._lock:
            found = self._approvals.get(approval_id)
        # Outside our lock: the sign-in store takes its own, and calls
        # `delete_approvals` while holding it.
        if (
            found is None
            or found.user_id != user_id
            or found.kind != kind
            or not self._session_is_active(found.session_id)
        ):
            return "not_found"
        with self._lock:
            if self._approvals.get(approval_id) != found:
                return "not_found"  # taken or deleted meanwhile
            if found.expires_at <= now:
                del self._approvals[approval_id]
                return "expired"
            if found.request_hash != request_hash:
                return "request_changed"
            if found.connection_ids != connection_ids:
                return "connections_changed"
            del self._approvals[approval_id]
            return "ok"

    def _session_is_active(self, session_id: uuid.UUID) -> bool:
        return self.session_active is None or self.session_active(session_id)

    def delete_approvals(
        self, user_id: uuid.UUID, *, session_id: uuid.UUID | None = None
    ) -> None:
        self.failures.check("delete_approvals")
        with self._lock:
            for key in [
                key
                for key, kept in self._approvals.items()
                if kept.user_id == user_id
                and (session_id is None or kept.session_id == session_id)
            ]:
                del self._approvals[key]

    def approvals(self) -> list[PendingApproval]:
        """Test helper: every approval kept."""
        with self._lock:
            return list(self._approvals.values())

    @contextmanager
    def user_write_lock(self, user_id: uuid.UUID) -> Iterator[None]:
        self.failures.check("user_write_lock")
        with self._lock:
            lock = self._write_locks.setdefault(user_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise UserBusy
        try:
            yield
        finally:
            lock.release()

    def close(self) -> None:
        """Nothing to release."""

"""An in-memory rate-limit counter for `STATE_DB_URL=memory://` (one
process only; ratelimit.py has the shared Postgres one)."""

import threading
from datetime import datetime

from ospsd_team4_product.fakes._failures import FailureSchedule


class InMemoryRateCounter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, datetime], int] = {}
        self.failures = FailureSchedule()

    def hit(self, key: str, window_start: datetime) -> int:
        self.failures.check("hit")
        with self._lock:
            count = self._counts.get((key, window_start), 0) + 1
            self._counts[(key, window_start)] = count
            return count

    def delete_before(self, cutoff: datetime) -> None:
        self.failures.check("delete_before")
        with self._lock:
            for key in [k for k in self._counts if k[1] < cutoff]:
                del self._counts[key]

    def rows(self) -> dict[tuple[str, datetime], int]:
        with self._lock:
            return dict(self._counts)

"""In-memory providers, selectable through the same variables as the real ones.

    TRACKER_PROVIDER=ospsd_team4_product.fakes:InMemoryIssueProvider
    CALENDAR_PROVIDER=ospsd_team4_product.fakes:InMemoryCalendarService
    STORAGE_PROVIDER=ospsd_team4_product.fakes:InMemoryDocumentStorage

and an in-memory state store and sign-in store, selected with
`STATE_DB_URL=memory://`.

Used by tests and the disposable environment, so neither needs credentials.

`fakes.connectors` has a fake connector per provider, each with an in-memory
OAuth server (#111), selected by import path like the real connectors.

`calendar_outage_on_second_create` is a calendar with a controlled failure whose
purpose is to show the documented `create_events` error through a running service.
"""

from ospsd_team4_product.fakes.auth import InMemoryAuthStore
from ospsd_team4_product.fakes.calendar import (
    InMemoryCalendarService,
    calendar_outage_on_second_create,
)
from ospsd_team4_product.fakes.state import InMemoryStateStore
from ospsd_team4_product.fakes.storage import InMemoryDocumentStorage
from ospsd_team4_product.fakes.tracker import InMemoryIssueProvider

__all__ = [
    "InMemoryAuthStore",
    "InMemoryCalendarService",
    "InMemoryDocumentStorage",
    "InMemoryIssueProvider",
    "InMemoryStateStore",
    "calendar_outage_on_second_create",
]

"""In-memory fakes, selected only through configuration.

`fakes.connectors` has a fake connector per provider, each with an in-memory
OAuth server whose accounts each have their own in-memory tracker, calendar
or storage (#111). Select them like the real connectors:

    TRELLO_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeTrelloConnector
    GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector
    DROPBOX_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeDropboxConnector

`STATE_DB_URL=memory://` selects the in-memory state store, sign-in store,
connection repository and rate-limit counter.

Used by tests and the disposable environment, so neither needs credentials.

`calendar_outage_on_second_create` is a calendar with a controlled failure whose
purpose is to show the documented `create_events` error through a running service.
"""

from ospsd_team4_product.fakes.auth import InMemoryAuthStore
from ospsd_team4_product.fakes.calendar import (
    InMemoryCalendarService,
    calendar_outage_on_second_create,
)
from ospsd_team4_product.fakes.connection_repository import (
    InMemoryConnectionRepository,
)
from ospsd_team4_product.fakes.ratelimit import InMemoryRateCounter
from ospsd_team4_product.fakes.state import InMemoryStateStore
from ospsd_team4_product.fakes.storage import InMemoryDocumentStorage
from ospsd_team4_product.fakes.tracker import InMemoryIssueProvider

__all__ = [
    "InMemoryAuthStore",
    "InMemoryCalendarService",
    "InMemoryConnectionRepository",
    "InMemoryDocumentStorage",
    "InMemoryIssueProvider",
    "InMemoryRateCounter",
    "InMemoryStateStore",
    "calendar_outage_on_second_create",
]

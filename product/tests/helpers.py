"""Callables that tests name in TRACKER_PROVIDER, CALENDAR_PROVIDER and
STORAGE_PROVIDER. They stand in for real providers in configuration tests."""

from pathlib import Path

from ospsd_team4_product.fakes import InMemoryDocumentStorage

# Sign-in configuration every app test supplies (startup requires it). The
# issuer is never contacted: tests/auth fakes Clerk with httpx.MockTransport.
FAKE_AUTH_ENV = {
    "PUBLIC_BASE_URL": "http://127.0.0.1:8000",
    "CLERK_ISSUER": "https://fake-clerk.clerk.accounts.dev",
    "CLERK_CLIENT_ID": "fake-clerk-client-id",
    "CLERK_CLIENT_SECRET": "fake-clerk-client-secret-0000",
    "CLERK_SECRET_KEY": "sk_test_fake-clerk-secret-key-0000",
}


class Provider:
    """A provider built with no arguments."""


def make_provider() -> Provider:
    return Provider()


def make_calendar(*, token_file: str | Path) -> Provider:
    """A calendar factory that, like Team 5's, needs a token file."""
    return Provider()


NOT_CALLABLE = 42


class TokenCalendar:
    """Records the token file it was built with; otherwise does nothing."""

    def __init__(self, token_file: str) -> None:
        self.token_file = token_file

    def create(self) -> None: ...
    def get(self) -> None: ...
    def replace(self) -> None: ...
    def delete(self) -> None: ...


def make_token_calendar(*, token_file: str) -> TokenCalendar:
    return TokenCalendar(token_file)


def failing_factory() -> Provider:
    raise RuntimeError("secret credential missing")


def storage_that_makes_parents() -> InMemoryDocumentStorage:
    """The in-memory storage, making missing parent folders as Dropbox does."""
    return InMemoryDocumentStorage(folders=(), make_parents=True)


def provider_calls() -> int:
    """Every call any fake account's tracker, calendar or storage received
    (all users', in this test)."""
    from tests import app_support  # imports this module, so not at the top

    fakes = app_support.current()
    return sum(
        account.resource.failures.total_calls()
        for connector in (fakes.trello, fakes.google_calendar, fakes.dropbox)
        for account in connector.server.accounts.values()
    )


async def allow_scripted_tool(name: str) -> bool:
    """Enabled controls for isolated tool-loop tests with mocked transports."""
    return True

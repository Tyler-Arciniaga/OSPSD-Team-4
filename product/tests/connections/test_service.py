"""ConnectionService over the in-memory repository and the fake connectors:
per-user providers, status, tokens, refresh and save_if_changed (#111 part 1).
"""

import logging
from datetime import timedelta

import pytest
from calendar_contract import CreateEvent

from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    CONNECTOR_VARIABLES,
    PROVIDERS,
    Provider,
    ProviderNotRequested,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    TokenSet,
    connector_paths_from_env,
    load_connectors,
)
from ospsd_team4_product.connections.service import REFRESH_MARGIN, ConnectionService
from ospsd_team4_product.fakes.connectors import (
    FAKE_CONNECTOR_IMPORT_PATHS,
    FakeDropboxConnector,
    FakeGoogleCalendarConnector,
    FakeTrelloConnector,
)
from tests.connections.support import ALICE, BOB, START, World, complete_oauth

ALL = PROVIDERS

# Puts the trello access token (1 hour) inside the refresh margin.
INTO_MARGIN = timedelta(hours=1) - REFRESH_MARGIN + timedelta(seconds=1)


def test_providers_for_returns_each_users_own_accounts(world: World) -> None:
    world.connect_all(ALICE, "alice")
    world.connect_all(BOB, "bob")

    bob = world.service.providers_for(BOB, ALL)
    card = bob.tracker.create_issue("Bob's private card")
    event = bob.calendar.create(
        CreateEvent(
            title="Bob's block",
            start=START.isoformat(),
            end=(START + timedelta(hours=1)).isoformat(),
        )
    )
    bob.storage.create("/bob.md", b"bob")

    alice = world.service.providers_for(ALICE, ALL)
    assert card.id not in {issue.id for issue in alice.tracker.list_issues(limit=50)}
    assert card.id in {issue.id for issue in bob.tracker.list_issues(limit=50)}
    calendars = world.fakes.google_calendar.server.accounts
    assert event.id in calendars["bob-google_calendar"].resource.events
    assert calendars["alice-google_calendar"].resource.events == {}
    assert [f.path for f in alice.storage.list_files("/")] == []
    assert alice.tracker is not bob.tracker


def test_providers_for_without_a_connection_builds_nothing(world: World) -> None:
    world.connect(ALICE, "trello", "alice-trello")
    trello_calls = world.fakes.trello.server.calls("introspect")

    with pytest.raises(ReconnectRequired) as raised:
        world.service.providers_for(ALICE, ALL)

    assert raised.value.details == {
        "provider": "google_calendar",
        "reason": "not_connected",
    }
    # No fallback: no other account was looked up.
    assert world.fakes.google_calendar.server.calls("introspect") == 0
    # Nothing was built, not even the connected tracker.
    assert world.fakes.trello.server.calls("introspect") == trello_calls


def test_status_reports_every_provider(world: World) -> None:
    assert world.service.status(ALICE) == dict.fromkeys(PROVIDERS, "not_connected")

    world.connect(ALICE, "trello", "alice-trello")
    world.connect(ALICE, "dropbox", "alice-dropbox")
    world.fakes.dropbox.server.fail_next("refresh", "invalid_grant")
    world.clock.advance(INTO_MARGIN)
    with pytest.raises(ReconnectRequired):
        world.service.tokens(ALICE, "dropbox")

    assert world.service.status(ALICE) == {
        "trello": "connected",
        "google_calendar": "not_connected",
        "dropbox": "reconnect_required",
    }
    assert world.service.status(BOB) == dict.fromkeys(PROVIDERS, "not_connected")


def test_tokens_and_save_if_changed_round_trip(world: World) -> None:
    stored = world.connect(ALICE, "trello", "alice-trello").tokens
    assert world.service.tokens(ALICE, "trello") == stored
    assert stored is not None

    assert world.service.save_if_changed(ALICE, "trello", stored) is False
    changed = TokenSet(
        access_token="library-refreshed",
        refresh_token=stored.refresh_token,
        access_expires_at=stored.access_expires_at + timedelta(hours=1),
        scopes=stored.scopes,
    )
    assert world.service.save_if_changed(ALICE, "trello", changed) is True
    assert world.service.tokens(ALICE, "trello") == changed

    # A connection that does not exist is never created by a save.
    assert world.service.save_if_changed(BOB, "trello", changed) is False
    assert world.repository.get(BOB, "trello") is None


def test_tokens_outside_the_margin_are_not_refreshed(world: World) -> None:
    stored = world.connect(ALICE, "trello", "alice-trello").tokens
    world.clock.advance(INTO_MARGIN - timedelta(seconds=2))

    assert world.service.tokens(ALICE, "trello") == stored
    assert world.fakes.trello.server.calls("refresh") == 0


def test_expiring_tokens_are_refreshed_and_every_token_saved(world: World) -> None:
    stored = world.connect(ALICE, "trello", "alice-trello").tokens
    assert stored is not None
    world.clock.advance(INTO_MARGIN)

    refreshed = world.service.tokens(ALICE, "trello")

    assert refreshed.access_token != stored.access_token
    assert refreshed.refresh_token != stored.refresh_token  # Trello rotates
    record = world.repository.get(ALICE, "trello")
    assert record is not None and record.tokens == refreshed
    # The next request uses the new token, with no further refresh.
    assert world.service.tokens(ALICE, "trello") == refreshed
    assert world.fakes.trello.server.calls("refresh") == 1


def test_invalid_grant_requires_reconnecting(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    stored = world.connect(ALICE, "trello", "alice-trello").tokens
    assert stored is not None and stored.refresh_token is not None
    world.fakes.trello.server.fail_next("refresh", "invalid_grant")
    world.clock.advance(INTO_MARGIN)

    with caplog.at_level(logging.WARNING), pytest.raises(ReconnectRequired) as raised:
        world.service.tokens(ALICE, "trello")

    assert raised.value.details == {"provider": "trello", "reason": "revoked"}
    record = world.repository.get(ALICE, "trello")
    assert record is not None
    assert record.status == "reconnect_required" and record.tokens is None
    assert "security event" in caplog.text
    assert stored.access_token not in caplog.text
    assert stored.refresh_token not in caplog.text
    with pytest.raises(ReconnectRequired, match="revoked"):
        world.service.tokens(ALICE, "trello")


def test_transient_refresh_failure_leaves_the_row_unchanged(world: World) -> None:
    world.connect(ALICE, "dropbox", "alice-dropbox")
    before = world.repository.get(ALICE, "dropbox")
    world.fakes.dropbox.server.outage = True
    world.clock.advance(INTO_MARGIN)

    with pytest.raises(ProviderTemporarilyUnavailable) as raised:
        world.service.tokens(ALICE, "dropbox")

    assert raised.value.retryable is True
    assert world.repository.get(ALICE, "dropbox") == before


def test_dropbox_refresh_keeps_the_refresh_token(world: World) -> None:
    stored = world.connect(ALICE, "dropbox", "alice-dropbox").tokens
    assert stored is not None
    world.clock.advance(INTO_MARGIN)

    refreshed = world.service.tokens(ALICE, "dropbox")

    assert refreshed.access_token != stored.access_token
    assert refreshed.refresh_token == stored.refresh_token


def test_access_token_without_refresh_token_expires(world: World) -> None:
    # Google returns a refresh token only on the account's first consent.
    complete_oauth(world.fakes.google_calendar, "alice-google")
    second = complete_oauth(world.fakes.google_calendar, "alice-google")
    assert second.refresh_token is None
    world.service.record_connection(ALICE, "google_calendar", second)

    world.clock.advance(INTO_MARGIN)
    assert world.service.tokens(ALICE, "google_calendar") == second  # still valid
    world.clock.advance(REFRESH_MARGIN)

    with pytest.raises(ReconnectRequired, match="expired"):
        world.service.tokens(ALICE, "google_calendar")
    assert world.service.status(ALICE)["google_calendar"] == "reconnect_required"
    assert world.fakes.google_calendar.server.calls("refresh") == 0


def test_record_connection_replaces_with_a_new_id(world: World) -> None:
    first = world.connect(ALICE, "trello", "alice-trello")
    second = world.connect(ALICE, "trello", "alice-other-trello")

    assert second.id != first.id
    assert world.repository.get(ALICE, "trello") == second
    assert second.external_account_id == "alice-other-trello"
    assert second.account_label == "alice-other-trello@trello.fake.test"


def test_configuration_selects_the_fakes_by_import_path() -> None:
    connectors = load_connectors(FAKE_CONNECTOR_IMPORT_PATHS)

    assert isinstance(connectors.trello, FakeTrelloConnector)
    assert isinstance(connectors.google_calendar, FakeGoogleCalendarConnector)
    assert isinstance(connectors.dropbox, FakeDropboxConnector)


def test_a_connector_for_the_wrong_provider_is_refused() -> None:
    paths = {
        **FAKE_CONNECTOR_IMPORT_PATHS,
        "dropbox": FAKE_CONNECTOR_IMPORT_PATHS["trello"],
    }

    with pytest.raises(
        ConfigError, match="^DROPBOX_CONNECTOR does not name a dropbox connector$"
    ) as raised:
        load_connectors(paths)
    assert "ospsd_team4_product" not in str(raised.value)


def test_a_malformed_connector_path_names_the_variable() -> None:
    paths = {**FAKE_CONNECTOR_IMPORT_PATHS, "trello": "not a path"}

    with pytest.raises(ConfigError, match="^TRELLO_CONNECTOR must have") as raised:
        load_connectors(paths)
    assert "not a path" not in str(raised.value)


def test_a_missing_connector_path_names_the_variable() -> None:
    paths: dict[Provider, str] = {
        k: v for k, v in FAKE_CONNECTOR_IMPORT_PATHS.items() if k != "trello"
    }

    with pytest.raises(ConfigError, match="TRELLO_CONNECTOR"):
        load_connectors(paths)


def test_providers_for_builds_only_what_the_operation_needs(world: World) -> None:
    """Issue-status needs only the tracker, so it works with only Trello."""
    world.connect(ALICE, "trello", "alice-trello", {"list_id": "L"})

    providers = world.service.providers_for(ALICE, {"trello"})

    # The tracker is built and answers (each fake account starts with demo issues).
    assert providers.tracker.list_issues(limit=50)
    with pytest.raises(ProviderNotRequested):
        providers.calendar  # noqa: B018  (reading it is the point)
    with pytest.raises(ProviderNotRequested):
        providers.storage  # noqa: B018
    # Nothing was looked up for the providers that were not needed.
    assert world.fakes.google_calendar.server.calls("introspect") == 0
    assert world.fakes.dropbox.server.calls("introspect") == 0


def test_a_missing_needed_connection_builds_nothing(world: World) -> None:
    world.connect(ALICE, "trello", "alice-trello")
    world.connect(ALICE, "dropbox", "alice-dropbox")
    builds_before = world.fakes.trello.server.calls("introspect")

    with pytest.raises(ReconnectRequired) as raised:
        world.service.providers_for(ALICE, {"trello", "google_calendar"})

    assert raised.value.details == {
        "provider": "google_calendar",
        "reason": "not_connected",
    }
    # Building a fake provider looks its account up; Trello was not built.
    assert world.fakes.trello.server.calls("introspect") == builds_before


@pytest.mark.parametrize("needs", [set(), {"github"}, {"trello", "linear"}])
def test_needs_must_name_known_providers(world: World, needs: set[str]) -> None:
    world.connect_all(ALICE, "alice")

    with pytest.raises(ValueError, match="needs"):
        world.service.providers_for(ALICE, needs)  # type: ignore[arg-type]


def test_connector_paths_come_from_the_connector_variables() -> None:
    environ = {
        "TRELLO_CONNECTOR": "pkg.trello:make",
        "GOOGLE_CALENDAR_CONNECTOR": " pkg.calendar:make ",
        "DROPBOX_CONNECTOR": "pkg.dropbox:make",
        "TRELLO_TOKEN": "never read",
    }

    assert connector_paths_from_env(environ) == {
        "trello": "pkg.trello:make",
        "google_calendar": "pkg.calendar:make",
        "dropbox": "pkg.dropbox:make",
    }
    assert dict(CONNECTOR_VARIABLES) == {
        "trello": "TRELLO_CONNECTOR",
        "google_calendar": "GOOGLE_CALENDAR_CONNECTOR",
        "dropbox": "DROPBOX_CONNECTOR",
    }


@pytest.mark.parametrize("missing", list(CONNECTOR_VARIABLES.values()))
def test_a_missing_connector_variable_is_named(missing: str) -> None:
    environ = {variable: "pkg.module:make" for variable in CONNECTOR_VARIABLES.values()}
    environ[missing] = "  "

    with pytest.raises(ConfigError) as raised:
        connector_paths_from_env(environ)

    assert str(raised.value) == f"{missing} is not set"


def test_the_repository_service_is_a_connection_service(world: World) -> None:
    """mypy checks this assignment: the Protocol lists every method callers
    use (routes and the connect flow included), so it cannot drift from the
    implementation."""
    service: ConnectionService = world.service
    assert service.record(ALICE, "trello") is None


def test_reconnecting_the_same_account_keeps_its_settings(world: World) -> None:
    """Settings chosen after connecting (#112's Trello list) survive a
    reconnect of the same account, and are dropped for another account."""
    tokens = complete_oauth(world.fakes.trello, "alice-trello")
    world.service.record_connection(ALICE, "trello", tokens, {"list_id": "L1"})

    world.connect(ALICE, "trello", "alice-trello")
    kept = world.repository.get(ALICE, "trello")
    world.connect(ALICE, "trello", "alice-other-trello")
    switched = world.repository.get(ALICE, "trello")

    assert kept is not None and kept.settings == {"list_id": "L1"}
    assert switched is not None and switched.settings == {}


def test_mark_reconnect_required_drops_the_tokens_and_logs_no_token(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A provider rejected the token during an operation (#114)."""
    caplog.set_level(logging.INFO)
    record = world.connect(ALICE, "dropbox", "alice-dropbox")
    world.connect(BOB, "dropbox", "bob-dropbox")
    assert record.tokens is not None
    access = record.tokens.access_token

    world.service.mark_reconnect_required(ALICE, "dropbox")

    marked = world.repository.get(ALICE, "dropbox")
    assert marked is not None
    assert marked.status == "reconnect_required" and marked.tokens is None
    assert world.service.status(ALICE)["dropbox"] == "reconnect_required"
    assert world.service.status(BOB)["dropbox"] == "connected"
    with pytest.raises(ReconnectRequired) as raised:
        world.service.providers_for(ALICE, {"dropbox"})
    assert raised.value.reason == "revoked"
    assert "security event: dropbox grant rejected during a call" in caplog.text
    assert access not in caplog.text


def test_mark_reconnect_required_does_not_create_a_connection(world: World) -> None:
    world.service.mark_reconnect_required(ALICE, "dropbox")

    assert world.repository.get(ALICE, "dropbox") is None

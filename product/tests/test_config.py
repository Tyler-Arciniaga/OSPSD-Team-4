"""Startup configuration: the refused shared-credential and provider
variables, defaults and the state database URL. (Connector import paths and
TOKEN_ENCRYPTION_KEYS are tested in tests/connections.)"""

from datetime import time

import pytest

from ospsd_team4_product.config import (
    FALLBACK_MINUTES,
    FALLBACK_TIMEZONE,
    LEGACY_PROVIDER_VARIABLES,
    SHARED_CREDENTIAL_VARIABLES,
    ConfigError,
    WorkingWindow,
    load_config,
    resolve_import_path,
)
from tests import helpers

BASE = {"STATE_DB_URL": "memory://"}


def test_valid_config_applies_defaults() -> None:
    config = load_config(BASE)

    assert config.default_working_window == WorkingWindow(time(9, 0), time(17, 0))
    assert config.default_minutes == FALLBACK_MINUTES
    assert config.default_timezone == FALLBACK_TIMEZONE
    assert config.claim_window_days == 7


@pytest.mark.parametrize(("value", "days"), [("1", 1), ("30", 30), ("365", 365)])
def test_claim_window_days_can_be_set(value: str, days: int) -> None:
    assert load_config(BASE | {"CLAIM_WINDOW_DAYS": value}).claim_window_days == days


def test_explicit_defaults_are_used() -> None:
    config = load_config(
        BASE
        | {
            "DEFAULT_WORKING_WINDOW": "08:30-12:00",
            "DEFAULT_MINUTES": "45",
            "DEFAULT_TIMEZONE": "Europe/Berlin",
        }
    )

    assert config.default_working_window == WorkingWindow(time(8, 30), time(12, 0))
    assert config.default_minutes == 45
    assert config.default_timezone == "Europe/Berlin"


SECRET_VALUE = "sk-live-SHARED-DEVELOPER-SECRET"


@pytest.mark.parametrize("variable", SHARED_CREDENTIAL_VARIABLES)
def test_a_shared_developer_credential_stops_startup(variable: str) -> None:
    """No fallback to one developer's account (#111, step 7)."""
    with pytest.raises(ConfigError) as error:
        load_config(BASE | {variable: SECRET_VALUE})

    assert str(error.value).startswith(f"{variable} is set")
    assert SECRET_VALUE not in str(error.value)


@pytest.mark.parametrize("variable", LEGACY_PROVIDER_VARIABLES)
def test_an_old_provider_variable_stops_startup(variable: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(
            BASE | {variable: "ospsd_team4_product.fakes:InMemoryIssueProvider"}
        )

    assert str(error.value).startswith(f"{variable} is no longer used")


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_import_path_names_the_variable(value: str | None) -> None:
    environ = {} if value is None else {"TRELLO_CONNECTOR": value}

    with pytest.raises(
        ConfigError, match="^Missing required configuration: TRELLO_CONNECTOR$"
    ):
        resolve_import_path("TRELLO_CONNECTOR", environ)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("no-colon", "must have the form module:attr"),
        ("not_a_module_xyz:thing", "names a module that cannot be imported"),
        ("tests.helpers:missing", "names an attribute that does not exist"),
        ("tests.helpers:NOT_CALLABLE", "must name a callable"),
    ],
)
def test_bad_import_path_names_variable_but_not_value(value: str, message: str) -> None:
    with pytest.raises(ConfigError) as error:
        resolve_import_path("TRELLO_CONNECTOR", {"TRELLO_CONNECTOR": value})

    assert str(error.value).startswith("TRELLO_CONNECTOR")
    assert message in str(error.value)
    assert value not in str(error.value)


def test_an_import_path_resolves_the_callable() -> None:
    factory = resolve_import_path(
        "TRELLO_CONNECTOR", {"TRELLO_CONNECTOR": "tests.helpers:make_provider"}
    )

    assert factory is helpers.make_provider


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("DEFAULT_WORKING_WINDOW", "9-17"),
        ("DEFAULT_WORKING_WINDOW", "17:00-09:00"),
        ("DEFAULT_WORKING_WINDOW", "09:00-09:00"),
        ("DEFAULT_WORKING_WINDOW", "25:00-26:00"),
        ("DEFAULT_MINUTES", "0"),
        ("DEFAULT_MINUTES", "-5"),
        ("DEFAULT_MINUTES", "ninety"),
        ("DEFAULT_MINUTES", "1441"),
        ("CLAIM_WINDOW_DAYS", "0"),
        ("CLAIM_WINDOW_DAYS", "366"),
        ("CLAIM_WINDOW_DAYS", "-1"),
        ("CLAIM_WINDOW_DAYS", "a week"),
        ("CLAIM_WINDOW_DAYS", "7.5"),
        ("DEFAULT_TIMEZONE", "Mars/Olympus"),
        ("DEFAULT_TIMEZONE", "../etc"),
    ],
)
def test_malformed_default_names_the_variable(variable: str, value: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(BASE | {variable: value})

    assert str(error.value).startswith(variable)


# STATE_DB_URL

DB_URL = "postgresql://focus:sk-SECRET-pw@dpg-example-a/focus_day"


@pytest.mark.parametrize("value", [None, ""])
def test_missing_state_db_url(value: str | None) -> None:
    environ = dict(BASE)
    if value is None:
        del environ["STATE_DB_URL"]
    else:
        environ["STATE_DB_URL"] = value

    with pytest.raises(
        ConfigError, match="^Missing required configuration: STATE_DB_URL$"
    ):
        load_config(environ)


@pytest.mark.parametrize(
    "value",
    [
        "sqlite:///tmp/state.db",
        "mysql://focus:sk-SECRET-pw@db/focus_day",
        "postgresql:///focus_day",
        "/var/data/state.db",
        "memory:",
        "http://[sk-SECRET-pw",
    ],
)
def test_state_db_url_must_be_postgres(value: str) -> None:
    with pytest.raises(ConfigError) as raised:
        load_config(BASE | {"STATE_DB_URL": value})

    assert str(raised.value) == (
        "STATE_DB_URL must be a postgresql:// URL (or memory:// for the in-memory store)"
    )
    assert "SECRET" not in str(raised.value)


@pytest.mark.parametrize(
    "value", [DB_URL, "postgres://focus@localhost:5432/focus_day", "memory://"]
)
def test_state_db_url_is_accepted(value: str) -> None:
    assert load_config(BASE | {"STATE_DB_URL": value}).state_db_url == value


def test_state_db_url_is_left_out_of_repr() -> None:
    config = load_config(BASE | {"STATE_DB_URL": DB_URL})

    assert "SECRET" not in repr(config)

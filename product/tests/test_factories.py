"""What startup builds: stores and connectors, never a provider (#111)."""

import ast
from pathlib import Path

from fastapi.testclient import TestClient
from issue_tracker_contract.interface import IssueProvider

from ospsd_team4_product import factories
from ospsd_team4_product.main import app
from tests import app_support

FACTORIES = Path(factories.__file__)


def test_factories_build_no_provider() -> None:
    """No provider constructor, provider contract or `build_providers`."""
    tree = ast.parse(FACTORIES.read_text())
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not imported & {
        "calendar_contract",
        "cloud_storage_api",
        "issue_tracker_contract.interface",
    }
    assert not hasattr(factories, "build_providers")
    assert not hasattr(factories, "Providers")


def test_startup_builds_no_provider(monkeypatch: object) -> None:
    """After startup no fake account (and so no provider) exists until a
    signed-in user's request builds one from their own connection."""
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)  # type: ignore[attr-defined]
    with TestClient(app) as client:
        state = client.app.state  # type: ignore[attr-defined]
        assert not hasattr(state, "providers")
        fakes = app_support.current()
        assert fakes.trello.server.accounts == {}
        assert fakes.google_calendar.server.accounts == {}
        assert fakes.dropbox.server.accounts == {}
        assert not any(
            isinstance(value, IssueProvider) for value in vars(state).values()
        )

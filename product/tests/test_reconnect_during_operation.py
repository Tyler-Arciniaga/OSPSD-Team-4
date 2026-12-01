"""A provider rejecting the user's token during an operation (#114).

The storage adapter turns a ReconnectRequired raised by the provider into
409 `reconnect_required`, and the connector's `grant_rejected` hook marks the
connection it was built from, so the next request fails fast. These tests inject the ReconnectRequired into the
in-memory storage; tests/connections/test_dropbox_connector.py shows the real
Dropbox connector raising it from a Dropbox auth error.
"""

import logging

import pytest

from ospsd_team4_product.connections.connector import (
    ConnectionHooks,
    ReconnectRequired,
    ReportsRejectedGrant,
)
from ospsd_team4_product.fakes.storage import InMemoryDocumentStorage
from ospsd_team4_product.store import StoreError
from tests.test_focus_day import FAKES, REQUEST, Service, service

__all__ = ["FAKES", "service"]


def connections(svc: Service) -> dict[str, str]:
    response = svc.client.get("/v1/connections")
    assert response.status_code == 200, response.text
    return {row["provider"]: row["status"] for row in response.json()["connections"]}


def test_a_rejected_token_during_the_doc_write_is_a_partial_409(
    service: Service,
) -> None:
    proposal = service.propose(REQUEST).json()
    service.storage.failures.fail("replace", ReconnectRequired("dropbox", "revoked"))

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "write_standup_doc"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "dropbox", "reason": "revoked"}
    assert body["error"]["retryable"] is False
    assert body["error"]["may_have_applied"] is False
    assert len(body["created"]) == 3
    assert set(service.calendar.events) == set(body["created"].values())
    assert connections(service)["dropbox"] == "reconnect_required"
    assert connections(service)["trello"] == "connected"


def test_a_rejected_token_during_the_doc_check_fails_before_any_event(
    service: Service,
) -> None:
    proposal = service.propose(REQUEST).json()
    service.storage.failures.fail(
        "get_metadata", ReconnectRequired("dropbox", "expired")
    )

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "check_doc"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "dropbox", "reason": "expired"}
    assert body["created"] == {}
    assert service.calendar.events == {}
    assert connections(service)["dropbox"] == "reconnect_required"


def test_the_next_request_then_fails_fast_before_any_provider_call(
    service: Service,
) -> None:
    proposal = service.propose(REQUEST).json()
    service.storage.failures.fail("replace", ReconnectRequired("dropbox", "revoked"))
    service.confirm(REQUEST, proposal["plan"])
    listed = service.tracker.failures.calls("list_issues")

    response = service.post(REQUEST)

    assert response.status_code == 409
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["details"] == {"provider": "dropbox", "reason": "revoked"}
    assert service.tracker.failures.calls("list_issues") == listed


def test_failing_to_mark_the_connection_does_not_replace_the_409(
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def unavailable(*_: object, **__: object) -> None:
        raise StoreError("down", cause="OperationalError")

    monkeypatch.setattr(
        service.client.app.state.connections,  # type: ignore[attr-defined]
        "mark_reconnect_required",
        unavailable,
    )
    proposal = service.propose(REQUEST).json()
    service.storage.failures.fail("replace", ReconnectRequired("dropbox", "revoked"))
    caplog.set_level(logging.ERROR)

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "reconnect_required"
    assert "could not mark the connection: StoreError" in caplog.text


def test_a_rejected_token_marks_only_the_connection_it_was_built_from() -> None:
    storage = InMemoryDocumentStorage()
    storage.failures.fail("get_metadata", ReconnectRequired("dropbox", "revoked"))
    marked: list[str] = []
    hooks = ConnectionHooks(
        save_tokens=lambda _: None, grant_rejected=lambda: marked.append("old")
    )

    with pytest.raises(ReconnectRequired):
        ReportsRejectedGrant(storage, hooks).get_metadata("/x")

    assert marked == ["old"]

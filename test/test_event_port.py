"""The Event port (``events.api.EventPort``) and its one form, ``events.local.LocalEvents``:
each call of the port is there with the port's own shape, and ``delete`` with an address
reaches only that address's row."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.events import api
from kiro_crew.events.local import LocalEvents


class Sender:
    def send(self, *, address: str, event: dict) -> dict:
        return {"delivery_id": event["id"]}


@pytest.fixture
def events(tmp_path: Path) -> LocalEvents:
    return LocalEvents(tmp_path / "events.db", Sender(), clock=lambda: 1_800_000_000.0)


def _row(row_id: str, to: str) -> dict[str, Any]:
    return {
        "id": row_id,
        "made_by": "chat-1",
        "to": to,
        "source": {"kind": "resource", "server": "files", "uri": f"file:///{row_id}"},
    }


def _port_calls() -> list[str]:
    return [name for name in vars(api.EventPort) if not name.startswith("_")]


def test_the_local_form_has_every_call_of_the_port_in_its_shape() -> None:
    assert _port_calls() == ["put", "delete", "get", "page", "set_health", "version"]
    for name in _port_calls():
        port = inspect.signature(getattr(api.EventPort, name)).parameters
        local = inspect.signature(getattr(LocalEvents, name)).parameters
        # Every argument the port names, by the same name and kind; the form may take more.
        assert [(p.name, p.kind) for p in port.values()] == [
            (p.name, p.kind) for p in local.values() if p.name in port
        ], name


def test_delete_with_an_address_reaches_only_that_addresss_row(events: LocalEvents) -> None:
    events.put(subscription=_row("sub1", "inbox-a"))
    events.put(subscription=_row("sub2", "inbox-b"))
    assert events.take("sub1", state={}, entries=[("e:1", {"n": 1})])
    assert events.delete(id="sub1", to="inbox-b") is False
    assert events.get("sub1") is not None and events.outbox_size("sub1") == 1
    assert events.delete(id="sub1", to="inbox-a") is True
    assert events.get("sub1") is None and events.outbox_size("sub1") == 0
    assert events.get("sub2") is not None
    assert events.delete(id="sub1", to="inbox-a") is False


def test_delete_without_an_address_is_todays(events: LocalEvents) -> None:
    events.put(subscription=_row("sub1", "inbox-a"))
    assert events.take("sub1", state={}, entries=[("e:1", {"n": 1})])
    assert events.delete(id="sub1") is True
    assert events.get("sub1") is None and events.outbox_size("sub1") == 0
    assert events.delete(id="unknown") is False


def test_the_port_says_its_version(events: LocalEvents) -> None:
    assert events.version() == api.PORT_VERSION == 1

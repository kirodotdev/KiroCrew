"""``subscribe``: an MCP server's event, held by the gateway over ``/api/automation``."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.mcp_tools import automation
from kiro_crew.mcp_tools import automation_subscribe as tool
from kiro_crew.mcp_tools.catalog import automation_subscribe as catalog

SESSION = "dashboard_chat-1-abc"


def test_an_event_is_held_by_the_gateway_for_the_attested_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []

    def _post(path: str, payload: dict, **kw: Any) -> dict:
        calls.append((path, payload))
        return {"ok": True, "text": "Subscribed. id: evs_1"}

    monkeypatch.setattr(
        automation.mcp_core, "require_strict_session_key", lambda *_a: (SESSION, "")
    )
    monkeypatch.setattr(automation.mcp_core, "_post", _post)
    args = {"server": "watch", "event": "a.b", "arguments": {"url": "u"}, "text": "go"}
    assert tool.subscribe("subscribe", args) == "Subscribed. id: evs_1"
    ((path, body),) = calls
    assert path == "/api/automation"
    assert body["op"] == "subscribe"
    assert body["args"] == args


def test_subscribe_takes_no_resource_form() -> None:
    (schema,) = catalog.schemas()
    props = schema["inputSchema"]["properties"]
    assert "uri" not in props and "source" not in props
    assert schema["inputSchema"]["required"] == ["server", "event", "text"]


@pytest.mark.parametrize("on", [True, False])
def test_subscribe_is_listed_only_while_the_switch_is_on(
    monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    monkeypatch.setattr(tool, "_switch_on", lambda: on)
    assert [t["name"] for t in catalog.advertised()] == (["subscribe"] if on else [])


def test_the_switch_reads_the_config_and_fails_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.config import KiroCrewConfig

    on = [True]

    def load() -> Any:
        if on[0] is None:
            raise OSError("config unreadable")
        return SimpleNamespace(
            mcp_gateway=SimpleNamespace(event_subscriptions=SimpleNamespace(enabled=on[0]))
        )

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(load))
    assert catalog._switch_on() is True
    on[0] = False
    assert catalog._switch_on() is False
    on[0] = None  # type: ignore[call-overload]
    assert catalog._switch_on() is False  # Unreadable: off, never raises.

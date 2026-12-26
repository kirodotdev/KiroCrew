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

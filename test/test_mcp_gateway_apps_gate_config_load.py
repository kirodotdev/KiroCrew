"""The MCP Apps switch is read only for a reply that could render an app.

``Backend._maybe_intercept_ui_result`` runs for every reply a shared backend routes,
and the switch it consults, ``_mcp_apps_enabled``, runs a whole
``KiroCrewConfig.load()``. Only a successful ``tools/call`` that names a ``ui://``
resource can render, so the switch is read for those replies, live on each one, and
for no other.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import _line, _make_backend, _settle

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway.backend import MCP_APPS_ENV_FLAG, Backend, _PendingRequest

REPLIES = 5

_NO_UI_REPLIES: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "tools/call": (
        "tools/call",
        {"name": "t", "arguments": {}},
        {"content": [{"type": "text", "text": "ok"}]},
    ),
    "tools/call isError": ("tools/call", {"name": "t", "arguments": {}}, {"isError": True}),
    "resources/read": ("resources/read", {"uri": "file:///notes.txt"}, {"contents": []}),
    "prompts/get": ("prompts/get", {"name": "p"}, {"messages": []}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_NO_UI_REPLIES))
async def test_a_reply_that_names_no_ui_resource_loads_no_config(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(MCP_APPS_ENV_FLAG, raising=False)
    method, params, result = _NO_UI_REPLIES[kind]
    loads = 0
    original = KiroCrewConfig.load.__func__  # type: ignore[attr-defined]

    def counting(cls: Any) -> Any:
        nonlocal loads
        loads += 1
        return original(cls)

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(counting))
    backend = _make_backend()
    backend._init_state = "ready"
    backend.supports_caller_identity = False
    await backend.attach_stub("s0")
    for i in range(REPLIES):
        await backend.forward_from_stub(
            "s0", {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
        )
        fid = next(iter(backend._pending_requests))
        await backend._handle_stdout_line(_line({"jsonrpc": "2.0", "id": fid, "result": result}))
    assert loads == 0, (
        f"{loads} config loads for {REPLIES} {kind} replies that name no ui:// resource; "
        "the MCP Apps switch should be read only for a reply that could render"
    )


@pytest.mark.asyncio
async def test_a_reply_that_names_a_ui_resource_reads_the_switch_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(MCP_APPS_ENV_FLAG, raising=False)
    cfg = KiroCrewConfig.load()
    loads = 0

    def counting() -> KiroCrewConfig:
        nonlocal loads
        loads += 1
        return cfg

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(counting))
    parked: list[str] = []

    async def record_render(self: Backend, pending: Any, msg: Any, resource_uri: str) -> None:
        parked.append(resource_uri)

    monkeypatch.setattr(Backend, "_fetch_and_deliver_ui", record_render)
    backend = _make_backend()
    pending = _PendingRequest("s1", 1, "tools/call", tool_name="draw")
    reply = {"result": {"content": [], "_meta": {"ui": {"resourceUri": "ui://draw/app.html"}}}}

    assert await backend._maybe_intercept_ui_result(pending, reply) is True
    monkeypatch.setattr(cfg.mcp_gateway, "apps_enabled", False)
    assert await backend._maybe_intercept_ui_result(pending, reply) is False
    await _settle(backend)
    assert (loads, parked) == (2, ["ui://draw/app.html"])

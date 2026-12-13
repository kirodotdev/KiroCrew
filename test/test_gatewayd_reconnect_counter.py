"""The gateway daemon counts a reconnecting stub's replayed handshake.

A reconnecting stub records no metric itself, because recording one would build
the whole metrics recorder inside it. It marks its Register ``reconnect``, and
:func:`gatewayd._handle_connection` counts ``kirocrew.mcp.reconnects`` once, at
that connection's first ``initialize``. The handler is driven with the in-memory
doubles of ``test_gatewayd_more_coverage``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_gatewayd_more_coverage import (  # noqa: F401 -- fixtures
    _fake_backend,
    _fake_pool,
    _FakeWriter,
    _handle,
    _isolate_module_globals,
    _register_frame,
    _ScriptedReader,
    peer_ok,
)

from kiro_crew.mcp_gateway import gatewayd as gw

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _CountingRecorder:
    """Captures the counters the daemon emits, as ``metrics.provider`` would."""

    def __init__(self) -> None:
        self.counters: list[dict[str, Any]] = []

    def counter(self, name: str, value: int = 1, *, attrs: Any = None, **_kw: Any) -> None:
        self.counters.append({"name": name, "value": value, "attrs": dict(attrs or {})})

    def reconnects(self) -> list[dict[str, Any]]:
        return [c for c in self.counters if c["name"] == "kirocrew.mcp.reconnects"]


class TestReconnectCounter:
    """The daemon counts a reconnect once, at the replayed ``initialize`` of a
    Register marked ``reconnect``, with ``pool`` from the backend it serves, and
    keeps the mark out of the Register it retains (a resource-subscription
    holder re-registers from that, and is no reconnect)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "marked,poolable,retreat,expected",
        [
            (True, True, False, [{"pool": True}]),
            (True, False, False, [{"pool": False}]),
            (True, True, True, [{"pool": False}]),
            (False, True, False, []),
            (False, False, False, []),
        ],
        ids=[
            "reconnect-shared",
            "reconnect-private",
            "reconnect-retreated",
            "plain-shared",
            "plain-private",
        ],
    )
    async def test_the_replayed_initialize_is_counted_once(
        self, peer_ok, monkeypatch, marked, poolable, retreat, expected  # noqa: F811
    ):
        rec = _CountingRecorder()
        monkeypatch.setattr("kiro_crew.metrics.provider.get_recorder", lambda: rec)
        if retreat:
            monkeypatch.setattr(
                "kiro_crew.mcp_gateway.hazards.retreat_codes", lambda *_a, **_k: ["roots"]
            )
        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        seen: list[gw._StubConn] = []
        real_add = gw._conn_index_add

        def _spy(conn: gw._StubConn) -> None:
            seen.append(conn)
            real_add(conn)

        monkeypatch.setattr(gw, "_conn_index_add", _spy)
        register = _register_frame(poolable=poolable)
        if marked:
            register["reconnect"] = True

        await _handle(
            _ScriptedReader(
                register,
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}},
            ),
            _FakeWriter(),
            _fake_pool(),
        )

        assert backend.forward_from_stub.await_count == 2, "both initializes reached the bridge"
        assert [c["attrs"] for c in rec.reconnects()] == expected
        assert all(c["value"] == 1 for c in rec.reconnects())
        assert len(seen) == 1
        assert seen[0].private_backend is (not poolable or retreat)
        assert seen[0].register is not None
        assert "reconnect" not in seen[0].register

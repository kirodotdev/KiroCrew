"""The edition decides, when a chat attaches, whether a server may run in the gateway.

``McpToolingProvider.mcp_share_now`` answers ``"share"`` or ``"per_chat"``. On
``"per_chat"`` the attach is refused as a fall-back, so that chat runs its own copy in
its own sandbox. The answer is kept 10 minutes for ``"share"`` and 60 seconds for
``"per_chat"``, so a burst of chats asks once.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_gatewayd_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clean_gateway_globals,
    _pool_key,
)
from test_mcp_gateway_spawn_gate import peer_ok  # noqa: F401 -- the confirmed-peer fixture
from test_mcp_gateway_spawn_gate import (
    _await_state,
    _FakeWriter,
    _register_frame,
    _ScriptedReader,
    _within_ceiling,
)

from kiro_crew.mcp_gateway import backend_wire
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import admission_protocol
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.platform.defaults import DefaultMcpToolingProvider

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _Edition:
    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    def mcp_share_now(self, server: str) -> Any:
        self.asked.append(server)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class _Spawned(Exception):
    """The spawn was reached: the server runs in the gateway."""


async def _attach(monkeypatch, new_attach: bool = True) -> BaseException:  # noqa: ANN001
    key = _pool_key(server="share-mcp")
    variable = "KIROCREW_MCP_TARGET_" + key.server_name.upper().replace("-", "_")
    monkeypatch.setenv(variable, "demo-bin --stdio")
    monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
    monkeypatch.setattr(gw, "spawn_backend", AsyncMock(side_effect=_Spawned()))

    def _resolve(_key: Any) -> Any:
        return ("demo-bin", ["--stdio"], {}, "/tmp/cov")

    pool = BackendPool(max_backends=2)
    with pytest.raises((gw._TargetUnknown, _Spawned)) as excinfo:
        await gw._acquire_backend(pool, key, _resolve, new_attach=new_attach)
    await pool.shutdown_all()
    return excinfo.value


def test_the_public_default_shares():
    assert DefaultMcpToolingProvider().mcp_share_now("any-mcp") == "share"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider", [None, object(), _Edition("share")], ids=["none", "no-hook", "share"]
)
async def test_a_share_or_no_hook_runs_the_server_in_the_gateway(monkeypatch, provider):
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", provider)
    assert isinstance(await _attach(monkeypatch), _Spawned)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", ["per_chat", "maybe", None, RuntimeError("probe failed")], ids=str
)
async def test_per_chat_or_a_bad_answer_falls_back_and_spawns_nothing(monkeypatch, answer):
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", _Edition(answer))
    exc = await _attach(monkeypatch)

    assert isinstance(exc, gw._TargetUnknown)
    frame = admission_protocol._classify_rejection(exc, exclusive=False).frame(str(exc))
    assert frame["fallback"] is True and frame["class"] == "compat"
    gw.spawn_backend.assert_not_called()


@pytest.mark.asyncio
async def test_a_burst_of_attaches_asks_once(monkeypatch):
    gate = threading.Event()
    edition = _Edition("share")
    real = edition.mcp_share_now

    def _slow(server: str) -> str:
        assert gate.wait(5)
        return real(server)

    edition.mcp_share_now = _slow  # type: ignore[method-assign]
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)
    asks = [asyncio.ensure_future(backend_wire._edition_shares_now("share-mcp")) for _ in range(5)]
    await asyncio.sleep(0)
    gate.set()

    assert await asyncio.gather(*asks) == [True] * 5
    assert edition.asked == ["share-mcp"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "keep"),
    [("share", backend_wire._SHARE_KEEP_SECS), ("per_chat", backend_wire._PER_CHAT_KEEP_SECS)],
)
async def test_an_answer_is_kept_then_asked_again(monkeypatch, first, keep):
    edition = _Edition(first, "share" if first == "per_chat" else "per_chat")
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)

    shares = first == "share"
    assert await backend_wire._edition_shares_now("share-mcp") is shares
    _answer, stamp = backend_wire._SHARE_ANSWERS["share-mcp"]
    backend_wire._SHARE_ANSWERS["share-mcp"] = (shares, stamp - keep + 1)
    assert await backend_wire._edition_shares_now("share-mcp") is shares
    assert len(edition.asked) == 1
    backend_wire._SHARE_ANSWERS["share-mcp"] = (shares, stamp - keep - 1)
    assert await backend_wire._edition_shares_now("share-mcp") is not shares
    assert len(edition.asked) == 2


@pytest.mark.asyncio
async def test_a_respawn_or_reconnect_of_a_running_chat_is_not_asked(monkeypatch):
    edition = _Edition("per_chat")
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)

    assert isinstance(await _attach(monkeypatch, new_attach=False), _Spawned)
    assert edition.asked == []


@pytest.mark.asyncio
async def test_a_hook_that_does_not_answer_runs_the_server_per_chat(monkeypatch):
    gate = threading.Event()
    edition = _Edition("share")
    edition.mcp_share_now = lambda server: gate.wait(5) and "share"  # type: ignore[method-assign]
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)
    monkeypatch.setattr(backend_wire, "_SHARE_ASK_SECS", 0.01)  # flake-ok: hook never answers
    try:
        assert await backend_wire._edition_shares_now("share-mcp") is False
        assert await backend_wire._edition_shares_now("share-mcp") is False
    finally:
        gate.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True])
async def test_only_a_first_attach_asks_the_edition(monkeypatch, peer_ok, reconnect):  # noqa: F811
    seen: list[Any] = []

    async def _acquire(*_args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("new_attach"))
        raise gw._TargetUnknown("refused")

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    writer = _FakeWriter()
    hangup = asyncio.Event()
    register = _register_frame(server_name="share-mcp", reconnect=reconnect)
    connection = asyncio.create_task(
        gw._handle_connection(
            _ScriptedReader(register, {"type": "ensure_backend"}, hangup),
            writer,
            BackendPool(max_backends=2),
            object(),
            Path("/tmp/share-hook.sock"),
            None,
        )
    )
    await _await_state(lambda: len(writer.writes) >= 2, "the refusal written")
    hangup.set()
    await _within_ceiling(connection, "the refused connection ending")
    assert seen == [not reconnect]

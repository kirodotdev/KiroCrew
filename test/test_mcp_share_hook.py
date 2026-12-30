"""The edition decides, when a chat first attaches, whether a server may run in the gateway.

``McpToolingProvider.mcp_share_now`` answers ``"share"`` or ``"per_chat"`` at once, from
what the edition holds; the core calls it inline. On ``"per_chat"`` the attach is refused
as a fall-back, so that chat runs its own copy in its own sandbox, unless a declaration
of the server holds ``secret://``.
"""

from __future__ import annotations

import asyncio
import json
import logging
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

from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.mcp_gateway import backend_wire
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import admission_protocol
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.mcp_gateway.resource_holder import RESOURCE_HOLDER_FIELD
from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.platform.interfaces import McpToolingProvider

pytestmark = pytest.mark.xdist_group("mcp_gateway")

#: Opts this module out of the conftest fixture that approves every gatewayd launch: the
#: attaches here stop at the edition's answer or at a stubbed spawn.
ENFORCE_LAUNCH_APPROVAL = True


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


async def _attach(monkeypatch, vault: Any = False, **kwargs: Any) -> BaseException:  # noqa: ANN001
    key = _pool_key(server="share-mcp")
    kwargs.setdefault("new_attach", True)
    monkeypatch.setattr(
        gw, "_declares_vault_reference", vault if callable(vault) else lambda _server: vault
    )
    variable = "KIROCREW_MCP_TARGET_" + key.server_name.upper().replace("-", "_")
    monkeypatch.setenv(variable, "demo-bin --stdio")
    monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
    monkeypatch.setattr(gw, "spawn_backend", AsyncMock(side_effect=_Spawned()))

    def _resolve(_key: Any) -> Any:
        return ("demo-bin", ["--stdio"], {}, "/tmp/cov")

    pool = BackendPool(max_backends=2)
    with pytest.raises((gw._TargetUnknown, _Spawned)) as excinfo:
        await gw._acquire_backend(pool, key, _resolve, **kwargs)
    await pool.shutdown_all()
    return excinfo.value


def test_the_public_default_and_an_inherited_hook_share():
    class _Inherits(McpToolingProvider):
        pass

    assert DefaultMcpToolingProvider().mcp_share_now("any-mcp") == "share"
    assert _Inherits().mcp_share_now("any-mcp") == "share"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider", [None, object(), _Edition("share")], ids=["none", "no-hook", "share"]
)
async def test_a_share_or_no_hook_runs_the_server_in_the_gateway(monkeypatch, provider):
    def _no_read(_server: str) -> bool:
        raise AssertionError("the declarations are read only on a per_chat answer")

    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", provider)
    assert isinstance(await _attach(monkeypatch, vault=_no_read), _Spawned)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", ["per_chat", "maybe", None, RuntimeError("probe failed")], ids=str
)
async def test_per_chat_or_a_bad_answer_falls_back_with_its_own_reason(monkeypatch, answer):
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", _Edition(answer))
    exc = await _attach(monkeypatch)

    assert isinstance(exc, gw._RunsPerChat)
    assert str(exc) == "the edition runs 'share-mcp' in each chat now"
    frame = admission_protocol._classify_rejection(exc, exclusive=False).frame(str(exc))
    assert frame["fallback"] is True and frame["class"] == "compat"
    gw.spawn_backend.assert_not_called()


@pytest.mark.asyncio
async def test_each_first_attach_asks_again(monkeypatch):
    edition = _Edition("per_chat", "share")
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)

    assert isinstance(await _attach(monkeypatch), gw._RunsPerChat)
    assert isinstance(await _attach(monkeypatch), _Spawned)
    assert edition.asked == ["share-mcp", "share-mcp"]


@pytest.mark.asyncio
async def test_a_respawn_or_reconnect_of_a_running_chat_is_not_asked(monkeypatch):
    edition = _Edition("per_chat")
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", edition)

    assert isinstance(await _attach(monkeypatch, new_attach=False), _Spawned)
    assert edition.asked == []


@pytest.mark.asyncio
async def test_a_prewarm_is_asked_and_starts_nothing_on_per_chat(monkeypatch):
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", _Edition("per_chat"))

    exc = await _attach(monkeypatch, new_attach=False, prewarm=True)
    assert isinstance(exc, gw._RunsPerChat)
    gw.spawn_backend.assert_not_called()


@pytest.mark.asyncio
async def test_a_server_with_a_vault_reference_stays_in_the_gateway(monkeypatch):
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", _Edition("per_chat"))
    assert isinstance(await _attach(monkeypatch, vault=True), _Spawned)


def test_a_vault_reference_is_read_from_the_declarations():
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    servers = {
        "vault-mcp": {"command": "demo-bin", "env": {"TOKEN": "secret://demo"}},
        "plain-mcp": {"command": "demo-bin", "env": {"LEVEL": "1"}},
    }
    (agents / "share-hook.json").write_text(
        json.dumps({"name": "share-hook", "mcpServers": servers})
    )

    assert backend_wire._declares_vault_reference("vault-mcp") is True
    assert backend_wire._declares_vault_reference("plain-mcp") is False

    (agents / "broken.json").write_text("{not json")
    assert backend_wire._declares_vault_reference("plain-mcp") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [{}, {"reconnect": True}, {RESOURCE_HOLDER_FIELD: True}],
    ids=["new", "reconnect", "holder"],
)
async def test_only_a_first_attach_asks_and_its_refusal_is_no_missing_target(
    monkeypatch, caplog, peer_ok, extra  # noqa: F811
):
    seen: list[Any] = []

    async def _acquire(*_args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("new_attach"))
        raise gw._RunsPerChat("the edition runs 'share-mcp' in each chat now")

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    writer = _FakeWriter()
    hangup = asyncio.Event()
    register = _register_frame(server_name="share-mcp", **extra)
    with caplog.at_level(logging.INFO, logger=gw.logger.name):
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

    assert seen == [not extra]
    refusal = writer.frames()[-1]
    assert refusal["fallback"] is True and "in each chat now" in refusal["reason"]
    assert ": no target " not in caplog.text

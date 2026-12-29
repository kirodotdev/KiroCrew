"""With the fabric on, the grant asks the edition where a user's server runs, not the attach.

``McpToolingProvider.mcp_share_now`` answers ``"share"`` or ``"per_chat"``. A stub the
daemon refuses runs the server in its chat; a front session has no such way out, so its
grant asks first and serves the server from the chat's own copy, or leaves it its stub.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from mcp_gatewayd_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clean_gateway_globals,
)
from test_http_per_chat_grant import _LAUNCH_WIRE, _frame, front  # noqa: F401 -- a fixture
from test_mcp_gateway_spawn_gate import peer_ok  # noqa: F401 -- the confirmed-peer fixture
from test_mcp_gateway_spawn_gate import (
    _await_state,
    _FakeWriter,
    _register_frame,
    _ScriptedReader,
    _within_ceiling,
)
from test_mcp_share_hook import _Edition

from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import backend_wire
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_front_probes, per_chat_copy
from kiro_crew.mcp_gateway.pool import BackendPool

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]

ME = os.getpid()


@pytest.fixture
def edition(front, monkeypatch: pytest.MonkeyPatch):  # noqa: F811 -- the fixture above
    """The edition runs every server per chat; no launch is on record as a hazard."""
    front.clear()
    asked = _Edition("per_chat")
    monkeypatch.setattr(backend_wire, "_edition_shares_now", _answer_of(asked))
    monkeypatch.setattr(http_front_probes, "_vault_declared", lambda names: set())
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda launch: True)
    monkeypatch.setattr(per_chat_copy, "keeps_its_stub", lambda name, argv: False)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: True)
    return asked


def _answer_of(edition: _Edition) -> Any:
    return lambda server: edition.mcp_share_now(server) == "share"


async def _granted(servers: dict[str, list[str]], **extra: Any) -> dict[str, Any]:
    frame = _frame(servers, **{"launch": dict(_LAUNCH_WIRE), **extra})
    return http_front.apply_grant(frame, ME, ME, await http_front.prepare_per_chat(frame, ME, ME))


@pytest.mark.asyncio
async def test_a_server_the_edition_runs_per_chat_gets_the_chats_own_copy(edition) -> None:
    """Not the shared backend, though it is up."""
    answer = await _granted({"fetch": ["--poolable"]})
    assert answer["served"] == ["fetch"] and answer["per_chat"] == ["fetch"]
    assert edition.asked == ["fetch"]


@pytest.mark.asyncio
async def test_with_no_launch_to_copy_that_server_keeps_its_stub(edition) -> None:
    """The daemon then refuses the stub's attach, and the stub runs the server in its chat."""
    answer = await _granted({"fetch": ["--poolable"]}, launch=None)
    assert answer["served"] == [] and answer.get("per_chat", []) == []


@pytest.mark.asyncio
async def test_a_shared_answer_or_a_vault_reference_keeps_the_server_shared(
    edition, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_front_probes, "_vault_declared", set)
    answer = await _granted({"fetch": ["--poolable"]})
    assert answer["served"] == ["fetch"] and answer["per_chat"] == []
    http_front._GRANTS.clear()
    monkeypatch.setattr(http_front_probes, "_vault_declared", lambda names: set())
    edition.answers = ["share"]
    answer = await _granted({"fetch": ["--poolable"]})
    assert answer["served"] == ["fetch"] and answer["per_chat"] == []


@pytest.mark.asyncio
async def test_one_grant_reads_the_declarations_once(
    edition, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However many of its servers the edition runs per chat."""
    asked: list[list[str]] = []

    def vault_declared(names: list[str]) -> set[str]:
        asked.append(names)
        return {"time"}

    monkeypatch.setattr(http_front_probes, "_vault_declared", vault_declared)
    answer = await _granted({name: ["--poolable"] for name in ("fetch", "time", "git")})
    assert asked == [["fetch", "time", "git"]]
    assert sorted(answer["per_chat"]) == ["fetch", "git"]


def test_a_vault_reference_is_read_as_at_the_attach() -> None:
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    env = {"vault-mcp": {"TOKEN": "secret://demo"}, "plain-mcp": {"LEVEL": "1"}}
    servers = {name: {"command": "demo-bin", "env": of} for name, of in env.items()}
    (agents / "share-now.json").write_text(json.dumps({"name": "share-now", "mcpServers": servers}))

    def as_at_the_attach() -> set[str]:
        return {name for name in env if backend_wire._declares_vault_reference(name)}

    assert http_front_probes._vault_declared(list(env)) == {"vault-mcp"} == as_at_the_attach()
    (agents / "broken.json").write_text("{not json")
    assert http_front_probes._vault_declared(list(env)) == set(env) == as_at_the_attach()


@pytest.mark.asyncio
async def test_a_regrant_and_kiro_crews_own_servers_are_not_asked(edition) -> None:
    """A running chat keeps where its server runs, and Kiro Crew's own are always shared."""
    answer = await _granted({"fetch": ["--poolable"]}, regrant=True)
    assert answer["served"] == ["fetch"] and answer["per_chat"] == []
    http_front._GRANTS.clear()
    answer = await _granted({MANAGED_STUB_LEADER: ["--poolable"]})
    assert answer["served"] == [MANAGED_STUB_LEADER] and answer["per_chat"] == []
    assert edition.asked == []


@pytest.mark.asyncio
async def test_a_warm_session_is_not_told_that_server_is_ready(edition) -> None:
    frame = _frame({"fetch": ["--poolable"]}, ready=True)
    prepared = await http_front.prepare_per_chat(frame, ME, ME)
    assert http_front._ready(prepared["own"], prepared["registers"])["ready"] == []
    edition.answers = ["share"]
    prepared = await http_front.prepare_per_chat(frame, ME, ME)
    assert http_front._ready(prepared["own"], prepared["registers"])["ready"] == ["fetch"]


@pytest.mark.asyncio
@pytest.mark.parametrize("of_front", [True, False], ids=["front session", "stub"])
async def test_only_a_stubs_first_attach_asks(
    monkeypatch: pytest.MonkeyPatch, peer_ok, of_front: bool  # noqa: F811
) -> None:
    seen: list[Any] = []

    async def _acquire(*_args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("new_attach"))
        raise gw._RunsPerChat("stop here")

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    caller = CallerContext(session_key="dashboard:chat-1", from_gateway=True)
    identity = http_front.VirtualIdentity(caller, ME, "t" * 64)
    writer, hangup = _FakeWriter(), asyncio.Event()
    connection = asyncio.create_task(
        gw._handle_connection(
            _ScriptedReader(
                _register_frame(server_name="share-mcp"), {"type": "ensure_backend"}, hangup
            ),
            writer,
            BackendPool(max_backends=2),
            object(),
            Path("/tmp/share-now.sock"),
            None,
            **({"virtual": identity} if of_front else {}),
        )
    )
    await _await_state(lambda: len(writer.writes) >= 2, "the refusal written")
    hangup.set()
    await _within_ceiling(connection, "the refused connection ending")
    assert seen == [not of_front]

"""gatewayd refuses a caller served from inside a confined runtime.

A runtime fenced tighter than any backend gatewayd starts (a stricter sandbox
tier, or an enforced harness under the credential mask) says so in the claim
its owning gateway pushes. These tests drive the real ``_handle_connection``
over a real unix socket and check that:

* a Register from under that runtime, with its own token, no token, or a token
  another claim named, is rejected with a fallback class and never reaches a
  backend,
* the flag is taken only from the daemon's owner, and a later claim without it
  does not clear it,
* a stub that registered before the confining claim is dropped on its next frame,
* a recycled runtime pid is not taken for the confined runtime,
* the gateway sets the flag from the runtime's own tier, and
* a stub outside every confined runtime is served exactly as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import sandbox
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import control_proof
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import launch_approval, runtime_confinement
from kiro_crew.mcp_gateway.daemon import control, session_describe
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="the daemon under test listens on a Unix socket (gatewayd is unix-only)",
    ),
]

#: The approval gate is stubbed by ``_clean_globals`` below, on purpose and visibly.
ENFORCE_LAUNCH_APPROVAL = True

TOKEN = "c" * 64
OTHER_TOKEN = "d" * 64
RUNTIME_PID, OTHER_RUNTIME_PID, CONFINED_PID = unallocatable_pids(3)


def _tables() -> tuple[Any, ...]:
    return (
        gw._CONN_INDEX,
        gw._STUB_PROBES,
        gw._TOKEN_BINDINGS,
        gw._AGENT_BINDINGS,
        gw._CONFINED_RUNTIMES,
        gw._CONFINED_TOKENS,
    )


@pytest.fixture(autouse=True)
def _clean_globals(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for table in _tables():
        table.clear()
    session_describe._LIVE_CONNS.clear()
    # The test process is the gateway that owns the daemon.
    _floor_monkeypatch.setattr(gw, "_OWNER_PID", os.getpid())
    # The kernel-attested host chain of every registering peer: under RUNTIME_PID.
    _floor_monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: ("", [RUNTIME_PID]))
    _floor_monkeypatch.setattr(launch_approval, "launch_approved", lambda *_a, **_k: True)
    yield
    for table in _tables():
        table.clear()
    session_describe._LIVE_CONNS.clear()


def _register(token: str = TOKEN) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "register",
        "stub_uuid": str(uuid.uuid4()),
        "server_name": "memory",
        "command_args_hash": "c" * 16,
        "effective_env_hash": "e" * 16,
        "work_dir": "/tmp",
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": True,
        "ancestor_pids": [RUNTIME_PID],
    }
    if token:
        frame["stub_session_token"] = token
    return frame


def _claim(pid: int = RUNTIME_PID, token: str = TOKEN, confined: bool = True) -> dict[str, Any]:
    frame = claim_mod.build_claim_frame(pid, "dashboard:strict", None, token)
    frame["pid_start_id"] = None
    if confined:
        frame["confined"] = True
    # Signed again over the edited fields, as a local CLI's own frame would be.
    frame.pop(control_proof.PROOF_FIELD, None)
    return control_proof.sign(frame)


def _not_the_owner(monkeypatch) -> None:
    """From here on, connections come from a process other than the daemon's owner."""
    monkeypatch.setattr(gw, "_OWNER_PID", os.getpid() + 100000)
    monkeypatch.setattr(control.platform_compat, "is_exec_supervisor_of", lambda *_a: False)


class _Daemon:
    def __init__(self, sock: Path, acquired: list[dict[str, Any]]) -> None:
        self.sock = sock
        self.acquired = acquired
        self.backend: Any = None
        self._writers: list[asyncio.StreamWriter] = []

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.open_unix_connection(str(self.sock))
        self._writers.append(writer)
        return reader, writer

    async def close_clients(self) -> None:
        for writer in self._writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def send(self, frame: dict[str, Any]) -> tuple[Any, Any, dict[str, Any]]:
        reader, writer = await self._open()
        writer.write((json.dumps(frame) + "\n").encode())
        await writer.drain()
        reply = json.loads(await finished(reader.readline(), "the daemon's reply"))
        return reader, writer, reply


@pytest_asyncio.fixture
async def daemon(monkeypatch) -> AsyncIterator[_Daemon]:
    acquired: list[dict[str, Any]] = []
    backend = MagicMock()
    backend.attach_stub = AsyncMock(side_effect=lambda *_a, **_k: asyncio.Queue())
    backend.detach_stub = AsyncMock(return_value=0)
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    backend.recycle_if_idle = AsyncMock()
    backend.forward_from_stub = AsyncMock()
    backend.quarantined = False
    backend._pending_requests = {}

    async def _acquire(pool, pool_key, resolver, **kw):
        acquired.append({"pool_key": pool_key, **kw})
        return backend, True

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    pool = MagicMock()
    pool.get = AsyncMock(return_value=None)
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.unreserve = MagicMock()

    def _resolver(pk: PoolKey):
        return "true", [], {}, pk.work_dir

    handlers: set[asyncio.Task[Any]] = set()

    async def _serve(reader, writer):
        task = asyncio.current_task()
        if task is not None:
            handlers.add(task)
        try:
            await gw._handle_connection(reader, writer, pool, _resolver, sock)
        finally:
            if task is not None:
                handlers.discard(task)
            # As ``run_gatewayd``'s own handler does once a connection is over.
            writer.close()

    with tempfile.TemporaryDirectory(
        prefix=SHORT_TMP_PREFIX + "confine-", dir=short_tmp_base()
    ) as sock_dir:
        sock = Path(sock_dir) / "gw.sock"
        server = await asyncio.start_unix_server(_serve, path=str(sock))
        daemon_obj = _Daemon(sock, acquired)
        daemon_obj.backend = backend
        try:
            yield daemon_obj
        finally:
            await daemon_obj.close_clients()
            server.close()
            if handlers:
                await asyncio.gather(*handlers, return_exceptions=True)


def _assert_refused(reply: dict[str, Any], daemon: _Daemon) -> None:
    assert reply["type"] == "rejected", reply
    assert reply["class"] == "isolation" and reply["fallback"] is True, reply
    assert daemon.acquired == []
    assert RUNTIME_PID not in gw._CONN_INDEX


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [TOKEN, "", OTHER_TOKEN], ids=["own", "none", "other"])
async def test_a_register_from_a_confined_runtime_is_refused(daemon, monkeypatch, token) -> None:
    assert (await daemon.send(_claim()))[2]["type"] == "claim-noop"
    if token == OTHER_TOKEN:
        # Another session's token, which a claim named for a runtime this peer
        # is NOT under: the runtime the peer is under still decides.
        other = _claim(OTHER_RUNTIME_PID, OTHER_TOKEN, confined=False)
        assert (await daemon.send(other))[2]["type"] == "claim-noop"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register(token))

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
async def test_a_confined_token_is_refused_from_any_runtime(daemon, monkeypatch) -> None:
    assert (await daemon.send(_claim(OTHER_RUNTIME_PID)))[2]["type"] == "claim-noop"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register(TOKEN))

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
async def test_the_flag_from_a_sender_that_is_not_the_owner_is_ignored(daemon, monkeypatch) -> None:
    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    _not_the_owner(monkeypatch)
    assert (await daemon.send(_claim()))[2]["type"] == "claim-noop"
    assert not gw._CONFINED_RUNTIMES and not gw._CONFINED_TOKENS

    _r, _w, reply = await daemon.send(_register())

    assert reply["type"] == "registered", reply


@pytest.mark.asyncio
async def test_a_later_claim_without_the_flag_does_not_clear_it(daemon, monkeypatch) -> None:
    assert (await daemon.send(_claim()))[2]["type"] == "claim-noop"
    assert (await daemon.send(_claim(confined=False)))[2]["type"] == "claim-noop"
    _not_the_owner(monkeypatch)
    assert (await daemon.send(_claim(confined=False)))[2]["type"] == "claim-noop"

    _r, _w, reply = await daemon.send(_register())

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
async def test_a_stub_registered_before_the_confining_claim_is_dropped(daemon, monkeypatch) -> None:
    reader, writer, reply = await daemon.send(_register())
    assert reply["type"] == "registered", reply

    assert (await daemon.send(_claim()))[2]["type"] == "claimed"
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    writer.write((json.dumps(request) + "\n").encode())
    await writer.drain()

    await _closed(reader)
    assert daemon.acquired == []


@pytest.mark.asyncio
async def test_a_recycled_runtime_pid_is_not_the_confined_runtime(daemon, monkeypatch) -> None:
    claim = _claim(token=OTHER_TOKEN)
    claim["pid_start_id"] = "start-of-the-confined-runtime"
    assert (await daemon.send(claim))[2]["type"] == "claim-noop"
    # The new process's own session, bound by the owner.
    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    monkeypatch.setattr(gw, "_get_process_start_id", lambda _pid: "start-of-a-new-process")
    _not_the_owner(monkeypatch)

    # Only the runtime pid could tie this peer to the confined claim.
    _r, _w, reply = await daemon.send(_register(TOKEN))

    assert reply["type"] == "registered", reply


@pytest.mark.parametrize(
    ("acp_backend", "mode", "confined"),
    [
        ("kas", "strict", True),
        ("kas", "cc", True),
        ("kas", "standard", False),
        # An enforced harness whose credential mask applies at its tier.
        ("codex", "standard", True),
        ("", "", False),
    ],
)
def test_the_claim_frame_carries_the_runtime_tier(monkeypatch, acp_backend, mode, confined) -> None:
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr("kiro_crew.sandbox_spawn.credential_mask_applies", lambda _mode: True)

    frame = claim_mod.build_claim_frame(
        RUNTIME_PID, "dashboard:x", None, TOKEN, acp_backend=acp_backend, sandbox_mode=mode
    )

    assert frame.get("confined", False) is confined


def test_an_unreadable_tier_is_confined(monkeypatch) -> None:
    def _boom(_mode: str) -> str:
        raise RuntimeError("governance profile unreadable")

    monkeypatch.setattr(sandbox, "effective_sandbox_mode", _boom)

    assert runtime_confinement.runtime_confined("kas", "standard") is True


def test_over_the_cap_only_gone_runtimes_are_forgotten(monkeypatch) -> None:
    from kiro_crew.mcp_gateway.daemon import identity

    live_pid, gone_pid, new_pid = 101, 102, 103
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 2)
    monkeypatch.setattr(identity.platform_compat, "pid_exists", lambda pid: pid != gone_pid)
    identity._confine("live", live_pid, None)
    identity._confine("gone", gone_pid, None)

    identity._confine("new", new_pid, None)

    assert list(identity._CONFINED_RUNTIMES) == [live_pid, new_pid]
    assert list(identity._CONFINED_TOKENS) == ["live", "new"]
    # A live runtime is kept even past the cap.
    identity._confine("newer", 104, None)
    assert len(identity._CONFINED_RUNTIMES) == 3


def _binding(confined: bool, agents: frozenset[str] = frozenset({"probe"})) -> dict[str, Any]:
    return claim_mod.build_agent_binding_frame(RUNTIME_PID, TOKEN, agents, None, confined=confined)


@pytest.mark.asyncio
async def test_an_owner_binding_confines_before_any_stub_registers(daemon, monkeypatch) -> None:
    """The binding is awaited before ``session/new``, which a claim is not on every path."""
    assert (await daemon.send(_binding(True, frozenset())))[2]["type"] == "agent-bound"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register(""))

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
async def test_an_unconfined_binding_confines_nothing(daemon, monkeypatch) -> None:
    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register())

    assert reply["type"] == "registered", reply


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "sent"), [("strict", True), ("standard", False)])
async def test_a_confined_runtime_is_named_even_with_no_stub_agents(
    monkeypatch, mode, sent
) -> None:
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    frames: list[bool] = []

    async def _inner(socket_path, pid, token, agents, pid_start_id, confined=False):
        frames.append(confined)
        return True

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _inner)

    ok = await claim_mod.send_agent_binding(
        "/s", RUNTIME_PID, TOKEN, frozenset(), acp_backend="kas", sandbox_mode=mode
    )

    assert ok is sent
    assert frames == ([True] if sent else [])
    if sent:
        # A replay, which carries no tier, still names the runtime confined.
        assert await claim_mod.replay_agent_bindings("/s") == 1
        assert frames == [True, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("first_frame", ["ensure_backend", "tools/list"])
async def test_a_flag_landing_during_acquisition_stops_the_connection(
    daemon, monkeypatch, first_frame
) -> None:
    """The owner's confining binding arrives while the backend is being acquired."""
    from kiro_crew.mcp_gateway.daemon import identity

    backend = MagicMock()
    backend.attach_stub = AsyncMock(side_effect=lambda *_a, **_k: asyncio.Queue())
    backend.detach_stub = AsyncMock(return_value=0)
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    backend.recycle_if_idle = AsyncMock()
    backend.forward_from_stub = AsyncMock()
    backend.quarantined = False
    backend._pending_requests = {}

    async def _acquire(pool, pool_key, resolver, **kw):
        identity._confine("", RUNTIME_PID, None)
        return backend, True

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    reader, writer, reply = await daemon.send(_register(""))
    assert reply["type"] == "registered", reply

    if first_frame == "ensure_backend":
        frame: dict[str, Any] = {"type": "ensure_backend"}
    else:
        frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    writer.write((json.dumps(frame) + "\n").encode())
    await writer.drain()

    assert await finished(reader.readline(), "the daemon closing the connection") == b""
    backend.forward_from_stub.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_reparented_child_with_its_sessions_token_is_refused(daemon, monkeypatch) -> None:
    """A helper double-forked out of its runtime's tree, presenting the session's token.

    Its attested chain does not pass through the confined runtime, but the
    owner's confined binding named that token, which is enough. A tokenless one
    is not refused: nothing the daemon holds ties it to the runtime.
    """
    assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
    _not_the_owner(monkeypatch)
    monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: ("", [OTHER_RUNTIME_PID]))

    _r, _w, reply = await daemon.send(_register(TOKEN))

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
@pytest.mark.parametrize("ordering", ["after-binding", "after-restart-replayed"])
async def test_a_confined_runtimes_stub_is_refused_once_its_binding_is_recorded(
    daemon, monkeypatch, ordering
) -> None:
    """After the owner's confined binding, or its replay after a daemon restart.

    Before the binding lands nothing refuses the Register; its next frame after
    the binding does
    (``test_a_stub_served_before_its_runtimes_binding_is_dropped_once_it_lands``).
    """
    assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
    if ordering == "after-restart-replayed":
        # A restarted daemon holds nothing in memory.
        for table in (gw._AGENT_BINDINGS, gw._CONFINED_RUNTIMES, gw._CONFINED_TOKENS):
            table.clear()
        # The owner's replay (``claim.replay_agent_bindings``) carries the flag.
        assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register(TOKEN))

    _assert_refused(reply, daemon)


@pytest.mark.asyncio
@pytest.mark.parametrize("ordering", ["before-binding", "after-restart-before-replay"])
async def test_a_stub_served_before_its_runtimes_binding_is_dropped_once_it_lands(
    daemon, monkeypatch, ordering
) -> None:
    """Pins the residual and its bound: until the confined binding lands nothing
    refuses the Register, and the stub's next frame after it reaches no backend."""
    if ordering == "after-restart-before-replay":
        assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
        for table in (gw._AGENT_BINDINGS, gw._CONFINED_RUNTIMES, gw._CONFINED_TOKENS):
            table.clear()  # the daemon restarted
    with monkeypatch.context() as stub_side:
        _not_the_owner(stub_side)
        reader, writer = await _served_and_ready(daemon, TOKEN)

    assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"

    await _assert_next_frame_drops(daemon, reader, writer)


@pytest.mark.asyncio
async def test_a_served_connection_whose_runtime_becomes_confined_is_dropped(
    daemon, monkeypatch
) -> None:
    """Bound unconfined and served, then confined (a raised floor): dropped on its next frame."""
    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    with monkeypatch.context() as stub_side:
        _not_the_owner(stub_side)
        reader, writer, reply = await daemon.send(_register(TOKEN))
    assert reply["type"] == "registered", reply
    writer.write(b'{"type":"ensure_backend"}\n')
    await writer.drain()
    assert json.loads(await finished(reader.readline(), "ready"))["type"] == "ready"

    assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
    writer.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    await writer.drain()

    await _closed(reader)
    daemon.backend.forward_from_stub.assert_not_awaited()


def test_a_floor_lowered_after_the_spawn_keeps_the_runtime_confined(monkeypatch, tmp_path) -> None:
    """The launch records the tier it wrapped at, and confinement is judged on it.

    The floor is ``strict`` when the wrap reads it and drops to nothing before the
    session's first binding. The process still runs strict, so it stays confined.
    """
    import dataclasses

    from test_acp_launch_goldens import (
        _FakeHost,
        _launch_env,
        _launch_tools,
        _Recording,
        _request,
        _run_launch,
        _Scratch,
    )

    floor = {"now": "strict"}
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: floor["now"])
    _launch_env(monkeypatch)
    host = _FakeHost(tmp_path)
    tools = _launch_tools(_Recording(), scratch=_Scratch(tmp_path / "scratch"))
    wrap = tools.wrap_argv_async

    async def _wrap_then_lower_the_floor(argv, **kwargs):
        try:
            return await wrap(argv, **kwargs)
        finally:
            floor["now"] = None

    from kiro_crew.acp.launch import _effective_tier

    tools = dataclasses.replace(
        tools, wrap_argv_async=_wrap_then_lower_the_floor, effective_sandbox_tier=_effective_tier
    )
    _run_launch(host, _request(sandbox_mode="auto"), tools)

    assert host._spawn_sandbox_tier == "strict"
    # The read after the wrap is guarded, so a cancellation there cannot orphan
    # the sandbox file the wrap allocated.
    assert "_effective_tier" in host.guarded
    host._sandbox_mode = "auto"
    assert runtime_confinement.confinement_mode(host) == "strict"
    assert runtime_confinement.runtime_confined("kas", runtime_confinement.confinement_mode(host))
    # Judged on the configured mode alone, the lowered floor would have lost it.
    assert not runtime_confinement.runtime_confined("kas", "auto")


@pytest.mark.asyncio
async def test_a_respawn_into_an_unconfined_process_is_judged_on_the_new_process(
    monkeypatch,
) -> None:
    """The token survives a respawn; its confinement belongs to the old process."""
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    frames: list[tuple[int, bool]] = []

    async def _inner(socket_path, pid, token, agents, pid_start_id, confined=False):
        frames.append((pid, confined))
        return True

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _inner)
    agents = frozenset({"probe"})
    await claim_mod.send_agent_binding("/s", RUNTIME_PID, TOKEN, agents, sandbox_mode="strict")
    # The same process again, judged on a looser tier, stays confined.
    await claim_mod.send_agent_binding("/s", RUNTIME_PID, TOKEN, agents, sandbox_mode="standard")
    # A replacement process wrapped standard.
    await claim_mod.send_agent_binding(
        "/s", OTHER_RUNTIME_PID, TOKEN, agents, sandbox_mode="standard"
    )

    assert frames == [(RUNTIME_PID, True), (RUNTIME_PID, True), (OTHER_RUNTIME_PID, False)]


@pytest.mark.asyncio
async def test_a_recycled_pid_is_judged_as_the_new_process(monkeypatch, daemon) -> None:
    """Same pid number, different start token: a new process on both sides."""
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    frames: list[bool] = []

    async def _inner(socket_path, pid, token, agents, pid_start_id, confined=False):
        frames.append(confined)
        return True

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _inner)
    agents = frozenset({"probe"})
    await claim_mod.send_agent_binding(
        "/s", RUNTIME_PID, TOKEN, agents, pid_start_id="gen-1", sandbox_mode="strict"
    )
    await claim_mod.send_agent_binding(
        "/s", RUNTIME_PID, TOKEN, agents, pid_start_id="gen-1", sandbox_mode="standard"
    )
    await claim_mod.send_agent_binding(
        "/s", RUNTIME_PID, TOKEN, agents, pid_start_id="gen-2", sandbox_mode="standard"
    )
    assert frames == [True, True, False]

    def _bind(start: str, confined: bool) -> dict[str, Any]:
        frame = claim_mod.build_agent_binding_frame(
            RUNTIME_PID, TOKEN, agents, start, confined=confined
        )
        return frame

    assert (await daemon.send(_bind("gen-1", True)))[2]["type"] == "agent-bound"
    assert (await daemon.send(_bind("gen-1", False)))[2]["type"] == "agent-bound"
    assert TOKEN in gw._CONFINED_TOKENS
    assert (await daemon.send(_bind("gen-2", False)))[2]["type"] == "agent-bound"
    assert TOKEN not in gw._CONFINED_TOKENS


@pytest.mark.asyncio
async def test_the_daemon_releases_a_token_only_for_a_new_runtime(daemon, monkeypatch) -> None:
    def _bind(pid: int, confined: bool) -> dict[str, Any]:
        return claim_mod.build_agent_binding_frame(
            pid, TOKEN, frozenset({"probe"}), None, confined=confined
        )

    assert (await daemon.send(_bind(RUNTIME_PID, True)))[2]["type"] == "agent-bound"
    # The same runtime, unconfined by a later frame: still confined.
    assert (await daemon.send(_bind(RUNTIME_PID, False)))[2]["type"] == "agent-bound"
    assert TOKEN in gw._CONFINED_TOKENS
    # The session's replacement process, unconfined: the token is released.
    assert (await daemon.send(_bind(OTHER_RUNTIME_PID, False)))[2]["type"] == "agent-bound"
    assert TOKEN not in gw._CONFINED_TOKENS
    assert RUNTIME_PID in gw._CONFINED_RUNTIMES
    _not_the_owner(monkeypatch)
    monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: ("", [OTHER_RUNTIME_PID]))

    _r, _w, reply = await daemon.send(_register(TOKEN))

    assert reply["type"] == "registered", reply


def _record_a_confined_runtime(monkeypatch) -> None:
    """Some other chat on this daemon runs confined (its owner binding said so)."""
    from kiro_crew.mcp_gateway.daemon import identity

    identity._confine("c" * 8, CONFINED_PID, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["", TOKEN], ids=["tokenless", "unbound-token"])
async def test_with_no_confined_runtime_an_unbound_stub_is_served_as_before(
    daemon, monkeypatch, token
) -> None:
    """No confined runtime on this daemon: an unbound stub is served, as on main."""
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(_register(token))

    assert reply["type"] == "registered", reply


async def _served_and_ready(daemon, token: str) -> tuple[Any, Any]:
    reader, writer, reply = await daemon.send(_register(token))
    assert reply["type"] == "registered", reply
    writer.write(b'{"type":"ensure_backend"}\n')
    await writer.drain()
    assert json.loads(await finished(reader.readline(), "ready"))["type"] == "ready"
    return reader, writer


async def _a_call_is_forwarded(daemon, writer) -> None:
    """A ``tools/call`` reaches the shared backend, and its write-time check admits it."""
    writer.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"x"}}\n')
    await writer.drain()
    await async_wait_until(lambda: daemon.backend.forward_from_stub.await_count == 1)
    assert daemon.backend.forward_from_stub.await_args.kwargs["admitted"]() is True


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["tokenless", "claim-only", "non-owner-session", "after-restart"])
async def test_with_a_confined_runtime_an_unconfined_stub_is_served_as_before(
    daemon, monkeypatch, case
) -> None:
    """Another chat on this daemon runs confined; a stub outside it is served shared.

    None of these is placed by an owner binding: a tokenless stub (a hand-written
    config), a session that sent a claim but no binding, a non-owner's session
    (``kirocrew chat`` run locally, ``kirocrew run``), and a stub that starts after
    a daemon restart before the owner's replay. Each is served as on main.
    """
    token = "" if case == "tokenless" else TOKEN
    _record_a_confined_runtime(monkeypatch)
    if case == "claim-only":
        assert (await daemon.send(_claim(confined=False)))[2]["type"] == "claim-noop"
    if case == "after-restart":
        assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
        gw._AGENT_BINDINGS.clear()  # the restarted daemon holds no binding yet
    _not_the_owner(monkeypatch)
    if case == "non-owner-session":
        rejected = (await daemon.send(_binding(confined=False)))[2]
        assert rejected["type"] == "agent-binding-rejected", rejected

    _reader, writer = await _served_and_ready(daemon, token)

    assert daemon.acquired, "served a shared backend"
    await _a_call_is_forwarded(daemon, writer)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "backend", "outcome"),
    [(True, True, "served"), (False, True, "refused"), (True, False, "dropped")],
    ids=["attested", "target-not-attested", "backend-not-attested"],
)
async def test_a_confined_runtimes_control_plane_is_served_only_when_attested(
    daemon, monkeypatch, target, backend, outcome
) -> None:
    """Kiro Crew's own control plane stays on the gateway for a confined chat, as its
    stub keeps it (``stub._attested_control_plane``). The reserved name is not enough:
    the target the daemon resolves must pass the control-plane check before anything
    is started, or the Register is refused, and a backend that does not attest is
    dropped before ``ready``."""
    from kiro_crew.mcp_gateway.daemon.control_plane import CONTROL_PLANE_BACKENDS

    checked: list[str] = []

    def _check(server_name, command, args, **_kw):
        checked.append(server_name)
        return target

    monkeypatch.setattr(gw, "_spawns_own_control_plane", _check)
    assert (await daemon.send(_binding(True)))[2]["type"] == "agent-bound"
    daemon.backend.control_plane = backend
    register = _register(TOKEN)
    register["server_name"] = "kirocrew-core"
    assert register["server_name"] in CONTROL_PLANE_BACKENDS
    _not_the_owner(monkeypatch)

    reader, writer, reply = await daemon.send(register)

    assert checked == ["kirocrew-core"]
    if outcome == "refused":
        _assert_refused(reply, daemon)
        return
    assert reply["type"] == "registered", reply
    writer.write(b'{"type":"ensure_backend"}\n')
    await writer.drain()
    if outcome == "dropped":
        await _closed(reader)
        daemon.backend.forward_from_stub.assert_not_awaited()
        return
    assert json.loads(await finished(reader.readline(), "ready"))["type"] == "ready"
    await _a_call_is_forwarded(daemon, writer)


@pytest.mark.asyncio
async def test_a_reserved_name_is_not_checked_for_an_unconfined_caller(daemon, monkeypatch) -> None:
    """The control-plane check runs only for a confined caller: every other Register
    is served as on main, with no target resolved for it."""

    def _check(*_a, **_kw):
        raise AssertionError("an unconfined caller's target was checked")

    monkeypatch.setattr(gw, "_spawns_own_control_plane", _check)
    register = _register(TOKEN)
    register["server_name"] = "kirocrew-core"
    _not_the_owner(monkeypatch)

    _r, _w, reply = await daemon.send(register)

    assert reply["type"] == "registered", reply


@pytest.mark.asyncio
async def test_a_stub_served_before_the_first_confined_chat_keeps_its_backend(
    daemon, monkeypatch
) -> None:
    """A tokenless stub already served when a confined chat starts on the daemon goes on."""
    with monkeypatch.context() as stub_side:
        _not_the_owner(stub_side)
        _reader, writer = await _served_and_ready(daemon, "")

    _record_a_confined_runtime(monkeypatch)

    await _a_call_is_forwarded(daemon, writer)


async def _closed(reader) -> None:
    """The daemon closes the connection without answering."""
    assert await finished(reader.readline(), "the daemon closing the connection") == b""


async def _assert_next_frame_drops(daemon, reader, writer) -> None:
    writer.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    await writer.drain()
    await _closed(reader)
    daemon.backend.forward_from_stub.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_flag_landing_during_a_respawn_stops_the_replayed_request(
    daemon, monkeypatch
) -> None:
    """A call the dead backend never got is not sent to the replacement once confined."""
    from kiro_crew.mcp_gateway.backend_wire import BackendGone
    from kiro_crew.mcp_gateway.daemon import identity

    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    with monkeypatch.context() as stub_side:
        _not_the_owner(stub_side)
        reader, writer, reply = await daemon.send(_register(TOKEN))
    assert reply["type"] == "registered", reply
    writer.write(b'{"type":"ensure_backend"}\n')
    await writer.drain()
    assert json.loads(await finished(reader.readline(), "ready"))["type"] == "ready"

    daemon.backend.is_alive = False  # the request is known never to have reached it
    daemon.backend.forward_from_stub = AsyncMock(side_effect=BackendGone("died"))
    replacement = MagicMock()
    replacement.forward_from_stub = AsyncMock()
    replacement_writer = asyncio.ensure_future(asyncio.Event().wait())

    async def _respawn(*_a, **_k):
        identity._confine(TOKEN, RUNTIME_PID, None)  # lands while the respawn runs
        return replacement, asyncio.Queue(), replacement_writer

    monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)
    writer.write(b'{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"x"}}\n')
    await writer.drain()

    try:
        assert await finished(reader.readline(), "the daemon closing the connection") == b""
        replacement.forward_from_stub.assert_not_awaited()
    finally:
        replacement_writer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await replacement_writer


@pytest.mark.asyncio
async def test_a_tool_call_waiting_for_the_write_lock_is_not_written_once_confined() -> None:
    """The backend asks admission under its stdin write lock, for a tools/call only."""
    from mcp_gateway_backend_coverage_helpers import _make_backend

    from kiro_crew.mcp_gateway.backend_wire import ForwardWithdrawn

    backend = _make_backend()
    await backend.attach_stub("s-1", agent="")
    lock = backend.stdin._mc_write_lock
    asked_under_lock: list[bool] = []

    def _admitted() -> bool:
        asked_under_lock.append(lock.locked())
        return False  # the owner's replay landed while the call waited

    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x"}}
    with pytest.raises(ForwardWithdrawn):
        await backend.forward_from_stub("s-1", call, admitted=_admitted)

    assert asked_under_lock == [True]
    backend.stdin.write.assert_not_called()
    assert backend._pending_requests == {}

    # Any other method ignores the check: the lease and handshake paths are untouched.
    listing = {"jsonrpc": "2.0", "id": 8, "method": "tools/list"}
    await backend.forward_from_stub("s-1", listing, admitted=_admitted)
    backend.stdin.write.assert_called_once()
    assert asked_under_lock == [True]


@pytest.mark.asyncio
async def test_the_connection_hands_its_admission_to_the_backend_write(daemon, monkeypatch) -> None:
    """A confinement recorded while the forward waits for the lock withdraws it.

    Nothing is written, the connection closes, and the ordinary teardown cancels
    and detaches this stub's other calls.
    """
    from kiro_crew.mcp_gateway.backend_wire import ForwardWithdrawn
    from kiro_crew.mcp_gateway.daemon import identity

    assert (await daemon.send(_binding(confined=False)))[2]["type"] == "agent-bound"
    register = _register(TOKEN)
    with monkeypatch.context() as stub_side:
        _not_the_owner(stub_side)
        reader, writer, reply = await daemon.send(register)
        assert reply["type"] == "registered", reply
        writer.write(b'{"type":"ensure_backend"}\n')
        await writer.drain()
        assert json.loads(await finished(reader.readline(), "ready"))["type"] == "ready"
    written: list[dict[str, Any]] = []

    async def _forward(stub_uuid, msg, *, admitted=None, **_kw):
        identity._confine(TOKEN, RUNTIME_PID, None)  # the binding lands during the lock wait
        if admitted is not None and not admitted():
            raise ForwardWithdrawn("withdrawn")
        written.append(msg)

    daemon.backend.forward_from_stub = AsyncMock(side_effect=_forward)
    writer.write(b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"x"}}\n')
    await writer.drain()

    await _closed(reader)
    assert written == []
    daemon.backend.cancel_in_flight_for_stub.assert_awaited_with(register["stub_uuid"])
    daemon.backend.detach_stub.assert_awaited_with(register["stub_uuid"])


@pytest.mark.asyncio
async def test_the_residual_writes_a_resource_read_and_a_retry_without_admission() -> None:
    """Pinned residual: only a ``tools/call`` asks admission under the write
    lock. A ``resources/read`` from a connection served before its runtime's
    confinement landed, and the one automatic retry after a lost-session refusal,
    are still written once it lands; the connection itself is dropped on its next
    frame."""
    from mcp_gateway_backend_coverage_helpers import _make_backend

    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

    backend = _make_backend()
    await backend.attach_stub("s-1", agent="")
    asked: list[str] = []

    def _admitted() -> bool:
        asked.append("asked")
        return False  # the owner's replay landed while the request waited

    read = {"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": "x://a"}}
    await backend.forward_from_stub("s-1", read, admitted=_admitted)
    assert asked == []
    backend.stdin.write.assert_called_once()

    backend._upstream_init_frame = {"jsonrpc": "2.0", "method": "initialize", "params": {}}
    backend._init_state = "ready"
    call = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "x"}}
    pending = _PendingRequest(
        stub_uuid="s-1", original_id=10, method="tools/call", t_start_ms=1.0, retry_frame=call
    )
    assert await backend._retry_after_rehandshake(pending) is True
    assert backend.stdin.write.call_count == 2
    assert asked == []


_REJECTED = b'{"type":"agent-binding-rejected","reason":"not the owner"}\n'
_NEITHER = b'{"type":"error"}\n'


def _daemon_replies(monkeypatch, reply: bytes) -> list[dict[str, Any]]:
    """A daemon that is up and answers each binding with *reply*; returns the frames sent."""
    sent: list[dict[str, Any]] = []

    async def _connect(_path):
        reader = asyncio.StreamReader()
        reader.feed_data(reply)
        reader.feed_eof()
        writer = MagicMock()
        writer.write = lambda data: sent.append(json.loads(data))
        writer.drain = AsyncMock()
        writer.wait_closed = AsyncMock()
        return reader, writer

    monkeypatch.setattr(claim_mod.transport, "connect", _connect)
    return sent


def _confined_client() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        _process=SimpleNamespace(pid=RUNTIME_PID),
        _stub_session_token=TOKEN,
        _mcp_gateway_socket="/s",
        _launch_mcp_servers=None,
        _acp_backend="",
        _spawn_sandbox_tier="strict",
    )


def _confined_runtime(monkeypatch) -> Any:
    import kiro_crew.acp.runtime as rt_mod
    from kiro_crew.acp.runtime import AcpRuntime

    monkeypatch.setattr(rt_mod, "publish_session_token", lambda _token, _key: None)
    runtime = AcpRuntime(work_dir="/tmp")
    runtime._mcp_gateway_socket = "/s"
    runtime._spawn_sandbox_tier = "strict"
    monkeypatch.setattr(type(runtime), "pid", property(lambda _self: RUNTIME_PID))
    return runtime


_ANSWERS = [b'{"type":"agent-bound","agents":0}\n', _NEITHER, _REJECTED]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", _ANSWERS, ids=["bound", "neither", "rejected"])
async def test_the_client_names_a_confined_runtime_before_its_session_starts(
    monkeypatch, answer
) -> None:
    """``_bind_stub_agents`` sends the confined binding with no stub entry in the
    request, and returns whatever the daemon answers: the session still starts, and
    its stubs already run per chat (``session_confinement``)."""
    from kiro_crew.acp import client_transport

    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    sent = _daemon_replies(monkeypatch, answer)

    await client_transport._bind_stub_agents(_confined_client(), {"mcpServers": []})

    assert [(f["type"], f.get("confined")) for f in sent] == [("agent-binding", True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", _ANSWERS, ids=["bound", "neither", "rejected"])
async def test_the_runtime_names_a_confined_runtime_before_its_session_starts(
    monkeypatch, answer
) -> None:
    """``_own_stub_session`` does the same on the ``AcpRuntime`` path."""
    import kiro_crew.acp.runtime as rt_mod

    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    sent = _daemon_replies(monkeypatch, answer)
    monkeypatch.setattr(rt_mod, "send_claim", AsyncMock(return_value=True))
    runtime = _confined_runtime(monkeypatch)

    entries, token = await runtime._own_stub_session([], "dashboard:x")

    assert token and entries == []
    assert [(f["type"], f.get("confined")) for f in sent] == [("agent-binding", True)]


@pytest.mark.asyncio
async def test_an_http_front_session_of_a_confined_runtime_is_refused(daemon, monkeypatch) -> None:
    """The HTTP front's virtual connection meets the same check a stub's Register does:
    a confined runtime's session for a server outside the control plane is refused with
    a fallback, so its server runs per chat inside the session's sandbox."""
    import socket

    from kiro_crew.mcp_caller import CallerContext
    from kiro_crew.mcp_gateway.http_front import VirtualIdentity

    assert (await daemon.send(_claim()))[2]["type"] == "claim-noop"
    pool = MagicMock()
    pool.get = AsyncMock(return_value=None)
    caller = CallerContext(session_key="dashboard:strict", from_gateway=True)
    identity = VirtualIdentity(caller, RUNTIME_PID, TOKEN, None, None)
    mine, theirs = socket.socketpair()
    d_reader, d_writer = await asyncio.open_connection(sock=theirs)
    reader, writer = await asyncio.open_connection(sock=mine)
    handler = asyncio.ensure_future(
        gw._handle_connection(
            d_reader,
            d_writer,
            pool,
            lambda pk: ("true", [], {}, pk.work_dir),
            daemon.sock,
            virtual=identity,
        )
    )
    try:
        writer.write((json.dumps(_register()) + "\n").encode())
        await writer.drain()
        reply = json.loads(await finished(reader.readline(), "the daemon's reply"))
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        d_writer.close()
        await asyncio.gather(handler, return_exceptions=True)

    _assert_refused(reply, daemon)

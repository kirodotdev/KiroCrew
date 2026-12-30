"""With the Runtime Fabric off, the MCP topology is main's (rows 14-17 of the switch).

Each test pins main's answer with the fabric off and the fabric's with it on: a
dispatched worker keeps every server and the ``mcp-not-given`` row refuses nothing;
no Kiro Crew server is stubbed by default; no HTTP front; no per-session scope or
lazy launcher for a person's stdio servers.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import automated_mcp_scope, hooks, worker_mcp_selection
from kiro_crew.acp import (
    child_spawn_record,
    fabric_runtime_session_setup,
    kas_mcp_list_ask,
    runtime_session_setup,
)
from kiro_crew.acp.kas_agents_mcp_servers import _project_mcp_servers
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.integration_sections import (
    MANAGED_STUB_FOLLOWERS,
    MANAGED_STUB_LEADER,
    McpGatewayConfig,
)
from kiro_crew.config.section_builders import _build_mcp_gateway_config
from kiro_crew.mcp_gateway import crew_placement, http_session

CONTROL_PLANE = [MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS]

# The module starts real interpreters (the gateway entry twice, the baseline script once,
# the off-process probes once): one worker holds them, so two never start at the same time.
pytestmark = pytest.mark.xdist_group(name="runtime_fabric_mcp_off")
FABRIC_STORED = {"dashboard": {"feature_previews": {"runtime_fabric": True}}}


# Row 14: a dispatched worker's servers.


def test_a_worker_takes_the_default_only_with_the_fabric_on(fabric: bool) -> None:
    assert worker_mcp_selection.takes_default("", "kirocrew-worker", None) is fabric
    assert worker_mcp_selection.takes_default("", "anything", "bot") is fabric
    worker = automated_mcp_scope.start_default(automated_mcp_scope.KIND_WORKER, "kirocrew-worker")
    assert worker == (((), False) if fabric else None)
    step = automated_mcp_scope.start_default(automated_mcp_scope.KIND_STEP, "kirocrew")
    assert step == (((), True) if fabric else None)


def test_a_named_list_narrows_nothing_with_the_fabric_off(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    execution = SimpleNamespace(mcp_selection=None, mcp_granted=(), mcp_bare=False)
    kwargs: dict[str, Any] = {"template": "kirocrew-worker", "backend": "kas", "spec": None}

    named = automated_mcp_scope.child_selection(
        automated_mcp_scope.KIND_WORKER, ["slack"], execution, **kwargs
    )
    unnamed = automated_mcp_scope.child_selection(
        automated_mcp_scope.KIND_WORKER, None, execution, **kwargs
    )

    assert named == (execution, {})  # ignored, as main ignores it
    assert unnamed == (execution, {})


@pytest.mark.parametrize("backend", ["claude", "codex"])
@pytest.mark.parametrize("kind", [automated_mcp_scope.KIND_SUBAGENT, automated_mcp_scope.KIND_STEP])
def test_a_narrowed_records_child_gets_no_note_with_the_fabric_off(monkeypatch, kind, backend):
    """Off, a child of a record carrying a selection says nothing, as on main."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    execution = SimpleNamespace(mcp_selection=(), mcp_granted=(), mcp_bare=False)

    out = automated_mcp_scope.child_selection(
        kind, None, execution, template="kirocrew-worker", backend=backend, spec=None
    )

    assert out == (execution, {})


def test_the_mcp_not_given_row_refuses_only_with_the_fabric_on(fabric, monkeypatch) -> None:
    monkeypatch.setattr(worker_mcp_selection, "gate_refusal", lambda key, server: "not given")
    call = hooks.ToolCall(title="post", mcp_server="slack", mcp_tool="post")

    # Main's table has no such row: on only, the gate walks it with the fabric's row
    # after the last refusal and before the first grant, main's rows in main's order.
    assert all(t.name != "mcp-not-given" for t in hooks.GATE_TIERS)
    verdict = hooks.HookManager(hooks.HooksConfig()).judge(call, session_key="dashboard:w")

    assert (verdict.tier == "mcp-not-given") is fabric
    if fabric:
        assert (verdict.action, verdict.reason) == (
            hooks.ToolHookResult.deny_policy("not given").action,
            "not given",
        )


def test_the_fabrics_gate_row_keeps_mains_table_in_order_and_sound() -> None:
    from kiro_crew.hook_runtime.gate_table import gate_tier_problems
    from kiro_crew.hooks_fabric import with_fabric_tiers

    tiers = with_fabric_tiers(hooks.GATE_TIERS)
    at = [t.name for t in tiers].index("mcp-not-given")

    assert (*tiers[:at], *tiers[at + 1 :]) == hooks.GATE_TIERS
    assert (tiers[at - 1].name, tiers[at + 1].kind) == ("spec-parent-limits", "grant")
    assert gate_tier_problems(tiers) == []


# Row 15: Kiro Crew's own servers stubbed through the daemon.


def test_no_own_server_is_stubbed_by_default_with_the_fabric_off(fabric: bool) -> None:
    expected = CONTROL_PLANE if fabric else []
    assert _build_mcp_gateway_config({"enabled": True}).stub_servers == expected
    assert McpGatewayConfig().stub_servers == expected


@pytest.mark.parametrize(
    ("env", "expected"), [(None, CONTROL_PLANE), ("0", []), ("1", CONTROL_PLANE)]
)
def test_a_config_load_takes_the_one_frozen_value(monkeypatch, env, expected) -> None:
    """The variable when present, the document only when it is absent: one value per gateway."""
    if env is None:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", env)
    assert _build_mcp_gateway_config({}, FABRIC_STORED).stub_servers == expected


@pytest.mark.parametrize("frozen", ["0", "1"])
def test_every_reader_agrees_after_a_stored_flip(tmp_path, monkeypatch, frozen) -> None:
    """A stored flip with no restart moves no reader: each gives the frozen answer."""
    import json

    from kiro_crew.config import loader
    from kiro_crew.config.integration_sections import _resolve_stub_servers

    path = tmp_path / "config.json"
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", frozen)
    stored = {} if frozen == "1" else FABRIC_STORED
    path.write_text(json.dumps({"mcp_gateway": {"enabled": True}, **stored}))
    expected = CONTROL_PLANE if frozen == "1" else []
    assert loader.KiroCrewConfig.load().mcp_gateway.stub_servers == expected
    assert _resolve_stub_servers({"enabled": True}) == expected
    assert McpGatewayConfig().stub_servers == expected


def test_an_override_naming_the_leader_comes_last_with_the_fabric_off(monkeypatch) -> None:
    """Main's order: the followers from the base, then the override's own name."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    section = {"stub_servers": ["fs"], "stub_overrides": {MANAGED_STUB_LEADER: True}}
    expected = ["fs", *MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER]
    assert _build_mcp_gateway_config(section).stub_servers == expected


def test_a_confined_session_keeps_no_own_server_in_its_spec_with_the_fabric_off(
    fabric: bool,
) -> None:
    gateway = _build_mcp_gateway_config({"enabled": True})
    side = crew_placement.crew_spec_side(gateway, True)
    assert side == (frozenset(CONTROL_PLANE) if fabric else frozenset())


# Row 16: Crew MCP over the loopback HTTP front.


@pytest.mark.asyncio
async def test_a_kas_session_keeps_its_stubs_with_the_fabric_off(fabric, monkeypatch) -> None:
    from kiro_crew.acp import runtime as acp_runtime

    async def noop(*a, **k):
        return True

    granted: list[dict[str, Any]] = []

    async def fake_grant(socket_path: str, frame: dict[str, Any]):
        granted.append(frame)
        return 4321, 77, sorted(frame["servers"]), []

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: 4321)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: 77)
    monkeypatch.setattr(http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": 1})
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    rt = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS,
        _acp_backend=ACP_BACKEND_KAS,
        _mcp_gateway_socket="/sock",
        pid=os.getpid(),
        _extra_env={},
        _spawn_sandbox_tier="standard",
    )
    setattr(
        rt,
        child_spawn_record.HOST_ATTR,
        child_spawn_record.ChildSpawnRecord(
            wrap_kwargs={"mode": "standard"},
            background_scope=False,
            scoped=False,
            rlimit_profile="session-host",
            env={"PATH": "/usr/bin"},
            cwd="/work",
            wrapped_by_crew=True,
        ),
    )
    stub = {
        "name": MANAGED_STUB_LEADER,
        "command": "/venv/bin/python",
        "args": ["-m", http_session.STUB_MODULE, "--server", MANAGED_STUB_LEADER],
    }
    try:
        entries, _token = await runtime_session_setup._own_stub_session(
            rt, [stub], "dashboard:a", "/w"
        )
    finally:
        http_session._GRANTED.clear()

    assert bool(granted) is fabric
    assert (entries[0].get("type") == "http") is fabric


# Row 17: a person's stdio servers on KAS.


@pytest.mark.asyncio
async def test_a_stdio_server_is_declared_as_written_with_the_fabric_off(fabric: bool) -> None:
    servers = [{"name": "fs", "command": "/bin/fs", "args": [], "env": []}]
    agents = [{"name": "a", "mcpServers": {"git": {"command": "/bin/git"}}}]

    out_agents, out_servers = await kas_mcp_list_ask.scoped_current(agents, servers, "dash:1")

    if fabric:
        assert out_servers != servers and out_agents != agents
    else:
        assert out_servers is servers and out_agents is agents


def test_a_lazy_opt_out_adds_no_env_with_the_fabric_off(fabric: bool) -> None:
    spec = {"mcpServers": {"x": {"command": "/bin/x", "env": {"KIROCREW_MCP_LAZY": "off"}}}}
    projected = _project_mcp_servers(spec, "a", frozenset())["x"]
    assert ("env" in projected) is fabric


# A daemon started with the other value is not adopted.


class _Proc:
    pid = 12345
    returncode = None


def _pong(fabric_value: bool | None) -> dict[str, Any]:
    from kiro_crew.code_fingerprint import code_fingerprint

    pong: dict[str, Any] = {"type": "pong", "targets": [], "fingerprint": code_fingerprint()}
    if fabric_value is not None:
        pong["runtime_fabric"] = fabric_value
    return pong


@pytest.mark.parametrize(("gateway", "daemon"), [(False, True), (True, False)])
@pytest.mark.asyncio
async def test_a_daemon_with_the_other_value_is_replaced(
    tmp_path, monkeypatch, gateway: bool, daemon: bool
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.mcp_gateway import manager as mgr

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if gateway else "0")
    manager = mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))
    assert manager._code_drift(_pong(daemon)) is True
    monkeypatch.setattr(manager, "_ping_payload", AsyncMock(return_value=_pong(daemon)))
    asked = AsyncMock(return_value=mgr._RELEASED)
    monkeypatch.setattr(manager, "_request_stand_down", asked)

    async def _spawn() -> dict[str, Any]:
        manager._process = _Proc()
        return _pong(gateway)

    monkeypatch.setattr(manager, "_spawn_and_confirm", _spawn)
    try:
        assert await manager._start_locked() is True
        # The path a daemon on other code takes: asked to stand down, then replaced.
        asked.assert_awaited_once_with([], stale_code=True, orphaned=False)
        assert manager._adopted is False
    finally:
        if manager._watchdog is not None:
            manager._watchdog.cancel()


@pytest.mark.parametrize("value", [False, True])
@pytest.mark.asyncio
async def test_a_daemon_with_the_same_value_is_adopted(tmp_path, monkeypatch, value) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.mcp_gateway import manager as mgr

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if value else "0")
    manager = mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))
    assert manager._code_drift(_pong(value)) is False
    if not value:
        assert manager._code_drift(_pong(None)) is False  # a pong without the field: off
    monkeypatch.setattr(manager, "_ping_payload", AsyncMock(return_value=_pong(value)))
    monkeypatch.setattr(manager, "_orphaned", lambda pong: False)
    monkeypatch.setattr(manager, "_owned_by_a_live_other", lambda pong: False)
    adopted = []
    monkeypatch.setattr(manager, "_adopt_incumbent", lambda pong=None: adopted.append(pong) or True)

    assert await manager._start_locked() is True
    assert adopted == [_pong(value)]


def test_the_daemon_reports_its_frozen_value(fabric: bool) -> None:
    from kiro_crew.mcp_gateway.daemon import control

    pong = control._pong_payload()
    # Off, the pong is main's: the field is absent, which a gateway reads as off.
    assert ("runtime_fabric" in pong) is fabric
    assert pong.get("runtime_fabric", False) is fabric


@pytest.mark.parametrize(("daemon", "caller"), [(False, True), (True, False)])
def test_a_daemon_yields_to_a_caller_with_the_other_value(monkeypatch, daemon, caller) -> None:
    import asyncio

    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if daemon else "0")
    stop = asyncio.Event()
    frame: dict[str, Any] = {"type": "stand-down", "need": []}
    if caller:
        frame["caller_runtime_fabric"] = True
    assert gw._apply_stand_down(frame, stop)["type"] == "standing-down"
    assert stop.is_set()


@pytest.mark.parametrize("value", [False, True])
def test_a_daemon_with_the_same_value_refuses_to_yield(monkeypatch, value) -> None:
    import asyncio

    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if value else "0")
    stop = asyncio.Event()
    frame: dict[str, Any] = {"type": "stand-down", "need": []}
    if value:
        frame["caller_runtime_fabric"] = True
    assert gw._apply_stand_down(frame, stop)["type"] == "stand-down-rejected"
    assert not stop.is_set()


@pytest.mark.asyncio
async def test_the_stand_down_names_the_gateways_value(tmp_path, monkeypatch, fabric) -> None:
    from kiro_crew.mcp_gateway import manager as mgr

    manager = mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))
    sent: list[dict[str, Any]] = []

    async def fake_send(frame: dict[str, Any], *a: Any, **k: Any) -> None:
        sent.append(frame)
        return None

    monkeypatch.setattr(manager, "_control_roundtrip", fake_send)
    await manager._request_stand_down([], stale_code=True)
    # Off, the frame is main's: the field is absent, which the daemon reads as off.
    assert sent and sent[0].get("caller_runtime_fabric", False) is fabric
    assert ("caller_runtime_fabric" in sent[0]) is fabric


def test_the_daemon_is_handed_no_listener_with_the_fabric_off(fabric, monkeypatch, tmp_path):
    from kiro_crew.mcp_gateway import http_listener

    monkeypatch.setattr(http_listener, "SUPPORTED", True)
    sock = str(tmp_path / "gw.sock")
    try:
        argv, fds = http_listener.spawn_args(sock)
        assert (argv[:1] == [http_listener.FD_FLAG]) is fabric
        assert bool(fds) is (fabric and sys.platform != "win32")  # there it goes to stdin
        assert (sock in http_listener._HELD) is fabric
    finally:
        held = http_listener._HELD.pop(sock, None)
        if held is not None:
            held.sock.close()


# The [WORKER MCP] block a conductor reads.


def test_a_conductor_reads_mains_worker_block_with_the_fabric_off(fabric, tmp_path, monkeypatch):
    import json

    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.agent_sdk import worker_session_spec as wss
    from kiro_crew.config import paths
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp
    from kiro_crew.memory import MemoryStore

    folder = tmp_path / "agents"
    folder.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: folder)
    monkeypatch.setattr(
        wss,
        "worker_session_spec",
        lambda a, b, work_dir=None: agent_specs.load_agent_spec(folder, a),
    )
    servers = {"slack": {"command": "slack-mcp"}, "kirocrew-dashboard": {"command": "x"}}
    spec = {"name": "kirocrew-worker", "tools": [f"@{n}" for n in servers], "mcpServers": servers}
    (folder / "kirocrew-worker.json").write_text(json.dumps(spec), encoding="utf-8")
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))

    block = worker_mcp.turn_block(builder, "dashboard:c", "kirocrew-conductor", rebuilt=True)

    assert block.startswith("[WORKER MCP] A `kirocrew-worker` you dispatch can use")
    # Main's block: no word about narrowing, and Kiro Crew's own servers left out.
    assert ("mcp_servers" in block) is fabric
    assert ("kirocrew-dashboard" in block) is fabric
    assert "slack" in block


# A selection an on run recorded reads as none with the fabric off, and no record stored
# off carries it: ``ExecutionContext.to_record`` is the one place a record is serialised.

_MCP_KEYS = ("mcp_selection", "mcp_granted", "mcp_granted_for", "mcp_bare")


def _on_written(selection=("slack",), granted=("github",), bare=False) -> dict[str, Any]:
    """The record dict an on run stored for a worker with this selection (the bytes
    ``to_record`` writes with the fabric on: a key only for a field that is set)."""
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")
    stored = {k: v for k, v in record.to_record().items() if k not in _MCP_KEYS}
    if selection is not None:
        stored["mcp_selection"] = list(selection)
    if granted:
        stored["mcp_granted"] = list(granted)
    if bare:
        stored["mcp_bare"] = True
    return stored


def _recorded(selection=("slack",), granted=("github",), bare=False):
    """That record as this process reads it back: decoded from the stored dict."""
    from kiro_crew.execution_context import execution_from_record

    stored = _on_written(selection, granted, bare)
    return execution_from_record({"execution_context": stored})


def test_a_recorded_selection_reads_as_none(fabric: bool) -> None:
    """Off, the fields are baggage: carried and stored as found, read as nothing."""
    record = _recorded(bare=True)
    assert worker_mcp_selection.selection_of(record) == (("github", "slack") if fabric else None)
    assert worker_mcp_selection.bare_of(record) is fabric
    assert record.to_record() == _on_written(bare=True)


def test_the_session_and_starter_scopes_read_none(fabric, monkeypatch) -> None:
    from kiro_crew import execution_context

    record = _recorded(bare=True)
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: record)
    monkeypatch.setattr(worker_mcp_selection, "_declared", lambda *a: frozenset({"puppeteer"}))
    expected = (("slack",), True) if fabric else (None, False)
    assert worker_mcp_selection.starter_scope("dashboard:w") == expected
    scope = worker_mcp_selection.session_scope("dashboard:w")
    assert (scope[0] is None) is not fabric
    assert (worker_mcp_selection.gate_refusal("dashboard:w", "puppeteer") is None) is not fabric


def test_a_steps_recorded_run_gives_no_ceiling(fabric, monkeypatch) -> None:
    from kiro_crew import execution_context, workflow_memory

    record = _recorded()
    monkeypatch.setattr(workflow_memory, "read_binding", lambda run: {"execution_context": {}})
    monkeypatch.setattr(execution_context, "execution_from_record", lambda payload: record)
    ceiling = worker_mcp_selection.starter_ceiling("wf:run-1:step")
    assert ceiling == ((("slack",), False) if fabric else (None, False))


#: The parents an on run records: a default worker's ``()``, a named list, a grant
#: alone, a step's bare record alone.
_ON_PARENTS = {
    "empty": dict(selection=(), granted=()),
    "named": dict(selection=("slack",), granted=()),
    "grant-only": dict(selection=None, granted=("github",)),
    "bare-only": dict(selection=None, granted=(), bare=True),
}


async def _make_child(maker: str, parent, monkeypatch):
    """The child record *maker* builds from *parent*, as it would be stored."""
    from kiro_crew import execution_context, workflow_memory
    from kiro_crew.cron_service.identity import cron_capture_execution
    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard.spawn_mcp_scope import spawn_mcp_scope
    from kiro_crew.fabric_worker_mcp_servers import (
        mcp_selection_for_child,
    )

    scope = automated_mcp_scope
    kwargs: dict[str, Any] = {"template": "kirocrew-worker", "backend": "kas", "spec": None}
    if maker in ("worker", "subagent", "step"):
        kind = {"worker": scope.KIND_WORKER, "subagent": scope.KIND_SUBAGENT}.get(
            maker, scope.KIND_STEP
        )
        return scope.child_selection(kind, None, parent, **kwargs)[0]
    if maker == "step_execution":
        return scope.step_execution(parent, None, agent="kirocrew")
    if maker == "spawn":
        return (await spawn_mcp_scope(None, parent, agent="", backend=None, cwd=""))[0]
    if maker == "session_create":
        fresh = replace_fields(parent, mcp_selection=None, mcp_granted=(), mcp_bare=False)
        caller = SimpleNamespace(agent="kirocrew-conductor")
        return (await mcp_selection_for_child(None, fresh, parent, caller, None, "kas", None))[0]
    if maker == "derive":
        return execution_context.derive_execution(parent)
    if maker == "fork":
        bound: list[Any] = []
        monkeypatch.setattr(chat_fork, "_fork_execution_context", lambda *source: parent)
        monkeypatch.setattr(
            execution_context, "bind_session_execution", lambda key, ex, **kw: bound.append(ex)
        )
        monkeypatch.setattr(execution_context, "source_vouch_agrees", lambda *a: False)
        chat_fork._bind_fork_execution(("s",), "dashboard:child", parent)
        return bound[0]
    if maker == "cron":
        monkeypatch.setattr(execution_context, "read_session_execution", lambda key: parent)
        return cron_capture_execution("dashboard:creator", "default", "", "")
    if maker == "workflow":
        monkeypatch.setattr(execution_context, "capture_session_execution", lambda key: parent)
        return workflow_memory.capture_execution("dashboard:caller")
    raise AssertionError(maker)


def replace_fields(execution, **changes):
    from dataclasses import replace

    return replace(execution, **changes)


_MAKERS = (
    "worker",
    "subagent",
    "step",
    "step_execution",
    "spawn",
    "session_create",
    "derive",
    "fork",
    "cron",
    "workflow",
)


#: Makers that build a fresh record for the child: the parent's fields are not copied.
_FRESH_MAKERS = frozenset({"session_create"})
#: Makers whose on result differs only through a NEW choice or the item rule (a start's
#: default selection, a fork dropping a grant): off they carry the parent as found.
_ON_CHOOSES = frozenset(
    {"worker", "subagent", "step", "step_execution", "spawn", "fork", "session_create"}
)


@pytest.mark.parametrize("parent", sorted(_ON_PARENTS))
@pytest.mark.parametrize("maker", _MAKERS)
@pytest.mark.asyncio
async def test_an_off_child_carries_the_fields_as_found(monkeypatch, maker, parent) -> None:
    """Off, a child carries its parent's three keys exactly as found where the maker copies
    the parent, and none where it builds a fresh record; what it stores round-trips."""
    from kiro_crew.execution_context import execution_from_record

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    on_parent = _recorded(**_ON_PARENTS[parent])
    child = await _make_child(maker, on_parent, monkeypatch)
    keys = {k: v for k, v in child.to_record().items() if k in _MCP_KEYS}
    found = {k: v for k, v in on_parent.to_record().items() if k in _MCP_KEYS}
    assert keys == ({} if maker in _FRESH_MAKERS else found)
    stored = child.to_record()
    assert stored == execution_from_record({"execution_context": stored}).to_record()
    assert worker_mcp_selection.selection_of(child) is None
    assert worker_mcp_selection.bare_of(child) is False
    if maker not in _ON_CHOOSES:
        # Unset and 1 give the same three keys where nothing new is chosen.
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
        on_child = await _make_child(maker, _recorded(**_ON_PARENTS[parent]), monkeypatch)
        assert {k: v for k, v in on_child.to_record().items() if k in _MCP_KEYS} == keys


def test_the_record_type_is_serialised_only_by_to_record() -> None:
    """Derived from the source: every ``asdict`` in a module that names the record type.

    ``to_record`` is the one serialiser of an ``ExecutionContext`` (the type is not JSON
    serialisable, so a stored or sent record goes through a dict form). Any other
    ``asdict`` call in such a module must be of another type, named here with what it is.
    """
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    other_types = {
        ("config/loader_agents.py", "store_cfg"): "a MemoryStoreConfig",
        ("config/loader_agents.py", "config.memory"): "the memory config section",
        ("crewmate_prune_migration.py", "KiroCrewAgentConfig(kiro_agent=kiro_agent)"): "config",
        ("cron_service/store.py", "j.schedule"): "a cron schedule",
        ("memory_stores.py", "config.agents[member]"): "an agent config",
        ("memory_stores.py", "config.memory_stores[store]"): "a memory store config",
        ("memory_stores.py", "config.agents[DEFAULT_MEMORY_STORE]"): "an agent config",
        ("memory_stores.py", "type(config.agents[member])()"): "an agent config",
    }
    found: set[tuple[str, str]] = set()
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "ExecutionContext" not in text and "execution_context" not in text:
            continue
        rel = path.relative_to(src).as_posix()
        if "/tests/" in rel:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name == "asdict":
                    found.add((rel, ast.unparse(node.args[0])))
    assert found == {("execution_context.py", "self"), *other_types}


# Four gates in the broker and the placement.


def test_an_off_session_reads_no_config_for_its_placement(monkeypatch) -> None:
    from kiro_crew.config import live

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(crew_placement, "session_confined", lambda holder: True)

    def _no_read():
        raise AssertionError("the config is read with the fabric off")

    monkeypatch.setattr(live, "snapshot", _no_read)
    assert crew_placement.crew_spec_side_of(object()) == frozenset()


def _broker_orch(started: set[str], configured: list[str]):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
    from kiro_crew.slack.gateway import GatewayOrchestrator

    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = SimpleNamespace(
        mcp_gateway=SimpleNamespace(
            stub_servers=list(configured), resource_subscriptions=McpResourceSubscriptionsConfig()
        )
    )
    orch._mcp_gateway_manager = SimpleNamespace(socket_path="/nonexistent/gateway.sock")
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = frozenset(started)
    orch.dashboard_state = SimpleNamespace(_mcp_gateway_manager=None)
    orch.sessions = MagicMock()
    orch.sessions.refresh_defaults = AsyncMock()
    return orch


@pytest.mark.asyncio
async def test_the_handshakes_are_kept_only_with_the_fabric_on(fabric, monkeypatch) -> None:
    kept: list[str] = []

    async def _keep(path: str) -> None:
        kept.append(path)

    monkeypatch.setattr(http_session, "keep_handshakes", _keep)
    orch = _broker_orch(set(), [])
    await orch._keep_mcp_handshakes(restarting=True)
    assert bool(kept) is fabric


async def _flip_sharing(orch, monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def _init(stub_servers=None) -> None:
        calls.append(("init", frozenset(stub_servers or ())))

    async def _stop() -> None:
        calls.append(("stop",))
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(orch, "_keep_mcp_handshakes", lambda restarting: _noop())
    # The broker's applies read the config through the last-valid load.
    monkeypatch.setattr("kiro_crew.config.live.load_last_valid", lambda prev: orch._cfg)
    await orch._apply_mcp_gateway_enabled(False)
    return calls


async def _noop() -> None:
    return None


@pytest.mark.asyncio
async def test_an_own_server_already_served_stays_served_with_the_fabric_off(monkeypatch):
    """Main restarts the set it serves; an operator's later roster edit waits."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    orch = _broker_orch({MANAGED_STUB_LEADER, "alpha"}, ["alpha"])
    calls = await _flip_sharing(orch, monkeypatch)
    assert calls == [("stop",), ("init", frozenset({MANAGED_STUB_LEADER, "alpha"}))]


@pytest.mark.asyncio
async def test_a_stop_for_good_marks_no_chat_with_the_fabric_off(monkeypatch) -> None:
    from unittest.mock import MagicMock

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    orch = _broker_orch(set(), [])
    kas = MagicMock(mcp_config_wire_reinject=True)
    orch.sessions.active_providers.return_value = [kas]
    calls = await _flip_sharing(orch, monkeypatch)
    assert calls == [("stop",)]
    kas.mark_mcp_config_changed.assert_not_called()
    orch.sessions.reset_after_turns.assert_not_called()


# The gateway's own start keeps one value: an inherited variable is dropped first.


_START_PROBE = """
import json, os, sys
from kiro_crew import cli

def _boot(cfg):
    print(json.dumps([os.environ.get("KIROCREW_RUNTIME_FABRIC"), cfg.mcp_gateway.stub_servers]))
    sys.stdout.flush()
    os._exit(0)

cli.boot_platform = _boot
sys.argv = ["kirocrew", "gateway", "--headless", "--no-crons", "--no-tunnel", "--no-open"]
cli.main()
"""


@pytest.mark.parametrize(("inherited", "stored"), [("1", False), ("0", True)])
def test_a_gateway_start_drops_a_stale_variable_before_its_first_load(
    tmp_path, inherited, stored
) -> None:
    """The real ``kirocrew gateway`` entry, in its own interpreter, stopped at its first load."""
    import json
    import subprocess
    import sys

    from kiro_crew.testing.wait import default_timeout

    home = tmp_path / "home"
    home.mkdir()
    previews = {"dashboard": {"feature_previews": {"runtime_fabric": True}}} if stored else {}
    (home / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": True}, **previews}))
    env = {**os.environ, "KIROCREW_HOME": str(home), "KIROCREW_RUNTIME_FABRIC": inherited}
    done = subprocess.run(
        [sys.executable, "-c", _START_PROBE],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr[-2000:]
    first_load = json.loads(done.stdout.strip().splitlines()[-1])
    assert first_load == [None, CONTROL_PLANE if stored else []]


def test_the_committed_baseline_does_not_depend_on_the_shell(tmp_path) -> None:
    import json
    import subprocess
    import sys
    from pathlib import Path

    from kiro_crew.testing.wait import default_timeout

    repo = Path(__file__).resolve().parents[1]
    out = tmp_path / "baseline.json"
    env = {**os.environ, "KIROCREW_RUNTIME_FABRIC": "1", "KIROCREW_BASELINE_OUTPUT": str(out)}
    subprocess.run(
        [sys.executable, str(repo / "scripts" / "generate_config_baseline.py")],
        env=env,
        check=True,
        capture_output=True,
        timeout=default_timeout(),
    )
    entries = {e["path"]: e for e in json.loads(out.read_text(encoding="utf-8"))["entries"]}
    assert entries["mcp_gateway.stub_servers"]["defaultValue"] == []


@pytest.mark.parametrize("frozen", ["0", "1"])
@pytest.mark.asyncio
async def test_a_stored_flip_without_a_restart_rebuilds_no_broker(tmp_path, monkeypatch, frozen):
    """Both rebuild paths read the frozen value, so configured equals serving after a flip."""
    import json

    from kiro_crew.config import loader

    path = tmp_path / "config.json"
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", frozen)
    on = frozen == "1"

    def _store(value: bool) -> None:
        previews = {"dashboard": {"feature_previews": {"runtime_fabric": value}}}
        path.write_text(
            json.dumps({"mcp_gateway": {"enabled": True, "stub_servers": ["alpha"]}, **previews})
        )

    _store(on)
    started = set(loader.KiroCrewConfig.load().mcp_gateway.stub_servers)
    assert started == ({"alpha", *CONTROL_PLANE} if on else {"alpha"})
    _store(not on)  # the stored switch flips; the gateway is not restarted
    from unittest.mock import AsyncMock

    orch = _broker_orch(started, [])
    orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock())
    calls: list[Any] = []

    async def _init(stub_servers=None) -> None:
        from unittest.mock import MagicMock

        calls.append(("init", frozenset(stub_servers or ())))
        orch._mcp_gateway_manager = MagicMock(name="new-broker", ping=AsyncMock(return_value=True))

    async def _stop() -> None:
        calls.append(("stop",))
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(orch, "_keep_mcp_handshakes", lambda restarting: _noop())

    out = await orch._apply_mcp_stub()
    assert calls == [] and out.get("sessions_reset", 0) == 0
    # The sharing switch restarts the broker by design, with the set it serves.
    await orch._apply_mcp_gateway_enabled(True)
    assert calls == [("stop",), ("init", frozenset(started))]


# Every stand-down frame an on gateway sends carries the value; an off frame is main's.


async def _stand_down_frame(tmp_path, monkeypatch, *, stale_code=False, orphaned=False, need=()):
    from kiro_crew.mcp_gateway import manager as mgr

    manager = mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))
    sent: list[dict[str, Any]] = []

    async def _roundtrip(frame: dict[str, Any], *a: Any, **k: Any) -> None:
        sent.append(frame)

    monkeypatch.setattr(manager, "_control_roundtrip", _roundtrip)
    await manager._request_stand_down(list(need), stale_code=stale_code, orphaned=orphaned)
    return sent[0]


def _daemon(monkeypatch, value: bool, *, owner_alive: bool = True, audited=None):
    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if value else "0")
    monkeypatch.setattr(gw, "_OWNER_PID", 4242)
    monkeypatch.setattr(gw, "_pid_exists", lambda pid: owner_alive)
    from kiro_crew.mcp_gateway.daemon import control

    # The stand-down verdict reads these through control's own bindings; gatewayd only
    # re-exports them, so control is the module to patch.
    monkeypatch.setattr(control, "resolvable_target_stems", lambda: ["KIROCREW_CORE"])
    if audited is not None:
        monkeypatch.setattr(
            control, "_audit_stand_down", lambda reason, outcome: audited.append(reason)
        )
    return gw


@pytest.mark.parametrize("kind", ["need", "orphaned"])
@pytest.mark.asyncio
async def test_an_on_daemon_refuses_an_on_gateways_frame_as_the_candidate_does(
    tmp_path, monkeypatch, kind
) -> None:
    """Need-only (a stem it resolves) and orphaned-only (a live owner): both refused."""
    import asyncio

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    frame = await _stand_down_frame(
        tmp_path,
        monkeypatch,
        need=("KIROCREW_CORE",) if kind == "need" else (),
        orphaned=kind == "orphaned",
    )
    assert frame["caller_runtime_fabric"] is True
    audited: list[str] = []
    gw = _daemon(monkeypatch, True, audited=audited)
    stop = asyncio.Event()
    assert gw._apply_stand_down(frame, stop)["type"] == "stand-down-rejected"
    assert not stop.is_set()
    assert audited and all("Runtime Fabric" not in reason for reason in audited)


@pytest.mark.asyncio
async def test_a_real_orphan_names_only_the_true_ground(tmp_path, monkeypatch) -> None:
    import asyncio

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    frame = await _stand_down_frame(tmp_path, monkeypatch, orphaned=True)
    audited: list[str] = []
    gw = _daemon(monkeypatch, True, owner_alive=False, audited=audited)
    reply = gw._apply_stand_down(frame, asyncio.Event())
    assert reply["type"] == "standing-down" and reply["orphaned"] is True
    assert "has exited" in audited[0] and "Runtime Fabric" not in audited[0]


@pytest.mark.parametrize(("gateway", "daemon"), [(False, True), (True, False)])
@pytest.mark.asyncio
async def test_a_frame_with_the_other_value_still_yields(tmp_path, monkeypatch, gateway, daemon):
    import asyncio

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if gateway else "0")
    frame = await _stand_down_frame(tmp_path, monkeypatch, need=("KIROCREW_CORE",))
    gw = _daemon(monkeypatch, daemon)
    stop = asyncio.Event()
    assert gw._apply_stand_down(frame, stop)["type"] == "standing-down"
    assert stop.is_set()


@pytest.mark.asyncio
async def test_an_off_gateways_frames_are_mains(tmp_path, monkeypatch) -> None:
    """Main builds ``type`` and ``need``, then the fingerprint (and PATH part) for
    stale code, then ``orphaned``: nothing else, with the fabric off."""
    from kiro_crew.code_fingerprint import code_fingerprint
    from kiro_crew.env import pinned_gateway_spec_path

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    need = await _stand_down_frame(tmp_path, monkeypatch, need=("B", "A"))
    assert need == {"type": "stand-down", "need": ["A", "B"]}
    orphan = await _stand_down_frame(tmp_path, monkeypatch, orphaned=True)
    assert orphan == {"type": "stand-down", "need": [], "orphaned": True}
    stale = await _stand_down_frame(tmp_path, monkeypatch, stale_code=True)
    expected: dict[str, Any] = {
        "type": "stand-down",
        "need": [],
        "caller_fingerprint": code_fingerprint(),
    }
    if pinned_gateway_spec_path() is not None:
        expected["caller_gateway_path"] = pinned_gateway_spec_path()
    assert stale == expected


# The handed-names branch of the KAS projection, with the fabric off.


@pytest.mark.asyncio
async def test_handed_stub_names_are_subtracted_with_the_fabric_off(
    fabric, monkeypatch, tmp_path
) -> None:
    import json

    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import kas_agents as kas_agents_mod
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.harness import kas as kas_mod
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mcp_gateway import session_servers

    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: tmp_path / "no-mates")
    monkeypatch.setattr(
        session_servers,
        "injection_server_names",
        lambda overlay, agent, **kw: frozenset({"by-name"}),
    )
    monkeypatch.setattr(kas_mod, "mate_worker_projection", lambda spec, d, key, **_kw: spec)
    (tmp_path / "a.json").write_text(json.dumps({"name": "a", "prompt": "p", "tools": []}))
    subtracted: list[frozenset] = []

    def _build(d, a, spec, *, stub_server_names, member_dispatch, **_kw):
        subtracted.append(frozenset(stub_server_names))
        return [{"name": a}]

    monkeypatch.setattr(kas_agents_mod, "build_kas_custom_agents", _build)
    handed = frozenset({"jira"})
    await harness_for("kas").session_extras("a", work_dir=str(tmp_path), worker_stub_names=handed)
    # main subtracts the names a session is handed for every agent, so off and on agree.
    assert subtracted == [handed]


def test_an_off_withdrawal_removes_a_vouch_an_on_run_wrote(monkeypatch) -> None:
    """The record an off clear compares has no selection keys; the copy on disk an on
    run wrote has them, and is still the one withdrawn (never left to be re-vouched)."""
    from kiro_crew import _durable_vouch

    on_written = _on_written(selection=())
    assert on_written["mcp_selection"] == [] and on_written["mcp_granted"] == ["github"]
    monkeypatch.setattr(_durable_vouch, "read_durable_vouch", lambda key: on_written)
    removed: list[str] = []
    monkeypatch.setattr(
        _durable_vouch,
        "durable_vouch_path",
        lambda key: SimpleNamespace(unlink=lambda missing_ok=False: removed.append(key)),
    )
    for value in ("1", "0"):
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", value)
        only_if = _recorded(selection=()).to_record()
        _durable_vouch.forget_durable_vouch("dashboard:m", only_if=only_if)
    # On, the record it withdraws is the on-written one; off, its off form.
    assert removed == ["dashboard:m", "dashboard:m"]
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _durable_vouch.forget_durable_vouch("dashboard:m", only_if={"other": 1})
    assert removed == ["dashboard:m", "dashboard:m"]  # a newer vouch is never erased


# An on-written record read back off: every compare treats it as the record off code stores.

_REBIND_PROBE = """
import json, os, sys
from kiro_crew.execution_context import (
    EXECUTION_CONTEXT_KEY, ExecutionContext, MemoryStoreRef, _carrier_still,
    bind_session_execution, execution_from_record,
)
from kiro_crew.cron_service.identity import rebind_cron_session_template

os.environ["KIROCREW_RUNTIME_FABRIC"] = "1"
base = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker", mcp_selection=())
job = base.to_record()  # what an on run's capture of a default worker stores in crons.json
assert job["mcp_selection"] == []
os.environ["KIROCREW_RUNTIME_FABRIC"] = "0"  # the gateway restarted off
out = {}
for fire in (1, 2, 3):
    ex = execution_from_record({EXECUTION_CONTEXT_KEY: job})
    try:
        rebind_cron_session_template("cron:job1", ex, "job1")
        bind_session_execution("cron:job1", ex)
        out[f"fire{fire}"] = "bound"
    except Exception as exc:
        out[f"fire{fire}"] = f"refused: {exc}"
fresh = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")
out["carrier_still"] = _carrier_still({EXECUTION_CONTEXT_KEY: job}, fresh)
print(json.dumps(out))
"""


# The off-process probes below share one start environment (a fresh home, no variable),
# so ONE child runs them all in order and prints every answer; each test reads its own.
# Each part starts with the variable unset and owns its own session key or file.
_ALL_PROBES = """
import contextlib, io, json, os, sys
out = {}
for name, code in json.loads(sys.argv[1]):
    os.environ.pop("KIROCREW_RUNTIME_FABRIC", None)
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            exec(compile(code, name, "exec"), {"__name__": name})
        out[name] = json.loads(printed.getvalue().strip().splitlines()[-1])
    except Exception as exc:
        out[name] = {"probe_error": repr(exc)}
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def probes(tmp_path_factory) -> dict[str, Any]:
    """Every off-process probe's answer, from one interpreter (one child per module)."""
    import json
    import subprocess
    import sys

    from kiro_crew.testing.wait import default_timeout

    on = _on_written(selection=("slack",), granted=(), bare=True)
    parts = [
        ("rebind", _REBIND_PROBE),
        ("step", _STEP_PROBE),
        ("vouch", _VOUCH_PROBE),
        # Last: it replaces ``read_session_execution`` in the child for good.
        ("recapture", _RECAPTURE_PROBE % (on,)),
    ]
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path_factory.mktemp("probe-home"))}
    env.pop("KIROCREW_RUNTIME_FABRIC", None)
    done = subprocess.run(
        [sys.executable, "-c", _ALL_PROBES, json.dumps(parts)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_an_on_written_cron_job_binds_at_every_off_fire(probes) -> None:
    """Each fire decodes the job's stored dict, rebinds and binds its session (cron_fire)."""
    out = probes["rebind"]
    assert (out["fire1"], out["fire2"], out["fire3"]) == ("bound", "bound", "bound")
    # A carrier an on run stored still decodes to the record an off process makes.
    assert out["carrier_still"] is True


_STEP_PROBE = """
import json, os
from kiro_crew import execution_context
from kiro_crew.execution_context import (
    ExecutionContext, MemoryStoreRef, bind_session_execution,
)
from kiro_crew.workflow_memory import bind_session_execution as _bind

os.environ["KIROCREW_RUNTIME_FABRIC"] = "1"
first = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew", mcp_selection=(), mcp_bare=True)
bind_session_execution("wf:run-1:named", first)  # the named session's first call, on
os.environ["KIROCREW_RUNTIME_FABRIC"] = "0"
execution_context._LIVE_EXECUTIONS.clear()  # the gateway restarted off
run = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")
try:
    _bind("wf:run-1:named", run)  # off: WorkflowScope.prepare binds as main does
    print(json.dumps({"bind_step": "ok"}))
except Exception as exc:
    print(json.dumps({"bind_step": f"refused: {exc}"}))
"""


def test_a_named_workflow_session_written_on_is_reused_off(probes) -> None:
    assert probes["step"] == {"bind_step": "ok"}


_VOUCH_PROBE = """
import hashlib, json, os
from kiro_crew import _durable_vouch as dv

K = "chat-x"
R = {"member_id": "id-a", "store": {"store_id": "member-a", "member_id": "id-a"},
     "selection_kind": "member", "template_id": "t1", "memory_mode": "persistent", "app": "",
     "selection_name": "a", "selection_revision": ""}
SEL = {"mcp_selection": ["slack"], "mcp_granted": ["github"], "mcp_bare": True}
cases = [
    (R, R), (R, {**R, "template_id": "t2"}), (R, {**R, "memory_mode": "incognito"}), (None, R),
    (R, None), ({**R, **SEL}, R), ({**R, **SEL, "template_id": "t2"}, R),
    ({**R, **SEL, "store": {"store_id": "member-b", "member_id": "id-a"}}, R), (R, {**R, **SEL}),
]
out = []
for stored, only_if in cases:
    p = dv.durable_vouch_path(K)
    if p.exists():
        p.unlink()
    if stored is not None:
        dv.record_durable_vouch(K, stored)
    before = p.read_bytes() if p.exists() else None
    dv.forget_durable_vouch(K, only_if=only_if)
    after = p.read_bytes() if p.exists() else None
    out.append("none" if before is None else ("removed" if after is None else (
        "kept" if after == before else "changed")))
print(json.dumps(out))
"""


def test_the_durable_vouch_withdrawals_are_unchanged_off(probes) -> None:
    """The nine cases of the step-3 check: off, only a stored copy equal but for the three
    keys is also withdrawn; a vouch that differs in any other field is never removed."""
    expected = ["removed", "kept", "kept", "none", "removed", "removed", "kept", "kept", "kept"]
    assert probes["vouch"] == expected


# Step 5: off, the three fields are baggage. Readers ignore them; nothing clears, drops or
# chooses them.


def test_every_off_read_ignores_a_record_carrying_all_three(monkeypatch) -> None:
    from kiro_crew import execution_context, workflow_memory
    from kiro_crew.dashboard.handlers import work_grant_mcp

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    record = _recorded(selection=("slack",), granted=("github",), bare=True)
    assert (record.mcp_selection, record.mcp_granted, record.mcp_bare) == (
        ("slack",),
        ("github",),
        True,
    )
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key, **kw: record)
    monkeypatch.setattr(workflow_memory, "read_binding", lambda run: {"execution_context": {}})
    monkeypatch.setattr(execution_context, "execution_from_record", lambda payload: record)
    sel = worker_mcp_selection
    assert sel.selection_of(record) is None and sel.bare_of(record) is False
    assert sel.session_scope("dashboard:w") == (None, False)
    assert sel.starter_scope("dashboard:w") == (None, False)
    assert sel.starter_ceiling("wf:run-1:step") == (None, False)
    assert sel.gate_refusal("dashboard:w", "puppeteer") is None
    # Equality reads the other fields only, so a copy made off equals one carrying keys.
    bare = replace_fields(record, mcp_selection=None, mcp_granted=(), mcp_bare=False)
    assert record == bare and hash(record) == hash(bare)
    # The item close leaves an on run's grant where it is.
    bound: list[Any] = []
    monkeypatch.setattr(
        execution_context, "bind_session_execution", lambda *a, **k: bound.append(a)
    )
    assert work_grant_mcp._clear("dashboard:w", None) is None and bound == []


_RECAPTURE_PROBE = """
import json
import sys
from types import SimpleNamespace
from kiro_crew.cron_service.identity import cron_capture_execution, recapture_cron_template
from kiro_crew import execution_context
from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, execution_from_record

on = %r
job = SimpleNamespace(execution_context=on, agent_id="old", created_by="", member_id="")
recaptured = recapture_cron_template(job, "new-agent")
creator = execution_from_record({EXECUTION_CONTEXT_KEY: on})
execution_context.read_session_execution = lambda key, **kw: creator
captured = cron_capture_execution("dashboard:creator", "default", "", "").to_record()
print(json.dumps({"recaptured": recaptured, "captured": captured}))
"""


def test_a_cron_write_from_a_process_the_gateway_did_not_start_keeps_the_keys(probes) -> None:
    """``kirocrew cron update --agent`` and ``cron add`` run in a person's terminal, with no
    variable: the record they store keeps what the on gateway recorded."""
    out = probes["recapture"]
    for record in (out["recaptured"], out["captured"]):
        assert record["mcp_selection"] == ["slack"] and record["mcp_bare"] is True
    assert out["recaptured"]["template_id"] == "new-agent"


def test_no_off_branch_in_src_assigns_drops_or_replaces_the_fields() -> None:
    """Derived from the source: every keyword, store, delete, pop, setattr or filter of the
    four names. Each allowed site is named with why it never writes them off."""
    import ast
    from pathlib import Path

    names = {"mcp_selection", "mcp_granted", "mcp_granted_for", "mcp_bare"}
    allowed = {
        (
            "execution_context.py",
            "__post_init__",
            "call",
        ): "an item with no grant, which no writer stores",
        ("execution_context_fabric.py", "oversized_servers", "names"): "a size check, on only",
        ("execution_context.py", "execution_from_record", "keyword"): "decodes as stored",
        ("execution_context.py", "to_record", "subscript"): "omits only an empty field",
        ("execution_context.py", "derive_execution", "keyword"): "copies the parent as found",
        ("automated_mcp_scope.py", "child_selection", "keyword"): "after its off return",
        ("dashboard/chat_fork.py", "_bind_fork_execution", "keyword"): "behind selection_of",
        ("dashboard/handlers/work_grant_mcp.py", "_clear", "keyword"): "behind selection_of",
        (
            "fabric_worker_mcp_servers.py",
            "mcp_selection_for_child",
            "keyword",
        ): "behind selection_of",
        ("mcp_grant_record.py", "grant", "keyword"): "behind selection_of",
    }
    src = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    found: set[tuple[str, str, str]] = set()
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(n in text for n in names):
            continue
        tree = ast.parse(text)
        rel = path.relative_to(src).as_posix()
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                kind = ""
                if isinstance(node, ast.keyword) and node.arg in names:
                    kind = "keyword"
                elif (
                    isinstance(node, ast.Subscript)
                    and isinstance(node.ctx, (ast.Store, ast.Del))
                    and isinstance(node.slice, ast.Constant)
                    and node.slice.value in names
                ):
                    kind = "subscript"
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("pop", "__setattr__", "setdefault")
                    and any(isinstance(a, ast.Constant) and a.value in names for a in node.args)
                ):
                    kind = "call"
                elif isinstance(node, ast.Compare) and any(
                    isinstance(c, (ast.Tuple, ast.Set, ast.List))
                    and any(isinstance(e, ast.Constant) and e.value in names for e in c.elts)
                    for c in node.comparators
                ):
                    kind = "filter"
                elif (
                    isinstance(node, ast.Attribute)
                    and node.attr in names
                    and isinstance(node.ctx, ast.Store)
                ):
                    kind = "attr-store"
                elif isinstance(node, (ast.Tuple, ast.List, ast.Set)) and any(
                    isinstance(e, ast.Constant) and e.value in names for e in node.elts
                ):
                    # A loop or table over the names: the shape a clear or a drop takes.
                    kind = "names"
                if kind:
                    found.add((rel, func.name, kind))
    assert found <= set(allowed), sorted(found - set(allowed))


# The mcp-not-given row judges only servers Crew's own spec for the session declares.


@pytest.fixture
def worker_spec(tmp_path, monkeypatch):
    """A kirocrew-worker spec on disk declaring slack and jira, and a narrowed record."""
    import json

    from kiro_crew import execution_context
    from kiro_crew.config import paths

    agents = paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    spec_file = agents / "kirocrew-worker.json"

    def write(servers):
        spec = {"name": "kirocrew-worker", "tools": [f"@{n}" for n in servers]}
        spec["mcpServers"] = {n: {"command": n} for n in servers}
        # As Crew writes a spec: a new file swapped in with os.replace.
        staged = agents / ".kirocrew-worker.json.tmp"
        staged.write_text(json.dumps(spec), encoding="utf-8")
        replace_with_retry(staged, spec_file)

    write(["slack", "jira"])
    record = {"value": _recorded(selection=(), granted=())}
    monkeypatch.setattr(
        execution_context, "read_session_execution", lambda k, **kw: record["value"]
    )
    monkeypatch.setattr(worker_mcp_selection, "_grant_stands", lambda *_a: True)
    return SimpleNamespace(write=write, record=record, file=spec_file)


def _refused(server: str) -> bool:
    return worker_mcp_selection.gate_refusal("dashboard:w", server) is not None


def test_the_row_refuses_only_what_crews_spec_declares(fabric, worker_spec) -> None:
    # A harness-native server (Claude's .mcp.json, codex's config.toml): the row is silent.
    assert not _refused("github")
    # A Crew-spec server the selection does not carry: refused, on the fabric only.
    assert _refused("slack") is fabric
    # A Crew managed server that is not always kept is still Crew's.
    assert _refused("kirocrew-dashboard") is fabric
    # Always kept, named and granted servers pass.
    assert not _refused("kirocrew-work")
    worker_spec.record["value"] = _recorded(selection=("slack",), granted=("jira",))
    assert not _refused("slack") and not _refused("jira") and not _refused("github")


def test_a_native_server_named_like_a_withheld_crew_one_is_refused(worker_spec, monkeypatch):
    """The row has names only: a harness's own ``slack`` with the same name as the Crew
    spec's ``slack`` that the selection withholds reads as Crew's, and is refused."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert _refused("slack") and _refused("Slack")


def test_a_server_added_to_the_spec_mid_session_is_known_at_the_next_call(
    worker_spec, monkeypatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    folder = worker_spec.file.parent
    # The swap moves the folder's mtime; set here, so no filesystem's tick decides it.
    first, second = 1_700_000_000 * 10**9, 1_700_000_005 * 10**9
    os.utime(folder, ns=(first, first))
    assert not _refused("github")
    worker_spec.write(["slack", "jira", "github"])
    os.utime(folder, ns=(second, second))
    assert folder.stat().st_mtime_ns == second != first
    assert _refused("github")


def test_the_floor_forgets_the_declared_servers_between_tests():
    """The suite floor empties ``_declared`` around each test, so the next file starts cold."""
    from conftest_resets_mcp import _reset_declared_mcp_servers

    import conftest

    assert conftest._reset_declared_mcp_servers is _reset_declared_mcp_servers
    worker_mcp_selection._declared("kirocrew-worker", "/no-such-agents-folder", 1)
    assert worker_mcp_selection._declared.cache_info().currsize == 1
    guard = _reset_declared_mcp_servers()
    next(guard)
    assert worker_mcp_selection._declared.cache_info().currsize == 0
    worker_mcp_selection._declared("kirocrew-worker", "/no-such-agents-folder", 2)
    with pytest.raises(StopIteration):
        next(guard)
    assert worker_mcp_selection._declared.cache_info().currsize == 0


def _bound(key: str, agent: str) -> None:
    """A real narrowed record for *key*: selection ``()``, nothing granted."""
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution

    record = ExecutionContext(None, MemoryStoreRef("default"), "template", agent, mcp_selection=())
    bind_session_execution(key, record)


def _spec_at(folder, agent: str, servers) -> None:
    import json

    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": agent, "mcpServers": {n: {"command": n} for n in servers}}
    (folder / f"{agent}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("backend", ["claude", "codex", "pi"])
def test_a_bots_worker_keeps_every_server_judged(backend, monkeypatch) -> None:
    """A Bot's worker runs its per-session kit, which the row cannot read, and its harness
    mounts nothing of its own on any backend (codex disables config.toml, pi loads no
    mcp.json, claude is strict). So a server its kit added, here ``jira``, is refused
    as before and never read as native. The record carries no backend; the
    three ids name the three harnesses this one record runs on."""
    from kiro_crew.config import paths
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    # The shared base kit the by-name read resolves: Crew's five servers, no jira.
    _spec_at(paths.spec_dir_for(MATE_WORKER_AGENT), MATE_WORKER_AGENT, ["kirocrew-core"])
    # A stray file of that name in the user folder is not the kit either.
    _spec_at(paths.kiro_agents_dir(), MATE_WORKER_AGENT, ["kirocrew-core"])
    _spec_at(paths.kiro_agents_dir(), "kirocrew-worker", [])
    key = f"chat-bot-worker-{backend}"
    _bound(key, MATE_WORKER_AGENT)
    assert worker_mcp_selection.gate_refusal(key, "jira")
    assert worker_mcp_selection.gate_refusal(key, "github-native")
    assert worker_mcp_selection.gate_refusal(key, "kirocrew-core") is None


def test_a_checkout_agent_keeps_every_server_judged(monkeypatch) -> None:
    """``kirocrew`` (a step's, a cron fire's and a sub-agent's default) may run from a
    trusted checkout's spec the row cannot find: the hooks give it no work dir. So a
    server outside the user-level spec is refused as before, not read as native."""
    from kiro_crew.config import paths

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _spec_at(paths.kiro_agents_dir(), "kirocrew", ["slack"])
    _bound("chat-step-kirocrew", "kirocrew")
    assert worker_mcp_selection.gate_refusal("chat-step-kirocrew", "jira")
    assert worker_mcp_selection.gate_refusal("chat-step-kirocrew", "slack")


def test_a_derived_spec_with_no_server_object_keeps_every_server_judged(monkeypatch) -> None:
    import json

    from kiro_crew.config import paths

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    folder = paths.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": "kirocrew-worker", "mcpServers": ["github"]}
    (folder / "kirocrew-worker.json").write_text(json.dumps(spec), encoding="utf-8")
    _bound("chat-worker-no-servers", "kirocrew-worker")
    assert worker_mcp_selection.gate_refusal("chat-worker-no-servers", "github")

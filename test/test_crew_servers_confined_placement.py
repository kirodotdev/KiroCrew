"""A confined session places Kiro Crew's own servers as main does.

Each of Crew's servers is on exactly one side of a session's MCP array: a stub
element it injects, or its spec's own declaration. A session confined beyond the
``standard`` tier (the per-chat mark, or its runtime's own tier) whose routing does
not name ``kirocrew-core`` keeps them on the spec side, so its own engine starts them
inside its sandbox (``mcp_gateway.crew_placement.crew_spec_side``). Every other
session keeps this line's sharing default.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name

from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config import integration_sections as sections
from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER
from kiro_crew.config.section_builders import _build_mcp_gateway_config
from kiro_crew.mcp_gateway import crew_placement
from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CREW = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
USER = "time"
OVERLAY_CREW = (MANAGED_STUB_LEADER, "kirocrew-cron", "kirocrew-guide", "kirocrew-mate")

#: (label, stored mcp_gateway section, confined, Crew names on the spec side)
CASES = [
    ("confined-default", {"stub_servers": [], "stub_overrides": {}}, True, CREW),
    ("confined-roster", {"stub_servers": [MANAGED_STUB_LEADER]}, True, frozenset()),
    ("confined-override", {"stub_overrides": {MANAGED_STUB_LEADER: True}}, True, frozenset()),
    ("unconfined-default", {"stub_servers": [], "stub_overrides": {}}, False, frozenset()),
    # The review's probe: a roster naming one follower keeps it a stub, as on main.
    (
        "confined-follower-probe",
        {"stub_servers": ["kirocrew-cron"]},
        True,
        CREW - {"kirocrew-cron"},
    ),
]

L, F, G = MANAGED_STUB_LEADER, "kirocrew-cron", "kirocrew-guide"
ROSTERS = {"empty": [], "leader": [L], "follower": [F], "leader+follower": [L, F]}
OVERRIDES = {
    "none": {},
    "follower-on": {G: True},
    "follower-off": {G: False},
    "leader-on": {L: True},
}
#: What main cd43cbf1728 stubs of Crew's own servers, written out by hand: the leader
#: named (roster or override) stubs it and every follower, less a follower turned off;
#: otherwise only the names the roster or an override turns on.
MAIN_STUBS = {
    ("empty", "none"): set(),
    ("empty", "follower-on"): {G},
    ("empty", "follower-off"): set(),
    ("empty", "leader-on"): set(CREW),
    ("leader", "none"): set(CREW),
    ("leader", "follower-on"): set(CREW),
    ("leader", "follower-off"): set(CREW) - {G},
    ("leader", "leader-on"): set(CREW),
    ("follower", "none"): {F},
    ("follower", "follower-on"): {F, G},
    ("follower", "follower-off"): {F},
    ("follower", "leader-on"): set(CREW),
    ("leader+follower", "none"): set(CREW),
    ("leader+follower", "follower-on"): set(CREW),
    ("leader+follower", "follower-off"): set(CREW) - {G},
    ("leader+follower", "leader-on"): set(CREW),
}
for (roster, override), stubbed in MAIN_STUBS.items():
    section = {"stub_servers": list(ROSTERS[roster]), "stub_overrides": dict(OVERRIDES[override])}
    CASES.append((f"main-{roster}-{override}", section, True, CREW - frozenset(stubbed)))
    CASES.append((f"unconfined-{roster}-{override}", section, False, frozenset()))
IDS = [c[0] for c in CASES]


def _stub(name: str) -> dict[str, Any]:
    args = ["-m", "kiro_crew.mcp_gateway.stub", "--server", name]
    return {"name": name, "command": sys.executable, "args": args}


def _overlay_stubs() -> list[dict[str, Any]]:
    return [_stub(n) for n in (*OVERLAY_CREW, USER)]


def _names(entries: Any) -> frozenset[str]:
    return frozenset(e["name"] for e in entries if isinstance(e, dict) and e.get("name"))


@pytest.fixture
def stored(monkeypatch):
    """Serve *section* as the live config's ``mcp_gateway``."""
    from kiro_crew.config import live

    def _use(section: dict) -> None:
        cfg = SimpleNamespace(mcp_gateway=_build_mcp_gateway_config(dict(section)))
        monkeypatch.setattr(live, "snapshot", lambda: cfg)

    return _use


def _holder(confined: bool, **attrs: Any) -> SimpleNamespace:
    env = {PER_CHAT_ENV: "1"} if confined else {}
    return SimpleNamespace(_acp_backend=ACP_BACKEND_KAS, _extra_env=env, _sandbox_mode="", **attrs)


# -- the rule ---------------------------------------------------------------


@pytest.mark.parametrize("roster", [[], [MANAGED_STUB_LEADER], ["other"]])
@pytest.mark.parametrize("override", [None, True, False])
@pytest.mark.parametrize("enabled", [None, True, False])
def test_the_sharing_default_is_unchanged_for_the_stub_base(roster, override, enabled):
    data: dict[str, Any] = {"stub_servers": list(roster)}
    if override is not None:
        data["stub_overrides"] = {MANAGED_STUB_LEADER: override}
    if enabled is not None:
        data["enabled"] = enabled
    sharing = True if enabled is None else enabled
    stubbed = data.get("stub_overrides", {}).get(
        MANAGED_STUB_LEADER, MANAGED_STUB_LEADER in roster or sharing
    )
    base = sections._resolve_stub_base(data)
    assert (MANAGED_STUB_LEADER in base) is bool(stubbed or MANAGED_STUB_LEADER in roster)
    assert (set(MANAGED_STUB_FOLLOWERS) <= set(base)) is bool(stubbed)


def test_the_broker_adopts_a_stub_change_with_the_sharing_default(cfg_file):
    """A stub change the broker adopts with the fabric on: the configured names plus Crew's own."""
    import asyncio
    import json

    from test_mcp_broker_torn_config import _orch, _share

    from kiro_crew.config.loader import KiroCrewConfig

    cfg_file.write_text(json.dumps({"mcp_gateway": {"stub_servers": ["alpha-mcp"]}}))
    orch = _orch(KiroCrewConfig.load())
    cfg_file.write_text(json.dumps({"mcp_gateway": {"stub_servers": ["alpha-mcp", "beta-mcp"]}}))
    assert asyncio.run(_share(orch))["stub_servers"] == sorted({"alpha-mcp", "beta-mcp"} | CREW)


@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
def test_the_rule(label, section, confined, spec_side):
    gateway = _build_mcp_gateway_config(dict(section))
    assert crew_placement.crew_spec_side(gateway, confined) == spec_side
    stubs = _overlay_stubs()
    assert _names(crew_placement.drop_crew_spec_side(stubs, spec_side)) == _names(stubs) - spec_side
    assert crew_placement.drop_crew_spec_side(_names(stubs), spec_side) == _names(stubs) - spec_side
    if not spec_side:
        assert crew_placement.drop_crew_spec_side(stubs, spec_side) is stubs


@pytest.mark.parametrize(
    ("cwd_use", "spec_side"),
    [({F: "uses_cwd"}, frozenset({F})), ({L: "uses_cwd"}, frozenset({L}))],
    ids=["follower-uses-cwd", "leader-uses-cwd"],
)
def test_a_server_kept_per_chat_for_its_folder_is_on_the_spec_side(cwd_use, spec_side):
    """Main never routes a server answered ``uses_cwd``, so a confined session keeps it
    in its spec even with the leader named; an unconfined one keeps none there."""
    gateway = _build_mcp_gateway_config({"stub_servers": [L], "cwd_use": dict(cwd_use)})
    assert crew_placement.crew_spec_side(gateway, True) == spec_side
    assert crew_placement.crew_spec_side(gateway, False) == frozenset()


@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
def test_one_reading_per_holder(stored, label, section, confined, spec_side):
    stored(section)
    assert crew_placement.crew_spec_side_of(_holder(confined)) == spec_side


def test_a_runtime_confined_by_its_own_tier_with_no_mark_counts(stored, monkeypatch):
    stored({"stub_servers": []})
    seen: list[tuple[str, str]] = []

    def confined(backend: str, mode: str) -> bool:
        seen.append((backend, mode))
        return mode == "strict"

    monkeypatch.setattr(crew_placement, "runtime_confined", confined)
    runtime = _holder(False, _spawn_sandbox_tier="strict")
    assert crew_placement.crew_spec_side_of(runtime) == CREW
    assert seen == [(ACP_BACKEND_KAS, "strict")]


# -- KAS runtime: session/load (reload of a hibernated session) and session/new --


def _runtime(tmp_path, confined: bool):
    from unittest.mock import MagicMock

    from kiro_crew.acp.runtime import AcpRuntime

    env = {PER_CHAT_ENV: "1"} if confined else {}
    rt = AcpRuntime(
        work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS, extra_env=env
    )
    proc = MagicMock()
    proc.returncode = None
    rt._process = proc
    rt._pid = None
    rt._initialized = True
    rt._can_load_session = True
    return rt


def _drive(rt, monkeypatch) -> tuple[list[tuple[str, dict]], list[dict]]:
    from kiro_crew.acp import runtime as runtime_facade
    from kiro_crew.acp import runtime_session_create, runtime_session_load
    from kiro_crew.acp.harness import SessionExtras

    def pooled(*_a, **_k):
        return _overlay_stubs(), None, (), ()

    for mod in (runtime_facade, runtime_session_create, runtime_session_load):
        monkeypatch.setattr(mod, "_pooled_session_servers_and_ref_spec", pooled, raising=False)
    sent: list[tuple[str, dict]] = []
    handed: list[dict] = []

    async def wire(method, params, timeout=None, **_kw):
        sent.append((method, params))
        modes = {"currentModeId": "a", "availableModes": [{"id": "a"}]}
        return {"sessionId": "s-1", "modes": modes, "models": []}

    async def agents(agent, **kw):
        handed.append(kw)
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": []}])

    async def no_wait(*_a, **_k):
        return None

    monkeypatch.setattr(rt, "_send_and_await", wire)
    monkeypatch.setattr(rt, "_kas_custom_agents", agents)
    monkeypatch.setattr(rt, "_wait_managed_mcp", no_wait)
    return sent, handed


def _assert_projection_told(kwargs: dict, spec_side: frozenset[str]) -> None:
    """The projection withholds exactly the stubs injected: their names, when Crew's
    own servers stay in the spec; otherwise nothing is handed and it asks the overlay
    as before."""
    if spec_side:
        assert kwargs["worker_stub_names"] == _names(_overlay_stubs()) - spec_side
    else:
        assert "worker_stub_names" not in kwargs


def _session_array(sent, method: str) -> frozenset[str]:
    params = next(p for m, p in sent if m == method)
    return _names(params.get("mcpServers") or [])


#: The person's chat, a sub-agent on its runtime, and a worker it dispatched.
KEYS = ["dashboard:chat-1", "subagent:dashboard:chat-1:t-1", "dashboard:worker-w-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
async def test_a_kas_reload_puts_each_crew_server_on_one_side(
    tmp_path, monkeypatch, stored, label, section, confined, spec_side, key
):
    from kiro_crew.acp.types import METHOD_SESSION_LOAD

    stored(section)
    rt = _runtime(tmp_path, confined)
    sent, handed = _drive(rt, monkeypatch)
    await rt.load_session("", "s-1", cwd=str(tmp_path), agent="a", session_key=key)
    injected = _session_array(sent, METHOD_SESSION_LOAD) & CREW
    assert injected == frozenset(OVERLAY_CREW) - spec_side
    _assert_projection_told(handed[0], spec_side)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
async def test_a_kas_start_puts_each_crew_server_on_one_side(
    tmp_path, monkeypatch, stored, label, section, confined, spec_side, key
):
    from kiro_crew.acp.types import METHOD_SESSION_NEW

    stored(section)
    rt = _runtime(tmp_path, confined)
    sent, handed = _drive(rt, monkeypatch)
    await rt.create_session(cwd=str(tmp_path), agent="a", session_key=key)
    injected = _session_array(sent, METHOD_SESSION_NEW) & CREW
    assert injected == frozenset(OVERLAY_CREW) - spec_side
    _assert_projection_told(handed[0], spec_side)


# -- KAS projection ----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
async def test_the_kas_projection_withholds_exactly_what_is_injected(
    tmp_path, monkeypatch, label, section, confined, spec_side
):
    import json

    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import kas_agents as kas_agents_mod
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mcp_gateway import session_servers

    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: tmp_path / "no-mates")
    overlay = _names(_overlay_stubs())
    monkeypatch.setattr(session_servers, "injection_server_names", lambda o, a, **kw: overlay)
    (tmp_path / "a.json").write_text(json.dumps({"name": "a", "prompt": "p", "tools": []}))
    subtracted: list[frozenset[str]] = []

    def build(d, a, spec, *, stub_server_names, member_dispatch, **_kw):
        subtracted.append(frozenset(stub_server_names))
        return [{"name": a}]

    monkeypatch.setattr(kas_agents_mod, "build_kas_custom_agents", build)
    injected = _names(crew_placement.drop_crew_spec_side(_overlay_stubs(), spec_side))
    handed = {"worker_stub_names": injected} if spec_side else {}
    await harness_for("kas").session_extras("a", work_dir=str(tmp_path), **handed)
    assert subtracted == [injected]


# -- the engine starts a spec-side Crew server from the spec's own declaration --


def test_a_spec_side_crew_server_is_launched_from_the_spec(monkeypatch):
    from kiro_crew.acp.kas_agents_session_hoist import hoist_servers_for_session
    from kiro_crew.acp.kas_managed_entries import resolve_managed_entries
    from kiro_crew.agent import managed_mcp_spec_entry

    declared = managed_mcp_spec_entry(MANAGED_STUB_LEADER, include_opt_in=True)
    assert declared and declared.get("command")
    agents = [{"id": "a", "mcpServers": {MANAGED_STUB_LEADER: dict(declared)}}]
    stubs = crew_placement.drop_crew_spec_side(_overlay_stubs(), CREW)
    managed = resolve_managed_entries(agents, "a")
    _agents, array = hoist_servers_for_session(agents, "a", stubs, "tok", managed_entries=managed)
    [core] = [e for e in array if e.get("name") == MANAGED_STUB_LEADER]
    assert core["command"] == declared["command"]
    assert list(core.get("args") or []) == list(declared.get("args") or [])
    assert "kiro_crew.mcp_gateway.stub" not in list(core.get("args") or [])


# -- mirrored host (codex, claude) ------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
async def test_a_mirror_injects_and_withholds_the_same_crew_names(
    tmp_path, monkeypatch, stored, label, section, confined, spec_side
):
    from kiro_crew.acp import runtime as runtime_facade
    from kiro_crew.acp import runtime_session_setup as setup_mod

    stored(section)
    seen: dict[str, Any] = {}

    class _Mirror:
        def session_projection(self, agent, *, stub_server_names, stub_elements, **_kw):
            seen["withheld"] = frozenset(stub_server_names)
            seen["injected"] = _names(stub_elements)
            raise RuntimeError("stop here")

    # Through the facade: these names are bound by more than one owner.
    monkeypatch.setattr(runtime_facade, "mirror_for", lambda backend: _Mirror())
    monkeypatch.setattr(
        runtime_facade, "injection_server_names", lambda *a, **k: _names(_overlay_stubs())
    )
    monkeypatch.setattr(runtime_facade, "pooled_session_servers", lambda *a, **k: _overlay_stubs())

    async def own(stubs, key, work_dir):
        return stubs, "tok"

    runtime = _holder(confined, acp_backend="codex", _agent="a", _mcp_gateway_overlay="/o")
    runtime._acp_backend = "codex"
    runtime._own_stub_session = own
    with pytest.raises(RuntimeError, match="stop here"):
        await setup_mod._mirrored_session_mcp(
            runtime, "a", work_dir=tmp_path, session_key="dashboard:a", channel_id=""
        )
    assert seen["injected"] & CREW == frozenset(OVERLAY_CREW) - spec_side
    assert seen["withheld"] & CREW == seen["injected"] & CREW


# -- AcpClient ----------------------------------------------------------------


@pytest.mark.parametrize(("label", "section", "confined", "spec_side"), CASES, ids=IDS)
def test_a_client_injects_and_withholds_the_same_crew_names(
    monkeypatch, stored, label, section, confined, spec_side
):
    _client_halves(monkeypatch, stored, section, section, confined, spec_side)


@pytest.mark.parametrize(
    ("first", "then"),
    [({"stub_servers": []}, {"stub_servers": [L]}), ({"stub_servers": [L]}, {"stub_servers": []})],
    ids=["named-later", "unnamed-later"],
)
def test_a_client_assembly_reads_the_roster_once_for_both_halves(monkeypatch, stored, first, then):
    """The roster changes between the withheld half and the injected half of one
    assembly; both still take the first read."""
    gateway = _build_mcp_gateway_config(dict(first))
    expected = crew_placement.crew_spec_side(gateway, True)
    _client_halves(monkeypatch, stored, first, then, True, expected)


def _client_halves(monkeypatch, stored, section, then, confined, spec_side):
    from kiro_crew.acp import client as client_facade
    from kiro_crew.acp import client_mcp_array as array_mod

    stored(section)
    # Through the facade: these names are bound by more than one owner.
    monkeypatch.setattr(client_facade, "pooled_session_servers", lambda *a, **k: _overlay_stubs())
    monkeypatch.setattr(
        client_facade, "injection_server_names", lambda *a, **k: _names(_overlay_stubs())
    )
    monkeypatch.setattr(client_facade, "mirror_for", lambda backend: None)
    monkeypatch.setattr(array_mod, "_with_own_ipc_pickups", lambda client, servers: servers)
    monkeypatch.setattr(array_mod, "_record_bot_chat_mounts", lambda client, servers: None)
    withheld: list[frozenset[str]] = []
    client = _holder(
        confined,
        backend="kiro",
        _agent="a",
        _mcp_gateway_overlay="/o",
        _work_dir=None,
        _channel_id=None,
        _session_key="dashboard:a",
        _stub_session_token="tok",
    )
    client._acp_backend = ""
    client._mirrorless_member_mounts = lambda stubbed: withheld.append(frozenset(stubbed)) or []
    array_mod._resolve_session_mcp_servers(client)
    stored(then)
    injected = _names(array_mod._pooled_broker_stubs(client)) & CREW
    assert injected == frozenset(OVERLAY_CREW) - spec_side
    assert withheld[0] & CREW == injected

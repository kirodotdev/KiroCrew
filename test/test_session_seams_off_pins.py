"""With the Runtime Fabric off, the session seams answer as main 41b3bb88f3c.

Each pin drives one seam with the switch off and compares what it returns with a run of
main on the same input (the literal under ``# B=41b3bb88f3c value:``). Where the seam's
on branch only loads the fabric's own module, the pin also asserts that module stays
unloaded: main has no such module, so a call that loads it is not main's.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from crew_log_drain import assert_drained
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree as session_tree_mod
from kiro_crew.dashboard import session_control as sc

_CREATE_FABRIC = "kiro_crew.dashboard.session_control_parts.session_create_fabric"


def _unload(monkeypatch, name: str) -> None:
    """Drop *name* from this process for the test, so that a call loading it shows."""
    parent, _, leaf = name.rpartition(".")
    monkeypatch.delitem(sys.modules, name, raising=False)
    if parent in sys.modules:
        monkeypatch.delattr(sys.modules[parent], leaf, raising=False)


def _loaded(name: str) -> bool:
    return name in sys.modules


def _fork_caller(state):
    caller = _slot(state, "chat-1")
    caller.agent = "researcher"
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    return caller


def test_off_a_per_unit_spawn_cut_reads_as_main(tmp_path, monkeypatch):
    """``SessionTree._records_with_fault``: main folds a spawn cut into the scan's fault."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    monkeypatch.setattr(session_tree_mod, "SPAWNED_PER_UNIT_CAP", 4)
    emit.on_session_opened("sid-c", agent="k", slot="chat-c", model="m", cwd="/w", owner="o")
    for i in range(10):
        emit.on_session_spawned("sid-c", creator_slot="chat-c", child_slot=f"chat-n{i}")
    assert_drained()
    tree = session_tree_mod.SessionTree()
    reading = tree.reading(with_edges=True)
    got = [
        reading.incomplete,
        bool(getattr(reading, "spawns_only", False)),
        bool(getattr(tree, "spare_evicted", False)),
    ]
    emit.reset_caches()
    # B=41b3bb88f3c value: [reading.incomplete, spawns_only, spare_evicted]
    assert got == [True, False, False]


def test_off_the_tree_parent_reads_as_main(monkeypatch):
    """``session_tree._slot_tree_parent``: main's reader, no fabric module."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _unload(monkeypatch, _CREATE_FABRIC)
    got = list(sc._slot_tree_parent("chat-x")[:2])
    # B=41b3bb88f3c value: sc._slot_tree_parent("chat-x")[:2] (crew log off)
    assert got == [False, ""]
    assert not _loaded(_CREATE_FABRIC)


def test_off_a_fork_runs_mains_caps_bind_and_recheck(tmp_path, monkeypatch):
    """``fork_session``, its ``_recheck`` and ``chat_fork._bind_fork_execution``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    caller = _fork_caller(state)
    _agent_resolves(monkeypatch, "default")
    _unload(monkeypatch, _CREATE_FABRIC)
    try:
        selection = importlib.import_module("kiro_crew.worker_mcp_selection")
    except ImportError:  # main has no such module
        selection = None
    if selection is not None:

        def _asked(*_a, **_k):
            raise AssertionError("off, a fork asks no MCP selection")

        for name in ("selection_of", "arriving_as_child_of"):
            monkeypatch.setattr(selection, name, _asked)
    result = asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))
    got = sorted(k for k in result if k != "target")
    # B=41b3bb88f3c value: sorted(fork_session reply keys, "target" aside)
    assert got == ["folder_id", "messages", "ok", "source", "title"]
    assert not _loaded(_CREATE_FABRIC)


def _create_req(state, caller, body):
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/session-control/create", app=app, headers={"X-Session-Key": _key(caller)}
    )
    req["internal_auth"] = True
    req["peer_verified"] = True

    async def _json():
        return body

    req.json = _json  # type: ignore[method-assign]
    return req


def test_off_the_create_route_runs_mains_lines(tmp_path, monkeypatch):
    """``handlers.session_control._create``: no ``mcp_servers`` check, no ledger exemption."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.handlers import session_control as handlers_sc

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _agent_resolves(monkeypatch, "default")
    monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: {"@kirocrew-dashboard/session_create"}
    )
    _unload(monkeypatch, _CREATE_FABRIC)
    body = {"title": "t", "mcp_servers": ["x"], "ledger_item_id": "it_1", "dry_run": True}
    resp = asyncio.run(handlers_sc.api_session_control_create(_create_req(state, caller, body)))
    got = [resp.status, json.loads(resp.text).get("code", "")]
    # B=41b3bb88f3c value: [status, code] of this dry-run create
    assert got == [200, ""]
    assert not _loaded(_CREATE_FABRIC)


def test_off_a_revive_runs_mains_caps(tmp_path, monkeypatch):
    """``revive_session`` with ``_containment`` and ``_final_check``: main's caps."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from session_control_revive_helpers import _archive, _revive
    from session_control_revive_helpers import _slot as _revive_slot

    state = _make_state(tmp_path)
    caller = _revive_slot(state, "chat-caller")
    peer = _revive_slot(state, "chat-peer")
    key = _archive(state, caller, peer)
    _unload(monkeypatch, _CREATE_FABRIC)
    result = _revive(state, caller, key)
    got = sorted(result)
    # B=41b3bb88f3c value: sorted(revive reply keys)
    assert got == ["filed", "folder_id", "messages", "ok", "target", "title"]
    assert not _loaded(_CREATE_FABRIC)


def test_off_binding_the_crew_log_publisher_loads_no_coalescer(monkeypatch):
    """``CrewLogPublisher.bind``: main rearms its own timers only."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.handlers import crew_log as routes

    class _State:
        pass

    async def _bind():
        publisher = routes.CrewLogPublisher(_State())
        publisher.bind(asyncio.get_running_loop())
        return sorted(k for k, v in vars(publisher).items() if v is True)

    name = "kiro_crew.dashboard.handlers.crew_work_fabric"
    _unload(monkeypatch, name)
    got = asyncio.run(_bind())
    # B=41b3bb88f3c value: the flags bind leaves set
    assert got == []
    assert not _loaded(name)


def test_off_the_idle_sweep_counts_every_tab_at_the_high_water(tmp_path, monkeypatch):
    """``slot_retention.sweep_idle_slots``: main's mark counts every tab."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import slot_retention

    state = _make_state(tmp_path)
    for i in range(3):
        _slot(state, f"chat-{i}")
    monkeypatch.setattr(slot_retention, "SWEEP_HIGH_WATER", 2)
    name = "kiro_crew.dashboard.slot_retention_fabric"
    _unload(monkeypatch, name)
    got = asyncio.run(slot_retention.sweep_idle_slots(state, 1))
    # B=41b3bb88f3c value: sweep_idle_slots(state, 1) on three fresh tabs
    assert got == []
    assert not _loaded(name)


def test_off_the_fork_route_judges_mains_live_cap(tmp_path, monkeypatch):
    """``chat_fork.api_chat_slot_fork``: main's live count, no fabric module."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("forkable")
    slot.append("user", "hello", "msg msg-u")
    slot.append("assistant", "hi", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    _unload(monkeypatch, _CREATE_FABRIC)

    async def _fork():
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/forkable/fork", json={})
            return resp.status, sorted(await resp.json())

    status, keys = asyncio.run(_fork())
    # B=41b3bb88f3c value: [status, sorted reply keys] of this fork
    assert [status, keys] == [
        200,
        [
            "direction",
            "folder_id",
            "key",
            "memory_mode",
            "messages",
            "ok",
            "pinned",
            "prompt",
            "title",
        ],
    ]
    assert not _loaded(_CREATE_FABRIC)


def _tree_parent_calls(monkeypatch, *modules) -> list[tuple]:
    """Record every call of main's ``_slot_tree_parent`` through *modules*; make the
    fabric's reader refuse to run. The recorder answers "tree not known"."""
    calls: list[tuple] = []

    def _main(*args):
        calls.append(args)
        return False, "", {}

    for module in modules:
        monkeypatch.setattr(module, "_slot_tree_parent", _main)
    try:
        fab = importlib.import_module(_CREATE_FABRIC)
    except ImportError:  # main has no such module
        fab = None
    if fab is not None:

        def _fabric(*_a):
            raise AssertionError("off, the tree is read with main's one-argument reader")

        monkeypatch.setattr(fab, "slot_tree_parent", _fabric)
    return calls


def test_off_a_handoff_reads_the_tree_with_mains_call(monkeypatch):
    """``session_handoff._move_tree_edge``: main's ``_slot_tree_parent(slot.key)``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from types import SimpleNamespace

    from kiro_crew.dashboard.session_control_parts import session_handoff

    calls = _tree_parent_calls(monkeypatch, session_handoff)
    monkeypatch.setattr(emit, "enabled", lambda: True)
    monkeypatch.setattr(session_handoff, "_live_sid_of", lambda _state, key: f"sid-{key}")
    moved = asyncio.run(
        session_handoff._move_tree_edge(object(), SimpleNamespace(key="chat-w"), "chat-to")
    )
    # B=41b3bb88f3c value: [moved, calls] of this handoff edge move
    assert [moved, calls] == [False, [("chat-w",)]]


def test_off_an_adoption_reads_the_tree_with_mains_call(tmp_path, monkeypatch):
    """``session_tree.adopt_target``: main's ``_slot_tree_parent(slot.key)``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import test_session_control_tree as tree_helpers

    from kiro_crew.crew_log import session_tree_projection as stp
    from kiro_crew.dashboard.session_control_parts import session_tree

    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    monkeypatch.setattr(
        emit,
        "slot_previous_store",
        lambda slot: tree_helpers._STORE_HEADS.get(slot, ("", True, True)),
    )
    stp.reset_for_tests()
    stp.projection().ensure_seeded()
    state = _make_state(tmp_path)
    caller = tree_helpers._live(state, _slot(state, "chat-1"), "sid-caller")
    tree_helpers._live(state, _slot(state, "chat-2"), "sid-target")
    calls = _tree_parent_calls(monkeypatch, session_tree)
    try:
        asyncio.run(sc.adopt_target(state, caller_session_key=_key(caller), target="chat-2"))
        code = ""
    except sc.SessionControlError as exc:
        code = exc.code
    finally:
        stp.reset_for_tests()
        tree_helpers._SIDS.clear()
        tree_helpers._STORE_HEADS.clear()
        sc._tree_pending_slots.clear()
        sc._tree_pending_edges.clear()
    # B=41b3bb88f3c value: [refusal code, calls] of this adoption
    assert [code, calls] == ["tree_not_ready", [("chat-2",)]]

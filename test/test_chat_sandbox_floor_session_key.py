"""Durable floor restoration at session allocation, and the links a floor refuses."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from unittest.mock import Mock

import pytest
from chat_test_helpers import _make_state
from sandbox_floor_helpers import session_manager, share_store, started_tier
from test_workflows_private_outputs import State
from test_workflows_private_outputs import world as _world

from conftest import requires_symlinks
from kiro_crew import chat_sandbox_floor
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.testing.wait import async_wait_until, await_until

world = _world


def test_a_scratch_cwd_is_judged_by_its_chats_floor(tmp_path, monkeypatch):
    from kiro_crew import agent_scratch, platform_compat, sandbox_tiers
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_allocation_parts.scratch_cwd import _stored_cwd_is_hidden_scratch

    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "off"
    cfg.agent.harness_sandbox = {}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(sandbox_tiers, "_clamp_sandbox_mode", lambda mode: mode)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    root = tmp_path / "scratch"
    cwd = root / "earlier"
    cwd.mkdir(parents=True)
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: root)
    key = "dashboard:floor-cwd"
    chat_sandbox_floor.note_floor(key, "strict")

    assert _stored_cwd_is_hidden_scratch(str(cwd), None, key, None)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), root, key, None)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), None, "dashboard:other", None)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), None, key, None)


@pytest.mark.asyncio
async def test_a_runtime_scratch_cwd_uses_its_launch_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.launch import LaunchRequest
    from kiro_crew.acp.launch_child_stop import _leave_a_refused_scratch_cwd
    from kiro_crew.platform.interfaces import SpawnIdentity
    from kiro_crew.session_allocation_parts import scratch_cwd

    seen = []

    def hidden(cwd, shared, session_key, backend):
        seen.append(session_key)
        return False

    monkeypatch.setattr(scratch_cwd, "_stored_cwd_is_hidden_scratch", hidden)
    key = "dashboard:floor-cwd"
    request = LaunchRequest(
        argv=[],
        backend="kas",
        sandbox_mode="strict",
        extra_env={},
        scratch_label="runtime",
        env_before_scrub=AsyncMock(),
        identity=SpawnIdentity(session_key=key),
    )

    async def hop(fn):
        return fn()

    await _leave_a_refused_scratch_cwd(
        SimpleNamespace(_work_dir=tmp_path), request, tmp_path, hop, None
    )
    assert seen == [key]


async def _raise_floor(key):
    """What a creating ``open`` does to a key whose start is still in flight."""
    await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")
    chat_sandbox_floor.note_floor(key, "strict")


async def _strict_record(state, key):
    await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [False, True])
@pytest.mark.parametrize("link", ["cron:changed", ""])
async def test_a_restart_restores_a_floored_chat_without_an_edited_link(
    tmp_path, monkeypatch, link, damaged
):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "dashboard:floor-linked"
    await _strict_record(state, key)
    if damaged:
        chat_sandbox_floor.floor_path(key).write_text("{not json")
    line = {"app": "floor", "linked_session_key": link, "sandbox_floor": "standard"}
    await asyncio.to_thread(state.conversation_log.update_metadata, key, line)
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, key)
    chosen = codec.Restore(name="floor-linked")
    slot = state.get_or_create_slot("floor-linked", **codec.slot_args(meta, chosen))
    codec.apply(state, slot, meta, chosen)
    assert effective_session_key(slot) == key
    await _starts_at_its_floor(key, damaged)


async def _starts_at_its_floor(key, damaged):
    """No turn starts under a damaged record, so there is none to steer either."""
    if damaged:
        with pytest.raises(UnknownMemoryStore, match="the session was not started"):
            await started_tier(key)
    else:
        assert await started_tier(key) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ["readable", "damaged", "none", "cannot-tell"])
@pytest.mark.parametrize("floored", ["own", "target"])
async def test_a_reopened_chat_takes_no_link_where_either_side_has_a_floor(
    tmp_path, monkeypatch, floored, record
):
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    own, target = "dashboard:floor-reopened", "dashboard:floor-other"
    holder = own if floored == "own" else target
    if record in ("readable", "damaged"):
        await _strict_record(state, holder)
    if record == "damaged":
        chat_sandbox_floor.floor_path(holder).write_text("{not json")
    if record == "cannot-tell":
        closed = Mock(side_effect=PermissionError("the record folder may not be searched"))
        monkeypatch.setattr(chat_sandbox_floor, "present", closed)
    on_loop = _looks_on_the_loop(monkeypatch)
    log = state.conversation_log
    await asyncio.to_thread(log.append, own, "user", "saved")
    line = {"linked_session_key": target, "folder_id": "fldr00000001"}
    await asyncio.to_thread(log.update_metadata, own, line)
    state._folders.append({"id": "fldr00000001", "name": "Hidden", "order": 0, "hidden": True})
    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post("/api/chat/slots/floor-reopened/resume", json={"key": own})
        if record == "cannot-tell":  # it stays closed, and an ordinary chat keeps its link
            assert resp.status == 500 and not state._slots and state._folders[0]["hidden"]
            assert log.get_metadata(own)["linked_session_key"] == target
            return
        assert resp.status == 200
    assert on_loop == [False] * len(on_loop) and on_loop
    slot = state._slots["floor-reopened"]
    linked = record == "none"  # a chat with no floor on either side keeps its link
    assert effective_session_key(slot) == (target if linked else own)
    assert slot.channel_origin is linked
    if floored == "own" and record != "none":
        await _starts_at_its_floor(own, record == "damaged")


def _looks_on_the_loop(monkeypatch):
    """One entry per look for a record or a transcript: whether the event loop made it."""
    seen, real = [], chat_sandbox_floor.present

    def look(path):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(path)

    monkeypatch.setattr(chat_sandbox_floor, "present", look)
    return seen


@pytest.mark.asyncio
async def test_a_link_that_changed_after_it_was_judged_refuses_the_reopen(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    from kiro_crew.dashboard.slot_persistence import restore_inputs

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    log, own = state.conversation_log, "dashboard:floor-reopened"
    await asyncio.to_thread(log.append, own, "user", "saved")
    await asyncio.to_thread(log.update_metadata, own, {"linked_session_key": "cron:judged"})
    judge = restore_inputs.reopened_link

    def judged_then_changed(*args):
        judged = judge(*args)
        log.update_metadata(own, {"linked_session_key": "cron:never-judged"})
        return judged

    monkeypatch.setattr(restore_inputs, "reopened_link", judged_then_changed)
    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post("/api/chat/slots/floor-reopened/resume", json={"key": own})
        assert resp.status == 409 and (await resp.json())["code"] == "resume_conflict"
    assert not state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("record", ["readable", "damaged", "none"])
async def test_a_floored_chat_gets_no_linked_workflow_result_tab(
    world, monkeypatch, caplog, record, bound
):
    """The tab would run on the closed chat's session; the result stays on the run record."""
    from kiro_crew.dashboard.workflow_inject import inject_bound_workflow_result
    from kiro_crew.workflow_memory import WorkflowScope

    scope = await WorkflowScope.admit("wf_floor", world.builder, "dashboard:floor-closed")
    if record != "none":
        await _strict_record(None, scope.origin)
    if record == "damaged":
        chat_sandbox_floor.floor_path(scope.origin).write_text("{not json")
    snapshot = {
        "session_key": scope.origin,
        "run_id": scope.run_id,
        "status": "finished",
        "result": "FLOOR_RESULT",
    }
    if bound:
        snapshot["execution_context"] = scope.execution_context.to_record()
    state = State()
    on_loop = _looks_on_the_loop(monkeypatch)
    delivered = await inject_bound_workflow_result(state, scope.run_id, snapshot)
    assert on_loop == [False] * len(on_loop) and on_loop
    assert delivered is (record == "none")
    assert (state.get_slot("workflow-wf_floor") is not None) is delivered
    assert ("has a sandbox floor" in caplog.text) is not delivered


@pytest.mark.parametrize(
    "link,keys,refused",
    [
        ("cron:plain", ("dashboard:floored",), True),
        ("dashboard:Floored", ("dashboard:plain",), True),
        ("cron:plain", ("dashboard:plain", "dashboard_floored"), True),
        ("dashboard_floored", ("dashboard:floored",), False),  # its own session
        ("cron:plain", ("dashboard:plain",), False),
    ],
)
def test_a_link_is_refused_by_the_record_of_either_side(link, keys, refused):
    chat_sandbox_floor.save_floor("dashboard:floored", "strict")
    assert chat_sandbox_floor.link_refused(link, *keys) is refused


_POSIX_MODES = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes"
)


@pytest.mark.parametrize(
    "state",
    [
        "no-record",
        "no-folder",
        pytest.param("closed-file", marks=_POSIX_MODES),
        pytest.param("closed-folder", marks=_POSIX_MODES),
        "folder-is-a-file",
        pytest.param("dangling-link", marks=requires_symlinks),
        pytest.param("looping-link", marks=requires_symlinks),
        pytest.param("folder-is-a-dangling-link", marks=requires_symlinks),
    ],
)
def test_only_not_found_means_that_there_is_no_record(tmp_path, monkeypatch, state):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    key = "dashboard:floored"
    record = chat_sandbox_floor.floor_path(key)
    folder = record.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    if state == "folder-is-a-file":
        folder.write_text("")
    elif state == "folder-is-a-dangling-link":
        folder.symlink_to(tmp_path / "gone", target_is_directory=True)
    elif state != "no-folder":
        folder.mkdir()
    if state.startswith("closed"):
        chat_sandbox_floor.save_floor(key, "strict")
        (record if state == "closed-file" else folder).chmod(0)
    elif state.endswith("ing-link") and not state.startswith("folder"):
        record.symlink_to(record if state == "looping-link" else tmp_path / "gone")
    try:
        try:
            there = chat_sandbox_floor.present(record)
        except OSError:
            there = None  # cannot tell
        if state in ("no-record", "no-folder"):
            assert there is False
            assert not chat_sandbox_floor.link_refused("cron:plain", key)
            assert chat_sandbox_floor.read_floor(key) == ""
        else:
            assert there is not False
            try:
                assert chat_sandbox_floor.link_refused("cron:plain", key)
            except OSError:
                assert there is None  # stops the reopen
            with pytest.raises(OSError):
                chat_sandbox_floor.read_floor(key)
    finally:
        if state.startswith("closed"):
            folder.chmod(0o700)


@pytest.mark.asyncio
async def test_the_saved_floor_is_read_off_loop_before_the_warm_pool(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "dashboard:pooled")
    manager = session_manager()
    decisions, reads = [], []
    read = chat_sandbox_floor.read_floor

    def counted(key):
        reads.append(threading.current_thread() is threading.main_thread())
        return read(key)

    monkeypatch.setattr(chat_sandbox_floor, "read_floor", counted)
    monkeypatch.setattr(manager._pool, "_pool_size", 1)
    monkeypatch.setattr(manager, "_record_pool_decision", lambda why, key: decisions.append(why))
    monkeypatch.setattr(manager, "_schedule_replenish", lambda: None)
    try:
        provider, _, _ = await manager.get_or_create("dashboard:pooled")
        manager.release("dashboard:pooled")
        assert decisions == ["bypass_sandbox_floor"]
        assert provider.sandbox_mode == "strict"
        assert reads and not any(reads)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_live", [False, True])
@pytest.mark.parametrize("floor", ["", "strict"])
async def test_a_companion_process_starts_at_its_parent_chats_floor(
    tmp_path, monkeypatch, parent_live, floor
):
    from types import SimpleNamespace
    from unittest.mock import patch

    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "dashboard:hosting"
    manager = session_manager()
    parent_env = {"LOCAL_OPTION": "kept"}
    if floor:
        await _strict_record(state, key)
    if parent_live and floor:
        parent_env[PER_CHAT_ENV] = "1"
    if parent_live:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        provider.client = SimpleNamespace(
            _sandbox_mode=floor or "auto",
            _extra_env=parent_env,
            _mcp_gateway_overlay=tmp_path / "overlay",
        )

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")
            self.extra_env = kwargs.get("extra_env", {})

        async def spawn(self, **kwargs):
            return None

        def is_alive(self):
            return True

    with patch("kiro_crew.session._load_bg_runtime_types", return_value=(Runtime, OSError)):
        runtime = await manager.get_subagent_runtime(key)
        assert await manager.get_subagent_runtime(key) is runtime
    assert runtime.sandbox_mode == (floor or "auto")
    expected_env = dict(parent_env) if parent_live else {}
    if parent_live and floor:
        expected_env[PER_CHAT_ENV] = "1"
    assert runtime.extra_env == expected_env
    assert parent_env == (
        {"LOCAL_OPTION": "kept", PER_CHAT_ENV: "1"}
        if parent_live and floor
        else {"LOCAL_OPTION": "kept"}
    )
    manager._subagent_runtimes.clear()
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers")
async def test_a_sub_agent_of_a_closed_chat_inherits_its_saved_floor(tmp_path, monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "dashboard:closedparent")
    manager = _sub_agents(monkeypatch)
    info = SubagentInfo(id="d1b2c3d4", task="t", parent_session_key="dashboard:closedparent")

    assert await _run_child(manager, info) == ["strict"]


def _sub_agents(monkeypatch):
    """A manager whose runs start and end with no real process, and the tiers they start at."""
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    manager = SubagentManager(sessions=sessions, ctx_builder=MagicMock(), max_concurrent=4)
    sessions.session_keys.return_value = set()
    for name in ("_fire_event", "_on_done", "_teardown_run_session"):
        monkeypatch.setattr(manager, name, AsyncMock())
    for name in ("_write_tombstone", "_record_cost"):
        monkeypatch.setattr(manager, name, MagicMock())
    return manager


async def _run_child(manager, info, *, during=None, shared=None):
    """Exercise inheritance and teardown at the shared-start seam, without launching a child."""
    from kiro_crew.subagent_manager.turn_session import _start_session

    tiers = []

    class Started(Exception):
        pass

    async def start_shared(run, key, agent):
        if shared is not None:
            tiers.append(await shared(run))
        else:
            tiers.append(chat_sandbox_floor.session_tier("auto", key))
        raise Started

    async def inner(run, key):
        from kiro_crew import subagent_backend_guards as guards

        manager._create_shared_session = start_shared
        with pytest.MonkeyPatch.context() as patch:

            async def allowed(*args, **kwargs):
                return None

            async def no_price(*args, **kwargs):
                raise Started

            patch.setattr(guards, "check_start", allowed)
            patch.setattr(guards, "planned_host_backend", lambda *a: "")
            patch.setattr(manager, "_ensure_dedicated_start_priced", no_price)
            with pytest.raises(Started):
                await _start_session(
                    manager._run_events,
                    run,
                    key,
                    "",
                    parent_policy="",
                    extra_kwargs={},
                    use_session_sharing=True,
                )
        if during is not None:
            during()
        run.result = "done"

    manager._run_inner = inner
    manager._agents[info.id] = info
    manager._running_count += 1
    await asyncio.wait_for(manager._run(info), 30)
    return tiers


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers")
async def test_a_finished_sub_agent_leaves_no_floor_and_a_continuation_inherits_again(monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager = _sub_agents(monkeypatch)
    first = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat)
    assert await _run_child(manager, first) == ["strict"]
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == ""

    again = SubagentInfo(
        id="b1b2c3d4", task="t", parent_session_key=chat, conversation_key="subagent:a1b2c3d4"
    )
    assert await _run_child(manager, again) == ["strict"]
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == ""

    nested = SubagentInfo(id="c1b2c3d4", task="t", parent_session_key="subagent:a1b2c3d4")
    nested.root_session_key = chat
    assert await _run_child(manager, nested) == ["strict"]
    assert chat_sandbox_floor.floor_for(chat) == "strict"


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers")
@pytest.mark.parametrize("arm", ["inherited-key", "companion"])
async def test_a_nested_run_of_a_finished_sub_agent_leaves_no_floor_behind(
    tmp_path, monkeypatch, arm
):
    from unittest.mock import patch

    from kiro_crew.subagent import SubagentInfo

    share_store(monkeypatch, _make_state(tmp_path))
    chat, parent = "dashboard:floorroot", "subagent:a1b2c3d4"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager, hosts = _sub_agents(monkeypatch), session_manager()
    await _run_child(manager, SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat))

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")

        async def spawn(self, **kwargs):
            return None

        def is_alive(self):
            return True

    async def companion(run):
        return (await hosts.get_subagent_runtime(run.parent_session_key)).sandbox_mode

    def two(name):
        run = SubagentInfo(id=name, task="t", parent_session_key=parent)
        run.root_session_key = chat
        return run

    held = []

    def sibling_still_runs():
        manager._agents["e1b2c3d4"] = two("e1b2c3d4")
        held.append(chat_sandbox_floor.floor_for(parent))

    shared = companion if arm == "companion" else None
    with patch("kiro_crew.session._load_bg_runtime_types", return_value=(Runtime, OSError)):
        tiers = await _run_child(manager, two("c1b2c3d4"), during=sibling_still_runs, shared=shared)
        assert tiers == held == ["strict"]
        assert chat_sandbox_floor.floor_for(parent) == "strict"  # the sibling may start on it
        assert await _run_child(manager, two("e1b2c3d4"), shared=shared) == ["strict"]

    assert chat_sandbox_floor._FLOORS == {"dashboard_floorroot": "strict"}
    hosts._subagent_runtimes.clear()
    await hosts.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers")
@pytest.mark.parametrize("holder", ["continuation", "runtime"])
async def test_a_teardown_keeps_the_floor_of_a_conversation_still_in_use(monkeypatch, holder):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager = _sub_agents(monkeypatch)

    def hold():
        if holder == "runtime":
            manager._sessions.session_keys.return_value = {"subagent:a1b2c3d4"}
            return
        manager._agents["b1b2c3d4"] = SubagentInfo(
            id="b1b2c3d4", task="t", conversation_key="subagent:a1b2c3d4"
        )

    first = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat)
    await _run_child(manager, first, during=hold)
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == "strict"


@pytest.mark.asyncio
async def test_a_start_that_read_no_record_keeps_a_floor_saved_meanwhile(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew import sandbox
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions.get_provider.return_value = None
    share_store(monkeypatch, state)
    name = "floor-app-1"
    key = f"dashboard:{name}"
    entered, release = asyncio.Event(), asyncio.Event()
    first = True

    async def hop(fn, *args):
        nonlocal first
        result = await asyncio.to_thread(fn, *args)
        if first:
            first = False
            entered.set()
            await await_until(release)
        return result

    held = SimpleNamespace(**{**vars(asyncio), "to_thread": hop})
    monkeypatch.setattr(chat_sandbox_floor, "asyncio", held)
    start = asyncio.create_task(chat_sandbox_floor.restore_saved_floor(key))
    await await_until(entered)  # read: no record
    opened = asyncio.create_task(ChatSlotSDK("floor-app").open(state, name, sandbox="strict"))
    try:
        # Through already, or waiting for the start to finish with the floor.
        lock = chat_sandbox_floor.open_lock(key)
        await async_wait_until(lambda: opened.done() or bool(lock._waiters))
    finally:
        release.set()
        await await_until(start)
        await await_until(opened)
    assert chat_sandbox_floor.floor_for(key) == "strict"


def _handoff_manager(monkeypatch, *, shared=False):
    """Real allocation/retirement, with inert processes and observable leases."""
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from kiro_crew import session as session_module
    from kiro_crew import session_allocation
    from kiro_crew.metrics import sessions as metrics
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    manager = session_manager()
    providers, rows, killed = [], [], []
    factory = manager._provider_factory

    def make(key, **kwargs):
        provider = factory(key, **kwargs)
        provider._shared_runtime = shared
        provider._runtime_lease = None
        provider.work_scratch_dir = None
        provider.test_pid = UNALLOCATABLE_PID + len(providers)

        async def acquire():
            provider._runtime_lease = f"lease-{provider.test_pid}"

        async def release():
            provider._runtime_lease = None

        async def shutdown():
            await release()
            provider.is_alive.return_value = provider.is_process_alive.return_value = False

        provider.acquire_runtime_lease = AsyncMock(side_effect=acquire)
        provider.release_runtime_lease = AsyncMock(side_effect=release)
        provider.shutdown = AsyncMock(side_effect=shutdown)
        providers.append(provider)
        return provider

    service = manager._allocation_boundary()
    session_factory = service._deps.session_factory

    def make_row(**kwargs):
        row = session_factory(**kwargs)
        rows.append(row)
        return row

    service._deps = replace(service._deps, session_factory=make_row)
    monkeypatch.setattr(manager, "_provider_factory", make)
    monkeypatch.setattr(manager, "_schedule_replenish", lambda: None)
    monkeypatch.setattr(session_module, "_sync_kill_provider", killed.append)
    monkeypatch.setattr(session_allocation, "spawn_pid", lambda p: p.test_pid)
    monkeypatch.setattr(metrics, "_crumbs_enabled", lambda: True)
    return manager, providers, rows, killed


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("at", ["pool", "start", "record"])
async def test_new_provider_handoff_rechecks_the_current_floor(monkeypatch, at, shared):
    from unittest.mock import AsyncMock

    from kiro_crew import session_allocation
    from kiro_crew.metrics import sessions as metrics
    from kiro_crew.session_allocation_parts import get_or_create as allocation
    from kiro_crew.session_lifecycle_parts.parked_queue import _park_queue, take_parked_queue

    key = "dashboard:handoff"
    manager, providers, rows, killed = _handoff_manager(monkeypatch, shared=shared)
    decisions = []
    monkeypatch.setattr(manager, "_record_pool_decision", lambda why, key: decisions.append(why))
    entry = ("queued-turn", "follow up", {})
    _park_queue(manager, key, (entry,))
    original = manager._provider_factory

    async def raise_floor():
        await _raise_floor(key)

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)
        if at == "start" and len(providers) == 1:
            provider.start.side_effect = raise_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    if at == "pool":
        monkeypatch.setattr(allocation.background_tasks, "jobs_need_cold_start", lambda *a: False)
        pooled = original(key)

        async def claim(*args):
            await raise_floor()
            return pooled

        monkeypatch.setattr(manager._pool, "_pool_size", 1)
        monkeypatch.setattr(manager, "_drain_and_claim", AsyncMock(side_effect=claim))
    elif at == "record":
        record = session_allocation.record_session_started

        async def recorded(*args):
            await record(*args)
            await raise_floor()

        monkeypatch.setattr(session_allocation, "record_session_started", recorded)
    try:
        with pytest.raises(chat_sandbox_floor.ChatBelowSandboxFloor, match="Open a new chat"):
            await manager.get_or_create(key)
        if at == "pool":
            assert manager._drain_and_claim.await_count == 1, decisions
        assert len(providers) == len(rows) == 1
        assert manager.get_provider(key) is providers[0]
        assert manager.session_keys() == {key}
        providers[0].shutdown.assert_not_awaited()
        assert not killed
        assert providers[0]._runtime_lease is not None
        assert rows[0].semaphore._value == 1
        assert rows[0].turn_owner is None
        assert not manager._allocation_boundary()._starting_pids
        assert list(rows[0].queue) == [entry]
        assert take_parked_queue(key) == ()
        assert len(list(metrics._crumb_dir().glob("*.json"))) == 1
    finally:
        await manager.close_all()
    assert all(p._runtime_lease is None for p in providers)
    assert not list(metrics._crumb_dir().glob("*.json"))


@pytest.mark.asyncio
async def test_new_provider_handoff_ignores_an_unrelated_floor(monkeypatch):
    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    original = manager._provider_factory

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)

        async def raise_other_floor():
            await _raise_floor("dashboard:other")

        provider.start.side_effect = raise_other_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        provider, _, _ = await manager.get_or_create("dashboard:unchanged")
        assert provider.sandbox_mode == "auto"
        assert providers == [provider]
        assert not killed
        provider.shutdown.assert_not_awaited()
        manager.release("dashboard:unchanged")
        assert rows[0].semaphore._value == 1
    finally:
        await manager.close_all()
    provider.shutdown.assert_awaited_once()
    assert provider._runtime_lease is None


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["create", "model"])
async def test_task_provider_handoff_rechecks_the_current_floor(monkeypatch, at):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew import session as session_module
    from kiro_crew import session_allocation

    manager, providers, rows, killed = _handoff_manager(monkeypatch, shared=True)
    key = "dashboard:task-handoff"
    handle = SimpleNamespace(kas_memory_mode="off")

    async def raise_floor():
        await _raise_floor(key)

    async def create(**kwargs):
        if at == "create":
            await raise_floor()
        return handle

    runtime = SimpleNamespace(
        sandbox_mode="auto", acp_backend="", create_session=AsyncMock(side_effect=create)
    )

    def wrap(handle, runtime, **kwargs):
        provider = manager._provider_factory(key)
        provider.sandbox_mode = runtime.sandbox_mode
        return provider

    async def model(*args):
        if at == "model":
            await raise_floor()

    monkeypatch.setattr(manager, "_bg_backend_supports_runtime", lambda: True)
    monkeypatch.setattr(session_module, "_load_acp_session_provider_type", lambda: wrap)
    monkeypatch.setattr(
        session_allocation, "serve_kiro_cli_default_model", AsyncMock(side_effect=model)
    )
    try:
        with pytest.raises(chat_sandbox_floor.ChatBelowSandboxFloor, match="Open a new chat"):
            await manager.open_task_session("dashboard:host", key, runtime=runtime)
        assert len(providers) == 1
        providers[0].shutdown.assert_not_awaited()
        assert not killed
        assert rows[0].semaphore._value == 1
        assert rows[0].turn_owner is None
        assert manager.get_provider(key) is providers[0]
        assert manager.session_keys() == {key}
    finally:
        await manager.close_all()


def test_unmeasured_provider_declares_an_empty_applied_tier():
    from kiro_crew.providers.base import LLMProvider

    assert LLMProvider.sandbox_level.fget(object()) == ""


def test_restart_does_not_confuse_protocol_liveness_with_the_applied_tier():
    from types import SimpleNamespace

    key = "dashboard:stalled-protocol"
    chat_sandbox_floor.note_floor(key, "strict")
    runtime = SimpleNamespace(sandbox_mode="auto", sandbox_level="strict", is_alive=lambda: False)
    chat_sandbox_floor.refuse_below_floor(runtime, key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requested,applied,refused",
    [
        ("auto", "", True),
        ("auto", "standard", True),
        ("auto", "strict", False),
        ("strict", "off", False),
        ("strict", "", False),
    ],
)
async def test_below_floor_claim_refuses_without_restarting_or_holding_a_permit(
    monkeypatch, requested, applied, refused
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from kiro_crew.dashboard.chat_runner import _on_error
    from kiro_crew.slack.transport_dispatch import _transport_error_text
    from kiro_crew.telegram.transport_dispatch import _user_safe_failure_reason

    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    key = "dashboard:floor-refusal"
    provider, _, _ = await manager.get_or_create(key)
    manager.release(key)
    provider.sandbox_mode, provider.sandbox_level = requested, applied
    await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")
    try:
        if refused:
            with pytest.raises(
                chat_sandbox_floor.ChatBelowSandboxFloor, match="Open a new chat"
            ) as caught:
                await manager.get_or_create(key)
            assert caught.value.code == "chat_below_sandbox_floor"
            assert "needs the strict sandbox" in str(caught.value)
            for shown in (_transport_error_text, _user_safe_failure_reason):
                assert "Open a new chat" in (shown(caught.value) or "")
            slot = SimpleNamespace(key="floor-refusal", _app="floor", append=Mock())
            state = SimpleNamespace(sessions=manager)
            record_failure = AsyncMock()
            monkeypatch.setattr(manager, "record_failure", record_failure)
            turn = SimpleNamespace(
                slot=slot,
                state=state,
                session_key=key,
                _wake_cycle=None,
                _memory_preparation_admitted=False,
            )
            await _on_error(turn, caught.value)
            # The row keeps the exact reason; the notice is what a dashboard translates.
            assert slot.append.call_args.args[1] == str(caught.value)
            assert slot.append.call_args.kwargs["meta"] == {
                "code": "chat_below_sandbox_floor",
                "notice": "session_stuck",
            }
            record_failure.assert_not_awaited()
        else:
            assert (await manager.get_or_create(key))[0] is provider
            manager.release(key)
        assert manager.get_provider(key) is provider
        assert providers == [provider] and not killed
        provider.shutdown.assert_not_awaited()
        assert rows[0].semaphore._value == 1 and rows[0].turn_owner is None
    finally:
        await manager.close_all()

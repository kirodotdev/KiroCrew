"""Durable floor restoration at session allocation, including changed transcript links."""

from __future__ import annotations

import asyncio
import json
import threading
import weakref

import pytest
from chat_test_helpers import _make_state
from sandbox_floor_helpers import delete_chat, session_manager, share_store, started_tier

from kiro_crew import chat_sandbox_floor
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
from kiro_crew.history_files import transcript_stem
from kiro_crew.testing.wait import async_wait_until, await_until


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


async def _strict_record(state, key):
    await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["cron:changed", ""])
async def test_restart_after_a_link_edit_keeps_the_slots_floor(tmp_path, monkeypatch, link):
    monkeypatch.setattr("kiro_crew.sandbox.configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    original = "cron:a1b2c3d4"
    await _strict_record(state, "dashboard:floor-linked")
    state.get_or_create_slot(name="floor-linked", app="floor", linked_session_key=original)
    path = state.conversation_log._path(original)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "_type": "metadata",
                "app": "floor",
                "linked_session_key": link,
                "sandbox_floor": "standard",
            }
        )
        + "\n"
    )
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    monkeypatch.setattr(chat_sandbox_floor, "_STATES", weakref.WeakValueDictionary())
    state._slots.clear()
    state.conversation_log._meta_cache.clear()
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, original)
    chosen = codec.Restore(name="floor-linked")
    slot = state.get_or_create_slot("floor-linked", **codec.slot_args(meta, chosen))
    codec.apply(state, slot, meta, chosen)
    key = effective_session_key(slot)
    assert key == "dashboard:floor-linked"  # the codec refuses a foreign transcript link
    assert await started_tier(key) == "strict"
    assert chat_sandbox_floor.read_floor(key) == "strict"
    state._slots.clear()
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(key) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True])
async def test_channel_adoption_restores_the_transcripts_floor(tmp_path, monkeypatch, bound):
    from kiro_crew.dashboard.channel_slots import surface_channel_session

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "slack:1785370133.085471"
    await _strict_record(state, key)
    await asyncio.to_thread(state.conversation_log.append, key, "user", "saved conversation")
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, key)
    slot = surface_channel_session(state, {"key": key}, meta, [], session_key=key if bound else "")
    target = key if bound else "dashboard:slack_1785370133.085471"
    assert slot is not None
    assert effective_session_key(slot) == target
    assert await started_tier(target) == "strict"
    assert chat_sandbox_floor.read_floor(target) == "strict"


@pytest.mark.asyncio
async def test_a_new_channel_shaped_name_does_not_adopt_an_unrelated_floor(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "slack:1785370133.085471")
    slot = state.get_or_create_slot(name="slack_1785370133.085471")
    assert not slot.channel_origin
    assert await started_tier(effective_session_key(slot)) == "auto"


@pytest.mark.asyncio
async def test_a_link_to_a_live_looser_session_refuses_it(tmp_path, monkeypatch):
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    manager = session_manager()
    key = "cron:already-live"
    provider, _, _ = await manager.get_or_create(key)
    manager.release(key)
    assert provider.sandbox_mode == "auto"
    await _strict_record(state, "dashboard:linked")
    slot = state.get_or_create_slot(name="linked")
    slot.linked_session_key = key
    bind_transcript(state, slot)
    try:
        with pytest.raises(chat_sandbox_floor.ChatBelowSandboxFloor, match="Open a new chat"):
            await manager.get_or_create(key)
        assert manager.get_provider(key) is provider
        assert not manager._sessions[key].semaphore.locked()
        provider.shutdown.assert_not_awaited()
    finally:
        await manager.close_all()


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
@pytest.mark.parametrize(
    "key", ["slack:1785370133.085471", "slack_1785370133.085471", "1785370133.085471"]
)
async def test_a_closed_channel_delete_removes_the_canonical_record(tmp_path, monkeypatch, key):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "slack:1785370133.085471")
    await asyncio.to_thread(state.conversation_log.append, key, "user", "saved conversation")
    state.sessions.session_keys.return_value = set()
    assert await delete_chat(state, key)
    assert chat_sandbox_floor.read_floor(key) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["1700000000.000100", "slack:1700000000.000100"])
async def test_deleting_one_of_two_slack_transcripts_keeps_their_floor(
    tmp_path, monkeypatch, first
):
    bare, canonical = "1700000000.000100", "slack:1700000000.000100"
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    for key in (bare, canonical):
        path = state.conversation_log._dir / f"{transcript_stem(key)}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"_type":"metadata"}\n')
    await asyncio.to_thread(chat_sandbox_floor.save_floor, canonical, "strict")
    assert await delete_chat(state, first)
    assert chat_sandbox_floor.read_floor(canonical) == "strict"
    assert await delete_chat(state, canonical if first == bare else bare)
    assert chat_sandbox_floor.read_floor(canonical) == ""


@pytest.mark.asyncio
async def test_a_linked_chat_delete_retires_both_keys(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    state.sessions.session_keys.return_value = set()
    share_store(monkeypatch, state)
    own, linked = "dashboard:cron_linked", "cron:linked"
    slot = state.get_or_create_slot(name="cron_linked", linked_session_key=linked)
    await _strict_record(state, own)
    assert await started_tier(linked) == "strict"
    await asyncio.to_thread(
        state.conversation_log.update_metadata, linked, {"linked_session_key": linked}
    )
    assert await delete_chat(state, linked)
    assert slot not in state._slots.values()
    assert chat_sandbox_floor.read_floor(own) == chat_sandbox_floor.read_floor(linked) == ""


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
async def test_link_after_restore_before_factory_keeps_warmed_floor(tmp_path, monkeypatch):
    from kiro_crew import execution_context
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    share_store(monkeypatch, state)
    own, target = "dashboard:cold-link", "cron:late-link"
    await _strict_record(state, own)
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    await chat_persistence.restore_open_slots_async(state)
    slot = state.get_or_create_slot(name="cold-link")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    read = execution_context.read_session_execution

    def parked(key):
        result = read(key)
        if key == target:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10), "identity read never released"
        return result

    monkeypatch.setattr(execution_context, "read_session_execution", parked)
    manager = session_manager()
    task = asyncio.create_task(manager.get_or_create(target))
    try:
        await await_until(entered)
        slot.linked_session_key = target
        bind_transcript(state, slot)
    finally:
        release.set()
        provider, _, _ = await await_until(task)
        manager.release(target)
        await manager.close_all()
    assert provider.sandbox_mode == "strict"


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


@pytest.mark.parametrize("applied, taken", [("", False), ("strict", True)])
def test_a_steer_reaches_no_process_below_the_floor(tmp_path, applied, taken):
    from types import SimpleNamespace

    from kiro_crew.dashboard.steer_retract import takes_steer

    slot = _make_state(tmp_path).get_or_create_slot(name="steered")
    client = SimpleNamespace(supports_steer=True, sandbox_mode="auto", sandbox_level=applied)
    assert takes_steer(slot, client)
    chat_sandbox_floor.note_floor("dashboard:steered", "strict")
    assert takes_steer(slot, client) is taken
    assert not takes_steer(slot, None)


@pytest.mark.asyncio
async def test_a_closed_links_floor_leaves_the_session_it_was_on(tmp_path, monkeypatch):
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    target = "cron:own-floor"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, target, "standard")
    await _strict_record(state, "dashboard:linked")
    slot = state.get_or_create_slot(name="linked")
    slot.linked_session_key = target
    bind_transcript(state, slot)
    assert await started_tier(target) == "strict"
    # The slot leaves while the start reads the records.
    read = chat_sandbox_floor.read_floor

    def leaves(key):
        state._slots.clear()
        return read(key)

    monkeypatch.setattr(chat_sandbox_floor, "read_floor", leaves)
    assert chat_sandbox_floor.tier_name(await started_tier(target)) == "standard"
    assert chat_sandbox_floor.read_floor(target) == "standard"


@pytest.mark.asyncio
async def test_a_linked_floor_never_reads_as_none_while_it_is_saved(tmp_path, monkeypatch):
    """A start that reads the floor during the record's slow write still sees it."""
    from kiro_crew import atomic_write
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    own, target = "dashboard:linked", "cron:busy-target"
    await _strict_record(state, own)
    slot = state.get_or_create_slot(name="linked")
    slot.linked_session_key = target
    bind_transcript(state, slot)
    seen = []
    write = atomic_write.atomic_write

    def observed(path, *args, **kwargs):
        if path == chat_sandbox_floor.floor_path(target):
            seen.append(chat_sandbox_floor.session_tier("auto", target))
        return write(path, *args, **kwargs)

    monkeypatch.setattr(atomic_write, "atomic_write", observed)
    await chat_sandbox_floor.restore_saved_floor(target)
    assert seen == ["strict"]
    assert chat_sandbox_floor.read_floor(target) == "strict"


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
        await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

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
            await asyncio.to_thread(chat_sandbox_floor.save_floor, "dashboard:other", "strict")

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
        await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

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


@pytest.mark.asyncio
@pytest.mark.parametrize("floor", ["", "strict"])
async def test_try_acquire_refuses_only_a_chat_floor_raise(monkeypatch, floor):
    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    key = "dashboard:compact-floor"
    try:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        assert manager.is_retiring(key) is False
        if floor:
            await asyncio.to_thread(chat_sandbox_floor.save_floor, key, floor)
        assert manager.is_retiring(key) is False
        assert manager.is_retiring("dashboard:other") is False
        acquired = await manager.try_acquire(key)
        assert acquired is (not bool(floor))
        assert manager.get_provider(key) is provider
        assert rows[0].semaphore.locked() is acquired
        assert not killed
        provider.shutdown.assert_not_awaited()
        if acquired:
            manager.release(key)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["save", "restore"])
async def test_a_disk_refresh_preserves_a_floor_noted_during_io(tmp_path, monkeypatch, operation):
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    own, target = "dashboard:late-source", "cron:refresh-target"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, own, "strict")
    await asyncio.to_thread(chat_sandbox_floor.save_floor, target, "standard")
    slot = state.get_or_create_slot(name="late-source")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    cache = chat_sandbox_floor._cache_floor
    observed = []

    def parked(key, floor):
        worker_target = key == chat_sandbox_floor._key(target) and not (
            threading.current_thread() is threading.main_thread()
        )
        if worker_target:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "cache publication never released"
        cache(key, floor)
        if worker_target:
            observed.append(chat_sandbox_floor.floor_for(target))

    monkeypatch.setattr(chat_sandbox_floor, "_cache_floor", parked)
    task = asyncio.create_task(
        chat_sandbox_floor.restore_saved_floor(target)
        if operation == "restore"
        else asyncio.to_thread(chat_sandbox_floor.save_floor, target, "standard")
    )
    try:
        await await_until(entered)
        slot.linked_session_key = target
        bind_transcript(state, slot)
        assert chat_sandbox_floor.floor_for(target) == "strict"
    finally:
        release.set()
        result = await await_until(task)
    assert observed and set(observed) == {"strict"}
    assert chat_sandbox_floor.floor_for(target) == "strict"
    assert chat_sandbox_floor.read_floor(target) == "standard"
    if operation == "save":
        assert result == "standard"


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
            assert "message was not sent" in str(caught.value)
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
            assert "Open a new chat" in slot.append.call_args.args[1]
            assert slot.append.call_args.kwargs["meta"] == {
                "code": "chat_below_sandbox_floor",
                "notice": "chat_below_sandbox_floor",
                "notice_args": {"level": "strict"},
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

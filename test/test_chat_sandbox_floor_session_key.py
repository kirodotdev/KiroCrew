"""A chat's sandbox floor reaches every session its key starts.

``chat_sandbox_floor`` keeps each floor by session key, and the provider factory reads it
by the key it starts. A cold start reads the saved line's floor back for a key with none
noted, whichever path rebuilt the slot. A slot rebuilt with a link carries its floor onto
the linked key, whose own line may hold none, and only past a resume's refusals.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from sandbox_floor_helpers import session_manager, share_store, started_tier

from kiro_crew import chat_sandbox_floor
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec


def test_an_open_tab_restore_notes_the_floor_under_the_restored_link(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    meta = {"sandbox_floor": "strict", "linked_session_key": "cron:a1b2c3d4"}
    chosen = codec.Restore(name="cron-a1b2c3d4")
    slot = state.get_or_create_slot("cron-a1b2c3d4", **codec.slot_args(meta, chosen))

    codec.apply(state, slot, meta, chosen)

    assert effective_session_key(slot) == "cron:a1b2c3d4"
    assert chat_sandbox_floor.floor_for("cron:a1b2c3d4") == "strict"
    assert chat_sandbox_floor.session_tier("auto", "cron:a1b2c3d4") == "strict"


@pytest.mark.asyncio
async def test_a_history_resume_notes_the_floor_under_the_channel_link(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    key = "dashboard:floorlink1"
    state.conversation_log.append(key, "user", "history-1")
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        key,
        {"linked_session_key": "slack:C1:1.2", "sandbox_floor": "strict"},
    )

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/floorlink1/resume", json={"key": key})

    assert resp.status == 200
    slot = state._slots["floorlink1"]
    assert effective_session_key(slot) == "slack:C1:1.2"
    assert chat_sandbox_floor.floor_for("slack:C1:1.2") == "strict"


@pytest.mark.asyncio
async def test_a_refused_revive_notes_no_floor_under_the_linked_session(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import resume as resume_mod

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    key = "dashboard:floorrefused1"
    state.conversation_log.append(key, "user", "history-1")
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        key,
        {"linked_session_key": "slack:C7:7.7", "sandbox_floor": "strict"},
    )

    async def _refuse(_built):
        return chat_handlers.ResumeRefusal("no", "linked_session_target", 403)

    outcome = await resume_mod.resume_slot_from_history(
        state, name="floorrefused1", history_key=key, containment=_refuse
    )

    assert outcome.refusal is not None
    # The linked key names another conversation's session: a refused build leaves it be.
    assert chat_sandbox_floor.floor_for("slack:C7:7.7") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "builder", ["channel", "unbound-channel", "cron", "deleted-cron", "new-cron-run", "workflow"]
)
async def test_a_chat_rebuilt_by_a_background_path_starts_at_its_saved_floor(
    tmp_path, monkeypatch, builder
):
    from types import SimpleNamespace

    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.cron import CronJob
    from kiro_crew.dashboard.channel_slots import surface_channel_session
    from kiro_crew.dashboard.cron_inject import _bind_cron_slot
    from kiro_crew.dashboard.handlers.cron_runs import api_cron_to_chat
    from kiro_crew.dashboard.workflow_inject import _mint_result_tab

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    job_id = "a1b2c3d4"
    share_store(monkeypatch, state)
    key = "slack:1785370133.085471" if "channel" in builder else f"cron:{job_id}"
    log = state.conversation_log
    await asyncio.to_thread(log.append, key, "user", "saved conversation")
    await asyncio.to_thread(log.update_metadata, key, {"sandbox_floor": "strict"})
    meta = await asyncio.to_thread(log.get_metadata, key)
    if builder == "channel":
        slot = surface_channel_session(state, {"key": key}, meta, [], session_key=key)
    elif builder == "unbound-channel":
        stem = key.replace(":", "_")
        slot = surface_channel_session(state, {"key": stem}, meta, [], session_key="")
        key = f"dashboard:{stem}"
    elif builder in {"cron", "new-cron-run"}:
        job = CronJob(id=job_id, name="floor", message="probe")
        if builder == "new-cron-run":
            key = f"cron:{job_id}:new"
        slot = _bind_cron_slot(
            state, job, [], workspace="default", stored_line=meta, session_key=key
        )
    elif builder == "deleted-cron":
        state.crons.list_jobs.return_value = []
        request = make_mocked_request(
            "POST", f"/api/crons/{job_id}/to-chat", match_info={"job_id": job_id}
        )
        request.app["state"] = state
        response = await api_cron_to_chat(request)
        assert response.status == 200, response.text
        slot = state.get_slot(f"cron-{job_id}")
    else:
        execution = SimpleNamespace(memory_mode="persistent", store=SimpleNamespace(legacy_name=""))
        slot = _mint_result_tab(
            state, "workflow-floor", key, "", "template", execution, meta, False
        )

    assert slot is not None
    assert effective_session_key(slot) == key
    assert await started_tier(key) == ("auto" if builder == "new-cron-run" else "strict")


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign_line", ["strict", "corrupt"])
async def test_only_a_proven_channel_slot_adopts_the_channel_floor(
    tmp_path, monkeypatch, foreign_line
):
    from kiro_crew.dashboard.channel_slots import surface_channel_session

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    stem = "telegram_100200300"
    key = f"dashboard:{stem}"
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, stem, {"sandbox_floor": "strict"})
    meta = await asyncio.to_thread(log.get_metadata, stem)
    if foreign_line == "corrupt":
        await asyncio.to_thread(log._path(stem).write_bytes, b"{not json\n")
    ordinary = state.get_or_create_slot(name=stem)
    assert not ordinary.channel_origin
    assert await started_tier(key) == "auto"
    assert chat_sandbox_floor.floor_for(key) == ""

    del state._slots[stem]
    channel = surface_channel_session(state, {"key": stem}, meta, [], session_key="")
    assert channel.channel_origin and not channel.linked_session_key
    assert channel.sandbox_floor == chat_sandbox_floor.floor_for(key) == "strict"
    assert await started_tier(key) == "strict"


def test_a_later_link_carries_the_chats_floor_onto_the_linked_session(tmp_path):
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("carried")
    chat_sandbox_floor.stamp_newborn(slot, "strict")
    slot.linked_session_key = "cron:a1b2c3d4"

    bind_transcript(state, slot)

    assert chat_sandbox_floor.floor_for("cron:a1b2c3d4") == "strict"


async def _strict_line(state, key):
    await asyncio.to_thread(
        state.conversation_log.update_metadata, key, {"sandbox_floor": "strict"}
    )


@pytest.mark.asyncio
async def test_only_a_cold_start_reads_the_line_once_and_off_the_loop(tmp_path, monkeypatch):
    import threading

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "dashboard:plain"
    reads = []
    read = chat_sandbox_floor._read_saved_floor

    def counted(session_key):
        reads.append((session_key, threading.current_thread() is threading.main_thread()))
        return read(session_key)

    monkeypatch.setattr(chat_sandbox_floor, "_read_saved_floor", counted)
    manager = session_manager()
    for _ in range(2):
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
    await manager.close_all()

    assert reads == [(key, False)]
    assert provider.sandbox_mode == "auto"


@pytest.mark.asyncio
async def test_the_saved_floor_is_read_before_the_warm_pool_is_asked(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_line(state, "dashboard:pooled")
    manager = session_manager()
    decisions = []
    monkeypatch.setattr(manager._pool, "_pool_size", 1)
    monkeypatch.setattr(manager, "_record_pool_decision", lambda why, key: decisions.append(why))
    monkeypatch.setattr(manager, "_schedule_replenish", lambda: None)

    provider, _, _ = await manager.get_or_create("dashboard:pooled")
    manager.release("dashboard:pooled")
    await manager.close_all()

    assert decisions == ["bypass_sandbox_floor"]
    assert provider.sandbox_mode == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["transient", "corrupt"])
async def test_a_start_that_skips_the_record_read_still_judges_an_unreadable_line(
    tmp_path, monkeypatch, damage
):
    """A live execution record answers without the line, so the floor read meets it first."""
    from kiro_crew.history_projection_reads import TranscriptReadProjection

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_line(state, "dashboard:unread")
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    monkeypatch.setattr(
        TranscriptReadProjection, "_read_metadata_state", lambda self, key: ({}, damage)
    )

    reason = "its first line is damaged" if damage == "corrupt" else "session record is unreadable;"
    with pytest.raises(ValueError, match=reason):
        await started_tier("dashboard:unread")


@pytest.mark.asyncio
async def test_a_deleted_chats_floor_does_not_come_back_with_its_name(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    state.sessions.session_keys.return_value = set()
    key = "dashboard:gone"
    await _strict_line(state, key)
    assert await started_tier(key) == "strict"
    assert await asyncio.to_thread(state.conversation_log.delete_session, key)

    state.get_or_create_slot("gone")

    assert await started_tier(key) == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_live", [False, True])
async def test_a_companion_process_starts_at_its_parent_chats_floor(
    tmp_path, monkeypatch, parent_live
):
    from unittest.mock import patch

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "dashboard:hosting"
    await _strict_line(state, key)
    manager = session_manager()
    if parent_live:
        await manager.get_or_create(key)
        manager.release(key)

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")

        async def spawn(self, **kwargs):
            return None

        def is_alive(self):
            return True

    with patch("kiro_crew.session._load_bg_runtime_types", return_value=(Runtime, OSError)):
        runtime = await manager.get_subagent_runtime(key)
        assert await manager.get_subagent_runtime(key) is runtime
    assert runtime.sandbox_mode == "strict"
    manager._subagent_runtimes.clear()
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_sub_agent_of_a_closed_chat_inherits_its_saved_floor(tmp_path, monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_line(state, "dashboard:closedparent")
    manager = _sub_agents(monkeypatch)
    info = SubagentInfo(id="d1b2c3d4", task="t", parent_session_key="dashboard:closedparent")

    assert await _run_child(manager, info) == ["strict"]


def _sub_agents(monkeypatch):
    """A manager whose runs start and end with no real process, and the tiers they start at."""
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.subagent import SubagentManager

    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), max_concurrent=4)
    manager._sessions.session_keys.return_value = set()
    for name in ("_fire_event", "_on_done", "_teardown_run_session"):
        monkeypatch.setattr(manager, name, AsyncMock())
    for name in ("_write_tombstone", "_record_cost"):
        monkeypatch.setattr(manager, name, MagicMock())
    return manager


async def _run_child(manager, info, *, during=None, shared=None):
    """Run *info* through its real start and its real end; the tier its session starts at.

    *shared* stands in for the shared-session start, which reads the child's own tier.
    """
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
async def test_a_finished_sub_agent_leaves_no_floor_and_a_continuation_inherits_again(monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    chat_sandbox_floor.note_floor(chat, "strict")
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
@pytest.mark.parametrize("arm", ["dedicated", "companion"])
async def test_a_nested_run_of_a_finished_sub_agent_leaves_no_floor_behind(
    tmp_path, monkeypatch, arm
):
    from unittest.mock import patch

    from kiro_crew.subagent import SubagentInfo

    share_store(monkeypatch, _make_state(tmp_path))
    chat, parent = "dashboard:floorroot", "subagent:a1b2c3d4"
    chat_sandbox_floor.note_floor(chat, "strict")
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

    assert chat_sandbox_floor._FLOORS == {"floorroot": "strict"}
    hosts._subagent_runtimes.clear()
    await hosts.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["continuation", "runtime"])
async def test_a_teardown_keeps_the_floor_of_a_conversation_still_in_use(monkeypatch, holder):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    chat_sandbox_floor.note_floor(chat, "strict")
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

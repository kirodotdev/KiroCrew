"""A chat's sandbox floor is noted under the session key its turns run on.

``chat_sandbox_floor`` keeps each floor by session key, and the provider factory reads it
by the key it starts. A restore reads the floor row before the link row, and a History
resume restores a channel link after the table read, so a floor noted at the floor's own
row would sit under the ``dashboard:`` key while the chat's turns run on its link. These
pin that the floor lands under the final key, and only past a resume's refusals.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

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
@pytest.mark.parametrize("builder", ["channel", "cron", "deleted-cron", "new-cron-run", "workflow"])
async def test_a_cold_manual_rebuild_restores_the_saved_floor(tmp_path, monkeypatch, builder):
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
    key = "slack:1785370133.085471" if builder == "channel" else f"cron:{job_id}"
    log = state.conversation_log
    await asyncio.to_thread(log.append, key, "user", "saved conversation")
    await asyncio.to_thread(log.update_metadata, key, {"sandbox_floor": "strict"})
    meta = await asyncio.to_thread(log.get_metadata, key)
    if builder == "channel":
        slot = surface_channel_session(state, {"key": key}, meta, [], session_key=key)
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
    expected_floor = "" if builder == "new-cron-run" else "strict"
    assert slot.sandbox_floor == expected_floor
    assert effective_session_key(slot) == key
    assert chat_sandbox_floor.floor_for(key) == expected_floor
    assert chat_sandbox_floor.session_tier("auto", key) == (expected_floor or "auto")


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


async def _run_child(manager, info, *, during=None):
    """Run *info* through its real start and its real end; the tier its session starts at."""
    from kiro_crew.subagent_manager.turn_session import _start_session

    tiers = []

    class Started(Exception):
        pass

    async def shared(run, key, agent):
        tiers.append(chat_sandbox_floor.session_tier("auto", key))
        raise Started

    async def inner(run, key):
        from kiro_crew import subagent_backend_guards as guards

        manager._create_shared_session = shared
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

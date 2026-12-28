"""One builder per saved chat: what opens a chat while the start still brings it back.

A click on a Bot, "Run now", an app's worker and a message from an app panel each build the
chat they name when it has no slot. While the startup restore owes that chat they wait and
get the saved one. Nobody puts a new chat over it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from members_dm_thread_helpers import CREW, _make_members_app
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    HeldRestore,
    next_start,
    open_also,
    open_bot_thread,
    registry_keys,
    restore,
    saved_home,
    transcript_path,
    waits_for,
    waits_for_the_last_chat,
    write_chat,
)
from test_mcp_apps_message_endpoint import _cbs, _msg_body, _spool_record

from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK
from kiro_crew.apps.worker_slots import acquire_worker_slot
from kiro_crew.dashboard import chat_persistence, cron_inject, owed_tabs
from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
from kiro_crew.dashboard.handlers import mcp_apps
from kiro_crew.dashboard.handlers.cron import api_cron_to_chat
from kiro_crew.dashboard.workflow_inject import inject_bound_workflow_result
from kiro_crew.mcp_gateway import apps
from kiro_crew.testing.wait import await_until

SAVED = "The saved chat"


@pytest.fixture
def home(tmp_path, monkeypatch):
    saved_home(tmp_path, monkeypatch)
    write_chat(tmp_path, B, title=SAVED)
    write_chat(tmp_path, C, title=SAVED)
    return tmp_path


async def _gets_the_saved_chat(state, held, key: str, call):
    """Run *call* while chat *key* is unbuilt: it waits, and the restore's slot is the only one."""
    task = asyncio.create_task(call)
    try:
        await waits_for(state, key, task)
        await held.go()
        answer = await await_until(task, what="the call")
    finally:
        task.cancel()
    slot = state.get_slot(key)
    assert slot is not None and slot.title == SAVED
    return answer


# ── The guard ──


@pytest.mark.asyncio
async def test_a_named_create_never_replaces_a_chat_that_is_coming_back(home, monkeypatch):
    state = next_start(home)
    with pytest.raises(owed_tabs.ChatStillLoading):
        # Before the registry is read, any name may be a saved chat's.
        state.get_or_create_slot("some-name")
    async with HeldRestore(state, monkeypatch, at=B) as held:
        for key in (B, C):
            with pytest.raises(owed_tabs.ChatStillLoading):
                state.get_or_create_slot(key)
        assert state.get_or_create_slot(A) is state._slots[A]
        assert state.get_or_create_slot("some-name").key == "some-name"
        assert state.get_or_create_slot().key not in (B, C)
        await held.go()
    assert [state.get_or_create_slot(key).title for key in (B, C)] == [SAVED, SAVED]


@pytest.mark.asyncio
async def test_a_create_after_a_stop_leaves_the_saved_chat_alone(home, monkeypatch):
    state = next_start(home)
    before = transcript_path(state, C).read_bytes()
    async with HeldRestore(state, monkeypatch, at=B) as held:
        await held.stop()
        with pytest.raises(owed_tabs.ChatStillLoading):
            state.get_or_create_slot(C)
        await asyncio.to_thread(state._flush_dirty_slots)
    assert transcript_path(state, C).read_bytes() == before
    assert C in registry_keys(home)


# ── Reopening by name ──


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [C, FILED])
async def test_a_reopen_by_name_gets_the_restores_slot(home, monkeypatch, key):
    write_chat(home, FILED, title=SAVED, folder_id="f1")
    state = next_start(home)
    builds: list[str] = []
    real = chat_persistence._prefetch_rehydrate_inputs
    monkeypatch.setattr(
        chat_persistence,
        "_prefetch_rehydrate_inputs",
        lambda log, name, *a, **kw: builds.append(name) or real(log, name, *a, **kw),
    )
    async with HeldRestore(state, monkeypatch, at=A) as held:
        reopen = chat_persistence.rehydrate_slot_from_history_async(state, key)
        assert await _gets_the_saved_chat(state, held, key, reopen) is state.get_slot(key)
    assert len([name for name in builds if key in name]) <= 1


@pytest.mark.asyncio
async def test_a_reopen_after_a_stop_is_told_that_the_chat_is_loading(home, monkeypatch):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        await held.stop()
        with pytest.raises(owed_tabs.ChatStillLoading):
            await chat_persistence.rehydrate_slot_from_history_async(state, C)
        with pytest.raises(owed_tabs.ChatStillLoading):
            await resume_slot_from_history(state, name=C)
    assert C not in state._slots


@pytest.mark.asyncio
async def test_a_resume_from_older_sessions_gets_the_restores_slot(home, monkeypatch):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        outcome = await _gets_the_saved_chat(
            state, held, C, resume_slot_from_history(state, name=C)
        )
        assert outcome.refusal is None
        assert outcome.slot is state.get_slot(C)
        assert outcome.already_live


# ── Who builds a chat when it has no slot ──


@pytest.mark.asyncio
async def test_a_click_on_a_bot_opens_its_saved_thread(home, monkeypatch):
    key = open_bot_thread(home, CREW, title=SAVED)
    state = next_start(home)

    async def _click(client) -> tuple[int, dict]:
        response = await client.post(f"/api/members/{CREW}/thread")
        return response.status, await response.json()

    async with TestClient(TestServer(_make_members_app(state))) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            task = asyncio.create_task(_click(client))
            await waits_for(state, key, task)
            await held.go()
            status, body = await await_until(task, what="the click")
    assert status == 200, body
    slot = state.get_slot(key)
    assert slot is not None and [row["content"] for row in slot.messages][:1] == [f"hello {key}"]


JOB = "j1"


def _write_cron_tab(home) -> str:
    log = next_start(home).conversation_log
    log.append(f"cron:{JOB}", "user", "the first run")
    log.append(f"cron:{JOB}", "assistant", "its result")
    log.update_metadata(
        f"cron:{JOB}", {"title": SAVED, "linked_session_key": f"cron:{JOB}", "pinned": True}
    )
    open_also(home, f"cron-{JOB}")
    return f"cron-{JOB}"


def _job(**over) -> SimpleNamespace:
    fields = {
        "id": JOB,
        "name": "Nightly",
        "persistent_session": True,
        "hide_in_chat": False,
        "new_chat_per_run": False,
        "on_tab_close": "resume",
        "member_id": "",
        "agent_id": "",
        "memory_store": "",
        "last_result": "its result",
        "last_run": 0.0,
        "chat_folder_id": "",
        **over,
    }
    return SimpleNamespace(**fields)


@pytest.mark.asyncio
async def test_run_now_uses_the_jobs_saved_tab(home, monkeypatch):
    key = await asyncio.to_thread(_write_cron_tab, home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        task = asyncio.create_task(cron_inject.ensure_cron_slot(state, _job()))
        await waits_for(state, key, task)
        await held.go()
        await await_until(task, what="the run's tab")
    slot = state.get_slot(key)
    assert slot.pinned
    assert [row["content"] for row in slot.messages] == ["the first run", "its result"]


@pytest.mark.asyncio
async def test_opening_a_deleted_jobs_result_uses_its_saved_tab(home, monkeypatch):
    key = await asyncio.to_thread(_write_cron_tab, home)
    state = next_start(home)

    async def _no_jobs(**_kw):
        return []

    state.crons = SimpleNamespace(list_jobs=lambda **_kw: [], list_jobs_async=_no_jobs)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            task = asyncio.create_task(client.post(f"/api/crons/{JOB}/to-chat"))
            await waits_for(state, key, task)
            await held.go()
            assert (await await_until(task, what="the click")).status == 200
    assert state.get_slot(key).pinned


def _ended_by_the_restart(key: str) -> dict:
    """What the gateway that loads a run the restart ended delivers, once."""
    return {"session_key": f"dashboard:{key}", "run_id": "r1", "status": "error"}


def _says_the_notice(slot) -> bool:
    return [(row.get("meta") or {}).get("kind") for row in slot.messages][-1] == "workflow_result"


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False], ids=["read again", "never read"])
async def test_a_workflows_notice_outlasts_a_chat_the_restore_could_not_read(
    home, monkeypatch, readable
):
    state = next_start(home)
    log, real = state.conversation_log, state.conversation_log.get_metadata_status
    locked = {B}
    monkeypatch.setattr(
        log,
        "get_metadata_status",
        lambda key: ({}, False) if any(name in key for name in locked) else real(key),
    )
    # Parked behind the chat whose file was locked when its turn came.
    async with HeldRestore(state, monkeypatch, at=C) as held:
        assert B not in state._slots
        notice = asyncio.create_task(
            inject_bound_workflow_result(state, "r1", _ended_by_the_restart(B))
        )
        await waits_for_the_last_chat(state, notice)
        if readable:
            locked.clear()
        await held.go()
        assert await await_until(notice, what="the notice") is True
    shown = state.get_slot(B if readable else "workflow-r1")
    assert shown is not None and _says_the_notice(shown)


@pytest.mark.asyncio
async def test_a_workflows_notice_a_stop_cuts_off_is_in_the_log(home, monkeypatch, caplog):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        notice = asyncio.create_task(
            inject_bound_workflow_result(state, "r1", _ended_by_the_restart(C))
        )
        await waits_for(state, C, notice)
        await held.stop()
        assert await await_until(notice, what="the notice") is False
    assert "workflow r1" in caplog.text


APP = "probe"
APP_KEY = f"{APP}-job-1"


def _write_app_chat(home, app: str = APP) -> None:
    write_chat(home, APP_KEY, title=SAVED, app=app, origin="app")
    open_also(home, APP_KEY)


@pytest.mark.asyncio
async def test_an_apps_worker_continues_its_saved_chat(home, monkeypatch):
    _write_app_chat(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        lease = await _gets_the_saved_chat(
            state, held, APP_KEY, acquire_worker_slot(state, APP, APP_KEY, project=str(home))
        )
        assert lease.slot is state.get_slot(APP_KEY)
        await lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["open", "restore"])
async def test_an_app_opening_its_saved_chat_gets_it(home, monkeypatch, verb):
    _write_app_chat(home)
    state = next_start(home)
    sdk = ChatSlotSDK(APP)
    call = (
        sdk.open(state, APP_KEY)
        if verb == "open"
        else sdk.restore(state, APP_KEY, adopt_closed=False)
    )
    async with HeldRestore(state, monkeypatch, at=A) as held:
        answer = await _gets_the_saved_chat(state, held, APP_KEY, call)
    slot, created = answer if verb == "open" else (answer, False)
    assert slot is state.get_slot(APP_KEY)
    assert not created


@pytest.mark.asyncio
async def test_an_app_never_waits_for_another_owners_chat(home, monkeypatch):
    _write_app_chat(home, app="someone-else")
    state = next_start(home)
    sdk = ChatSlotSDK(APP)
    async with HeldRestore(state, monkeypatch, at=A):
        with pytest.raises(ChatSlotRefused):
            await await_until(asyncio.create_task(sdk.open(state, APP_KEY)), what="the refusal")
        assert await sdk.restore(state, APP_KEY, adopt_closed=True) is None
        assert not owed_tabs.asked_for(state, APP_KEY)


@pytest.mark.asyncio
async def test_a_message_from_an_app_panel_reaches_its_saved_chat(home, monkeypatch):
    monkeypatch.setenv(apps.SPOOL_ENV, str(home / "mcp-apps"))
    monkeypatch.setattr(
        mcp_apps,
        "_message_limiter",
        mcp_apps._SpoolRateLimiter(
            mcp_apps._MESSAGE_MIN_INTERVAL_SECS, mcp_apps._MESSAGE_MAX_PER_SPOOL
        ),
    )
    turns: list[str] = []

    async def _run_chat(_state, slot, message, **_kw):
        turns.append(slot.title)
        slot.append("done", "", "done", broadcast=False)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _run_chat)
    state = next_start(home)

    @web.middleware
    async def _the_owner(request, handler):
        request["user"], request["app"] = "local-app", ""
        return await handler(request)

    app = web.Application(middlewares=[_the_owner])
    app["state"] = state
    app.router.add_post("/api/mcp-apps/message", mcp_apps.api_mcp_apps_message)
    session = f"dashboard:{C}"
    spool_id = _spool_record(session)
    async with TestClient(TestServer(app)) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            response = await _gets_the_saved_chat(
                state,
                held,
                C,
                client.post(
                    "/api/mcp-apps/message",
                    headers={"X-Session-Key": session},
                    json=_msg_body(spool_id, _cbs(spool_id)),
                ),
            )
            assert response.status == 200, await response.text()
            slot = state.get_slot(C)
            if slot.task is not None:
                await await_until(slot.task, what="the turn")
    assert any("clicked Acknowledge" in str(row["content"]) for row in slot.messages)
    assert turns == [SAVED]


# ── A worker and the Bot or conductor that made it ──


@pytest.mark.asyncio
async def test_a_bot_gets_a_report_its_worker_made_before_its_thread_was_back(home, monkeypatch):
    from kiro_crew.dashboard import mate_pending_reports, mate_thread_wakes

    key = open_bot_thread(home, CREW, title=SAVED)
    write_chat(home, A, title="The worker", created_by=key)
    woken: list[str] = []
    monkeypatch.setattr(
        mate_thread_wakes, "schedule_flush", lambda _state, thread: woken.append(thread)
    )
    monkeypatch.setattr(mate_thread_wakes, "_lineage_names", lambda _slot, creator: creator == key)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=key) as held:
        worker = state.get_slot(A)
        assert worker is not None and key not in state._slots
        worker._created_by = key
        mate_thread_wakes.note_turn_end(state, worker, "The report is ready.")
        assert owed_tabs.asked_for(state, key)
        # A stop before the thread is back keeps it for the next start.
        assert await mate_thread_wakes.drain_pending_writes(state)
        saved = await asyncio.to_thread(
            lambda: mate_pending_reports.load(mate_pending_reports.record_path())
        )
        assert saved[key][A]["reply"] == "The report is ready."
        woken.clear()
        await held.go()
        (report,) = mate_thread_wakes._pending(state)[key].values()
    assert (report["key"], report["reply"]) == (A, "The report is ready.")
    assert set(woken) == {key}


@pytest.mark.asyncio
async def test_a_worker_somebody_opens_has_its_conductors_trust_before_the_rest_is_back(
    home, monkeypatch
):
    from kiro_crew.dashboard import approval_inheritance, chat_trust_restart, session_control

    conductor = C
    monkeypatch.setattr(
        session_control, "_creation_parent", lambda key: conductor if key == B else ""
    )
    monkeypatch.setattr(
        approval_inheritance, "_verified_child", lambda child, parent: child.key == B
    )
    write_chat(home, B, created_by=conductor)
    before = next_start(home)
    await restore(before)
    slot = before.get_slot(conductor)
    slot._mode_own_pick = slot._trust_owner_set = slot._trust = True
    assert await asyncio.to_thread(chat_trust_restart.record, before)
    # Many chats stand before the conductor in the next start.
    open_also(home, *(late := [f"chat-9-170000010{n}" for n in range(3)]))
    for key in late:
        write_chat(home, key)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        owed_tabs.ask(state, B)
        seen: list[tuple[str, bool]] = []
        real = chat_trust_restart.restore_or_report

        async def _last_pass(st, held_modes):
            seen.append((B, st.get_slot(B)._trust))
            await real(st, held_modes)

        monkeypatch.setattr(chat_trust_restart, "restore_or_report", _last_pass)
        await held.go()
    assert seen == [(B, True)], "the worker had to wait for the last chat"
    assert not state.get_slot(B)._trust_owner_set


@pytest.mark.asyncio
async def test_closing_a_conductor_takes_the_workers_still_coming_back(home, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, session_managers

    def _line(state, key):
        live = frozenset(state._slots)
        return (live - {key}, live) if key == A else None

    monkeypatch.setattr(chat_handlers, "_conductor_line", _line)
    monkeypatch.setattr(session_managers, "holder", lambda _slot: A)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        close = asyncio.create_task(chat_handlers.close_as_person(state, state.get_slot(A), A))
        await waits_for_the_last_chat(state, close)
        assert A in state._slots
        await held.go()
        closed, failed = await await_until(close, what="the close")
    assert (sorted(closed), failed) == ([B, C], [])


@pytest.mark.asyncio
async def test_a_plain_chat_closes_without_waiting_for_the_others(home, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B):
        close = asyncio.create_task(chat_handlers.close_as_person(state, state.get_slot(A), A))
        assert await await_until(close, what="the close") == ([], [])
        assert A not in state._slots and B not in state._slots


@pytest.mark.asyncio
async def test_a_welcome_is_prepared_once_the_thread_on_screen_is_back(home, monkeypatch):
    from kiro_crew.dashboard import warm_task_brief
    from kiro_crew.dashboard.slot_retention import note_foreground

    prepared: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        warm_task_brief,
        "_start_brief",
        lambda st, key, _seen_at: prepared.append((key, st.get_slot(key) is not None)),
    )
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        for key in (B, C):
            # The owner looks at one thread, then at the next: only the last is on screen.
            warm_task_brief.handle_focus_frame(state, 1, key)
            note_foreground(state, 1, key)
        assert prepared == []
        await held.go()
    assert prepared == [(C, True)]

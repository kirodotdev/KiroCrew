"""The end of a remote credential, stage by stage (``dashboard.remote_woken``): what a failed
write, a restart, a Resume or a moved chat in the middle of it may not lose, count twice or let
through."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import test_remote_woken as woken
from test_crew_pause import _req
from test_remote_ended import _restarted, _typed

from kiro_crew import crew_pause
from kiro_crew.dashboard import (
    chat_resume_all,
    mate_thread_wakes,
    owed_tabs,
    remote_ended,
    remote_woken,
    restart_resume,
    webhook_inbox,
    webhook_wake_inbox,
)
from kiro_crew.dashboard.handlers import crew_pause as handler
from kiro_crew.dashboard.handlers import guide_turn_origin, members_thread
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until, finished

BOT, GRANT = woken.BOT, woken.GRANT
routes, ending, _store = woken.routes, woken.ending, woken._store


@pytest.fixture
def kit(ending, monkeypatch):
    """The Bot works for the credential, by a mark that is on disk."""
    woken._Trees(monkeypatch)
    monkeypatch.setattr(remote_woken, "_woken", {})
    monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "changed", lambda _state: 1)
    return ending


async def _marked(kit: Any) -> None:
    assert await remote_woken.mark(kit.state, BOT, GRANT, 0) is True


def _idle(kit: Any) -> None:
    for slot in kit.slots.values():
        slot.running = False
    for row in kit.rows:
        row["running"] = row["pending_approval"] = False


async def _restart(kit: Any, monkeypatch) -> None:
    """The gateway dies here, and the next one starts on what is on disk."""
    await woken._stop(kit)
    _idle(kit)
    kit.state._remote_woken_watch = None
    woken._again(monkeypatch)
    crew_pause._loaded_from = None
    await woken._run(kit)


def _dropped(kit: Any) -> list[int]:
    return [meta["dropped"] for meta in kit.calls["notice"] if "dropped" in meta]


async def _applied(kit: Any) -> None:
    await async_wait_until(woken._applied, ignoring=(PermissionError,))


# ── a restart ────────────────────────────────────────────────────────────────


@pytest.fixture
def boot(kit, monkeypatch):
    """``resume_after_restart`` on a record of three cut chats; the sets it starts."""
    started: list[set[str]] = []

    async def nothing(*_a: Any, **_k: Any) -> None:
        return None

    from kiro_crew.dashboard import approval_news, crash_marks, pending_restart
    from kiro_crew.mcp_gateway import live_manager

    names = [BOT, "w1", "other"]
    monkeypatch.setattr(restart_resume, "take_intent_ordered", lambda: list(names))
    monkeypatch.setattr(restart_resume, "take_stop_cut_by_update_ordered", lambda: [])
    monkeypatch.setattr(restart_resume, "log_last_stop", lambda *_a: None)
    monkeypatch.setattr(restart_resume, "_cut_since", lambda: 0.0)
    monkeypatch.setattr(restart_resume, "_restore_owner_action_notes", nothing)
    monkeypatch.setattr(approval_news, "take_after_start", nothing)
    monkeypatch.setattr(crash_marks, "restore_step_ended", lambda _step: None)
    monkeypatch.setattr(pending_restart, "continue_after_restart", nothing)
    monkeypatch.setattr(live_manager, "wait_for_boot_apply", nothing)
    monkeypatch.setattr(chat_resume_all, "push_held_rows", lambda _state: None)

    def start(_state: Any, _claims: Any, **kw: Any) -> tuple[int, dict[str, Any]]:
        started.append(set(kw["only"]))
        return 200, {"total": len(kw["only"])}

    monkeypatch.setattr(chat_resume_all, "start_resume_all", start)
    return started


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["grants", "pause"])
async def test_a_restart_holds_back_only_the_bot_whose_credential_is_in_doubt(
    kit, boot, monkeypatch, fault
) -> None:
    await _marked(kit)
    _idle(kit)
    broken, real = [True], crew_pause._commit

    def commit(*args: Any, **kwargs: Any) -> None:
        if broken and fault == "pause":
            raise OSError("disk full")
        real(*args, **kwargs)

    monkeypatch.setattr(crew_pause, "_commit", commit)
    if fault == "grants":
        kit.grants.ends.clear()  # the record of grants cannot be read
    else:
        kit.grants.ends[GRANT] = 0
    await woken._run(kit)
    await restart_resume.resume_after_restart(kit.state)
    assert boot == [{"other"}]  # at once, and without the Bot and its worker
    assert restart_resume.resume_comes_first(kit.state, BOT) is True
    if fault == "grants":
        assert {BOT, "w1"} <= set(kit.state._boot_resume_held)  # the next stop records them again
        kit.grants.ends[GRANT] = 2**40
        remote_woken._watch(kit.state).look.set()
        await async_wait_until(lambda: len(boot) == 2)
        assert boot[1] == {BOT, "w1"} and not crew_pause.root_paused(BOT)
    else:  # it has ended: both turns are dropped, and counted before the pause is on disk
        await async_wait_until(lambda: not restart_resume.still_to_resume(kit.state))
        assert len(remote_woken._woken[BOT]["done"]) == 2
        broken.clear()
        await async_wait_until(lambda: crew_pause.root_paused(BOT))
        assert len(boot) == 1
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_with_no_woken_bot_the_cut_chats_go_on_at_once(kit, boot, monkeypatch) -> None:
    monkeypatch.setattr(owed_tabs, "over", lambda _state: False)  # the tabs are not back yet
    await woken._run(kit)
    await finished(restart_resume.resume_after_restart(kit.state), "the resume")
    assert boot == [{BOT, "w1", "other"}]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_an_end_told_during_the_restore_outlasts_a_restart(kit, monkeypatch) -> None:
    """The owner paused the credential and gave it back before the next start."""
    await _marked(kit)
    monkeypatch.setattr(owed_tabs, "over", lambda _state: False)
    await woken._run(kit)
    before = woken._stored()
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: woken._stored() != before, ignoring=(PermissionError,))
    await woken._stop(kit)
    woken._again(monkeypatch)
    assert await remote_woken.mark(kit.state, BOT, GRANT, 0) is False
    monkeypatch.setattr(owed_tabs, "over", lambda _state: True)
    await _restart(kit, monkeypatch)
    await async_wait_until(lambda: crew_pause.root_paused(BOT))
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_turn_is_counted_on_disk_before_it_is_stopped(kit, monkeypatch) -> None:
    """Two restarts on the way, and each dropped piece is still counted once."""
    await _marked(kit)
    for key in (BOT, "w1", "w2"):
        kit.slots[key].messages = [{"role": "user", "content": f"the work of {key}"}]
    at_stop: dict[str, str] = {}
    from kiro_crew.dashboard import chat_handlers

    async def stop(_state: Any, slot: Any, **_kw: Any) -> dict[str, Any]:
        at_stop.setdefault(slot.key, json.dumps(woken._stored()))
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: "w2" in at_stop)
    for key in (BOT, "w1", "w2"):  # w2 waited for an approval when the pause came
        assert f"the work of {key}" in at_stop[key]
    await _restart(kit, monkeypatch)
    await _restart(kit, monkeypatch)
    await _applied(kit)
    assert _dropped(kit) == [3]
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["held", "waits for its place in the run"])
async def test_a_turn_that_only_a_restart_cut_is_counted_once(kit, monkeypatch, where) -> None:
    """The gateway stopped before the end was told, or before it counted: w1 runs nowhere now, and
    no resume starts its turn later, not even after the owner's Resume."""
    await _marked(kit)
    kit.slots["w1"].messages = [{"role": "user", "content": "the work of w1"}]
    _idle(kit)
    monkeypatch.setattr(owed_tabs, "expected", lambda _state: True)
    monkeypatch.setattr(remote_woken, "RESTORE_LOOK_SECS", 0.01)  # flake-ok: a pace, not a deadline
    kit.grants.ends[GRANT] = 0
    await woken._run(kit)
    await async_wait_until(lambda: remote_woken._woken[BOT]["stage"] == remote_woken.ENDED)
    looks = len(kit.looks)
    await async_wait_until(lambda: len(kit.looks) > looks + 4)
    assert not remote_woken._watch(kit.state).ending  # no look began to apply the end
    assert crew_pause.record(BOT) is None  # which turns were cut is not read yet
    if where == "held":
        kit.state._boot_resume_held = ["w1", "other"]
    else:
        setattr(kit.state, chat_resume_all._WAITING_ATTR, {"w1", "other"})
    setattr(kit.state, restart_resume._TAKEN_ATTR, True)
    await async_wait_until(lambda: crew_pause.root_paused(BOT))
    assert restart_resume.still_to_resume(kit.state) == {"other"}
    await _restart(kit, monkeypatch)
    await _applied(kit)
    assert _dropped(kit) == [1]
    items = [meta["items"] for meta in kit.calls["notice"] if "dropped" in meta]
    assert items == [[{"kind": "worker", "text": "the work of w1"}]]
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("stops", [1, 2])
async def test_an_ordinary_stop_counts_the_turns_it_cuts(kit, monkeypatch, tmp_path, stops) -> None:
    """The next start resumes no turn that such a stop cut, so only the stop itself can count it."""
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    await _marked(kit)
    for key in (BOT, "w1", "w2", "other"):
        kit.slots[key].messages = [{"role": "user", "content": f"the work of {key}"}]
        kit.slots[key]._turn_in_flight_generation = 1
    kit.slots["w2"]._turn_owner_sent = True  # the end stops it, and drops no work of its own
    kit.grants.ends[GRANT] = 0
    remote_woken.grant_ended(kit.state, GRANT)
    for _ in range(stops):
        await restart_resume.record_running_slots(kit.state, stop=True)
        _idle(kit)
        for slot in kit.slots.values():
            slot._turn_in_flight_generation = 0
        monkeypatch.setattr(owed_tabs, "over", lambda _state: False)  # stopped again before it acts
        await _restart(kit, monkeypatch)
    monkeypatch.setattr(owed_tabs, "over", lambda _state: True)
    remote_woken._watch(kit.state).look.set()
    await _applied(kit)
    assert _dropped(kit) == [2]
    items = [meta["items"] for meta in kit.calls["notice"] if "dropped" in meta]
    assert sorted(one["text"] for one in items[0]) == [f"the work of {BOT}", "the work of w1"]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_stop_while_the_credential_works_counts_nothing(kit, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    await _marked(kit)
    kit.slots["w1"]._turn_in_flight_generation = 1
    await restart_resume.record_running_slots(kit.state, stop=True)
    assert restart_resume.read_last_stop() == ["w1"]
    assert woken._stored()[BOT]["done"] == []


@pytest.mark.asyncio
async def test_a_count_that_fails_does_not_hold_the_stop(kit, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    await _marked(kit)
    kit.slots["w1"]._turn_in_flight_generation = 1
    remote_woken.grant_ended(kit.state, GRANT)

    def refuses(*_a: Any) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(remote_woken, "_write", refuses)
    await restart_resume.record_running_slots(kit.state, stop=True)
    assert restart_resume.read_last_stop() == ["w1"]


@pytest.mark.asyncio
async def test_a_record_that_goes_meanwhile_does_not_stop_the_count_of_others(
    kit, monkeypatch
) -> None:
    await _marked(kit)
    row = {**remote_woken._woken[BOT], "stage": remote_woken.ENDED}
    monkeypatch.setattr(remote_woken, "_woken", {"gone": row, BOT: row})

    async def sessions(_state: Any, root: str) -> list[str]:
        if root == "gone":
            remote_woken._woken.pop("gone")
            return ["other"]
        return [BOT, "w1"]

    monkeypatch.setattr(remote_woken, "_sessions", sessions)
    await remote_woken.count_cut(kit.state, {"other", "w1"})
    assert len(woken._stored()[BOT]["done"]) == 1


@pytest.mark.asyncio
async def test_a_resume_that_waits_starts_no_turn_that_was_let_go(kit, boot, monkeypatch) -> None:
    """The run waits for the memory, or behind a run of the owner's, past the whole end."""
    from kiro_crew.dashboard import chat_handlers

    ready, resumed = asyncio.Event(), []

    async def wait(_state: Any) -> None:
        await ready.wait()

    async def go_on(_state: Any, slot: Any, *, replaced: Any, **_kw: Any) -> None:
        if replaced():
            raise chat_handlers.SlotContinueRefusal("not found", "slot_not_found", status=404)
        resumed.append(slot.key)

    async def loaded(_slot: Any) -> None:
        return None

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", wait)
    monkeypatch.setattr(chat_resume_all, "load_window_off_loop", loaded)
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", go_on)
    monkeypatch.setattr(chat_handlers, "_slot_replaced_while_queued", lambda *_a: False)
    slots = [(key, _ChatSlot(key)) for key in ("w1", "other")]
    outcome: dict[str, Any] = {"resumed": [], "skipped": [], "failed": []}
    run = asyncio.create_task(chat_resume_all._resume_candidates(kit.state, slots, {}, outcome))
    await async_wait_until(lambda: restart_resume.still_to_resume(kit.state) == {"w1", "other"})
    kit.state._boot_resume_held = ["w2", "late"]
    monkeypatch.setattr(chat_resume_all, "start_resume_all", lambda *_a, **_k: (409, {}))
    monkeypatch.setattr(kit.state, chat_resume_all._RUN_ATTR, (run, "r", 2), raising=False)
    behind = asyncio.create_task(restart_resume._start_resume(kit.state, ["w2"]))
    await asyncio.sleep(0)
    restart_resume.let_go(kit.state, ["w1", "w2"])
    ready.set()
    await finished(asyncio.gather(run, behind), "both runs")
    assert resumed == ["other"] and outcome["skipped"] == [{"slot": "w1", "code": "slot_not_found"}]
    assert boot == [] and kit.state._boot_resume_held == ["late"]


@pytest.mark.asyncio
async def test_a_session_with_only_a_background_job_loses_no_turn(kit, monkeypatch) -> None:
    await _marked(kit)
    _idle(kit)
    monkeypatch.setattr(
        handler.crew_pause_jobs, "jobs_run", lambda _state, slot: getattr(slot, "key", "") == "w1"
    )
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await _applied(kit)
    assert ("w1" in crew_pause.record(BOT)["tree"]) and _dropped(kit) == []
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_worker_is_not_continued_while_the_end_still_stops_it(kit, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import continue_turn

    await _marked(kit)
    crew_pause.pause(BOT, ["w1"], ["w1"], owner_only=True)
    monkeypatch.setattr(chat_handlers, "relay_archive_refusal", lambda _slot: None)
    slot = _ChatSlot("w1")
    kit.slots["w1"] = slot
    remote_woken._tell(GRANT, "")
    resp = await continue_turn.api_chat_slot_continue(_req(kit.state, "w1"))
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    assert crew_pause.holds_turn("w1")


# ── a write that fails ───────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_while_the_end_is_not_off_the_disk_no_resume_and_one_notice(
    routes, kit, monkeypatch, restart
) -> None:
    await _marked(kit)
    real, broken, refused = remote_woken.atomic_write, [True], []

    def write(path: Any, text: str, **kwargs: Any) -> None:
        if broken and json.loads(text)[BOT]["stage"] == "over":
            refused.append(text)
            raise OSError("disk full")
        real(path, text, **kwargs)

    monkeypatch.setattr(remote_woken, "atomic_write", write)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: "w2" in kit.refused)
    _idle(kit)
    await async_wait_until(lambda: len(refused) > 1)
    resp = await routes.handler.api_crew_resume(_req(kit.state, BOT))
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    if restart:
        await _restart(kit, monkeypatch)
    broken.clear()
    await _applied(kit)
    assert _dropped(kit) == [3]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_typed_turn_whose_continue_could_not_be_saved_is_still_owed(
    routes, kit, monkeypatch
) -> None:
    await _marked(kit)
    kit.slots["w1"]._turn_owner_sent = True
    real, calls = crew_pause.pause, []
    # It took the place of a turn that nobody typed while the pause was written.
    first = [{BOT, "w1"}]
    typed = handler._not_typed
    monkeypatch.setattr(
        handler, "_not_typed", lambda st, keys: first.pop() if keys and first else typed(st, keys)
    )

    def pause(root: str, tree: Any, stopped: Any, ended: Any = (), **kw: Any) -> Any:
        if stopped == ["w1"] and not tree and len(calls) < 2:
            calls.append(stopped)
            raise OSError("disk full")
        return real(root, tree, stopped, ended, **kw)

    monkeypatch.setattr(crew_pause, "pause", pause)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: "w2" in kit.refused)
    assert len(calls) == 2
    _idle(kit)
    await _applied(kit)
    assert crew_pause.owes("w1")
    resp = await routes.handler.api_crew_resume(_req(kit.state, BOT))
    assert resp.status == 200 and kit.calls["continue"] == ["w1"]
    paused = [meta for meta in kit.calls["notice"] if meta.get("credential_ended")]
    assert len(paused) == 1
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("late", ["reports", "webhook_inbox", "webhook_wake_inbox"])
async def test_what_went_must_be_off_the_disk_before_the_end_is_over(
    kit, monkeypatch, late
) -> None:
    """A report's own record and a webhook's own inbox bring it back after a restart."""
    await _marked(kit)
    _idle(kit)
    written: list[bool] = []
    chat = _ChatSlot(BOT)
    kit.slots[BOT]._queue = chat._queue
    chat.queue_append("from a webhook", meta={DELIVERY_ID_META_KEY: "d-1"})
    asked: list[tuple[str, str]] = []
    for module in (webhook_inbox, webhook_wake_inbox):

        async def drop_card(key: str, delivery: str, name: str = module.__name__) -> bool:
            asked.append((name.rsplit(".", 1)[1], delivery))
            return bool(written) or not name.endswith("." + late)

        monkeypatch.setattr(module, "drop_card", drop_card)
    if late == "reports":
        kit.state._mate_wakes_generation, kit.state._mate_pending_written_generation = 2, 1

        async def refused(*_args: Any) -> bool:
            return bool(written)

        monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "_retry_written", refused)
    answers, real = [], remote_ended.saved

    async def saved(*args: Any) -> bool:
        answers.append(await real(*args))
        return answers[-1]

    monkeypatch.setattr(remote_ended, "saved", saved)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: (late, "d-1") in asked or late == "reports")
    looks = len(kit.looks)
    remote_woken._watch(kit.state).look.set()
    await async_wait_until(lambda: len(kit.looks) > looks and chat._queue == [])
    tried = len(answers)
    await async_wait_until(lambda: len(answers) > tried + 4)  # an end that is over asks no more
    assert not any(answers)
    assert remote_woken._woken[BOT]
    written.append(True)
    kit.state._mate_pending_written_generation = 2
    await _applied(kit)
    assert _dropped(kit) == [1]
    await woken._stop(kit)


# ── Resume ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_what_comes_in_while_resume_lifts_the_pause_does_not_run(
    routes, kit, monkeypatch
) -> None:
    await _marked(kit)
    _idle(kit)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await _applied(kit)
    real, looks = remote_ended.saved, []

    async def saved(*args: Any) -> bool:
        looks.append(1)
        if len(looks) == 1:
            mate_thread_wakes._user_actions(kit.state)[BOT] = ["[User action] x"]
            guide_turn_origin.queue_answered_card(kit.state, BOT, "card-1")
            # A turn that nobody typed and that gets here now ends, and nobody is owed it.
            assert crew_pause.holds_turn("w1") and crew_pause.owe_turn("w1") is True
        return await real(*args)

    monkeypatch.setattr(remote_ended, "saved", saved)
    waiting: list[Any] = []
    monkeypatch.setattr(
        handler,
        "_flush_bot_wakes",
        lambda state, _root: waiting.append(dict(mate_thread_wakes._user_actions(state))),
    )
    resp = await routes.handler.api_crew_resume(_req(kit.state, BOT))
    assert resp.status == 200 and waiting == [{}]
    assert guide_turn_origin.take_answered_cards(kit.state, BOT) == []
    assert _dropped(kit) == [1]
    assert not crew_pause.holds_turn("w1")
    await woken._stop(kit)


@pytest.mark.parametrize("again", ["a turn is left", "a restart"])
def test_a_pause_after_the_resume_of_an_end_is_an_ordinary_one(again) -> None:
    """The Resume dropped what was void. What a later Pause stops or refuses goes on after it."""
    crew_pause.pause("root", ["w1", "w2"], ["w1"], owner_only=True)
    crew_pause.resume("root")
    if again == "a restart":
        crew_pause._loaded_from = None
        crew_pause.load()
    else:
        crew_pause.forget_resuming(["w1"], root="root", pending=["w1"])
    assert crew_pause.owes("w1") and not crew_pause.void_roots("w1")
    crew_pause.pause("root", ["w1", "w2"], [])  # the owner presses Pause
    assert "owner_only" not in crew_pause.record("root")
    assert crew_pause.owe_turn("w2") is True and crew_pause.owes("w2")


@pytest.mark.asyncio
async def test_resume_names_the_unfinished_stop_before_the_memory(routes, kit, monkeypatch) -> None:
    await _marked(kit)
    crew_pause.pause(BOT, ["w1"], ["w1"], owner_only=True)
    remote_woken.grant_ended(kit.state, GRANT)

    async def not_ready(_state: Any) -> bool:
        return False

    monkeypatch.setattr(handler, "memory_ready_for_drain", not_ready)
    resp = await routes.handler.api_crew_resume(_req(kit.state, BOT))
    assert json.loads(resp.text)["code"] == "still_stopping"


# ── the Bot, not its chat's key ──────────────────────────────────────────────

NEW = "member-ada--mem-two"


@pytest.mark.asyncio
async def test_the_end_follows_the_bot_to_its_new_chat(kit, monkeypatch) -> None:
    await _marked(kit)
    monkeypatch.setattr(members_thread.members_mod, "write_dm_binding", lambda *_a, **_k: None)
    previous = {"member": "ada", "slot_key": BOT}
    await woken._run(kit)
    await asyncio.to_thread(members_thread._bind_thread, "ada", "ada", previous, NEW, "two")
    remote_woken.grant_ended(kit.state, GRANT)
    assert remote_woken.limited(kit.state, "dashboard:w1") is True
    await async_wait_until(lambda: crew_pause.root_paused(NEW))
    seen = len(kit.refused)
    # What the old chat's workers run is the credential's still.
    await async_wait_until(lambda: "w2" in kit.refused[seen:])
    assert set(remote_woken._woken) == {NEW}
    _idle(kit)
    await _applied(kit)
    assert crew_pause.root_paused(NEW) and not crew_pause.root_paused(BOT)
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [remote_woken.ENDED, remote_woken.PAUSED_BOT])
async def test_a_bot_does_not_move_while_a_cut_turn_is_counted(kit, monkeypatch, stage) -> None:
    """Else the chat it had would be paused, or the count written for a chat it has no more."""
    await _marked(kit)
    _idle(kit)
    monkeypatch.setattr(members_thread.members_mod, "write_dm_binding", lambda *_a, **_k: None)
    previous = {"member": "ada", "slot_key": BOT}
    kit.slots[NEW] = _ChatSlot(NEW)  # open, so it is told
    real, moves = remote_woken._sessions, []
    turn_of = remote_woken.remote_ended.turn_of

    async def sessions(state: Any, root: str) -> list[str]:
        if not moves and remote_woken._woken[root]["stage"] == stage:
            kit.state._boot_resume_held = ["w1", "other"]
        return await real(state, root)

    async def counted(*args: Any) -> Any:
        if not moves:
            moves.append(1)
            try:
                await asyncio.to_thread(
                    members_thread._bind_thread, "ada", "ada", previous, NEW, "two"
                )
            except OSError:
                moves.append("refused")
        return await turn_of(*args)

    monkeypatch.setattr(remote_woken, "_sessions", sessions)
    monkeypatch.setattr(remote_woken.remote_ended, "turn_of", counted)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await _applied(kit)
    assert moves == [1, "refused"] and _dropped(kit) == [1]
    assert restart_resume.still_to_resume(kit.state) == {"other"}
    assert crew_pause.root_paused(BOT) and crew_pause.record(NEW) is None
    await woken._stop(kit)


# ── rows off the event loop ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_restored_chats_rows_are_read_before_its_queue_is_cut(kit, monkeypatch) -> None:
    await _marked(kit)
    _idle(kit)
    chat = _ChatSlot("w1")
    _typed(chat, "the owner's words")
    chat.queue_append("from a session")
    kit.slots["w1"]._queue = _restarted(chat)._queue
    read: list[str] = []

    async def load(slot: Any) -> None:
        if slot.key == "w1" and not read:
            assert len(slot._queue) == 2
        read.append(slot.key)

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", load)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: len(kit.slots["w1"]._queue) < 2)
    assert "w1" in read
    await woken._stop(kit)


def test_a_wake_that_names_no_sender_is_not_counted() -> None:
    from test_remote_ended import _state_of

    from kiro_crew.dashboard import remote_ended

    state = _state_of()
    mate_thread_wakes.app_wakes(state)[BOT] = {"": ["x1"], "mail": ["a1"]}
    assert not remote_ended.drop_rest(state, [BOT], [BOT], [])
    assert mate_thread_wakes.app_wakes(state) == {BOT: {"mail": ["a1"]}}

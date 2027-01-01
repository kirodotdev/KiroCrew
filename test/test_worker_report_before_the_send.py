"""A worker's report stays on the record until just before the Bot's turn is sent.

``wake_scenario`` runs real ``_run_chat`` turns and the real record writer. The gateway
dying is the record file as it was at that moment, read back by a fresh state
(``test_mate_pending_reports_restart``): what it holds is what the next start delivers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import wake_scenario
from off_loop_helpers import off_loop
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _restart,
    _settle,
    _State,
    woken,
)

from kiro_crew import history_turn_state
from kiro_crew.acp import request_limit_gate
from kiro_crew.acp.request_limit_admission import unsent_completion
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import mate_limited_reports as limited
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_pending_writer as writer
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import mate_welcome, turn_dispatch
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.session import SessionClosingError

#: The real one: the ``woken`` fixture has every wake turn reach the model at once.
_NOTE_WAKE = limited.note_wake


def _replies() -> list[str]:
    return sorted(e["reply"] for workers in off_loop(_kept).values() for e in workers.values())


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_the_record_keeps_the_reports_while_the_turn_is_prepared_and_not_once_sent(
    tmp_path, monkeypatch
):
    prepared, sent, wake = [], [], []

    def cut() -> bool:
        """Whether a gateway that dies now leaves the Bot's turn to resume."""
        turn = wake[0]
        path = turn.state.conversation_log._path(slot_history_key(turn.slot))
        saved = history_turn_state._load(history_turn_state.state_file(path.parent, path.stem))
        return "turn" in (saved or {})

    build, stream = chat_runner._turn_build_prompt, wake_scenario._Model.stream

    async def building(turn):
        if wakes.WORKER_REPORT_PREFIX in turn.message:
            wake.append(turn)
            prepared.append(("build", _replies(), off_loop(cut)))
        await build(turn)

    async def streaming(self, prompt, **kw):
        if "WORKER-RESULT-" in prompt and not sent:
            # The transport still waits: for its session, or at Kiro's request limit.
            prepared.append(("transport", _replies(), off_loop(cut)))
            await request_limit_gate.before_send()
            sent.append((_replies(), off_loop(cut)))
        async for event in stream(self, prompt, **kw):
            yield event

    monkeypatch.setattr(chat_runner, "_turn_build_prompt", building)
    monkeypatch.setattr(wake_scenario._Model, "stream", streaming)

    seen = await wake_scenario.run(tmp_path, None, 2)

    replies = ["WORKER-RESULT-1. All done.", "WORKER-RESULT-2. All done."]
    # A gateway that dies has them, and no cut turn that they would wait behind.
    assert prepared == [("build", replies, False), ("transport", replies, False)]
    assert sent == [([], True)], "one that dies from here on shows a cut turn, and gives none again"
    assert not off_loop(cut)
    assert (seen["told_once"], seen["owed_at_end"]) == (2, 0), seen


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("where", ["before-the-stream", "at-the-request-limit"])
@pytest.mark.asyncio
async def test_a_wake_stopped_before_its_prompt_was_sent_is_owed_and_given_once(
    tmp_path, monkeypatch, where
):
    stopped: list = []
    if where == "before-the-stream":
        gates, stop_pressed = chat_runner._turn_dispatch_gates, chat_runner._stop_pressed

        async def gating(turn):
            if wakes.WORKER_REPORT_PREFIX in turn.message and not stopped:
                stopped.append(turn)
            return await gates(turn)

        monkeypatch.setattr(chat_runner, "_turn_dispatch_gates", gating)
        monkeypatch.setattr(
            chat_runner, "_stop_pressed", lambda turn: turn in stopped or stop_pressed(turn)
        )
    else:
        stream = wake_scenario._Model.stream

        async def streaming(self, prompt, **kw):
            if "WORKER-RESULT-" in prompt and not stopped:
                stopped.append(prompt)
                yield unsent_completion()
                return
            async for event in stream(self, prompt, **kw):
                yield event

        monkeypatch.setattr(wake_scenario._Model, "stream", streaming)

    seen = await wake_scenario.run(tmp_path, None, 2)

    assert len(stopped) == 1
    assert seen["owed_after_wake"] == 2, "the reports are held again, and no turn repeats itself"
    assert (seen["told_once"], seen["owed_at_end"]) == (2, 0), seen


@pytest.fixture
def unsent(woken, monkeypatch):  # noqa: F811
    """``woken``, but each started turn stops short of sending its prompt."""
    started: list = []

    def dispatch(state, slot, prompt, **_kw):
        started.append((state, slot, prompt))

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    monkeypatch.setattr(limited, "note_wake", _NOTE_WAKE)
    return started


def _turn(state, slot, prompt, *, synthetic=True):
    return SimpleNamespace(
        state=state,
        slot=slot,
        message=prompt,
        _synthetic_payload=synthetic,
        _local_turn_marker_generation=1,
        _current_message=None,
    )


def _sending(state, slot, prompt, *, synthetic=True):
    """What the transport awaits before it sends *prompt* in *slot*."""
    send = limited.before_send(_turn(state, slot, prompt, synthetic=synthetic))
    return send and send[0]


async def _started(unsent) -> tuple:
    """A gateway whose Bot's turn for one report is being prepared."""
    state = _State()
    _report(state)
    await _settle()
    assert len(unsent) == 1
    return unsent[0]


@pytest.mark.asyncio
async def test_a_gateway_that_died_before_the_send_gives_the_report_once_at_the_next_start(unsent):
    died, _, _ = await _started(unsent)
    # A newer report of the same worker waits beside the one on its way.
    died.thread.running = True
    _report(died, reply="PR #13 is green")
    await _settle()
    kept = _kept()[THREAD]["chat-w1"]
    assert (kept["reply"], kept["turns"]) == ("PR #13 is green", 2)

    await _restart()
    assert len(unsent) == 2
    state, slot, prompt = unsent[1]
    assert "PR #13 is green" in prompt

    await _sending(state, slot, prompt)()
    assert _kept() == {}
    await _restart()
    assert len(unsent) == 2, "the model may have it: no start gives it again"


@pytest.mark.asyncio
async def test_a_prompt_whose_report_cannot_leave_the_record_is_not_sent(unsent, monkeypatch):
    state, slot, prompt = await _started(unsent)

    def no_space(*_args):
        raise OSError(28, "ENOSPC")

    with monkeypatch.context() as full:
        full.setattr(store, "save", no_space)
        with pytest.raises(RuntimeError, match="did not send it"):
            await _sending(state, slot, prompt)()

    limited._owe_again(state, slot)
    await _settle()
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]
    assert len(unsent) == 1, "it waits for the thread's next turn end, not in a loop"


@pytest.mark.parametrize("closing", [False, True], ids=["save-failed", "chat-closing"])
@pytest.mark.asyncio
async def test_a_report_stays_on_the_record_when_its_turn_cannot_be_marked(
    unsent, monkeypatch, closing
):
    state, slot, prompt = await _started(unsent)
    state.conversation_log = object()
    slot.is_closing = closing

    async def overtaken(*_args, **_kw):
        return False

    monkeypatch.setattr(chat_runner, "save_slot_off_loop", overtaken)
    slot.linked_session_key = THREAD
    with pytest.raises(RuntimeError, match="could not save"):
        await _sending(state, slot, prompt)()
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_stopping_gateway_keeps_the_report_and_sends_no_prompt(unsent, monkeypatch):
    state, slot, prompt = await _started(unsent)

    assert await wakes.drain_pending_writes(state)
    with pytest.raises(SessionClosingError):
        await _sending(state, slot, prompt)()
    with monkeypatch.context() as stopping:
        stopping.setattr(mate_welcome, "app_is_stopping", lambda _state: True)
        limited._owe_again(state, slot)
        await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]

    await _restart()
    assert len(unsent) == 2


@pytest.mark.asyncio
async def test_a_turn_cancelled_while_the_record_is_written_leaves_the_report_on_it(unsent):
    state, slot, prompt = await _started(unsent)
    sending = asyncio.create_task(_sending(state, slot, prompt)())
    await asyncio.sleep(0)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_another_turn_that_runs_first_takes_no_report_off_the_record(unsent):
    state, slot, prompt = await _started(unsent)
    asks = f"What does {wakes.WORKER_REPORT_PREFIX} mean?"
    assert _sending(state, slot, asks, synthetic=False) is None

    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_report_leaving_the_record_keeps_its_room_until_it_left(unsent, monkeypatch):
    state, slot, prompt = await _started(unsent)
    sizes: list[int] = []
    fits = store.fits

    def measured(pending):
        sizes.append(len(pending))
        return fits(pending)

    monkeypatch.setattr(store, "fits", measured)
    slot.running = True
    sending = asyncio.create_task(_sending(state, slot, prompt)())
    await asyncio.sleep(0)
    _report(state, worker="chat-w2", reply="meanwhile")
    assert sizes[0] == 2, "the leaving batch is counted beside the new report"
    await sending
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w2"]


@pytest.mark.parametrize("written", [False, True], ids=["before-the-write", "after-it"])
@pytest.mark.asyncio
async def test_a_stop_while_the_prompt_waits_for_the_write_lock_leaves_its_report_owed(
    unsent, written
):
    state, slot, prompt = await _started(unsent)
    take_off, going_out = limited.before_send(_turn(state, slot, prompt))
    await take_off()
    assert _kept() == {}
    if written:
        going_out()

    limited._owe_again(state, slot)
    await _settle()
    assert ("chat-w1" in _kept().get(THREAD, {})) is not written, "what was sent is not given again"


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
@pytest.mark.asyncio
async def test_a_report_whose_turn_never_started_goes_with_the_next_wake(unsent, closed):
    state, slot, _prompt = await _started(unsent)
    # The turn waits for its background permit; a newer report waits for that turn.
    slot.running = True
    if not closed:
        _report(state, worker="chat-w2", reply="PR #13 is green")
        await _settle()
    else:
        state.thread = _State().thread
        state._slots[THREAD] = state.thread
    slot.running = False
    slot._turn_generation = slot._unstarted_generation = 1
    turn_dispatch._hand_off_if_unstarted(state, slot, object())
    if closed:
        assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
        _report(state, worker="chat-w2", reply="PR #13 is green")
    wakes.schedule_flush(state, THREAD)
    await _settle()

    assert len(unsent) == 2
    assert "PR #12 is green" in unsent[1][2] and "PR #13 is green" in unsent[1][2]


@pytest.mark.asyncio
async def test_an_apps_wake_does_not_wait_behind_a_report_that_was_never_sent(unsent, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.still_granted", lambda _s, apps: apps)
    state, slot, _prompt = await _started(unsent)
    wakes.app_wakes(state)[THREAD] = {"mail-bot": ["m1"]}
    wakes._notice_checked(state).add(THREAD)
    wakes.note_turn_end(state, slot, None)
    await _settle()
    assert len(unsent) == 2 and "PR #12" not in unsent[1][2], "the app's wake goes, and alone"

    wakes.note_turn_end(state, slot, "Noted.")
    await _settle()
    assert len(unsent) == 3 and "PR #12 is green" in unsent[2][2], "its end asks for the report"


@pytest.mark.asyncio
async def test_under_a_usage_limit_no_wake_passes_a_report_that_was_never_sent(unsent, monkeypatch):
    state, slot, _prompt = await _started(unsent)
    wakes.app_wakes(state)[THREAD] = {"mail-bot": ["m1"]}
    wakes._notice_checked(state).add(THREAD)
    with monkeypatch.context() as limit:
        limit.setattr(limited, "_limit_holds", lambda _slot: True)
        wakes.note_turn_end(state, slot, None)
        await _settle()
        assert len(unsent) == 1 and wakes.app_wakes(state)[THREAD]
    wakes.note_turn_end(state, slot, "Noted.")
    await _settle()
    assert len(unsent) == 2 and "PR #12 is green" in unsent[1][2]


@pytest.mark.asyncio
async def test_a_stopped_wake_counts_in_the_disk_form_of_a_newer_report(unsent, monkeypatch):
    state, slot, _prompt = await _started(unsent)
    slot.running = True
    _report(state, reply="PR #13 is green")
    fits = store.fits
    with monkeypatch.context() as full:
        full.setattr(store, "fits", lambda held: "PR #14" not in str(held) and fits(held))
        _report(state, reply="PR #14 is green")
        limited._owe_again(state, slot)
    await _settle()
    kept = _kept()[THREAD]["chat-w1"]
    assert (kept["reply"], kept["turns"]) == ("PR #13 is green", 2)


@pytest.mark.parametrize("full", [False, True], ids=["room", "record-full"])
@pytest.mark.asyncio
async def test_a_reopened_chat_keeps_what_the_closed_ones_report_had_on_the_record(
    unsent, monkeypatch, full
):
    state, _slot, _prompt = await _started(unsent)
    state.thread = _State().thread
    state._slots[THREAD] = state.thread
    with monkeypatch.context() as record:
        if full:
            record.setattr(writer.store, "fits", lambda _pending: False)
        _report(state, reply="PR #13 is green")
    await _settle()

    assert len(unsent) == 2
    kept = _kept()[THREAD]["chat-w1"]
    assert (kept["reply"], kept["turns"]) == (
        ("PR #12 is green", 1) if full else ("PR #13 is green", 2)
    )


@pytest.mark.asyncio
async def test_a_handed_over_thread_keeps_no_report_that_was_out_for_delivery(unsent):
    state = _State(running=True)
    _report(state, worker="cron:nightly")
    await _settle()
    assert writer.take_for_delivery(state, THREAD, wakes._pending(state)[THREAD])
    assert await wakes.hand_over_thread(state, THREAD)
    assert _kept() == {} and THREAD not in wakes._delivering(state)


@pytest.mark.asyncio
async def test_a_deleted_bots_report_leaves_the_record_while_its_turn_is_prepared(unsent):
    state, _, _ = await _started(unsent)
    wakes.forget_reports_of(state, "alpha")
    await _settle()
    assert _kept() == {}


def test_a_full_record_still_takes_the_batch_on_its_way_and_back(tmp_path, monkeypatch):
    entry = {"key": "w", "title": "t", "reply": "r" * 50, "cut": False, "turns": 1, "unusable": {}}
    full = store._serialized({THREAD: {"chat-w1": entry}})
    monkeypatch.setattr(store, "_MAX_BYTES", len(full))
    path = tmp_path / "pending.json"
    batch = {"chat-w1": entry}
    assert store.save(path, {}, (), [(THREAD, batch)])
    back = store.load(path)
    assert back == {THREAD: batch}
    assert store.save(path, back)


def test_the_newest_reply_of_a_worker_is_the_one_read_back(tmp_path):
    entry = {"key": "w", "title": "t", "cut": False, "turns": 1, "unusable": {}}
    older, newer = {**entry, "reply": "older"}, {**entry, "reply": "newer"}
    path = tmp_path / "pending.json"
    store.save(path, {}, (), [(THREAD, {"w": older}), (THREAD, {"w": newer})])
    back = store.load(path)[THREAD]["w"]
    assert (back["reply"], back["turns"]) == ("newer", 2)


@pytest.mark.asyncio
async def test_an_unsent_report_keeps_the_disk_form_it_was_admitted_with(unsent, monkeypatch):
    state, slot, _ = await _started(unsent)
    entry = limited._carried(state)[slot][0]["chat-w1"]
    writer.grow(entry, turns=1)
    with monkeypatch.context() as full:
        full.setattr(store, "fits", lambda _pending: False)
        limited._owe_again(state, slot)
    writer.changed(state)
    await _settle()
    assert _kept()[THREAD]["chat-w1"]["turns"] == 1
    assert wakes._pending(state)[THREAD]["chat-w1"]["turns"] == 2

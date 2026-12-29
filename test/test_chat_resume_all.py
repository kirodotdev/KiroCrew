"""``POST /api/chat/slots/resume-all`` -- the bulk form of the Continue button.

Pins the candidate set (idle + interrupted; relay archives, running slots and
slots with live sub-agents out; a Bot thread only when the press names it), at
most ``RESUME_ALL_MAX_RUNNING`` resumed turns at once in registration order,
each entry's BACKGROUND start stamp, the per-slot refusal and failure
isolation, a candidate that finished before its dispatch, the background run
(202 at once, one run at a time, one outcome frame however the run ends), the
owner gate (app tokens and non-owner dashboard sessions refused before any
dispatch), and the empty install.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_resume_all_helpers import dispatched_fixture  # noqa: F401
from chat_resume_all_helpers import _drain, _frames, _interrupted
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import chat_resume_all as mod
from kiro_crew.dashboard.chat_delivery import BACKGROUND_START_TASKS, START_BACKGROUND_META_KEY
from kiro_crew.dashboard.chat_utils import (
    _MANUAL_CONTINUE_MSG,
    _MANUAL_RESUME_MSG,
    SESSION_START_FAILED_KIND,
    SYNTHETIC_RECOVERY_KIND,
    subagent_event_slot,
)
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY
from kiro_crew.session_surface import set_dashboard_surfaced
from kiro_crew.testing.wait import async_wait_until, await_until

_START_TIMEOUT = "Request initialize timed out after 90s"


def _interrupted_long_ago(slot) -> None:
    """The same unanswered user row, left a month ago."""
    _interrupted(slot)
    slot.messages[-1]["ts"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()


def _start_failed(slot) -> None:
    """A turn that streamed nothing and died on session start."""
    slot.append("user", "do the thing", "msg msg-u")
    slot.append("error", _START_TIMEOUT, "msg msg-err", meta={"kind": SESSION_START_FAILED_KIND})


def _finished(slot) -> None:
    slot.append("user", "refactor the parser", "msg msg-u")
    slot.append("assistant", "Done; see lexer.py", "msg msg-a")


def _mark_running(slot) -> None:
    task = MagicMock()
    task.done.return_value = False
    slot.task = task


async def _press(state) -> dict:
    """One press through ``start_resume_all``, run to its one outcome frame.

    Returns that frame without its ``run_id``, once the id is checked against the
    202's, so a test reads the per-slot record alone.
    """
    frames = _frames(state)
    status, body = mod.start_resume_all(state, {"app": ""})
    assert status == 202, (status, body)
    await _drain(state)
    ((event, outcome),) = [c.args for c in frames.call_args_list]
    assert event == mod.RESUME_ALL_DONE_FRAME
    assert outcome.pop("run_id") == body["run_id"]
    assert outcome["total"] == body["total"]
    return outcome


def _run(state) -> dict:
    return asyncio.run(_press(state))


# ── the candidate set ────────────────────────────────────────────────────────


def test_collects_only_idle_interrupted_slots(tmp_path, dispatched):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("cut-short"))
    _start_failed(state.get_or_create_slot("start-failed"))
    _finished(state.get_or_create_slot("finished"))
    state.get_or_create_slot("empty")
    busy = state.get_or_create_slot("busy")
    _interrupted(busy)
    _mark_running(busy)
    archive = state.get_or_create_slot("archive")
    _interrupted(archive)
    archive.executor = "remote"

    names = [name for name, _ in mod.collect_interrupted_idle(state)]

    assert names == ["cut-short", "start-failed"]


def test_a_reserved_slot_is_left_out_as_the_sidebar_leaves_it_out(tmp_path, dispatched):
    """The projection serializes ``running`` from ``turn_in_flight``, which
    counts a send's reservation, so a slot whose admission is reserved but whose
    turn has not started shows as running, not interrupted, and the button does
    not count it. It is not a candidate here either, so ``total`` matches."""
    state = _make_state(tmp_path)
    reserved = state.get_or_create_slot("reserved")
    _interrupted(reserved)
    reserved._turn_admission_reserved = True

    assert reserved.to_dict()["interrupted"] is False
    assert [name for name, _ in mod.collect_interrupted_idle(state)] == []

    async def drive():
        return mod.start_resume_all(state, {"app": ""})

    assert asyncio.run(drive()) == (200, {"ok": True, "total": 0, "run_id": ""})
    dispatched.started.assert_not_awaited()


def test_resumes_every_candidate_with_the_pick_up_body(tmp_path, dispatched):
    state = _make_state(tmp_path)
    a = state.get_or_create_slot("a")
    b = state.get_or_create_slot("b")
    _interrupted(a)
    _start_failed(b)
    _finished(state.get_or_create_slot("c"))

    out = _run(state)

    assert out == {"ok": True, "total": 2, "resumed": ["a", "b"], "skipped": [], "failed": []}
    for slot in (a, b):
        (entry,) = list(slot._queue)
        assert entry["kind"] == SYNTHETIC_RECOVERY_KIND
        assert entry["content"] == _MANUAL_RESUME_MSG
        assert entry.get("_directive_user_origin"), "the owner's press is a human directive"
        # Nobody waits on one start of a bulk press, so it starts BACKGROUND.
        assert entry["meta"].get(START_BACKGROUND_META_KEY) is True
    assert dispatched.started.await_count == 2
    vias = {
        c.kwargs["metadata"].get("via") for c in dispatched.sel.log_tool_invocation.call_args_list
    }
    assert vias == {mod.RESUME_ALL_VIA}


# ── at most RESUME_ALL_MAX_RUNNING turns at once ─────────────────────────────


def test_a_run_holds_at_most_the_bound_of_resumed_turns_running(tmp_path, dispatched, monkeypatch):
    """Ten candidates, a bound of four: four turns run, and each later candidate
    is dispatched, in registration order, only once an earlier turn has ended.
    The outcome goes out once the last candidate is dispatched, with its own turn
    still running."""
    count = 10
    bound = mod.RESUME_ALL_MAX_RUNNING
    assert 1 < bound < count
    state = _make_state(tmp_path)
    for i in range(count):
        _interrupted(state.get_or_create_slot(f"s{i}"))

    async def drive():
        frames = _frames(state)
        order: list[str] = []
        turns: dict[str, asyncio.Future] = {}
        loop = asyncio.get_running_loop()

        async def dispatch(_state, slot):
            # As the queue drain does: the turn runs as the slot's own task.
            slot._queue.clear()
            turns[slot.key] = loop.create_future()
            slot.task = asyncio.ensure_future(turns[slot.key])
            order.append(slot.key)
            return True

        def running() -> int:
            return sum(1 for f in turns.values() if not f.done())

        monkeypatch.setattr(ch, "_start_next_queued_turn", dispatch)
        status, _body = mod.start_resume_all(state, {"app": ""})
        assert status == 202
        await async_wait_until(lambda: len(order) == bound, describe=lambda: f"order={order}")
        # Nothing more starts while all four turns are still running.
        for _ in range(20):
            await asyncio.sleep(0)
        assert len(order) == bound and running() == bound
        for i in range(count):
            turns[f"s{i}"].set_result(None)
            want = min(count, bound + i + 1)
            await async_wait_until(lambda: len(order) == want, describe=lambda: f"order={order}")
            assert running() <= bound
        await _drain(state)
        ((_event, outcome),) = [c.args for c in frames.call_args_list]
        return order, outcome

    order, outcome = asyncio.run(drive())

    assert order == [f"s{i}" for i in range(count)], "candidates go on in registration order"
    assert outcome["resumed"] == order
    assert outcome["skipped"] == [] and outcome["failed"] == []


@pytest.mark.parametrize("successor_is_own_retry", [True, False])
def test_a_turn_that_hands_over_to_its_own_retry_keeps_its_place(
    successor_is_own_retry, tmp_path, dispatched, monkeypatch
):
    """A resumed turn whose process dies queues a retry and hands the slot to it
    before its own task ends. That retry is still this resume's work, so the next
    candidate waits for it; a person's message drained next is not, so the next
    candidate goes on as the resumed turn ends."""
    bound = mod.RESUME_ALL_MAX_RUNNING
    state = _make_state(tmp_path)
    for i in range(bound + 1):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    first = state.get_or_create_slot("s0")

    async def drive():
        frames = _frames(state)
        loop = asyncio.get_running_loop()
        turns: dict[str, asyncio.Future] = {}
        order: list[str] = []

        async def dispatch(_state, slot):
            slot._queue.clear()
            turns[slot.key] = loop.create_future()
            slot.task = asyncio.ensure_future(turns[slot.key])
            BACKGROUND_START_TASKS.add(slot.task)
            order.append(slot.key)
            return True

        monkeypatch.setattr(ch, "_start_next_queued_turn", dispatch)
        mod.start_resume_all(state, {"app": ""})
        await async_wait_until(lambda: len(order) == bound, describe=lambda: f"{order}")
        # As the queue hand-off does: the successor takes the slot before the
        # ending turn's task completes.
        successor = loop.create_future()
        first.task = asyncio.ensure_future(successor)
        if successor_is_own_retry:
            BACKGROUND_START_TASKS.add(first.task)
        turns["s0"].set_result(None)
        for _ in range(20):
            await asyncio.sleep(0)
        held = len(order) == bound
        successor.set_result(None)
        for fut in list(turns.values()):
            if not fut.done():
                fut.set_result(None)
        await async_wait_until(lambda: len(order) == bound + 1, describe=lambda: f"{order}")
        if not turns[f"s{bound}"].done():
            turns[f"s{bound}"].set_result(None)
        await _drain(state)
        return held, frames.call_args.args[1]

    held, outcome = asyncio.run(drive())

    assert held is successor_is_own_retry
    assert len(outcome["resumed"]) == bound + 1


def test_a_waiting_candidate_its_owner_resumed_meanwhile_is_skipped(
    tmp_path, dispatched, monkeypatch
):
    """A candidate past the bound is checked when its turn comes: one its owner
    resumed by hand while it waited is reported as running, not resumed twice."""
    bound = mod.RESUME_ALL_MAX_RUNNING
    state = _make_state(tmp_path)
    for i in range(bound + 1):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    late = state.get_or_create_slot(f"s{bound}")

    async def drive():
        frames = _frames(state)
        turns: dict[str, asyncio.Future] = {}
        loop = asyncio.get_running_loop()

        async def dispatch(_state, slot):
            slot._queue.clear()
            turns[slot.key] = loop.create_future()
            slot.task = asyncio.ensure_future(turns[slot.key])
            return True

        monkeypatch.setattr(ch, "_start_next_queued_turn", dispatch)
        mod.start_resume_all(state, {"app": ""})
        await async_wait_until(lambda: len(turns) == bound, describe=lambda: f"{list(turns)}")
        _mark_running(late)
        for fut in list(turns.values()):
            fut.set_result(None)
        await _drain(state)
        ((_event, outcome),) = [c.args for c in frames.call_args_list]
        return outcome

    outcome = asyncio.run(drive())

    assert outcome["resumed"] == [f"s{i}" for i in range(bound)]
    assert outcome["skipped"] == [{"slot": f"s{bound}", "code": "slot_running"}]


# ── isolation ────────────────────────────────────────────────────────────────


def test_a_session_whose_queue_a_restart_restored_is_resumed(tmp_path, dispatched):
    """After a restart an interrupted session can still hold queued cards,
    reloaded from disk. The press resumes it, as the per-row Resume does, and the
    restored cards stay queued behind the pick-up for the owner to send."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("restored")
    _interrupted(slot)
    slot.queue_append("a card queued before the restart")
    slot._queue[-1][RESTORED_QUEUE_KEY] = True

    out = _run(state)

    assert out["resumed"] == ["restored"], out
    assert out["skipped"] == []
    assert [e["content"] for e in slot._queue] == [
        _MANUAL_RESUME_MSG,
        "a card queued before the restart",
    ]


def test_a_live_queue_on_an_interrupted_session_is_still_left_to_the_runner(tmp_path, dispatched):
    """A card queued in THIS process is the runner's to drain, so the press skips
    that session as the per-row Resume does."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("live")
    _interrupted(slot)
    slot.queue_append("a card queued just now")

    out = _run(state)

    assert out["resumed"] == []
    assert out["skipped"] == [{"slot": "live", "code": "slot_queue_pending"}]


def _cut_long_turn(state, meta: dict | None = None, role: str = "user"):
    """One request and 600 tool rows, cut by a restart and restored twice.

    A restore keeps the newest 500 rows, so the window holds tool rows and the
    restart's error row, and the request is among the rows older than it.
    """
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
    )

    slot = state.get_or_create_slot("long")
    slot.append(role, "audit every page", "msg msg-u", meta=meta)
    for i in range(600):
        slot.append("tool", f"read page {i}", "tool", meta={"done": True})
    slot._turn_in_flight_generation = 7
    for _ in range(2):
        assert _save_slot_to_history(state, slot, force=True)
        del state._slots["long"]
        slot = _rehydrate_slot_from_history(state, "long")
    assert not any(m["role"] == "user" for m in slot.messages)
    assert slot._disk_older_durable_count > 0
    return slot


@pytest.mark.parametrize("card", [False, True])
def test_a_turn_longer_than_the_window_is_resumed_as_its_request_ran(tmp_path, dispatched, card):
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    state = _make_state(tmp_path)
    slot = _cut_long_turn(state, {CARD_ORIGIN_META_KEY: True} if card else None)

    out = _run(state)

    assert out["resumed"] == ["long"]
    # The row the in-chat Resume button reads gives the guard's answer.
    assert slot.to_dict().get("has_conversation") is True
    (entry,) = list(slot._queue)
    assert entry["content"] == _MANUAL_RESUME_MSG
    # A card's request continues as a card turn, with no person's authority.
    assert entry["meta"].get(CARD_ORIGIN_META_KEY) is (True if card else None)
    assert bool(entry.get("_directive_user_origin")) is not card


@pytest.mark.parametrize(
    ("outside", "card"),
    [(False, False), (True, False), (None, True)],
    ids=["ran-in-the-chats-mode", "ran-as-an-outside-text", "does-not-say"],
)
def test_a_webhook_chat_cut_in_its_first_turn_goes_on_as_that_turn_ran(
    tmp_path, dispatched, outside, card
):
    """The webhook's message is the only request in the chat. The continuation keeps the
    mode its turn ran with; a row that does not say it gives no person's authority."""
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("hook")
    said = {} if outside is None else {OUTSIDE_TEXT_META_KEY: outside}
    slot.append("inject", "report the build", "msg", meta={"injectKind": "webhook", **said})
    slot.append("tool", "echo a", "tool", meta={"done": True})
    slot.append("error", "cut", "msg", meta={"kind": "gateway_restart_interruption"})
    assert slot.to_dict().get("has_conversation") is True

    out = _run(state)

    assert out["resumed"] == ["hook"]
    (entry,) = list(slot._queue)
    assert entry["content"] == _MANUAL_RESUME_MSG
    assert entry["meta"].get(CARD_ORIGIN_META_KEY) is (True if card else None)
    assert entry["meta"][OUTSIDE_TEXT_META_KEY] is bool(outside)
    assert bool(entry.get("_directive_user_origin")) is not card


def test_a_long_turn_with_no_request_on_disk_continues_with_a_cards_limits(tmp_path, dispatched):
    """A heartbeat prompt opened the turn, so no request row is among the older rows:
    the chat resumes as its row says, and the continuation has no person's authority."""
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    state = _make_state(tmp_path)
    slot = _cut_long_turn(state, {"injectKind": "heartbeat"}, role="inject")

    out = _run(state)

    assert out["resumed"] == ["long"]
    assert slot.to_dict().get("has_conversation") is True
    (entry,) = list(slot._queue)
    assert entry["meta"].get(CARD_ORIGIN_META_KEY) is True
    assert not entry.get("_directive_user_origin")


def test_a_long_turn_whose_request_cannot_be_read_keeps_the_window_answer(
    tmp_path, dispatched, monkeypatch
):
    from kiro_crew.dashboard import card_send

    def unreadable(*_args):
        raise OSError("transcript unreadable")

    monkeypatch.setattr(card_send, "older_request_is_card", unreadable)
    state = _make_state(tmp_path)
    slot = _cut_long_turn(state)

    out = _run(state)

    assert out["skipped"] == [{"slot": "long", "code": "slot_empty"}]
    assert slot.queue_depth == 0
    dispatched.started.assert_not_awaited()


def test_a_long_turn_whose_older_rows_moved_meanwhile_keeps_the_window_answer(
    tmp_path, dispatched, monkeypatch
):
    from kiro_crew.dashboard import card_send

    state = _make_state(tmp_path)
    slot = _cut_long_turn(state)

    def moved(*_args):
        slot._disk_older_count += 1
        return False

    monkeypatch.setattr(card_send, "older_request_is_card", moved)

    out = _run(state)

    assert out["skipped"] == [{"slot": "long", "code": "slot_empty"}]
    assert slot.queue_depth == 0
    dispatched.started.assert_not_awaited()


def test_a_refused_slot_is_reported_by_code_and_the_rest_resume(tmp_path, dispatched):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("fine"))
    queued = state.get_or_create_slot("queued")
    _interrupted(queued)
    queued.queue_insert(0, "next thing")  # the runner will pick it up on its own

    out = _run(state)

    assert out["resumed"] == ["fine"]
    assert out["skipped"] == [{"slot": "queued", "code": "slot_queue_pending"}]
    assert out["failed"] == []
    assert queued.queue_depth == 1, "no continuation was added behind the queued message"
    dispatched.started.assert_awaited_once()


def test_a_slot_that_fails_to_dispatch_does_not_stop_the_others(tmp_path, dispatched, monkeypatch):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("ok1"))
    _interrupted(state.get_or_create_slot("boom"))
    _interrupted(state.get_or_create_slot("ok2"))

    async def start(_state, slot):
        if slot.key == "boom":
            raise RuntimeError("provider shutdown")
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)

    out = _run(state)

    assert out["resumed"] == ["ok1", "ok2"]
    assert out["failed"] == [{"slot": "boom", "error": "RuntimeError"}]
    assert out["skipped"] == []


def test_a_slot_replaced_while_queued_is_skipped_not_resumed(tmp_path, dispatched, monkeypatch):
    """The same-name re-registration probe the single-slot route runs, per slot."""
    state = _make_state(tmp_path)
    stale = state.get_or_create_slot("swap")
    _interrupted(stale)
    _interrupted(state.get_or_create_slot("keep"))
    replacement = state.get_or_create_slot("swap-tmp")
    # The candidate list holds ``stale``; before its lock is taken the name is
    # re-registered to a fresh object (a reconnect landing mid-request).
    real_collect = mod.collect_interrupted_idle

    def collect_then_swap(st, **kw):
        picked = real_collect(st, **kw)
        st._slots["swap"] = replacement
        return picked

    monkeypatch.setattr(mod, "collect_interrupted_idle", collect_then_swap)

    out = _run(state)

    assert out["resumed"] == ["keep"]
    assert out["skipped"] == [{"slot": "swap", "code": "slot_not_found"}]
    assert list(stale._queue) == []
    assert list(replacement._queue) == []


# ── a candidate that finished before its dispatch ────────────────────────────


def test_slot_finished_before_its_dispatch_is_not_continued(tmp_path, dispatched, monkeypatch):
    """s4's turn finishes on its own between the collect and its Continue."""
    state = _make_state(tmp_path)
    for i in range(5):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    bodies: dict[str, str] = {}

    async def start(_state, slot):
        bodies[slot.key] = slot._queue[0]["content"]
        slot._queue.clear()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)
    real_load = mod.load_window_off_loop

    async def load_then_finish(slot):
        await real_load(slot)
        if slot.key == "s4":
            slot.append("assistant", "finished on its own", "msg msg-a")

    monkeypatch.setattr(mod, "load_window_off_loop", load_then_finish)
    out = _run(state)

    assert "s4" not in out["resumed"], f"s4 got {bodies.get('s4')!r}"
    assert out["skipped"] == [{"slot": "s4", "code": "turn_not_failed"}]
    assert "s4" not in bodies


def test_second_press_after_turns_finished_fast_does_not_carry_on(
    tmp_path, dispatched, monkeypatch
):
    """A press whose snapshot went stale: every candidate finished cleanly first."""
    state = _make_state(tmp_path)
    for i in range(2):
        _interrupted(state.get_or_create_slot(f"s{i}"))

    async def start_and_finish(_state, slot):
        slot._queue.clear()
        slot.append("assistant", "done", "msg msg-a")
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_and_finish)
    stale = mod.collect_interrupted_idle(state)  # the second press's snapshot
    _run(state)  # the first press runs to completion
    monkeypatch.setattr(mod, "collect_interrupted_idle", lambda _s, **_k: stale)
    seen: list[str] = []

    async def record(_state, slot):
        seen.extend(e["content"] for e in slot._queue)
        slot._queue.clear()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", record)
    out = _run(state)

    assert _MANUAL_CONTINUE_MSG not in seen, f"finished sessions got carry-on turns: {out}"
    assert out["resumed"] == []
    assert {s["code"] for s in out["skipped"]} == {"turn_not_failed"}


# ── candidate parity with the sidebar ────────────────────────────────────────


def test_slots_with_live_sub_agents_are_not_candidates(tmp_path, dispatched):
    """The sidebar leaves ``subagents_running`` rows out of its count; so does the server."""
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))
    _interrupted(state.get_or_create_slot("kids"))
    kids_key = ch.effective_session_key(state._slots["kids"])
    state.subagents = SimpleNamespace(
        running_agents_for=lambda key: ["child"] if key == kids_key else []
    )

    names = [name for name, _ in mod.collect_interrupted_idle(state)]

    assert names == ["a"]


def test_a_slot_under_construction_is_not_a_candidate(tmp_path, dispatched):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))
    _interrupted(state.get_or_create_slot("building"))
    state._slots_under_construction = {"building"}

    names = [name for name, _ in mod.collect_interrupted_idle(state)]

    assert names == ["a"]


def test_only_chat_page_sessions_are_candidates(tmp_path, dispatched):
    """The sidebar lists only the chat page's sessions (``isChatPageSurface``), so
    a member's DM thread is never counted and never resumed by this button."""
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("chat"))
    legacy = state.get_or_create_slot("autopilot")
    _interrupted(legacy)
    legacy.mode = "orchestrator"
    dm = state.get_or_create_slot("dm")
    _interrupted(dm)
    dm.mode = "member"

    assert [name for name, _ in mod.collect_interrupted_idle(state)] == ["chat", "autopilot"]
    out = _run(state)
    assert out["resumed"] == ["chat", "autopilot"]
    assert list(dm._queue) == []


def test_a_slot_whose_channel_turn_is_in_flight_is_not_a_candidate(
    tmp_path, dispatched, monkeypatch
):
    """A Slack-bound slot whose channel-path turn is still answering ends in a
    user row, but the projection reports it as running, so the sidebar does not
    count it. The collect must not count it either."""
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))
    bound = state.get_or_create_slot("bound")
    _interrupted(bound)
    monkeypatch.setattr(type(bound), "linked_turn_running", property(lambda s: s.key == "bound"))

    assert [name for name, _ in mod.collect_interrupted_idle(state)] == ["a"]
    out = _run(state)
    assert out["total"] == 1
    assert out["resumed"] == ["a"]
    assert out["skipped"] == []


#: The fixture the sidebar's count is checked against too (see its ``$comment``).
_COUNT_FIXTURE = Path(__file__).parent / "fixtures" / "resume_all_candidates.json"
#: The slots-payload fields the browser's count reads (``interruptedIdleSlots``
#: plus the chat page's ``isChatPageSurface`` filter).
_COUNT_ROW_FIELDS = frozenset(
    {
        "mode",
        "surface",
        "running",
        "interrupted",
        "interrupted_stale",
        "subagents_running",
        "executor",
    }
)
#: Fields a fixture row names only where they are set. ``subagents_running_routed``
#: is what the row SHOWS (lane, delegated pill), never what the count reads.
_OPTIONAL_ROW_FIELDS = frozenset({"crew_root", "cron_run_read_only", "subagents_running_routed"})
_TRANSCRIPTS = {
    "interrupted": _interrupted,
    "interrupted_long_ago": _interrupted_long_ago,
    "start_failed": _start_failed,
    "finished": _finished,
    "empty": lambda _slot: None,
}


def _count_cases() -> list[dict]:
    return json.loads(_COUNT_FIXTURE.read_text(encoding="utf-8"))["cases"]


def _build_from_facts(state, entries: list[dict], monkeypatch) -> None:
    linked: set[str] = set()
    children: set[str] = set()
    building: set[str] = set()
    running: list[SimpleNamespace] = []
    surfaced: set[str] = set()
    for entry in entries:
        facts = entry["facts"]
        slot = state.get_or_create_slot(entry["key"])
        _TRANSCRIPTS[facts.get("transcript", "empty")](slot)
        if facts.get("running"):
            _mark_running(slot)
        if facts.get("reserved"):
            slot._turn_admission_reserved = True
        if facts.get("linked_turn_running"):
            linked.add(slot.key)
        if facts.get("subagents_running"):
            children.add(ch.effective_session_key(slot))
        if "linked_session_key" in facts:
            slot.linked_session_key = facts["linked_session_key"]
            surfaced.add(facts["linked_session_key"])
        if "run_subagent_parent" in facts:
            # A child its cron run started: parented under the run's key, not the tab's.
            running.append(
                SimpleNamespace(
                    parent_session_key=facts["run_subagent_parent"], root_session_key=""
                )
            )
        if facts.get("under_construction"):
            building.add(slot.key)
        if "executor" in facts:
            slot.executor = facts["executor"]
        if facts.get("cron_run_read_only"):
            slot.cron_run_read_only = True
        if "mode" in facts:
            slot.mode = facts["mode"]
        if "agent" in facts:
            slot.agent = facts["agent"]
        if "created_by" in facts:
            slot._created_by = facts["created_by"]
    slot_type = type(next(iter(state._slots.values())))
    monkeypatch.setattr(slot_type, "linked_turn_running", property(lambda s: s.key in linked))
    set_dashboard_surfaced(surfaced)
    for parent in (agent.parent_session_key for agent in running):
        # The routed case's precondition: the run's frames reach an open tab.
        assert subagent_event_slot(parent) in state._slots, parent
    state.subagents = SimpleNamespace(
        running=running,
        running_agents_for=lambda key: ["child"] if key in children else [],
        published_queued_depths=lambda: {},
        published_queued_labels=lambda: {},
    )
    state._slots_under_construction = building


@pytest.fixture(name="surface_registry")
def _surface_registry():
    set_dashboard_surfaced(())
    yield
    set_dashboard_surfaced(())


@pytest.mark.usefixtures("surface_registry")
@pytest.mark.parametrize("case", _count_cases(), ids=lambda case: case["name"])
def test_the_server_total_is_the_count_the_sidebar_reads_from_the_shared_fixture(
    case, tmp_path, dispatched, monkeypatch
):
    """The fixture's rows are what ``serialize_slots`` sends for its facts, and
    the server picks exactly its ``expected`` keys, as ``total`` too. The vitest
    suite checks the sidebar's count against the same rows and keys."""
    from kiro_crew import crew_mode

    # The Crew Mode lineage from these slots alone: no remembered root, no
    # persisted edge, the shipped conductor list.
    monkeypatch.setattr(crew_mode, "_known_roots", set())
    monkeypatch.setattr(crew_mode, "persisted_parents", dict)
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    state = _make_state(tmp_path)
    _build_from_facts(state, case["slots"], monkeypatch)

    payload = {row["key"]: row for row in state.serialize_slots()}
    for entry in case["slots"]:
        want = entry["row"]
        if want is None:
            assert entry["key"] not in payload, f"{entry['key']} is in the slots payload"
            continue
        assert (
            _COUNT_ROW_FIELDS <= set(want) <= _COUNT_ROW_FIELDS | _OPTIONAL_ROW_FIELDS
        ), f"{entry['key']}: name every field the count reads"
        # ``crew_root`` is on a worker's row only; a row the fixture gives none
        # must carry none, or the sidebar would drop a row this case counts.
        # ``cron_run_read_only`` is named only on the row that is marked.
        got = {field: payload[entry["key"]].get(field) for field in _COUNT_ROW_FIELDS}
        got["crew_root"] = payload[entry["key"]].get("crew_root") or None
        got["cron_run_read_only"] = payload[entry["key"]].get("cron_run_read_only")
        got["subagents_running_routed"] = payload[entry["key"]].get("subagents_running_routed")
        assert got == {
            "crew_root": None,
            "cron_run_read_only": False,
            "subagents_running_routed": want["subagents_running"],
            **want,
        }, entry["key"]

    crew = case.get("crew_mode", False)
    picked = mod.collect_interrupted_idle(state, crew_mode=crew)
    assert [name for name, _ in picked] == case["expected"]

    async def press():
        status, body = mod.start_resume_all(state, {"app": ""}, crew_mode=crew)
        await _drain(state)
        return status, body

    _frames(state)
    status, body = asyncio.run(press())
    assert status == (202 if case["expected"] else 200)
    assert body["total"] == len(case["expected"])


class _PendingWindow:
    """A restored row's lazy window loader: ``read`` is the disk read, the call
    is the replay. Records which thread each read ran on."""

    def __init__(self, rows: list) -> None:
        self.rows = rows
        self.read_threads: list[int] = []

    def read(self, _slot):
        self.read_threads.append(threading.get_ident())
        return (self.rows,)

    def __call__(self, slot, rows) -> None:
        slot._messages.extend(rows)


def _restore_pending(slot) -> _PendingWindow:
    """Turn *slot* into a restored row whose window is not loaded yet: the
    sidebar's bounded tail holds the same rows the window will load."""
    rows = list(slot.messages)
    loader = _PendingWindow(rows)
    slot._messages = []
    slot._lazy_window = loader
    slot._lazy_tail = list(rows)
    return loader


def test_the_collect_reads_a_restored_row_from_its_tail(tmp_path, dispatched):
    """Collecting reads no transcript: a restored row is judged from the tail the
    sidebar reads, and a finished restored row stays pending."""
    state = _make_state(tmp_path)
    cut = state.get_or_create_slot("cut-short")
    _interrupted(cut)
    done = state.get_or_create_slot("finished")
    _finished(done)
    cut_loader = _restore_pending(cut)
    done_loader = _restore_pending(done)

    assert [name for name, _ in mod.collect_interrupted_idle(state)] == ["cut-short"]
    assert cut.window_pending and done.window_pending
    assert cut_loader.read_threads == [] and done_loader.read_threads == []


def test_a_restored_candidate_loads_its_window_off_the_loop(tmp_path, dispatched):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("cut-short")
    _interrupted(slot)
    loader = _restore_pending(slot)

    async def drive():
        return threading.get_ident(), await _press(state)

    loop_thread, out = asyncio.run(drive())

    assert out["resumed"] == ["cut-short"]
    assert not slot.window_pending
    assert len(loader.read_threads) == 1
    assert loader.read_threads[0] != loop_thread, "the transcript was read on the loop"


def test_a_failed_window_read_fails_that_slot_only(tmp_path, dispatched):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))
    broken = state.get_or_create_slot("broken")
    _interrupted(broken)
    loader = _restore_pending(broken)

    def unreadable(_slot):
        raise OSError("transcript unreadable")

    loader.read = unreadable  # type: ignore[method-assign]

    out = _run(state)

    assert out["resumed"] == ["a"]
    assert out["failed"] == [{"slot": "broken", "error": "OSError"}]


def test_a_failed_slots_push_fails_only_its_own_slot(tmp_path, dispatched, monkeypatch):
    """``continue_slot_turn`` raises when the slots push after its dispatch fails;
    ``_one`` records that slot as failed and the other slot still resumes."""
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))
    _interrupted(state.get_or_create_slot("b"))
    # The first push fails; every later one, the failed slot's own row push included, lands.
    monkeypatch.setattr(
        state, "push_slots_update", MagicMock(side_effect=[RuntimeError("ws"), None, None])
    )

    out = _run(state)

    (failed,) = out["failed"]
    assert failed["error"] == "RuntimeError"
    assert sorted([*out["resumed"], failed["slot"]]) == ["a", "b"]
    assert len(out["resumed"]) == 1
    assert dispatched.started.await_count == 2


# ── the background run ───────────────────────────────────────────────────────


def test_a_run_answers_at_once_and_pushes_its_outcome(tmp_path, dispatched):
    state = _make_state(tmp_path)
    frames = _frames(state)
    _interrupted(state.get_or_create_slot("a"))
    _finished(state.get_or_create_slot("b"))

    async def drive():
        status, body = mod.start_resume_all(state, {"app": ""})
        assert dispatched.started.await_count == 0, "nothing dispatched before the answer"
        await _drain(state)
        return status, body

    status, body = asyncio.run(drive())

    assert status == 202
    assert body == {"ok": True, "total": 1, "run_id": body["run_id"]}
    assert body["run_id"]
    frames.assert_called_once_with(
        mod.RESUME_ALL_DONE_FRAME,
        {
            "ok": True,
            "total": 1,
            "run_id": body["run_id"],
            "resumed": ["a"],
            "skipped": [],
            "failed": [],
        },
    )
    assert getattr(state, mod._RUN_ATTR) is None, "a finished run frees the button"


def test_nothing_to_resume_starts_no_run(tmp_path, dispatched):
    state = _make_state(tmp_path)
    frames = _frames(state)
    _finished(state.get_or_create_slot("done"))

    async def drive():
        return mod.start_resume_all(state, {"app": ""})

    assert asyncio.run(drive()) == (200, {"ok": True, "total": 0, "run_id": ""})
    dispatched.started.assert_not_awaited()
    frames.assert_not_called()


def test_a_second_press_during_a_run_is_refused_and_dispatches_nothing(
    tmp_path, dispatched, monkeypatch
):
    state = _make_state(tmp_path)
    frames = _frames(state)
    for i in range(3):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    hold = asyncio.Event()
    starts: list[str] = []

    async def start(_state, slot):
        starts.append(slot.key)
        await hold.wait()
        slot._queue.clear()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)

    async def drive():
        first = mod.start_resume_all(state, {"app": ""})
        for _ in range(500):
            if len(starts) == 3:
                break
            await asyncio.sleep(0)
        second = mod.start_resume_all(state, {"app": ""})
        hold.set()
        await _drain(state)
        frames_after_first = frames.call_count
        starts_after_first = list(starts)
        third = mod.start_resume_all(state, {"app": ""})
        await _drain(state)
        return first, second, third, frames_after_first, starts_after_first

    first, second, third, frames_after_first, starts_after_first = asyncio.run(drive())

    assert first[0] == 202
    assert second == (
        409,
        {
            "error": "a resume-all run is already in progress",
            "code": mod.RESUME_ALL_RUNNING_CODE,
            "run_id": first[1]["run_id"],
            "total": 3,
        },
    )
    assert sorted(starts_after_first) == ["s0", "s1", "s2"], "one run, one start per slot"
    assert frames_after_first == 1
    # The run finished, so the button is free again: a third press is a fresh
    # run (the stub start leaves the transcripts interrupted), not a 409.
    assert third[0] == 202


def test_a_cancelled_run_sends_one_outcome_frame_and_frees_the_button(
    tmp_path, dispatched, monkeypatch
):
    """Loop teardown is what cancels a run: one frame marked ``cancelled`` still
    goes out, with the slots recorded so far, and the button is free again.

    The run dispatches one chat at a time, in order, so the cancel lands while the
    first chat's dispatch is in flight and the later ones have not queued yet."""
    state = _make_state(tmp_path)
    frames = _frames(state)
    for i in range(3):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    all_in = asyncio.Event()
    hold = asyncio.Event()
    entered: list[str] = []

    async def start(_state, slot):
        entered.append(slot.key)
        all_in.set()
        await hold.wait()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)

    async def drive():
        status, _body = mod.start_resume_all(state, {"app": ""})
        assert status == 202
        run, _run_id, _total = getattr(state, mod._RUN_ATTR)
        await await_until(all_in, what="the first dispatch in flight")
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(run, what="the cancelled run finishing")
        await _drain(state)

    asyncio.run(drive())

    (call,) = frames.call_args_list
    outcome = call.args[1]
    assert outcome["cancelled"] is True
    assert outcome["resumed"] == [] and outcome["failed"] == []
    assert getattr(state, mod._RUN_ATTR) is None
    assert entered == ["s0"]
    # Only loop teardown cancels a run, so the slot whose dispatch was in flight
    # keeps its queued recovery entry for the restart to reload; the later ones
    # queued nothing and stay interrupted, with their Resume.
    assert {k: state._slots[k].queue_depth for k in ("s0", "s1", "s2")} == {
        "s0": 1,
        "s1": 0,
        "s2": 0,
    }


def test_an_exception_outside_the_slot_work_still_sends_the_outcome(
    tmp_path, dispatched, monkeypatch, caplog
):
    """An exception escaping the per-slot work (here raised by the candidate
    loop itself after one slot) frees the button, sends one ``ok: false`` frame
    naming every slot it never recorded, and is logged through
    ``_log_task_exception``."""

    async def resume_one_then_fail(_state, candidates, _claims, outcome, **_kwargs):
        outcome["resumed"].append(candidates[0][0])
        raise OSError("boom")

    monkeypatch.setattr(mod, "_resume_candidates", resume_one_then_fail)
    state = _make_state(tmp_path)
    frames = _frames(state)
    for i in range(2):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    holder: dict = {}

    async def drive():
        status, _body = mod.start_resume_all(state, {"app": ""})
        assert status == 202
        holder["task"] = getattr(state, mod._RUN_ATTR)[0]
        await _drain(state)
        return mod.start_resume_all(state, {"app": ""})[0]

    with caplog.at_level("ERROR"):
        assert asyncio.run(drive()) == 202, "the guard is free for the next press"

    assert isinstance(holder["task"].exception(), OSError)
    first = frames.call_args_list[0].args[1]
    assert first["ok"] is False
    assert first["resumed"] == ["s0"]
    assert first["failed"] == [{"slot": "s1", "error": "OSError"}]
    assert "Background task failed" in caplog.text


# ── the route ────────────────────────────────────────────────────────────────


def _app(state) -> web.Application:
    from kiro_crew.dashboard.chat import api_chat_slots_resume_all

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/resume-all", api_chat_slots_resume_all)
    return as_owner(app)


@pytest.mark.asyncio
async def test_the_owner_resumes_over_http(tmp_path, dispatched):
    state = _make_state(tmp_path)
    frames = _frames(state)
    _interrupted(state.get_or_create_slot("a"))
    _finished(state.get_or_create_slot("b"))

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all")
        data = await resp.json()
        await _drain(state)

    assert resp.status == 202
    assert data == {"ok": True, "total": 1, "run_id": data["run_id"]}
    dispatched.started.assert_awaited_once()
    assert frames.call_args.args[1]["resumed"] == ["a"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "want"),
    [
        ({"crew_mode": True}, ["conductor"]),
        (None, ["conductor", "worker"]),
        ({"crew_mode": "yes"}, ["conductor", "worker"]),
    ],
)
async def test_the_press_says_whether_crew_mode_left_workers_out(
    body, want, tmp_path, dispatched, monkeypatch
):
    """Only ``{"crew_mode": true}`` leaves a listed root's worker out of the run;
    no body or another value counts it, as the sidebar does with the preview
    off."""
    from kiro_crew import crew_mode

    monkeypatch.setattr(crew_mode, "_known_roots", set())
    monkeypatch.setattr(crew_mode, "persisted_parents", dict)
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    state = _make_state(tmp_path)
    frames = _frames(state)
    root = state.get_or_create_slot("conductor")
    root.agent = "kirocrew-conductor"
    _interrupted(root)
    worker = state.get_or_create_slot("worker")
    worker._created_by = "conductor"
    _interrupted(worker)

    async with TestClient(TestServer(_app(state))) as client:
        if isinstance(body, str):
            resp = await client.post("/api/chat/slots/resume-all", data=body)
        else:
            resp = await client.post("/api/chat/slots/resume-all", json=body)
        data = await resp.json()
        await _drain(state)

    assert resp.status == 202
    assert data["total"] == len(want)
    assert sorted(frames.call_args.args[1]["resumed"]) == sorted(want)


@pytest.mark.parametrize(
    ("slots", "want"),
    [
        (["a", "c", "not-a-session"], ["a", "c"]),
        ([], []),
        # Malformed: the run narrows to nothing, never widens to every session.
        ("a", []),
        (["a", 3], []),
        (["x"] * (mod.RESUME_ALL_MAX_KEYS + 1), []),
    ],
)
@pytest.mark.asyncio
async def test_the_press_resumes_only_the_sessions_it_names(slots, want, tmp_path, dispatched):
    """``{"slots": [...]}`` is what the sidebar counted and the owner confirmed:
    a session interrupted after the press, or one the press never named, stays
    out of the run."""
    state = _make_state(tmp_path)
    frames = _frames(state)
    for key in ("a", "b", "c"):
        _interrupted(state.get_or_create_slot(key))

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all", json={"slots": slots})
        data = await resp.json()
        await _drain(state)

    assert data["total"] == len(want)
    if want:
        assert resp.status == 202
        assert frames.call_args.args[1]["resumed"] == want
    else:
        assert resp.status == 200
        assert dispatched.started.await_count == 0


@pytest.mark.parametrize(
    ("slots", "want"),
    [
        (["chat", "dm"], ["chat", "dm"]),
        (["chat"], ["chat"]),
        (None, ["chat"]),
    ],
    ids=["kirocrew-resume", "sidebar", "no-slots"],
)
@pytest.mark.asyncio
async def test_a_press_that_names_a_bot_thread_resumes_it(
    slots, want, tmp_path, dispatched, monkeypatch
):
    """``kirocrew resume`` names every chat the last stop cut, a Bot thread
    (slot mode ``member``) included, so the run resumes that Bot thread too. A
    press that does not name it, or names nothing, still leaves it out."""
    from kiro_crew import crew_mode

    monkeypatch.setattr(crew_mode, "_known_roots", set())
    monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    monkeypatch.setattr(crew_mode, "persisted_parents", dict)
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    state = _make_state(tmp_path)
    frames = _frames(state)
    _interrupted(state.get_or_create_slot("chat"))
    dm = state.get_or_create_slot("dm")
    _interrupted(dm)
    dm.mode = "member"
    body: dict = {"crew_mode": True}
    if slots is not None:
        body["slots"] = slots

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all", json=body)
        data = await resp.json()
        await _drain(state)

    assert resp.status == 202
    assert data["total"] == len(want)
    assert sorted(frames.call_args.args[1]["resumed"]) == want
    assert [e["content"] for e in dm._queue] == ([_MANUAL_RESUME_MSG] if "dm" in want else [])


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", "null"])
@pytest.mark.asyncio
async def test_a_body_that_is_no_json_object_resumes_nothing(raw, tmp_path, dispatched):
    """Only a press with no body resumes every candidate: one whose body cannot
    be read as the optional object fails closed."""
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/resume-all",
            data=raw,
            headers={"Content-Type": "application/json"},
        )
        data = await resp.json()

    assert resp.status == 200 and data["total"] == 0
    assert dispatched.started.await_count == 0


def test_a_candidate_waits_for_memory_preparation_startup_has_not_published(
    tmp_path, dispatched, monkeypatch
):
    """While this process is preparing memory but the state carries no task yet,
    nothing is dispatched; the run goes on once the task is published and ends."""
    from kiro_crew import memory_startup

    preparing = [True]
    monkeypatch.setattr(memory_startup, "memory_startup_preparing", lambda: preparing[0])
    # A zero poll only yields, so the waits below are a count of loop turns.
    monkeypatch.setattr(memory_startup, "_TASK_PUBLICATION_POLL_SECONDS", 0)
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))

    async def drive():
        frames = _frames(state)
        state.memory_startup_task = None
        status, _body = mod.start_resume_all(state, {"app": ""})
        assert status == 202
        for _ in range(50):
            await asyncio.sleep(0)
        assert dispatched.started.await_count == 0
        preparation = asyncio.get_running_loop().create_future()
        state.memory_startup_task = asyncio.ensure_future(preparation)
        for _ in range(50):
            await asyncio.sleep(0)
        assert dispatched.started.await_count == 0
        preparing[0] = False
        preparation.set_result(None)
        await _drain(state)
        return frames.call_args.args[1]

    outcome = asyncio.run(drive())

    assert outcome["resumed"] == ["a"]


def test_no_resumed_turn_starts_while_memory_preparation_runs(tmp_path, dispatched):
    """The queue drain parks a dispatch while memory preparation runs and later
    starts every parked queue at once, which would pass the bound. The run waits
    for preparation first, then dispatches through its permits."""
    state = _make_state(tmp_path)
    for i in range(mod.RESUME_ALL_MAX_RUNNING + 2):
        _interrupted(state.get_or_create_slot(f"s{i}"))

    async def drive():
        frames = _frames(state)
        preparation = asyncio.get_running_loop().create_future()
        state.memory_startup_task = asyncio.ensure_future(preparation)
        status, _body = mod.start_resume_all(state, {"app": ""})
        assert status == 202
        for _ in range(20):
            await asyncio.sleep(0)
        assert dispatched.started.await_count == 0, "nothing is queued behind preparation"
        assert all(not slot._queue for slot in state._slots.values())
        preparation.set_result(None)
        await _drain(state)
        ((_event, outcome),) = [c.args for c in frames.call_args_list]
        return outcome

    outcome = asyncio.run(drive())

    assert len(outcome["resumed"]) == mod.RESUME_ALL_MAX_RUNNING + 2
    assert dispatched.started.await_count == mod.RESUME_ALL_MAX_RUNNING + 2


def test_a_run_ends_once_the_backstop_fails_a_wedged_preparation(tmp_path, dispatched, monkeypatch):
    """The backstop fails the fence but cannot cancel the worker thread, so the
    published task stays pending. Each candidate is then reported failed, the run
    sends its one frame, and a later press starts a new run instead of getting
    409. No recovery entry is queued: the drain would park it behind that task.
    """
    from kiro_crew import memory_startup

    monkeypatch.setattr(memory_startup, "_active", None)
    # A zero recheck only yields, so the waits below are a count of loop turns.
    monkeypatch.setattr(memory_startup, "_FENCE_RECHECK_SECONDS", 0)
    state = _make_state(tmp_path)
    for i in range(6):
        _interrupted(state.get_or_create_slot(f"s{i}"))

    async def drive():
        frames = _frames(state)
        startup = memory_startup.MemoryStartup.begin()
        try:
            state.memory_startup_task = asyncio.get_running_loop().create_future()
            status, _body = mod.start_resume_all(state, {"app": ""})
            assert status == 202
            for _ in range(20):
                await asyncio.sleep(0)
            assert frames.call_count == 0, "a live pass still holds them"
            startup.fail(TimeoutError("memory preparation did not finish"))
            await _drain(state)
            ((_event, outcome),) = [c.args for c in frames.call_args_list]
            second, _body = mod.start_resume_all(state, {"app": ""})
            await _drain(state)
            return outcome, second
        finally:
            startup.stop()
            startup.release()

    outcome, second = asyncio.run(drive())

    assert outcome["resumed"] == [] and outcome["skipped"] == []
    assert sorted(f["slot"] for f in outcome["failed"]) == [f"s{i}" for i in range(6)]
    assert {f["error"] for f in outcome["failed"]} == {"MemoryStartupUnavailable"}
    assert dispatched.started.await_count == 0
    assert all(not slot._queue for slot in state._slots.values())
    assert second == 202, "the first run ended, so a later press is not a 409"


@pytest.mark.asyncio
async def test_the_answer_does_not_wait_for_any_dispatch(tmp_path, dispatched, monkeypatch):
    """The response arrives while every start is still held open.

    So a client or proxy timeout shorter than the run (a 0.4 s client timeout,
    say) cannot turn a working run into an error row.
    """
    state = _make_state(tmp_path)
    _frames(state)
    for i in range(6):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    hold = asyncio.Event()

    async def start(_state, slot):
        await hold.wait()
        slot._queue.clear()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all")
        data = await resp.json()
        assert not hold.is_set()
        hold.set()
        await _drain(state)

    assert resp.status == 202
    assert data["total"] == 6


@pytest.mark.asyncio
async def test_a_double_press_over_http_starts_one_run(tmp_path, dispatched, monkeypatch):
    state = _make_state(tmp_path)
    frames = _frames(state)
    for i in range(2):
        _interrupted(state.get_or_create_slot(f"s{i}"))
    hold = asyncio.Event()

    async def start(_state, slot):
        await hold.wait()
        slot._queue.clear()
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)

    async with TestClient(TestServer(_app(state))) as client:
        first, second = await asyncio.gather(
            client.post("/api/chat/slots/resume-all"),
            client.post("/api/chat/slots/resume-all"),
        )
        statuses = sorted([first.status, second.status])
        refused = first if first.status == 409 else second
        body = await refused.json()
        hold.set()
        await _drain(state)

    assert statuses == [202, 409]
    assert body["code"] == mod.RESUME_ALL_RUNNING_CODE
    assert frames.call_count == 1


@pytest.mark.asyncio
async def test_an_app_token_is_refused_before_any_dispatch(tmp_path, dispatched):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("a"))

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all", headers={"X-Test-App": "some-app"})
        data = await resp.json()

    assert resp.status == 403
    assert data["code"] == "owner_only"
    dispatched.started.assert_not_awaited()
    assert list(state._slots["a"]._queue) == []


@pytest.mark.asyncio
async def test_a_non_owner_dashboard_session_is_refused(tmp_path, dispatched):
    """A Slack-allowlisted ``!dashboard`` user has an empty app claim and is not the owner."""
    state = _make_state(tmp_path)
    state.owner_id = "U0WNER"
    _interrupted(state.get_or_create_slot("a"))

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/resume-all", headers={"X-Test-User": "U0THER"})

    assert resp.status == 403
    dispatched.started.assert_not_awaited()


def test_the_route_is_registered_before_every_slot_pattern():
    """``resume-all`` must never be read as a slot name by any per-slot POST."""
    from kiro_crew.dashboard.routes import chat as chat_routes

    app = web.Application()
    chat_routes.register(app)
    posts = [
        r.resource.canonical
        for r in app.router.routes()
        if r.method == "POST" and r.resource is not None
    ]
    literal = posts.index("/api/chat/slots/resume-all")
    slot_patterns = [i for i, p in enumerate(posts) if p.startswith("/api/chat/slots/{slot}")]
    assert slot_patterns, "the per-slot POST routes moved; re-point this pin"
    assert literal < min(slot_patterns)


def test_the_sidebar_names_the_same_bound_the_run_holds():
    """The confirmation tells the owner how many resumed turns run at once; that
    number is the browser's copy of ``RESUME_ALL_MAX_RUNNING``."""
    import re

    source = (
        Path(__file__).resolve().parents[1] / "website/src/pages/chat-sidebar/resumeAll.tsx"
    ).read_text(encoding="utf-8")
    (shown,) = re.findall(r"export const RESUME_ALL_MAX_RUNNING = (\d+)", source)
    assert int(shown) == mod.RESUME_ALL_MAX_RUNNING

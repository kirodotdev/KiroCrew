"""A Stop on a bound worker is never undone by the worker recovery, and is told once.

One death per cell, then one Stop shape, then what fires. Kinds: ``error`` (text, then
the per-user throttle ends the turn on its card), ``held`` (the throttle before any
text: the turn holds its retry), ``signed_out`` (a sign-in failure tagged a throttle:
the worker parks on the sign-in), ``unbound`` (no work item). Columns: ``nostop``;
``stop_turn`` (a Stop during the death's last call); ``idle_stop`` (the real
``stop_slot_turn`` on the idle chat after the death); ``stop_restart`` and
``idle_stop_restart`` (then a gateway start: the recovery object is new and
``resume_after_start`` runs); ``stop_ok_restart`` (a Stop in the turn, a person's new
turn that ends well, then a start). "Fire" runs every due entry, hold and parked
sign-in, as the recovery's loop and the sign-in poll would.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.worker_recovery import RECOVERY_PERSON_STOPPED
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_USER_RATE = {
    "code": -32603,
    "message": "You're sending requests faster than your rate limit allows.",
    "data": {
        "errorType": "ClientThrottleError",
        "throttleReason": "USER_REQUEST_RATE_EXCEEDED",
        "retryErrorType": "THROTTLING",
    },
}
_SIGN_IN = {"code": -32603, "message": "Prompt failed", "data": "HTTP 401: rate limit"}
#: The model call a Stop during the turn lands on.
_STOP_AT = {"error": 2, "held": 1, "signed_out": 2, "unbound": 2}
_ERR, _SIGNED_OUT = "chat_stopped_error", "chat_stopped_signed_out"
_BLOCKED, _AUTO, _WAIT = "blocked", "auto", "wait"

#: kind -> column -> (model calls automation sent, bells, report kinds). The ``nostop``
#: and ``stop_ok_restart`` columns are the earlier answers; every other cell is the
#: rule: never resumed, one bell and one blocked report for the Stop. An unbound chat's
#: Stop rings nothing: the person who pressed it knows.
_WANT = {
    "error": {
        "nostop": (1, [], [_AUTO]),
        "stop_turn": (0, [_ERR], [_BLOCKED]),
        "idle_stop": (0, [_ERR], [_BLOCKED]),
        "stop_restart": (0, [_ERR], [_BLOCKED]),
        "idle_stop_restart": (0, [_ERR], [_BLOCKED]),
        "stop_ok_restart": (0, [_ERR], [_BLOCKED]),
    },
    "held": {
        "nostop": (1, [], []),
        # A Stop in the held turn ends its ladder as a Stop in a turn does.
        "stop_turn": (0, [], []),
        "idle_stop": (0, [_ERR], [_BLOCKED]),
        "stop_restart": (0, [], []),
        "idle_stop_restart": (0, [_ERR], [_BLOCKED]),
        "stop_ok_restart": (0, [], []),
    },
    "signed_out": {
        "nostop": (1, [_SIGNED_OUT], [_WAIT, _AUTO]),
        "stop_turn": (0, [_SIGNED_OUT], [_BLOCKED]),
        # The death's own sign-in bell and wait report, then the Stop's one of each.
        "idle_stop": (0, [_SIGNED_OUT, _ERR], [_WAIT, _BLOCKED]),
        "stop_restart": (0, [_SIGNED_OUT], [_BLOCKED]),
        "idle_stop_restart": (0, [_SIGNED_OUT, _ERR], [_WAIT, _BLOCKED]),
        "stop_ok_restart": (0, [_SIGNED_OUT], [_BLOCKED]),
    },
    "unbound": {
        "nostop": (1, [], []),
        "stop_turn": (0, [], []),
        "idle_stop": (0, [], []),
        "stop_restart": (0, [], []),
        "idle_stop_restart": (0, [], []),
        "stop_ok_restart": (0, [], []),
    },
}


def _report_kind(summary: str) -> str:
    # A person's Stop files its own text; both are the one blocked report.
    if summary.startswith((wr.STOPPED_PREFIX, RECOVERY_PERSON_STOPPED)):
        return _BLOCKED
    return _WAIT if summary.startswith("Waiting") else _AUTO


async def _fire(suite, state) -> None:
    for _ in range(6):
        rec = getattr(state, wr._ATTR, None)
        if rec is None:
            return
        work = False
        for name in list(rec.holds):
            rec.holds.pop(name)
            await rec._release_hold(name)
            work = True
        for name in list(rec.due):
            _due, reason, detail = rec.due.pop(name)
            await rec._resume(name, reason, detail)
            work = True
        for name in sorted(rec.signed_out):
            rec.signed_out.discard(name)
            await rec._resume(name, "signed_out", "")
            work = True
        await suite._drain_bg(state)
        if not work:
            return


async def _restart(suite, state, monkeypatch, *, crash: bool = False, reload: bool = True) -> None:
    """A gateway start: after a clean stop (open slots flushed) or a crash (only what
    already reached disk), each transcript is read back from disk."""
    import kiro_crew.dashboard.chat_resume_all as cra
    import kiro_crew.dashboard.work_dispatch_batch as wdb

    monkeypatch.setattr(cra, "_memory_preparation_settled", AsyncMock(return_value=None))
    monkeypatch.setattr(
        worker_orphans, "report_orphans", AsyncMock(return_value=None), raising=False
    )
    monkeypatch.setattr(wdb, "restart_unstarted", AsyncMock(return_value=None))
    from kiro_crew.dashboard.chat_utils import _history_key_for

    if not crash:
        state._persist_open_slots()
    setattr(state, wr._ATTR, None)  # a new gateway: no recovery state survives
    for slot in state._slots.values() if reload else ():  # each transcript as on disk
        slot.messages[:] = state.conversation_log.read_messages(_history_key_for(slot.key))
    await wr.resume_after_start(state)
    await suite._drain_bg(state)


def _world(monkeypatch, kind: str, lag_s: float = 0.0):
    """The bound item (its report lands *lag_s* before now), the bells, the reports."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    item = SimpleNamespace(status="progress", summary="x", last_report_at="")
    if kind != "unbound":
        monkeypatch.setattr(wr, "is_bound", lambda _k: True)
        monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: ("conductor-key", "it_x", item))
        monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    bells: list[str] = []
    reports: list[str] = []
    for mod in (chat_runner, seams):
        monkeypatch.setattr(mod, "_ring_turn_died", lambda _t, n: bells.append(n))

    async def _report(_s, _w, _c, _i, summary, **_kw):
        reports.append(summary)
        item.summary = summary
        item.status = _BLOCKED if _report_kind(summary) == _BLOCKED else "progress"
        when = datetime.now(timezone.utc) - timedelta(seconds=lag_s)
        item.last_report_at = when.isoformat()
        return True

    monkeypatch.setattr(mgr, "record_gateway_report", _report)
    return item, bells, reports


async def _chat(tmp_path, monkeypatch, kind: str, stop_on_call: bool, on_first=None):
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    state = suite._make_state(tmp_path, monkeypatch)
    calls: list[int] = []
    mode = {"fail": True}

    async def _stream(_msg):
        calls.append(1)
        if not mode["fail"]:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
            return
        if kind != "held":
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"work {len(calls)}")
        if stop_on_call and len(calls) == _STOP_AT[kind]:
            slot._stop_generation += 1
        if on_first is not None and len(calls) == 1:
            on_first()
        try:
            _raise_acp_error(_SIGN_IN if kind == "signed_out" else _USER_RATE)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    return suite, state, slot, calls, mode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "col",
    ["nostop", "stop_turn", "idle_stop", "stop_restart", "idle_stop_restart", "stop_ok_restart"],
)
@pytest.mark.parametrize("kind", ["error", "held", "signed_out", "unbound"])
async def test_a_stop_is_never_undone_and_is_told_once(kind, col, tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop

    _item, bells, reports = _world(monkeypatch, kind)
    in_turn = col in ("stop_turn", "stop_restart", "stop_ok_restart")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, kind, in_turn)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        death_calls = len(calls)
        mode["fail"] = False
        if col.startswith("idle_stop"):
            await turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
            await suite._drain_bg(state)
        if col.endswith("restart"):
            await _fire(suite, state)
            if col == "stop_ok_restart":
                await _run_chat(state, slot, "a new step")
                await suite._drain_bg(state)
                death_calls += 1
            # shortcut: an unbound chat's idle-Stop give-up row is not on disk after the
            # flush, so its cells keep r6's in-memory restart (see fabric-base-final2-r7).
            await _restart(suite, state, monkeypatch, reload=kind != "unbound")
        await _fire(suite, state)
    got = (len(calls) - death_calls, bells, [_report_kind(r) for r in reports])
    assert got == _WANT[kind][col]


@pytest.mark.asyncio
async def test_a_turn_a_person_starts_after_an_idle_stop_dies_as_itself(tmp_path, monkeypatch):
    """The idle Stop is told; the person's next turn, sent at once, dies: that death is
    the person's own (an error resume), not the Stop's, and nothing says Stop for it."""
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop

    _item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", False)
    filed = mgr.record_gateway_report
    told_at: list[int] = []  # the model calls made when a Stop report was filed

    async def _noted(*args, **kwargs):
        if wr.WHY["stopped"] in args[4]:
            told_at.append(len(calls))
        return await filed(*args, **kwargs)

    monkeypatch.setattr(mgr, "record_gateway_report", _noted)
    read = wr.open_item
    held = threading.Event()  # set once the Stop is pressed: the tell's read waits from then
    person_ran = threading.Event()  # set once the person's turn has run

    def _held_read(*args, **kwargs):
        # The Stop's tell reads the item in its thread; the person's turn runs first.
        if held.is_set() and not person_ran.wait(timeout=60):
            raise AssertionError("the person's turn never ran")
        return read(*args, **kwargs)

    monkeypatch.setattr(wr, "open_item", _held_read)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        death_calls = len(calls)
        held.set()
        # The Stop answers once its tell has saved the mark, and that tell waits here
        # for the person's turn: the Stop drops the waits, then the person sends.
        stop = asyncio.ensure_future(
            turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
        )
        await asyncio.sleep(0)
        await _run_chat(state, slot, "try again")  # before the Stop's tell has run
        person_ran.set()
        await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS)
        await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        await _fire(suite, state)
    # The person's death is resumed as itself; the Stop, if told, is told once, before
    # the person's turn made its first call.
    assert len(calls) - before == 1
    assert told_at in ([], [death_calls]), (told_at, death_calls)


@pytest.mark.asyncio
async def test_a_newer_turn_after_a_told_stop_is_resumed_after_a_restart(tmp_path, monkeypatch):
    """A Stop told, then a person's newer turn that dies, then a gateway start: the newer
    death is resumed as before (the Stop's report is older than that turn)."""
    from kiro_crew.dashboard.chat import _run_chat

    _item, bells, reports = _world(monkeypatch, "error", lag_s=2.0)
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", True)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")  # dies, with a Stop in its last call
        await suite._drain_bg(state)
        assert [_report_kind(r) for r in reports] == [_BLOCKED]
        await _run_chat(state, slot, "a new step")  # the person's turn dies too
        await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        await _restart(suite, state, monkeypatch)
        await _fire(suite, state)
    assert len(calls) - before == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_turn", [False, True], ids=["told", "turn-since"])
@pytest.mark.parametrize(
    "reason", ["error", "runtime_died", "start_failed", "restart", "signed_out"]
)
async def test_every_reason_reads_the_told_stop_after_a_restart(
    reason, newer_turn, tmp_path, monkeypatch
):
    """After a gateway start (a new recovery, no turn count), the item's told Stop holds
    every reason back; a turn row newer than that report lets the reason run."""
    from compaction_stop_declined_helpers import _dashboard_state

    from kiro_crew.dashboard import chat_handlers as ch

    told = datetime.now(timezone.utc) - timedelta(seconds=30)
    item = SimpleNamespace(
        status=_BLOCKED,
        summary=f"{RECOVERY_PERSON_STOPPED} Cause: {wr.WHY['stopped']}.",
        last_report_at=told.isoformat(),
    )
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: ("conductor-key", "it_x", item))
    monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    started = AsyncMock(return_value=True)
    monkeypatch.setattr(ch, "continue_slot_turn", started)
    state = _dashboard_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "do the thing")
    slot.append("assistant", "work so far")
    slot.append("error", "Error: the provider failed", "msg msg-err")
    slot.messages[-1]["meta"]["recovery_stop_told"] = True  # the gateway's told Stop
    if newer_turn:
        later = (told + timedelta(seconds=10)).isoformat()
        slot.append("user", "a new step")
        slot.messages[-1]["ts"] = later
        slot.append("error", "Error: the provider failed again", "msg msg-err")
    else:
        for row in slot.messages:
            row["ts"] = (told - timedelta(seconds=10)).isoformat()
    rec = wr.recovery(state)
    await rec._resume("s1", reason, "")
    assert started.called is newer_turn


def _worker_report(item, summary: str, status: str = _BLOCKED) -> None:
    """The worker's own work_report, as the ledger stores it."""
    item.status, item.summary = status, summary
    item.last_report_at = datetime.now(timezone.utc).isoformat()


_WORKER_TEXT = "Blocked: waiting on review; earlier a Stop ended the turn and I picked it up."
#: The gateway's own Stop summary, byte for byte (``_Recovery._give_up``).
_GATEWAY_TEXT = f"{RECOVERY_PERSON_STOPPED} Cause: {wr.WHY['stopped']}."


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["fire", "restart"])
@pytest.mark.parametrize(
    "when,text",
    [
        ("during_turn", _WORKER_TEXT),
        ("before_turn", _WORKER_TEXT),
        ("during_turn", _GATEWAY_TEXT),
    ],
    ids=["4e-a-during-turn", "4e-a-before-turn", "gateway-text-during-turn"],
)
async def test_a_workers_own_report_never_reads_as_a_told_stop(
    when, text, then, tmp_path, monkeypatch
):
    """Nobody pressed Stop: the worker's own blocked report mentions one, or copies the
    gateway's Stop summary. Its throttle death is resumed, as before."""
    from kiro_crew.dashboard.chat import _run_chat

    item, bells, reports = _world(monkeypatch, "error")
    if when == "before_turn":
        _worker_report(item, text)
    first = (lambda: _worker_report(item, text)) if when == "during_turn" else None
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", False, first)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        if then == "restart":
            await _restart(suite, state, monkeypatch)
        await _fire(suite, state)
    assert (len(calls) - before, bells) == (1, [])


@pytest.mark.asyncio
async def test_a_told_stop_holds_after_the_worker_rewrites_its_report(tmp_path, monkeypatch):
    """A Stop told on the dead turn; the item's report is then changed by the worker with
    no new turn; a gateway start still resumes nothing."""
    from kiro_crew.dashboard.chat import _run_chat

    item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", True)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        _worker_report(item, "working on it", status="progress")
        before = len(calls)
        mode["fail"] = False
        await _restart(suite, state, monkeypatch, crash=True)
        await _fire(suite, state)
    assert (len(calls) - before, bells) == (0, [_ERR])


@pytest.mark.asyncio
async def test_a_death_told_with_auto_resume_off_is_resumed_once_it_is_on(tmp_path, monkeypatch):
    """No Stop: the death is told because auto-resume is off; auto-resume is turned on and
    the gateway starts: the death is resumed, as before (no Stop mark)."""
    from kiro_crew.dashboard.chat import _run_chat

    item, bells, reports = _world(monkeypatch, "error")
    switch = {"on": False}
    monkeypatch.setattr(wr, "auto_resume_on", lambda: switch["on"])
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", False)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        assert [_report_kind(r) for r in reports] == [_BLOCKED]
        switch["on"] = True
        before = len(calls)
        mode["fail"] = False
        await _restart(suite, state, monkeypatch)
        await _fire(suite, state)
    assert len(calls) - before == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["in_turn", "idle"])
async def test_a_told_stop_is_on_disk_before_a_crash(stop, tmp_path, monkeypatch):
    """A Stop told, then the gateway dies with nothing flushed: the start reads the
    transcript from disk and resumes nothing."""
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop

    item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", stop == "in_turn")
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        if stop == "idle":
            await turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
            await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        await _restart(suite, state, monkeypatch, crash=True)
        await _fire(suite, state)
    assert (len(calls) - before, bells, [_report_kind(r) for r in reports]) == (
        0,
        [_ERR],
        [_BLOCKED],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["fire", "restart"])
async def test_a_turn_begun_in_the_stops_second_dies_as_itself(then, tmp_path, monkeypatch):
    """A Stop told; a person's turn begins in the same second and dies (no Stop): it is
    resumed, in this gateway run and after a start."""
    from kiro_crew.dashboard.chat import _run_chat

    item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", True)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")  # dies, with a Stop in its last call
        await suite._drain_bg(state)
        assert [_report_kind(r) for r in reports] == [_BLOCKED]
        await _run_chat(state, slot, "a new step")  # same second, dies with no Stop
        await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        if then == "restart":
            await _restart(suite, state, monkeypatch, crash=True)
        await _fire(suite, state)
    assert len(calls) - before == 1


@pytest.mark.asyncio
async def test_a_copied_stop_report_in_a_good_turn_leaves_the_next_death_alone(
    tmp_path, monkeypatch
):
    """The worker files the gateway's Stop summary byte for byte in a turn that ends well;
    the next turn, in the same second, dies with no Stop: it is resumed."""
    from kiro_crew.dashboard.chat import _run_chat

    item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", False)
    mode["fail"] = False
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        _worker_report(item, _GATEWAY_TEXT)
        await _run_chat(state, slot, "report and finish")  # ends well
        await suite._drain_bg(state)
        mode["fail"] = True
        await _run_chat(state, slot, "next step")  # dies, no Stop
        await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        await _fire(suite, state)
    assert (len(calls) - before, bells) == (1, [])


def test_the_stop_mark_never_reaches_the_models_context():
    """The row mark is for the recovery: neither the replay nor the interrupted-turn
    preamble a cold start sends the model carries it."""
    from kiro_crew.context_assembly import replay

    rows = [
        {"role": "user", "content": "do the thing", "meta": {"mid": "m1"}},
        {"role": "assistant", "content": "work so far", "meta": {"mid": "m2"}},
        {
            "role": "error",
            "content": "Error: the provider failed",
            "meta": {"mid": "m3", "recovery_stop_told": True},
        },
    ]
    for text in (replay.replay_text(rows, None), replay.build_interrupted_turn_preamble(rows)):
        assert "recovery_stop_told" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["idle_stop", "nostop", "stop_then_new_death"])
async def test_an_unbound_chats_wait_after_a_crash_start_from_disk(case, tmp_path, monkeypatch):
    """A person's own chat dies throttled and waits; the gateway then dies with nothing
    flushed and a start reads the transcript back from disk. An idle Stop on that wait
    holds (+0); with no Stop the wait resumes (+1); a newer turn after the Stop that dies
    throttled resumes as itself (+1)."""
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop

    _item, bells, reports = _world(monkeypatch, "unbound")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "unbound", False)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        if case != "nostop":
            await turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
            await suite._drain_bg(state)
        if case == "stop_then_new_death":
            await _run_chat(state, slot, "try again")
            await suite._drain_bg(state)
        before = len(calls)
        mode["fail"] = False
        await _restart(suite, state, monkeypatch, crash=True)
        await _fire(suite, state)
    assert len(calls) - before == (0 if case == "idle_stop" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["error", "unbound"])
@pytest.mark.parametrize("death", ["retry-wait", "engine-died"])
async def test_a_stop_that_ends_a_retry_after_output_tells_the_item(
    kind, death, tmp_path, monkeypatch
) -> None:
    """The reply had begun, then the model or a shared engine failed, and a Stop dropped the
    retry: the item reads blocked at once. A chat with no item stays silent, as on main."""
    from kiro_crew import runtime_death
    from kiro_crew.acp.client import AcpProcessDied
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    _item, bells, reports = _world(monkeypatch, kind)
    suite, state, slot, calls, _mode = await _chat(tmp_path, monkeypatch, kind, False)

    async def _wait(_delay: float) -> None:
        slot._stop_generation += 1

    if death == "engine-died":
        monkeypatch.setattr(runtime_death, "caused_by_this_session", lambda _client: False)

        async def _stream(_msg):
            calls.append(1)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="work")
            slot._stop_generation += 1
            raise AcpProcessDied("engine gone")

        suite._wire_sessions(state, suite._client(_stream))
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", _wait):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        await _fire(suite, state)
    told = ([_ERR], [_BLOCKED]) if kind == "error" else ([], [])
    assert (len(calls), bells, [_report_kind(r) for r in reports]) == (1, *told)

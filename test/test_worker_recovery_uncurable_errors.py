"""A bound worker's turn that ended on a kinded error card is not re-sent, and is told.

With the runtime fabric on, a turn whose last error card carries a kind a re-send is
refused again on (a usage limit, a context overflow, ...) rings the person's bell once
and leaves its work item a ``blocked`` report that names the kind, with auto-resume on
or off. A plain card (a throttle, a 5xx, an untagged error) is re-sent as before, and
the other notes do not change.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import _bound_item, _counting_harness, _patch_ring, _Slot, _turn
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.dashboard import transient_resume
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta
from kiro_crew.dashboard.chat_utils import ERROR_KIND_META_KEY, THROTTLE_ERROR_KIND

_isolated_home = work_ledger_helpers._isolated_home

#: The row kinds a re-send cannot cure: the same prompt is refused again.
_KINDED = [
    "usage_limit",
    "model_unavailable",
    "model_unentitled",
    "context_overflow",
    "image_repair",
    "app_agent_refused",
    "kiro_cli_missing",
    "sign_in_required",
]
_THROTTLE_META = {ERROR_KIND_META_KEY: THROTTLE_ERROR_KIND}
_AUTO = pytest.mark.parametrize("auto_resume", [True, False], ids=["auto on", "auto off"])


class _OpenSlot(_Slot):
    """A clean slot, as one restored from disk is: not dirty until something edits it."""

    __slots__ = ("_dirty",)

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self._dirty = False


#: ``_dirty`` of each slot at the moment the recovery saved it.
_SAVED_DIRTY: list[bool] = []


async def _saved(_state: Any, slot: Any) -> bool:
    _SAVED_DIRTY.append(slot._dirty)
    return True


class _Death:
    """One death of the bound worker, through the real bell: what came of it."""

    def __init__(self, monkeypatch: Any, meta: Any, note: str, auto_resume: bool, **kw: Any):
        from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

        self.item_id = _bound_item()
        rec, _resumed, self.filed = _counting_harness(monkeypatch)
        self.rung: list[str] = []
        self.tracked: list[asyncio.Task[Any]] = []
        _patch_ring(monkeypatch, self.rung)
        monkeypatch.setattr(wr, "_track", lambda _s, task: self.tracked.append(task))
        monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
        monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
        setattr(rec.state, wr._ATTR, rec)
        monkeypatch.setattr(wr, "save_now", _saved)
        rec.state._slots["w"] = _OpenSlot(rec.state._slots["w"].key)
        self.rec = rec
        self.turn = _turn(WORKER, state=rec.state, slot=rec.state._slots["w"], **kw)
        if meta is not False:
            self.turn.slot.messages.append({"role": "error", "content": "the card", "meta": meta})

        async def main() -> None:
            seams._notify_turn_died(self.turn, note)
            for task in list(self.tracked):
                await task
            if rec.task:
                rec.task.cancel()

        asyncio.run(main())

    @property
    def item(self) -> Any:
        return wl.read_work_item(CONDUCTOR, self.item_id)

    @property
    def scheduled(self) -> bool:
        return bool(self.rec.due)


def _words(kind: str) -> str:
    return kind.replace("_", " ")


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
@pytest.mark.parametrize("kind", _KINDED)
def test_on_a_kinded_card_rings_once_and_blocks_the_item(monkeypatch, kind, auto_resume) -> None:
    death = _Death(monkeypatch, {"kind": kind}, "chat_stopped_error", auto_resume)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert len(death.filed) == 1 and death.item.status == "blocked"
    assert _words(kind) in death.item.summary
    assert "Automatic resume is off" not in death.item.summary


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
def test_on_a_real_usage_limit_card_is_told_in_plain_words(monkeypatch, auto_resume) -> None:
    exc = AcpError("Your 5-hour limit is reached.")
    exc.usage_limit = True
    meta = _terminal_error_meta(exc)
    assert meta and meta["kind"] == "usage_limit"
    death = _Death(monkeypatch, meta, "chat_stopped_error", auto_resume)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert "usage limit" in death.item.summary and death.item.status == "blocked"


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("meta", [_THROTTLE_META, None], ids=["throttle", "plain_card"])
def test_on_a_throttle_or_plain_card_is_resent(monkeypatch, meta) -> None:
    death = _Death(monkeypatch, meta, "chat_stopped_error", True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("meta", [_THROTTLE_META, None], ids=["throttle", "plain_card"])
def test_on_auto_resume_off_a_plain_card_keeps_the_off_report(monkeypatch, meta) -> None:
    death = _Death(monkeypatch, meta, "chat_stopped_error", False)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert death.item.summary.startswith(wr.STOPPED_PREFIX)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_an_untagged_error_is_resent_unlike_an_unbound_chat() -> None:
    """An error with no kind and no throttle or 5xx cause: a bound worker re-sends it
    (at most 6 tries, then blocked); an unbound chat does not."""
    turn = _turn("dashboard:a-person", _prompt_depth=0, _agent_started=False)
    assert transient_resume.ended_on_transient(turn, AcpError("boom", transient=False), None) == ""


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_an_unbound_chat_keeps_only_the_bell(monkeypatch) -> None:
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    turn = _turn("dashboard:a-person", ended_on_transient="")
    turn.slot.messages.append({"role": "error", "content": "x", "meta": {"kind": "usage_limit"}})
    seams._notify_turn_died(turn, "chat_stopped_error")
    assert rung == ["chat_stopped_error"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_start_that_failed_on_a_live_client_is_resent_as_before(monkeypatch) -> None:
    death = _Death(monkeypatch, {"kind": "session_start_failed"}, "chat_stopped_error", True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "note", ["chat_stopped_connection_dropped", "chat_stopped_agent_restarting"]
)
def test_on_a_dead_engine_resumes_whatever_the_last_card(monkeypatch, note) -> None:
    death = _Death(monkeypatch, {"kind": "usage_limit"}, note, True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
@pytest.mark.parametrize("kind", ["usage_limit", None])
def test_on_a_stop_is_reported_as_the_persons_with_no_stub(monkeypatch, kind, auto_resume) -> None:
    """The real ``_stop_pressed``: a session Stop count that moved since the turn began."""
    meta = {"kind": kind} if kind else _THROTTLE_META
    turn_kw = {
        "_session_stop_gen_at_entry": 0,
        "_stop_gen_at_entry": 0,
        "sessions": SimpleNamespace(stop_generation=lambda _k: 1),
        "_responsive_owner": object(),
        "_responsive_turn": SimpleNamespace(owner=None, interrupted=False),
    }
    death = _Death(monkeypatch, meta, "chat_stopped_error", auto_resume, **turn_kw)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert len(death.filed) == 1 and death.item.summary.startswith(wr.RECOVERY_PERSON_STOPPED)


def _slot_with(*rows: tuple[str, Any]) -> Any:
    slot = _Slot("chat-w")
    slot.messages.extend({"role": r, "content": "x", "meta": m} for r, m in rows)
    return slot


def test_the_walk_stops_at_the_turns_own_rows() -> None:
    """An older turn's card is not this turn's: no error row after the last opener."""
    old = ("error", {"kind": "usage_limit"})
    assert wr._kinded_card(_slot_with(old, ("user", None), ("tool", None), ("tool", None))) == ""
    assert wr._kinded_card(_slot_with(old, ("assistant", None))) == ""
    assert wr._kinded_card(_slot_with(old, ("user", None), ("error", None))) == ""


def test_the_walk_reads_the_newest_error_row() -> None:
    old = ("error", {"kind": "usage_limit"})
    assert wr._kinded_card(_slot_with(old, ("user", None), ("error", _THROTTLE_META))) == ""
    assert wr._kinded_card(_slot_with(("user", None), old, ("tool", None))) == "usage_limit"
    assert (
        wr._kinded_card(_slot_with(("error", _THROTTLE_META), ("error", old[1]))) == "usage_limit"
    )
    assert wr._kinded_card(_slot_with()) == "" and wr._kinded_card(SimpleNamespace()) == ""


@pytest.mark.parametrize("kind", [*_KINDED, "session_start_failed", None])
def test_off_every_card_keeps_the_bell_and_files_nothing(monkeypatch, kind) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    death = _Death(monkeypatch, {"kind": kind} if kind else None, "chat_stopped_error", True)
    assert death.rung == ["chat_stopped_error"] and death.tracked == []
    assert death.filed == [] and death.item.status != "blocked"


# ── a gateway start after the death: never re-sent, never told again ──────────────


def _replay_world(monkeypatch: Any):
    """A bound open item (its status follows the report text), the bells, the reports."""
    from datetime import datetime, timezone

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    item = SimpleNamespace(status="progress", summary="x", last_report_at="")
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
        told = (wr.STOPPED_PREFIX, wr.RECOVERY_PERSON_STOPPED, wr.RECOVERY_REFUSED_PREFIX)
        item.status = "blocked" if summary.startswith(told) else "progress"
        item.last_report_at = datetime.now(timezone.utc).isoformat()
        return True

    monkeypatch.setattr(mgr, "record_gateway_report", _report)
    return bells, reports


_USER_RATE = {
    "code": -32603,
    "message": "You're sending requests faster than your rate limit allows.",
    "data": {
        "errorType": "ClientThrottleError",
        "throttleReason": "USER_REQUEST_RATE_EXCEEDED",
        "retryErrorType": "THROTTLING",
    },
}


async def _replay_chat(tmp_path: Any, monkeypatch: Any):
    """A real chat whose model call always fails: with the per-user throttle (``mode["kind"]``
    None: the plain throttle card), or a terminal error whose card carries that kind."""
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.dashboard import chat_runner as turn_failures
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    state = suite._make_state(tmp_path, monkeypatch)
    calls: list[int] = []
    mode: dict[str, Any] = {"kind": None}
    monkeypatch.setattr(
        turn_failures,
        "_terminal_error_meta",
        lambda _e: {"kind": mode["kind"]} if mode["kind"] else None,
    )

    async def _stream(_msg):
        calls.append(1)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"work {len(calls)}")
        if mode["kind"]:  # a terminal error the card tags with that kind
            raise AcpError("refused", transient=False)
        try:
            _raise_acp_error(_USER_RATE)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    return suite, state, slot, calls, mode


async def _start(suite: Any, state: Any, monkeypatch: Any, restart: bool = True) -> None:
    """What fires (the death's own entries); with *restart*, a gateway start first (each
    transcript read back from disk)."""
    from test_worker_recovery_stop_once import _fire, _restart

    if restart:
        await _restart(suite, state, monkeypatch)
    await _fire(suite, state)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("restarts", [1, 2])
@_AUTO
@pytest.mark.parametrize("kind", _KINDED)
async def test_a_told_turn_is_not_sent_or_told_again_at_a_start(
    tmp_path, monkeypatch, kind, auto_resume, restarts
) -> None:
    from unittest.mock import AsyncMock, patch

    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    bells, reports = _replay_world(monkeypatch)
    suite, state, slot, calls, mode = await _replay_chat(tmp_path, monkeypatch)
    mode["kind"] = kind
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        await _start(suite, state, monkeypatch, restart=False)
        told = (len(calls), list(bells), list(reports))
        assert told[1] == ["chat_stopped_error"] and len(told[2]) == 1
        for _ in range(restarts):
            await _start(suite, state, monkeypatch)
    assert (len(calls), bells, reports) == told
    assert reports[0].startswith(wr.RECOVERY_REFUSED_PREFIX)  # the item still says so


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@_AUTO
@pytest.mark.parametrize("next_kind", [None, "usage_limit"], ids=["throttle", "kinded"])
async def test_a_new_turn_after_a_told_one_is_a_new_turn(
    tmp_path, monkeypatch, auto_resume, next_kind
) -> None:
    """The step sent again after the told death: a throttle resumes (auto on) or gets the
    off report (auto off); a kinded card is told once, as a new death."""
    from unittest.mock import AsyncMock, patch

    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    bells, reports = _replay_world(monkeypatch)
    suite, state, slot, calls, mode = await _replay_chat(tmp_path, monkeypatch)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        mode["kind"] = "usage_limit"
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        await _start(suite, state, monkeypatch)
        before = (len(calls), len(bells), len(reports))
        mode["kind"] = next_kind
        await _run_chat(state, slot, "the step again")
        await suite._drain_bg(state)
        await _start(suite, state, monkeypatch, restart=False)
        died = (len(calls), len(bells), len(reports))
        await _start(suite, state, monkeypatch)
    after = (len(calls), len(bells), len(reports))
    if next_kind:  # a kinded card is a new death: told once at its death, not again at the start
        assert (died[1] - before[1], died[2] - before[2]) == (1, 1) and after == died
    elif auto_resume:  # a throttle with auto-resume on: the death resumes, as for any turn
        assert died[0] - before[0] > 1
    else:  # off: the off report once, nothing sent again at the start
        assert died[2] - before[2] == 1 and after[::2] == died[::2]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_refused_report_is_a_death_report_and_breaks_a_repeat() -> None:
    """A kinded report after an earlier report is news, not a repeat of the wait before."""
    from kiro_crew import ledger_wake_fabric as fabric

    refused = f"{wr.RECOVERY_REFUSED_PREFIX} Cause: the turn ended on this error: usage limit."
    assert fabric.is_death_report(refused)
    assert fabric.breaks_repeat(refused, "Waiting for the provider.")
    assert fabric.breaks_repeat("Still working.", refused)
    assert not fabric.breaks_repeat("Still working.", "Waiting for the provider.")
    same = fabric.repeats_status("report", "blocked", "blocked", "a plain report")
    assert same is True and fabric.repeats_status("report", "blocked", "blocked", refused) is False


# ── the mark: on disk after a crash, dirty on a restored slot, and a Stop still told ──


def _marked(rows: list[dict]) -> bool:
    return any("recovery_stop_told" in (r.get("meta") or {}) for r in rows)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@_AUTO
@pytest.mark.parametrize("kind", ["usage_limit", "context_overflow"])
async def test_a_refused_death_is_marked_on_disk_before_a_crash(
    tmp_path, monkeypatch, kind, auto_resume
) -> None:
    """The gateway dies with nothing flushed: the start reads the transcript from disk,
    finds the mark the death saved, and sends and says nothing more."""
    from unittest.mock import AsyncMock, patch

    from test_worker_recovery_stop_once import _restart

    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_utils import _history_key_for

    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    bells, reports = _replay_world(monkeypatch)
    suite, state, slot, calls, mode = await _replay_chat(tmp_path, monkeypatch)
    mode["kind"] = kind
    real_save, saved_to_disk = wr.save_now, []

    async def save_and_read(st: Any, sl: Any) -> bool:  # what the disk holds once it returns
        landed = await real_save(st, sl)
        saved_to_disk.append(st.conversation_log.read_messages(_history_key_for(sl.key)))
        return landed

    monkeypatch.setattr(wr, "save_now", save_and_read)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        await _start(suite, state, monkeypatch, restart=False)
        told = (len(calls), list(bells), list(reports))
        assert told[1] == ["chat_stopped_error"] and len(told[2]) == 1
        assert [_marked(r) for r in saved_to_disk] == [True]  # the save itself carried it
        await _restart(suite, state, monkeypatch, crash=True)
        await _start(suite, state, monkeypatch, restart=False)
    assert (len(calls), bells, reports) == told


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_refused_turn_makes_a_clean_restored_slot_dirty(monkeypatch) -> None:
    """The mark edits a loaded row: a clean restored slot's save skips unless it is dirty."""
    _SAVED_DIRTY.clear()
    death = _Death(monkeypatch, {"kind": "usage_limit"}, "chat_stopped_error", True)
    assert death.rung == ["chat_stopped_error"] and _SAVED_DIRTY == [True]


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
def test_a_persons_stop_over_a_marked_turn_is_still_told_once(monkeypatch, auto_resume) -> None:
    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    _patch_ring(monkeypatch, rung := [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    monkeypatch.setattr(wr, "save_now", _saved)
    slot = rec.state._slots["w"] = _OpenSlot(rec.state._slots["w"].key)
    mark = {"kind": "usage_limit", "recovery_stop_told": True}
    slot.messages.append({"role": "error", "content": "the card", "meta": mark})
    asyncio.run(rec._resume("w", "stopped", ""))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.summary.startswith(wr.RECOVERY_PERSON_STOPPED) and item.status == "blocked"
    assert resumed == [] and len(filed) == 1 and len(rung) == 1


def _reports_fail(monkeypatch, times: int) -> None:
    import kiro_crew.dashboard.memory_guard_report as mgr

    real, left = mgr.record_gateway_report, [times]

    async def record(*args: Any, **kwargs: Any) -> str:
        if left[0]:
            left[0] -= 1
            return ""
        return await real(*args, **kwargs)

    monkeypatch.setattr(mgr, "record_gateway_report", record)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("interrupted", [True, False], ids=["cut", "reads settled"])
def test_on_a_refused_turns_report_that_did_not_land_is_filed_again(
    monkeypatch, interrupted
) -> None:
    from kiro_crew.dashboard import chat_handlers as ch

    item_id = _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch, interrupted=interrupted)
    _reports_fail(monkeypatch, 2)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(wr, "save_now", _saved)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: interrupted)
    slot = rec.state._slots["w"] = _OpenSlot(rec.state._slots["w"].key)
    slot.messages.append({"role": "error", "content": "c", "meta": {"kind": "model_unavailable"}})
    turn = SimpleNamespace(state=rec.state, slot=slot, session_key=WORKER)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]

    async def main() -> None:
        reason = wr.REFUSED + "model_unavailable"
        await rec._stopped(turn, "chat_stopped_error", wr.open_item(WORKER), reason, "")

    with pytest.raises(RuntimeError):  # what ``_never_escapes`` turns into a later try
        asyncio.run(main())
    for _ in range(2):
        asyncio.run(rec._resume("w", wr.REFUSED + "model_unavailable", ""))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked" and "model unavailable" in item.summary
    assert rung == ["chat_stopped_error"] and resumed == []


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_sign_in_probe_after_the_last_try_is_still_sent(monkeypatch) -> None:
    """The sign-in wait's own trace did not land, so the item still reads the last try."""
    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    cap = wr.max_tries()
    wl.apply_recovery_report(
        CONDUCTOR, item_id, summary=f"{wr.TRACE_PREFIX} {cap}/{cap}: x", wake_at=wr._iso_in(60)
    )
    asyncio.run(rec._resume("w", "signed_out", ""))
    assert len(resumed) == 1 and filed == []

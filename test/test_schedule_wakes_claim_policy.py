"""``channel_servers.wake_policy_at_claim``: a schedule's wake is judged when the Receiver
takes it, and a refusal comes back to the schedule through ``ended``.

The ceiling and the profiles are real, as in ``test_schedule_wakes_governance.py``; the chat
is a recorder. Off (the default) the fire judges, as before; a wake the fire did not judge is
judged at the claim whatever the switch says now.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_schedule_wakes_governance as governed
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from test_schedule_wakes_governance import _CRON_OFF, _OPEN, CHAT, ENTRY, _profile

from kiro_crew.channel_host import inbox_worker, wake_policy, wake_receiver, wake_rights
from kiro_crew.cron import CronService
from kiro_crew.cron_service.execution import run_parks_one_shot
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.testing.wait import async_wait_until, default_timeout

# The governed schedules' own fixtures: the data home and the chat's recorder.
home, taken = governed.home, governed.taken

_SWITCH = "wake_policy_at_claim"


def _orch(on: bool) -> Any:
    return SimpleNamespace(
        dashboard_state=SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None),
        _cfg=SimpleNamespace(channel_servers=SimpleNamespace(**{_SWITCH: on})),
    )


async def _started(on: bool = True, orch: Any = None) -> Any:
    orch = orch if orch is not None else _orch(on)
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    return orch._wakes


@pytest.fixture(autouse=True)
def _no_timer(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests drive ``_fire`` themselves: the engine's own timer must not fire a job
    too (a cron job's next minute can come during a test). On the floor's own patcher, so
    a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setattr(CronService, "_arm_timer", lambda _self: None)


def _audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_governance_decision=lambda **kw: decisions.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    return decisions


def _fires(decisions: list[dict[str, Any]]) -> list[str]:
    return [d.get("outcome", "") for d in decisions if d.get("tool_name") == "schedule_fire"]


async def _fire(wakes: Any, job: Any) -> None:
    await asyncio.wait_for(wakes._fire(job), default_timeout())


@pytest.mark.asyncio
async def test_an_allowed_wake_is_judged_once_at_the_claim_and_runs(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = _audits(monkeypatch)
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        await _fire(wakes, wakes.cron.get_job(made["id"]))
        assert len(taken) == 1 and _fires(decisions) == ["allowed"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, parks", [("at", True), ("cron", False), ("every", False)])
async def test_a_refused_wake_starts_no_turn_and_the_schedule_takes_the_fire_time_denial(
    home: Path,
    taken: list[str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    parks: bool,
) -> None:
    decisions = _audits(monkeypatch)
    _install(_OPEN)
    wakes = await _started()
    when: dict[str, Any] = {
        "at": {"at_ts": time.time() + 600},
        "cron": {"cron_expr": "0 9 * * *", "timezone": "UTC"},
        "every": {"every_secs": 3600},
    }[kind]
    try:
        made = await wakes.schedule(CHAT, "check", when, follows=True)
        job = wakes.cron.get_job(made["id"])
        _install(_CRON_OFF)
        await _fire(wakes, job)
        assert taken == []
        assert job.fire_time_denied is True and "governance" in (job.last_error or "")
        assert run_parks_one_shot(job) is parks
        assert _fires(decisions) == ["denied"]  # one audit row, as at a fire
        # Nothing waits once the row is acked: the wake is not offered again.
        await async_wait_until(
            lambda: not any(chat_wakes._holds(box) for box in wakes._open().backlog()["inboxes"])
        )
        assert wakes.idle is None or wakes.idle.wakes(job.id) == 0  # no wake counted
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_that_waited_for_a_busy_chat_is_judged_by_the_policy_of_its_claim(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fire sends while the policy allows it; the chat is busy, the policy closes, and
    the claim refuses it. The refusal comes after the fire stopped waiting, so the one-shot's
    next fire takes it as a fire-time denial and it parks."""
    _install(_OPEN)
    wakes = await _started()
    busy = {"now": True}
    tab = SimpleNamespace(running=True, turn_running=True)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        wakes._orch.dashboard_state.get_slot = lambda _key: tab if busy["now"] else None
        # The busy tab stands for the chat's turn only: its session is the closed chat's.
        monkeypatch.setattr(chat_wakes, "chat_session_key", lambda _state, _chat: "")
        job.timeout_secs = 1
        await _fire(wakes, job)
        assert job.run_skipped is True and taken == []  # still waiting for the chat
        _install(_CRON_OFF)
        busy["now"] = False
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: bool(wakes.pending.row(job.id).ended))
        assert taken == [] and wakes.pending.row(job.id).outcome.get("denied") is True
        job.run_skipped = False
        await _fire(wakes, job)
        assert job.fire_time_denied is True and run_parks_one_shot(job) is True
    finally:
        await wakes.stop()


class Waiting:
    """A chat that does not take its wake while *answer* says why: what each look counts."""

    def __init__(self, answer: str) -> None:
        self.answer: str | None = answer
        self.looks = 0
        self.taken: list[str] = []

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        self.looks += 1
        if self.answer is not None:
            return NotNow(self.answer)
        self.taken.append(message.delivery_id)
        return None


def _closed_orch() -> Any:
    orch = _orch(True)
    state = orch.dashboard_state
    state.conversation_log = None  # a closed chat whose transcript is not gone
    state.notification_bus = SimpleNamespace(push=lambda note: None)
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize("why", [inbox_worker.NOT_OPEN, "the session is paused"])
async def test_a_wake_allowed_while_the_chat_could_not_take_it_is_judged_again_when_it_can(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """Allowed at the first look; the chat is closed (or paused), the policy closes, then
    the chat can take it: that take refuses it, and the one-shot parks."""
    chat = Waiting(why)
    monkeypatch.setattr(inbox_worker, "_receive", chat.receive)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    _install(_OPEN)
    wakes = await _started(orch=_closed_orch())
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        await _fire(wakes, job)
        await async_wait_until(lambda: chat.looks >= 1)
        assert job.run_skipped is True
        _install(_CRON_OFF)
        chat.answer = None  # it can take it now
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: bool(wakes.pending.row(job.id).ended))
        assert chat.taken == [] and wakes.pending.row(job.id).outcome.get("denied") is True
        job.run_skipped = False
        await _fire(wakes, job)
        assert job.fire_time_denied is True and run_parks_one_shot(job) is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_looks_with_the_same_answer_leave_one_set_of_audit_rows(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = _audits(monkeypatch)
    chat = Waiting(inbox_worker.NOT_OPEN)
    monkeypatch.setattr(inbox_worker, "_receive", chat.receive)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    _install(_OPEN)
    wakes = await _started(orch=_closed_orch())
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        await _fire(wakes, job)
        await async_wait_until(lambda: chat.looks >= 1)
        for looked in range(chat.looks, chat.looks + 3):
            wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
            await async_wait_until(lambda: chat.looks > looked)
        assert chat.looks >= 4 and _fires(decisions) == ["allowed"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_send_judged_by_an_earlier_fire_is_judged_again_when_a_later_fire_did_not(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switch off: the fire judges and marks its row, the send fails, so nothing waits.
    The policy closes and the gateway starts with the switch on: the next fire sends the
    same id unjudged, its row says so, and the claim refuses it."""
    from kiro_crew.portable_events.api import Fault

    _install(_OPEN)
    off = await _started(on=False)
    made = await off.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    job = off.cron.get_job(made["id"])

    async def refused(_chat: Any, _event: Any) -> str:
        raise Fault("unavailable")

    monkeypatch.setattr(off, "send", refused)
    try:
        await _fire(off, job)
        row = off.pending.row(job.id)
        assert job.run_never_started is True and row.pending and row.checked is True
    finally:
        await off.stop()
    _install(_CRON_OFF)
    on = await _started(on=True)
    try:
        again = on.cron.get_job(made["id"])
        again.run_never_started = False
        await _fire(on, again)
        assert on.pending.row(job.id).outcome.get("denied") is True
        assert taken == [] and again.fire_time_denied is True
    finally:
        await on.stop()


@pytest.mark.asyncio
async def test_an_occurrence_counts_as_judged_only_while_every_send_of_it_was(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        await wakes.stop()  # nothing reads; only the rows are under test
        event = "sch_jobx_60"
        # Sent unjudged, then sent again by a fire that judged it: still judged at take.
        await wakes._claim_pending("jobx", event, checked=False)
        await wakes._claim_pending("jobx", event, checked=True)
        assert await wakes.checked_at_fire(event) is False
        # Sent judged, then again unjudged: judged at take too.
        await wakes._claim_pending("joby", "sch_joby_60", checked=True)
        assert await wakes.checked_at_fire("sch_joby_60") is True
        await wakes._claim_pending("joby", "sch_joby_60", checked=False)
        assert await wakes.checked_at_fire("sch_joby_60") is False
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_with_no_signing_key_the_fire_judges_as_before(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unsigned wake would reach the chat unjudged: the fire judges it instead."""
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        monkeypatch.setattr(wake_rights, "_key", lambda _label: None)  # no key on disk
        _install(_CRON_OFF)
        await _fire(wakes, job)
        assert taken == [] and job.fire_time_denied is True
        assert not wakes._open().backlog()["inboxes"] or not any(
            chat_wakes._holds(box) for box in wakes._open().backlog()["inboxes"]
        )
        assert wakes.pending.row(job.id).pending == ""  # nothing was sent
    finally:
        await wakes.stop()


async def _busy_then_free(wakes: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Make the chat busy, so a sent wake waits; returns what frees it."""
    busy = {"now": True}
    tab = SimpleNamespace(running=True, turn_running=True)
    wakes._orch.dashboard_state.get_slot = lambda _key: tab if busy["now"] else None
    monkeypatch.setattr(chat_wakes, "chat_session_key", lambda _state, _chat: "")

    def free() -> None:
        busy["now"] = False
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])

    return free


@pytest.mark.asyncio
async def test_a_wake_of_a_cancelled_schedule_still_meets_the_cron_jobs_own_gate(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        free = await _busy_then_free(wakes, monkeypatch)
        await _fire(wakes, job)
        assert await wakes.cancel(CHAT, job.id) is True
        _profile("cron")  # the chat's own surface still allows cron
        free()
        await async_wait_until(lambda: bool(wakes.pending.row(job.id).ended))
        assert taken == [] and wakes.pending.row(job.id).outcome.get("denied") is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_late_refusal_reaches_a_repeating_jobs_own_record(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        free = await _busy_then_free(wakes, monkeypatch)
        await _fire(wakes, job)
        assert job.run_skipped is True
        _install(_CRON_OFF)
        free()
        await async_wait_until(
            lambda: "governance" in (wakes.cron.get_job(job.id).last_error or "")
        )
        stored = wakes.cron.get_job(job.id)
        assert stored.enabled is True and stored.last_status == "error" and taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["busy", "unreadable"])
async def test_a_late_refusal_not_written_on_its_job_stays_owed_and_is_written_again(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """Both errors an owed end's report keeps it for (``OwedEnds._send``): a busy store's
    ``OSError``, and ``Fault("unavailable")`` for one that turned unreadable."""
    from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable
    from kiro_crew.portable_events.api import Fault

    _install(_OPEN)
    wakes = await _started()
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        await _busy_then_free(wakes, monkeypatch)
        await _fire(wakes, job)
        event_id = wakes.pending.row(job.id).pending
        refused = chat_wakes.denial("Error: cron scheduling blocked by governance policy")
        written = wakes.cron._deny_changed_script_locked

        def failing(*_a: Any) -> Any:
            if store == "busy":
                raise CronStoreBusy("the store is busy")
            raise CronStoreUnreadable("the store cannot be read")

        monkeypatch.setattr(wakes.cron, "_deny_changed_script_locked", failing)
        with pytest.raises(OSError if store == "busy" else Fault) as raised:
            await wakes.ended(event_id, refused)  # the report stays owed
        if store == "unreadable":
            assert raised.value.code == "unavailable"
        assert "governance" not in (wakes.cron.get_job(job.id).last_error or "")
        monkeypatch.setattr(wakes.cron, "_deny_changed_script_locked", written)
        # A fire that waits for the job's next occurrence does not take this one's refusal.
        wakes._waiting[f"sch_{job.id}_{int(time.time()) + 86400}"] = 1
        await wakes.ended(event_id, refused)  # the same report, again
        assert "governance" in (wakes.cron.get_job(job.id).last_error or "")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_one_shot_an_earlier_send_left_unjudged_stays_due_with_the_switch_off(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sent unjudged with the switch on, then a restart with it off: the next fire judges
    and sends the same id, but the row still says an unjudged send may wait, so the
    one-shot stays due for the claim's answer."""
    _install(_OPEN)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    on = await _started(on=True)
    made = await on.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    job = on.cron.get_job(made["id"])
    job.timeout_secs = 1
    try:
        await _busy_then_free(on, monkeypatch)
        await _fire(on, job)
        assert on.pending.row(job.id).checked is False
    finally:
        await on.stop()
    # Busy before the reader starts: it would offer the waiting wake at its first look.
    busy = _orch(False)
    busy.dashboard_state.get_slot = lambda _key: SimpleNamespace(running=True, turn_running=True)
    off = await _started(orch=busy)
    try:
        again = off.cron.get_job(made["id"])
        again.timeout_secs = 1
        again.run_skipped = again.run_never_started = False
        await _fire(off, again)
        assert off.pending.row(job.id).checked is False
        assert again.run_skipped is True and again.run_never_started is True
        assert run_parks_one_shot(again) is False
    finally:
        await off.stop()


@pytest.mark.asyncio
async def test_a_one_shot_judged_at_the_take_stays_due_while_it_waits(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        await _busy_then_free(wakes, monkeypatch)
        await _fire(wakes, job)
        # Not consumed: its next fire waits for the end and parks it on a refusal.
        assert job.run_skipped is True and job.run_never_started is True
        assert run_parks_one_shot(job) is False
        # Its first wait leaves a run row, as with the switch off; a fire again does not.
        assert job.quiet_run is False
        job.run_skipped = job.run_never_started = False
        await _fire(wakes, job)
        assert job.run_skipped is True and job.run_never_started is True
        assert job.quiet_run is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_wake_handed_over_again_is_neither_judged_nor_run(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = _audits(monkeypatch)
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        _install(_CRON_OFF)
        await _fire(wakes, job)
        ended = wakes.pending.row(job.id).ended
        assert ended and len(decisions) > 0
        seen = len(decisions)
        # The store hands it over again (its ack was lost), and the policy opened meanwhile.
        _install(_OPEN)
        event = wake_rights.wake_event(CHAT.inbox, ended, time.time(), "check", follows=True)
        answer = await wakes.reader._receive(CHAT, Message("again", "s", event), audited={})
        assert answer is None and taken == [] and len(decisions) == seen
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_wake_of_a_deleted_bots_chat_still_removes_its_repeats(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        monkeypatch.setattr(wakes.reader, "bot_is_deleted", lambda chat: chat == CHAT)
        _install(_CRON_OFF)
        await _fire(wakes, job)
        await async_wait_until(lambda: wakes.cron.get_job(made["id"]) is None)
        assert taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_run_now_is_a_fire_time_denial_too(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        monkeypatch.setattr(wakes.cron, "run_trigger", lambda _job_id: "manual")
        _install(_CRON_OFF)
        await _fire(wakes, job)
        assert taken == [] and job.fire_time_denied is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_wake_for_a_closed_chat_tells_nothing_and_opens_nothing(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started()
    looked: list[str] = []
    wakes._orch.dashboard_state.get_slot = lambda key: looked.append(key)  # closed: no tab
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        _profile("cron")
        await _fire(wakes, job)
        assert taken == [] and job.fire_time_denied is True
        assert not wakes.reader._notes._told  # no bell note about a closed chat
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refusal_whose_end_a_restart_cut_is_reported_at_the_next_start(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.portable_events.api import Fault

    _install(_OPEN)
    wakes = await _started()
    made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    job = wakes.cron.get_job(made["id"])
    _install(_CRON_OFF)

    async def unavailable(_event_id: str, _outcome: dict[str, Any]) -> None:
        raise Fault("unavailable")  # the gateway stops before Scheduling hears it

    monkeypatch.setattr(wakes.reader._owed, "_report", unavailable)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    job.timeout_secs = 1
    try:
        await wakes._fire(job)
        assert job.fire_time_denied is False  # the fire did not hear the refusal
        await async_wait_until(
            lambda: not any(chat_wakes._holds(box) for box in wakes._open().backlog()["inboxes"])
        )
    finally:
        await wakes.stop()
    again = await _started()
    try:
        # The refusal was owed on disk: reported now, and the wake is not offered again.
        row = again.pending.row(job.id)
        assert row.ended and row.outcome.get("denied") is True and taken == []
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_wake_sent_with_the_switch_on_is_judged_after_a_restart_with_it_off(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started(on=True)
    made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    job = wakes.cron.get_job(made["id"])
    await wakes.stop()  # no reader takes what is sent below
    event_id, _ran = await wakes._claim_pending(job.id, f"sch_{job.id}_{int(time.time())}")
    await wakes.send(
        CHAT, wake_rights.wake_event(CHAT.inbox, event_id, time.time(), "check", follows=True)
    )
    _install(_CRON_OFF)
    off = await _started(on=False)
    try:
        await async_wait_until(lambda: bool(off.pending.row(job.id).ended))
        assert off.pending.row(job.id).outcome.get("denied") is True and taken == []
    finally:
        await off.stop()


@pytest.mark.asyncio
async def test_with_the_switch_off_the_fire_judges_and_the_claim_does_not_again(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = _audits(monkeypatch)
    _install(_OPEN)
    wakes = await _started(on=False)
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        other = await wakes.schedule(CHAT, "again", {"at_ts": time.time() + 900}, follows=True)
        job = wakes.cron.get_job(made["id"])
        await _fire(wakes, job)
        assert len(taken) == 1 and _fires(decisions) == ["allowed"]
        _install(_CRON_OFF)
        refused = wakes.cron.get_job(other["id"])
        await _fire(wakes, refused)
        # Refused at the fire, as before: nothing was sent.
        assert refused.fire_time_denied is True and len(taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_event_services_wake_is_not_judged(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = _audits(monkeypatch)
    _install(_CRON_OFF)
    wakes = await _started()
    try:
        event = wake_rights.signed_event(
            CHAT.inbox,
            "evt_sub_1",
            time.time(),
            "[MCP event] x",
            follows=False,
            kind="kiro.event.match",
            own=False,
        )
        await wakes.send(CHAT, event)
        await async_wait_until(lambda: len(taken) == 1)
        assert _fires(decisions) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_unreadable_transcript_holds_the_wake_and_says_so_once(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        wakes._orch.dashboard_state = governed._closed_state({CHAT.history: ({}, False)})
        event = wake_rights.wake_event(CHAT.inbox, "sch_job1_60", 60.0, "check", follows=True)
        message = Message("delivery", "sender", event)
        policy = wake_policy.ClaimPolicy(wakes)
        assert await policy.applies(CHAT, message, True)
        said: list[tuple[Any, ...]] = []
        monkeypatch.setattr(wake_policy.logger, "warning", lambda *args: said.append(args))
        for _ in range(3):
            answer = await policy.judge(CHAT, message)
            assert isinstance(answer, NotNow) and answer.reason == wake_policy.UNREADABLE
        assert [args[1] for args in said] == ["sch_job1_60"]
    finally:
        await wakes.stop()

"""Loop jobs (``scheduling/loops.py``): a plain nudge loop on the quiet-time schedule.

Each test names the behaviour row of today's nudge loop it keeps (``NU-A*``). The engine,
the inbox store, the Receiver and the signatures are real; the chat's turn is the fake
``inbox_worker._receive`` that ``test_schedule_wakes.py`` uses, and the host reads (memory,
posture, the runtime ceiling) are stubbed. Every loop here waits an hour between wakes, so
the engine's own timer never fires one while a test runs; a test wakes it with
``ChatWakes._fire`` and moves its occurrence and its last turn end by hand.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import chat_gone, deliver, inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes, idle, loops
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
HOUR = 3600
CEILING = 7 * 86400
#: Which interval the next fire of a test stands for.
_OCCURRENCES = itertools.count(1)


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Host:
    """The host reads a loop's fire makes: memory, and the boot pacer's posture."""

    def __init__(self) -> None:
        self.admitted = True

    async def admission(self) -> tuple[bool, str]:
        return self.admitted, "" if self.admitted else "memory is critical"


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Host:
    seen = Host()

    async def ample() -> str:
        return "ample"

    monkeypatch.delenv("KIROCREW_AUTONUDGE", raising=False)
    monkeypatch.setattr("kiro_crew.autonudge_service.memory_hold.read_admission", seen.admission)
    monkeypatch.setattr("kiro_crew.autonudge_service.boot_pacer.read_host_posture", ample)
    monkeypatch.setattr("kiro_crew.autonudge_service.boot_pacer.BOOT_WAKE_GAP_SECS", 0.0)
    monkeypatch.setattr("kiro_crew.monitoring.limits.runtime_ceiling_secs", lambda: CEILING)
    # The fire's wait for its turn: 6 s, as the floor allows.
    monkeypatch.setattr("kiro_crew.cron_service.execution.effective_wake_budget", lambda _job: 36)
    return seen


class Chat:
    """What the chat took, and what it answers next."""

    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        self.taken.append({"event": message.event, "delivery_id": message.delivery_id, **kw})
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


def _orch(slot: Any = None) -> Any:
    state = SimpleNamespace(get_slot=lambda _key: slot, notify=lambda *a, **k: None)
    return SimpleNamespace(dashboard_state=state)


async def _started(slot: Any = None) -> ChatWakes:
    wakes = build(_orch(slot), ENTRY)
    await wakes.start()
    return wakes


async def _loop(wakes: ChatWakes, **kw: Any) -> str:
    made = await wakes.loops.add(CHAT, "check the build", HOUR, follows=True, **kw)
    return str(made["id"])


def _job(wakes: ChatWakes, job_id: str) -> Any:
    assert wakes.cron is not None
    job = wakes.cron.get_job(job_id)
    assert job is not None
    return job


def _next_occurrence(wakes: ChatWakes, job_id: str) -> Any:
    """The job as its next fire holds it: an occurrence no fire of this test used, also
    across a restart, and its last turn's end an interval and more behind, so its event is
    due at once."""
    job = _job(wakes, job_id)
    job.last_run_ts = job.created_ts + HOUR * next(_OCCURRENCES)
    assert wakes.idle is not None
    row = wakes.idle.rows.get(job_id)
    if row is not None:
        row["end"] = max(row["end"] - 2 * HOUR, 0.0)
    return job


async def _wake(wakes: ChatWakes, job_id: str, chat: Chat) -> None:
    """One fire, and its turn's end counted."""
    before = len(chat.taken)
    await wakes._fire(_next_occurrence(wakes, job_id))
    await async_wait_until(lambda: len(chat.taken) == before + 1 and not wakes._ends)


def _stops(home: Path) -> list[dict[str, Any]]:
    path = home / "logs" / "autonudge_stops.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ── The row ──


def test_an_unreadable_row_takes_todays_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.monitoring.limits.runtime_ceiling_secs", lambda: CEILING)
    for raw in (None, "x", {}, {"max_cycles": "24", "max_runtime_secs": True, "loop_id": 5}):
        row = loops.row_of(raw, "job1")
        assert (row.loop_id, row.max_cycles, row.max_runtime_secs) == ("job1", 24, CEILING)
        assert row.stopped_reason == "" and row.held is False
    # A count given as true is no count, and a cap out of range is the default.
    row = loops.row_of({"start_failures": True, "max_cycles": 5000}, "job1")
    assert (row.start_failures, row.max_cycles) == (0, 24)
    kept = loops.row_of({"loop_id": "ab12cd34", "max_cycles": 0, "max_runtime_secs": 0}, "j")
    assert (kept.loop_id, kept.max_cycles, kept.max_runtime_secs) == ("ab12cd34", 0, 0)


def test_its_row_is_a_file_an_older_build_never_rewrites(tmp_path: Path) -> None:
    """NU-A14: an older build loads and saves ``idle.json`` keeping only ``end`` and
    ``wakes``; the loop's own fields are in :data:`loops.FILE_NAME`, which it never opens."""
    store = loops.LoopRows(tmp_path / loops.FILE_NAME)
    store.rows["j1"] = {"loop_id": "ab12cd34", "max_cycles": 3, "held": True}
    store.write(json.dumps(store.rows))
    timing = idle.IdleRows(tmp_path / idle.FILE_NAME)
    timing.ended("j1", 1234.5)
    timing.save()  # what an older build writes back for every job
    again = loops.LoopRows(tmp_path / loops.FILE_NAME)
    again.load()
    row = loops.row_of(again.rows["j1"], "j1")
    assert (row.loop_id, row.max_cycles, row.held) == ("ab12cd34", 3, True)
    assert loops.FILE_NAME != idle.FILE_NAME


def test_the_caps_end_it_with_todays_reasons() -> None:
    """NU-A40, A42, A22, A23: the old engine's reason names, a cap of 0 being none."""
    row = loops.LoopRow("l1", max_cycles=3, max_runtime_secs=600)
    assert loops.stop_of(row, 2, 599) == ""
    assert loops.stop_of(row, 3, 0) == "cycle_cap"
    assert loops.stop_of(row, 0, 600) == "runtime_budget"
    assert loops.stop_of(loops.LoopRow("l1", max_cycles=0, max_runtime_secs=0), 10_000, 1e9) == ""
    assert loops.stop_of(loops.LoopRow("l1", start_failures=5), 0, 0) == "session_start_failures"
    assert loops.stop_of(loops.LoopRow("l1", failures=5), 0, 0) == "consecutive_failures"
    assert loops.stop_of(loops.LoopRow("l1", start_failures=4, failures=4), 0, 0) == ""


def test_the_signed_list_of_a_schedule_keeps_its_shape() -> None:
    """A later build that signs other values would make every loop's grant fail at once,
    and every loop would wake untrusted: the list a grant covers is pinned."""
    job: Any = SimpleNamespace(
        schedule=SimpleNamespace(kind="every", every_secs=HOUR, at_ts=None, cron_expr=None),
        timezone="",
    )
    rule = chat_wakes.time_rule(job)
    assert rule == ["every", HOUR, None, None, ""]
    said = wake_rights._row_said(CHAT.inbox, "wake abc", ["check", rule], True)
    assert said == [CHAT.inbox, "wake abc", ["check", ["every", HOUR, None, None, ""]], True]


# ── Arming ──


@pytest.mark.asyncio
async def test_the_callers_caps_are_kept(key: None, home: Path, host: Host, chat: Chat) -> None:
    """NU-A32, A34: the caller's cycle cap and runtime; 24 and the ceiling by default."""
    wakes = await _started()
    try:
        set_by = await _loop(wakes, max_cycles=3, max_runtime_secs=900)
        default = await _loop(wakes)
        none = await _loop(wakes, max_cycles=0, max_runtime_secs=0, unbounded=True)
        assert (wakes.loops.row(set_by).max_cycles, wakes.loops.row(set_by).max_runtime_secs) == (
            3,
            900,
        )
        assert (wakes.loops.row(default).max_cycles, wakes.loops.row(default).max_runtime_secs) == (
            24,
            CEILING,
        )
        assert (wakes.loops.row(none).max_cycles, wakes.loops.row(none).max_runtime_secs) == (0, 0)
        for bad in (
            {"max_cycles": 1001},
            {"max_cycles": -1},
            {"origin": "cron"},
            # A budget as ``monitor_start`` checks it: none only from the owner's route.
            {"max_runtime_secs": -1},
            {"max_runtime_secs": 0},
            {"max_runtime_secs": CEILING + 1},
            {"max_runtime_secs": True},
        ):
            with pytest.raises(ValueError):
                await _loop(wakes, **bad)
        with pytest.raises(ValueError):
            await wakes.loops.add(CHAT, "x", 14, follows=True)
        ids = {wakes.loops.row(job).loop_id for job in (set_by, default, none)}
        assert len(ids) == 3 and all(len(i) == 8 for i in ids)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_loop_job_is_no_schedule_of_the_chat(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``schedule list`` does not show it, ``cancel`` does not find it, and it does not count
    toward the chat's 20."""

    async def session_key(*_a: Any) -> str:
        return "dashboard:tab-1"

    monkeypatch.setattr(chat_wakes, "session_key_of", session_key)
    monkeypatch.setattr(chat_wakes, "governance_refusal", lambda *_a, **_k: None)
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        assert await wakes.list(CHAT) == []
        assert await wakes.cancel(CHAT, job_id) is False
        for _ in range(chat_wakes.WAKES_MAX):
            await wakes.schedule(CHAT, "check", {"every_secs": HOUR}, follows=True)
        assert len(await wakes.list(CHAT)) == chat_wakes.WAKES_MAX
        assert _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


# ── The wake ──


@pytest.mark.asyncio
async def test_its_wake_is_an_auto_nudge_cycle(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A46, U6: ``[auto-nudge cycle N]`` and its budget line, then the message; the turn
    is the loop's own (``meta.nudge``), in the chat's mode, and the count rises."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=5)
        await _wake(wakes, job_id, chat)
        await _wake(wakes, job_id, chat)
        first, second = chat.taken
        assert first["own_text"].startswith("[auto-nudge cycle 1]\n[patrol budget: cycle 1/5")
        assert second["own_text"].startswith("[auto-nudge cycle 2]\n")
        assert "check the build" in second["own_text"]
        loop_id = wakes.loops.row(job_id).loop_id
        assert second["nudge"] == {
            "cycle": 2,
            "loop_id": loop_id,
            "shown": second["own_text"],
            # Skill triggers read the loop's own words, not the header (``_skill_trigger_text``).
            "trigger": "check the build",
            "self_armed": False,
        }
        assert second["crew"] is True and second["signed"] is True and second["tab"] == "tab-1"
        assert second["delivery_id"].startswith(f"{idle.ID_PREFIX}{job_id}_")
        assert wakes.loops.wakes(job_id) == 2
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_banner_is_the_row_and_the_prompt_stays_whole(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """The banner shortens the transcript row only, as today."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes, banner="Babysitting the PR")
        await _wake(wakes, job_id, chat)
        (taken,) = chat.taken
        assert taken["nudge"]["shown"] == "[auto-nudge cycle 1]\nBabysitting the PR"
        assert "check the build" in taken["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_cycle_cap_disables_the_job_and_keeps_it(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A40: at the cap the loop stops with ``cycle_cap``; the job stays, disabled, its row
    says why, and the stop record is written as the old engine's is (NU-A48)."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=2)
        await _wake(wakes, job_id, chat)
        assert _job(wakes, job_id).enabled
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        assert wakes.loops.row(job_id).stopped_reason == "cycle_cap"
        (stop,) = _stops(home)
        assert stop["reason"] == "cycle_cap" and stop["kind"] == "loop"
        assert stop["cycle_count"] == 2 and stop["slot_key"] == "tab-1"
        # A stopped loop's fire sends nothing.
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert len(chat.taken) == 2
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_runtime_budget_disables_the_job_before_it_sends(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A42, A35: past its runtime on the awake clock the fire ends it and sends nothing."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_runtime_secs=600)
        monkeypatch.setattr(wakes.loops, "elapsed", lambda _job, _created: 600.0)
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        assert not _job(wakes, job_id).enabled
        assert wakes.loops.row(job_id).stopped_reason == "runtime_budget"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_its_stop_file_ends_it_as_done(key: None, home: Path, host: Host, chat: Chat) -> None:
    """NU-A43: the file exists at the fire: ``stop_sentinel``, which the popover shows as
    Done and no Resume revives."""
    stop_file = home / "stop-now"
    wakes = await _started()
    try:
        job_id = await _loop(wakes, stop_file=str(stop_file))
        await _wake(wakes, job_id, chat)
        stop_file.write_text("done", encoding="utf-8")
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert len(chat.taken) == 1
        assert wakes.loops.row(job_id).stopped_reason == "stop_sentinel"
        assert not _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_start_failures_defer_at_three_and_stop_it_at_five(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A22: three cycles with no session defer the next wake once per streak value, five
    stop it; a landed turn clears the streak."""
    deferred: list[int] = []

    def backoff(tries: int, _every: float) -> float:
        deferred.append(tries)
        return 0.0

    monkeypatch.setattr(idle, "backoff", backoff)
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        for _ in range(3):
            await wakes.loops.start_failed(job_id)
        await _wake(wakes, job_id, chat)
        await _wake(wakes, job_id, chat)
        assert deferred == [0]  # once for the streak of 3, then it fires as it is
        await wakes.loops.turn_landed(job_id)
        assert wakes.loops.row(job_id).start_failures == 0
        for _ in range(5):
            await wakes.loops.start_failed(job_id)
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert len(chat.taken) == 2
        assert wakes.loops.row(job_id).stopped_reason == "session_start_failures"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_five_failed_turns_stop_it(key: None, home: Path, host: Host, chat: Chat) -> None:
    """NU-A23."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        for _ in range(4):
            await wakes.loops.turn_failed(job_id)
        await _wake(wakes, job_id, chat)
        await wakes.loops.turn_failed(job_id)
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert len(chat.taken) == 1
        assert wakes.loops.row(job_id).stopped_reason == "consecutive_failures"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_structural_error_of_its_own_last_turn_stops_it(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A24: the verdict the turn recorded for this loop's id stops it; one for another
    loop does not."""
    slot = SimpleNamespace(
        _last_turn_structural_terminal=True, _last_turn_structural_terminal_loop_id="other"
    )
    wakes = await _started(slot)
    try:
        job_id = await _loop(wakes)
        job = _next_occurrence(wakes, job_id)
        # The run's time: a minute from now, on the clock the fire reads.
        stop_at = loops.time.monotonic() + 60
        assert await wakes.loops.before_fire(job, CHAT, stop_at) is True
        slot._last_turn_structural_terminal_loop_id = wakes.loops.row(job_id).loop_id
        assert await wakes.loops.before_fire(job, CHAT, stop_at) is False
        assert wakes.loops.row(job_id).stopped_reason == "structural_terminal"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_unanswered_approval_holds_it_until_a_person_answers(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A25: held, its fire skips the run and the loop stays; released, it wakes."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await wakes.loops.hold(job_id)
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        assert _job(wakes, job_id).enabled and wakes.loops.row(job_id).stopped_reason == ""
        # Its wake came due during the hold: the answer wakes it at once.
        await wakes.loops.release(job_id)
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert not wakes.loops.row(job_id).held
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_critical_memory_holds_its_wake(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A21: a host at critical memory skips the run, past the run's time; nothing stops."""
    host.admitted = False
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        assert _job(wakes, job_id).enabled
        host.admitted = True
        await _wake(wakes, job_id, chat)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_run_now_skips_the_quiet_release_and_the_memory_hold(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A6, A21: a wake ran a moment ago, so the next waits an hour of quiet; Run now
    wakes the chat at once, at critical memory too."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        assert wakes.cron is not None and wakes.cron.trigger_run(job_id)
        await async_wait_until(lambda: len(chat.taken) == 1 and not wakes.cron.is_running(job_id))
        assert wakes.idle is not None and wakes.idle.end(job_id) > 0
        host.admitted = False
        assert await wakes.loops.run_now(job_id)
        await async_wait_until(lambda: len(chat.taken) == 2)
        assert chat.taken[1]["own_text"].startswith("[auto-nudge cycle 2]")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_kirocrew_autonudge_0_holds_every_loop(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A56."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        monkeypatch.setenv("KIROCREW_AUTONUDGE", "0")
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        assert _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_first_fire_in_a_process_waits_for_the_boot_pacer(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A15: after a start, due loops are released one by one in the order they fire;
    a later fire of the same loop does not queue again."""
    released: list[str] = []

    class Pacer:
        def queue(self, ids: list[str]) -> None:
            return None

        async def wait_turn(self, job_id: str) -> None:
            released.append(job_id)

    wakes = await _started()
    try:
        wakes.loops._pacer = Pacer()  # type: ignore[assignment]
        first = await _loop(wakes)
        second = await _loop(wakes)
        await _wake(wakes, first, chat)
        await _wake(wakes, second, chat)
        await _wake(wakes, first, chat)
        assert released == [first, second]
    finally:
        await wakes.stop()


# ── Restarts and older builds ──


@pytest.mark.asyncio
async def test_a_restart_keeps_the_count_the_deadline_and_the_caps(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A14: a restart never stops a loop; its count goes on from where it was."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=7)
        await _wake(wakes, job_id, chat)
        assert wakes.idle is not None
        end = wakes.idle.end(job_id)
    finally:
        await wakes.stop()
    again = await _started()
    try:
        assert again.idle is not None
        assert (again.idle.wakes(job_id), again.idle.end(job_id)) == (1, end)
        assert again.loops.row(job_id).max_cycles == 7 and _job(again, job_id).enabled
        await _wake(again, job_id, chat)
        assert chat.taken[-1]["own_text"].startswith("[auto-nudge cycle 2]")
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_an_unreadable_loop_row_after_a_restart_still_wakes(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """A row that cannot be read is no reason to stop: the defaults hold."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=2)
    finally:
        await wakes.stop()
    (chat_wakes.store_dir() / loops.FILE_NAME).write_text("{not json", encoding="utf-8")
    again = await _started()
    try:
        assert again.loops.row(job_id).max_cycles == loops.DEFAULT_MAX_CYCLES
        await _wake(again, job_id, chat)
        assert _job(again, job_id).enabled
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_loop_whose_grant_fails_after_a_restart_still_wakes_untrusted(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """Rule 1 of the move: a job whose text changed on disk outside the gateway keeps
    waking, untrusted, and keeps counting. Nothing stops it."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await _wake(wakes, job_id, chat)
        assert chat.taken[0]["crew"] is True
    finally:
        await wakes.stop()
    store = chat_wakes.store_dir() / "cron-store" / "crons.json"
    data = json.loads(store.read_text(encoding="utf-8"))
    (record,) = [job for job in data["jobs"] if job["id"] == job_id]
    record["message"] = "check the build, then push"
    store.write_text(json.dumps(data), encoding="utf-8")
    again = await _started()
    try:
        await _wake(again, job_id, chat)
        last = chat.taken[-1]
        assert last["crew"] is False and last["signed"] is True
        assert last["own_text"].startswith("[auto-nudge cycle 2]")
        assert _job(again, job_id).enabled and again.loops.row(job_id).stopped_reason == ""
        assert again.loops.wakes(job_id) == 2
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_quiet_schedule_build_does_not_retire_a_loop_job(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that knows quiet-time schedules but not loops reads the ``wakes-loop:``
    target as naming no chat: its fire errors before any limit, and its error streak never
    pauses the job. Its ``list`` and gone-chat sweep, which match ``wakes:`` targets, never
    see it."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        job = _job(wakes, job_id)
        assert job.target_session_key.startswith(loops.TARGET_PREFIX)
        assert chat_wakes.conversation_in(job.target_session_key) is None
        assert job.target_session_key != CHAT.inbox
        assert job.auto_pause_after_failures == 0
        # This build with the loop reading taken away, as the older one reads it.
        monkeypatch.setattr(loops, "chat_of", lambda _target: None)
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert job.last_error == "this schedule names no chat" and chat.taken == []
        assert wakes.cron is not None and wakes.cron.get_job(job_id) is not None
        assert job.enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_gone_chat_loses_its_loop_jobs(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A13: a chat whose transcript is gone for good takes its loops with it."""
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    monkeypatch.setattr(chat_gone, "is_trashed", lambda _chat: False)
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await wakes.reader._forget(CHAT, wakes._orch.dashboard_state, chat_gone.GONE_SECS)
        assert wakes.cron is not None and wakes.cron.get_job(job_id) is None
        assert wakes.loops.store is not None and job_id not in wakes.loops.store.rows
    finally:
        await wakes.stop()


# ── What a loop job is given, and what it keeps ──


@pytest.mark.asyncio
async def test_its_text_is_redacted_as_a_schedules_is(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """The inbox may be a service of somebody else: a credential never reaches it."""
    wakes = await _started()
    try:
        made = await wakes.loops.add(CHAT, "check with password=hunter2secret", HOUR, follows=True)
        assert "hunter2secret" not in _job(wakes, made["id"]).message
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_text_no_inbox_could_take_is_refused(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """Under cron's own limit but over the inbox's event limit: refused, nothing kept."""
    wakes = await _started()
    try:
        with pytest.raises(ValueError, match="too long"):
            await wakes.loops.add(CHAT, "x" * 40_000, HOUR, follows=True)
        assert wakes.loops.jobs_of(CHAT) == []
        assert wakes.loops.store is not None and wakes.loops.store.rows == {}
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_change_not_on_disk_is_not_acknowledged(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An arm whose row cannot be written sets nothing; a hold that cannot be written
    raises and leaves the row as it was."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)

        def full(_self: Any, _text: str) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(loops.LoopRows, "write", full)
        with pytest.raises(ValueError, match="cannot keep"):
            await _loop(wakes)
        assert [job.id for job in wakes.loops.jobs_of(CHAT)] == [job_id]
        with pytest.raises(OSError):
            await wakes.loops.hold(job_id)
        assert wakes.loops.row(job_id).held is False
    finally:
        await wakes.stop()


def test_a_crew_or_member_chat_takes_only_a_loop_it_armed() -> None:
    """NU-A29, as ``_dashboard_mode_admits``: the sealed row's ``self_armed`` decides."""
    assert loops.admits(SimpleNamespace(mode="chat"), {"self_armed": False})
    for mode in ("crew", "member"):
        assert not loops.admits(SimpleNamespace(mode=mode), {"self_armed": False})
        assert not loops.admits(SimpleNamespace(mode=mode), {"self_armed": "yes"})
        assert loops.admits(SimpleNamespace(mode=mode), {"self_armed": True})


@pytest.mark.asyncio
async def test_a_waiting_wake_is_judged_again_when_the_chat_takes_it(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A25, A43: a hold set after the fire keeps the waiting wake waiting; a stop file
    that appeared since ends the loop and drops it."""
    stop_file = home / "stop-now"
    wakes = await _started()
    try:
        job_id = await _loop(wakes, stop_file=str(stop_file))
        event_id = f"{idle.ID_PREFIX}{job_id}_1"
        assert wakes.quiet_state(CHAT, event_id) == "live" and not wakes.waits(CHAT, event_id)
        await wakes.loops.hold(job_id)
        # Held: set aside, never dropped, and a turn already running still counts.
        assert wakes.waits(CHAT, event_id) and wakes.quiet_state(CHAT, event_id) == "live"
        await wakes.loops.release(job_id)
        assert await wakes.loops.at_delivery(CHAT, job_id) is True
        stop_file.write_text("done", encoding="utf-8")
        assert await wakes.loops.at_delivery(CHAT, job_id) is False
        assert wakes.loops.row(job_id).stopped_reason == "stop_sentinel"
        assert wakes.quiet_state(CHAT, event_id) == "gone"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_its_wake_in_a_closed_chat_waits_with_a_reminders_note(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A13: a closed chat's loop wake waits, and the bell names it as any waiting
    reminder, with the loop's own words."""
    told: list[tuple[Conversation, str]] = []

    async def tell(_state: Any, at: Conversation, _wake_id: str, *, due: float, said: str):
        told.append((at, said))

    monkeypatch.setattr(chat_gone, "is_gone", lambda _state, _chat, _late: False)
    wakes = await _started()
    try:
        monkeypatch.setattr(wakes.reader._notes, "tell", tell)
        job_id = await _loop(wakes)
        chat.answer = NotNow(inbox_worker.NOT_OPEN)
        await wakes._fire(_next_occurrence(wakes, job_id))
        await async_wait_until(lambda: bool(told))
        assert told[0] == (CHAT, "check the build") and chat.taken == []
        assert _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_resume_resets_only_the_bound_that_ended_it(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A45: a spent cap counts from zero again and the loop wakes; a finished loop (its
    stop file) does not resume."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        assert await wakes.loops.resume(job_id)
        assert _job(wakes, job_id).enabled and wakes.loops.wakes(job_id) == 0
        await _wake(wakes, job_id, chat)
        assert chat.taken[-1]["own_text"].startswith("[auto-nudge cycle 1]")
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        finished = await _loop(wakes, stop_file=str(home / "done"))
        (home / "done").write_text("done", encoding="utf-8")
        await wakes._fire(_next_occurrence(wakes, finished))
        assert wakes.loops.row(finished).stopped_reason == "stop_sentinel"
        assert await wakes.loops.resume(finished) is False
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_spent_cap_stops_it_after_the_grace_and_no_cycle_runs_meanwhile(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A41, the recorded decision on a loop at its cycle cap: a controller that ends its
    own loop just after the last cycle gets there first; a fire inside the grace sends
    nothing and ends it."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 3600.0)  # flake-ok: outlasts the test
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1)
        await wakes._fire(_next_occurrence(wakes, job_id))
        await async_wait_until(lambda: wakes.loops.wakes(job_id) == 1)
        assert _job(wakes, job_id).enabled  # still within the grace
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert len(chat.taken) == 1 and not _job(wakes, job_id).enabled
        assert wakes.loops.row(job_id).stopped_reason == "cycle_cap"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_with_no_signing_key_the_fire_waits(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unsigned, a wake would name no loop and count no cycle: the run is skipped instead."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        monkeypatch.setattr(wake_rights, "key_readable", lambda: False)
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == [] and _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_run_now_releases_an_approval_hold(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """NU-A6, A25: the person's Run now wakes a held loop and ends the hold."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await wakes.loops.hold(job_id)
        assert await wakes.loops.run_now(job_id)
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert not wakes.loops.row(job_id).held
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_hold_hands_its_time_back_to_the_budget(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A35: time spent waiting on a person is not runtime spent. In one process it is
    read on the awake clock, so a host asleep during the hold hands back nothing; after a
    restart, by the stored wall-clock start."""
    wall, awake = [1_800_000_000.0], [5_000.0]
    monkeypatch.setattr(loops, "_now", lambda: wall[0])
    monkeypatch.setattr("kiro_crew.platform_compat.awake_now", lambda: awake[0])
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await wakes.loops.hold(job_id)
        wall[0] += 3600  # an hour, of which the host slept all but 100 s
        awake[0] += 100
        await wakes.loops.release(job_id)
        assert wakes.loops.row(job_id).held_secs == 100
        await wakes.loops.hold(job_id)
        wakes.loops._held_awake.clear()  # as after a restart
        wall[0] += 50
        await wakes.loops.release(job_id)
        assert wakes.loops.row(job_id).held_secs == 150
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_store_that_could_not_be_read_is_never_written_over(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A passing read fault hides the rows; no write replaces them until a read succeeds."""
    wakes = await _started()
    try:
        first = await _loop(wakes, max_cycles=3)
        store = wakes.loops.store
        assert store is not None
        on_disk = (chat_wakes.store_dir() / loops.FILE_NAME).read_text(encoding="utf-8")
        store.rows, store.unread = {}, True
        real_load = loops.LoopRows.load

        def still_failing(self: Any) -> None:
            self.unread = True

        monkeypatch.setattr(loops.LoopRows, "load", still_failing)
        with pytest.raises(OSError):
            await wakes.loops.hold(first)
        with pytest.raises(ValueError):
            await _loop(wakes)
        assert (chat_wakes.store_dir() / loops.FILE_NAME).read_text(encoding="utf-8") == on_disk
        monkeypatch.setattr(loops.LoopRows, "load", real_load)
        await wakes.loops.hold(first)
        assert wakes.loops.row(first).held and wakes.loops.row(first).max_cycles == 3
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_whose_reason_is_not_written_is_not_resumed(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job is disabled all the same, and stays so until its reason is on disk."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        real_write = loops.LoopRows.write

        def full(_self: Any, _text: str) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(loops.LoopRows, "write", full)
        assert await wakes.loops.stop(job_id, "stop_sentinel") is False
        assert wakes.loops.row(job_id).stopped_reason == ""
        assert not _job(wakes, job_id).enabled
        assert await wakes.loops.resume(job_id) is False
        monkeypatch.setattr(loops.LoopRows, "write", real_write)
        # Disabled with no stored reason: nothing says it may run again, also after a
        # restart, so it does not resume.
        assert wakes.loops.row(job_id).stopped_reason == ""
        assert await wakes.loops.resume(job_id) is False
        assert not _job(wakes, job_id).enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_first_stop_reason_stands(key: None, home: Path, host: Host, chat: Chat) -> None:
    """Two stops at once (a stop file found as the cap grace ends): the first reason is
    kept, so a finished loop never reads as resumable."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        done = await asyncio.gather(
            wakes.loops.stop(job_id, "stop_sentinel"), wakes.loops.stop(job_id, "cycle_cap")
        )
        assert done == [True, False]
        assert wakes.loops.row(job_id).stopped_reason == "stop_sentinel"
        assert await wakes.loops.resume(job_id) is False
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancelled_writer_finishes_before_the_next_write(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller cancelled while its row is being written does not let another write in
    before it: both holds are on disk."""
    wakes = await _started()
    try:
        first, second = await _loop(wakes), await _loop(wakes)
        gate = threading.Event()
        real_write = loops.LoopRows.write

        def slow(self: Any, text: str) -> None:
            gate.wait(default_timeout())
            real_write(self, text)

        monkeypatch.setattr(loops.LoopRows, "write", slow)
        held = asyncio.ensure_future(wakes.loops.hold(first))
        await async_wait_until(lambda: wakes.loops._lock.locked())
        held.cancel()
        other = asyncio.ensure_future(wakes.loops.hold(second))
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await held
        await other
        await async_wait_until(lambda: not wakes.loops._lock.locked())
        on_disk = json.loads((chat_wakes.store_dir() / loops.FILE_NAME).read_text("utf-8"))
        assert on_disk[first]["held"] is True and on_disk[second]["held"] is True
    finally:
        await wakes.stop()


async def _resume_while(
    wakes: ChatWakes, job_id: str, during: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resume *job_id* with its rows' write held until *during* ran on the event loop."""
    gate = threading.Event()
    entered = threading.Event()
    real_write = loops.LoopRows.write

    def held(self: Any, text: str) -> None:
        entered.set()
        gate.wait(default_timeout())
        real_write(self, text)

    monkeypatch.setattr(loops.LoopRows, "write", held)
    resumed = asyncio.ensure_future(wakes.loops.resume(job_id))
    await async_wait_until(entered.is_set)
    during()
    gate.set()
    assert await resumed


@pytest.mark.asyncio
async def test_a_turn_of_another_schedule_that_ends_during_a_loop_write_is_kept(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet-time schedules that are not loops share ``idle.json``: a loop's write never
    rolls back their counts."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        assert wakes.idle is not None
        await _resume_while(wakes, job_id, lambda: wakes.idle.ended("other", 1234.5), monkeypatch)
        assert wakes.idle.rows["other"] == {"end": 1234.5, "wakes": 1}
        assert wakes.idle.wakes(job_id) == 0
    finally:
        await wakes.stop()


@pytest.mark.parametrize("meanwhile", ["its turn ends", "it is forgotten"])
@pytest.mark.asyncio
async def test_a_change_of_the_same_row_during_a_loop_write_is_kept(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
) -> None:
    """A resume resets the count while the loop's own turn ends, or the row goes: the wake
    still counts, and a removed row does not come back."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        rows = wakes.idle
        assert rows is not None
        if meanwhile == "its turn ends":
            await _resume_while(wakes, job_id, lambda: rows.ended(job_id, 1234.5), monkeypatch)
            assert rows.rows[job_id] == {"end": 1234.5, "wakes": 1}
        else:
            await _resume_while(wakes, job_id, lambda: rows.forget(job_id), monkeypatch)
            assert job_id not in rows.rows
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_resume_resets_each_spent_bound_on_its_own(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop past both its cap and its budget: resume resets both."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1, max_runtime_secs=600)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        assert wakes.loops.row(job_id).stopped_reason == "cycle_cap"
        from kiro_crew.autonudge_service import model

        real = model.runtime_elapsed
        monkeypatch.setattr(model, "runtime_elapsed", lambda _loop, _start: 600.0)
        assert await wakes.loops.resume(job_id)
        row = wakes.loops.row(job_id)
        assert wakes.loops.wakes(job_id) == 0 and row.runtime_from > 0
        monkeypatch.setattr(model, "runtime_elapsed", real)
        assert wakes.loops.stop_reason(job_id) == ""
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_text_too_long_once_signed_is_refused_with_no_key_too(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measured with its signature even while the key cannot be read, so it never becomes
    too long once the key is back."""
    from kiro_crew.portable_events.api import EVENT_MAX_BYTES

    wakes = await _started()
    try:
        monkeypatch.setattr(wake_rights, "_key", lambda _label: None)
        probe = wake_rights.wake_event(CHAT.inbox, "schq_x_1", 1e12, "", follows=True)
        unsigned = len(json.dumps(probe, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        # Room for the text with no signature, none for the signature too.
        text = "x" * (EVENT_MAX_BYTES - unsigned - 40)
        with pytest.raises(ValueError, match="too long"):
            await wakes.loops.add(CHAT, text, HOUR, follows=True)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_crew_chat_refuses_at_the_fire_a_loop_it_did_not_arm(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A29: nothing is sent, the refusal is audited, and a wake already waiting is set
    aside so the rows behind it still go on."""
    audited: list[tuple[str, object]] = []

    async def audit(slot_key: str, _slot: Any, loop_id: str, self_armed: object) -> None:
        audited.append((loop_id, self_armed))

    monkeypatch.setattr(loops, "audit_refused", audit)
    wakes = await _started(SimpleNamespace(mode="crew"))
    try:
        job_id = await _loop(wakes)
        own = await _loop(wakes, self_armed=True)
        job = _next_occurrence(wakes, job_id)
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        loop_id = wakes.loops.row(job_id).loop_id
        assert audited == [(loop_id, False)]
        # A wake that was already waiting: set aside, and its refusal audited once, not at
        # every look.
        for _ in range(3):
            assert wakes.waits(CHAT, f"{idle.ID_PREFIX}{job_id}_1")
        assert not wakes.waits(CHAT, f"{idle.ID_PREFIX}{own}_1")
        await async_wait_until(lambda: len(audited) == 2 and not wakes._ends)
        assert audited == [(loop_id, False), (loop_id, False)]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_gone_chat_kept_only_by_stopped_loops_frees_its_inbox(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped loop sends nothing that would find its chat gone: reclaiming the inboxes of
    gone chats takes it too, so the inbox is freed."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await _wake(wakes, job_id, chat)
        await wakes.loops.stop(job_id, "manual")
        await async_wait_until(lambda: not wakes.reader.reading(CHAT))
        monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
        monkeypatch.setattr(chat_gone, "is_trashed", lambda _chat: False)
        assert await wakes.reader.reclaim() == 1
        assert wakes.loops.jobs_of(CHAT) == []
    finally:
        await wakes.stop()


# ── Cut off half way ──


@pytest.mark.asyncio
async def test_a_resume_whose_count_was_not_written_can_be_done_again(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its reason is cleared on disk before the count: the row says it is resuming, so the
    next resume finishes it."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        job_id = await _loop(wakes, max_cycles=1)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: not _job(wakes, job_id).enabled)
        real = loops._write_counts

        def full(_counts: Any, _rows: Any) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(loops, "_write_counts", full)
        # A resume that may run and is not saved says so, so its caller can tell it.
        with pytest.raises(OSError):
            await wakes.loops.resume(job_id)
        row = wakes.loops.row(job_id)
        assert row.stopped_reason == "" and row.resuming and not _job(wakes, job_id).enabled
        monkeypatch.setattr(loops, "_write_counts", real)
        assert await wakes.loops.resume(job_id)
        assert _job(wakes, job_id).enabled and wakes.loops.wakes(job_id) == 0
        assert not wakes.loops.row(job_id).resuming
        # Done: a plain disabled row with no reason does not resume again.
        assert await wakes.loops.resume(job_id) is False
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancelled_release_still_starts_the_wake_it_owes(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release's write and the owed wake run to their end, whoever cancels the caller."""
    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        await wakes.loops.hold(job_id)
        await wakes._fire(_next_occurrence(wakes, job_id))
        assert wakes.loops.row(job_id).owed and chat.taken == []
        gate, entered = threading.Event(), threading.Event()
        real_write = loops.LoopRows.write

        def slow(self: Any, text: str) -> None:
            entered.set()
            gate.wait(default_timeout())
            real_write(self, text)

        monkeypatch.setattr(loops.LoopRows, "write", slow)
        asked: list[str] = []
        real_wake = loops.Loops._wake_owed

        async def wake_owed(self: Any, job: str) -> None:
            asked.append(job)
            await real_wake(self, job)

        monkeypatch.setattr(loops.Loops, "_wake_owed", wake_owed)
        released = asyncio.ensure_future(wakes.loops.release(job_id))
        await async_wait_until(entered.is_set)
        released.cancel()
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await released
        # The row owes nothing now, so only this start keeps the wake.
        await async_wait_until(lambda: asked == [job_id])
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert not wakes.loops.row(job_id).held and not wakes.loops.row(job_id).owed
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_whose_disable_did_not_land_is_recorded_by_the_next(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first stop saved its reason and the store refused the disable: the next stop
    turns the job off and records it once, with the first reason."""
    from kiro_crew.cron_service.store import CronStoreBusy

    wakes = await _started()
    try:
        job_id = await _loop(wakes)
        assert wakes.cron is not None
        real = wakes.cron.enable_job_async

        async def busy(*_a: Any, **_k: Any) -> bool:
            raise CronStoreBusy("busy")

        monkeypatch.setattr(wakes.cron, "enable_job_async", busy)
        with pytest.raises(CronStoreBusy):
            await wakes.loops.stop(job_id, "stop_sentinel")
        assert _job(wakes, job_id).enabled and _stops(home) == []
        monkeypatch.setattr(wakes.cron, "enable_job_async", real)
        assert await wakes.loops.stop(job_id, "cycle_cap") is False
        assert not _job(wakes, job_id).enabled
        assert [stop["reason"] for stop in _stops(home)] == ["stop_sentinel"]
        assert await wakes.loops.stop(job_id, "manual") is False
        assert len(_stops(home)) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancelled_arm_keeps_its_row_and_its_job_together(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelled while its row is written, the arm still stores its job, so the loop can be
    found and cancelled."""
    wakes = await _started()
    try:
        gate, entered = threading.Event(), threading.Event()
        real_write = loops.LoopRows.write

        def slow(self: Any, text: str) -> None:
            entered.set()
            gate.wait(default_timeout())
            real_write(self, text)

        monkeypatch.setattr(loops.LoopRows, "write", slow)
        armed = asyncio.ensure_future(_loop(wakes))
        await async_wait_until(entered.is_set)
        armed.cancel()
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await armed
        await async_wait_until(lambda: len(wakes.loops.jobs_of(CHAT)) == 1)
        (job,) = wakes.loops.jobs_of(CHAT)
        store = wakes.loops.store
        assert store is not None and set(store.rows) == {job.id}
        assert await wakes.loops.cancel(job.id)
        assert store.rows == {}
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_arm_whose_turn_lost_its_right_meanwhile_has_none(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """*lends* is asked once the grant is signed, as a schedule's is."""
    wakes = await _started()
    try:
        made = await wakes.loops.add(CHAT, "check", HOUR, follows=True, lends=lambda: False)
        assert _job(wakes, str(made["id"])).header == wake_rights.NO_GRANT
    finally:
        await wakes.stop()


# ── Into the chat ──


def test_its_turn_is_the_loops_own_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """NU-A46, A24: the wake's row is a ``nudge`` row with ``meta.nudge`` and the delivery
    id; its turn carries the loop's self-wake mark and id (what lets a structural error
    become this loop's verdict) and runs untrusted when its grant failed."""
    rows: list[tuple[str, str, dict[str, Any]]] = []
    runs: list[dict[str, Any]] = []
    spawned: list[Any] = []

    def append(role: str, text: str, cls: str, meta: dict[str, Any]) -> dict[str, Any]:
        rows.append((role, text, meta))
        return {"role": role, "content": text, "meta": meta}

    def run_chat(_state: Any, _slot: Any, prompt: str, **kw: Any) -> str:
        runs.append({"prompt": prompt, **kw})
        return "turn"

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", run_chat)
    monkeypatch.setattr(
        "kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn",
        lambda _state, _slot, coro: spawned.append(coro) or "task",
    )
    slot = SimpleNamespace(append=append, task=None)
    state = SimpleNamespace(
        run_background_turn=lambda _slot, turn: ("bounded", turn), push_slots_update=lambda: None
    )
    nudge = {
        "cycle": 2,
        "loop_id": "ab12cd34",
        "shown": "[auto-nudge cycle 2]\nBanner",
        "trigger": "check",
    }
    deliver._start_loop_turn(
        state, slot, "[auto-nudge cycle 2]\ncheck", nudge, untrusted=True, delivery="schq_j_1"
    )
    ((role, text, meta),) = rows
    assert role == "nudge" and text == "[auto-nudge cycle 2]\nBanner"
    assert meta["nudge"] == {"cycle": 2, "loop_id": "ab12cd34"}
    assert meta[DELIVERY_ID_META_KEY] == "schq_j_1" and meta[CARD_ORIGIN_META_KEY] is True
    (run,) = runs
    assert run["prompt"] == "[auto-nudge cycle 2]\ncheck"
    assert run["_directive_self_wake"] is True and run["_directive_loop_id"] == "ab12cd34"
    assert run["_card_origin"] is True and run["_text_injected"] is True
    assert run["_skill_trigger_text"] == "check"
    assert run["_current_message"]["role"] == "nudge"
    assert spawned == [("bounded", "turn")] and slot.task == "task"
    runs.clear()
    deliver._start_loop_turn(state, slot, "p", nudge, untrusted=False, delivery="schq_j_2")
    assert "_card_origin" not in runs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("loops_on", [False, True])
@pytest.mark.parametrize("claim_on", [False, True])
async def test_a_loops_wake_meets_no_schedule_policy_check_with_either_switch(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
    loops_on: bool,
    claim_on: bool,
) -> None:
    """``channel_servers.loops_on_schedule`` and ``wake_policy_at_claim``, each on or off:
    a loop's wake keeps the loop's own rules (its cycles, budget and host reads), so neither
    its fire nor the Receiver's claim judges it against a schedule's policy."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import dev_switches_at_start

    cfg = KiroCrewConfig()
    cfg.channel_servers.loops_on_schedule = loops_on
    cfg.channel_servers.wake_policy_at_claim = claim_on
    dev_switches_at_start.record(cfg)
    judged: list[Any] = []

    def refused(*args: Any, **kw: Any) -> str:
        judged.append((args, kw))
        return "Error: cron scheduling blocked by governance policy"

    monkeypatch.setattr(chat_wakes, "governance_refusal", refused)
    orch = _orch()
    orch._cfg = cfg
    wakes = build(orch, ENTRY)
    await wakes.start()
    try:
        assert wakes.policy_at_claim is claim_on
        job_id = await _loop(wakes)
        await _wake(wakes, job_id, chat)
        assert judged == [] and len(chat.taken) == 1
    finally:
        await wakes.stop()

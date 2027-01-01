"""``schedule(idle_seconds=N)``: today's ``monitor_start`` timing rules, on the second cron
engine (``scheduling/idle.py``).

Each test names the behaviour row it matches (``NU-A*``, the nudge loop's rules on main). The
clock is a fake: the rules are pure, and the reader's look (``wake_batch.Batcher``) reads the
time through its module, so a test moves it instead of sleeping. The inbox store and the
signatures are real, as in ``test_wake_batch.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_batch, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.handlers.automation import _when
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes, idle, pending
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, finished

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
NOW = 1_800_000_000.0
EVERY = 60


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock(NOW)
    monkeypatch.setattr(wake_batch, "time", SimpleNamespace(time=fake))
    return fake


# ── The rules, as pure functions ──


def test_the_deadline_counts_from_the_end_of_the_last_turn_it_started() -> None:
    """NU-A1: N after the end of its last turn; the engine's due time before the first."""
    assert idle.deadline(end=1000.0, every=300, due=900.0) == 1300.0
    assert idle.deadline(end=0.0, every=300, due=900.0) == 900.0


def test_a_turn_that_ended_before_the_deadline_keeps_the_rest_of_the_countdown() -> None:
    """NU-A2: a turn end resumes the remaining time, it never restarts a full interval."""
    assert idle.release(1300.0, quiet_since=1200.0, now=1200.0, every=300) == 1300.0


def test_a_deadline_that_passed_during_a_turn_comes_ten_seconds_after_it() -> None:
    """NU-A8, NU-A7: the person's turn held it; it comes 10 s after that turn."""
    assert idle.release(1300.0, quiet_since=1500.0, now=1500.0, every=300) == 1510.0
    # No turn seen: the deadline as it is.
    assert idle.release(1300.0, quiet_since=None, now=1500.0, every=300) == 1300.0


def test_a_clock_jump_cannot_park_the_wake_past_one_interval() -> None:
    """NU-A17: the wait is capped at N from now."""
    assert idle.release(10_000.0, quiet_since=None, now=1000.0, every=300) == 1300.0


def test_a_refused_send_backs_off_from_15_s_to_300_s_never_past_n() -> None:
    """NU-A9: 15 s doubling to 300 s, capped by the interval."""
    assert [idle.backoff(n, 3600) for n in range(7)] == [15, 30, 60, 120, 240, 300, 300]
    assert [idle.backoff(n, 40) for n in range(3)] == [15, 30, 40]
    assert idle.backoff(10_000, 3600) == 300  # no overflow on a long streak


def test_a_loop_nobody_stops_ends_at_todays_defaults() -> None:
    """NU-A33 and the runtime budget: 24 delivered wakes or 4 h, today's defaults."""
    assert (idle.MAX_WAKES, idle.MAX_RUNTIME_SECS) == (24, 14400)
    assert not idle.spent(23, created=NOW, now=NOW + 14399)
    assert idle.spent(24, created=NOW, now=NOW + 1)
    # The time limit counts once it woke the chat: a quiet time over 4 h still wakes once.
    assert not idle.spent(0, created=NOW, now=NOW + 86400)
    assert idle.spent(1, created=NOW, now=NOW + 14400)


@pytest.mark.parametrize(
    ("given", "error"),
    [(15, False), (86400, False), (14, True), (86401, True), (60.0, True), (True, True)],
)
def test_the_quiet_time_is_15_s_to_a_day(given: object, error: bool) -> None:
    """NU-A31: today's ``idle_secs`` clamp, as the tool schema says too."""
    got = _when({"idle_seconds": given}, NOW)
    assert isinstance(got, str) is error
    if not error:
        assert got == {"every_secs": given}


def test_the_tool_schema_bounds_idle_seconds_alike() -> None:
    from kiro_crew.mcp_tools.catalog.automation import schemas

    prop = schemas()[0]["inputSchema"]["properties"]["idle_seconds"]
    assert (prop["minimum"], prop["maximum"]) == (idle.SOONEST_SECS, idle.LATEST_SECS)


def test_only_one_time_rule_is_taken() -> None:
    assert isinstance(_when({"idle_seconds": 60, "in_seconds": 60}, NOW), str)


def test_list_names_it_by_its_quiet_time() -> None:
    every: Any = SimpleNamespace(schedule=SimpleNamespace(kind="every"))
    cron: Any = SimpleNamespace(schedule=SimpleNamespace(kind="cron"))
    assert chat_wakes._when_of(every, "every 5m") == "after 5m quiet"
    assert chat_wakes._when_of(cron, "every day at 9:00") == "every day at 9:00"


def test_an_event_id_names_its_job() -> None:
    assert idle.job_of("schq_abc_1800000060") == "abc"
    assert idle.job_of("schq_a_b_12") == "a_b"
    assert idle.job_of("sch_abc_1800000060") is None  # a one-time or cron schedule's
    assert idle.job_of("evt_rs1_1") is None
    assert idle.job_of("schq_abc_x") is None


# ── What is kept on disk ──


def test_nothing_is_written_while_no_quiet_time_schedule_woke_its_chat(tmp_path: Path) -> None:
    rows = idle.IdleRows(tmp_path / idle.FILE_NAME)
    rows.load()
    rows.save()
    assert not (tmp_path / idle.FILE_NAME).exists()


def test_the_end_and_the_count_survive_a_restart(tmp_path: Path) -> None:
    """NU-A2: the deadline is kept, so a restart resumes it."""
    rows = idle.IdleRows(tmp_path / idle.FILE_NAME)
    assert rows.ended("j1", 1234.5) == 1
    assert rows.ended("j1", 2000.0) == 2
    rows.save()
    again = idle.IdleRows(tmp_path / idle.FILE_NAME)
    again.load()
    assert (again.end("j1"), again.wakes("j1")) == (2000.0, 2)
    assert again.forget("j1") and again.end("j1") == 0.0


def test_an_unreadable_file_is_no_row(tmp_path: Path) -> None:
    (tmp_path / idle.FILE_NAME).write_text("{not json", encoding="utf-8")
    rows = idle.IdleRows(tmp_path / idle.FILE_NAME)
    rows.load()
    assert rows.rows == {}


# ── The reader's look ──


def _wake(event_id: str, due: float = NOW, text: str = "check") -> dict[str, Any]:
    return wake_rights.wake_event(CHAT.inbox, event_id, due, text, follows=True)


def _store(home: Path) -> tuple[Any, str]:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    return store, store.ensure(key=CHAT.inbox)["address"]


def _left(store: Any, address: str) -> tuple[int, int]:
    box = store.backlog(address=address)["inboxes"][0]
    return box["waiting"], box["parked"]


def _slot() -> SimpleNamespace:
    return SimpleNamespace(
        running=False,
        turn_running=False,
        task=None,
        _queue=[],
        messages=[],
        is_closing=False,
        _turn_generation=0,
    )


def _put(wakes: ChatWakes, job: str, row: pending.Row) -> None:
    """Write *job*'s pending row, as the fire does. Blocking."""
    assert wakes.pending is not None
    wakes.pending.update(lambda rows: rows.__setitem__(job, row))


def _wakes(home: Path, slot: Any, jobs: dict[str, int]) -> tuple[ChatWakes, idle.IdleRows]:
    """A ChatWakes whose quiet-time jobs are *jobs* (id: N), with no engine started, and its
    rows. Each job's pending event is ``schq_<job>_1800000000``."""
    state = SimpleNamespace(get_slot=lambda _key: slot, notify=lambda *a, **k: None)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    chat_wakes.store_dir().mkdir(parents=True, exist_ok=True)
    rows = wakes.idle = idle.IdleRows(home / idle.FILE_NAME)
    wakes.pending = pending.PendingRows(chat_wakes.store_dir() / pending.FILE_NAME)
    for job in jobs:
        _put(wakes, job, pending.Row(pending=f"schq_{job}_1800000000", delivery="d-1"))
    stored = {job: SimpleNamespace(id=job, target_session_key=CHAT.inbox) for job in jobs}

    async def remove(*_a: Any, **_k: Any) -> bool:
        return False  # No engine: nothing to remove.

    engine = SimpleNamespace(get_job=stored.get, _load_failed=False, remove_job_async=remove)
    setattr(wakes, "cron", engine)
    setattr(wakes, "idle_every", lambda job: jobs.get(job) if job else None)

    def quiet_state(chat: Any, event_id: object) -> str | None:
        job = idle.job_of(event_id)
        if job is None:
            return None
        return "live" if chat == CHAT and job in jobs else "gone"

    setattr(wakes, "quiet_state", quiet_state)
    # Made at NOW, on the reader's clock: with no engine the real lookup has no job, and a
    # loop made at 0 would be past its time limit at once.
    setattr(wakes, "_created", lambda _job: NOW)
    return wakes, rows


async def _owe(wakes: ChatWakes, row_id: str, *, turn: bool, signed: bool = True) -> None:
    """The Receiver owes the end of a schedule's row *row_id* of the chat."""
    event = {"id": row_id, "type": wake_rights.WAKE_TYPE, "data": {}}
    await wakes.reader._settle(CHAT, row_id, event, signed=signed, turn=turn)


def _reported(wakes: ChatWakes, job: str, event_id: str) -> bool:
    """Whether the end of *event_id* is in and its report, with what follows it, is over."""
    return _ended(wakes, job) == event_id and not wakes.reader._owed._tasks


def _ended(wakes: ChatWakes, job: str) -> str:
    assert wakes.pending is not None
    return wakes.pending.row(job).ended


async def _look(batcher: Any, store: Any, address: str, handed: Any) -> bool | None:
    """One look, its rest skipped: the rest waits in real time, and this clock is a fake."""
    batcher._pause_until = 0.0
    return await batcher.dispatch(store, address, handed)


class Handed:
    def __init__(self) -> None:
        self.ids: list[str] = []

    async def __call__(self, message: Any) -> NotNow | None:
        self.ids.append(str(message.event["id"]))
        return None


@pytest.mark.asyncio
async def test_the_wake_waits_for_its_deadline_and_other_events_do_not(
    key: None, home: Path, clock: Clock
) -> None:
    """NU-A1: nothing of it starts before its deadline; the inbox's other rows still do."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    store.send(address=address, event=_wake("sch_j2_1800000000"))  # an ordinary schedule's
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW - 30, "wakes": 1}  # its deadline: NOW + 30
    batcher = wake_batch.Batcher(wakes, CHAT)
    handed = Handed()
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == ["sch_j2_1800000000"]
    assert await batcher.dispatch(store, address, handed) is True  # held: looked at again
    assert handed.ids == ["sch_j2_1800000000"] and _left(store, address) == (1, 0)
    assert batcher._pause_until == NOW + 30
    clock.now = NOW + 30
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == ["sch_j2_1800000000", "schq_j1_1800000000"]
    assert _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_a_persons_turn_holds_it_and_it_comes_ten_seconds_after(
    key: None, home: Path, clock: Clock
) -> None:
    """NU-A7, NU-A8: due during the person's turn; a second message in the 10 s holds it again."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    batcher = wake_batch.Batcher(wakes, CHAT)
    handed = Handed()
    slot.running = slot.turn_running = True
    slot._turn_generation = 1
    clock.now = NOW + 5
    assert await batcher.dispatch(store, address, handed) is False  # the person's turn runs
    slot.running = slot.turn_running = False
    clock.now = NOW + 100  # the turn ends, 100 s past the deadline
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == [] and batcher._pause_until == NOW + 110
    clock.now = NOW + 105  # the person writes again
    slot.running = slot.turn_running = True
    assert await _look(batcher, store, address, handed) is False
    slot.running = slot.turn_running = False
    clock.now = NOW + 200
    assert await batcher.dispatch(store, address, handed) is True
    clock.now = NOW + 209
    assert await _look(batcher, store, address, handed) is True
    assert handed.ids == []
    clock.now = NOW + 210
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == ["schq_j1_1800000000"]


@pytest.mark.asyncio
async def test_a_persons_turn_before_the_deadline_leaves_the_countdown_as_it_was(
    key: None, home: Path, clock: Clock
) -> None:
    """NU-A2: the turn ended with 5 s left; the wake comes then, not 10 s after nor N after."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW - 50, "wakes": 1}  # its deadline: NOW + 10
    batcher = wake_batch.Batcher(wakes, CHAT)
    handed = Handed()
    slot.running = slot.turn_running = True
    assert await batcher.dispatch(store, address, handed) is False
    slot.running = slot.turn_running = False
    clock.now = NOW + 5
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == [] and batcher._pause_until == NOW + 10
    clock.now = NOW + 10
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == ["schq_j1_1800000000"]


@pytest.mark.asyncio
async def test_a_turn_that_started_and_ended_between_looks_holds_it_too(
    key: None, home: Path, clock: Clock
) -> None:
    """NU-A7: a turn the reader never saw running still counts, by the slot's turn count."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW - 50, "wakes": 1}  # its deadline: NOW + 10
    batcher = wake_batch.Batcher(wakes, CHAT)
    handed = Handed()
    assert await batcher.dispatch(store, address, handed) is True
    slot._turn_generation = 1  # a whole turn ran while the reader waited
    clock.now = NOW + 12
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == [] and batcher._pause_until == NOW + 22


@pytest.mark.asyncio
async def test_of_one_jobs_events_only_the_newest_runs(key: None, home: Path, clock: Clock) -> None:
    """After a restart the engine may send a second event before the first ran: one wake."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1799999880", due=NOW - 120))
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    settled: list[tuple[str, bool]] = []

    in_store: list[int] = []

    async def settle(row: Any, turn: bool) -> None:
        settled.append((row.id, turn))
        in_store.append(sum(_left(store, address)))  # owed before its ack

    batcher = wake_batch.Batcher(wakes, CHAT, settled=settle)
    handed = Handed()
    for _ in range(3):
        await batcher.dispatch(store, address, handed)
    assert handed.ids == ["schq_j1_1800000000"]
    assert _left(store, address) == (0, 0)
    # The older one left with no turn: its end is owed too, and Scheduling finds it stale.
    assert ("schq_j1_1799999880", False) in settled
    assert in_store[settled.index(("schq_j1_1799999880", False))] == 2


@pytest.mark.asyncio
async def test_other_schedules_see_no_change(key: None, home: Path, clock: Clock) -> None:
    """``at``, ``in_seconds`` and ``cron`` events are never held, also after a busy turn."""
    store, address = _store(home)
    store.send(address=address, event=_wake("sch_j2_1800009999", due=NOW + 9999))
    slot = _slot()
    wakes, rows = _wakes(home, slot, {})
    batcher = wake_batch.Batcher(wakes, CHAT)
    handed = Handed()
    slot.running = slot.turn_running = True
    assert await batcher.dispatch(store, address, handed) is False
    slot.running = slot.turn_running = False
    assert await batcher.dispatch(store, address, handed) is True
    assert handed.ids == ["sch_j2_1800009999"] and batcher._pause_until == 0.0


# ── The end of its turn, and its limits ──


@pytest.mark.asyncio
async def test_its_own_turn_ends_before_the_next_quiet_time_starts(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A1, NU-A33: the end is the end of the wake's own turn, and only a wake that ran
    counts. So a chat cannot loop on itself faster than once per N."""
    done = asyncio.Event()
    turn = asyncio.create_task(done.wait())
    slot = _slot()
    slot.turn_running, slot.task = True, turn
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    monkeypatch.setattr(wakes, "_created", lambda _job: chat_wakes.time.time())
    await _owe(wakes, "schq_j1_1800000000", turn=True)
    await asyncio.sleep(0)
    assert rows.wakes("j1") == 0  # its turn still runs
    ended_after = chat_wakes.time.time()
    done.set()
    await async_wait_until(lambda: _reported(wakes, "j1", "schq_j1_1800000000"))
    assert rows.wakes("j1") == 1
    assert rows.end("j1") >= ended_after
    again = idle.IdleRows(home / idle.FILE_NAME)
    again.load()
    assert again.wakes("j1") == 1


@pytest.mark.asyncio
async def test_the_24th_wake_ends_the_loop(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW, "wakes": idle.MAX_WAKES - 1}
    monkeypatch.setattr(wakes, "_created", lambda _job: chat_wakes.time.time())
    retired: list[str] = []
    monkeypatch.setattr(wakes, "_retire", lambda _chat, job: retired.append(job))
    await _owe(wakes, "schq_j1_1800000000", turn=True)
    await async_wait_until(lambda: _reported(wakes, "j1", "schq_j1_1800000000"))
    assert retired == ["j1"]


@pytest.mark.asyncio
async def test_a_refused_send_is_tried_again_with_backoff(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NU-A9: the inbox refused it twice; the third try is taken, within the run's time."""
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    tries: list[int] = []
    sent: list[dict[str, Any]] = []

    async def send(_chat: Any, event: dict[str, Any]) -> None:
        sent.append(event)
        if len(sent) <= 2:
            raise Fault("unavailable")

    monkeypatch.setattr(wakes, "send", send)

    def backoff(n: int, _every: float) -> float:
        tries.append(n)
        return 0.0

    monkeypatch.setattr(idle, "backoff", backoff)
    far = chat_wakes.time.monotonic() + 60
    await wakes._send_retried(CHAT, {"id": "e"}, "j1", EVERY, far)
    assert tries == [0, 1] and len(sent) == 3


@pytest.mark.asyncio
async def test_a_refused_send_of_another_schedule_is_not_tried_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``at``, ``in_seconds`` and ``cron``: one refusal ends the fire, as before."""
    wakes, rows = _wakes(home, _slot(), {})
    calls: list[int] = []

    async def send(_chat: Any, _event: dict[str, Any]) -> None:
        calls.append(1)
        raise Fault("unavailable")

    monkeypatch.setattr(wakes, "send", send)
    with pytest.raises(Fault):
        await wakes._send_retried(CHAT, {"id": "e"}, "j2", None, chat_wakes.time.monotonic() + 60)
    assert calls == [1]


@pytest.mark.asyncio
async def test_tries_stop_when_the_runs_time_is_up(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})

    async def send(_chat: Any, _event: dict[str, Any]) -> None:
        raise Fault("unavailable")

    monkeypatch.setattr(wakes, "send", send)
    with pytest.raises(Fault):
        await wakes._send_retried(CHAT, {"id": "e"}, "j1", EVERY, chat_wakes.time.monotonic() + 1)


@pytest.mark.asyncio
async def test_a_quiet_time_under_a_minute_is_kept_as_asked(key: None, home: Path) -> None:
    """NU-A31: 15 s is today's floor; ``cron_add``'s 60 s floor is not applied to it, also as
    a restart reads it back."""
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    orch = SimpleNamespace(dashboard_state=state)
    wakes = build(orch, ENTRY)
    await wakes.start()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 20}, follows=True)
        assert wakes.idle_every(made["id"]) == 20
        listed = await wakes.list(CHAT)
        assert listed[0]["when"] == "after 20s quiet"
        again = build(orch, ENTRY)
        await again.start()
        try:
            assert again.idle_every(made["id"]) == 20
        finally:
            await again.stop()
    finally:
        await wakes.stop()


# ── What cancel, shutdown and outside events must not do ──


def _running(slot: Any) -> asyncio.Event:
    done = asyncio.Event()
    slot.turn_running, slot.task = True, asyncio.create_task(done.wait())
    return done


@pytest.mark.asyncio
async def test_a_cancel_during_its_own_wake_leaves_no_row(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The usual way a loop ends: its wake's turn cancels it. The row stays gone."""
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW, "wakes": 3}
    rows.save()
    monkeypatch.setattr(wakes, "_created", lambda _job: chat_wakes.time.time())
    done = _running(slot)
    await _owe(wakes, "schq_j1_1800000000", turn=True)
    await asyncio.sleep(0)
    setattr(wakes, "quiet_state", lambda _chat, _event_id: "gone")  # cancel removed the job
    rows.forget("j1")
    rows.save()
    done.set()
    await async_wait_until(lambda: _reported(wakes, "j1", "schq_j1_1800000000"))
    again = idle.IdleRows(home / idle.FILE_NAME)
    again.load()
    assert rows.rows == {} and again.rows == {}


@pytest.mark.asyncio
async def test_an_unsigned_event_naming_a_job_counts_for_nothing(home: Path) -> None:
    """An outside sender picks its own id; only a signed wake moves the loop."""
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    # Settled by the delivery id its send was answered with, not by an id a sender chose.
    await _owe(wakes, "d-1", turn=False, signed=False)
    await async_wait_until(lambda: _reported(wakes, "j1", "schq_j1_1800000000"))
    assert rows.wakes("j1") == 0 and rows.end("j1") == 0.0


@pytest.mark.asyncio
async def test_a_stop_while_its_turn_runs_counts_no_wake(home: Path) -> None:
    slot = _slot()
    wakes, rows = _wakes(home, slot, {"j1": EVERY})
    _running(slot)
    await _owe(wakes, "schq_j1_1800000000", turn=True)
    await asyncio.sleep(0)
    await asyncio.gather(*wakes.reader._owed.cancel(), return_exceptions=True)
    slot.task.cancel()
    # The next start reports it as cut: its pending wake ends, and counts none.
    again = build(SimpleNamespace(dashboard_state=None), ENTRY)
    again.pending, again.cron, again.idle = wakes.pending, wakes.cron, rows
    setattr(again, "quiet_state", wakes.quiet_state)
    await again.reader.recover()
    assert _ended(again, "j1") == "schq_j1_1800000000"
    assert wakes.pending.row("j1").outcome == {"cut": True}
    assert rows.wakes("j1") == 0 and not (home / idle.FILE_NAME).exists()


@pytest.mark.asyncio
async def test_a_cancel_during_the_backoff_sends_nothing_more(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    sent: list[int] = []

    async def send(_chat: Any, _event: dict[str, Any]) -> None:
        sent.append(1)
        raise Fault("full")

    def backoff(_n: int, _every: float) -> float:
        setattr(wakes, "idle_every", lambda _job: None)  # cancelled while it waits
        return 0.0

    monkeypatch.setattr(wakes, "send", send)
    monkeypatch.setattr(idle, "backoff", backoff)
    with pytest.raises(Fault):
        await wakes._send_retried(CHAT, {"id": "e"}, "j1", EVERY, chat_wakes.time.monotonic() + 60)
    assert sent == [1]


@pytest.mark.asyncio
async def test_a_wake_of_a_loop_past_its_limit_is_dropped_when_the_chat_opens(
    key: None, home: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It waited in a closed chat while the loop reached 24 wakes: no turn, and it ends."""
    store, address = _store(home)
    store.send(address=address, event=_wake("schq_j1_1800000000"))
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    rows.rows["j1"] = {"end": NOW - 120, "wakes": idle.MAX_WAKES}
    monkeypatch.setattr(wakes, "_created", lambda _job: NOW - 3600)
    retired: list[str] = []
    monkeypatch.setattr(wakes, "_retire", lambda _chat, job: retired.append(job))
    handed = Handed()
    await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
    assert handed.ids == [] and retired == ["j1"] and _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_retiring_forgets_the_row_even_when_the_job_is_gone(home: Path) -> None:
    wakes, rows = _wakes(home, _slot(), {})
    rows.rows["j1"] = {"end": NOW, "wakes": 24}
    rows.save()
    wakes._retire(CHAT, "j1")  # no engine: nothing to remove
    await async_wait_until(lambda: not wakes._ends)
    again = idle.IdleRows(home / idle.FILE_NAME)
    again.load()
    assert rows.rows == {} and again.rows == {}


def test_a_stored_end_that_is_no_epoch_in_seconds_is_no_row(tmp_path: Path) -> None:
    (tmp_path / idle.FILE_NAME).write_text(
        '{"ms": {"end": 1800000000000, "wakes": 1}, "ok": {"end": 1800000000, "wakes": 2}}',
        encoding="utf-8",
    )
    rows = idle.IdleRows(tmp_path / idle.FILE_NAME)
    rows.load()
    assert list(rows.rows) == ["ok"]


# ── A send's three outcomes, and outside ids ──


async def _engine(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ChatWakes, Any, Any]:
    """A started ChatWakes with one 20 s quiet-time job that woke its chat once. The
    session and policy reads are stubbed; the engine, store and signatures are real."""
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()

    async def session_key(*_a: Any) -> str:
        return "dashboard:tab-1"

    monkeypatch.setattr(chat_wakes, "session_key_of", session_key)
    monkeypatch.setattr(chat_wakes, "governance_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr("kiro_crew.cron_service.execution.effective_wake_budget", lambda _job: 36)
    monkeypatch.setattr(idle, "backoff", lambda _n, _every: 1.0)
    made = await wakes.schedule(CHAT, "check", {"every_secs": 20}, follows=True)
    assert wakes.cron is not None and wakes.idle is not None
    job = wakes.cron.get_job(made["id"])
    assert job is not None
    wakes.idle.ended(job.id, chat_wakes.time.time() - 30)
    return wakes, job, wakes.cron


def _expire(job: Any) -> None:
    job.created_ts = chat_wakes.time.time() - idle.MAX_RUNTIME_SECS - 1


def _stored(home: Path, event_id: str) -> tuple[Any, str]:
    """A signed wake of *event_id* in the chat's inbox, as a send that the store took."""
    store, address = _store(home)
    event = wake_rights.wake_event(CHAT.inbox, event_id, NOW, "check", follows=True)
    store.send(address=address, event=event)
    return store, address


@pytest.mark.asyncio
async def test_a_failed_lookup_through_the_limit_frees_the_slot(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ensure`` fails until the limit; at the limit the loop ends at once, so the slot is
    free when the inbox comes back, and nothing more is sent."""
    wakes, job, cron = await _engine(home, monkeypatch)
    try:
        sends: list[str] = []

        async def down(_chat: Any, event: dict[str, Any]) -> None:
            sends.append(event["id"])
            raise Fault("unavailable")

        monkeypatch.setattr(wakes, "send", down)
        await wakes._fire(job)
        assert wakes.pending.row(job.id).pending  # maybe sent: it may still come
        _expire(job)
        tried = len(sends)
        await wakes._fire(job)
        await async_wait_until(lambda: cron.get_job(job.id) is None and not wakes._ends)
        assert len(sends) == tried and await wakes.list(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stored_wake_whose_answer_was_lost_does_not_come_after_the_loop_ends(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes, job, cron = await _engine(home, monkeypatch)
    try:
        kept: list[tuple[Any, str]] = []

        async def lost(_chat: Any, event: dict[str, Any]) -> None:
            if not kept:
                kept.append(_stored(home, event["id"]))  # the store took it
            raise Fault("unavailable")  # but its answer was lost

        monkeypatch.setattr(wakes, "send", lost)
        await wakes._fire(job)
        _expire(job)
        await wakes._fire(job)
        await async_wait_until(lambda: cron.get_job(job.id) is None and not wakes._ends)
        ((store, address),) = kept
        handed = Handed()
        await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
        assert handed.ids == [] and _left(store, address) == (0, 0)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancel_while_the_fire_checks_policy_starts_no_turn(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fire read its job before the wait: its event is a quiet-time one, so the reader
    drops it once the cancel removed the job."""
    wakes, job, cron = await _engine(home, monkeypatch)
    try:
        loop = asyncio.get_running_loop()

        def cancel_meanwhile(*_a: Any, **_k: Any) -> None:
            asyncio.run_coroutine_threadsafe(wakes.cancel(CHAT, job.id), loop).result()

        monkeypatch.setattr(chat_wakes, "governance_refusal", cancel_meanwhile)
        sent: list[tuple[str, Any, str]] = []

        async def store_it(_chat: Any, event: dict[str, Any]) -> None:
            sent.append((event["id"], *_stored(home, event["id"])))

        monkeypatch.setattr(wakes, "send", store_it)
        fire = asyncio.create_task(wakes._fire(job))
        await async_wait_until(lambda: bool(sent))
        ((event_id, store, address),) = sent
        assert event_id.startswith(idle.ID_PREFIX) and cron.get_job(job.id) is None
        handed = Handed()
        await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
        await fire
        assert handed.ids == [] and _left(store, address) == (0, 0)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancel_drops_a_waiting_quiet_time_wake_and_keeps_a_one_time_one(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes, job, cron = await _engine(home, monkeypatch)
    try:
        store, address = _stored(home, f"{idle.ID_PREFIX}{job.id}_1800000000")
        assert await wakes.cancel(CHAT, job.id)
        handed = Handed()
        await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
        assert handed.ids == [] and _left(store, address) == (0, 0)

        at = chat_wakes.time.time() + 600
        once = await wakes.schedule(CHAT, "once", {"at_ts": at}, follows=True)
        one_time = f"sch_{once['id']}_{int(at)}"
        _stored(home, one_time)
        assert await wakes.cancel(CHAT, once["id"])
        await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
        assert handed.ids == [one_time]  # its last event still comes once
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_is_held_while_the_job_store_cannot_be_read(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes, job, cron = await _engine(home, monkeypatch)
    try:
        event_id = f"{idle.ID_PREFIX}{job.id}_1800000000"
        store, address = _stored(home, event_id)
        monkeypatch.setattr(cron, "_load_failed", True)
        assert wakes.quiet_state(CHAT, event_id) == "unknown"
        handed = Handed()
        await wake_batch.Batcher(wakes, CHAT).dispatch(store, address, handed)
        assert handed.ids == [] and sum(_left(store, address)) == 1  # held, not dropped
        monkeypatch.setattr(cron, "_load_failed", False)
        assert wakes.quiet_state(CHAT, event_id) == "live"
    finally:
        await wakes.stop()


def test_the_last_check_before_the_turn_refuses_a_wake_of_an_ended_loop(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel between the look and the turn counts too; an unsigned row is not asked."""
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.effective_session_key", lambda _t: "k")
    wakes, rows = _wakes(home, _slot(), {"j1": EVERY})
    signed = wake_batch.Row("d1", "crew", _wake("schq_j1_1800000000"), True, True)
    unsigned = wake_batch.Row("d2", "x", {"id": "schq_j9_1", "type": "other"}, None)
    assert wake_batch.admits([signed], wakes, CHAT)(object())
    setattr(wakes, "quiet_state", lambda _chat, _event_id: "gone")
    assert not wake_batch.admits([signed], wakes, CHAT)(object())
    assert wake_batch.admits([unsigned], wakes, CHAT)(object())


@pytest.mark.asyncio
async def test_an_outside_event_with_a_wakes_id_does_not_stop_that_wake(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unsigned row is settled by the delivery id the store gave it, never by its event
    id, which an outside sender chose; and a row of another type is owed nothing."""
    wakes, _rows = _wakes(home, _slot(), {"j1": EVERY})
    reported: list[str] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        reported.append(row_id)

    monkeypatch.setattr(wakes.reader._owed, "_report", report)

    async def taken(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(inbox_worker, "_receive", taken)
    upcoming = "schq_j1_1800000060"  # an id an outside sender chose
    outside = Message(
        "d-store-1", "someone", {"id": upcoming, "type": wake_rights.WAKE_TYPE, "data": {}}
    )
    other = Message("d-store-2", "someone", {"id": upcoming, "type": "other", "data": {}})
    assert await wakes.reader._receive(CHAT, outside, audited={}) is None
    assert await wakes.reader._receive(CHAT, other, audited={}) is None
    await async_wait_until(lambda: reported == ["d-store-1"])


@pytest.mark.asyncio
async def test_an_unsigned_row_ends_only_the_send_its_delivery_id_answered(home: Path) -> None:
    """A fire's wait ends only by the delivery id the store gave its own send: another
    row with the same event id ends nothing."""
    wakes, _rows = _wakes(home, _slot(), {"j1": EVERY})
    with pytest.raises(Fault) as stale:
        await wakes.ended("schq_j1_1700000000", {})  # an older event of the job
    assert stale.value.code == "stale"
    with pytest.raises(Fault) as unknown:
        await wakes.ended("d-other", {})
    assert unknown.value.code == "not_found"
    assert _ended(wakes, "j1") == ""
    await wakes.ended("d-1", {})
    assert _ended(wakes, "j1") == "schq_j1_1800000000"
    await wakes.ended("d-1", {"error": "again"})  # a second report: the same outcome
    assert wakes.pending.row("j1").outcome == {}


@pytest.mark.asyncio
async def test_a_signed_row_taken_before_its_fire_after_a_restart_sends_nothing(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No send of this process is known (a restart): a signed row settles by its own id,
    so the job's fire of that occurrence returns at once."""
    wakes, _quiet, cron = await _engine(home, monkeypatch)
    try:

        async def taken(*_a: Any, **_k: Any) -> None:
            return None

        monkeypatch.setattr(inbox_worker, "_receive", taken)
        at = chat_wakes.time.time() + 600
        once = cron.get_job((await wakes.schedule(CHAT, "once", {"at_ts": at}, follows=True))["id"])
        assert once is not None and not wakes.pending.row(once.id).pending
        event_id = f"sch_{once.id}_{int(at)}"
        event = wake_rights.wake_event(CHAT.inbox, event_id, at, "once", follows=True)
        await wakes.reader._receive(
            CHAT, Message("d-old", "crew", event), audited={}, address="a-1"
        )
        # Sent by a build that kept no row: its end is taken.
        await async_wait_until(lambda: _ended(wakes, once.id) == event_id)
        sends: list[str] = []

        async def record(_chat: Any, sent: dict[str, Any]) -> None:
            sends.append(sent["id"])

        monkeypatch.setattr(wakes, "send", record)
        await finished(wakes._fire(once), "the fire of a settled occurrence")
        assert sends == [] and _ended(wakes, once.id) == event_id
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_unsigned_row_taken_before_its_send_is_known_ends_the_fires_wait(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader took the row before the fire kept the store's answer (a race, or a lost
    answer sent again): its end stays owed, and the next report after that applies it."""
    wakes, _rows = _wakes(home, _slot(), {"j1": EVERY})
    _put(wakes, "j1", pending.Row(pending="sch_j1_60"))  # no delivery id kept yet

    async def taken(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(inbox_worker, "_receive", taken)
    event = {"id": "sch_j1_60", "type": wake_rights.WAKE_TYPE, "data": {}}
    await wakes.reader._receive(CHAT, Message("d-race", "crew", event), audited={})
    owed = wakes.reader._owed
    await async_wait_until(lambda: not owed._tasks)
    assert "d-race" in (owed._rows or {}) and _ended(wakes, "j1") == ""
    _put(wakes, "j1", pending.Row(pending="sch_j1_60", sent=NOW, delivery="d-race"))
    await owed.retry()
    assert _ended(wakes, "j1") == "sch_j1_60" and owed._rows == {}

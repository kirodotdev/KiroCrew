"""``channel_servers.missed_minute_at_start``: a chat's cron schedule whose minute passed less
than 10 minutes before a gateway start is owed once, late (``scheduling/missed_minutes.py``).

The engine, the inbox store and the Receiver are real; the chat is a recorder of the event ids
it took. The engine's own timer is stopped: each test drives the tick's question
(``cron._is_due``) and the fire (``ChatWakes._fire``) itself, as a start would.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from test_schedule_wakes_governance import _OPEN, CHAT, ENTRY

from kiro_crew.channel_host import inbox_worker, wake_receiver
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cron import CronService
from kiro_crew.cron_service.model import CronJob, CronSchedule
from kiro_crew.dashboard import dev_switches_at_start
from kiro_crew.scheduling import chat_wakes, default_store, missed_minutes
from kiro_crew.testing.wait import async_wait_until

_SWITCH = "missed_minute_at_start"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.delenv(default_store.OFF_ENV, raising=False)
    _install(_OPEN)
    return tmp_path


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The event ids the chat took, one per turn."""
    seen: list[str] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        seen.append(str(message.event.get("id")))
        return None

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    return seen


@pytest.fixture(autouse=True)
def _no_timer(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests drive the tick themselves: the engine's own timer fires nothing."""
    _floor_monkeypatch.setattr(CronService, "_arm_timer", lambda _self: None)


def _orch() -> Any:
    return SimpleNamespace(
        dashboard_state=SimpleNamespace(
            get_slot=lambda _key: None, notify=lambda *a, **k: None, conversation_log=None
        )
    )


async def _started(on: bool = True) -> Any:
    """A gateway start with the switch *on* or off, as its boot records it."""
    cfg = KiroCrewConfig()
    setattr(cfg.channel_servers, _SWITCH, on)
    dev_switches_at_start.record(cfg)
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    return orch._wakes


def _expr(minute: int) -> str:
    """A cron expression that names only the UTC minute *minute* (an epoch)."""
    at = time.gmtime(minute)
    return f"{at.tm_min} {at.tm_hour} * * *"


async def _missed_once(home: Path, *, ago: int = 120) -> tuple[str, int]:
    """A daily schedule whose one minute began *ago* seconds back, made an hour before it,
    with the gateway stopped since: its job id and that minute."""
    minute = (int(time.time()) - ago) // 60 * 60
    wakes = await _started(on=False)
    try:
        made = await wakes.schedule(
            CHAT, "check", {"cron_expr": _expr(minute), "timezone": "UTC"}, follows=True
        )
        job = wakes.cron.get_job(made["id"])
        job.created_ts = minute - 3600
        with wakes.cron._file_lock():
            wakes.cron._save()
    finally:
        await wakes.stop()
    return made["id"], minute


async def _tick_and_fire(wakes: Any, job_id: str) -> bool:
    """The tick's question for *job_id*, and its fire when the answer is yes."""
    job = wakes.cron.get_job(job_id)
    if not wakes.cron._is_due(job, time.time(), None):
        return False
    await wakes._fire(job)
    return True


def _owes(wakes: Any, job_id: str) -> bool:
    job = wakes.cron.get_job(job_id)
    return wakes.owed.owes(job, chat_wakes.time_rule(job), time.time())


def _job(**kw: Any) -> CronJob:
    base = dict(
        id="j",
        name="check",
        message="check",
        schedule=CronSchedule(kind="cron", cron_expr="* * * * *"),
        created_ts=0.0,
    )
    base.update(kw)
    job = CronJob(**base)
    job.timezone = kw.get("timezone", "UTC")
    return job


_START = 1_800_000_000 // 60 * 60 + 20  # 20 s into a minute


# ── The minute, from the start ──


def test_the_latest_minute_within_ten_minutes_before_the_start_is_owed() -> None:
    job = _job(schedule=CronSchedule(kind="cron", cron_expr="*/2 * * * *"))
    got = missed_minutes.missed_minute(job, _START, _START)
    on_minute = _START // 60 * 60
    assert got is not None and got % 120 == 0 and on_minute - 120 < got <= on_minute


@pytest.mark.parametrize(
    "before, owed",
    [(0, True), (60, True), (540, True), (600, False), (900, False)],
)
def test_only_a_minute_that_began_under_ten_minutes_before_the_start_counts(
    before: int, owed: bool
) -> None:
    """The start's own minute counts; a minute that began 10 minutes or more before does not."""
    minute = _START // 60 * 60 - before
    job = _job(schedule=CronSchedule(kind="cron", cron_expr=_expr(minute)))
    assert (missed_minutes.missed_minute(job, _START, _START) == minute) is owed


def test_the_window_is_measured_from_the_gateways_start_not_from_the_count() -> None:
    """A slow start: the count runs 30 s after the boot, and a minute that began 590 s before
    the boot is still owed, as is one that came between the boot and the count."""
    early = _START // 60 * 60 - 540
    during = _START // 60 * 60 + 60
    for minute in (early, during):
        job = _job(schedule=CronSchedule(kind="cron", cron_expr=_expr(minute)))
        assert missed_minutes.missed_minute(job, _START, _START + 60) == minute


def test_a_minute_before_the_job_was_made_ran_or_was_turned_back_on_is_not_owed() -> None:
    minute = _START // 60 * 60 - 120
    rule = CronSchedule(kind="cron", cron_expr=_expr(minute))
    assert (
        missed_minutes.missed_minute(_job(schedule=rule, created_ts=minute + 30), _START, _START)
        is None
    )
    assert (
        missed_minutes.missed_minute(_job(schedule=rule, last_run_ts=minute + 10), _START, _START)
        is None
    )
    on_after = _job(schedule=rule, enabled_at=minute + 180)
    assert missed_minutes.missed_minute(on_after, _START, _START) is None
    on_before = _job(schedule=rule, enabled_at=minute - 60)
    assert missed_minutes.missed_minute(on_before, _START, _START) == minute


def test_the_engines_own_rules_decide_whether_the_minute_runs() -> None:
    """On New York's spring-forward day ``30 2 * * *`` matches two adjacent UTC minutes, one
    occurrence: after a run in the first, the second is not owed, as the engine's ``is_due``
    would not run it. A skip date holds it too."""
    import calendar

    base = calendar.timegm((2027, 3, 14, 6, 0, 0))
    job = _job(
        schedule=CronSchedule(kind="cron", cron_expr="30 2 * * *"), timezone="America/New_York"
    )
    first, second = (m for m in range(base, base + 4 * 3600, 60) if missed_minutes._counts(job, m))
    assert second == first + 60
    job.last_run_ts = first + 6
    assert missed_minutes.missed_minute(job, second + 60, second + 60) is None
    minute = _START // 60 * 60 - 120
    skipped = _job(schedule=CronSchedule(kind="cron", cron_expr=_expr(minute)))
    skipped.skip_dates = [time.strftime("%Y-%m-%d", time.gmtime(minute))]
    assert missed_minutes.missed_minute(skipped, _START, _START) is None


def test_a_fire_names_the_minute_it_stands_for() -> None:
    """A late tick's catch-up and a start's owed minute name the same event: the latest
    matching minute at or before the fire."""
    minute = _START // 60 * 60 - 60
    job = _job(schedule=CronSchedule(kind="cron", cron_expr=_expr(minute)))
    assert missed_minutes.scheduled_minute(job, minute + 59.9) == minute  # on time
    assert missed_minutes.scheduled_minute(job, minute + 75) == minute  # a late tick
    assert missed_minutes.scheduled_minute(job, minute + 3 * 600) is None


def test_the_owed_minutes_end_ten_minutes_after_the_start() -> None:
    owed = missed_minutes.Owed()
    job = _job()
    rule = chat_wakes.time_rule(job)
    owed.fill({"j": (_START - 20, rule)}, _START)
    assert owed.owes(job, rule, _START + 30) is True
    assert owed.owes(job, [*rule[:-1], "Europe/Berlin"], _START + 30) is False  # a new rule
    owed.fill({"j": (_START - 20, rule)}, _START)
    assert owed.owes(job, rule, _START + 601) is False
    assert owed.owes(job, rule, _START + 30) is False  # gone for good


# ── The tick and the fire ──


@pytest.mark.asyncio
async def test_switch_off_a_minute_missed_before_the_start_never_fires(
    home: Path, taken: list[str]
) -> None:
    job_id, _minute = await _missed_once(home)
    wakes = await _started(on=False)
    try:
        assert await _tick_and_fire(wakes, job_id) is False
        assert taken == [] and wakes.cron._is_due is CronService._is_due
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_switch_on_it_fires_once_late_with_the_missed_minute_as_its_id(
    home: Path, taken: list[str]
) -> None:
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
        # Owed once: the next tick asks the engine's own rule, which says no.
        assert await _tick_and_fire(wakes, job_id) is False
    finally:
        await wakes.stop()
    assert taken == [f"sch_{job_id}_{minute}"]


@pytest.mark.asyncio
async def test_a_kill_after_the_late_send_and_two_more_starts_give_one_turn(
    home: Path, taken: list[str]
) -> None:
    """The gateway dies after the pending id is on disk: each later start in the window
    finds the same minute, so the store dedups it, and an ended one sends nothing."""
    job_id, minute = await _missed_once(home)
    event_id = f"sch_{job_id}_{minute}"
    wakes = await _started()
    try:
        await wakes._claim_pending(job_id, event_id)  # written, then the process died
    finally:
        await wakes.stop()
    for _start in range(2):
        again = await _started()
        try:
            assert again.pending.row(job_id).pending in ("", event_id)
            await _tick_and_fire(again, job_id)
            await async_wait_until(lambda: bool(again.pending.row(job_id).ended))
            assert again.pending.row(job_id).ended == event_id
        finally:
            await again.stop()
    assert taken == [event_id]


@pytest.mark.asyncio
async def test_a_late_tick_and_a_later_start_name_one_event(home: Path, taken: list[str]) -> None:
    """The switch on, no start owes it: a running gateway's late tick catches the minute up
    and the chat takes it; the process dies before the run's end is saved on the job. The
    next start works out the same minute, finds it ended, and sends nothing."""
    job_id, minute = await _missed_once(home, ago=60)
    wakes = await _started()
    try:
        wakes.owed.clear()  # as a gateway that was running at the minute
        job = wakes.cron.get_job(job_id)
        assert CronService._is_due(job, time.time(), minute - 30) is True  # the late tick
        await wakes._fire(job)
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
    finally:
        await wakes.stop()
    with wakes.cron._file_lock():
        wakes.cron._sync_for_write()
        stored = next(j for j in wakes.cron._jobs if j.id == job_id)
        stored.last_run_ts = None  # the run's end never reached the job
        wakes.cron._save()
    again = await _started()
    try:
        assert await _tick_and_fire(again, job_id) is True
    finally:
        await again.stop()
    assert taken == [f"sch_{job_id}_{minute}"]


@pytest.mark.asyncio
async def test_a_job_off_at_the_start_or_given_a_new_time_owes_nothing(
    home: Path, taken: list[str]
) -> None:
    """The chat's Schedule popover turns a schedule on and off (``enable_job_async``): a job
    off at the start that is turned on after it owes nothing, nor one whose time changed."""
    off_id, _minute = await _missed_once(home)
    moved_id, _other = await _missed_once(home)
    kept_id, _kept = await _missed_once(home)
    wakes = await _started(on=False)
    try:
        await wakes.cron.enable_job_async(off_id, False)
    finally:
        await wakes.stop()
    wakes = await _started()
    try:
        await wakes.cron.enable_job_async(off_id, True)
        moved = wakes.cron.get_job(moved_id)
        # A time that is never now: the job's own rule does not fire it either.
        moved.schedule = CronSchedule(kind="cron", cron_expr=_expr(int(time.time()) + 1800))
        assert await _tick_and_fire(wakes, off_id) is False
        assert await _tick_and_fire(wakes, moved_id) is False
        assert taken == []
        assert _owes(wakes, kept_id) is True  # the start did count
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_paused_through_its_minute_and_resumed_is_not_owed(
    home: Path, taken: list[str]
) -> None:
    """Paused at its minute, turned back on, then a restart in the window: the minute was not
    missed by the restart, so nothing comes. The turn-on time is on the job's record, saved
    with ``enabled``, with the switch off too."""
    job_id, _minute = await _missed_once(home)
    wakes = await _started(on=False)
    try:
        await wakes.cron.enable_job_async(job_id, False)
        await wakes.cron.enable_job_async(job_id, True)
        assert wakes.cron.get_job(job_id).enabled_at > 0
    finally:
        await wakes.stop()
    wakes = await _started()
    try:
        assert _owes(wakes, job_id) is False
        assert await _tick_and_fire(wakes, job_id) is False and taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_paused_schedule_owes_nothing_when_it_is_turned_back_on(
    home: Path, taken: list[str]
) -> None:
    """Owed at the start, paused before the tick, turned back on: it owes nothing, so it
    does not fire at once with the old minute."""
    job_id, _minute = await _missed_once(home)
    wakes = await _started()
    try:
        assert _owes(wakes, job_id) is True
        await wakes.cron.enable_job_async(job_id, False)
        await wakes.cron.enable_job_async(job_id, True)
        assert await _tick_and_fire(wakes, job_id) is False and taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_turned_on_again_by_another_process_owes_nothing(
    home: Path, taken: list[str]
) -> None:
    """The CLI or the MCP cron server turns it off and on with an engine of its own on the
    same store: the running engine reads the job's new turn-on time and owes nothing."""
    job_id, _minute = await _missed_once(home)
    wakes = await _started()
    try:
        assert _owes(wakes, job_id) is True
        other = CronService(base_dir=wakes.cron._dir)
        assert other.enable_job(job_id, False) and other.enable_job(job_id, True)
        with wakes.cron._file_lock():
            wakes.cron._sync()
        assert _owes(wakes, job_id) is False
        assert await _tick_and_fire(wakes, job_id) is False and taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_turning_on_a_schedule_that_is_on_keeps_its_minute_and_the_store(
    home: Path, taken: list[str]
) -> None:
    """A repeated "on" (a retried request) is no off-to-on: nothing is saved, and the minute
    the start owed still comes."""
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        before = (wakes.cron._dir / "cron-store" / "crons.json").read_bytes()
        assert await wakes.cron.enable_job_async(job_id, True) is True
        assert (wakes.cron._dir / "cron-store" / "crons.json").read_bytes() == before
        assert wakes.cron.get_job(job_id).enabled_at == 0.0 and _owes(wakes, job_id) is True
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_run_now_keeps_the_owed_minute(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        allowed = chat_wakes.governance_refusal
        monkeypatch.setattr(
            chat_wakes, "governance_refusal", lambda *_a, **_k: "Error: cron is off"
        )
        assert wakes.cron.trigger_run(job_id)
        await async_wait_until(lambda: wakes.cron.get_job(job_id).fire_time_denied is True)
        await async_wait_until(lambda: not wakes.cron.is_running(job_id))
        assert taken == [] and _owes(wakes, job_id) is True
        monkeypatch.setattr(chat_wakes, "governance_refusal", allowed)
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_run_now_does_not_take_the_owed_minute(home: Path, taken: list[str]) -> None:
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        job = wakes.cron.get_job(job_id)
        wakes.cron.trigger_run(job_id)
        await async_wait_until(lambda: len(taken) == 1)
        await async_wait_until(lambda: not wakes.cron.is_running(job_id))
        assert taken[0] != f"sch_{job_id}_{minute}" and _owes(wakes, job_id) is True
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken[-1:] == [f"sch_{job_id}_{minute}"])
        assert job is not None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_owed_minute_whose_claim_is_not_saved_is_still_owed(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        saved = wakes._claim_pending

        async def unsaved(*_a: Any, **_k: Any) -> Any:
            raise OSError("the disk is full")

        monkeypatch.setattr(wakes, "_claim_pending", unsaved)
        assert await _tick_and_fire(wakes, job_id) is True and taken == []
        assert _owes(wakes, job_id) is True
        monkeypatch.setattr(wakes, "_claim_pending", saved)
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_on_time_fire_of_the_starts_own_minute_sends_one_wake(
    home: Path, taken: list[str]
) -> None:
    """A schedule whose minute is also now (``* * * * *``): one on-time wake, no late one."""
    wakes = await _started(on=False)
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "* * * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.created_ts = time.time() - 3600
        with wakes.cron._file_lock():
            wakes.cron._save()
    finally:
        await wakes.stop()
    wakes = await _started()
    try:
        assert await _tick_and_fire(wakes, made["id"]) is True
        await async_wait_until(lambda: len(taken) == 1)
        assert _owes(wakes, made["id"]) is False
        minute = int(taken[0].rpartition("_")[2])
        assert minute == missed_minutes.scheduled_minute(wakes.cron.get_job(made["id"]), minute + 1)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_of_a_chat_that_is_gone_owes_nothing(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, _minute = await _missed_once(home)
    build = wake_receiver.build

    def gone_chats(orch: Any, entry: dict[str, Any]) -> Any:
        wakes = build(orch, entry)
        wakes.is_gone = lambda _chat: True
        return wakes

    monkeypatch.setattr(wake_receiver, "build", gone_chats)
    wakes = await _started()
    try:
        job = wakes.cron.get_job(job_id)
        assert missed_minutes.missed_minute(job, time.time(), time.time()) is not None
        assert _owes(wakes, job_id) is False
        assert await _tick_and_fire(wakes, job_id) is False and taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_second_engine_start_in_one_process_owes_nothing_again(
    home: Path, taken: list[str]
) -> None:
    job_id, minute = await _missed_once(home)
    wakes = await _started()
    try:
        assert await _tick_and_fire(wakes, job_id) is True
        await async_wait_until(lambda: taken == [f"sch_{job_id}_{minute}"])
        cron = wakes.cron
        await cron.stop()
        wakes.cron = None
        await wakes._start_engine()
        assert await _tick_and_fire(wakes, job_id) is False
    finally:
        await wakes.stop()
    assert taken == [f"sch_{job_id}_{minute}"]


def test_the_switch_is_read_from_the_boots_own_record() -> None:
    """A restart switch: a config changed after the boot's record changes nothing."""
    cfg = KiroCrewConfig()
    setattr(cfg.channel_servers, _SWITCH, False)
    dev_switches_at_start.record(cfg)
    setattr(cfg.channel_servers, _SWITCH, True)
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(), _cfg=cfg)
    wakes = wake_receiver.build(orch, dict(ENTRY))
    assert wakes.missed_at_start is False
    assert wakes.started_at == dev_switches_at_start.started_at()


@pytest.mark.parametrize("raw, on", [(True, True), (False, False), ("true", False), (None, False)])
def test_the_switch_is_on_only_for_true_and_off_by_default(raw: Any, on: bool) -> None:
    from kiro_crew.config.sections_channels import build_channel_servers_config

    assert build_channel_servers_config({_SWITCH: raw}).missed_minute_at_start is on
    assert build_channel_servers_config({}).missed_minute_at_start is False


# ── The turn-on time on the job's record ──


def test_the_turn_on_time_is_saved_only_when_a_job_goes_from_off_to_on(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("check", "check", cron_expr="0 9 * * *")
    store = tmp_path / "cron-store" / "crons.json"
    assert "enabled_at" not in store.read_text()  # a job never turned on writes nothing new
    assert svc.enable_job(job.id, True)
    assert svc.get_job(job.id).enabled_at == 0.0 and "enabled_at" not in store.read_text()
    assert svc.enable_job(job.id, False) and svc.get_job(job.id).enabled_at == 0.0
    assert svc.enable_job(job.id, True)
    on_at = svc.get_job(job.id).enabled_at
    assert on_at > 0 and f'"enabled_at": {on_at}' in store.read_text()
    assert CronService(base_dir=tmp_path).get_job(job.id).enabled_at == on_at


def test_an_older_build_keeps_the_turn_on_time_it_does_not_know(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A build without the field reads ``enabled_at`` as an unknown key and writes it back."""
    from kiro_crew.cron_service import store

    job = _job(enabled_at=123.0)
    raw = store.encode_store([job]).encode()
    monkeypatch.setattr(store, "_KNOWN_JOB_KEYS", store._KNOWN_JOB_KEYS - {"enabled_at"})
    older = store.decode_store(raw)
    assert older is not None
    assert older.unknown_fields[job.id].job == {"enabled_at": 123.0}
    rewritten = store.encode_store(
        [replace(older.jobs[0], enabled_at=0.0)], unknown_fields=older.unknown_fields
    )
    assert '"enabled_at": 123.0' in rewritten

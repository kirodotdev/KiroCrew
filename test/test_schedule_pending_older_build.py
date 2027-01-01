"""A wake an older build ran between two runs of this one, on one data home.

An older build reads ``pending.json`` and ``owed.json`` never: it takes the waiting event,
runs its turn and acks its row, and the job's row here still names that event as pending.
Sent again, the inbox answers the finished row and stores nothing, so no end would ever
come. The chat's own row carries the event's id, which is what says it ran. These tests act
the older build out by acking the row with no owed record and writing the chat's row.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_owed
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    return tmp_path


class Log:
    """The chat's saved transcript: the rows a turn left, newest first."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def read_newest_first(self, _key: str, consume: Any, *, chained: bool = False) -> Any:
        return consume(iter(reversed(self.rows)))

    def get_metadata_status(self, _name: str) -> tuple[dict[str, Any], bool]:
        return {}, True


class Chat:
    """The chat stays busy: what is sent waits in its inbox."""

    async def receive(self, *_a: Any, **_k: Any) -> NotNow:
        return NotNow("the session runs a turn")


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


async def _wakes(log: Log, slot: Any = None, entry: dict[str, str] | None = None) -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(
        get_slot=lambda _key: slot, notification_bus=bell, conversation_log=log, sessions=None
    )
    wakes = build(SimpleNamespace(dashboard_state=state), entry or ENTRY)
    await wakes.start()
    assert wakes.cron is not None
    # The engine's own timer claims nothing: only the fires a test makes run.
    wakes.cron.hold_claims(True)
    return wakes


async def _job(wakes: ChatWakes, when: dict[str, Any]) -> Any:
    made = await wakes.schedule(CHAT, "check", when, follows=True)
    assert wakes.cron is not None
    job = wakes.cron.get_job(made["id"])
    job.timeout_secs = 1  # only the floor is waited for
    return job


def _older_build_dropped(wakes: ChatWakes, event_id: str) -> None:
    """An older build took the row and acked it with no turn (it ran a newer event of the
    same job instead): the chat holds no row of it. Blocking."""
    port = wakes._open()
    address = port.ensure(key=CHAT.inbox)["address"]
    lease = port.claim(address=address)
    assert lease is not None and lease["event"]["id"] == event_id
    port.ack(delivery_id=lease["delivery_id"], lease=lease["lease"])


def _older_build_ran(wakes: ChatWakes, log: Log, event_id: str) -> None:
    """What an older build does: takes the row, runs its turn (the chat's row carries the
    event's id) and acks the row, and writes no owed record. Blocking."""
    port = wakes._open()
    address = port.ensure(key=CHAT.inbox)["address"]
    lease = port.claim(address=address)
    assert lease is not None and lease["event"]["id"] == event_id
    log.rows.append({"role": "user", "content": "wake", "meta": {DELIVERY_ID_META_KEY: event_id}})
    port.ack(delivery_id=lease["delivery_id"], lease=lease["lease"])


async def _sent_and_waiting(
    wakes: ChatWakes, monkeypatch: pytest.MonkeyPatch, when: dict[str, Any]
) -> tuple[Any, str, list[str]]:
    """A job whose first fire sent its event, which waits; nothing reads the inbox here."""
    monkeypatch.setattr(wakes.reader, "watch", lambda *_a: None)
    job = await _job(wakes, when)
    sends: list[str] = []
    send = wakes.send

    async def recorded(to: Any, event: dict[str, Any]) -> str:
        sends.append(event["id"])
        return await send(to, event)

    monkeypatch.setattr(wakes, "send", recorded)
    await wakes._fire(job)
    assert job.run_skipped and len(sends) == 1
    assert wakes.pending is not None and wakes.pending.row(job.id).pending == sends[0]
    job.run_skipped = False
    return job, sends[0], sends


def _waiting(wakes: ChatWakes) -> int:
    """How many rows wait in the chat's inbox. Blocking."""
    port = wakes._open()
    address = port.ensure(key=CHAT.inbox)["address"]
    return int(port.backlog(address=address)["inboxes"][0]["waiting"])


def _next_occurrence(job: Any) -> None:
    job.last_run_ts = (job.last_run_ts or job.created_ts) - 600


@pytest.mark.asyncio
async def test_a_cron_wake_an_older_build_ran_ends_and_is_not_sent_again(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    wakes = await _wakes(log)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert wakes.pending is not None and wakes.pending.row(job.id).ended == first
        # Sent again it was answered by its finished row: nothing new waits.
        assert sends == [first] and _waiting(wakes) == 0 and not job.run_skipped
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_one_shot_an_older_build_ran_ends_with_no_send(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    wakes = await _wakes(log)
    try:
        at = chat_wakes.time.time() + 600
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"at_ts": at})
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        sends.clear()
        await wakes._fire(job)
        assert sends == [first] and _waiting(wakes) == 0
        assert not job.run_skipped and job.last_status != "error"
        assert wakes.pending is not None and wakes.pending.row(job.id).ended == first
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_quiet_time_wake_an_older_build_ran_counts_once_and_the_next_is_sent(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    wakes = await _wakes(log)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"every_secs": 20})
        assert wakes.idle is not None and wakes.idle.wakes(job.id) == 0
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        sends.clear()
        before = chat_wakes.time.time()
        _next_occurrence(job)
        await wakes._fire(job)
        # The wake ran: it counts once, and its deadline counts from when it was found.
        assert wakes.idle.wakes(job.id) == 1 and wakes.idle.end(job.id) >= before
        assert wakes.pending is not None and wakes.pending.row(job.id).ended == first
        assert sends == [first] and _waiting(wakes) == 0
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_that_still_waits_is_not_ended(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    wakes = await _wakes(log)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert sends == [first] and job.run_skipped
        assert wakes.pending is not None and wakes.pending.row(job.id).pending == first
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_whose_turn_runs_here_is_not_ended(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    turn = asyncio.get_running_loop().create_future()
    slot = SimpleNamespace(
        key=CHAT.tab,
        turn_running=True,
        running=True,
        task=turn,
        messages=[],
        _queue=[],
        is_closing=False,
        _disk_meta_created_at="",
        _disk_meta_key="",
    )
    wakes = await _wakes(log, slot)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert wakes.pending is not None and wakes.pending.row(job.id).pending == first
    finally:
        turn.set_result(None)
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_another_live_gateway_owes_is_not_ended(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = Log()
    wakes = await _wakes(log)
    other = wake_owed.OwedEnds(lambda *_a: asyncio.sleep(0))
    running = asyncio.get_running_loop().create_future()
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        await other.owe(first, signed=True, turn=running, outcome={})  # type: ignore[arg-type]
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert wakes.pending is not None and wakes.pending.row(job.id).pending == first
    finally:
        running.set_result(None)
        await async_wait_until(lambda: not other._tasks)
        await asyncio.gather(*other.cancel(), return_exceptions=True)
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_quiet_time_wake_an_older_build_dropped_ends_and_counts_none(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No row of its turn: the inbox alone shows it finished. Its job counts no wake, and
    its deadline stays where the last counted end put it."""
    log = Log()
    wakes = await _wakes(log)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"every_secs": 20})
        await asyncio.to_thread(_older_build_dropped, wakes, first)
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert wakes.pending is not None and wakes.pending.row(job.id).ended == first
        assert wakes.pending.row(job.id).outcome == {"no_turn": True}
        assert wakes.idle is not None and wakes.idle.wakes(job.id) == 0
        assert wakes.idle.end(job.id) == 0.0
        assert sends == [first] and _waiting(wakes) == 0
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_finished_row_is_not_told_while_another_row_waits(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With another row waiting, the inbox cannot tell this one finished: the next look,
    once the inbox is empty, does."""
    log = Log()
    wakes = await _wakes(log)
    try:
        job, first, sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        await asyncio.to_thread(_older_build_dropped, wakes, first)
        other = {"id": "x-1", "type": "other", "data": {}}
        port = wakes._open()
        address = port.ensure(key=CHAT.inbox)["address"]
        port.send(address=address, event=other)
        sends.clear()
        _next_occurrence(job)
        await wakes._fire(job)
        assert wakes.pending is not None and wakes.pending.row(job.id).pending == first
    finally:
        await wakes.stop()


def _open_tab() -> SimpleNamespace:
    return SimpleNamespace(
        key=CHAT.tab,
        turn_running=False,
        running=False,
        task=None,
        messages=[],
        _queue=[],
        is_closing=False,
        _disk_meta_created_at="",
        _disk_meta_key="",
    )


@pytest.mark.asyncio
async def test_a_row_this_reader_takes_during_the_check_is_not_ended(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This gateway's reader starts the wake's turn, owes its end and acks its row between
    the check's first reads and its evidence reads (the inbox, then the chat's rows): the
    answer is still None."""
    evidence = "_inbox_finished"
    log, slot = Log(), _open_tab()
    wakes = await _wakes(log, slot)
    running = asyncio.get_running_loop().create_future()
    try:
        job, first, _sends = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        receiver = wakes.reader
        read = getattr(receiver, evidence)

        async def reader_takes_it_first(*args: Any) -> bool:
            # What the reader does, in its order: the turn starts and writes the chat's row,
            # the end is owed, then the row is acked.
            slot.turn_running = slot.running = True
            slot.task = running
            log.rows.append({"role": "user", "meta": {DELIVERY_ID_META_KEY: first}})
            await receiver._owed.owe(first, signed=True, turn=running, outcome={})
            await asyncio.to_thread(_ack_only, wakes, first)
            return bool(await read(*args))

        monkeypatch.setattr(receiver, evidence, reader_takes_it_first)
        row = wakes.pending.row(job.id) if wakes.pending is not None else None
        assert row is not None
        assert await receiver.finished(CHAT, first, row.delivery) is None
    finally:
        running.set_result(None)
        await async_wait_until(lambda: not wakes.reader._owed._tasks)
        await wakes.stop()


def _ack_only(wakes: ChatWakes, event_id: str) -> None:
    port = wakes._open()
    address = port.ensure(key=CHAT.inbox)["address"]
    lease = port.claim(address=address)
    assert lease is not None and lease["event"]["id"] == event_id
    port.ack(delivery_id=lease["delivery_id"], lease=lease["lease"])


@pytest.mark.asyncio
async def test_a_fire_that_waits_sees_its_event_finished_meanwhile(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its event was sent and waits while the fire waits for its end; then an older build
    runs it and acks its row. The wait asks again and ends, long before its time limit."""
    from kiro_crew.testing.wait import default_timeout

    monkeypatch.setattr(chat_wakes, "_RECHECK_SECS", 0.05)  # flake-ok: the recheck's own period
    log = Log()
    wakes = await _wakes(log)
    try:
        monkeypatch.setattr(wakes.reader, "watch", lambda *_a: None)
        # Due in ten minutes: the engine does not fire it itself while this fire waits.
        job = await _job(wakes, {"at_ts": chat_wakes.time.time() + 600})
        job.timeout_secs = 3600  # its wait would outlast the test by far
        fire = asyncio.ensure_future(wakes._fire(job))
        assert wakes.pending is not None
        await async_wait_until(lambda: bool(wakes.pending.row(job.id).sent))
        first = wakes.pending.row(job.id).pending
        await asyncio.to_thread(_older_build_ran, wakes, log, first)
        await asyncio.wait_for(fire, default_timeout())
        assert wakes.pending.row(job.id).ended == first and not job.run_skipped
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_one_shot_kept_by_a_store_that_was_replaced_is_sent_to_the_new_one(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The inbox store was changed after the send: the new one never held the event. It is
    sent there, and it waits; nothing takes the empty new inbox for a finished one."""
    log = Log()
    wakes = await _wakes(log)
    at = chat_wakes.time.time() + 600
    job, first, _sends = await _sent_and_waiting(wakes, monkeypatch, {"at_ts": at})
    await wakes.stop()
    moved = await _wakes(log, entry={"path": "other-wakes.db", "account": "crew"})
    try:
        monkeypatch.setattr(moved.reader, "watch", lambda *_a: None)
        assert moved.cron is not None
        again = moved.cron.get_job(job.id)
        again.timeout_secs = 1
        await moved._fire(again)
        assert moved.pending is not None and moved.pending.row(job.id).pending == first
        assert await asyncio.to_thread(_waiting, moved) == 1
    finally:
        await moved.stop()


@pytest.mark.asyncio
async def test_an_end_reported_before_the_fire_chooses_is_seen_on_disk(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row in memory still names the last minute's event, but its end is on disk: the
    fire chooses on the disk row and sends its own minute."""
    from kiro_crew.scheduling import pending

    log = Log()
    wakes = await _wakes(log)
    try:
        monkeypatch.setattr(wakes.reader, "watch", lambda *_a: None)
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        old = f"sch_{job.id}_60"
        assert wakes.pending is not None
        wakes.pending.rows[job.id] = pending.Row(pending=old)  # what this process last saw
        other = pending.PendingRows(wakes.pending._path)
        await asyncio.to_thread(
            other.update, lambda rows: rows.__setitem__(job.id, pending.Row(ended=old))
        )
        sends: list[str] = []
        send = wakes.send

        async def recorded(to: Any, event: dict[str, Any]) -> str:
            sends.append(event["id"])
            return await send(to, event)

        monkeypatch.setattr(wakes, "send", recorded)
        await wakes._fire(job)
        assert len(sends) == 1 and sends[0] != old
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_two_waiting_fires_whose_ends_cannot_be_written_do_not_spin(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each failed end tells the other fire, which may ask again only a second after its
    last ask: in their 1.5 s, a few asks each, not one per news."""
    log = Log()
    wakes = await _wakes(log)
    try:
        one, first, _a = await _sent_and_waiting(wakes, monkeypatch, {"cron_expr": "* * * * *"})
        two, second, _b = await _sent_and_waiting(wakes, monkeypatch, {"every_secs": 20})
        asks: dict[str, int] = {first: 0, second: 0}

        async def finished(_chat: Any, event_id: str, _delivery: str) -> str:
            asks[event_id] += 1
            return "done"

        async def full(_event_id: str, _outcome: dict[str, Any]) -> None:
            async with wakes._ended_news:
                wakes._ended_news.notify_all()
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(wakes.reader, "finished", finished)
        monkeypatch.setattr(wakes, "ended", full)
        monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 1.5)  # flake-ok: the fires' bound
        await asyncio.gather(
            wakes._end_of(CHAT, one.id, first, 1.5), wakes._end_of(CHAT, two.id, second, 1.5)
        )
        assert 1 <= asks[first] <= 3 and 1 <= asks[second] <= 3, asks
    finally:
        await wakes.stop()

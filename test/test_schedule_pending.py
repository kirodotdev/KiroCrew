"""A schedule's pending wake is on disk, and its end comes back through ``ChatWakes.ended``.

The rules of ``scheduling/pending.py`` and ``channel_host/wake_owed.py``: the pending id is
written before the send, so a failed send or a restart in between sends that id again; the
Receiver owes the end before it acks the row and reports it once the turn ended, also after
a restart; one report is one outcome; a one-shot stays in the store until its end. The chat
is a recorder (``inbox_worker._receive``); the inbox store, the engine and the signatures are
real.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_owed, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.cron_service.execution import one_shot_consume_owed
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes, pending
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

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


class Chat:
    """What the chat took, and what it answers next."""

    def __init__(self) -> None:
        self.taken: list[str] = []
        self.answer: NotNow | None = None

    async def receive(self, *_a: Any, **_k: Any) -> NotNow | None:
        message = _a[4]
        if self.answer is not None:
            return self.answer
        self.taken.append(str(message.delivery_id))
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


async def _wakes() -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    assert wakes.cron is not None
    # The engine's own timer claims nothing: only the fires a test makes run, also when a
    # cron minute begins during the test.
    wakes.cron.hold_claims(True)
    return wakes


def _on_disk(home: Path, name: str) -> dict[str, Any]:
    path = home / "channel-host" / chat_wakes.STORE_DIRNAME / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


async def _nothing_owed(home: Path) -> None:
    """Wait until no end is owed on disk. The read polls off the loop, and a refused one is
    "not yet": on Windows a read that meets the store's replace of the file is refused."""
    await async_wait_until(
        lambda: _on_disk(home, wake_owed.FILE_NAME) == {},
        ignoring=(PermissionError,),
        off_loop=True,
    )


async def _job(wakes: ChatWakes, when: dict[str, Any]) -> Any:
    made = await wakes.schedule(CHAT, "check", when, follows=True)
    assert wakes.cron is not None
    job = wakes.cron.get_job(made["id"])
    job.timeout_secs = 1  # only the floor is waited for
    return job


def _put(wakes: ChatWakes, job: str, row: pending.Row) -> None:
    """Write *job*'s pending row, as the fire does. Blocking."""
    assert wakes.pending is not None
    wakes.pending.update(lambda rows: rows.__setitem__(job, row))


class Killed(BaseException):
    """The process died here."""


@pytest.mark.asyncio
async def test_the_pending_id_is_on_disk_before_the_send(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        seen: list[tuple[str, str]] = []
        send = wakes.send

        async def checked(to: Any, event: dict[str, Any]) -> str:
            seen.append((event["id"], _on_disk(home, pending.FILE_NAME)[job.id]["pending"]))
            return await send(to, event)

        monkeypatch.setattr(wakes, "send", checked)
        await wakes._fire(job)
        assert len(seen) == 1 and seen[0][0] == seen[0][1]
        await async_wait_until(lambda: chat.taken == [seen[0][0]])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_failed_send_sends_the_same_id_again(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        ids: list[str] = []
        send = wakes.send

        async def once_down(to: Any, event: dict[str, Any]) -> str:
            ids.append(event["id"])
            if len(ids) == 1:
                raise Fault("unavailable")
            return await send(to, event)

        monkeypatch.setattr(wakes, "send", once_down)
        await wakes._fire(job)
        assert job.run_never_started
        job.last_run_ts = (job.last_run_ts or 0) - 600  # the next fire is in another minute
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert ids[0] == ids[1]
        await async_wait_until(lambda: chat.taken == [ids[0]])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_kill_between_the_pending_write_and_the_send_sends_that_id_after_a_restart(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    job = await _job(wakes, {"cron_expr": "* * * * *"})

    async def dies(*_a: Any) -> str:
        raise Killed()

    with monkeypatch.context() as dead:  # only the dead process sends this way
        dead.setattr(wakes, "send", dies)
        with pytest.raises(Killed):
            await wakes._fire(job)
    first = _on_disk(home, pending.FILE_NAME)[job.id]["pending"]
    assert first and chat.taken == []
    await wakes.stop()
    again = await _wakes()
    try:
        assert again.cron is not None
        later = again.cron.get_job(job.id)
        later.timeout_secs = 1
        later.last_run_ts = (later.last_run_ts or 0) - 600  # in another minute now
        await asyncio.wait_for(again._fire(later), default_timeout())
        await async_wait_until(lambda: chat.taken == [first])
        assert again.pending is not None
        await async_wait_until(lambda: again.pending.row(job.id).ended == first)
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_one_report_is_one_outcome_and_an_older_id_is_stale(
    key: None, home: Path, chat: Chat
) -> None:
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        await wakes._fire(job)
        assert wakes.pending is not None
        sent = wakes.pending.row(job.id).pending
        await wakes.ended(sent, {"error": "first"})
        await wakes.ended(sent, {})  # again: the same outcome
        row = wakes.pending.row(job.id)
        assert (row.pending, row.ended, row.outcome) == ("", sent, {"error": "first"})
        _put(wakes, job.id, pending.Row(pending=f"sch_{job.id}_120", ended=sent))
        with pytest.raises(Fault) as stale:
            await wakes.ended(f"sch_{job.id}_60", {})
        assert stale.value.code == "stale"
        with pytest.raises(Fault) as unknown:
            await wakes.ended("sch_nojob_60", {})
        assert unknown.value.code == "not_found"
        assert wakes.pending.row(job.id).pending == f"sch_{job.id}_120"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_end_stays_owed_while_the_store_cannot_be_read(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the job store is unreadable no id can be told to name no job."""
    wakes = await _wakes()
    try:
        assert wakes.cron is not None
        monkeypatch.setattr(wakes.cron, "_load_failed", True)
        with pytest.raises(Fault) as down:
            await wakes.ended("sch_nojob_60", {})
        assert down.value.code == "unavailable"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_end_is_owed_on_disk_before_the_row_is_acked(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        port = wakes._open()
        ack = port.ack
        owed_at_ack: list[dict[str, Any]] = []

        def checked(**kw: Any) -> None:
            owed_at_ack.append(_on_disk(home, wake_owed.FILE_NAME))
            ack(**kw)

        monkeypatch.setattr(port, "ack", checked)
        owed = wakes.reader._owed
        report = owed._report

        async def after_the_ack(row_id: str, outcome: dict[str, Any]) -> None:
            await async_wait_until(lambda: bool(owed_at_ack))  # the ack comes first
            await report(row_id, outcome)

        monkeypatch.setattr(owed, "_report", after_the_ack)
        await wakes._fire(job)
        # The fire's wait is short: what is asserted is waited for, not the fire.
        await async_wait_until(lambda: bool(owed_at_ack) and bool(chat.taken))
        assert chat.taken[0] in owed_at_ack[0]
        await _nothing_owed(home)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_owed_end_is_reported_at_the_next_start_before_any_fire(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    job = await _job(wakes, {"cron_expr": "* * * * *"})
    event_id = f"sch_{job.id}_60"
    _put(wakes, job.id, pending.Row(pending=event_id, sent=1.0, delivery="d"))
    await wakes.stop()
    # The turn ran and ended; the gateway went down before it reported the end.
    owed = {event_id: {"signed": True, "at": 1.0, "done": True, "outcome": {}}}
    (home / "channel-host" / chat_wakes.STORE_DIRNAME / wake_owed.FILE_NAME).write_text(
        json.dumps(owed), encoding="utf-8"
    )
    again = await _wakes()
    try:
        assert again.pending is not None
        assert again.pending.row(job.id).ended == event_id
        assert _on_disk(home, wake_owed.FILE_NAME) == {}
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_an_end_that_could_not_be_reported_is_tried_at_the_next_turn_end(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        owed = wakes.reader._owed
        ended = wakes.ended
        down = {"value": True}

        async def report(event_id: str, outcome: dict[str, Any]) -> None:
            if down["value"]:
                raise OSError(28, "No space left on device")
            await ended(event_id, outcome)

        monkeypatch.setattr(owed, "_report", report)
        event = {"id": "x", "type": wake_rights.WAKE_TYPE, "data": {}}
        await wakes.reader._settle(CHAT, "sch_a_60", event, signed=True, turn=False)
        await async_wait_until(lambda: not owed._tasks)
        assert "sch_a_60" in _on_disk(home, wake_owed.FILE_NAME)
        down["value"] = False
        await wakes.reader._settle(CHAT, "sch_b_60", event, signed=True, turn=False)
        await _nothing_owed(home)
    finally:
        await wakes.stop()


async def _timed_out_one_shot(wakes: ChatWakes, chat: Chat) -> tuple[Any, str]:
    """A one-shot whose fire timed out while its chat was busy, consumed as its run ends."""
    chat.answer = NotNow("the session runs a turn")
    at = chat_wakes.time.time() + 600
    job = await _job(wakes, {"at_ts": at})
    await wakes._fire(job)
    assert job.run_skipped and not job.run_never_started
    assert one_shot_consume_owed(job, None)  # the engine consumes it, as before
    assert wakes.cron is not None and await wakes.cron.remove_job_async(
        job.id, actor="system", source="its run consumed it"
    )
    return job, f"sch_{job.id}_{int(at)}"


def _unsigned(monkeypatch: pytest.MonkeyPatch, signed: bool) -> None:
    if not signed:
        # The Receiver cannot tell it signed: it settles by the store's delivery id.
        monkeypatch.setattr(wake_rights, "event_follows", lambda _inbox, _event: None)


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [True, False])
async def test_a_late_end_of_a_consumed_one_shot_in_the_same_process(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch, signed: bool
) -> None:
    _unsigned(monkeypatch, signed)
    wakes = await _wakes()
    try:
        job, event_id = await _timed_out_one_shot(wakes, chat)
        chat.answer = None
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: len(chat.taken) == 1)
        # Its end finds its row and ends it; nothing stays owed.
        assert wakes.pending is not None
        await async_wait_until(lambda: wakes.pending.row(job.id).ended == event_id)
        await _nothing_owed(home)
        assert len(chat.taken) == 1 and (not signed or chat.taken == [event_id])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [True, False])
async def test_a_late_end_of_a_consumed_one_shot_after_a_restart(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch, signed: bool
) -> None:
    _unsigned(monkeypatch, signed)
    wakes = await _wakes()
    job, event_id = await _timed_out_one_shot(wakes, chat)
    await wakes.stop()
    chat.answer = None
    again = await _wakes()
    try:
        # The start keeps the row that waits for an end; its wake still waited, and comes
        # once. Its end ends that row, and nothing stays owed.
        assert again.pending is not None and again.pending.row(job.id).pending == event_id
        await async_wait_until(lambda: len(chat.taken) == 1)
        await async_wait_until(lambda: again.pending.row(job.id).ended == event_id)
        await _nothing_owed(home)
        assert len(chat.taken) == 1 and (not signed or chat.taken == [event_id])
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_an_unsigned_end_waits_while_a_sends_answer_is_not_kept(
    key: None, home: Path, chat: Chat
) -> None:
    """A delivery id may name a send whose answer is not kept yet: it stays owed, and is
    dropped as soon as no such send is left."""
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        _put(wakes, job.id, pending.Row(pending=f"sch_{job.id}_60"))
        with pytest.raises(Fault) as waits:
            await wakes.ended("d-unknown", {})
        assert waits.value.code == "unavailable"
        _put(wakes, job.id, pending.Row(pending=f"sch_{job.id}_60", delivery="d"))
        with pytest.raises(Fault) as gone:
            await wakes.ended("d-unknown", {})
        assert gone.value.code == "not_found"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_end_that_came_during_the_send_stands_and_a_lost_answer_keeps_the_receipt(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's answer is merged into the row as it is then: an end that came first is
    not reopened, and an answer with no delivery id keeps the one kept before."""
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        await wakes._fire(job)  # sent once, its answer kept
        assert wakes.pending is not None
        first = wakes.pending.row(job.id)
        assert first.pending and first.delivery

        async def conflict(*_a: Any) -> str:
            return ""  # the same id with other content: no delivery id

        monkeypatch.setattr(wakes, "_send_retried", conflict)
        job.last_run_ts = (job.last_run_ts or 0) - 600
        await wakes._fire(job)
        assert wakes.pending.row(job.id).delivery == first.delivery

        async def ended_first(_chat: Any, event: dict[str, Any], *_a: Any) -> str:
            await wakes.ended(event["id"], {})
            return "d-late"

        monkeypatch.setattr(wakes, "_send_retried", ended_first)
        await wakes._fire(job)
        row = wakes.pending.row(job.id)
        assert (row.pending, row.ended) == ("", first.pending)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_failed_write_shows_nothing_and_an_unreadable_file_is_not_replaced(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        await wakes._fire(job)
        assert wakes.pending is not None
        sent = wakes.pending.row(job.id).pending

        def full(*_a: Any, **_k: Any) -> None:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as disk:
            disk.setattr("kiro_crew.atomic_write.atomic_write", full)
            with pytest.raises(OSError):
                await wakes.ended(sent, {})
        assert wakes.pending.row(job.id).pending == sent  # nothing was shown
        path = home / "channel-host" / chat_wakes.STORE_DIRNAME / pending.FILE_NAME
        path.write_text("{torn", encoding="utf-8")
        with pytest.raises(OSError):
            await wakes.ended(sent, {})
        assert path.read_text(encoding="utf-8") == "{torn"
    finally:
        await wakes.stop()


def test_two_writers_on_one_store_keep_each_others_rows(tmp_path: Path) -> None:
    path = tmp_path / pending.FILE_NAME
    one, two = pending.PendingRows(path), pending.PendingRows(path)
    one.update(lambda rows: rows.__setitem__("a", pending.Row(pending="sch_a_1")))
    two.update(lambda rows: rows.__setitem__("b", pending.Row(pending="sch_b_1")))
    again = pending.PendingRows(path)
    again.load()
    assert set(again.rows) == {"a", "b"}


@pytest.mark.asyncio
async def test_a_fire_after_a_late_end_takes_its_outcome_and_judges_nothing(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        at = chat_wakes.time.time() + 600
        job = await _job(wakes, {"at_ts": at})  # its occurrence is its time, on any clock
        done = f"sch_{job.id}_{int(at)}"
        _put(wakes, job.id, pending.Row(ended=done, outcome={"error": "the chat is gone"}))

        def judged(*_a: Any, **_k: Any) -> str:
            raise AssertionError("an occurrence that ran is not judged again")

        monkeypatch.setattr(chat_wakes, "governance_refusal", judged)
        await wakes._fire(job)
        assert (job.last_status, job.last_error) == ("error", "the chat is gone")
        assert chat.taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_another_running_owners_ends_are_neither_cut_nor_reported(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported: list[str] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        reported.append(row_id)

    other, mine = wake_owed.OwedEnds(report), wake_owed.OwedEnds(report)
    running = asyncio.get_running_loop().create_future()
    await other.owe("sch_a_60", signed=True, turn=running, outcome={})  # type: ignore[arg-type]
    await mine.recover()
    row = _on_disk(home, wake_owed.FILE_NAME)["sch_a_60"]
    assert row["done"] is False and "cut" not in row["outcome"] and reported == []
    running.set_result(None)
    await async_wait_until(lambda: reported == ["sch_a_60"])
    await asyncio.gather(*other.cancel(), *mine.cancel(), return_exceptions=True)


@pytest.mark.asyncio
async def test_an_ended_turn_is_on_disk_before_its_report(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        seen.append(_on_disk(home, wake_owed.FILE_NAME)[row_id])
        raise Fault("unavailable")

    owed = wake_owed.OwedEnds(report)
    turn = asyncio.get_running_loop().create_future()
    await owed.owe("sch_a_60", signed=True, turn=turn, outcome={})  # type: ignore[arg-type]
    turn.set_result(None)
    await async_wait_until(lambda: bool(seen))
    assert seen[0]["done"] is True
    await asyncio.gather(*owed.cancel(), return_exceptions=True)


@pytest.mark.asyncio
async def test_an_end_that_cannot_be_written_is_refused_before_the_ack(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_k: Any) -> None:
        raise OSError(28, "No space left on device")

    async def report(*_a: Any) -> None:
        return None

    owed = wake_owed.OwedEnds(report)
    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", full)
    with pytest.raises(OSError):
        await owed.owe("sch_a_60", signed=True, turn=None, outcome={})
    assert not owed._busy and not owed._tasks


@pytest.mark.asyncio
async def test_a_gone_owner_is_told_by_its_lock_not_its_pid(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped Receiver's running turn is cut at the next retry, also when a later write
    of that cut failed once; a running one's is left to it."""
    reported: list[tuple[str, dict[str, Any]]] = []

    async def report(row_id: str, outcome: dict[str, Any]) -> None:
        reported.append((row_id, outcome))

    first = wake_owed.OwedEnds(report)
    never = asyncio.get_running_loop().create_future()
    await first.owe("sch_a_60", signed=True, turn=never, outcome={})  # type: ignore[arg-type]
    await asyncio.gather(*first.cancel(), return_exceptions=True)  # it stopped mid-turn
    later = wake_owed.OwedEnds(report)
    with monkeypatch.context() as disk:
        disk.setattr("kiro_crew.scheduling.pending.update", _full)
        await later.recover()  # the cut cannot be written now
    assert reported == []
    await later.retry()
    assert reported == [("sch_a_60", {"cut": True})]
    assert _on_disk(home, wake_owed.FILE_NAME) == {}
    await asyncio.gather(*later.cancel(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_row_handed_over_again_owes_nothing_new(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported: list[str] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        reported.append(row_id)

    owed = wake_owed.OwedEnds(report)
    turn = asyncio.get_running_loop().create_future()
    await owed.owe("sch_a_60", signed=True, turn=turn, outcome={})  # type: ignore[arg-type]
    await owed.owe("sch_a_60", signed=True, turn=None, outcome={})  # a repeat, no turn
    await asyncio.sleep(0)
    assert reported == [] and _on_disk(home, wake_owed.FILE_NAME)["sch_a_60"]["done"] is False
    turn.set_result(None)
    await async_wait_until(lambda: reported == ["sch_a_60"])
    await asyncio.gather(*owed.cancel(), return_exceptions=True)


def _owed_file(home: Path, rows: dict[str, Any]) -> None:
    path = home / "channel-host" / chat_wakes.STORE_DIRNAME / wake_owed.FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_redelivered_row_of_a_gone_owner_settles_its_cut_turn(
    key: None, home: Path
) -> None:
    reported: list[tuple[str, dict[str, Any]]] = []

    async def report(row_id: str, outcome: dict[str, Any]) -> None:
        reported.append((row_id, outcome))

    gone = {"signed": True, "at": 1.0, "done": False, "outcome": {}, "owner": "deadbeef"}
    _owed_file(home, {"sch_a_60": gone, "sch_b_60": None})
    owed = wake_owed.OwedEnds(report)
    await owed.owe("sch_a_60", signed=True, turn=None, outcome={})  # handed over again
    await async_wait_until(lambda: reported == [("sch_a_60", {"cut": True})])
    # An entry that is no record is replaced, never taken for one.
    await owed.owe("sch_b_60", signed=True, turn=None, outcome={})
    await async_wait_until(lambda: ("sch_b_60", {}) in reported)
    await asyncio.gather(*owed.cancel(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_record_with_an_odd_owner_is_a_gone_owners(key: None, home: Path) -> None:
    reported: list[str] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        reported.append(row_id)

    odd = {"signed": True, "at": 1.0, "done": False, "outcome": "x", "owner": ["a"]}
    _owed_file(home, {"sch_a_60": odd})
    owed = wake_owed.OwedEnds(report)
    await owed.recover()
    assert reported == ["sch_a_60"] and _on_disk(home, wake_owed.FILE_NAME) == {}
    await asyncio.gather(*owed.cancel(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_journal_that_is_not_text_is_unreadable_and_kept(key: None, home: Path) -> None:
    path = home / "channel-host" / chat_wakes.STORE_DIRNAME / pending.FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe")
    rows = pending.PendingRows(path)
    rows.load()
    assert rows.rows == {}
    with pytest.raises(OSError):
        rows.update(lambda draft: draft.__setitem__("a", pending.Row()))
    assert path.read_bytes() == b"\xff\xfe"


def _full(*_a: Any, **_k: Any) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.asyncio
async def test_new_files_are_additive(key: None, home: Path, chat: Chat) -> None:
    """A store with no pending rows loads, an unreadable or odd one is no row, and the
    engine's own job file gains no field: an older build reads it as before."""
    wakes = await _wakes()
    try:
        job = await _job(wakes, {"cron_expr": "* * * * *"})
        await wakes._fire(job)
        store = home / "channel-host" / chat_wakes.STORE_DIRNAME
        jobs = list(store.rglob("crons.json"))
        assert jobs
        for path in jobs:
            text = path.read_text(encoding="utf-8")
            assert '"pending"' not in text and '"ended"' not in text
    finally:
        await wakes.stop()
    path = home / "channel-host" / chat_wakes.STORE_DIRNAME / pending.FILE_NAME
    path.write_text(
        json.dumps({"a": {"pending": 3}, "b": {"pending": "sch_b_1", "later": 1}}),
        encoding="utf-8",
    )
    rows = pending.PendingRows(path)
    rows.load()
    assert list(rows.rows) == ["b"] and rows.row("b").pending == "sch_b_1"
    path.write_text("{not json", encoding="utf-8")
    rows = pending.PendingRows(path)
    rows.load()
    assert rows.rows == {}


def test_no_wake_state_lives_only_in_memory() -> None:
    wakes = ChatWakes(SimpleNamespace(dashboard_state=None), ENTRY)
    assert not {"_waiters", "_pending", "_done", "_sent"} & set(vars(wakes))

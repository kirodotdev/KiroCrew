"""``chat.turn.completed`` on the Crew API's instance stream (``crew_api_chat_turn_events``).

The write is driven on real records: an instance log of this test's own and a real local
authorization, with chat rows shaped as the sidebar builds them, so who receives a line
is decided by the same code that decides who may list the chat. The turn half runs the
production ``_run_chat`` through ``turn_harness`` and reads what the turn's tail asked to
publish. The parity half builds slots in a real dashboard state and holds the one row
the event reads equal to the row the chat list reads.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from test_crew_api_chats import OWNER, _grant, _row, _slot
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture
from turn_harness import Do, Raise, TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import turn_end_event as tee
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
    finished,
    wait_until,
)

audit, clock, store = kit.audit, kit.clock, kit.store

SECRET = b"s" * 32


@pytest.fixture
def log(tmp_path, monkeypatch) -> InstanceLog:
    # Its lines are read right after a revoke: wait for them however slow the disk is.
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization_streams.WAIT_SECS", FALLBACK_TIMEOUT_SECS
    )
    log = InstanceLog(directory=tmp_path / "instance")
    monkeypatch.setattr(instance_events, "gateway_instance_log", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: SECRET)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    return log


def _lines(log: InstanceLog, key: str = OWNER_STREAM) -> list[dict[str, Any]]:
    return list(log.events_after(key, 0, 1000)["events"])


def _chat_id(row: dict[str, Any]) -> str:
    return rows_mod.chat_id(rows_mod.id_key(SECRET), row["history_key"])


def _write(row: dict[str, Any] | None = None, slot: Any = None, **kw: Any) -> bool:
    row = row if row is not None else _row("c1", 1)
    return turn_events._write(
        OWNER, row, slot if slot is not None else _slot(), kw.get("turn", 7), "completed"
    )


# -- who receives a line ---------------------------------------------------------------


def test_the_owner_and_a_chat_list_grant_each_get_one_line_of_ids(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    row = _row("c1", 1)
    assert _write(row)
    [mine] = _lines(log)
    [theirs] = _lines(log, grant)
    assert mine["event_id"] == theirs["event_id"]
    assert (mine["seq"], theirs["seq"]) == (1, 1)
    for line in (mine, theirs):
        assert line["type"] == "chat.turn.completed" == tee.CHAT_TURN_COMPLETED
        assert (line["conversation"], line["response"]) == (None, None)
        assert line["data"] == {"chat": _chat_id(row), "turn": 7, "result": "completed"}


def test_the_chat_id_is_the_one_the_chat_list_serves(log, store, clock) -> None:
    row = _row("c1", 1)
    _write(row)
    [listed] = rows_mod.build(
        [row],
        {"c1": _slot()},
        id_key_bytes=rows_mod.id_key(SECRET),
        instance="crew-instance-1",
        titles=False,
        models=frozenset(),
        is_owner=lambda _p: True,
        shared=False,
    )
    assert _lines(log)[0]["data"]["chat"] == listed["id"]


@pytest.mark.parametrize(
    ("row", "slot"),
    [
        (_row("secret", 1, memory_mode="incognito"), _slot()),
        (_row("temp", 1, memory_mode="temporary"), _slot()),
        (_row("switching", 1), _slot(_pending_memory_mode="incognito")),
        (_row("app-owned", 1, app="another-app"), _slot()),
        # A chat an app made with chats:write (crew_api_app_chats): no line, the owner's none.
        (_row("grant-chat", 1, app="local-grant:grt_AAAAAAAAAAAAAAAA"), _slot()),
        (_row("responses", 1), _slot(_dashboard_card_exempt=True)),
        (_row("channel", 1), _slot(channel_origin=True)),
        (_row("slack-born", 1, slack_origin_channel="C1"), _slot()),
        (_row("no-history", 1, history_key=""), _slot()),
    ],
    ids=lambda value: value["key"] if isinstance(value, dict) else "",
)
def test_a_chat_the_list_leaves_out_gets_no_line_anywhere(log, store, clock, row, slot) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert not _write(row, slot)
    assert _lines(log) == [] and _lines(log, grant) == []


def test_only_an_active_grant_holding_the_scope_on_its_terms_is_written(log, store, clock) -> None:
    lister = _grant(store, clock)["grant_id"]
    paused = _grant(store, clock)["grant_id"]
    revoked = _grant(store, clock)["grant_id"]
    other = _grant(store, clock, "responses:write")["grant_id"]
    store.update(paused, pause=True, bots=None, caller=OWNER)
    store.revoke_grant(revoked, caller=OWNER)
    assert store.chat_list_readers() == [lister]
    _write()
    assert len(_lines(log, lister)) == 1
    for grant in (paused, revoked, other):
        assert _lines(log, grant) == []
    # Resumed, it reads nothing of what ended while it was paused.
    store.resume(paused, caller=OWNER)
    assert store.chat_list_readers() == sorted([lister, paused])
    assert _lines(log, paused) == []


def test_a_grant_whose_record_lacks_the_terms_is_not_written(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    state = store._load()
    del state["grants"][grant]["chats_list_terms"]
    store._save(state, clock.now)
    assert store.chat_list_readers() == []
    _write()
    assert len(_lines(log)) == 1 and _lines(log, grant) == []


def test_an_unreadable_grant_record_still_writes_the_owners_line(log, store, monkeypatch) -> None:
    def unreadable() -> list[str]:
        raise ValueError("local authorization record is malformed")

    monkeypatch.setattr(store, "chat_list_readers", unreadable)
    assert _write()
    assert len(_lines(log)) == 1


def _instance_read(log: InstanceLog, key: str, since: int) -> dict[str, Any]:
    """Read *key*'s instance stream the way ``GET /v1/crew/events`` does."""
    stream = events._instance_stream(SimpleNamespace(instance=log), key, None)
    return stream.read(key, since, 10)


def _outage_turn(store: la.LocalAuthorization) -> None:
    """One turn ends while the grant record holds invalid JSON; the record is put back."""
    whole = store._path.read_bytes()
    store._path.write_text("{not json", encoding="utf-8")
    assert _write()
    store._path.write_bytes(whole)


@pytest.mark.parametrize("first", ["reader", "next_turn"])
def test_a_grant_that_missed_a_turn_while_the_record_was_unreadable_resyncs_once(
    log, store, clock, first
) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    kept = _instance_read(log, grant, 0)["latest_seq"]
    _outage_turn(store)
    assert len(_lines(log)) == 2
    if first == "next_turn":
        assert _write()
    with pytest.raises(Resync):
        _instance_read(log, grant, kept)
    # Once: a reader that resynced reads on from the new latest_seq.
    latest = log.events_after(grant, None, 10)["latest_seq"]
    assert _instance_read(log, grant, latest)["events"] == []
    assert _write()
    assert len(_instance_read(log, grant, latest)["events"]) == 1


def test_a_record_still_unreadable_keeps_the_grants_owed_a_resync(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    whole = store._path.read_bytes()
    store._path.write_text("{not json", encoding="utf-8")
    assert _write()
    turn_events.lose_missed_grant_lines()
    store._path.write_bytes(whole)
    with pytest.raises(Resync):
        _instance_read(log, grant, 1)


def test_a_write_that_settles_a_miss_cannot_wait_for_a_read_that_waits_for_it(
    log, store, clock, monkeypatch
) -> None:
    """A read holds ``RETENTION_LOCK`` before it settles; a write takes it first too."""
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    _outage_turn(store)
    missed_lock, held = turn_events._MISSED_LOCK, []

    class Watched:
        def __enter__(self) -> None:
            held.append(RETENTION_LOCK._is_owned())
            missed_lock.acquire()

        def __exit__(self, *_exc: object) -> None:
            missed_lock.release()

    monkeypatch.setattr(turn_events, "_MISSED_LOCK", Watched())
    assert turn_events.lose_missed_grant_lines()
    assert held == [True]
    with pytest.raises(Resync):
        _instance_read(log, grant, 1)


def test_an_open_stream_resyncs_on_its_next_read_after_the_record_recovers(
    log, store, clock
) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    # Opened before the outage, as an SSE stream or a long poll holds it.
    stream = events._instance_stream(SimpleNamespace(instance=log), grant, None)
    assert stream.read(grant, 1, 10)["events"] == []
    _outage_turn(store)
    with pytest.raises(Resync):
        stream.read(grant, 1, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("recovered", [False, True])
async def test_a_clean_stop_leaves_a_grant_owed_a_resync_to_resync(
    log, store, clock, recovered
) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    whole = store._path.read_bytes()
    store._path.write_text("{not json", encoding="utf-8")
    assert _write()
    if recovered:
        store._path.write_bytes(whole)
    await events.close_event_waits(_shutdown_app(log))
    store._path.write_bytes(whole)
    turn_events._GRANTS_MISSED.clear()  # the next gateway starts with none in memory
    with pytest.raises(Resync):
        _next_gateway(log).events_after(grant, 1, 10)


@pytest.mark.asyncio
async def test_a_timed_out_drain_skips_the_settle_and_keeps_the_markers(
    log, store, clock, monkeypatch
) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    _outage_turn(store)

    async def timed_out() -> bool:
        return False

    def no_settle() -> bool:
        raise AssertionError("a wedged write may still hold RETENTION_LOCK")

    monkeypatch.setattr(turn_events, "drain_chat_turn_writes", timed_out)
    monkeypatch.setattr(turn_events, "lose_missed_grant_lines", no_settle)
    await events.close_event_waits(_shutdown_app(log))
    assert log.closed
    for key in (OWNER_STREAM, grant):
        assert log._open_path(key).exists()


def test_no_missed_turn_leaves_a_grants_cursor_whole(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    assert _instance_read(log, grant, 1)["events"] == []
    assert _write()
    assert len(_instance_read(log, grant, 1)["events"]) == 1


def test_a_line_that_cannot_be_written_leaves_the_stream_to_resync(log, monkeypatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(log, "_append", lambda *_a: (_ for _ in ()).throw(OSError("full")))
        patch.setattr(log, "_store", lambda *_a: (_ for _ in ()).throw(OSError("full")))
        _write()
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, 0, 10)


# -- a revoke between the read of the readers and the write ----------------------------


@pytest.fixture
def revoking(tmp_path, log, clock, audit, monkeypatch) -> la.LocalAuthorization:
    """The gateway's local authorization, whose revoke removes the grant's stream from *log*."""
    made = la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", kit.KEY, clock, instance_events=log
    )
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: made)
    return made


def _files(log: InstanceLog, key: str) -> list[str]:
    return sorted(path.name for path in log._dir().glob(f"{key}.*"))


def _then_revoke(
    store: la.LocalAuthorization, read: Callable[[], list[str]], grant: str
) -> Callable[[], list[str]]:
    """*read*, one of *store*'s reads of its grants, revoking *grant* right after it."""

    def then_revoke() -> list[str]:
        found = read()
        assert store.revoke_grant(grant, caller=OWNER)
        return found

    return then_revoke


@pytest.mark.parametrize("revoked", ["before_its_marker", "before_its_line"])
def test_a_line_written_after_a_revoke_leaves_no_file_of_the_grant(
    log, revoking, clock, monkeypatch, revoked
) -> None:
    grant = _grant(revoking, clock)["grant_id"]
    if revoked == "before_its_marker":
        read = _then_revoke(revoking, revoking.chat_list_readers, grant)
        monkeypatch.setattr(revoking, "chat_list_readers", read)
    recipients = turn_events._recipients(OWNER, _row("c1", 1), _slot())
    if revoked == "before_its_line":
        assert revoking.revoke_grant(grant, caller=OWNER)
    assert recipients is not None and grant in recipients[1]
    assert _files(log, grant) == []
    assert turn_events._announce(recipients, 7, "completed")
    assert _files(log, grant) == []
    assert _lines(log)[-1]["type"] == tee.CHAT_TURN_COMPLETED


@pytest.mark.parametrize("loss", ["unwritten", "missed"])
def test_a_loss_marked_after_a_revoke_leaves_no_file_of_the_grant(
    log, revoking, clock, monkeypatch, loss
) -> None:
    grant = _grant(revoking, clock)["grant_id"]
    read = _then_revoke(revoking, revoking.chat_list_grants, grant)
    monkeypatch.setattr(revoking, "chat_list_grants", read)
    if loss == "unwritten":
        turn_events._lose_unwritten()
        with pytest.raises(Resync):
            log.events_after(OWNER_STREAM, 0, 10)
    else:
        # The lock is held around this read, so the revoke's removal comes after it.
        monkeypatch.setattr("kiro_crew.dashboard.local_authorization_streams.WAIT_SECS", 0.01)
        lost, mark = [], log.lost
        monkeypatch.setattr(log, "lost", lambda key: (lost.append(key), mark(key)))
        turn_events._missed()
        assert turn_events.lose_missed_grant_lines()
        assert grant not in lost
        wait_until(lambda: not _files(log, grant))
        wait_until(lambda: not log._changes)
    assert _files(log, grant) == []


def test_a_grant_whose_record_cannot_be_read_as_its_line_is_written_is_marked_lost(
    log, store, clock
) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert _write()
    recipients = turn_events._recipients(OWNER, _row("c1", 1), _slot())
    store._path.write_text("{not json", encoding="utf-8")
    assert turn_events._announce(recipients, 8, "completed")
    assert len(_lines(log)) == 2
    with pytest.raises(Resync):
        log.events_after(grant, 1, 10)


# -- the shutdown step -----------------------------------------------------------------


def test_a_write_after_the_shutdown_step_marks_its_readers_lost(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    recipients = turn_events._recipients(OWNER, _row("c1", 1), _slot())
    log.close()
    log.closed_cleanly()
    assert not turn_events._announce(recipients, 7, "completed")
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        assert not log._open_path(key).exists()
        with pytest.raises(Resync):
            after.events_after(key, 0, 10)


def _shutdown_app(log: InstanceLog) -> web.Application:
    app = web.Application()
    app[events.CONVERSATIONS_KEY] = SimpleNamespace(events=InstanceLog(), instance=log)
    return app


@pytest.mark.asyncio
async def test_shutdown_drains_pending_writes_from_every_state(
    log, store, clock, monkeypatch
) -> None:
    grant = _grant(store, clock)["grant_id"]
    entered, release, draining = threading.Event(), threading.Event(), threading.Event()
    announce = turn_events._announce
    wait = asyncio.wait
    tasks: list[asyncio.Task[None]] = []

    def held(recipients: Any, turn: int, result: str) -> bool:
        if turn == 1:
            entered.set()
        assert release.wait(10)
        return announce(recipients, turn, result)

    async def observed_wait(pending: Any, **kwargs: Any) -> Any:
        if set(tasks) <= set(pending) and kwargs.get("timeout") is not None:
            draining.set()
        return await wait(pending, **kwargs)

    monkeypatch.setattr(turn_events, "_announce", held)
    monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", default_timeout())
    monkeypatch.setattr(asyncio, "wait", observed_wait)
    state: Any = _State(_row("c1", 1))
    sources: tuple[Any, ...] = (state, state, _State(_row("c2", 2)))
    for turn, source in enumerate(sources, 1):
        task = turn_events.publish_chat_turn_end(source, source.slot, turn, "completed")
        assert task is not None
        tasks.append(task)
    shutdown = None
    try:
        await async_wait_until(entered.is_set)
        shutdown = asyncio.create_task(events.close_event_waits(_shutdown_app(log)))
        await async_wait_until(lambda: draining.is_set() or shutdown.done())
        assert draining.is_set(), "shutdown never drained pending writes"
        assert not shutdown.done() and not log.closed
    finally:
        release.set()
        await await_until(asyncio.gather(*tasks))
        if shutdown is not None:
            await await_until(shutdown)
    assert not turn_events._PENDING_WRITES
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        lines = after.events_after(key, 0, 10)["events"]
        turns = [line["data"]["turn"] for line in lines]
        assert sorted(turns) == [1, 2, 3]
        assert turns.index(1) < turns.index(2)


@pytest.mark.asyncio
async def test_cancelled_shutdown_keeps_open_markers_and_propagates_cancel(
    log, store, clock, monkeypatch
) -> None:
    grant = _grant(store, clock)["grant_id"]
    entered, release, draining = threading.Event(), threading.Event(), asyncio.Event()
    announce = turn_events._announce
    drain = turn_events.drain_chat_turn_writes

    def held(*args: Any) -> bool:
        entered.set()
        assert release.wait(10)
        return announce(*args)

    async def observed_drain() -> bool:
        draining.set()
        return await drain()

    monkeypatch.setattr(turn_events, "_announce", held)
    monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", default_timeout())
    monkeypatch.setattr(turn_events, "drain_chat_turn_writes", observed_drain)
    state: Any = _State(_row("c1", 1))
    slot: Any = state.slot
    task = turn_events.publish_chat_turn_end(state, slot, 1, "completed")
    assert task is not None
    shutdown = None
    try:
        await async_wait_until(entered.is_set)
        shutdown = asyncio.create_task(events.close_event_waits(_shutdown_app(log)))
        await await_until(draining)
        assert not shutdown.done()
        shutdown.cancel()
        with pytest.raises(asyncio.CancelledError):
            await shutdown
        assert not log.closed and not task.done()
        after = _next_gateway(log)
        for key in (OWNER_STREAM, grant):
            assert log._open_path(key).exists()
            with pytest.raises(Resync):
                after.events_after(key, 0, 10)
    finally:
        release.set()
        await await_until(task)
        if shutdown is not None:
            await asyncio.gather(shutdown, return_exceptions=True)


@pytest.mark.asyncio
async def test_unreadable_recipients_mark_every_reader_lost(log, store, clock, monkeypatch) -> None:
    grant = _grant(store, clock)["grant_id"]

    def unreadable(*_args: Any) -> Any:
        raise ValueError("private recipient record")

    monkeypatch.setattr(turn_events, "_recipients", unreadable)
    state: Any = _State(_row("c1", 1))
    slot: Any = state.slot
    task = turn_events.publish_chat_turn_end(state, slot, 1, "completed")
    assert task is not None
    await await_until(task)
    await events.close_event_waits(_shutdown_app(log))
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        with pytest.raises(Resync):
            after.events_after(key, 0, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["serialize_slot", "create_task"])
async def test_start_failure_tracks_loss_and_shutdown_waits_for_it(
    log, store, clock, monkeypatch, caplog, failure
) -> None:
    grant = _grant(store, clock)["grant_id"]
    entered, release, draining = threading.Event(), threading.Event(), asyncio.Event()
    lose = turn_events._lose_unwritten
    wait = asyncio.wait

    def held() -> None:
        entered.set()
        assert release.wait(10)
        lose()

    async def observed_wait(pending: Any, **kwargs: Any) -> Any:
        if kwargs.get("timeout") is not None:
            draining.set()
        return await wait(pending, **kwargs)

    def cannot_start(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("private task contents")

    monkeypatch.setattr(turn_events, "_lose_unwritten", held)
    monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", default_timeout())
    monkeypatch.setattr(asyncio, "wait", observed_wait)
    state: Any = _State(KeyError("private row") if failure == "serialize_slot" else _row("c1", 1))
    slot: Any = state.slot
    with monkeypatch.context() as patch:
        if failure == "create_task":
            loop = asyncio.get_running_loop()
            create_task = loop.create_task

            def fail_once(*args: Any, **kwargs: Any) -> Any:
                patch.setattr(loop, "create_task", create_task)
                return cannot_start(*args, **kwargs)

            patch.setattr(loop, "create_task", fail_once)
        task = turn_events.publish_chat_turn_end(state, slot, 1, "completed")
    shutdown = None
    try:
        assert task is not None
        assert task in turn_events._PENDING_WRITES
        assert task in state._background_tasks
        await async_wait_until(entered.is_set)
        shutdown = asyncio.create_task(events.close_event_waits(_shutdown_app(log)))
        await await_until(draining)
        assert not shutdown.done() and not log.closed
    finally:
        release.set()
        if task is not None:
            await await_until(task)
        if shutdown is not None:
            await await_until(shutdown)
    assert task not in turn_events._PENDING_WRITES
    assert task not in state._background_tasks
    assert "private row" not in caplog.text and "private task contents" not in caplog.text
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        with pytest.raises(Resync):
            after.events_after(key, 0, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable_grants", [False, True])
async def test_shutdown_timeout_keeps_every_open_marker_within_its_bound(
    log, store, clock, monkeypatch, unreadable_grants
) -> None:
    grant = _grant(store, clock)["grant_id"]
    turn_events._open_streams()  # the startup task opened both streams
    store.update(grant, pause=True, bots=None, caller=OWNER)
    entered, release, locked = threading.Event(), threading.Event(), threading.Event()
    announce = turn_events._announce

    def held(*args: Any) -> bool:
        entered.set()
        assert release.wait(10)
        return announce(*args)

    def unreadable() -> list[str]:
        raise ValueError("private grant record contents")

    def hold_the_lock() -> None:
        # A wedged write holds the stream lock: the shutdown must not wait on it.
        with RETENTION_LOCK:
            locked.set()
            assert release.wait(10)

    monkeypatch.setattr(turn_events, "_announce", held)
    # Force expiry while the write is held, independent of runner speed.
    monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", 0)
    if unreadable_grants:
        monkeypatch.setattr(store, "chat_list_grants", unreadable)
    state: Any = _State(_row("c1", 1))
    task = turn_events.publish_chat_turn_end(state, state.slot, 1, "completed")
    assert task is not None
    holder = threading.Thread(target=hold_the_lock)
    try:
        await async_wait_until(entered.is_set)
        holder.start()
        await async_wait_until(locked.is_set)
        await asyncio.wait_for(
            events.close_event_waits(_shutdown_app(log)), 5
        )  # flake-ok: the bound is the claim
        assert not task.done()  # The drain must not cancel an executor write.
        for key in (OWNER_STREAM, grant):
            assert log._open_path(key).exists()
    finally:
        release.set()
        holder.join(10)
        await await_until(task)
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        with pytest.raises(Resync):
            after.events_after(key, 0, 10)


@pytest.mark.asyncio
async def test_shutdown_without_pending_writes_keeps_every_cursor_whole(
    log, store, clock, monkeypatch
) -> None:
    def unexpected_wait(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("a shutdown with no pending writes must not wait")

    monkeypatch.setattr(asyncio, "wait", unexpected_wait)
    grant = _grant(store, clock)["grant_id"]
    turn_events._open_streams()
    await events.close_event_waits(_shutdown_app(log))
    after = _next_gateway(log)
    for key in (OWNER_STREAM, grant):
        assert after.events_after(key, 0, 10)["events"] == []


def test_a_write_before_the_shutdown_step_is_kept_and_its_marker_removed(log) -> None:
    assert _write()
    assert log._open_path(OWNER_STREAM).exists()
    log.close()
    log.closed_cleanly()
    assert not log._open_path(OWNER_STREAM).exists()
    # The next gateway reads the line, and no loss.
    again = InstanceLog(directory=log.directory)
    assert [line["data"]["turn"] for line in _lines(again)] == [7]


def test_the_instance_stream_accepts_only_an_ids_only_chat_line() -> None:
    good: dict[str, Any] = {
        "seq": 1,
        "event_id": "evt_" + "0" * 32,
        "type": "chat.turn.completed",
        "conversation": None,
        "response": None,
        "created_at": 1,
        "data": {"chat": "chat_ab", "turn": 3, "result": "completed"},
    }
    assert instance_events._checked(good, 0) == good
    for bad in (
        {**good, "conversation": "conv_" + "0" * 32},
        {**good, "data": {**good["data"], "title": "Plan"}},
        {**good, "data": {**good["data"], "chat": "slot-key"}},
        {**good, "data": {**good["data"], "turn": "3"}},
    ):
        with pytest.raises(ValueError):
            instance_events._checked(bad, 0)


# -- the order, and the turn's end ----------------------------------------------------


class _State:
    """What ``publish_chat_turn_end`` reads of the dashboard state."""

    def __init__(self, row: dict[str, Any] | Exception) -> None:
        self.owner_id = OWNER
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._row = row
        self.slot = _slot(key=row["key"] if isinstance(row, dict) else "c1")
        self._slots = {self.slot.key: self.slot}

    def serialize_slot(self, _slot: Any) -> dict[str, Any]:
        if isinstance(self._row, Exception):
            raise self._row
        return dict(self._row)


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True], ids=["removed", "replaced"])
async def test_a_detached_slot_starts_no_write_or_loss_task(
    log, store, clock, monkeypatch, replaced
) -> None:
    grant = _grant(store, clock)["grant_id"]
    state: Any = _State(_row("c1", 1))
    slot = state.slot
    state._slots.pop(slot.key)
    if replaced:
        state._slots[slot.key] = _slot(key=slot.key)
    serialized: list[Any] = []
    serialize = state.serialize_slot

    def recorded(value: Any) -> dict[str, Any]:
        serialized.append(value)
        return serialize(value)

    monkeypatch.setattr(state, "serialize_slot", recorded)
    pending = set(turn_events._PENDING_WRITES)
    task = turn_events.publish_chat_turn_end(state, slot, 1, "cancelled")
    try:
        assert task is None
        assert serialized == []
        assert state._background_tasks == set()
        assert turn_events._PENDING_WRITES == pending
        assert state not in turn_events._NEWEST
        for key in (OWNER_STREAM, grant):
            assert _lines(log, key) == []
        log.close()
        log.closed_cleanly()
        after = _next_gateway(log)
        for key in (OWNER_STREAM, grant):
            assert after.events_after(key, 0, 10)["events"] == []
    finally:
        if task is not None:
            await await_until(task)


@pytest.mark.asyncio
async def test_two_turns_lines_keep_their_order_even_when_the_first_write_is_slow(
    monkeypatch,
) -> None:
    release = threading.Event()
    written: list[int] = []

    def write_line(_recipients: Any, turn: int, _result: str) -> bool:
        if turn == 1:
            assert release.wait(10)
        written.append(turn)
        return True

    monkeypatch.setattr(turn_events, "_recipients", lambda *_a: None)
    monkeypatch.setattr(turn_events, "_write_line", write_line)
    state: Any = _State(_row("c1", 1))
    first = turn_events.publish_chat_turn_end(state, state.slot, 1, "completed")
    second = turn_events.publish_chat_turn_end(state, state.slot, 2, "completed")
    assert first is not None and second is not None
    assert state._background_tasks == {first, second}
    await asyncio.sleep(0)
    assert written == []
    release.set()
    await await_until(asyncio.gather(first, second))
    assert written == [1, 2]
    assert state._background_tasks == set()


@pytest.mark.asyncio
async def test_a_write_whose_readers_cannot_be_read_still_holds_the_order(
    log, store, monkeypatch
) -> None:
    release = threading.Event()
    held = threading.Event()
    failed = threading.Event()
    written: list[int] = []

    def recipients(_owner: str, row: dict[str, Any], _slot: Any) -> Any:
        if row["key"] == "broken":
            failed.set()
            raise OSError("grant record gone")
        return turn_events._Recipients("chat_a", (OWNER_STREAM,))

    def announce(found: Any, turn: int, _result: str) -> bool:
        if turn == 1:
            held.set()
            assert release.wait(10)
        if found is not None:
            written.append(turn)
        return found is not None

    monkeypatch.setattr(turn_events, "_recipients", recipients)
    monkeypatch.setattr(turn_events, "_announce", announce)
    state: Any = _State(_row("c1", 1))
    first = turn_events.publish_chat_turn_end(state, state.slot, 1, "completed")
    state._row = _row("broken", 1)
    second = turn_events.publish_chat_turn_end(state, state.slot, 2, "completed")
    state._row = _row("c1", 1)
    third = turn_events.publish_chat_turn_end(state, state.slot, 3, "completed")
    assert first is not None and second is not None and third is not None
    try:
        # The first is inside its write, and the second's read has failed.
        await async_wait_until(lambda: held.is_set() and failed.is_set())
        # Neither later task may end while the first still writes.
        assert not second.done() and not third.done() and written == []
    finally:
        release.set()
    await await_until(asyncio.gather(first, second, third))
    assert written == [1, 3]


@pytest.mark.asyncio
async def test_who_receives_a_line_is_judged_when_the_turn_ends_not_when_it_is_written(
    log, store, clock, monkeypatch
) -> None:
    paused = _grant(store, clock)["grant_id"]
    later = _grant(store, clock)["grant_id"]
    store.update(paused, pause=True, bots=None, caller=OWNER)
    release = threading.Event()
    announce = turn_events._announce

    def slow_first(recipients: Any, turn: int, result: str) -> bool:
        if turn == 1:
            assert release.wait(10)
        return announce(recipients, turn, result)

    judged: list[Any] = []
    recipients = turn_events._recipients

    def recorded(*args: Any) -> Any:
        judged.append(recipients(*args))
        return judged[-1]

    monkeypatch.setattr(turn_events, "_announce", slow_first)
    monkeypatch.setattr(turn_events, "_recipients", recorded)
    state: Any = _State(_row("c1", 1))
    first = turn_events.publish_chat_turn_end(state, state.slot, 1, "completed")
    second = turn_events.publish_chat_turn_end(state, state.slot, 2, "completed")
    assert first is not None and second is not None
    # Both turns have ended: the second's readers are read while the first still writes.
    await async_wait_until(lambda: len(judged) == 2)
    # The owner then resumes the paused grant and pauses the other one.
    store.resume(paused, caller=OWNER)
    store.update(later, pause=True, bots=None, caller=OWNER)
    release.set()
    await await_until(asyncio.gather(first, second))
    assert _lines(log, paused) == []
    assert [line["data"]["turn"] for line in _lines(log, later)] == [1, 2]
    assert [line["data"]["turn"] for line in _lines(log)] == [1, 2]


@pytest.mark.asyncio
async def test_a_failing_write_or_row_never_reaches_the_turn(
    log, store, monkeypatch, caplog
) -> None:
    def write(*_args: Any) -> bool:
        raise OSError("disk gone with a key dashboard:secret")

    monkeypatch.setattr(turn_events, "_announce", write)
    state: Any = _State(_row("c1", 1))
    task = turn_events.publish_chat_turn_end(state, state.slot, 1, "failed")
    assert task is not None
    await await_until(task)
    state._row = KeyError("x")
    loss = turn_events.publish_chat_turn_end(state, state.slot, 1, "failed")
    assert loss is not None
    await await_until(loss)
    assert "dashboard:secret" not in caplog.text


def _published(monkeypatch) -> list[tuple[str, int, str]]:
    seen: list[tuple[str, int, str]] = []

    def publish(_state: Any, slot: Any, turn: int, result: str) -> None:
        seen.append((slot.key, turn, result))

    monkeypatch.setattr(turn_events, "publish_chat_turn_end", publish)
    return seen


def _started_turns(record) -> list[int]:
    return [int(call.args[1]) for call in record.crew_log if call.name == "on_turn_started"]


_DONE = [
    AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
]


@pytest.mark.asyncio
async def test_a_turn_publishes_once_with_its_crew_log_turn_number(monkeypatch) -> None:
    seen = _published(monkeypatch)
    record = await run_turn(TurnScript(events=_DONE))
    [frame] = [f.payload for f in record.frames(tee.CHAT_TURN_COMPLETED)]
    assert seen == [(frame["slot"], _started_turns(record)[0], "completed")]


@pytest.mark.asyncio
async def test_a_stopped_turn_publishes_cancelled(monkeypatch) -> None:
    seen = _published(monkeypatch)
    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="part"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED),
            ]
        )
    )
    assert [result for _key, _turn, result in seen] == ["cancelled"]


@pytest.mark.asyncio
async def test_two_turns_publish_two_increasing_numbers_in_order(monkeypatch) -> None:
    seen = _published(monkeypatch)
    record = await run_turn(TurnScript(events=_DONE, then=TurnScript(events=_DONE)))
    assert record.then is not None
    assert [turn for _key, turn, _result in seen] == [
        *_started_turns(record),
        *_started_turns(record.then),
    ]
    assert seen[1][1] > seen[0][1]


@pytest.mark.asyncio
async def test_a_turn_with_no_frame_publishes_nothing(monkeypatch) -> None:
    seen = _published(monkeypatch)
    await run_turn(TurnScript(message="/help"))

    def draining(ctx: TurnContext) -> None:
        ctx.state.sessions.final_drain_started = True

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"),
                Do(draining),
                Raise(asyncio.CancelledError()),
            ]
        )
    )
    assert seen == []


# -- the row the event reads is the row the chat list reads ----------------------------

#: Every field of a row :func:`crew_api_chat_rows.listed` reads.
_LISTED_FIELDS = (
    "key",
    "history_key",
    "memory_mode",
    "app",
    "slack_origin_channel",
    "slack_origin_thread_ts",
)


def _fields(row: dict[str, Any]) -> dict[str, Any]:
    return {name: row.get(name) for name in _LISTED_FIELDS}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"memory_mode": "incognito"},
        {"memory_mode": "temporary"},
        {"_app": "another-app"},
    ],
)
@pytest.mark.asyncio
async def test_the_events_row_is_the_chat_lists_row(change) -> None:
    compared: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def setup(ctx: TurnContext) -> None:
        for name, value in change.items():
            setattr(ctx.slot, name, value)
        listed = {row["key"]: row for row in ctx.state.serialize_slots()}
        compared.append(
            (_fields(ctx.state.serialize_slot(ctx.slot)), _fields(listed[ctx.slot.key]))
        )

    await run_turn(TurnScript(events=_DONE, setup=setup))
    [(event_row, list_row)] = compared
    assert event_row == list_row
    assert event_row["history_key"]


# -- a gateway that dies between a turn's end and its line ------------------------------


def _next_gateway(log: InstanceLog) -> InstanceLog:
    """The log the next gateway opens on the same records, the shutdown step never run."""
    return InstanceLog(directory=log.directory)


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_ran", [False, True])
async def test_a_gateway_that_dies_before_a_turns_line_leaves_its_readers_to_resync(
    log, store, clock, monkeypatch, startup_ran
) -> None:
    grant = _grant(store, clock)["grant_id"]
    if startup_ran:
        monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
        await turn_events.open_chat_turn_streams(None)
        await await_until(asyncio.gather(*turn_events._OPEN_TASKS))
    else:
        assert not log._open_path(OWNER_STREAM).exists()
        assert not log._open_path(grant).exists()
    cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in (OWNER_STREAM, grant)}
    # The turn ended; the process dies before its line is written.
    monkeypatch.setattr(turn_events, "_announce", lambda *_a: False)
    state: Any = _State(_row("c1", 1))
    task = turn_events.publish_chat_turn_end(state, state.slot, 1, "completed")
    assert task is not None
    await await_until(task)
    after = _next_gateway(log)
    for key, cursor in cursors.items():
        with pytest.raises(Resync):
            after.events_after(key, cursor, 10)


def test_a_grant_made_after_the_start_is_opened_as_it_is_made(tmp_path, clock, audit) -> None:
    log = InstanceLog(directory=tmp_path / "instance")
    made = la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", kit.KEY, clock, instance_events=log
    )
    grant = _grant(made, clock)["grant_id"]
    other = _grant(made, clock, "responses:write")["grant_id"]
    assert log._open_path(grant).exists()
    # A grant that may not list chats gets no stream.
    assert not log._open_path(other).exists()
    with pytest.raises(Resync):
        _next_gateway(log).events_after(grant, 0, 10)


def test_a_grant_made_after_the_shutdown_step_leaves_no_marker(tmp_path, clock, audit) -> None:
    log = InstanceLog(directory=tmp_path / "instance")
    made = la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", kit.KEY, clock, instance_events=log
    )
    log.close()
    log.closed_cleanly()
    grant = _grant(made, clock)["grant_id"]
    assert not log._open_path(grant).exists()
    assert _next_gateway(log).events_after(grant, 0, 10)["events"] == []


def test_a_clean_stop_after_the_start_leaves_every_cursor_whole(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    turn_events._open_streams()
    log.close()
    log.closed_cleanly()
    after = _next_gateway(log)
    assert after.events_after(OWNER_STREAM, 0, 10)["events"] == []
    assert after.events_after(grant, 0, 10)["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("close_before_release", [False, True])
async def test_startup_returns_before_stream_preparation(
    log, store, clock, monkeypatch, close_before_release
) -> None:
    grant = _grant(store, clock)["grant_id"]
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    open_streams = turn_events._open_streams

    def held() -> None:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        open_streams()

    monkeypatch.setattr(turn_events, "_open_streams", held)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    try:
        await finished(turn_events.open_chat_turn_streams(None), "the startup scheduling")
        await await_until(entered)
        [task] = turn_events._OPEN_TASKS
        assert not task.done()
        for key in (OWNER_STREAM, grant):
            assert not log._open_path(key).exists()
        if close_before_release:
            log.close()
            log.closed_cleanly()
    finally:
        release.set()
        await await_until(asyncio.gather(*turn_events._OPEN_TASKS))
    assert not turn_events._OPEN_TASKS
    for key in (OWNER_STREAM, grant):
        assert log._open_path(key).exists() is not close_before_release


def test_reading_who_receives_a_line_marks_no_stream(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    assert turn_events._recipients(OWNER, _row("c1", 1), _slot()) is not None
    for key in (OWNER_STREAM, grant):
        assert not log._open_path(key).exists()
        assert _next_gateway(log).events_after(key, 0, 10)["events"] == []


@pytest.mark.asyncio
async def test_startup_task_failure_logs_only_the_exception_class(monkeypatch, caplog) -> None:
    def fail() -> None:
        raise RuntimeError("private record contents")

    monkeypatch.setattr(turn_events, "_open_streams", fail)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    await turn_events.open_chat_turn_streams(None)
    await await_until(asyncio.gather(*turn_events._OPEN_TASKS, return_exceptions=True))
    assert not turn_events._OPEN_TASKS
    assert "RuntimeError" in caplog.text
    assert "private record contents" not in caplog.text


def test_a_reader_after_a_crash_is_told_to_resync_before_the_new_gateway_prepares(
    log, store, clock
) -> None:
    grant = _grant(store, clock)["grant_id"]
    turn_events._open_streams()
    cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in (OWNER_STREAM, grant)}
    # The gateway dies; the next one has not run its startup task or written anything.
    after = _next_gateway(log)
    for key, cursor in cursors.items():
        # The first read, before the new gateway prepared this stream, is a resync...
        with pytest.raises(Resync) as first:
            after.events_after(key, cursor, 10)
        # ...and so is every later read from the same old cursor, after it prepared too.
        after.prepare_if_open((key,))
        with pytest.raises(Resync):
            after.events_after(key, cursor, 10)
        # The reader continues from latest_seq and misses nothing after it.
        assert after.events_after(key, first.value.latest_seq, 10)["events"] == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_the_startup_marker_leaves_the_records_directory_owner_only(tmp_path) -> None:
    records = tmp_path / "member-records" / "crew-api-events"
    log = InstanceLog(directory=records / "instance")
    previous = os.umask(0o022)
    try:
        log.prepare_if_open((OWNER_STREAM,))
    finally:
        os.umask(previous)
    assert stat.S_IMODE(records.stat().st_mode) & 0o077 == 0
    assert stat.S_IMODE((records / "instance").stat().st_mode) & 0o077 == 0

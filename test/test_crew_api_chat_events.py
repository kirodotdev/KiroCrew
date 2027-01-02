"""A dashboard chat's own event stream (``crew_api_chat_events``, ``GET /v1/crew/events?chat=``).

What is pinned: with no stream open nothing is written; once a chat's stream is open,
its turn's tool calls, plan updates, approvals and end are written in the order the
dashboard's frames are sent, as ids and words only, and nothing from another chat or
from a chat the list leaves out; every way a turn starts and every sender of the
frames the stream reads are listed from the code, so a new one fails here until
someone decides what it sends; the route serves the machine owner alone.
"""

from __future__ import annotations

import ast
import asyncio
import errno
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from source_corpus import untraced
from test_crew_api_chat_list_events import _UNLISTED, OWNER_ID, SECRET, _chat, _State, _World
from test_crew_api_chats import _row
from test_crew_api_responses import AS_OWNER, CALLERS
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_chat_event_records as records
from kiro_crew.dashboard import crew_api_chat_events as chat_events
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.crew_api_chat_event_records import ChatLog
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, finished

SRC = Path(chat_events.__file__).resolve().parents[1]
PLANTED = github_classic(seed=41)


@pytest.fixture
def log(tmp_path, monkeypatch) -> ChatLog:
    log = ChatLog(directory=tmp_path / "chat")
    monkeypatch.setattr(chat_events, "gateway_chat_log", lambda: log)
    monkeypatch.setattr(records, "gateway_chat_log", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: SECRET)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner="": frozenset()
    )
    return log


def _served(*rows: dict[str, Any], opened: tuple[str, ...] = ()) -> tuple[_World, _State]:
    world = _World(*rows)
    state = _State(world)
    list_events.serve(state)
    chats = chat_events._chats(state)
    chats.loaded = True
    for key in opened:
        chat_events.opened(state, _chat(key))
    return world, state


async def _settle(state: _State) -> None:
    for _ in range(3):
        await asyncio.sleep(0)  # flake-ok: lets call_soon run; the tasks are awaited next
    while (task := turn_events._NEWEST.get(state)) is not None and not task.done():
        await await_until(task)


def _brief(log: ChatLog, key: str) -> list[tuple[str, dict[str, Any]]]:
    return [(e["type"], e["data"]) for e in log.events_after(_chat(key), 0, 1000)["events"]]


def _open(log: ChatLog, state: _State, key: str) -> None:
    log.create(_chat(key))
    chat_events.opened(state, _chat(key))


def _one_turn(state: _State, slot: Any) -> None:
    """One scripted turn's calls, in the order the dashboard sends their frames."""
    chat_events.turn_started(state, slot, 7)
    frame = chat_events.on_frame
    frame(state, "tool_call", {"slot": slot.key, "tool_call_id": "t1", "input_preview": PLANTED})
    frame(state, "tool_call", {"slot": slot.key, "tool_call_id": "t1", "input_preview": "again"})
    frame(state, "tool_result", {"slot": slot.key, "tool_call_id": "t1", "output": PLANTED})
    frame(
        state,
        "tool_result",
        {"slot": slot.key, "tool_call_id": "t1", "output": PLANTED, "final": True},
    )
    frame(
        state,
        "todo_update",
        {"slot": slot.key, "todo": {"tasks": [{"text": PLANTED}], "completed": 1, "total": 3}},
    )
    frame(state, "tool_call", {"slot": slot.key, "tool_call_id": "t2"})
    frame(state, "tool_result", {"slot": slot.key, "tool_call_id": "t2", "final": True})
    frame(state, "chat_chunk", {"slot": slot.key, "text": PLANTED})
    chat_events.turn_ended(state, slot, 7, "completed", replied=True)


ONE_TURN = [
    ("turn.started", {"turn": 7}),
    ("tool.called", {"turn": 7, "tool_call_id": "t1"}),
    ("tool.completed", {"turn": 7, "tool_call_id": "t1"}),
    ("plan.updated", {"turn": 7, "completed": 1, "total": 3}),
    ("tool.called", {"turn": 7, "tool_call_id": "t2"}),
    ("tool.completed", {"turn": 7, "tool_call_id": "t2"}),
    ("message.created", {"turn": 7, "role": "assistant"}),
    ("turn.completed", {"turn": 7, "result": "completed"}),
]


# -- what is written ---------------------------------------------------------------


def test_gateway_chat_log_is_cached_without_resolving_directory(monkeypatch) -> None:
    def no_records_dir(_kind):
        raise AssertionError("gateway_chat_log must not resolve the records directory")

    monkeypatch.setattr("kiro_crew.member_records.records_dir", no_records_dir)
    monkeypatch.setattr(records, "_gateway", None)
    log = records.gateway_chat_log()
    assert records.gateway_chat_log() is log


@pytest.mark.asyncio
async def test_with_no_stream_open_nothing_is_written(log) -> None:
    world, state = _served(_row("c1", 1))
    _one_turn(state, world.slots["c1"])
    await _settle(state)
    assert not log.directory.exists() or list(log.directory.iterdir()) == []


@pytest.mark.asyncio
async def test_one_turn_is_written_in_frame_order_as_ids_only(log) -> None:
    world, state = _served(_row("c1", 1), _row("c2", 2))
    _open(log, state, "c1")
    _one_turn(state, world.slots["c1"])
    await _settle(state)
    assert _brief(log, "c1") == ONE_TURN
    text = (log.directory / (_chat("c1") + ".jsonl")).read_text(encoding="utf-8")
    assert PLANTED not in text and "again" not in text and "tasks" not in text


@pytest.mark.asyncio
async def test_another_chats_turn_reaches_only_its_own_stream(log) -> None:
    world, state = _served(_row("c1", 1), _row("c2", 2))
    _open(log, state, "c1")
    _one_turn(state, world.slots["c2"])
    await _settle(state)
    assert _brief(log, "c1") == []
    assert not (log.directory / (_chat("c2") + ".jsonl")).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(("fields", "slot", "shared"), _UNLISTED)
async def test_a_chat_the_list_leaves_out_gets_nothing(log, monkeypatch, fields, slot, shared):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared)
    world, state = _served(_row("c1", 1))
    key = fields.get("key", "c1")
    world.put(_row(key, 1, **{k: v for k, v in fields.items() if k != "key"}), slot)
    history = world.rows[-1]["history_key"]
    from kiro_crew.dashboard import crew_api_chat_rows as rows_mod

    chat = rows_mod.chat_id(rows_mod.id_key(SECRET), history)
    log.create(chat)
    chat_events.opened(state, chat)
    _one_turn(state, world.slots[world.rows[-1]["key"]])
    await _settle(state)
    assert log.events_after(chat, 0, 1000)["events"] == []


@pytest.mark.asyncio
async def test_a_plan_cleared_between_turns_names_no_turn(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.on_frame(state, "todo_update", {"slot": "c1", "todo": None})
    await _settle(state)
    assert _brief(log, "c1") == [("plan.updated", {"completed": 0, "total": 0})]


def test_create_holds_the_open_marker_before_any_event(log) -> None:
    chat = _chat("c1")
    log.create(chat)
    assert log._open_path(chat).exists()
    assert chat in log._promised
    assert log.events_after(chat, 0, 100)["latest_seq"] == 0
    with pytest.raises(Resync):
        ChatLog(directory=log.directory).events_after(chat, 0, 100)


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("kind", ["idle_plan", "turn_plan", "tool", "approval"])
def test_only_a_clean_shutdown_retires_a_written_streams_marker(log, clean, kind) -> None:
    chat = _chat("c1")
    log.create(chat)
    if kind == "idle_plan":
        assert log.put(chat, records.PLAN_UPDATED, completed=1, total=2)
    elif kind == "turn_plan":
        assert log.put(chat, records.TURN_STARTED, turn=1)
        assert log.put(chat, records.PLAN_UPDATED, completed=1, total=2, turn=1)
        assert log.put(chat, records.TURN_COMPLETED, turn=1, result="completed")
    elif kind == "tool":
        assert log.put(chat, records.TOOL_CALLED, turn=1, tool_call_id="t1")
    else:
        assert log.put(chat, records.APPROVAL_DECIDED, approval_id="apr_1", state="allowed")
    expected = log.events_after(chat, 0, 100)
    assert log._open_path(chat).exists()
    if clean:
        log.closed_cleanly()
        assert not log._open_path(chat).exists()
        assert ChatLog(directory=log.directory).events_after(chat, 0, 100) == expected
    else:
        with pytest.raises(Resync):
            ChatLog(directory=log.directory).events_after(chat, expected["latest_seq"], 100)


@pytest.mark.parametrize("clean", [False, True])
def test_create_prepares_an_existing_stream_without_forgetting_an_old_marker(log, clean) -> None:
    chat = _chat("c1")
    log.create(chat)
    assert log.put(chat, records.PLAN_UPDATED, completed=1, total=2)
    if clean:
        log.closed_cleanly()
    fresh = ChatLog(directory=log.directory)
    fresh.create(chat)
    assert fresh._open_path(chat).exists()
    assert chat in fresh._promised
    if clean:
        assert fresh.events_after(chat, 1, 100)["events"] == []
    else:
        fresh.closed_cleanly()
        with pytest.raises(Resync):
            ChatLog(directory=log.directory).events_after(chat, 1, 100)


def test_a_stream_broken_in_memory_keeps_its_marker_through_clean_shutdown(log, monkeypatch):
    chat = _chat("c1")
    log.create(chat)
    write = log._write

    def no_gap(path, text):
        if path == log._marker_path(chat):
            raise OSError("gap cannot be stored")
        write(path, text)

    monkeypatch.setattr(log, "_write", no_gap)
    log.lost(chat)
    assert chat in log._unmarked
    assert not log._marker_path(chat).exists()
    log.closed_cleanly()
    assert log._open_path(chat).exists()
    with pytest.raises(Resync):
        ChatLog(directory=log.directory).events_after(chat, 0, 100)


def test_prepare_logs_only_the_exception_class_when_marker_cannot_be_written(
    log, monkeypatch, caplog
):
    def no_write(_path, _text):
        raise PermissionError("private marker details")

    monkeypatch.setattr(log, "_write", no_write)
    log.prepare(_chat("c1"))
    assert "PermissionError" in caplog.text
    assert "private marker details" not in caplog.text
    assert _chat("c1") not in log._promised


def test_closed_cleanly_logs_only_the_exception_class_when_unlink_fails(log, monkeypatch, caplog):
    chat = _chat("c1")
    log.create(chat)
    unlink = Path.unlink

    def no_unlink(path, *args, **kwargs):
        if path == log._open_path(chat):
            raise PermissionError("private marker details")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", no_unlink)
        log.closed_cleanly()
    assert log._open_path(chat).exists()
    assert "PermissionError" in caplog.text
    assert "private marker details" not in caplog.text


@pytest.mark.parametrize("operation", ["put", "lost"])
def test_stream_stat_failure_marks_broken_and_wakes_readers(log, monkeypatch, operation) -> None:
    chat = _chat("c1")
    log.create(chat)
    path = log._path(chat)
    stat = records.os.stat
    woken = []

    def unreadable_stat(target, *args, **kwargs):
        if target == path:
            raise PermissionError("stat denied")
        return stat(target, *args, **kwargs)

    monkeypatch.setattr(log, "_wake", woken.append)
    with monkeypatch.context() as patch:
        patch.setattr(records.os, "stat", unreadable_stat)
        if operation == "put":
            assert not log.put(chat, records.PLAN_UPDATED, completed=1, total=2)
        else:
            log.lost(chat)
    assert woken == [chat]
    with pytest.raises(Resync):
        log.events_after(chat, 0, 100)


@pytest.mark.asyncio
async def test_a_frame_the_stream_does_not_read_returns_before_any_lookup() -> None:
    class _Untouchable:
        @property
        def _slots(self) -> Any:
            raise AssertionError("looked up")

    chat_events.on_frame(_Untouchable(), "chat_chunk", {"slot": "c1"})


def test_a_broken_frame_never_raises_into_the_broadcast(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.on_frame(state, "tool_call", {"slot": ["not", "a", "key"]})
    chat_events.on_frame(state, "todo_update", {"slot": "c1", "todo": {"completed": "x"}})


@pytest.mark.asyncio
async def test_a_closed_chat_loses_its_stream(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.turn_started(state, world.slots["c1"], 1)
    await _settle(state)
    chat_events.closed(_chat("c1"), state)
    assert not (log.directory / (_chat("c1") + ".jsonl")).exists()
    chat_events.turn_ended(state, world.slots["c1"], 1, "completed", replied=False)
    await _settle(state)
    assert not (log.directory / (_chat("c1") + ".jsonl")).exists()


@pytest.mark.parametrize("clean", [False, True])
def test_startup_prepares_kept_streams_before_the_first_event_is_queued(log, monkeypatch, clean):
    chat = _chat("c1")
    log.create(chat)
    if clean:
        log.closed_cleanly()
    fresh = ChatLog(directory=log.directory)
    monkeypatch.setattr(chat_events, "gateway_chat_log", lambda: fresh)
    chats = chat_events._chats(_State(_World(_row("c1", 1))))
    chat_events._load(chats)
    assert chats.loaded and chats.opened == {chat}
    assert fresh._open_path(chat).exists()
    assert chat in fresh._promised
    if clean:
        assert fresh.events_after(chat, 0, 100)["events"] == []
    else:
        fresh.closed_cleanly()
        with pytest.raises(Resync):
            ChatLog(directory=log.directory).events_after(chat, 0, 100)


@pytest.mark.asyncio
async def test_a_stream_kept_from_before_a_restart_is_found_and_written(log) -> None:
    log.create(_chat("c1"))
    world = _World(_row("c1", 1))
    state = _State(world)
    list_events.serve(state)
    chat_events._load(chat_events._chats(state))
    chat_events.turn_started(state, world.slots["c1"], 4)
    await _settle(state)
    assert _brief(log, "c1") == [("turn.started", {"turn": 4})]


def test_a_failed_startup_scan_resyncs_a_stream_when_reopened(log, monkeypatch, caplog) -> None:
    chat = _chat("c1")
    log.create(chat)
    assert log.put(chat, records.PLAN_UPDATED, completed=1, total=2)
    state = _State(_World(_row("c1", 1)))
    chats = chat_events._chats(state)
    chats.missed = True
    scandir = records.os.scandir

    def unreadable_scandir(path):
        if path == log.directory:
            raise PermissionError("private directory details")
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(records.os, "scandir", unreadable_scandir)
        with pytest.raises(PermissionError):
            log.chats()
        chat_events._load(chats)
    assert chats.loaded and chats.scan_failed
    assert chats.opened == set()
    assert chats.key is not None and not chats.missed
    assert "PermissionError" in caplog.text
    assert "private directory details" not in caplog.text
    assert log.events_after(chat, 1, 100)["events"] == []
    chat_events.opened(state, chat)
    assert chats.opened == {chat}
    with pytest.raises(Resync):
        log.events_after(chat, 1, 100)
    page = log.events_after(chat, None, 100)
    chat_events.opened(state, chat)
    assert log.events_after(chat, page["latest_seq"], 100)["events"] == []


def test_a_stream_opened_before_a_failed_scan_resyncs(log, monkeypatch) -> None:
    chat = _chat("c1")
    log.create(chat)
    assert log.put(chat, records.PLAN_UPDATED, completed=1, total=2)
    state = _State(_World(_row("c1", 1)))
    chats = chat_events._chats(state)
    chat_events.opened(state, chat)
    scandir = records.os.scandir

    def unreadable_scandir(path):
        if path == log.directory:
            raise PermissionError("unreadable")
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(records.os, "scandir", unreadable_scandir)
        chat_events._load(chats)
    with pytest.raises(Resync):
        log.events_after(chat, 1, 100)


@pytest.mark.parametrize("not_directory", [False, True])
def test_a_missing_startup_directory_loads_empty(log, not_directory) -> None:
    if not_directory:
        log.directory.write_text("not a directory", encoding="utf-8")
    chats = chat_events._chats(_State(_World()))
    chat_events._load(chats)
    assert chats.loaded and not chats.scan_failed
    assert chats.opened == set()


@pytest.mark.asyncio
async def test_a_frame_before_the_streams_were_found_resyncs_their_readers(log) -> None:
    log.create(_chat("c1"))
    world = _World(_row("c1", 1))
    state = _State(world)
    list_events.serve(state)
    chat_events.turn_started(state, world.slots["c1"], 4)
    chat_events._load(chat_events._chats(state))
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)


def test_an_idle_plan_update_before_the_streams_were_found_resyncs_their_readers(log) -> None:
    log.create(_chat("c1"))
    world = _World(_row("c1", 1))
    state = _State(world)
    list_events.serve(state)
    chats = chat_events._chats(state)  # as open_chat_event_streams makes it at startup
    chat_events.on_frame(state, "todo_update", {"slot": "c1", "todo": {"completed": 1, "total": 2}})
    chat_events._load(chats)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)


@pytest.mark.asyncio
async def test_an_overflow_resyncs_every_open_stream_at_its_start_and_end(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chats = chat_events._chats(state)
    chats.pending = list_events.QUEUE_MAX
    chat_events.turn_started(state, world.slots["c1"], 1)
    assert chats.overflow
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)
    # A reader that refetched during the episode resyncs again when it ends.
    page = log.events_after(_chat("c1"), None, 100)
    chats.pending = 0
    chats.overflow = False
    chat_events.turn_ended(state, world.slots["c1"], 1, "completed", replied=False)
    await _settle(state)
    assert [
        e["type"] for e in log.events_after(_chat("c1"), page["latest_seq"], 100)["events"]
    ] == ["turn.completed"]


@pytest.mark.asyncio
async def test_an_overflow_ending_marks_the_streams_lost_again(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chats = chat_events._chats(state)
    chats.pending = list_events.QUEUE_MAX - 1
    chat_events.turn_started(state, world.slots["c1"], 1)
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    assert chats.overflow
    chats.pending -= list_events.QUEUE_MAX - 1
    await _settle(state)
    page = log.events_after(_chat("c1"), None, 100)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), page["latest_seq"] - 1, 100)


# -- approvals ---------------------------------------------------------------------


class _Index:
    def __init__(self) -> None:
        self.stored = 0
        self.fails = False

    async def store(self) -> None:
        self.stored += 1
        if self.fails:
            raise OSError("disk full")


def _approvals(monkeypatch, records: list[dict[str, Any]], futures: list[Any], index: Any):
    async def _raised(_state: Any, slot_key: str) -> list[Any]:
        assert slot_key == "c1"
        return [(r, f) for r, f in zip(records, futures) if r["state"] == "pending"]

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_approvals.record_raised", _raised)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_approvals.gateway_approval_index", lambda _s: index
    )


def _pending(n: int) -> dict[str, Any]:
    return {
        "id": "apr_" + str(n) * 24,
        "request_id": f"r{n}",
        "state": "pending",
        "expired_reason": None,
    }


#: How a native approval can end, as the approval index records it: the dashboard's
#: answer and the Owner route's are allowed or denied; an unanswered wait, a turn
#: stopped under it and a chat closed under it cancel the request, which reads
#: expired with reason timeout. A request still waiting when the gateway stops gets
#: no end (``test_an_approval_a_restart_cut_writes_no_end``).
ENDINGS = [("allowed", None), ("denied", None), ("expired", "timeout")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("state_word", "reason"), ENDINGS)
async def test_each_approval_end_the_index_stores_is_written_once_in_frame_order(
    log, monkeypatch, state_word, reason
) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()
    record = _pending(1)
    index = _Index()
    _approvals(monkeypatch, [record], [future], index)
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 3)
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    chat_events.approval_raised(state, slot, "r1", future)
    # A person answers once the card is shown, after the record was read.
    await _settle(state)
    # The answer ends the request; the tool's result frame follows it.
    record.update(state=state_word, expired_reason=reason)
    future.set_result("x")
    # The tool runs, and its result frame is sent, after the answer's callbacks ran.
    await asyncio.sleep(0)  # flake-ok: lets the future's done callbacks run
    chat_events.on_frame(state, "tool_result", {"slot": "c1", "tool_call_id": "t1", "final": True})
    chat_events.turn_ended(state, slot, 3, "completed", replied=False)
    await _settle(state)
    decided = {"approval_id": record["id"], "state": state_word}
    if reason is not None:
        decided["expired_reason"] = reason
    assert _brief(log, "c1") == [
        ("turn.started", {"turn": 3}),
        ("tool.called", {"turn": 3, "tool_call_id": "t1"}),
        ("approval.requested", {"turn": 3, "approval_id": record["id"]}),
        ("approval.decided", decided),
        ("tool.completed", {"turn": 3, "tool_call_id": "t1"}),
        ("turn.completed", {"turn": 3, "result": "completed"}),
    ]


@pytest.mark.asyncio
async def test_a_chats_events_do_not_wait_for_a_chat_list_that_waits(log, monkeypatch) -> None:
    monkeypatch.setattr(list_events, "SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    slot, record = world.slots["c1"], _pending(1)
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _approvals(monkeypatch, [record], [future], _Index())
    list_events.observe(state, state.serialize_slots())
    chat_events.turn_started(state, slot, 3)
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    chat_events.approval_raised(state, slot, "r1", future)
    await _settle(state)
    assert _brief(log, "c1") == [
        ("turn.started", {"turn": 3}),
        ("tool.called", {"turn": 3, "tool_call_id": "t1"}),
        ("approval.requested", {"turn": 3, "approval_id": record["id"]}),
    ]
    # They end no wait either: the list is compared once, when its own time is up.
    assert list_events._WAITING[state].timer is not None


@pytest.mark.asyncio
async def test_the_live_stream_record_takes_each_call_and_approval_once(log, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream as live

    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    record = _pending(1)
    reads: list[str] = []

    async def _raised(_state: Any, slot_key: str) -> list[Any]:
        reads.append(slot_key)
        return [(record, future)]

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_approvals.record_raised", _raised)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_approvals.gateway_approval_index", lambda _s: _Index()
    )
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _rid: {"tool_name": "fs_write"})
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    slot = world.slots["c1"]
    live.open_turn(state, slot, 3)
    chat_events.turn_started(state, slot, 3)
    for _ in range(2):
        chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    chat_events.approval_raised(state, slot, "r1", future)
    await _settle(state)
    turn = live.running(state, "c1")
    assert turn is not None
    ask = turn.parts[-1][1]
    await await_until(ask.task)
    # One record read, shared by the chat's event stream and the live stream.
    assert reads == ["c1"] and ask.approval_id == record["id"]
    future.set_result("x")
    for final in (False, True, True):
        chat_events.on_frame(
            state, "tool_result", {"slot": "c1", "tool_call_id": "t1", "final": final}
        )
    assert [kind for kind, _ in turn.parts] == [live._CALL, live._ASK, live._RESULT]
    chat_events.turn_ended(state, slot, 3, "completed", replied=False)
    live.close_turn(state, "c1", 3, "completed")
    await _settle(state)
    assert ("approval.requested", {"turn": 3, "approval_id": record["id"]}) in _brief(log, "c1")


def test_a_frame_reaches_the_live_stream_record_with_no_chat_stream_open(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream as live

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    world, state = _served(_row("c1", 1))
    live.open_turn(state, world.slots["c1"], 1)
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    chat_events.on_frame(state, "tool_result", {"slot": "c1", "tool_call_id": "t1", "final": True})
    turn = live.running(state, "c1")
    assert turn is not None
    assert [kind for kind, _ in turn.parts] == [live._CALL, live._RESULT]


def test_a_raising_live_stream_never_raises_into_the_broadcast_or_the_prompt(
    monkeypatch, caplog
) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream as live

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    world, state = _served(_row("c1", 1))
    live.open_turn(state, world.slots["c1"], 1)
    monkeypatch.setattr(live, "note_tool_call", boom)
    monkeypatch.setattr(live, "note_tool_result", boom)
    monkeypatch.setattr(live, "note_approval", boom)
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    chat_events.on_frame(state, "tool_result", {"slot": "c1", "tool_call_id": "t1", "final": True})
    chat_events.approval_raised(state, world.slots["c1"], "r1", object())
    assert caplog.text.count("Crew API chat stream frame not read") == 2
    assert "Crew API chat stream approval not fed" in caplog.text


@pytest.mark.asyncio
async def test_a_request_the_record_does_not_hold_marks_the_stream_lost(log, monkeypatch) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _approvals(monkeypatch, [], [], _Index())
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 3)
    chat_events.approval_raised(state, slot, "r1", future)
    future.set_result("x")
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)


@pytest.mark.asyncio
async def test_an_approval_record_that_cannot_be_written_marks_the_stream_lost(
    log, monkeypatch
) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")

    async def _fails(_state: Any, _key: str) -> list[Any]:
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_approvals.record_raised", _fails)
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 3)
    chat_events.approval_raised(state, slot, "r1", asyncio.get_running_loop().create_future())
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)


@pytest.mark.asyncio
async def test_an_approval_a_restart_cut_writes_no_end(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    asked = chat_events._Asked(_chat("c1"), {}, OWNER_ID, _pending(2))
    await chat_events._decided_once_stored(world.slots["c1"], _Index(), asked)
    assert _brief(log, "c1") == []


@pytest.mark.asyncio
async def test_an_approval_end_the_index_could_not_store_marks_the_stream_lost(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    index = _Index()
    index.fails = True
    record = {**_pending(3), "state": "allowed"}
    asked = chat_events._Asked(_chat("c1"), {}, OWNER_ID, record)
    await chat_events._decided_once_stored(world.slots["c1"], index, asked)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 100)


@pytest.mark.asyncio
async def test_a_turn_that_ends_while_a_close_has_its_chat_out_marks_the_stream_lost(log):
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 2)
    await _settle(state)
    world.slots.pop("c1")
    chat_events.turn_ended(state, slot, 2, "cancelled", replied=False)
    world.slots["c1"] = slot
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 1, 100)


@pytest.mark.asyncio
async def test_a_stream_opened_midturn_is_lost_when_a_close_cuts_that_turn(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c2")
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 2)
    _open(log, state, "c1")
    chat_events.on_frame(state, "tool_call", {"slot": "c1", "tool_call_id": "t1"})
    await _settle(state)
    assert _brief(log, "c1") == [("tool.called", {"turn": 2, "tool_call_id": "t1"})]
    world.slots.pop("c1")
    chat_events.turn_ended(state, slot, 2, "cancelled", replied=False)
    world.slots["c1"] = slot
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 1, 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("written", [False, True])
async def test_shutdown_retires_chat_markers_only_after_a_successful_drain(
    client, log, monkeypatch, written
) -> None:
    from kiro_crew.dashboard import crew_api_events

    chat = _chat("c1")
    log.create(chat)
    monkeypatch.setattr(records, "_gateway", log)
    drained = []

    async def drain():
        assert log.closed
        assert log._open_path(chat).exists()
        drained.append(True)
        return written

    with monkeypatch.context() as patch:
        patch.setattr(turn_events, "drain_chat_turn_writes", drain)
        patch.setattr(turn_events, "lose_missed_grant_lines", lambda: True)
        patch.setattr(list_events, "save_book", lambda _state: True)
        await crew_api_events.close_event_waits(client.app)
    assert drained == [True]
    assert log._open_path(chat).exists() is not written
    fresh = ChatLog(directory=log.directory)
    if written:
        assert fresh.events_after(chat, 0, 100)["latest_seq"] == 0
    else:
        with pytest.raises(Resync):
            fresh.events_after(chat, 0, 100)


@pytest.mark.asyncio
async def test_a_clean_shutdown_keeps_the_marker_of_a_turn_that_has_not_ended(log) -> None:
    world, state = _served(_row("c1", 1), _row("c2", 2))
    _open(log, state, "c1")
    _open(log, state, "c2")
    chat_events.turn_started(state, world.slots["c1"], 4)
    await _settle(state)
    assert chat_events.unfinished_chats() == {_chat("c1")}
    log.closed_cleanly(chat_events.unfinished_chats())
    fresh = ChatLog(directory=log.directory)
    with pytest.raises(Resync):
        fresh.events_after(_chat("c1"), 1, 100)
    assert fresh.events_after(_chat("c2"), 0, 100)["latest_seq"] == 0


@pytest.mark.asyncio
async def test_a_turn_that_ends_after_shutdown_began_keeps_its_marker(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 4)
    await _settle(state)
    list_events.stop(state)
    chat_events.turn_ended(state, slot, 4, "completed", replied=False)
    await _settle(state)
    assert _chat("c1") in chat_events.unfinished_chats(state)
    log.closed_cleanly(chat_events.unfinished_chats(state))
    with pytest.raises(Resync):
        ChatLog(directory=log.directory).events_after(_chat("c1"), 1, 100)


@pytest.mark.asyncio
async def test_a_stream_opened_mid_turn_keeps_its_marker_through_shutdown(log) -> None:
    world, state = _served(_row("c1", 1))
    slot = world.slots["c1"]
    chat_events.turn_started(state, slot, 4)
    await _settle(state)
    _open(log, state, "c1")
    assert _chat("c1") in chat_events.unfinished_chats(state)
    log.closed_cleanly(chat_events.unfinished_chats(state))
    with pytest.raises(Resync):
        ChatLog(directory=log.directory).events_after(_chat("c1"), 0, 100)


@pytest.mark.asyncio
async def test_the_shutdown_step_ends_a_wait_on_a_chat_stream(log, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_event_records as records_mod

    monkeypatch.setattr(records_mod, "_gateway", log)
    heard = log.listen(_chat("c1"))
    chat_events.close_streams()
    await await_until(heard)
    assert log.closed


# -- the record --------------------------------------------------------------------


def test_a_line_with_body_text_is_refused_and_not_written(log) -> None:
    log.create(_chat("c1"))
    assert not log.put(_chat("c1"), "tool.called", turn=1, tool_call_id="t", input=PLANTED)
    assert not log.put(_chat("c1"), "turn.started", turn="1")
    assert not log.put(_chat("c1"), "chat.updated", turn=1)
    assert log.events_after(_chat("c1"), 0, 10)["events"] == []


def test_a_chat_with_no_stream_file_gets_no_event(log) -> None:
    assert not log.put(_chat("c1"), "turn.started", turn=1)
    assert log.chats() == set()


def test_a_stored_line_that_names_a_conversation_is_not_believed(log) -> None:
    log.create(_chat("c1"))
    path = log.directory / (_chat("c1") + ".jsonl")
    line = {
        "seq": 1,
        "event_id": "evt_1",
        "type": "turn.started",
        "conversation": "conv_" + "1" * 32,
        "response": None,
        "created_at": 1,
        "data": {"turn": 1},
    }
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    log._ends.clear()
    with pytest.raises(Resync):
        log.events_after(_chat("c1"), 0, 10)


# -- every way in, from the code ---------------------------------------------------


def _calls(name: str) -> set[tuple[str, str]]:
    """(file, enclosing function) of every call of *name* under ``dashboard/``."""
    found: set[tuple[str, str]] = set()
    for path in sorted((SRC / "dashboard").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for outer in ast.walk(tree):
            if not isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(outer):
                if isinstance(node, ast.Call):
                    func = node.func
                    called = (
                        func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                    )
                    if called == name:
                        found.add((path.relative_to(SRC).as_posix(), outer.name))
    return found


#: Every function that starts a turn with ``_run_chat``, and what the chat's stream
#: sends for it. All pass ``_turn_dispatch_gates``, which writes ``turn.started`` once
#: the turn reaches the agent; ``chat.turn.completed``'s seam writes the end. A turn of
#: a chat the list leaves out (a Crew API turn, a wake) sends nothing.
TURN_STARTS = {
    ("dashboard/chat_api/chat_send.py", "_api_chat_send"): "send",
    ("dashboard/chat_turn/queue_drain.py", "_start_next_queued_turn"): "queued send or batch",
    ("dashboard/chat_turn/queue_cycle.py", "_run_pending_synthesis"): "sub-agent synthesis",
    ("dashboard/session_deliver.py", "_deliver_peer"): "inject on an idle chat",
    ("dashboard/session_deliver.py", "_run_peer_chat"): "inject on an idle chat",
    ("dashboard/chat_turn/agent_started.py", "_spawn_agent_turn"): "agent-started turn, nudge",
    ("dashboard/chat_regenerate.py", "api_chat_slot_regenerate"): "regenerate",
    ("dashboard/chat_regenerate.py", "api_chat_slot_edit_resend"): "edit and resend",
    ("dashboard/chat_regenerate.py", "_edit_resend_dispatch"): "edit and resend",
    ("dashboard/chat_rewind.py", "api_chat_slot_rewind"): "rewind",
    ("dashboard/chat_rewind.py", "_rewind_dispatch"): "rewind",
    ("dashboard/chat_turn/slash_commands.py", "_turn_slash_gate"): "slash command",
    ("dashboard/handlers/taskrunner.py", "api_taskrunner_to_chat"): "task to chat",
    ("dashboard/mate_welcome.py", "dispatch_hidden_turn"): "Bot welcome",
    ("dashboard/crew_api_responses.py", "_run"): "unlisted: Crew API turn",
    ("dashboard/crew_api_responses.py", "_start_nudge"): "unlisted: Crew API json_schema retry",
    ("dashboard/crew_api_schedule_runs.py", "_turn"): "unlisted: Crew API schedule run",
    ("dashboard/crew_api_bot_wake.py", "_run_turn"): "unlisted: bot wake",
    ("dashboard/openai_compat.py", "api_completions"): "unlisted: chat completions turn",
}


def test_every_way_a_turn_starts_is_decided() -> None:
    assert _calls("_run_chat") == set(TURN_STARTS), "a new way to start a turn: decide it"


@pytest.mark.asyncio
async def test_a_turn_reports_its_start_and_its_end_once_each(monkeypatch) -> None:
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent

    seen: list[tuple[str, int]] = []
    monkeypatch.setattr(
        chat_events, "turn_started", lambda _state, _slot, turn: seen.append(("start", turn))
    )
    monkeypatch.setattr(
        chat_events,
        "turn_ended",
        lambda _state, _slot, turn, _result, *, replied: seen.append(("end", turn)),
    )
    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="hello"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )
    assert [kind for kind, _ in seen] == ["start", "end"]
    assert seen[0][1] == seen[1][1]


#: Every call that sends one of the frames the stream reads, by how it is sent. Only
#: ``broadcast_ws`` passes :func:`crew_api_chat_events.on_frame`.
NOT_COVERED: dict[tuple[str, str], str] = {
    ("acp/prompt_blocks.py", "tool_result"): "a content block type it reads, not a frame",
    ("connected_computers/mcp_filter.py", "tool_call"): "a refusal's kind, not a frame",
}


@pytest.mark.xdist_group(name="tree_scan_test_crew_api_chat_events")
def test_every_sender_of_a_read_frame_goes_through_broadcast_ws() -> None:
    senders: set[tuple[str, str, str]] = set()
    # A frame sent to one tab is built as a message dict; none of these is. A tab
    # that reconnects reads the chat's rows, not these frames again.
    single: set[str] = set()
    # Each file is parsed and walked once for both checks, with the coverage tracer
    # off: the scan calls no kiro_crew code, so no measured line is lost.
    with untraced():
        for path in sorted(SRC.rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and first.value in chat_events.FRAMES:
                        func = node.func
                        how = (
                            func.attr
                            if isinstance(func, ast.Attribute)
                            else getattr(func, "id", "")
                        )
                        senders.add((rel, first.value, how))
                elif isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values):
                        if (
                            isinstance(key, ast.Constant)
                            and key.value == "type"
                            and isinstance(value, ast.Constant)
                            and value.value in chat_events.FRAMES
                        ):
                            single.add(rel)
    assert senders, "no sender found: the walk is broken"
    bypassing = {
        (file, frame)
        for file, frame, how in senders
        if how != "broadcast_ws" and (file, frame) not in NOT_COVERED
    }
    assert bypassing == set(), "a frame the stream reads is sent past broadcast_ws"
    assert single == set()


def test_the_broadcast_hands_each_frame_to_the_stream() -> None:
    source = (SRC / "dashboard/state_parts/slots_push.py").read_text(encoding="utf-8")
    body = source.split("def broadcast_ws(self: DashboardState", 1)[1].split("\ndef ", 1)[0]
    assert "crew_api_chat_events.on_frame(self, msg_type, data)" in body


# -- the route ---------------------------------------------------------------------


client = _responses_client  # the route fixture of the POST /v1/responses tests


@pytest.fixture
def listed_world(client, log, monkeypatch) -> _World:
    world = _World(_row("c1", 1), _row("c2", 2, memory_mode="incognito"))
    monkeypatch.setattr(client.state, "_slots", world.slots, raising=False)
    monkeypatch.setattr(
        client.state, "serialize_slots", lambda: [dict(r) for r in world.rows], raising=False
    )
    return world


async def _get(client, headers: dict[str, str] | None = None, **query: Any):
    response = await client.get(
        "/v1/crew/events",
        params={name: str(value) for name, value in query.items()},
        headers=AS_OWNER if headers is None else headers,
    )
    return response, await response.json()


@pytest.mark.asyncio
async def test_the_first_open_starts_an_empty_stream(client, log, listed_world) -> None:
    response, body = await _get(client, chat=_chat("c1"))
    assert response.status == 200, body
    assert body == {"events": [], "latest_seq": 0, "oldest_seq": 0, "has_more": False}
    assert log.chats() == {_chat("c1")}


@pytest.mark.asyncio
async def test_a_cursor_from_before_the_stream_started_is_410(client, log, listed_world) -> None:
    response, body = await _get(client, chat=_chat("c1"), since=5)
    assert response.status == 410, body
    assert body["error"]["code"] == "resync_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["unknown", "unlisted", "malformed"])
async def test_an_unknown_and_an_unlisted_chat_get_one_answer(
    client, log, listed_world, which
) -> None:
    chat = {"unknown": "chat_" + "f" * 32, "unlisted": _chat("c2"), "malformed": "c1"}[which]
    response, body = await _get(client, chat=chat)
    assert response.status == 404, body
    assert body["error"]["code"] == "not_found"
    assert log.chats() == set()


@pytest.mark.asyncio
async def test_an_app_credential_is_refused_whatever_it_holds(client, log, listed_world) -> None:
    response, body = await _get(client, headers=CALLERS[0], chat=_chat("c1"))
    assert response.status == 403, body
    assert body["error"]["code"] == "owner_only"
    assert log.chats() == set()


@pytest.mark.asyncio
async def test_a_chat_and_a_conversation_together_are_400(client, log, listed_world) -> None:
    response, body = await _get(client, chat=_chat("c1"), conversation="conv_" + "1" * 32)
    assert response.status == 400, body
    assert log.chats() == set()


@pytest.mark.asyncio
async def test_an_empty_chat_stream_ends_when_the_chat_leaves_the_list(
    client, log, listed_world
) -> None:
    response = await client.get(
        "/v1/crew/events",
        params={"chat": _chat("c1")},
        headers={**AS_OWNER, "Accept": "text/event-stream"},
    )
    assert response.status == 200, await response.text()
    first = await finished(response.content.readuntil(b"\n\n"), what="the start frame")
    assert first == b"id: 0\n\n", first
    await asyncio.to_thread(chat_events.closed, _chat("c1"), client.state)
    rest = await finished(response.content.read(), what="the end of the stream")
    assert rest == b"", rest


@pytest.mark.asyncio
async def test_a_close_while_the_stream_starts_leaves_no_stream(
    client, log, listed_world, monkeypatch
) -> None:
    create = log.create

    def create_while_closing(chat: str) -> None:
        # The close takes the chat out of the slots and its list compare runs first.
        listed_world.drop("c1")
        create(chat)

    monkeypatch.setattr(log, "create", create_while_closing)
    response, body = await _get(client, chat=_chat("c1"))
    assert response.status == 404, body
    assert log.chats() == set()


def test_a_loss_after_the_close_leaves_no_marker(log) -> None:
    log.create(_chat("c1"))
    log.remove(_chat("c1"))
    log.lost(_chat("c1"))
    assert log.chats() == set()
    log.create(_chat("c1"))
    # The reopened stream starts with the close's gap line, 1; a broken one adds gap 2.
    assert log.page(_chat("c1"), 1, 10) == {
        "events": [],
        "latest_seq": 1,
        "oldest_seq": 1,
        "has_more": False,
    }


def test_a_close_cannot_come_between_finding_the_stream_and_reading_it(log, monkeypatch):
    chat = _chat("c1")
    log.create(chat)
    assert log.put(chat, records.TURN_STARTED, turn=1)
    assert log.put(chat, records.TURN_COMPLETED, turn=1, result="completed")
    present = log._stream_present
    closed: list[bool] = []

    def close_unless_held(key: str) -> None:
        # A close takes RETENTION_LOCK, so it runs here only while the reader holds none.
        if not RETENTION_LOCK.acquire(blocking=False):
            closed.append(False)
            return
        try:
            log.remove(key)
        finally:
            RETENTION_LOCK.release()
        closed.append(True)

    def present_then_close(key: str) -> bool:
        found = present(key)
        thread = threading.Thread(target=close_unless_held, args=(key,))
        thread.start()
        thread.join()
        return found

    monkeypatch.setattr(log, "_stream_present", present_then_close)
    try:
        page = log.page(chat, 1, 10)
        outcome = None if page is None else [e["type"] for e in page["events"]]
    except Resync:
        outcome = "resync"
    monkeypatch.setattr(log, "_stream_present", present)
    assert closed == [False]
    assert outcome == [records.TURN_COMPLETED]
    log.remove(chat)
    assert log.page(chat, 2, 10) is None


def test_a_reopened_stream_keeps_its_marker_until_clean_shutdown(log) -> None:
    chat = _chat("c1")
    log.create(chat)
    assert log.put(chat, records.TURN_STARTED, turn=1)
    log.remove(chat)
    log.lost(chat)
    log.create(chat)
    assert log.put(chat, records.TURN_STARTED, turn=2)
    assert log.put(chat, records.TURN_COMPLETED, turn=2, result="completed")
    assert log._open_path(chat).exists()
    log.closed_cleanly()
    assert not log._open_path(chat).exists()
    # The reopened stream starts at gap 2, above the closed stream's newest number.
    assert ChatLog(directory=log.directory).events_after(chat, 2, 100)["latest_seq"] == 4


@pytest.mark.asyncio
async def test_a_cursor_kept_from_before_a_close_is_410_once_the_chat_reopens(log) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.turn_started(state, world.slots["c1"], 1)
    chat_events.turn_ended(state, world.slots["c1"], 1, "completed", replied=True)
    await _settle(state)
    chat = _chat("c1")
    kept = log.page(chat, None, 10)["latest_seq"]
    assert kept == 3
    chat_events.closed(chat, state)
    assert log.chats() == set()
    # Opened again from History, after a restart: the same id, and a new stream.
    reopened = ChatLog(directory=log.directory)
    reopened.create(chat)
    start = reopened.page(chat, None, 10)["latest_seq"]
    for turn in (2, 3):
        assert reopened.put(chat, records.TURN_STARTED, turn=turn)
        assert reopened.put(chat, records.TURN_COMPLETED, turn=turn, result="completed")
    with pytest.raises(Resync):
        reopened.page(chat, kept, 10)
    assert [e["type"] for e in reopened.page(chat, start, 10)["events"]] == [
        records.TURN_STARTED,
        records.TURN_COMPLETED,
    ] * 2


def test_a_cursor_from_an_empty_stream_is_410_once_the_chat_reopens(log) -> None:
    _world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat = _chat("c1")
    assert log.page(chat, None, 10)["latest_seq"] == 0
    chat_events.closed(chat, state)
    assert log.chats() == set()
    # Opened again from History, after a restart; a turn runs before the reader is back.
    reopened = ChatLog(directory=log.directory)
    reopened.create(chat)
    start = reopened.page(chat, None, 10)["latest_seq"]
    assert reopened.put(chat, records.TURN_STARTED, turn=2)
    assert reopened.put(chat, records.TURN_COMPLETED, turn=2, result="completed")
    with pytest.raises(Resync):
        reopened.page(chat, 0, 10)
    assert [e["type"] for e in reopened.page(chat, start, 10)["events"]] == [
        records.TURN_STARTED,
        records.TURN_COMPLETED,
    ]


@pytest.mark.asyncio
async def test_a_close_that_cannot_write_its_gap_line_leaves_the_kept_stream_broken(
    log, monkeypatch
) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.turn_started(state, world.slots["c1"], 1)
    chat_events.turn_ended(state, world.slots["c1"], 1, "completed", replied=True)
    await _settle(state)
    chat = _chat("c1")
    kept = log.page(chat, None, 10)["latest_seq"]
    assert kept == 3
    write = log._write

    def no_gap_line(path, text):
        if path == log._closed_path(chat):
            raise OSError(errno.ENOSPC, "no space left on the device")
        write(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(log, "_write", no_gap_line)
        chat_events.closed(chat, state)
    assert chat in log.chats()
    # Opened again from History in the same process: the kept stream is read on.
    log.create(chat)
    with pytest.raises(Resync):
        log.page(chat, kept, 10)


@pytest.mark.asyncio
async def test_a_reopen_that_cannot_remove_the_gap_line_file_still_opens_the_stream(
    log, monkeypatch, caplog
) -> None:
    world, state = _served(_row("c1", 1))
    _open(log, state, "c1")
    chat_events.turn_started(state, world.slots["c1"], 1)
    chat_events.turn_ended(state, world.slots["c1"], 1, "completed", replied=True)
    await _settle(state)
    chat = _chat("c1")
    kept = log.page(chat, None, 10)["latest_seq"]
    assert kept == 3
    chat_events.closed(chat, state)
    assert log.chats() == set()
    unlink = Path.unlink

    def held_open(path, *args, **kwargs):
        # Windows: another process holds the file open without delete sharing.
        if path == log._closed_path(chat):
            raise PermissionError(errno.EACCES, "private gap line details")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held_open)
        # Opened again from History, as the route does.
        _open(log, state, "c1")
    assert log._open_path(chat).exists()
    assert log._closed_path(chat).exists()
    assert log.chats() == {chat}
    assert "PermissionError" in caplog.text
    assert "private gap line details" not in caplog.text
    start = log.page(chat, None, 10)["latest_seq"]
    assert start == kept + 1
    chat_events.turn_started(state, world.slots["c1"], 2)
    chat_events.turn_ended(state, world.slots["c1"], 2, "completed", replied=True)
    await _settle(state)
    with pytest.raises(Resync):
        log.page(chat, kept, 10)
    assert [e["type"] for e in log.page(chat, start, 10)["events"]] == [
        records.TURN_STARTED,
        records.MESSAGE_CREATED,
        records.TURN_COMPLETED,
    ]

"""The schedule tools' gateway leg, ``POST /api/automation``, and the receiver's closed-chat
and late-turn paths.

The route runs as aiohttp runs it, over a mocked request; the chat and its wake-ups are
recorders, so what is checked is what the route decides and answers.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from member_memory_helpers import make_request

from kiro_crew.channel_host import chat_gone, inbox_worker, wake_receiver, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.handlers import automation as handler
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
SESSION = "dashboard:tab-1"
EVENTS_OFF = "MCP event subscriptions are off on this Kiro Crew."


class Wakes:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail: Exception | None = None
        self.rows: list[dict[str, Any]] = []

    async def schedule(
        self, chat: Any, text: str, when: Any, *, follows: bool, lends: Any, agents_of: Any
    ) -> dict:
        if self.fail:
            raise self.fail
        self.calls.append(("schedule", (text, when, follows)))
        self.lends = lends
        return {"id": "j1", "next": time.time() + 60}

    async def list(self, chat: Any) -> list[dict[str, Any]]:
        return self.rows

    async def cancel(self, chat: Any, job_id: str) -> bool:
        self.calls.append(("cancel", job_id))
        return job_id == "j1"

    def idle_every(self, job_id: str | None) -> int | None:
        return None  # no quiet-time schedule here


class _Port:
    """An inbox store that takes every send under one address and one delivery id."""

    def __init__(self, address: str, delivery_id: str) -> None:
        self.address, self.delivery_id = address, delivery_id

    def ensure(self, *, key: str) -> dict[str, str]:
        return {"address": self.address, "key": key}

    def send(self, *, address: str, event: dict[str, Any]) -> dict[str, str]:
        return {"delivery_id": self.delivery_id}


def _state(wakes: Any, *, running: bool = True) -> Any:
    loop = asyncio.get_event_loop()
    turn = loop.create_future()
    slot = SimpleNamespace(key="tab-1", linked_session_key="", turn_running=running, task=turn)
    slots = {"tab-1": slot}
    return SimpleNamespace(_slots=slots, get_slot=slots.get, _wakes=wakes)


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"its_call": True}

    async def its_call(state: Any, key: str, tool: str, args: Any, **kw: Any) -> bool:
        seen["checked"] = (tool, args)
        seen["request_id"] = kw.get("request_id")
        return seen["its_call"]

    async def conversation(state: Any, slot: Any, op: object) -> Any:
        return seen.get("chat", CHAT)

    monkeypatch.setattr(handler, "_is_its_call", its_call)
    monkeypatch.setattr(handler, "_conversation", conversation)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: True)
    return seen


async def _call(state: Any, body: Any, *, attested: bool = True) -> tuple[int, Any]:
    request = make_request(
        state, "/api/automation", body=body, internal=True, session=SESSION, attested=attested
    )
    answer = await handler.api_automation(request)
    return answer.status, json.loads(answer.body)


@pytest.mark.asyncio
async def test_a_turn_that_changes_while_its_schedule_is_made_lends_no_right(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = Wakes()
    state = _state(wakes)
    await _call(
        state, {"op": "schedule", "tool": "schedule", "args": {"text": "x", "in_seconds": 60}}
    )
    assert wakes.lends() is True
    with monkeypatch.context() as steered:
        steered.setattr(wake_rights, "setter_follows", lambda slot: False)
        assert wakes.lends() is False
    state._slots["tab-1"].task = object()  # another turn, with the same rights
    assert wakes.lends() is False


@pytest.mark.asyncio
async def test_an_unattested_caller_is_refused(setup: Any) -> None:
    status, body = await _call(_state(Wakes()), {"op": "list"}, attested=False)
    assert status == 403 and body["code"] == "session_unattested"


@pytest.mark.asyncio
async def test_off_and_no_running_turn_are_said(setup: Any) -> None:
    assert (await _call(_state(None), {"op": "list"}))[1]["text"] == handler._OFF
    assert (await _call(_state(Wakes(), running=False), {"op": "list"}))[1]["text"] == (
        handler._NO_CHAT
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "args", "said"),
    [
        ("list", {}, handler._OFF),
        ("schedule", {"text": "x", "in_seconds": 60}, handler._OFF),
        ("cancel", {"id": "abc"}, handler._OFF),
        ("list", {"kind": "subscriptions"}, EVENTS_OFF),
        ("list", {"kind": "sources"}, EVENTS_OFF),
        ("list", {"kind": "event", "server": "s", "event": "e"}, EVENTS_OFF),
        ("subscribe", {"server": "s", "event": "e", "text": "t"}, EVENTS_OFF),
        ("cancel", {"id": "evs_1"}, EVENTS_OFF),
    ],
)
async def test_with_no_chat_inbox_each_call_says_which_is_off(
    setup: Any, op: str, args: dict[str, Any], said: str
) -> None:
    """No chat inbox started (``default_store.inbox`` said no): a schedule call says
    schedules are off, and an MCP event call says MCP event subscriptions are off."""
    assert (await _call(_state(None), {"op": op, "args": args}))[1]["text"] == said


@pytest.mark.asyncio
async def test_a_schedule_is_set_from_the_checked_copy(setup: Any) -> None:
    wakes = Wakes()
    args = {"text": "check", "cron": "0 9 * * *", "timezone": "Asia/Tokyo"}
    call = {"op": "schedule", "tool": "schedule", "args": args, "tool_call_id": "toolu_1"}
    _, body = await _call(_state(wakes), call)
    assert body["text"].startswith("Set.") and "j1" in body["text"]
    assert setup["checked"] == ("schedule", args)
    # The harness id the call came under is the one its open frame is matched on.
    assert setup["request_id"] == "toolu_1"
    assert wakes.calls == [
        ("schedule", ("check", {"cron_expr": "0 9 * * *", "timezone": "Asia/Tokyo"}, True))
    ]


@pytest.mark.asyncio
async def test_only_a_quiet_time_answer_says_that_it_repeats(setup: Any) -> None:
    async def said(rule: dict[str, int]) -> str:
        args = {"text": "check", **rule}
        call = {"op": "schedule", "tool": "schedule", "args": args}
        return (await _call(_state(Wakes()), call))[1]["text"]

    quiet = await said({"idle_seconds": 60})
    assert "it repeats: again 60 s after each wake-up's turn ends" in quiet
    assert "at most 24 times and within 4 hours" in quiet and "use in_seconds" in quiet
    assert "repeats" not in await said({"in_seconds": 60})
    assert "wakes once" in await said({"idle_seconds": 7200})
    assert "it repeats" in await said({"idle_seconds": 7199})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("when", "end"),
    [
        ({"in_seconds": 60}, ""),
        ({"cron": "0 9 * * *"}, "It repeats with no end date."),
        ({"cron": "0 9 1-20 1 *"}, "It comes back in later years with no end date."),
    ],
)
async def test_the_answer_names_cancel_and_how_a_rule_ends(
    setup: Any, when: dict[str, Any], end: str
) -> None:
    args = {"text": "check", **when}
    _, body = await _call(_state(Wakes()), {"op": "schedule", "tool": "schedule", "args": args})
    assert "kirocrew-core's cancel tool" in body["text"]
    assert end in body["text"]
    assert ("no end date" in body["text"]) is bool(end)


@pytest.mark.asyncio
async def test_a_rule_that_never_comes_is_not_said_to_repeat(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def schedule(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"id": "j1", "next": None}

    wakes = Wakes()
    monkeypatch.setattr(wakes, "schedule", schedule)
    args = {"text": "check", "cron": "0 9 30 2 *"}
    _, body = await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert "never (check the time rule)" in body["text"] and "cancel tool" in body["text"]
    assert "no end date" not in body["text"] and "also schedule" not in body["text"]


@pytest.mark.asyncio
async def test_a_call_the_turn_did_not_make_sets_an_untrusted_schedule(setup: Any) -> None:
    setup["its_call"] = False
    wakes = Wakes()
    args = {"text": "check", "in_seconds": 60}
    await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert wakes.calls[0][1][2] is False
    wakes.calls.clear()
    setup["its_call"] = True
    await _call(_state(wakes), {"op": "schedule", "tool": "other", "args": args})
    assert wakes.calls[0][1][2] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args, said",
    [
        ({"text": "  "}, "text must say"),
        ({"text": "x" * 2001, "in_seconds": 60}, "2000 characters"),
        ({"text": "x"}, "Give one of"),
        ({"text": "x", "cron": " "}, "five fields"),
        ({"text": "x", "cron": "0 9 * * *", "timezone": 5}, "IANA"),
        ({"text": "x", "in_seconds": "60"}, "whole number"),
        ({"text": "x", "at": "soon"}, "such as"),
    ],
)
async def test_a_wrong_call_is_answered_and_sets_nothing(
    setup: Any, args: dict[str, Any], said: str
) -> None:
    wakes = Wakes()
    _, body = await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert said in body["text"] and wakes.calls == []


@pytest.mark.asyncio
async def test_an_unsaved_chat_and_a_refused_rule_are_said(setup: Any) -> None:
    wakes = Wakes()
    args = {"text": "x", "in_seconds": 60}
    setup["chat"] = None
    _, body = await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert body["text"] == handler._NOT_SAVED
    setup["chat"] = CHAT
    wakes.fail = ValueError("This chat has 20 schedules already.")
    _, body = await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert body["text"].startswith("Not set: This chat has 20")
    wakes.fail = Fault("full")
    _, body = await _call(_state(wakes), {"op": "schedule", "tool": "schedule", "args": args})
    assert "no clear answer (full)" in body["text"]


@pytest.mark.asyncio
async def test_list_cancel_and_an_unknown_op(setup: Any) -> None:
    wakes = Wakes()
    state = _state(wakes)
    assert (await _call(state, {"op": "list", "args": {}}))[1]["text"] == (
        "No schedule wakes this chat."
    )
    wakes.rows = [
        {"id": "j1", "next": 1_800_000_000.0, "when": "at 09:00", "text": "check\nthe build"},
        {"id": "j2", "next": None, "when": "once", "text": "done"},
    ]
    listed = (await _call(state, {"op": "list", "args": {}}))[1]["text"]
    assert "- j1 (at 09:00), next 2027-01-15" in listed and "check the build" in listed
    assert "next not again" in listed
    assert (await _call(state, {"op": "cancel", "args": {"id": "j1"}}))[1]["text"].startswith(
        "Cancelled."
    )
    assert (
        "No such schedule" in (await _call(state, {"op": "cancel", "args": {"id": "x"}}))[1]["text"]
    )
    assert "op must be" in (await _call(state, {"op": "other", "args": {}}))[1]["text"]


@pytest.mark.asyncio
async def test_the_running_turn_must_have_made_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    taken: list[Any] = []

    def take(
        provider: Any, tool: str, args: Any, *, exact: bool = False, request_id: str = ""
    ) -> bool:
        taken.append((tool, args, exact, request_id))
        return len(taken) > 1

    monkeypatch.setattr("kiro_crew.agent_sdk.open_calls.take_open_call", take)
    monkeypatch.setattr(handler, "_OPEN_CALL_LOOKS", 3)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key: None))
    assert await handler._is_its_call(
        state, SESSION, "schedule", {"text": "x"}, request_id="toolu_1"
    )
    assert taken[0] == ("schedule", {"text": "x"}, True, "toolu_1")
    # An id that is not a string names no call.
    taken.clear()
    assert await handler._is_its_call(state, SESSION, "schedule", {"text": "x"}, request_id=7)
    assert taken[0][3] == ""
    monkeypatch.setattr(handler, "_OPEN_CALL_LOOKS", 1)
    taken.clear()
    monkeypatch.setattr("kiro_crew.agent_sdk.open_calls.take_open_call", lambda *a, **k: False)
    assert not await handler._is_its_call(state, SESSION, "schedule", {"text": "x"})


@pytest.mark.asyncio
async def test_an_unsaved_chat_is_saved_before_its_first_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[Any] = []
    answers = iter([None, CHAT])

    async def save(state: Any, slot: Any, **kw: Any) -> None:
        saved.append(slot)

    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", save)
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: next(answers))
    slot = SimpleNamespace(key="tab-1")
    assert await handler._conversation(object(), slot, "schedule") == CHAT
    assert saved == [slot]


def test_only_one_running_tab_is_the_caller() -> None:
    one = SimpleNamespace(key="a", linked_session_key="", turn_running=True)
    two = SimpleNamespace(key="a", linked_session_key="", turn_running=True)
    state = SimpleNamespace(_slots={"a": one})
    assert handler._calling_slot(state, "dashboard:a") is one
    state._slots["b"] = two
    assert handler._calling_slot(state, "dashboard:a") is None


# ── The receiver: a closed chat, a gone chat, a late turn ──


def _orch(state: Any) -> Any:
    return SimpleNamespace(dashboard_state=state)


@pytest.mark.asyncio
async def test_a_closed_chat_is_told_once_and_a_gone_chat_drops_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    notes: list[Any] = []
    bell = SimpleNamespace(push=notes.append)
    state = SimpleNamespace(get_slot=lambda key: None, notification_bus=bell)

    async def closed(*a: Any, **k: Any) -> NotNow:
        return NotNow(inbox_worker.NOT_OPEN)

    monkeypatch.setattr(inbox_worker, "_receive", closed)
    monkeypatch.setattr(wake_rights, "event_follows", lambda inbox, event: None)
    gone = {"value": False}
    monkeypatch.setattr(chat_gone, "is_gone", lambda state, chat, late: gone["value"])
    wakes = build(_orch(state), {"path": "w.db", "account": "a"})
    event = {"id": "sch_j_60", "type": "kiro.schedule.due", "data": {"text": "x", "due": 60.0}}
    # The fire's own send, as ``_fire`` makes it: an unsigned row settles only the send the
    # store answered with its inbox and delivery id.
    setattr(wakes, "_port", _Port("addr", "d1"))
    monkeypatch.setattr(wakes.reader, "watch", lambda *_a: None)
    reported: list[tuple[str, dict[str, Any]]] = []

    async def report(row_id: str, outcome: dict[str, Any]) -> None:
        reported.append((row_id, outcome))

    monkeypatch.setattr(wakes.reader._owed, "_report", report)
    assert await wakes.send(CHAT, event) == "d1"
    message = Message("d1", "crew", event)
    first = await wakes.reader._receive(CHAT, message, audited={}, address="addr")
    again = await wakes.reader._receive(CHAT, message, audited={}, address="addr")
    assert isinstance(first, NotNow) and isinstance(again, NotNow) and len(notes) == 1
    gone["value"] = True
    assert await wakes.reader._receive(CHAT, message, audited={}, address="addr") is None
    # Unsigned: settled by the delivery id the store answered its send with.
    await async_wait_until(lambda: reported == [("d1", {"error": "the chat is gone"})])


@pytest.mark.asyncio
async def test_a_fire_waits_for_the_turn_the_chat_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    loop = asyncio.get_running_loop()
    turn = loop.create_future()
    slot = SimpleNamespace(task=turn, turn_running=True)
    state = SimpleNamespace(get_slot=lambda key: slot)
    wakes = build(_orch(state), {"path": "w.db", "account": "a"})
    reported: list[str] = []

    async def report(row_id: str, _outcome: dict[str, Any]) -> None:
        reported.append(row_id)

    monkeypatch.setattr(wakes.reader._owed, "_report", report)
    event = {"id": "sch_j_60", "type": "kiro.schedule.due", "data": {}}
    await wakes.reader._settle(CHAT, "sch_j_60", event, signed=True, turn=True)
    await asyncio.sleep(0)
    assert reported == []  # its turn still runs
    turn.set_result(None)
    await async_wait_until(lambda: reported == ["sch_j_60"])
    await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_cancels_the_readers_and_its_own_tasks_in_one_step() -> None:
    """Every task a stop ends is cancelled before any of them runs again: the end task sees
    the reader already cancelled, as one list of tasks did before the reader moved out."""
    wakes = build(
        _orch(SimpleNamespace(get_slot=lambda key: None)), {"path": "w.db", "account": "a"}
    )
    started = asyncio.Event()
    saw: dict[str, int] = {}

    async def hold() -> None:
        started.set()
        await asyncio.Event().wait()

    reader_task = asyncio.create_task(hold())
    wakes.reader._tasks[CHAT] = reader_task

    async def end() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            saw["reader"] = reader_task.cancelling()
            raise

    end_task = asyncio.create_task(end())
    wakes._ends.add(end_task)
    await started.wait()
    await asyncio.wait_for(wakes.stop(), default_timeout())
    assert reader_task.cancelled() and end_task.cancelled()
    assert saw == {"reader": 1}


class _Log:
    def __init__(self, found: dict[str, Any], readable: bool = True) -> None:
        self.found, self.readable = found, readable
        self.root = Path("/nonexistent-kc-test")

    def get_metadata_status(self, name: str) -> tuple[dict[str, Any], bool]:
        return self.found.get(name, {}), self.readable

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.jsonl"


def test_a_chat_is_gone_only_when_surely_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence._transcripts_may_be_remote_only", lambda: False
    )
    log = _Log({})
    log.root = tmp_path
    (tmp_path / "other.jsonl").write_text("{}\n")
    state = SimpleNamespace(conversation_log=log)
    assert not chat_gone.is_gone(SimpleNamespace(conversation_log=None), CHAT, 10**6)
    assert not chat_gone.is_gone(state, CHAT, 10)  # not long enough yet
    assert chat_gone.is_gone(state, CHAT, 10**6)  # transcript gone, others are there
    log.found = {CHAT.history: {"created_at": CHAT.born}}
    assert not chat_gone.is_gone(state, CHAT, 10**6)  # still the same chat
    log.found = {CHAT.history: {"created_at": "another beginning"}}
    assert chat_gone.is_gone(state, CHAT, 0)  # another chat took its name
    log.found, log.readable = {}, False
    assert not chat_gone.is_gone(state, CHAT, 10**6)  # cannot be read: kept
    (tmp_path / f"{CHAT.history}.jsonl").write_text("{}\n")
    assert not chat_gone.was_deleted(state, CHAT.history)


@pytest.mark.asyncio
async def test_a_start_that_fails_switches_schedules_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)

    async def broken(self: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(ChatWakes, "start", broken)
    orch = _orch(SimpleNamespace())
    with caplog.at_level("WARNING", logger="kiro_crew.channel_host.wake_receiver"):
        await wake_receiver.start_chat_wakes(orch, {"path": "w.db", "account": "a"})
    assert not hasattr(orch, "_wakes") and "OSError" in caplog.text

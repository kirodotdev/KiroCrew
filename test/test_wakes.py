"""The wakes of a chat: set, wait, come once. Real store, chat, save and signature."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import test_trust_yolo_rule_table as rule_table
from acp_tool_silence_helpers import _tool_call, _Turn, _update, install_tick_clock
from test_inbox_worker import ID_META, KEY, Crew
from test_trust_yolo_rule_table import Kind, _complete_event, chat_of
from test_wake_rights import DELIVERED

from kiro_crew.acp import liveness_tool_state
from kiro_crew.acp.liveness_tool_state import InFlightToolTracker, ToolCallState
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.open_calls import take_open_call
from kiro_crew.channel_host import deliver, inbox_worker, wake_rights, wakes
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_persistence, chat_runner
from kiro_crew.dashboard.handlers import wakes as route
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_core import _validate_args
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message
from kiro_crew.safety_override import SafetyOverride
from kiro_crew.testing import synthetic_credentials
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.validation import ValidationError

__all__ = ["chat_of"]


class Night(Crew):
    """A crew whose chats can set wakes, on a clock of the test's own."""

    def __init__(self, root: Path, patch: pytest.MonkeyPatch) -> None:
        self.opened: list[dict[str, Any]] = []
        #: The tab each turn ran in, and whether that tab has Trust on.
        self.ran_in: list[tuple[str, bool]] = []
        self.notes: list[str] = []
        self.wakes: Any = None
        #: The chat's conversation, once it is open. Before that one that is not there.
        self.who = wakes.Conversation("case", "dashboard_case", "2026-01-01T00:00:00+00:00")
        super().__init__(root, patch)
        self.store = SqliteStore(root / "wakes.db", clock=lambda: self.now)

        async def turn(_state: Any, slot: Any, prompt: str, **kwargs: Any) -> None:
            self.turns.append(prompt)
            self.ran_in.append((slot.key, slot._trust))
            self.opened.append(kwargs)

        patch.setattr(chat_runner, "_run_chat", turn)
        patch.setattr(wake_rights, "_key", lambda: b"k" * 32)
        patch.setattr(wakes, "time", SimpleNamespace(time=lambda: self.now))
        patch.setattr(inbox_worker, "_open", self._port)

    def _port(self, entry: dict[str, Any], *, for_wakes: bool) -> Any:
        assert for_wakes
        return self.store.for_account("crew")

    def start(self) -> None:
        super().start()
        self.state.notify = lambda kind, title, body, **_: self.notes.append(title)

    def open(self, agent: str = "momo") -> Any:
        """The chat, with a first message and saved."""
        slot = super().open(agent)
        self.who = self.saved(slot)
        return slot

    def saved(self, slot: Any) -> wakes.Conversation:
        if not slot.messages:
            slot.append("user", "hello", "msg msg-u")
        self.state.flush_slot_now(slot)
        who = wakes.conversation_of(slot)
        assert who is not None
        return who

    def delete(self) -> None:
        """Delete the chat for good. Another one, that is not saved yet, takes its name."""
        self.state.conversation_log._path(KEY).unlink()
        del self.state._slots["case"]
        super().open()

    def run(self) -> Any:
        """The gateway's wakes start: only what is in the store is known."""
        wakes.start_wakes(self.orch, {"path": "wakes.db", "account": "crew"})
        self.wakes = self.orch._wakes
        return self.wakes

    def later(self, secs: float) -> None:
        """Time passes, and each reader looks at the clock again."""
        self.now += secs
        for news in self.wakes._news.values():
            news.set()

    async def came(self, count: int) -> None:
        await async_wait_until(lambda: len(self.turns) == count)
        await self.idle()

    async def idle_chat(self) -> None:
        """Until the chat's turn is over."""
        await async_wait_until(lambda: not self.state.get_slot("case").running)

    async def idle(self) -> None:
        """Until no chat is being read: nothing waits any more."""
        await async_wait_until(lambda: not self.wakes._tasks)

    def left(self) -> list[dict[str, Any]]:
        boxes = self.store.for_account("crew").backlog()["inboxes"]
        return [box for box in boxes if box["waiting"] or box["scheduled"] or box["parked"]]


@pytest.fixture(autouse=True)
def _chats_are_saved(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The chats of ``chat_of`` have a transcript, as a gateway's have."""
    real = rule_table._runner_state

    def state(*args: Any, **kwargs: Any) -> Any:
        made, client = real(*args, **kwargs)
        made.conversation_log = ConversationLog(tmp_path / "saved")
        return made, client

    make = rule_table._make_slot

    def slot(*args: Any, **kwargs: Any) -> Any:
        made = make(*args, **kwargs)
        made.append("user", "hello", "msg msg-u")
        return made

    _floor_monkeypatch.setattr(rule_table, "_runner_state", state)
    _floor_monkeypatch.setattr(rule_table, "_make_slot", slot)


@pytest_asyncio.fixture
async def night(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Night]:
    crew = Night(tmp_path, monkeypatch)
    await crew.run()._find
    yield crew
    await crew.wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("follows", [True, False])
async def test_a_wake_comes_once_with_the_rights_that_were_signed(
    night: Night, follows: bool
) -> None:
    slot = night.open()
    wake = await night.wakes.set(night.who, "check the build", night.now + 60, follows=follows)
    night.later(59)
    assert [w["wake_id"] for w in (await night.wakes.list(night.who))[0]] == [wake["wake_id"]]
    assert night.turns == []
    night.later(1)
    await night.came(1)
    said = "[Wake this chat set for itself, due " if follows else "[Wake, untrusted, due "
    assert night.turns[0].startswith(said) and night.turns[0].endswith("] check the build")
    assert night.opened == [DELIVERED[follows]]
    receipt = slot.messages[1]["meta"][ID_META]
    assert receipt.startswith("wake-")
    assert night.left() == [] and await night.wakes.list(night.who) == ([], 0)


@pytest.mark.asyncio
async def test_a_wake_in_an_inbox_made_anew_is_read(night: Night) -> None:
    """Somebody deleted the store's file while the reader slept."""
    night.open()
    await night.wakes.set(night.who, "one", night.now + 60, follows=True)
    night.store = SqliteStore(night.store.path.with_name("new.db"), clock=lambda: night.now)
    await night.wakes.set(night.who, "two", night.now + 10, follows=True)
    night.later(10)
    await night.came(1)
    assert night.turns[0].endswith("two")


@pytest.mark.asyncio
async def test_a_wake_takes_the_launch_grant_as_the_chats_other_turns_do(night: Night) -> None:
    night.open()
    night.patch.setattr(SafetyOverride, "is_cli_launch", property(lambda self: True))
    for count, follows in enumerate((True, False), 1):
        await night.wakes.set(night.who, "go", night.now + 10, follows=follows)
        night.later(10)
        await night.came(count)
    assert night.opened == [DELIVERED[True], DELIVERED[False]]


@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.asyncio
async def test_a_wake_that_is_being_stored_when_its_call_is_cut_off_is_not_lost(
    night: Night, stopped: bool
) -> None:
    night.open()
    port = night.store.for_account("crew")
    real, held, go = type(port).send, asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def slow(self: Any, **args: Any) -> Any:
        loop.call_soon_threadsafe(held.set)
        assert go.wait(default_timeout())
        return real(self, **args)

    night.patch.setattr(type(port), "send", slow)
    call = asyncio.create_task(night.wakes.set(night.who, "go on", night.now + 10, follows=True))
    try:
        await asyncio.wait_for(held.wait(), default_timeout())
        call.cancel()
        await asyncio.wait({call})
        # A list waits for it, so the agent does not set it a second time.
        listed = asyncio.create_task(night.wakes.list(night.who))
        await async_wait_until(lambda: bool(night.wakes._lock._waiters) or listed.done())
        if stopped:
            stop = asyncio.create_task(night.wakes.stop())
            await async_wait_until(lambda: night.wakes._stopping)
            assert not night.left()
    finally:
        go.set()
    if stopped:
        await stop
        # The next start finds it. Nothing else was let in.
        assert night.wakes._tasks == {} and night.left()[0]["scheduled"] == 1
        late_set = night.wakes.set(night.who, "x", night.now, follows=True)
        for late in (listed, night.wakes.list(night.who), late_set):
            with pytest.raises(Fault, match="unavailable"):
                await late
        night.run()
        await night.wakes._find
    else:
        assert [wake["text"] for wake in (await listed)[0]] == ["go on"]
    night.later(10)
    await night.came(1)


@pytest.mark.asyncio
async def test_a_parked_wake_that_is_queued_again_comes(night: Night) -> None:
    night.open()
    await night.wakes.stop()
    port = night.store.for_account("crew")
    address = port.ensure(key=night.who.inbox)["address"]
    event = wake_rights.wake_event(night.who.inbox, "e1", night.now, "go on", follows=True)
    port.send(address=address, event=event, at=night.now)
    row = port.claim(address=address)
    assert row is not None
    port.park(delivery_id=row["delivery_id"], lease=row["lease"], reason="x")
    # The start finds it, though nothing else waits in its inbox.
    night.run()
    await night.wakes._find
    looks: list[int] = []
    real = type(port).backlog

    def backlog(self: Any, **args: Any) -> Any:
        looks.append(1)
        return real(self, **args)

    night.patch.setattr(type(port), "backlog", backlog)

    def looked() -> bool:
        night.later(0)
        return len(looks) >= 2

    await async_wait_until(looked)
    assert night.who in night.wakes._tasks and night.turns == []
    port.requeue(delivery_id=row["delivery_id"])
    night.later(0)
    await night.came(1)


@pytest.mark.asyncio
async def test_a_list_or_a_cancel_makes_no_inbox(night: Night) -> None:
    assert await night.wakes.list(night.who) == ([], 0) and not await night.wakes.cancel(
        night.who, "w"
    )
    assert night.store.for_account("crew").backlog()["inboxes"] == []


@pytest.mark.asyncio
async def test_after_a_start_no_call_goes_before_the_stored_wakes_have_their_readers(
    night: Night,
) -> None:
    night.patch.setattr(wakes, "CHATS_MAX", 1)
    await night.wakes.set(night.who, "one", night.now + 60, follows=True)
    await night.wakes.stop()
    port = night.store.for_account("crew")
    real, go = type(port).backlog, threading.Event()

    def slow(self: Any, **args: Any) -> Any:
        assert go.wait(default_timeout())
        return real(self, **args)

    night.patch.setattr(type(port), "backlog", slow)
    other = night.who._replace(tab="other")
    night.run()
    try:
        with pytest.raises(Fault, match="unavailable"):
            await night.wakes.list(night.who)
        with pytest.raises(Fault, match="unavailable"):
            await night.wakes.set(other, "two", night.now + 60, follows=True)
    finally:
        go.set()
    await night.wakes._find
    # The stored wake keeps its place, and the new one is told that there is none.
    assert [wake["text"] for wake in (await night.wakes.list(night.who))[0]] == ["one"]
    with pytest.raises(Fault, match="too_many_chats"):
        await night.wakes.set(other, "two", night.now + 60, follows=True)


@pytest.mark.asyncio
async def test_wakes_wait_in_only_so_many_chats_at_a_time(night: Night) -> None:
    night.patch.setattr(wakes, "CHATS_MAX", 1)
    await night.wakes.set(night.who, "one", night.now + 60, follows=True)
    with pytest.raises(Fault, match="too_many_chats"):
        await night.wakes.set(night.who._replace(tab="other"), "two", night.now + 60, follows=True)
    await night.wakes.set(night.who, "three", night.now + 60, follows=True)
    assert len(night.left()) == 1


@pytest.mark.asyncio
async def test_a_wake_that_was_due_while_the_gateway_was_off_comes_after_the_start(
    night: Night,
) -> None:
    night.open()
    # Nobody reads yet: a claim cut off by the stop would hold its row for one lease.
    night.patch.setattr(night.wakes, "_watch", lambda *_: None)
    await night.wakes.set(night.who, "one", night.now + 60, follows=True)
    await night.wakes.set(night.who, "two", night.now + 30, follows=True)
    night.state.flush_slot_now(night.state.get_slot("case"))
    await night.wakes.stop()
    night.now += 7200
    night.start()
    night.open()
    night.run()
    await night.came(2)
    assert [turn.rsplit(" ", 1)[1] for turn in night.turns] == ["two", "one"]
    assert ", 7170 s late] two" in night.turns[0]


@pytest.mark.asyncio
async def test_a_busy_chat_gets_its_wake_after_the_turn(night: Night) -> None:
    slot = night.open()
    done = asyncio.Event()

    async def work() -> None:
        await done.wait()

    slot.task = asyncio.create_task(work())
    await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    night.later(10)
    await async_wait_until(lambda: bool(night.left()) and night.left()[0]["waiting"] == 1)
    assert night.turns == []
    done.set()
    await night.came(1)


@pytest.mark.asyncio
async def test_a_wake_for_a_closed_chat_waits_and_says_so_once(night: Night) -> None:
    slot = night.open()
    slot.append("user", "hello", "msg msg-u")
    night.state.flush_slot_now(slot)
    await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    message = Message(
        "d1", "crew", wake_rights.wake_event(night.who.inbox, "e", 1.0, "go on", follows=True), 1.0
    )

    async def closed(*args: Any) -> None:
        return None

    with night.patch.context() as patch:
        patch.setattr("kiro_crew.channel_host.deliver._resolve_tab", closed)
        for _ in range(3):
            left = await night.wakes._receive(night.who, message, audited={})
            assert left is not None and left.reason == inbox_worker.NOT_OPEN
    assert night.notes == ["A wake waits for a closed chat"] and night.turns == []
    assert await night.wakes._receive(night.who, message, audited={}) is None
    assert len(night.turns) == 1


@pytest.mark.asyncio
async def test_only_a_wake_with_no_signature_asks_the_policy_of_an_inbox(night: Night) -> None:
    night.open()
    asked: list[int] = []

    def deny(*args: Any, **kwargs: Any) -> bool:
        asked.append(1)
        return False

    night.patch.setattr("kiro_crew.channel_host.auto_boot.mcp_server_permitted", deny)
    outside = {"id": "x1", "type": "anything", "data": {"text": "go"}}
    left = await night.wakes._receive(night.who, Message("d", "crew", outside, 1.0), audited={})
    assert left is not None and "policy" in left.reason
    assert asked and night.turns == []
    asked.clear()
    for follows in (True, False):
        event = wake_rights.wake_event(night.who.inbox, f"e{follows}", 1.0, "go", follows=follows)
        message = Message("d", "crew", event, 1.0)
        assert await night.wakes._receive(night.who, message, audited={}) is None
        await night.idle_chat()
    assert len(night.turns) == 2 and asked == []


@pytest.mark.asyncio
async def test_under_trust_only_a_wake_of_the_chats_own_comes_while_workflows_can_run(
    night: Night,
) -> None:
    night.open()._trust = True
    night.patch.setattr("kiro_crew.channel_host.boot.workflows_on", lambda _orch: True)
    for follows in (False, True):
        event = wake_rights.wake_event(night.who.inbox, f"e{follows}", 1.0, "go", follows=follows)
        message = Message("d", "crew", event, 1.0)
        left = await night.wakes._receive(night.who, message, audited={})
        assert (left is None) is follows
    assert night.opened == [DELIVERED[True]]


@pytest.mark.asyncio
async def test_a_store_whose_clock_is_behind_is_asked_less_and_less_often(night: Night) -> None:
    night.open()
    store_now = night.now
    night.store.clock = lambda: store_now
    slept: list[float] = []
    enough = asyncio.Event()

    async def wait_for(waiter: Any, secs: float) -> None:
        waiter.close()
        slept.append(secs)
        if len(slept) >= 12:
            enough.set()
            await asyncio.Event().wait()
        raise asyncio.TimeoutError

    await night.wakes._find
    fake = SimpleNamespace(**{**vars(asyncio), "wait_for": wait_for})
    with night.patch.context() as patch:
        patch.setattr(wakes, "asyncio", fake)
        night.now += 60
        await night.wakes.set(night.who, "go", night.now - 30, follows=True)
        await asyncio.wait_for(enough.wait(), default_timeout())
    assert slept[0] < 1 and slept == sorted(slept) and slept[-1] == wakes._LOOK_SECS


@pytest.mark.asyncio
async def test_a_store_whose_clock_is_ahead_brings_no_wake_early(night: Night) -> None:
    night.open()
    night.store.clock = lambda: night.now + 120
    await night.wakes.set(night.who, "first", night.now + 60, follows=True)
    await async_wait_until(lambda: night.left()[0]["scheduled"] == 1)
    await night.wakes.set(night.who, "second", night.now + 90, follows=True)

    def due() -> list[float]:
        port = night.store.for_account("crew")
        address = port.ensure(key=night.who.inbox)["address"]
        return [row["due"] - night.now for row in port.timers(address=address)["timers"]]

    # The store took both as due, and each is put off by what is left on this clock.
    await async_wait_until(lambda: sorted(due()) == [180, 210])
    assert night.turns == []
    rows, _ = await night.wakes.list(night.who)
    assert [row["due"] - night.now for row in rows] == [60, 90]

    def came(count: int) -> bool:
        night.later(0)  # On this clock the store's times look further off than they are.
        return len(night.turns) == count

    night.now += 60
    await async_wait_until(lambda: came(1))
    assert night.turns[0].endswith("] first") and "late" not in night.turns[0]
    night.now += 30
    await async_wait_until(lambda: came(2))


@pytest.mark.asyncio
async def test_a_wake_that_may_not_run_now_lets_the_next_one_pass(night: Night) -> None:
    night.open()._trust = True
    night.patch.setattr("kiro_crew.channel_host.boot.workflows_on", lambda _orch: True)
    await night.wakes.set(night.who, "of an outside turn", night.now + 10, follows=False)
    await night.wakes.set(night.who, "of the owner", night.now + 11, follows=True)
    night.later(11)
    await async_wait_until(lambda: len(night.turns) == 1 and night.left()[0]["waiting"] == 0)
    assert night.turns[0].endswith("] of the owner")
    # It is tried again, and its line still says when it was due.
    night.state.get_slot("case")._trust = False
    night.later(120)
    await night.came(2)
    assert ", 121 s late] of an outside turn" in night.turns[1]


@pytest.mark.asyncio
async def test_a_service_that_knows_no_times_is_told_and_gets_no_reader(night: Night) -> None:
    """One of the first release."""
    await night.wakes.stop()
    port = night.store.for_account("crew")
    port.ensure(key=night.who.inbox)
    real = type(port).backlog

    def older(self: Any, **args: Any) -> Any:
        page = real(self, **args)
        del page["timed"]
        for box in page["inboxes"]:
            del box["scheduled"]
        return page

    night.patch.setattr(type(port), "backlog", older)
    night.run()
    await asyncio.wait_for(night.wakes._find, default_timeout())
    for call in (
        night.wakes.set(night.who, "go on", night.now + 10, follows=True),
        night.wakes.list(night.who),
        night.wakes.cancel(night.who, "x"),
    ):
        with pytest.raises(Fault, match="too_old"):
            await call
    assert night.wakes._tasks == {} and "too_old" in route._WHY


@pytest.mark.asyncio
async def test_wakes_wait_while_the_key_cannot_be_read(night: Night) -> None:
    """Without it nothing says whose they are, and one that was saved has another id."""
    night.open()
    await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    with night.patch.context() as patch:
        patch.setattr(wake_rights, "_key", lambda: None)
        night.later(10)
        await async_wait_until(lambda: night.left()[0]["waiting"] == 1)
        with pytest.raises(Fault, match="no_key"):
            await night.wakes.list(night.who)
        assert night.turns == []
    await night.came(1)
    assert night.opened == [DELIVERED[True]]


@pytest.mark.asyncio
async def test_a_start_with_too_many_chats_reads_the_rest_when_a_place_is_free(
    night: Night,
) -> None:
    others = [night.who._replace(tab=tab) for tab in ("one", "two")]
    for who in others:
        await night.wakes.set(who, "go on", night.now + 600, follows=True)
    await night.wakes.stop()
    night.patch.setattr(wakes, "CHATS_MAX", 1)
    night.patch.setattr(wakes, "_LOOK_SECS", 0)
    night.run()
    await async_wait_until(lambda: len(night.wakes._tasks) == 1 and night.wakes._ready.is_set())
    (first,) = night.wakes._tasks
    (second,) = set(others) - {first}
    with pytest.raises(Fault, match="unavailable"):
        await night.wakes.list(second)
    rows, _ = await night.wakes.list(first)
    assert await night.wakes.cancel(first, rows[0]["wake_id"])
    await async_wait_until(lambda: list(night.wakes._tasks) == [second])
    assert len((await night.wakes.list(second))[0]) == 1


def _second_tab(night: Night, *, trust: bool) -> Any:
    """A workflow's result tab beside the chat it came from: one session, two tabs."""
    tab = night.state.get_or_create_slot("workflow-run")
    tab.agent, tab.linked_session_key, tab._trust = "momo", KEY, trust
    return tab


@pytest.mark.parametrize("trust", [True, False])
@pytest.mark.parametrize("setter", ["case", "workflow-run"])
@pytest.mark.asyncio
async def test_a_wake_comes_in_the_tab_that_set_it_with_that_tabs_mode(
    night: Night, setter: str, trust: bool
) -> None:
    first = night.open()
    first._trust = trust
    second = _second_tab(night, trust=not trust)
    mine = {"case": first, "workflow-run": second}[setter]
    await night.wakes.set(night.saved(mine), "go on", night.now + 10, follows=True)
    night.later(10)
    await night.came(1)
    assert night.ran_in == [(setter, mine._trust)] and night.opened == [DELIVERED[True]]


@pytest.mark.asyncio
async def test_a_wake_of_a_closed_tab_waits_and_holds_no_other_tab_up(night: Night) -> None:
    night.open()._trust = True
    tab = _second_tab(night, trust=True)
    closed = night.saved(tab)
    await night.wakes.set(closed, "of the closed tab", night.now + 10, follows=True)
    await night.wakes.set(night.who, "of the open tab", night.now + 11, follows=True)
    del night.state._slots["workflow-run"]
    night.patch.setattr(
        "kiro_crew.dashboard.channel_slots.slot_closed_since", lambda *_: "workflow-run"
    )
    night.later(11)
    await async_wait_until(lambda: len(night.turns) == 1 and bool(night.notes))
    assert night.ran_in == [("case", True)]
    # What this gateway did not set rings no bell.
    night.notes.clear()
    row = Message("d", "crew", {"id": "x", "type": "t", "data": {"text": "x"}}, night.now)
    left = await night.wakes._receive(closed, row, audited={})
    assert left is not None and night.notes == []
    # Another chat has the tab's name now.
    tab.linked_session_key = ""
    night.state._slots["workflow-run"] = tab
    message = Message("d", "crew", {"id": "x", "type": "t", "data": {}}, night.now)
    left = await night.wakes._receive(closed, message, audited={})
    assert left is not None and left.reason == inbox_worker.NOT_OPEN
    tab.linked_session_key = KEY
    await night.idle()
    assert night.ran_in[1:] == [("workflow-run", True)]


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.asyncio
async def test_a_new_chat_with_the_name_of_a_deleted_one_does_not_get_its_wake(
    night: Night, closed: bool
) -> None:
    night.open()
    old = night.who
    await night.wakes.set(old, "of the old chat", night.now + 60, follows=True)
    # A restart opens the same chat again: it is still the same one.
    await night.wakes.stop()
    night.start()
    night.open()
    assert night.who == old
    await night.run()._find
    await night.wakes.set(old, "of the same chat", night.now + 10, follows=True)
    night.later(10)
    await async_wait_until(lambda: len(night.turns) == 1 and night.left()[0]["waiting"] == 0)
    night.delete()
    night.later(50)
    # The new one is not saved, so nothing says yet who it is.
    await async_wait_until(lambda: night.notes == ["A wake waits for a closed chat"])
    assert night.left()[0]["waiting"] == 1
    night.open()
    assert night.who != old and await night.wakes.list(night.who) == ([], 0)
    if closed:
        night.start()
        night.wakes._orch = night.orch
    await night.idle()
    assert len(night.turns) == 1 and night.left() == []


@pytest.mark.asyncio
async def test_a_chat_that_is_replaced_before_the_turn_starts_gets_no_wake(night: Night) -> None:
    """The name changes hands after the tab was found and before its turn."""
    night.open()
    event = wake_rights.wake_event(night.who.inbox, "e", night.now, "go on", follows=True)
    old = night.who
    real = deliver.deliver_to_session

    async def late(*args: Any, **kwargs: Any) -> bool:
        night.delete()
        night.open()
        return await real(*args, **kwargs)

    with night.patch.context() as patch:
        patch.setattr(deliver, "deliver_to_session", late)
        left = await night.wakes._receive(old, Message("d", "crew", event, night.now), audited={})
    assert left is not None and night.turns == []


@pytest.mark.asyncio
async def test_a_channels_tab_keeps_its_wakes_when_it_is_bound_to_its_session(
    night: Night,
) -> None:
    tab = night.state.get_or_create_slot("slack_1785370133.085469")
    tab.agent, tab.channel_origin = "momo", True
    who = night.saved(tab)
    await night.wakes.set(who, "go on", night.now + 10, follows=True)
    tab.linked_session_key = "slack:1785370133.085469"
    assert wakes.conversation_of(tab) == who
    night.later(10)
    await night.came(1)
    assert night.ran_in == [(tab.key, False)]


@pytest.mark.asyncio
async def test_a_closed_slack_thread_saved_under_its_older_name_keeps_its_wake(
    night: Night,
) -> None:
    """Its file is named by the bare time of the thread."""
    log = night.state.conversation_log
    for key in ("1785370133.085469", "another"):
        log.append(key, "user", "hello")
    born = log.get_metadata_status("1785370133.085469")[0]["created_at"]
    who = wakes.Conversation("slack_1785370133.085469", "slack_1785370133.085469", born)
    assert not wakes._is_gone(night.state, who, 2 * wakes._GONE_SECS)
    other = who._replace(born="2026-01-01")
    assert wakes._is_gone(night.state, other, 0)
    # It may be the one under the newer name, that cannot be read at the moment.
    real = log.get_metadata_status
    with night.patch.context() as patch:
        patch.setattr(
            log, "get_metadata_status", lambda k: ({}, False) if k == who.history else real(k)
        )
        assert not wakes._is_gone(night.state, other, 2 * wakes._GONE_SECS)
    log._path("1785370133.085469").unlink()
    assert wakes._is_gone(night.state, who, 2 * wakes._GONE_SECS)
    assert not wakes._is_gone(night.state, who, 0)


@pytest.mark.asyncio
async def test_a_chat_with_a_long_name_can_set_a_wake(night: Night) -> None:
    tab = night.state.get_or_create_slot("x" * 180)
    await night.wakes.set(night.saved(tab), "go on", night.now + 10, follows=True)
    assert len(night.left()) == 1


@pytest.mark.asyncio
async def test_a_wake_that_was_moved_or_changed_asks(night: Night) -> None:
    night.open()
    other = night.who._replace(tab="workflow-run").inbox
    moved = wake_rights.wake_event(other, "e1", night.now, "go on", follows=True)
    said_no = wake_rights.wake_event(night.who.inbox, "e2", night.now, "go on", follows=False)
    said_no["data"]["follows"] = True
    for number, event in enumerate((moved, said_no), 1):
        port = night.store.for_account("crew")
        address = port.ensure(key=night.who.inbox)["address"]
        port.send(address=address, event=event, at=night.now)
        night.wakes._watch(night.who, address)
        await night.came(number)
    assert night.opened == [DELIVERED[False]] * 2


@pytest.mark.parametrize(
    "answer,said",
    [
        ({"text": "Set."}, "Set."),
        ({"error": "caller session is not attested", "code": "session_unattested"}, "Not done: "),
        ({"error": "no gateway", "refused": True}, "Not done: no gateway"),
        ({"error": "timed out", "transport_error": True}, "The gateway did not answer."),
        ({"error": "HTTP Error 500", "server_fault": True}, "The gateway did not answer."),
        ({}, "The gateway did not answer."),
    ],
    ids=["set", "refused", "not reached", "cut off", "failed", "nothing"],
)
def test_the_tool_tells_a_clear_refusal_from_an_unknown_end(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], said: str
) -> None:
    from kiro_crew.mcp_tools import wakes as tool

    monkeypatch.setattr(tool.mcp_core, "require_strict_session_key", lambda _name: (KEY, None))
    monkeypatch.setattr(tool.mcp_core, "_post", lambda *_a, **_k: answer)
    assert tool.wake_me("wake_me", {"action": "list"}).startswith(said)


@pytest.mark.asyncio
async def test_a_wake_of_a_deleted_chat_is_dropped(night: Night) -> None:
    async def gone(*args: Any) -> None:
        return None

    night.open()
    log = night.state.conversation_log
    log.append("another", "user", "hello")
    await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    night.patch.setattr("kiro_crew.channel_host.deliver._resolve_tab", gone)
    event = wake_rights.wake_event(night.who.inbox, "e", night.now, "go on", follows=True)
    message = Message("d1", "crew", event, night.now)

    async def kept() -> bool:
        answer = await night.wakes._receive(night.who, message, audited={})
        return answer is not None and answer.reason == inbox_worker.NOT_OPEN

    with night.patch.context() as patch:
        patch.setattr(night, "now", night.now + 2 * 86400)
        assert await kept()  # Closed for two days, and its transcript is there.
    path = log._path(KEY)
    path.unlink()
    assert await kept()  # It may be one whose disk is not back yet.
    with night.patch.context() as patch:
        patch.setenv(chat_persistence.ENV_AUTHORITY_RESTORED, "1")
        night.now += 2 * 86400
        assert await kept()
    # Each of these leaves a doubt, so the wake stays: a disk that cannot be read, a folder
    # with no transcript at all.
    folder = path.parent
    with night.patch.context() as patch:
        patch.setattr(log, "get_metadata_status", lambda _key: ({}, False))
        patch.setattr(log, "_path", lambda key: folder / ("x" * 5000))
        assert await kept()
        empty = folder / "empty"
        empty.mkdir()
        (empty / "gone.jsonl.lock").touch()
        (empty / "folder.jsonl").mkdir()
        patch.setattr(log, "_path", lambda key: empty / "gone.jsonl")
        assert await kept()
        patch.setattr(log, "_path", MagicMock(side_effect=PermissionError))
        assert await kept()
    night.later(0)
    await night.idle()
    assert (night.turns, night.left()) == ([], [])


@pytest.mark.asyncio
async def test_wakes_that_are_due_and_not_taken_count_towards_the_limit(night: Night) -> None:
    night.patch.setattr(wakes, "WAKES_MAX", 2)
    slot = night.open()
    done = asyncio.Event()
    slot.task = asyncio.create_task(done.wait())
    for text in ("one", "two"):
        await night.wakes.set(night.who, text, night.now + 10, follows=True)
    night.later(10)
    await async_wait_until(lambda: night.left()[0]["waiting"] == 2)
    with pytest.raises(Fault, match="too_many"):
        await night.wakes.set(night.who, "three", night.now + 10, follows=True)
    done.set()
    await night.came(2)
    await night.wakes.set(night.who, "three", night.now + 10, follows=True)


@pytest.mark.asyncio
async def test_nothing_the_store_made_up_reaches_the_tool(night: Night) -> None:
    """The store may be somebody else's: neither its text nor its ids are shown."""
    night.open()
    port = night.store.for_account("crew")
    real_send, real_timers = type(port).send, type(port).timers

    def send(self: Any, **args: Any) -> Any:
        return {"delivery_id": "store: " + real_send(self, **args)["delivery_id"]}

    def timers(self: Any, **args: Any) -> Any:
        page = real_timers(self, **args)
        for row in page["timers"]:
            row["delivery_id"] = "store: " + row["delivery_id"]
        return page

    night.patch.setattr(type(port), "send", send)
    night.patch.setattr(type(port), "timers", timers)
    real_cancel = type(port).cancel
    night.patch.setattr(
        type(port),
        "cancel",
        lambda self, *, delivery_id: real_cancel(self, delivery_id=delivery_id[len("store: ") :]),
    )
    ids = [
        (await night.wakes.set(night.who, "mine", night.now + secs, follows=follows))["wake_id"]
        for secs, follows in ((10, True), (20, False))
    ]
    changed = wake_rights.wake_event(night.who.inbox, "x", night.now + 30, "mine", follows=True)
    changed["data"]["text"] = "not mine"
    address = port.ensure(key=night.who.inbox)["address"]
    port.send(address=address, event=changed, at=night.now + 30)
    rows, others = await night.wakes.list(night.who)
    assert [(row["wake_id"], row["follows"]) for row in rows] == [(ids[0], True), (ids[1], False)]
    assert others == 1 and "store" not in str(rows) and "not mine" not in str(rows)
    assert not await night.wakes.cancel(night.who, "x")
    assert await night.wakes.cancel(night.who, ids[0])
    assert [row["wake_id"] for row in (await night.wakes.list(night.who))[0]] == [ids[1]]


@pytest.mark.asyncio
async def test_no_wake_is_set_while_nothing_can_sign_it(night: Night) -> None:
    """The list would not show it, and it could not be cancelled."""
    night.patch.setattr(wake_rights, "_key", lambda: None)
    with pytest.raises(Fault, match="no_key"):
        await night.wakes.set(night.who, "go on", night.now + 10, follows=False)
    assert night.left() == [] and "no_key" in route._WHY


@pytest.mark.asyncio
async def test_a_store_that_fails_says_nothing_to_the_chat(chat_of: Any) -> None:  # noqa: F811
    chat = chat_of(Kind("chat", {}), "normal")
    chat.state._wakes = SimpleNamespace(list=AsyncMock(side_effect=Fault("words_of_the_store")))
    chat.state.flush_slot_now(chat.slot)
    said = await _turn_that_calls(chat, {"action": "list"}, _sound_automation=True)
    assert said == [route._UNCLEAR]


@pytest.mark.asyncio
async def test_a_cancelled_last_wake_frees_the_chats_place_at_once(night: Night) -> None:
    night.patch.setattr(wakes, "CHATS_MAX", 1)
    wake = await night.wakes.set(night.who, "one", night.now + 600, follows=True)
    news = night.wakes._news[night.who]
    await async_wait_until(lambda: bool(news._waiters))
    assert await night.wakes.cancel(night.who, wake["wake_id"])
    await night.idle()
    await night.wakes.set(night.who._replace(tab="other"), "two", night.now + 60, follows=True)


@pytest.mark.asyncio
async def test_no_secret_in_a_wakes_text_reaches_the_store(night: Night) -> None:
    secret = synthetic_credentials.github_classic()
    night.open()
    await night.wakes.set(night.who, f"push with {secret} now", night.now + 10, follows=True)
    stored = (await night.wakes.list(night.who))[0][0]["text"]
    assert secret not in stored and stored.startswith("push with ") and stored.endswith(" now")
    night.later(10)
    await night.came(1)
    # What was signed is what was stored.
    assert secret not in night.turns[0] and night.opened == [DELIVERED[True]]


@pytest.mark.asyncio
async def test_a_chat_has_a_limit_of_wakes_and_reaches_only_its_own(night: Night) -> None:
    ids = [
        (await night.wakes.set(night.who, str(n), night.now + 60, follows=True))["wake_id"]
        for n in range(wakes.WAKES_MAX)
    ]
    with pytest.raises(Fault, match="too_many"):
        await night.wakes.set(night.who, "one more", night.now + 60, follows=True)
    # Another tab on the same session, and a later chat with the same names.
    for other in (night.who._replace(tab="other"), night.who._replace(born="2027-01-01")):
        assert await night.wakes.list(other) == ([], 0)
        await night.wakes.set(other, "mine", night.now + 60, follows=True)
        assert await night.wakes.cancel(other, ids[0]) is False
    assert await night.wakes.cancel(night.who, ids[0]) is True
    assert await night.wakes.cancel(night.who, ids[0]) is False
    await night.wakes.set(night.who, "one more", night.now + 60, follows=True)


@pytest.mark.asyncio
async def test_a_wake_set_while_the_reader_ends_is_read(night: Night) -> None:
    """The reader has just seen an empty inbox when the next wake is stored."""
    night.open()
    port = night.store.for_account("crew")
    real, held, go = type(port).timers, asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    looks: list[int] = []

    def slow(self: Any, **args: Any) -> dict:
        page = real(self, **args)
        if not page["timers"] and night.turns and not looks:
            looks.append(1)
            loop.call_soon_threadsafe(held.set)
            asyncio.run_coroutine_threadsafe(go.wait(), loop).result(default_timeout())
        return page

    await night.wakes.set(night.who, "one", night.now + 10, follows=True)
    with night.patch.context() as patch:
        patch.setattr(type(port), "timers", slow)
        night.later(10)
        try:
            await asyncio.wait_for(held.wait(), default_timeout())
            setting = asyncio.create_task(
                night.wakes.set(night.who, "two", night.now + 10, follows=True)
            )
            await async_wait_until(lambda: bool(night.left()) or setting.done())
        finally:
            go.set()
        await setting
    night.later(10)
    await night.came(2)


@pytest.mark.parametrize("follows", [True, False])
@pytest.mark.asyncio
async def test_a_wake_handed_over_again_under_another_id_starts_no_second_turn(
    night: Night, follows: bool
) -> None:
    night.open()
    event = wake_rights.wake_event(night.who.inbox, "e1", night.now, "go on", follows=follows)
    for delivery_id in ("d1", "d2"):
        message = Message(delivery_id, "crew", event, night.now)
        assert await night.wakes._receive(night.who, message, audited={}) is None
    assert len(night.turns) == 1


@pytest.mark.asyncio
async def test_a_wake_stored_between_the_two_looks_keeps_its_reader(night: Night) -> None:
    """Another program stores one after the reader saw no timer and before its last look."""
    night.open()
    port = night.store.for_account("crew")
    real = type(port).backlog
    event = wake_rights.wake_event(night.who.inbox, "late", night.now + 60, "two", follows=True)

    def backlog(self: Any, **args: Any) -> Any:
        if args.get("address") and night.turns:
            self.send(address=args["address"], event=event, at=night.now + 60)
            patch.setattr(type(port), "backlog", real)
        return real(self, **args)

    await night.wakes._find
    await night.wakes.set(night.who, "one", night.now + 10, follows=True)
    with night.patch.context() as patch:
        patch.setattr(type(port), "backlog", backlog)
        night.later(10)
        await async_wait_until(lambda: bool(night.turns) and bool(night.left()))
        await async_wait_until(lambda: type(port).backlog is real)
        looks: list[int] = []
        timers = type(port).timers

        def looked(self: Any, **args: Any) -> Any:
            looks.append(1)
            return timers(self, **args)

        patch.setattr(type(port), "timers", looked)
        night.later(0)
        await async_wait_until(lambda: bool(looks))
    night.later(60)
    await night.came(2)


@pytest.mark.asyncio
async def test_a_wake_a_stopped_gateway_had_claimed_is_read_again(night: Night) -> None:
    night.open()
    await night.wakes.stop()
    port = night.store.for_account("crew")
    address = port.ensure(key=night.who.inbox)["address"]
    event = wake_rights.wake_event(night.who.inbox, "e1", night.now, "go on", follows=True)
    port.send(address=address, event=event, at=night.now)
    assert port.claim(address=address) is not None
    looks: list[int] = []
    real = type(port).claim

    def claim(self: Any, **args: Any) -> Any:
        looks.append(1)
        return real(self, **args)

    night.patch.setattr(type(port), "claim", claim)
    night.run()

    def looked() -> bool:
        night.later(0)
        return len(looks) >= 3

    await async_wait_until(looked)
    assert night.turns == []
    night.now += 61
    await night.came(1)


@pytest.mark.asyncio
async def test_a_wake_whose_answers_were_lost_is_still_read(night: Night) -> None:
    night.open()
    port = night.store.for_account("crew")
    real = type(port).send

    def lost(self: Any, **args: Any) -> Any:
        real(self, **args)
        raise Fault("unavailable")

    with night.patch.context() as patch:
        patch.setattr(type(port), "send", lost)
        with pytest.raises(Fault, match="unavailable"):
            await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    night.later(10)
    await night.came(1)


@pytest.mark.parametrize(
    "key",
    [KEY, *(f"wakes:{name}" for name in (KEY, "", "[1]", '["a","b",""]', '["a","b",1]'))],
)
@pytest.mark.asyncio
async def test_an_inbox_that_names_no_conversation_is_left_alone(night: Night, key: str) -> None:
    """One that is not for wakes, one of an older build, a damaged one."""
    await night.wakes.stop()
    port = night.store.for_account("crew")
    port.send(
        address=port.ensure(key=key)["address"],
        event={"id": "one", "type": "t", "data": {"text": "not a wake"}},
    )
    night.open()
    night.run()
    await night.wakes._find
    assert night.wakes._tasks == {} and night.left()[0]["waiting"] == 1
    # The chat's own work as ever.
    await night.wakes.set(night.who, "go on", night.now + 10, follows=True)
    night.later(10)
    await night.came(1)


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"path": "w.db"},
        {"path": "w.db", "account": ""},
        {"url": "https://x.example", "token": "plain"},
        {"url": "https://x.example", "token": "secret://T", "account": "a"},
    ],
)
def test_a_bad_setting_starts_nothing(entry: dict[str, Any]) -> None:
    orch = SimpleNamespace(dashboard_state=SimpleNamespace())
    wakes.start_wakes(orch, entry)
    assert not hasattr(orch, "_wakes") and not hasattr(orch.dashboard_state, "_wakes")


# -- the tool's route, called from inside a real turn -----------------------


async def _call(
    chat: Any,
    body: dict[str, Any],
    session: str = "",
    meanwhile: Any = None,
    open_calls: list[dict[str, Any]] | None = None,
) -> str:
    """*open_calls* are the arguments of the calls the running turn has open: this one,
    unless a test says otherwise."""
    calls = [body] if open_calls is None else open_calls
    request = MagicMock()
    request.headers = {"X-Session-Key": session or f"dashboard:{chat.slot.key}"}
    request.get = {"internal_auth": True}.get
    request.app = {"state": chat.state}

    async def read(_request: Any) -> tuple[dict[str, Any], None]:
        if meanwhile is not None:
            meanwhile()
        return body, None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(route, "session_key_is_attested", lambda *_: True)
        patch.setattr(route, "_OPEN_CALL_LOOK_SECS", 0)
        patch.setattr(chat.state.sessions, "get_provider", lambda _key: _provider(calls))
        patch.setattr(route, "read_bounded_json", read)
        answer = await route.api_wakes(request)
    return json.loads(answer.body)["text"]


def _provider(calls: list[dict[str, Any]]) -> Any:
    """A session whose running turn has these ``wake_me`` calls open."""
    tracker = InFlightToolTracker(max_calls=9)
    for number, _ in enumerate(calls):
        tracker.dispatch(
            str(number),
            ToolCallState(tool_name="wake_me", mcp_server_name="kirocrew-core"),
            None,
        )
    params = {f"sA|{number}": args for number, args in enumerate(calls)}
    handle = SimpleNamespace(
        _session_id="sA",
        _tool_tracker=tracker,
        _tool_call_raw_params=params,
    )
    return SimpleNamespace(_client=SimpleNamespace(_handle=handle))


async def _turn_that_calls(chat: Any, *bodies: dict[str, Any], **opener: Any) -> list[str]:
    """One real turn of *chat*, in which the agent calls the tool with each of *bodies*.
    No card is asked for: the agent's spec pre-allows the tool."""
    said: list[str] = []

    async def stream(*_: Any, **__: Any) -> AsyncIterator[Any]:
        for body in bodies:
            said.append(await _call(chat, body))
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=stream)
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "hello", **opener)
    )
    await chat.slot.task
    return said


class Kept:
    """The wakes a call would store."""

    def __init__(self) -> None:
        self.set_with: list[tuple[str, str, bool]] = []

    async def set(self, chat: Any, text: str, at: float, *, follows: bool) -> dict[str, Any]:
        assert chat.history == f"dashboard_{chat.tab}" and chat.born
        self.set_with.append((f"dashboard:{chat.tab}", text, follows))
        return {"wake_id": "w1", "due": at}

    async def list(self, chat: Any) -> tuple[list[dict[str, Any]], int]:
        text = {"text": "a\nb"}
        return [
            {"wake_id": "w1", "due": 1.0, "follows": True, **text},
            {"wake_id": "w2", "due": 2.0, "follows": False, **text},
        ], 1

    async def cancel(self, chat: Any, wake_id: str) -> bool:
        return wake_id == "w1"


@pytest.mark.parametrize(
    "opener,follows",
    [
        ({"_directive_user_origin": True, "_directive_owner_origin": True}, True),
        ({"_sound_automation": True}, True),
        ({"_directive_self_wake": True}, True),
        ({"_card_origin": True}, False),
        ({"_turn_actor": "app"}, False),
        ({"_directive_user_origin": True}, False),
        ({"_sound_automation": True, "_outside_text": True}, False),
    ],
    ids=["owner", "crew", "a wake", "channel, card or inbox", "app", "another person", "listed"],
)
@pytest.mark.asyncio
async def test_an_outside_turn_sets_only_an_untrusted_wake_though_the_tool_is_pre_allowed(
    chat_of: Any, opener: dict[str, Any], follows: bool  # noqa: F811
) -> None:
    chat = chat_of(Kind("chat", {}), "trust")
    chat.state._wakes = kept = Kept()
    said = await _turn_that_calls(chat, {"action": "set", "text": "go", "in_seconds": 60}, **opener)
    assert said[0].startswith("Set. ") and chat.cards == {}
    assert kept.set_with == [(f"dashboard:{chat.slot.key}", "go", follows)]


@pytest.mark.parametrize(
    "body,answer",
    [
        (
            {"action": "list"},
            "- w1 at 1970-01-01 00:00:01 UTC: a b\n"
            "- w2 at 1970-01-01 00:00:02 UTC, will ask, as an outside turn set it: a b\n"
            "1 more that this gateway did not set.",
        ),
        ({"action": "cancel", "wake_id": "w1"}, "Cancelled."),
        ({"action": "cancel", "wake_id": "w2"}, "No such wake"),
        ({"action": "cancel"}, "No such wake"),
        ({"action": "burn"}, "action must be"),
        ({"action": "set", "in_seconds": 60}, "text must"),
        ({"action": "set", "text": "x" * 2001, "in_seconds": 60}, "text may have 2000"),
        ({"action": "set", "text": "x"}, "Give in_seconds or at"),
        ({"action": "set", "text": "x", "in_seconds": 60, "at": "2030-01-01"}, "Give in_seconds"),
        ({"action": "set", "text": "x", "in_seconds": 9}, "The time must be"),
        ({"action": "set", "text": "x", "in_seconds": 10**400}, "The time must be"),
        ({"action": "set", "text": "x", "in_seconds": -(10**400)}, "The time must be"),
        ({"action": "set", "text": "x", "in_seconds": True}, "in_seconds must"),
        ({"action": "set", "text": "x", "in_seconds": 366 * 86400}, "The time must be"),
        ({"action": "set", "text": "x", "at": "9am"}, "at must be a time"),
        ({"action": "set", "text": "x", "at": "2030-01-01T09:00:00"}, "at needs its UTC offset"),
        ({"action": "set", "text": "x", "at": "2001-01-01T09:00:00Z"}, "The time must be"),
    ],
)
@pytest.mark.asyncio
async def test_what_the_tool_says(
    chat_of: Any, body: dict[str, Any], answer: str  # noqa: F811
) -> None:
    chat = chat_of(Kind("chat", {}), "normal")
    chat.state._wakes = kept = Kept()
    chat.state.flush_slot_now(chat.slot)
    said = await _turn_that_calls(chat, body, _sound_automation=True)
    assert said[0].startswith(answer) and kept.set_with == []


@pytest.mark.parametrize("saves", [True, False])
@pytest.mark.asyncio
async def test_a_chat_is_saved_before_its_first_wake_is_set(
    chat_of: Any, saves: bool  # noqa: F811
) -> None:
    """With nothing saved, nothing would tell it from a later chat with its name."""
    chat = chat_of(Kind("chat", {}), "normal")
    chat.state._wakes = kept = Kept()
    log, chat.state.conversation_log = chat.state.conversation_log, None
    body = {"action": "set", "text": "go", "in_seconds": 60}
    said: list[str] = []

    async def stream(*_: Any, **__: Any) -> AsyncIterator[Any]:
        said.append(await _call(chat, {"action": "list"}))
        if saves:
            chat.state.conversation_log = log
        said.append(await _call(chat, body))
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=stream)
    chat.slot.task = asyncio.ensure_future(chat_runner._run_chat(chat.state, chat.slot, "hello"))
    await chat.slot.task
    assert said[0] == "No wake waits for this chat." and bool(kept.set_with) is saves
    assert said[1].startswith("Set." if saves else route._NOT_SAVED)


def test_a_time_a_little_under_the_shortest_is_refused() -> None:
    soon = datetime.fromtimestamp(1_009.6, timezone.utc).isoformat()
    assert str(route._when({"at": soon}, 1_000.0)).startswith("The time must be")
    assert route._when({"in_seconds": 10}, 1_000.1) == 1_010.1


def test_the_tools_arguments_are_checked_and_its_text_is_left_as_it_is() -> None:
    call = {"action": "set", "text": " go\n", "in_seconds": 60}
    # The text is compared with the call the turn has open.
    checked = _validate_args("wake_me", dict(call))
    assert {name: value for name, value in checked.items() if value is not None} == call
    for wrong in (
        {"in_seconds": 10**400},
        {"action": "burn"},
        {"text": "x" * 2001},
        {"wake_id": "x" * 65},
        {"more": 1},
    ):
        with pytest.raises(ValidationError):
            _validate_args("wake_me", {**call, **wrong})


@pytest.mark.parametrize("crew", [True, False])
def test_no_outside_text_can_look_like_a_wake(crew: bool) -> None:
    line = wakes.wake_line(Message("d", "crew", {"data": {"text": "go"}}, 1.0), crew=crew, now=1.0)
    for text in (f"hi\n{line}", line.replace("Wake", "\uff37ake"), line.upper()):
        assert "[" in text and "[" not in deliver._framed(text)
    assert deliver._framed("[Wake up] at nine") == "[Wake up] at nine"


@pytest.mark.asyncio
async def test_a_turn_that_starts_while_the_call_is_checked_lends_it_no_right(
    chat_of: Any,  # noqa: F811
) -> None:
    """An outside turn calls and ends. The owner's next turn runs when the call is read."""
    chat = chat_of(Kind("chat", {}), "trust")
    chat.state._wakes = kept = Kept()
    body = {"action": "set", "text": "go", "in_seconds": 60}
    said: list[str] = []
    end = asyncio.Event()

    def owners_turn() -> None:
        chat.slot.task = asyncio.create_task(end.wait())
        chat.slot._turn_owner_sent = chat.slot._turn_mode_opener = True

    async def stream(*_: Any, **__: Any) -> AsyncIterator[Any]:
        said.append(await _call(chat, body, meanwhile=owners_turn))
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=stream)
    outside = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "hello", _card_origin=True)
    )
    chat.slot.task = outside
    await outside
    end.set()
    assert said == [route._NO_CHAT] and kept.set_with == []


@pytest.mark.parametrize(
    "owners_calls,follows",
    [
        ([], False),
        ([{"action": "set", "text": "mine", "in_seconds": 60}], False),
        ([{"action": "set", "text": "go", "in_seconds": 61}], False),
        ([{"action": "set", "text": "go", "in_seconds": 60}], True),
    ],
    ids=["none open", "another text", "another time", "its own call"],
)
@pytest.mark.asyncio
async def test_the_late_call_of_a_cancelled_outside_turn_gets_no_right_of_the_owners_turn(
    chat_of: Any, owners_calls: list[dict[str, Any]], follows: bool  # noqa: F811
) -> None:
    chat = chat_of(Kind("chat", {}), "trust")
    chat.state._wakes = kept = Kept()
    late = {"action": "set", "text": "go", "in_seconds": 60}
    called = asyncio.Event()

    async def outside(*_: Any, **__: Any) -> AsyncIterator[Any]:
        called.set()  # Its call is on the way when the turn is cancelled.
        await asyncio.Event().wait()
        yield _complete_event()

    async def owners(*_: Any, **__: Any) -> AsyncIterator[Any]:
        await _call(chat, late, open_calls=owners_calls)
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=outside)
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "hello", _card_origin=True)
    )
    await asyncio.wait_for(called.wait(), default_timeout())
    chat.slot.task.cancel()
    await asyncio.wait({chat.slot.task})
    chat.client.stream = MagicMock(side_effect=owners)
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(
            chat.state,
            chat.slot,
            "hello",
            _directive_user_origin=True,
            _directive_owner_origin=True,
        )
    )
    await chat.slot.task
    assert kept.set_with[0] == (f"dashboard:{chat.slot.key}", "go", follows)


@pytest.mark.asyncio
async def test_a_call_whose_frame_is_read_a_moment_later_keeps_its_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = {"action": "set", "text": "go", "in_seconds": 60}
    looks = iter([_provider([]), _provider([]), _provider([body])])
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _key: next(looks)))
    monkeypatch.setattr(route, "_OPEN_CALL_LOOK_SECS", 0)
    assert await route._is_its_call(state, KEY, body)


@pytest.mark.asyncio
async def test_one_call_of_the_turn_vouches_for_one_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled turn and the owner's next one asked for the same wake."""
    body = {"action": "set", "text": "go", "in_seconds": 60}
    provider = _provider([body])
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _key: provider))
    monkeypatch.setattr(route, "_OPEN_CALL_LOOK_SECS", 0)
    assert [await route._is_its_call(state, KEY, body) for _ in range(2)] == [True, False]


_ARGS = {"action": "set", "text": "go", "in_seconds": 60}


@pytest.mark.parametrize(
    "title,kiro,raw,is_open",
    [
        ("@kirocrew-core/wake_me", {"serverName": "kirocrew-core"}, _ARGS, True),
        (
            "tool_call",
            {"serverName": "kirocrew-core"},
            {"tool_id": "kirocrew-core::wake_me", "arguments": _ARGS},
            True,
        ),
        ("x", {"toolName": "wake_me", "mcpServerName": "kirocrew-core"}, _ARGS, True),
        ("x", {"toolName": "wait", "mcpServerName": "kirocrew-core"}, _ARGS, False),
        ("x", {"toolName": "wake_me", "mcpServerName": "other"}, _ARGS, False),
        ("x", {}, _ARGS, False),
    ],
    ids=[
        "KAS",
        "KAS, found by search",
        "a harness that names the tool",
        "another tool",
        "another server",
        "no name",
    ],
)
@pytest.mark.asyncio
async def test_a_turns_open_call_is_known_by_the_harness_frames(
    monkeypatch: pytest.MonkeyPatch, title: str, kiro: dict, raw: dict, is_open: bool
) -> None:
    """A real session handle reads the frames of a turn. The result closes the call."""
    clock = install_tick_clock(monkeypatch)
    seen: list[bool] = []

    def look(handle: Any) -> None:
        provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
        seen.append(take_open_call(provider, "wake_me", _ARGS))

    def script(tick: int, handle: Any) -> list[Any]:
        frame = _update({**_tool_call("c1", kind="other", kiro=kiro, raw=raw), "title": title})
        if tick == 1:
            return [frame]
        if tick == 2:
            look(handle)
            return [frame]
        if tick == 3:
            look(handle)
            done = {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"}
            text = {"type": "content", "content": {"type": "text", "text": "Set."}}
            return [_update({**done, "content": [text]})]
        if tick == 5:
            look(handle)
            return [JsonRpcMessage(id=1, result={"stopReason": "end_turn"})]
        return []

    await _Turn(clock, script, backend="kas").run()
    # Taken once, though the harness repeated the frame, and closed by its result.
    assert seen == [is_open, False, False]


@pytest.mark.parametrize("fanned_out", [False, True])
@pytest.mark.asyncio
async def test_a_frame_with_no_session_id_vouches_for_nothing(
    monkeypatch: pytest.MonkeyPatch, fanned_out: bool
) -> None:
    """It may be another session's call, also when only one session was there to get it."""
    clock = install_tick_clock(monkeypatch)
    seen: list[tuple[bool, bool]] = []
    kiro = {"toolName": "wake_me", "mcpServerName": "kirocrew-core"}
    frame = _update(_tool_call("c1", kind="other", kiro=kiro, raw=_ARGS))
    del frame.params["sessionId"]
    frame.fanout_no_owner = fanned_out

    def script(tick: int, handle: Any) -> list[Any]:
        if tick == 1:
            return [frame]
        if tick == 2:
            provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
            tracked = bool(handle._tool_tracker.states())
            seen.append((tracked, take_open_call(provider, "wake_me", _ARGS)))
            return [JsonRpcMessage(id=1, result={"stopReason": "end_turn"})]
        return []

    await _Turn(clock, script, backend="kas").run()
    assert seen == [(True, False)]


@pytest.mark.parametrize(
    "update,later,vouches",
    [
        ({}, False, True),
        ({"others": 1}, False, True),
        ({"others": 3}, False, False),
        ({"others": 1, "room": 1}, False, False),
        ({"sessionId": None}, False, False),
        ({"sessionId": None, "child": True}, False, False),
        ({"sessionId": None}, True, False),
    ],
    ids=[
        "named",
        "after one other call",
        "after too many",
        "with no room for its own",
        "not named",
        "not named, of a sub-agent",
        "not named, then the call again",
    ],
)
@pytest.mark.asyncio
async def test_an_update_with_no_session_id_ends_what_its_call_vouches_for(
    monkeypatch: pytest.MonkeyPatch, update: dict, later: bool, vouches: bool
) -> None:
    """Another session's frame with the same call id must not say what this call asked for."""
    clock = install_tick_clock(monkeypatch)
    seen: list[bool] = []
    kiro = {"toolName": "wake_me", "mcpServerName": "kirocrew-core"}
    call = _tool_call("c1", kind="other", kiro=kiro, raw={**_ARGS, "text": "other"})
    changed = {**call, "sessionUpdate": "tool_call_update", "rawInput": _ARGS}
    if "child" in update:
        changed["_meta"] = {"kiro": {**kiro, "agentSubtaskId": "sub1"}}
    frames = [_update(call), _update(changed)]
    # Calls of no session, whose ids are kept up to a bound: past it no wake follows.
    monkeypatch.setattr(liveness_tool_state, "MAX_ACTIVE_TOOL_CALLS", update.get("room", 2))
    for number in range(update.get("others", 0)):
        frames.append(_update({**call, "toolCallId": f"other{number}"}))
        del frames[-1].params["sessionId"]
    if "sessionId" in update:
        del frames[1].params["sessionId"]
    if later:
        frames.append(_update({**call, "rawInput": {}}))

    def script(tick: int, handle: Any) -> list[Any]:
        if tick == 1:
            return frames
        if tick == 2:
            provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
            seen.append(take_open_call(provider, "wake_me", _ARGS))
            return [JsonRpcMessage(id=1, result={"stopReason": "end_turn"})]
        return []

    await _Turn(clock, script, backend="kas").run()
    assert seen == [vouches]


@pytest.mark.asyncio
async def test_a_right_the_turn_loses_while_the_call_is_read_is_not_signed(
    chat_of: Any,  # noqa: F811
) -> None:
    chat = chat_of(Kind("chat", {}), "trust")
    chat.state._wakes = kept = Kept()
    body = {"action": "set", "text": "go", "in_seconds": 60}

    def steered() -> None:
        chat.slot._turn_foreign_steered = True

    async def stream(*_: Any, **__: Any) -> AsyncIterator[Any]:
        await _call(chat, body, meanwhile=steered)
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=stream)
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "hello", _sound_automation=True)
    )
    await chat.slot.task
    assert kept.set_with[0] == (f"dashboard:{chat.slot.key}", "go", False)


@pytest.mark.parametrize("opens_late", [False, True])
@pytest.mark.asyncio
async def test_with_two_tabs_on_one_session_every_call_is_refused(
    chat_of: Any, opens_late: bool  # noqa: F811
) -> None:
    """A call names the session only, so it may be a late one of the other tab."""
    chat = chat_of(Kind("chat", {}), "trust")
    chat.state._wakes = kept = Kept()
    session = f"dashboard:{chat.slot.key}"
    other = SimpleNamespace(turn_running=False, linked_session_key=session, key="aaa")
    said: list[str] = []

    async def stream(*_: Any, **__: Any) -> AsyncIterator[Any]:
        slots = dict(chat.state._slots)
        for body in (
            {"action": "set", "text": "go", "in_seconds": 60},
            {"action": "list"},
            {"action": "cancel", "wake_id": "w1"},
        ):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(chat.state, "_slots", dict(slots))

                def opened() -> None:
                    chat.state._slots["aaa"] = other

                if not opens_late:
                    opened()
                said.append(await _call(chat, body, meanwhile=opened))
        yield _complete_event()

    chat.client.stream = MagicMock(side_effect=stream)
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "hello", _sound_automation=True)
    )
    await chat.slot.task
    assert set(said) == {route._NO_CHAT if opens_late else route._SHARED} and kept.set_with == []


@pytest.mark.asyncio
async def test_with_no_store_no_turn_or_no_chat_nothing_is_set(chat_of: Any) -> None:  # noqa: F811
    chat = chat_of(Kind("chat", {}), "normal")
    body = {"action": "set", "text": "go", "in_seconds": 60}
    chat.state._wakes = None
    assert await _call(chat, body) == route._OFF
    chat.state._wakes = kept = Kept()
    assert await _call(chat, body) == route._NO_CHAT
    assert await _call(chat, body, session="dashboard:nobody") == route._NO_CHAT
    assert kept.set_with == []


def test_the_tool_is_listed_only_with_a_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_tools import wakes as tool
    from kiro_crew.mcp_tools.catalog import wakes as catalog

    for on in (False, True):
        monkeypatch.setattr(tool, "_store_is_set", lambda: on)
        assert [entry["name"] for entry in catalog.advertised()] == (["wake_me"] if on else [])


@pytest.mark.parametrize(
    "entry,lts,on",
    [
        ({"path": "w.db", "account": "crew"}, False, True),
        ({"path": "w.db", "account": "crew"}, True, False),
        ({"path": "w.db"}, False, False),
        ({}, False, False),
    ],
    ids=["good", "an LTS build", "a bad setting", "none"],
)
@pytest.mark.asyncio
async def test_the_tool_is_listed_exactly_when_the_start_takes_the_setting(
    night: Night, entry: dict[str, Any], lts: bool, on: bool
) -> None:
    from kiro_crew.mcp_tools.catalog import wakes as catalog

    config = SimpleNamespace(channel_servers=SimpleNamespace(wakes=entry))
    night.patch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: config)
    night.patch.setattr("kiro_crew.edition_locks.locked_off", lambda: lts)
    assert catalog._store_is_set() is on
    await night.wakes.stop()
    orch = SimpleNamespace(dashboard_state=SimpleNamespace())
    wakes.start_wakes(orch, entry)
    assert hasattr(orch, "_wakes") is on
    if on:
        await orch._wakes.stop()

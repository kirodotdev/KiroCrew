"""``question.requested`` and ``question.resolved`` on the owner's instance stream and on
the chat's own stream: ids and state words, one start and one end per question, nothing
of a chat the chat list leaves out, and a ``410`` after a restart that lost an end."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_questions as kit
from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_event_records as chat_records
from kiro_crew.dashboard import crew_api_chat_events as chat_events
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import crew_api_question_index as index
from kiro_crew.dashboard.crew_api_chat_event_records import ChatLog
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

client = kit.client  # the route fixture of the question routes
_hermetic_home = kit._hermetic_home


@pytest.fixture
def logs(client, tmp_path, monkeypatch) -> SimpleNamespace:
    """The two streams' logs of a gateway that publishes, with no chat stream open."""
    owner = InstanceLog(directory=tmp_path / "instance")
    chat = ChatLog(directory=tmp_path / "chat")
    monkeypatch.setattr(instance_events, "gateway_instance_log", lambda: owner)
    monkeypatch.setattr(chat_events, "gateway_chat_log", lambda: chat)
    monkeypatch.setattr(chat_records, "gateway_chat_log", lambda: chat)
    monkeypatch.setattr(chat_records, "_gateway", chat)
    monkeypatch.setattr(list_events, "_book_path", lambda: tmp_path / list_events.BOOK_FILE)
    list_events.serve(client.state)
    chat_events._chats(client.state).loaded = True
    return SimpleNamespace(owner=owner, chat=chat)


async def _settle(state: Any) -> None:
    while (task := turn_events._NEWEST.get(state)) is not None and not task.done():
        await await_until(task, what="the queued event lines")
    await kit._lines_written(state)


async def _open_chat_stream(client, logs) -> str:
    chat = await kit._chat_of(client)
    logs.chat.create(chat)
    chat_events.opened(client.state, chat)
    return chat


def _about_questions(log: Any, key: str) -> list[tuple[str, dict[str, Any]]]:
    lines = log.events_after(key, 0, 1000)["events"]
    return [(e["type"], e["data"]) for e in lines if e["type"].startswith("question.")]


async def _shut_down(client, logs) -> None:
    app = web.Application()
    app[events.CONVERSATIONS_KEY] = SimpleNamespace(events=InstanceLog(), instance=logs.owner)
    app["state"] = client.state
    await events.close_event_waits(app)


# -- what is written ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", index.KINDS)
@pytest.mark.parametrize("action", ["accept", "decline"])
async def test_a_start_and_an_end_reach_both_streams_as_ids(client, logs, kind, action):
    chat = await _open_chat_stream(client, logs)
    question = await kit._ask(client, kind)
    body = kit.ACCEPT[kind] if action == "accept" else {"action": action}
    status, row = await kit._answer(client, question, body)
    assert status == 200
    await _settle(client.state)
    ending = {"question_id": question, "state": row["state"]}
    if row["ended_reason"] is not None:
        ending["ended_reason"] = row["ended_reason"]
    asked = {"question_id": question, "kind": kind}
    assert _about_questions(logs.chat, chat) == [
        ("question.requested", asked),
        ("question.resolved", ending),
    ]
    assert _about_questions(logs.owner, OWNER_STREAM) == [
        ("question.requested", {"chat": chat, **asked}),
        ("question.resolved", {"chat": chat, **ending}),
    ]
    written = json.dumps(
        [logs.owner.events_after(OWNER_STREAM, 0, 99), logs.chat.events_after(chat, 0, 99)]
    )
    for text in (kit.LINK, "Really?", "Which colour?", "Red", "confirm", "probe", "deploy"):
        assert text not in written


@pytest.mark.asyncio
async def test_a_question_of_a_running_turn_names_the_turn_on_the_chats_stream(client, logs):
    chat = await _open_chat_stream(client, logs)
    slot = client.state._slots[kit.SLOT]
    chat_events.turn_started(client.state, slot, 7)
    question = await kit._ask(client, index.FORM)
    await kit._answer(client, question, {"action": "decline"})
    await _settle(client.state)
    assert [data["turn"] for _kind, data in _about_questions(logs.chat, chat)] == [7, 7]
    assert all("turn" not in data for _k, data in _about_questions(logs.owner, OWNER_STREAM))
    chat_events.turn_ended(client.state, slot, 7, "completed", replied=False)
    await _settle(client.state)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "end", "ending"), kit.ENDINGS)
async def test_every_ending_is_announced_once(client, logs, kind, end, ending):
    question = await kit._ask(client, kind)
    await end(client)
    await await_until(asyncio.gather(*client.turns, return_exceptions=True), what="the turn")
    # A late answer is refused and announces nothing more.
    assert (await kit._answer(client, question, kit.ACCEPT[kind]))[0] == 409
    await _settle(client.state)
    [_start, (name, data)] = _about_questions(logs.owner, OWNER_STREAM)
    assert name == "question.resolved"
    assert (data["state"], data["ended_reason"]) == ending


@pytest.mark.asyncio
@pytest.mark.parametrize("how", kit.HIDDEN)
async def test_a_chat_the_list_leaves_out_gets_no_event(client, logs, how):
    chat = await _open_chat_stream(client, logs)
    kit._hide(client.state._slots[kit.SLOT], how)
    await kit._elicit(client)
    client.state._slots[kit.SLOT]._approval_futures["rid"].set_result("decline")
    await await_until(client.turns[0])
    await _settle(client.state)
    assert _about_questions(logs.owner, OWNER_STREAM) == []
    assert _about_questions(logs.chat, chat) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("how", kit.HIDDEN)
async def test_a_chat_hidden_while_its_question_waits_gets_no_end(client, logs, how, closed):
    chat = await _open_chat_stream(client, logs)
    await kit._ask(client, index.FORM)
    await _settle(client.state)
    slot = client.state._slots[kit.SLOT]
    kit._hide(slot, how)
    if closed:
        del client.state._slots[kit.SLOT]
    slot._approval_futures["rid"].set_result("decline")
    await await_until(client.turns[0])
    await _settle(client.state)
    [question] = index.gateway_question_index(client.state).questions()
    assert question.state == "declined"
    for log, key in ((logs.owner, OWNER_STREAM), (logs.chat, chat)):
        assert [name for name, _data in _about_questions(log, key)] == ["question.requested"]


@pytest.mark.asyncio
async def test_a_chat_closed_while_its_question_waits_still_gets_the_end(client, logs):
    question = await kit._ask(client, index.FORM)
    await _settle(client.state)
    slot = client.state._slots.pop(kit.SLOT)
    slot._approval_futures["rid"].set_result("decline")
    await await_until(client.turns[0])
    await _settle(client.state)
    [(_name, asked), (name, ended)] = _about_questions(logs.owner, OWNER_STREAM)
    assert name == "question.resolved"
    assert (ended["question_id"], ended["chat"]) == (question, asked["chat"])
    assert (ended["state"], ended["ended_reason"]) == index.DECLINED


@pytest.mark.asyncio
async def test_with_no_chat_stream_open_only_the_owners_stream_is_written(client, logs):
    await kit._ask(client, index.FORM)
    await _settle(client.state)
    assert len(_about_questions(logs.owner, OWNER_STREAM)) == 1
    assert not logs.chat.directory.exists() or not list(logs.chat.directory.iterdir())


@pytest.mark.asyncio
async def test_a_browser_steps_card_on_a_dashboard_is_no_question(client, logs, monkeypatch):
    async def reached(_kind: str, _payload: Any) -> int:
        return 1

    monkeypatch.setattr(client.state, "deliver_ws_owners", reached)
    chat = await _open_chat_stream(client, logs)
    step = {"method": "Storage.getCookies"}
    opened = await browser_card_ask.open_card(client.state, kit.SESSION, "cdp", step)
    assert opened["code"] == "needs_approval"
    assert await kit._listed(client) == []
    ask_id = opened["ask_id"]
    asked = client.state._agent_asks[ask_id]["questions"][0]["question"]
    assert client.state.resolve_question(ask_id, {asked: browser_card_ask.ALLOW}) is True
    outcome = await client.state.wait_agent_ask(ask_id, kit.SESSION, 0)
    assert outcome["status"] == "answered"
    # ``None``: the step may run.
    approval = (client.state, kit.SESSION, "cdp", step, ask_id)
    assert browser_card_ask.take_approval(*approval) is None
    await _settle(client.state)
    assert index.gateway_question_index(client.state).questions() == []
    assert _about_questions(logs.owner, OWNER_STREAM) == []
    assert _about_questions(logs.chat, chat) == []


def test_no_app_scope_reads_the_question_events() -> None:
    assert not {"question.requested", "question.resolved"} & set(events.INSTANCE_EVENT_SCOPES)


@pytest.mark.asyncio
async def test_an_event_that_cannot_be_written_never_changes_the_answer(client, logs, monkeypatch):
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no events")

    monkeypatch.setattr(list_events, "_chain", broken)
    monkeypatch.setattr(chat_events, "question_event", broken)
    await kit._elicit(client)
    [row] = await kit._listed(client)
    status, _body = await kit._answer(client, row["id"], kit.ACCEPT[index.FORM])
    assert status == 200
    await await_until(client.turns[0])
    client.sent.assert_awaited_once_with("rid", "accept", {"confirm": True})


@pytest.mark.asyncio
async def test_a_question_follows_the_chat_lists_that_were_taken_before_it(
    client, logs, monkeypatch
):
    """Its reader has heard of the chat, and of what it was called then."""
    monkeypatch.setattr(list_events, "SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    slot = client.state._slots[kit.SLOT]

    def takes(row: "dict[str, Any]") -> None:
        list_events.observe(client.state, [{**client.state.serialize_slot(slot), **row}])

    takes({})
    question = await kit._ask(client, index.FORM)
    takes({"running": True})
    assert (await kit._answer(client, question, {"action": "decline"}))[0] == 200
    await _settle(client.state)
    told = [line["type"] for line in logs.owner.events_after(OWNER_STREAM, 0, 1000)["events"]]
    assert told == ["chat.created", "question.requested", "chat.updated", "question.resolved"]


# -- a disk that stalls --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stalled_write_bounds_the_lines_and_loses_no_question(client, logs, monkeypatch):
    monkeypatch.setattr(list_events, "QUEUE_MAX", 4)
    first = await kit._ask(client, index.FORM)
    await _settle(client.state)
    stalled = asyncio.Event()
    list_events._chain(client.state, stalled.wait, on_loop=True)
    before = len(turn_events._PENDING_WRITES)
    for number in range(12):
        await kit._elicit(client, f"rid-{number}")
    asked = [row["id"] for row in await kit._listed(client)]
    assert asked[0] == first and len(asked) == 13
    # Neither a read nor an answer waits for the disk.
    for question in (first, asked[1], asked[12]):
        assert (await kit._answer(client, question, {"action": "decline"}))[0] == 200
    # The lines up to the bound, and the one that marks the stream lost.
    assert len(turn_events._PENDING_WRITES) - before == list_events.QUEUE_MAX + 1

    queued: list[Any] = []
    chain = list_events._chain
    monkeypatch.setattr(list_events, "_chain", lambda *a, **k: queued.append(a) or chain(*a, **k))
    stalled.set()
    await _settle(client.state)
    # Nothing is queued for the questions that still wait.
    assert queued == []
    assert not index.gateway_question_index(client.state).lines.dropped
    with pytest.raises(Resync):
        logs.owner.events_after(OWNER_STREAM, 1, 100)
    waiting = [row["id"] for row in await kit._listed(client)]
    assert waiting == asked[2:12]

    # A reader that starts again hears the end of a question whose start was dropped,
    # and of a new one its start.
    cursor = logs.owner.events_after(OWNER_STREAM, None, 1)["latest_seq"]
    assert (await kit._answer(client, waiting[-1], {"action": "decline"}))[0] == 200
    await kit._elicit(client, "rid-new")
    await _settle(client.state)
    new = (await kit._listed(client))[-1]["id"]
    lines = logs.owner.events_after(OWNER_STREAM, cursor, 100)["events"]
    chat = await kit._chat_of(client)
    assert [(e["type"], e["data"]["question_id"], e["data"]["chat"]) for e in lines] == [
        ("question.resolved", waiting[-1], chat),
        ("question.requested", new, chat),
    ]


@pytest.mark.asyncio
async def test_a_hidden_chats_dropped_question_is_not_announced_later(client, logs, monkeypatch):
    monkeypatch.setattr(list_events, "QUEUE_MAX", 1)
    stalled = asyncio.Event()
    list_events._chain(client.state, stalled.wait, on_loop=True)
    await kit._elicit(client, "rid-0")
    await kit._elicit(client, "rid-1")
    kit._hide(client.state._slots[kit.SLOT], kit.HIDDEN[0])
    stalled.set()
    await _settle(client.state)
    dropped = index.gateway_question_index(client.state).questions()[1]
    assert (dropped.state, dropped.told, dropped.chat) == (index.PENDING, None, None)
    cursor = logs.owner.events_after(OWNER_STREAM, None, 1)["latest_seq"]
    client.state._slots[kit.SLOT]._approval_futures["rid-1"].set_result("decline")
    await await_until(client.turns[1])
    await _settle(client.state)
    # A reader that saw it in the list before it was hidden reads the list again.
    with pytest.raises(Resync):
        logs.owner.events_after(OWNER_STREAM, cursor, 100)
    assert _named(logs, dropped.id) == []


@pytest.mark.asyncio
async def test_a_chat_hidden_while_the_disk_stalls_is_not_named(client, logs):
    stalled = asyncio.Event()
    list_events._chain(client.state, stalled.wait, on_loop=True)
    question = await kit._ask(client, index.FORM)
    client.state._slots[kit.SLOT]._approval_futures["rid"].set_result("decline")
    await await_until(client.turns[0])
    kit._hide(client.state._slots[kit.SLOT], kit.HIDDEN[0])
    stalled.set()
    await _settle(client.state)
    assert _named(logs, question) == []


@pytest.mark.asyncio
async def test_a_gateway_with_no_event_stream_keeps_no_ended_question(client, logs):
    list_events.stop(client.state)
    for _ in range(3):
        question = await kit._ask(client, index.FORM)
        assert (await kit._answer(client, question, {"action": "decline"}))[0] == 200
        await await_until(client.turns[-1])
    kept = index.gateway_question_index(client.state)
    assert (kept.unwritten, kept.waiting(), kept.lines.queued) == ([], [], 0)


# Each thing that happens to a question, on each state of the disk: the lines that wait,
# what the question keeps, and what a reader is told.

BOUND = 4
R, E = "question.requested", "question.resolved"
STAGES = {
    "opened": None,
    "answered": index.ANSWERED,
    "cancelled": index.TOOL_CANCELLED,
    "timed-out": index.TIMED_OUT,
    "chat-deleted": index.TOOL_CANCELLED,
    "gateway-stops": None,
}
#: By disk and stage: the lines that wait just after it, the events that name the
#: question once the disk is back, and whether the reader is told to read the list again.
CELLS = {
    "disk-ok": {
        "opened": (0, [R], False),
        "answered": (0, [R, E], False),
        "cancelled": (0, [R, E], False),
        "timed-out": (0, [R, E], False),
        "chat-deleted": (0, [R, E], False),
        "gateway-stops": (0, [R], True),
    },
    "stalled": {
        "opened": (1, [R], False),
        "answered": (2, [R, E], False),
        "cancelled": (2, [R, E], False),
        "timed-out": (2, [R, E], False),
        "chat-deleted": (2, [], True),
        "gateway-stops": (1, [], True),
    },
    "full": {stage: (BOUND + 1, [], True) for stage in STAGES},
    "recovered": {
        "opened": (0, [R], False),
        "answered": (0, [E], False),
        "cancelled": (0, [E], False),
        "timed-out": (0, [E], False),
        "chat-deleted": (0, [], True),
        "gateway-stops": (0, [], True),
    },
}


def _named(logs, question: str) -> list[str]:
    """The events on the owner's stream that name *question*."""
    lines = logs.owner._lines(OWNER_STREAM)
    return [e["type"] for e in lines if e.get("data", {}).get("question_id") == question]


class _Reader:
    """An owner's client: it reads the list, then follows the events, and reads the list
    again when it is told to."""

    def __init__(self, client, logs) -> None:
        self.client, self.logs = client, logs
        self.waiting: set[str] = set()
        self.cursor = 0

    async def read_the_list(self) -> None:
        self.cursor = self.logs.owner.events_after(OWNER_STREAM, None, 1)["latest_seq"]
        self.waiting = {row["id"] for row in await kit._listed(self.client)}

    async def follow(self) -> bool:
        """Catch up; whether the list had to be read again."""
        try:
            lines = self.logs.owner.events_after(OWNER_STREAM, self.cursor, 1000)["events"]
        except Resync:
            await self.read_the_list()
            return True
        for line in lines:
            self.cursor = line["seq"]
            (self.waiting.add if line["type"] == R else self.waiting.discard)(
                line["data"]["question_id"]
            )
        return False


async def _happen(client, stage: str, question: str) -> None:
    if stage == "answered":
        answer = kit.ACCEPT[index.CHOICE]
        assert (await kit._answer(client, question, answer))[0] == 200
    elif stage == "timed-out":
        await kit._card_reason(client, "expired")
    elif stage in ("cancelled", "chat-deleted"):
        if stage == "chat-deleted":
            del client.state._slots[kit.SLOT]
        await kit._card_withdrawn(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("disk", CELLS)
async def test_every_stage_of_a_question_on_every_state_of_the_disk(
    client, logs, monkeypatch, disk, stage
):
    monkeypatch.setattr(list_events, "QUEUE_MAX", BOUND)
    state, kept = client.state, index.gateway_question_index(client.state)
    logs.owner.prepare_if_open()
    reader, back = _Reader(client, logs), asyncio.Event()
    if disk != "disk-ok":
        list_events._chain(state, back.wait, on_loop=True)
    before = len(turn_events._PENDING_WRITES)
    if disk in ("full", "recovered"):
        for number in range(BOUND):
            await kit._elicit(client, f"other-{number}", slot="other")
        await kit._elicit(client, "other-dropped", slot="other")
    # A question that opens on a disk that is back was not there while it stalled.
    late = disk == "recovered" and stage == "opened"
    if late:
        back.set()
        await _settle(state)
        await reader.read_the_list()
    assert await kit._card(client) == 1
    question = kept.questions()[-1]
    if disk == "recovered":
        back.set()
        await _settle(state)
    if disk == "disk-ok":
        await _settle(state)
    if not late:
        # The reader knows the question from the list, whatever the events told.
        await reader.read_the_list()
        assert question.id in reader.waiting

    lines, named, again = CELLS[disk][stage]
    if stage == "gateway-stops":
        assert kept.lines.queued + bool(kept.lines.dropped) == lines
        monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", 0)
        assert _named(logs, question.id) == named
        cursor = logs.owner.events_after(OWNER_STREAM, None, 1)["latest_seq"]
        await _shut_down(client, logs)
        with pytest.raises(Resync):
            InstanceLog(directory=logs.owner.directory).events_after(OWNER_STREAM, cursor, 10)
        back.set()
        await _settle(state)
        return

    await _happen(client, stage, question.id)
    if disk in ("disk-ok", "recovered"):
        await _settle(state)
        assert not turn_events._PENDING_WRITES
    else:
        assert len(turn_events._PENDING_WRITES) - before == lines
    assert kept.lines.queued + bool(kept.lines.dropped) == lines
    # What the question keeps: its slot, text and engine id go when it ends.
    ending = STAGES[stage]
    if ending is not None:
        assert (question.state, question.ended_reason) == ending
        assert (question.slot, question.future, question.view) == (None, None, {})
        assert (question.request_id, question.mid) == ("", "")
    assert kept.unwritten == []

    back.set()
    await _settle(state)
    assert (kept.lines.queued, kept.lines.dropped) == (0, 0)
    assert await reader.follow() is again
    assert _named(logs, question.id) == named
    assert reader.waiting == {row["id"] for row in await kit._listed(client)}
    assert (question.id in reader.waiting) is (ending is None)


# -- a gateway that stops ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["waiting", "ended-while-stopping", "start-still-queued"])
async def test_a_question_without_a_written_end_makes_readers_resync(client, logs, when):
    chat = await _open_chat_stream(client, logs)
    gate = asyncio.Event()
    if when == "start-still-queued":
        list_events._chain(client.state, gate.wait, on_loop=True)
    question = await kit._ask(client, index.FORM)
    if when != "start-still-queued":
        await _settle(client.state)
    if when != "waiting":
        list_events.stop(client.state)
        await kit._answer(client, question, {"action": "decline"})
    gate.set()
    await _shut_down(client, logs)
    with pytest.raises(Resync):
        InstanceLog(directory=logs.owner.directory).events_after(OWNER_STREAM, 1, 10)
    with pytest.raises(Resync):
        ChatLog(directory=logs.chat.directory).events_after(chat, 1, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["waiting", "ended-while-stopping"])
@pytest.mark.parametrize("seen", [False, True])
async def test_a_question_seen_once_its_chat_was_shown_is_owed_its_end(client, logs, seen, ended):
    logs.owner.prepare_if_open()
    slot = client.state.get_or_create_slot(kit.SLOT, origin=kit.SlotOrigin.USER)
    kit._hide(slot, "crew-api-turn")
    await kit._elicit(client)
    await _settle(client.state)
    slot._dashboard_card_exempt = False
    if seen:
        assert len(await kit._listed(client)) == 1
    if ended != "waiting":
        list_events.stop(client.state)
        slot._approval_futures["rid"].set_result("decline")
        await await_until(client.turns[0])
    cursor = logs.owner.events_after(OWNER_STREAM, None, 1)["latest_seq"]
    await _shut_down(client, logs)
    after = InstanceLog(directory=logs.owner.directory)
    if seen:
        with pytest.raises(Resync):
            after.events_after(OWNER_STREAM, cursor, 10)
    else:
        assert after.events_after(OWNER_STREAM, cursor, 10)["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [False, True])
async def test_with_no_question_waiting_a_clean_stop_keeps_every_cursor(client, logs, asked):
    chat = await _open_chat_stream(client, logs)
    logs.owner.prepare_if_open()
    if asked:
        question = await kit._ask(client, index.FORM)
        await kit._answer(client, question, {"action": "decline"})
        await await_until(client.turns[0])
        await _settle(client.state)
    await _shut_down(client, logs)
    lines = 2 if asked else 0
    after = InstanceLog(directory=logs.owner.directory).events_after(OWNER_STREAM, lines, 10)
    assert (after["events"], after["latest_seq"]) == ([], lines)
    after = ChatLog(directory=logs.chat.directory).events_after(chat, lines, 10)
    assert (after["events"], after["latest_seq"]) == ([], lines)

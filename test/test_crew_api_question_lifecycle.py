"""One question card from its creation to its end, and two things that meet on the way:
what the owner's list shows, which events both streams get and in which order, and what
the waiting tool call is told."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import test_crew_api_question_events as events_kit
import test_crew_api_questions as kit

from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_question_index as index
from kiro_crew.dashboard import interaction_coordinator as coordinator
from kiro_crew.dashboard.crew_api_chat_event_records import ChatLog
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import async_wait_until, await_until

client = kit.client  # the route fixture of the question routes
_hermetic_home = kit._hermetic_home
logs = events_kit.logs

ANSWERS = {"Which colour?": "Blue", "Toppings?": "Cheese"}
START, END = "question.requested", "question.resolved"


class _Clock:
    now = 5000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    """The clock a card's deadline is measured on."""
    clock = _Clock()
    monkeypatch.setattr(coordinator, "_monotonic", clock)
    return clock


async def _written(client, logs, chat: str) -> tuple[list[Any], list[Any]]:
    """The question events of the owner's stream and of the chat's, as id and state."""
    await events_kit._settle(client.state)
    owner, own = (
        [
            (name, data["question_id"], data.get("state"), data.get("ended_reason"))
            for name, data in events_kit._about_questions(log, key)
        ]
        for log, key in ((logs.owner, OWNER_STREAM), (logs.chat, chat))
    )
    return owner, own


def _both(question: str, ending: index.Ending) -> list[Any]:
    return [(START, question, None, None), (END, question, *ending)]


async def _told(client) -> str:
    outcome = await client.state.wait_agent_ask("a1", kit.SESSION, 1)
    return outcome["status"]


async def _refused_late(client, question: str, ending: index.Ending) -> None:
    status, body = await kit._answer(client, question, kit.ACCEPT[index.CHOICE])
    assert (status, body["error"]["code"]) == (409, "question_already_resolved")
    assert (body["error"]["state"], body["error"].get("ended_reason")) == ending


def _on_send(client, monkeypatch, happens: Any, reached: int = 1) -> None:
    """Run *happens* while the card is on its way to the dashboard's sockets."""

    async def deliver(_kind: str, _payload: Any) -> int:
        await happens()
        return reached

    monkeypatch.setattr(client.state, "deliver_ws_owners", deliver)


def _on_judge(client, monkeypatch, happens: Any, watches: bool = True) -> None:
    """Run *happens* while the owner's last read of the list is judged, as no dashboard
    was reached."""

    async def judge(*_args: Any) -> bool:
        await happens()
        return watches

    monkeypatch.setattr(coordinator, "owner_read_covers", judge)


# -- one thing at a time ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_card_is_recorded_when_its_send_ends_not_before(client, logs, monkeypatch):
    chat = await events_kit._open_chat_stream(client, logs)
    during: list[Any] = []

    async def look() -> None:
        during.append(await kit._listed(client))
        during.append(await _written(client, logs, chat))
        during.append((await client.state.wait_agent_ask("a1", kit.SESSION, 0))["status"])

    _on_send(client, monkeypatch, look)
    assert await kit._card(client) == 1
    assert during == [[], ([], []), "pending"]
    [row] = await kit._listed(client)
    started = [(START, row["id"], None, None)]
    assert await _written(client, logs, chat) == (started, started)


@pytest.mark.asyncio
async def test_a_card_on_a_dashboard_waits_until_another_window_answers(client, logs, monkeypatch):
    chat = await events_kit._open_chat_stream(client, logs)

    async def nothing() -> None:
        return None

    _on_send(client, monkeypatch, nothing)
    question = await kit._ask(client, index.CHOICE)
    assert (await client.state.wait_agent_ask("a1", kit.SESSION, 0))["status"] == "pending"
    assert client.state.resolve_question("a1", ANSWERS) is True
    both = _both(question, index.ANSWERED)
    assert await _written(client, logs, chat) == (both, both)
    assert [row["id"] for row in await kit._listed(client, state="answered")] == [question]
    assert (await client.state.wait_agent_ask("a1", kit.SESSION, 1))["answers"] == ANSWERS


@pytest.mark.asyncio
async def test_a_card_whose_deadline_passed_reads_expired(client, logs, clock):
    chat = await events_kit._open_chat_stream(client, logs)
    question = await kit._ask(client, index.CHOICE)
    clock.now += client.state._AGENT_ASK_WINDOW_DEFAULT
    assert await _told(client) == "expired"
    both = _both(question, index.TIMED_OUT)
    assert await _written(client, logs, chat) == (both, both)
    assert [row["id"] for row in await kit._listed(client, state="expired")] == [question]
    await _refused_late(client, question, index.TIMED_OUT)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["hidden", "closed"])
async def test_a_card_of_a_chat_that_leaves_the_list_still_waits(client, logs, how):
    chat = await events_kit._open_chat_stream(client, logs)
    question = await kit._ask(client, index.CHOICE)
    await events_kit._settle(client.state)
    if how == "hidden":
        kit._hide(client.state._slots[kit.SLOT], "incognito")
    else:
        del client.state._slots[kit.SLOT]
    assert (await kit._get(client, f"{kit.LIST}/{question}"))[0] == 404
    assert client.state.resolve_question("a1", ANSWERS) is True
    assert await _told(client) == "answered"
    both = _both(question, index.ANSWERED)
    owner, own = await _written(client, logs, chat)
    assert owner == (both if how == "closed" else both[:1])
    assert own == both[:1]
    if how == "closed":
        client.state.get_or_create_slot(kit.SLOT, origin=SlotOrigin.USER)
        assert [row["id"] for row in await kit._listed(client, state="answered")] == [question]


@pytest.mark.asyncio
async def test_a_card_that_waits_when_the_gateway_restarts_makes_readers_resync(client, logs):
    chat = await events_kit._open_chat_stream(client, logs)
    question = await kit._ask(client, index.CHOICE)
    started = [(START, question, None, None)]
    assert await _written(client, logs, chat) == (started, started)
    await events_kit._shut_down(client, logs)
    with pytest.raises(Resync):
        InstanceLog(directory=logs.owner.directory).events_after(OWNER_STREAM, 1, 10)
    with pytest.raises(Resync):
        ChatLog(directory=logs.chat.directory).events_after(chat, 1, 10)
    del client.state.__dict__["_crew_api_question_index"]
    assert (await kit._get(client, f"{kit.LIST}/{question}"))[0] == 404


# -- settled before its send ended -------------------------------------------------------


MEANWHILE = {
    "answered": ("answered", index.ANSWERED),
    "dismissed": ("dismissed", index.DISMISSED),
    "composer": ("composer", index.SUPERSEDED),
    "queued": ("queued", index.SUPERSEDED),
    "stop": ("withdrawn", index.TURN_CANCELLED),
    "deadline": ("expired", index.TIMED_OUT),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("seen", [True, False], ids=["seen", "unseen"])
@pytest.mark.parametrize("during", ["send", "judge"])
@pytest.mark.parametrize("what", MEANWHILE)
async def test_a_card_settled_before_its_send_ends_has_one_start_then_one_end(
    client, logs, clock, monkeypatch, what, during, seen
):
    chat = await events_kit._open_chat_stream(client, logs)
    state = client.state
    told, ending = MEANWHILE[what]

    async def settle() -> None:
        if what == "stop":
            assert state.cancel_questions_for_slot(kit.SLOT) == 1
        elif what == "deadline":
            # A retried open collects the card by its id and waits on it already.
            clock.now += state._AGENT_ASK_WINDOW_DEFAULT
            assert await _told(client) == "expired"
        else:
            answers = ANSWERS if what == "answered" else None
            assert state.resolve_question("a1", answers, reason=what) is True

    if during == "send":
        _on_send(client, monkeypatch, settle, reached=int(seen))
    else:
        _on_judge(client, monkeypatch, settle, watches=seen)
    assert await kit._card(client) == 1

    assert await kit._listed(client) == []
    [row] = await kit._listed(client, state=ending[0])
    assert (row["state"], row["ended_reason"]) == ending
    both = _both(row["id"], ending)
    assert await _written(client, logs, chat) == (both, both)
    outcome = await state.wait_agent_ask("a1", kit.SESSION, 1)
    assert outcome["status"] == told
    assert outcome["answers"] == (ANSWERS if what == "answered" else {})
    await _refused_late(client, row["id"], ending)
    assert await _written(client, logs, chat) == (both, both)


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["send", "judge"])
@pytest.mark.parametrize("answered", [False, True], ids=["waiting", "answered-first"])
async def test_a_tool_cancelled_before_the_send_ends_leaves_no_question(
    client, logs, monkeypatch, during, answered
):
    chat = await events_kit._open_chat_stream(client, logs)

    async def withdraw() -> None:
        if answered:
            assert client.state.resolve_question("a1", ANSWERS) is True
        assert client.state.withdraw_agent_ask("a1", kit.SESSION) is True

    (_on_send if during == "send" else _on_judge)(client, monkeypatch, withdraw)
    assert await kit._card(client) == 0
    assert index.gateway_question_index(client.state).questions() == []
    assert await _written(client, logs, chat) == ([], [])
    assert await client.state.wait_agent_ask("a1", kit.SESSION, 0) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["hidden", "closed"])
async def test_a_card_answered_in_a_chat_gone_before_the_send_ends_is_nowhere(
    client, logs, monkeypatch, how
):
    chat = await events_kit._open_chat_stream(client, logs)

    async def answer_and_leave() -> None:
        assert client.state.resolve_question("a1", ANSWERS) is True
        if how == "hidden":
            kit._hide(client.state._slots[kit.SLOT], "incognito")
        else:
            del client.state._slots[kit.SLOT]

    _on_send(client, monkeypatch, answer_and_leave)
    assert await kit._card(client) == 1
    for state in index.STATES:
        assert await kit._listed(client, state=state) == []
    for question in index.gateway_question_index(client.state).questions():
        assert (await kit._get(client, f"{kit.LIST}/{question.id}"))[0] == 404
    assert await _written(client, logs, chat) == ([], [])
    assert await _told(client) == "answered"


@pytest.mark.asyncio
async def test_a_card_answered_while_the_gateway_stops_owes_no_end(client, logs, monkeypatch):
    chat = await events_kit._open_chat_stream(client, logs)
    logs.owner.prepare_if_open()

    async def answer_and_stop() -> None:
        assert client.state.resolve_question("a1", ANSWERS) is True
        list_events.stop(client.state)

    _on_send(client, monkeypatch, answer_and_stop)
    assert await kit._card(client) == 1
    assert await _written(client, logs, chat) == ([], [])
    assert not index.unfinished(client.state)
    assert await _told(client) == "answered"
    await events_kit._shut_down(client, logs)
    after = InstanceLog(directory=logs.owner.directory).events_after(OWNER_STREAM, 0, 10)
    assert (after["events"], after["latest_seq"]) == ([], 0)


@pytest.mark.asyncio
async def test_a_card_answered_while_its_start_is_queued_keeps_the_order(client, logs):
    chat = await events_kit._open_chat_stream(client, logs)
    gate = asyncio.Event()
    list_events._chain(client.state, gate.wait, on_loop=True)
    question = await kit._ask(client, index.CHOICE)
    status, _row = await kit._answer(client, question, kit.ACCEPT[index.CHOICE])
    assert status == 200
    assert events_kit._about_questions(logs.owner, OWNER_STREAM) == []
    gate.set()
    both = _both(question, index.ANSWERED)
    assert await _written(client, logs, chat) == (both, both)
    assert await _told(client) == "answered"


# -- the card of ``POST /api/ask-question``, whose wait cancels its future -----------------


async def _blocking(client, monkeypatch) -> tuple[Any, str, list[Any]]:
    """A blocking card that waits: its call, its id, and the timers the call set."""
    loop, timers = asyncio.get_running_loop(), []
    call_at = loop.call_at

    def noted(when: float, callback: Any, *args: Any, **kwargs: Any) -> Any:
        handle = call_at(when, callback, *args, **kwargs)
        if asyncio.current_task() is call:
            timers.append((handle, callback, args))
        return handle

    monkeypatch.setattr(loop, "call_at", noted)
    call = asyncio.ensure_future(client.state.request_question("b1", kit.SLOT, kit.ASKED, None))
    client.turns.append(call)
    await async_wait_until(lambda: bool(timers) or call.done())
    [row] = await kit._listed(client)
    return call, row["id"], timers


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["window", "caller-left"])
async def test_an_answer_just_after_a_blocking_card_ended_is_told_how(
    client, logs, monkeypatch, ended
):
    chat = await events_kit._open_chat_stream(client, logs)
    call, question, timers = await _blocking(client, monkeypatch)
    await kit._lines_written(client.state)
    ending = index.TIMED_OUT if ended == "window" else index.TOOL_CANCELLED
    read, woken = index.owner_chats, []

    async def ends_meanwhile(state: Any) -> Any:
        chats = await read(state)
        # The route answers in this same loop step, before the waiting call wakes.
        if not woken:
            if ended == "window":
                expires_at = index.gateway_question_index(state).get(question).expires_at
                monkeypatch.setattr(index, "clock", lambda: float(expires_at))
                [(handle, callback, args)] = timers
                handle.cancel()
                callback(*args)
            else:
                call.cancel()
            woken.append(call.done())
        return chats

    monkeypatch.setattr(index, "owner_chats", ends_meanwhile)
    await _refused_late(client, question, ending)
    assert woken == [False]
    assert await await_until(call, what="the blocking card's call") is None
    [row] = await kit._listed(client, state=ending[0])
    assert (row["id"], row["ended_reason"]) == (question, ending[1])
    both = _both(question, ending)
    assert await _written(client, logs, chat) == (both, both)


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["answered", "dismissed", "composer", "stop"])
async def test_a_settled_blocking_card_ends_in_its_own_word(client, logs, monkeypatch, what):
    chat = await events_kit._open_chat_stream(client, logs)
    call, question, _timers = await _blocking(client, monkeypatch)
    answers = ANSWERS if what == "answered" else None
    if what == "stop":
        assert client.state.cancel_questions_for_slot(kit.SLOT) == 1
    else:
        assert client.state.resolve_question("b1", answers, reason=what) is True
    await _refused_late(client, question, MEANWHILE[what][1])
    assert await await_until(call, what="the blocking card's call") == answers
    both = _both(question, MEANWHILE[what][1])
    assert await _written(client, logs, chat) == (both, both)

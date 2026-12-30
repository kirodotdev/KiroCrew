"""A question whose chat leaves and comes back: resumed under another slot name, put back by
a close that could not save, or cut by a clean restart. The owner still finds what became
of it, and each reader of a chat's own stream is told to read again when, and only when,
that stream owes it an end."""

from __future__ import annotations

import asyncio

import pytest
import test_crew_api_question_events as events_kit
import test_crew_api_questions as kit
from slot_close_recreation_race_helpers import _no_nudge_service  # noqa: F401
from slot_close_recreation_race_helpers import _json, _make_stale, _Req

from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import crew_api_chat_events as chat_events
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_question_index as index
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.crew_api_chat_event_records import ChatLog
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import async_wait_until, await_until

client = kit.client  # the route fixture of the question routes
_hermetic_home = kit._hermetic_home
logs = events_kit.logs


def _resume_as(client, name: str) -> None:
    """The chat of ``kit.SLOT`` was closed and is resumed: another slot name, the same
    transcript."""
    transcript = slot_history_key(client.state._slots.pop(kit.SLOT))
    slot = client.state.get_or_create_slot(name, origin=SlotOrigin.USER)
    slot.linked_session_key = transcript
    assert slot_history_key(slot) == transcript


# -- resumed under another slot name -------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [False, True], ids=["name-free", "name-taken"])
async def test_an_answered_question_is_found_once_its_chat_is_resumed(client, taken):
    question = await kit._ask(client, index.FORM)
    status, answered = await kit._answer(client, question, kit.ACCEPT[index.FORM])
    assert status == 200
    await await_until(client.turns[0])
    _resume_as(client, "resumed")
    if taken:  # by another chat, which has another transcript
        other = client.state.get_or_create_slot(kit.SLOT, origin=SlotOrigin.USER)
        other.linked_session_key = "dashboard:another"

    assert await kit._listed(client, state="answered") == [answered]
    assert await kit._listed(client, state="answered", chat=answered["chat"]) == [answered]
    assert await kit._get(client, f"{kit.LIST}/{question}") == (200, answered)
    status, late = await kit._answer(client, question, kit.ACCEPT[index.FORM])
    assert (status, late["error"]["code"]) == (409, "question_already_resolved")
    assert late["error"]["state"] == "answered"


def _result_tab(client, transcript: str):
    """A workflow's result tab: the chat list leaves it out, and it holds *transcript*."""
    tab = client.state.get_or_create_slot("workflow-result", origin=SlotOrigin.USER)
    tab.linked_session_key = transcript
    assert slot_history_key(tab) == transcript
    return tab


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_last", [False, True], ids=["tab-first", "tab-last"])
async def test_a_hidden_tab_of_the_same_transcript_does_not_hide_an_answered_question(
    client, tab_last
):
    question = await kit._ask(client, index.FORM)
    _status, answered = await kit._answer(client, question, kit.ACCEPT[index.FORM])
    await await_until(client.turns[0])
    transcript = slot_history_key(client.state._slots[kit.SLOT])
    if not tab_last:
        _result_tab(client, transcript)
    _resume_as(client, "resumed")
    if tab_last:
        _result_tab(client, transcript)

    assert await kit._listed(client, state="answered") == [answered]
    assert await kit._get(client, f"{kit.LIST}/{question}") == (200, answered)
    assert (await kit._answer(client, question, kit.ACCEPT[index.FORM]))[0] == 409
    client.state._slots.pop("resumed")  # the tab alone shows nothing
    assert await kit._listed(client, state="answered") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("how", kit.HIDDEN)
async def test_an_ended_question_of_a_resumed_chat_the_list_leaves_out_stays_hidden(client, how):
    question = await kit._ask(client, index.FORM)
    await kit._answer(client, question, kit.ACCEPT[index.FORM])
    _resume_as(client, "resumed")
    kit._hide(client.state._slots["resumed"], how)
    assert await kit._listed(client, state="answered") == []
    assert (await kit._get(client, f"{kit.LIST}/{question}"))[0] == 404


@pytest.mark.asyncio
async def test_a_waiting_question_stays_with_the_slot_it_waits_in(client):
    question = await kit._ask(client, index.FORM)
    _resume_as(client, "resumed")
    assert await kit._listed(client) == []
    assert (await kit._answer(client, question, kit.ACCEPT[index.FORM]))[0] == 404
    client.sent.assert_not_awaited()


# -- a clean restart -----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["waiting", "ended-while-stopping"])
async def test_only_the_chat_stream_that_announced_the_question_resyncs(client, logs, ends):
    """A form waits while no turn runs, and the gateway stops cleanly."""
    late = await kit._chat_of(client)
    client.state.get_or_create_slot("other", origin=SlotOrigin.USER)
    told = await kit._chat_of(client, "other")
    logs.chat.create(told)
    chat_events.opened(client.state, told)
    await kit._elicit(client)
    await kit._elicit(client, "rid-other", slot="other")
    await events_kit._settle(client.state)
    # Opened after its form was announced: this stream never named it.
    assert await events_kit._open_chat_stream(client, logs) == late
    if ends != "waiting":
        list_events.stop(client.state)
        for slot, request_id in ((kit.SLOT, "rid"), ("other", "rid-other")):
            client.state._slots[slot]._approval_futures[request_id].set_result("cancel")
        await await_until(asyncio.gather(*client.turns), what="the forms")
    await events_kit._shut_down(client, logs)

    after = ChatLog(directory=logs.chat.directory)
    page = after.events_after(late, 0, 10)
    assert (page["events"], page["latest_seq"]) == ([], 0)
    with pytest.raises(Resync):
        after.events_after(told, 1, 10)


@pytest.mark.asyncio
async def test_a_question_asked_before_the_streams_are_known_marks_its_own_chat_only(client, logs):
    """The gateway starts: a form opens while the streams kept from before are looked for."""
    own = [task for task in asyncio.all_tasks() if task.get_coro().__name__ == "_find"]
    await await_until(asyncio.gather(*own), what="the look the test gateway takes itself")
    chat = await kit._chat_of(client)
    client.state.get_or_create_slot("other", origin=SlotOrigin.USER)
    client.state.get_or_create_slot("late", origin=SlotOrigin.USER)
    other, late = await kit._chat_of(client, "other"), await kit._chat_of(client, "late")
    logs.chat.create(chat)
    logs.chat.create(other)
    chats = chat_events._chats(client.state)
    chats.loaded = False
    await kit._elicit(client)
    await kit._elicit(client, "rid-late", slot="late")
    await kit._elicit(client, "rid-ended", slot="other")
    await async_wait_until(lambda: len(index.gateway_question_index(client.state).waiting()) == 3)
    client.state._slots["other"]._approval_futures["rid-ended"].set_result("cancel")
    await await_until(client.turns[2])
    chat_events.opened(client.state, chat)
    chat_events.opened(client.state, other)
    # Not known yet which of them owes an end.
    assert chat_events.unfinished_chats(client.state) == {chat, other}

    await chat_events._find(client.state, chats)
    logs.chat.create(late)
    chat_events.opened(client.state, late)
    await events_kit._settle(client.state)
    assert chat_events.unfinished_chats(client.state) == {chat}


@pytest.mark.asyncio
async def test_a_reader_whose_announcement_was_dropped_is_told_after_a_restart(
    client, logs, monkeypatch
):
    """It read again, so it knows the form waits: the restart that ends it is news."""
    chat = await events_kit._open_chat_stream(client, logs)
    monkeypatch.setattr(list_events, "QUEUE_MAX", 0)
    await kit._elicit(client)
    await events_kit._settle(client.state)
    logs.chat.prepare(chat)
    cursor = logs.chat.events_after(chat, None, 10)["latest_seq"]
    assert len(await kit._listed(client)) == 1
    await events_kit._shut_down(client, logs)
    with pytest.raises(Resync):
        ChatLog(directory=logs.chat.directory).events_after(chat, cursor, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["waiting", "closed", "close-undone"])
async def test_a_question_of_a_hidden_tab_owes_the_listed_chats_stream_nothing(client, logs, ends):
    """The tab shares the listed chat's transcript, so also the id of its stream."""
    chat = await events_kit._open_chat_stream(client, logs)
    tab = _result_tab(client, slot_history_key(client.state._slots[kit.SLOT]))
    await kit._elicit(client, slot=tab.key)
    if ends != "waiting":
        client.state._slots.pop(tab.key)
        tab._approval_futures["rid"].set_result("cancel")
        await await_until(client.turns[0])
    if ends == "close-undone":
        client.state._slots[tab.key] = tab
        chat_events.chat_restored(tab)
    await events_kit._settle(client.state)
    assert chat_events.unfinished_chats(client.state) == frozenset()
    page = logs.chat.events_after(chat, 0, 10)
    assert (page["events"], page["latest_seq"]) == ([], 0)


# -- a close that is undone ----------------------------------------------------------------


def _save_fails(monkeypatch, client, *, fail: bool = True) -> list[bool]:
    """The close's archive save ends the chat's question first, as the close itself does,
    then raises when *fail*. Returns whether the chat was out of the registry then."""
    out: list[bool] = []
    real = handlers.save_slot_off_loop

    async def save(state, slot, *args, **kwargs):
        if kwargs.get("closed"):
            out.append(state._slots.get(slot.key) is not slot)
            await await_until(asyncio.gather(*client.turns), what="the form")
            if fail:
                raise RuntimeError("disk full")
        return await real(state, slot, *args, **kwargs)

    monkeypatch.setattr(handlers, "save_slot_off_loop", save)
    return out


async def _close(client, how: str) -> bool:
    """Close the chat of ``kit.SLOT`` as *how*; whether it was closed."""
    if how == "one":
        return (await handlers.api_chat_slot_delete(_Req(client.state, kit.SLOT))).status == 200
    _make_stale(client.state, kit.SLOT)
    swept = await handlers.api_chat_slots_cleanup(_Req(client.state, "none"))
    return kit.SLOT not in _json(swept)["failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["one", "sweep"])
async def test_a_reader_of_the_chats_own_stream_resyncs_when_its_close_is_undone(
    client, logs, monkeypatch, how
):
    chat = await events_kit._open_chat_stream(client, logs)
    await kit._elicit(client)
    await events_kit._settle(client.state)
    cursor = logs.chat.events_after(chat, 0, 10)["latest_seq"]
    out = _save_fails(monkeypatch, client)
    if how == "sweep":  # it leaves a chat that waits for an answer; end it in the save
        future = client.state._slots[kit.SLOT]._approval_futures["rid"]
        real = handlers.save_slot_off_loop

        async def save(state, slot, *args, **kwargs):
            if not future.done():
                future.set_result("cancel")
            return await real(state, slot, *args, **kwargs)

        monkeypatch.setattr(handlers, "save_slot_off_loop", save)
    assert await _close(client, how) is False
    assert out == [True]
    assert kit.SLOT in client.state._slots
    await events_kit._settle(client.state)
    with pytest.raises(Resync):
        logs.chat.events_after(chat, cursor, 10)
    # Told once: the next stop owes this stream nothing, and a new cursor goes on.
    assert chat_events.unfinished_chats(client.state) == frozenset()
    assert await kit._listed(client) == []


@pytest.mark.asyncio
async def test_a_close_undone_after_shutdown_began_leaves_it_to_the_next_gateway(
    client, logs, monkeypatch
):
    chat = await events_kit._open_chat_stream(client, logs)
    await kit._elicit(client)
    await events_kit._settle(client.state)
    slot = client.state._slots.pop(kit.SLOT)
    slot._approval_futures["rid"].set_result("cancel")
    await await_until(client.turns[0])
    list_events.stop(client.state)
    client.state._slots[kit.SLOT] = slot
    chat_events.chat_restored(slot)
    await events_kit._shut_down(client, logs)
    with pytest.raises(Resync):
        ChatLog(directory=logs.chat.directory).events_after(chat, 1, 10)


@pytest.mark.asyncio
async def test_a_chat_closed_for_good_owes_its_stream_nothing(client, logs):
    chat = await events_kit._open_chat_stream(client, logs)
    await kit._elicit(client)
    slot = client.state._slots.pop(kit.SLOT)
    slot._approval_futures["rid"].set_result("cancel")
    await await_until(client.turns[0])
    await events_kit._settle(client.state)
    assert chat_events.unfinished_chats(client.state) == {chat}
    chat_events.closed(chat, client.state)
    assert chat_events.unfinished_chats(client.state) == frozenset()

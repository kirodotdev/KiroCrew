"""The ``permissions`` card on a Bot's own Slack app (a channel server).

The owner's own typed message, named by the channel host's owner check, opens the
turn; the card is posted through that same app, and only the owner's press on that
card's message, through that app, stores anything. Every built-in guard holds.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_slack_permission_cards as built_in
from test_slack_permission_cards import MAKE_SAM_A_MEMBER, OWNER, SAM, _records, _stored_role

from kiro_crew.slack import bot_card_poster
from kiro_crew.slack import permission_cards as cards

#: The built-in suite's fixture: Ana a member, Sam a guest, a fake built-in Slack.
world = built_in.world

DOOR = ("slack-momo", "momo")
BOT_OWNER = "U0BOTOWNER"
ROOM = "C0ROOM0001"
THREAD = "1797000000.000100"
CARD_TS = "1797000009.000900"
KEY = "dashboard:member-momo"
#: The workspace the bot's app proved.
WS = "T0BOTAPP"


class _Server:
    """The bot's own server, as ``ChannelHost.call_as_harness`` reaches it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        self.calls.append((tool, arguments))
        return {"message_id": CARD_TS} if tool == "card_post" else {"ok": True}

    def tools(self) -> list[str]:
        return [tool for tool, _ in self.calls]


async def _parked() -> "asyncio.Task[Any]":
    task = asyncio.get_running_loop().create_task(asyncio.Event().wait())
    await asyncio.sleep(0)
    return task


def _is_bot_owner(user: str) -> bool:
    return user == BOT_OWNER


async def _bot_opens(world: SimpleNamespace, server: _Server) -> "asyncio.Task[Any]":
    turn = await _parked()
    # No built-in Slack: its dashboard state names no slot. The opener holds its own.
    world.state._slots = {}
    slot = SimpleNamespace(key="member-momo", linked_session_key="", task=turn)
    cards.note_bot_opener(
        KEY,
        task=turn,
        channel=ROOM,
        thread_ts=THREAD,
        door=DOOR,
        poster=bot_card_poster.BotCardPoster(server.call),
        is_owner=_is_bot_owner,
        owner_label=f"the Kiro Crew owner (<@{BOT_OWNER}>)",
        slot=slot,
        workspace=WS,
    )
    return turn


async def _bot_press(server: _Server, card_id: str, **over: Any) -> bool:
    args = {
        "channel": ROOM,
        "user": BOT_OWNER,
        "msg_ts": CARD_TS,
        "thread_ts": THREAD,
        "action_id": cards.SAVE_ACTION_ID,
        "card_id": card_id,
        "workspace": WS,
        "records_hold": lambda: True,
    }
    args.update(over)
    door = args.pop("door", DOOR)
    return await cards.handle_bot_press(
        door, bot_card_poster.BotCardPoster(server.call), _is_bot_owner, **args
    )


@pytest.mark.asyncio
async def test_the_owners_message_on_the_bots_app_gets_a_card_through_that_app(
    world: SimpleNamespace,
) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)

    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT

    # Posted by the bot's own server, in the message's thread; never by the built-in Slack.
    world.slack.post_blocks.assert_not_awaited()
    ((tool, posted),) = server.calls
    assert tool == "card_post"
    assert (posted["conversation"], posted["thread_id"]) == (ROOM, THREAD)
    blocks = json.loads(posted["blocks"])
    assert blocks[-1]["type"] == "actions"
    # The card names the person, and names this door's owner as the one who saves.
    assert "Sam (docs)" in posted["text"] and f"<@{BOT_OWNER}>" in posted["text"]
    # An older app sends no press until its owner turns interactivity on: said there.
    assert cards.DOOR_INTERACTIVITY_TEXT in posted["text"]
    # Nothing is stored before Save.
    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "guest"}
    turn.cancel()


@pytest.mark.asyncio
async def test_the_owners_press_through_that_app_stores_the_role(
    world: SimpleNamespace,
) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting

    assert await _bot_press(server, card_id) is True

    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "member"}
    assert server.tools() == ["card_post", "card_update"]
    assert json.loads(server.calls[1][1]["blocks"])[-1]["text"]["text"] == f"*{cards.SAVED_TEXT}*"
    assert cards._waiting == {}
    turn.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [
        {"user": "U0SAM00002"},
        {"user": OWNER},
        {"door": ("slack-other", "momo")},
        {"msg_ts": "1797000009.000999"},
        {"channel": "C0OTHER001"},
        {"workspace": "T0ELSEWHERE"},
    ],
    ids=[
        "a listed person",
        "the built-in Slack's owner id",
        "the same card id through another app",
        "another message",
        "another conversation",
        "another workspace",
    ],
)
async def test_a_press_from_anyone_else_or_anywhere_else_stores_nothing(
    world: SimpleNamespace, over: dict[str, Any]
) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting
    before = _records()

    assert await _bot_press(server, card_id, **over) is True

    assert _records() == before
    # Told privately, and the card is not redrawn.
    assert "card_update" not in server.tools()
    assert server.tools()[-1] == "card_notice"
    turn.cancel()


@pytest.mark.asyncio
async def test_the_list_is_never_shown_on_a_bots_app(world: SimpleNamespace) -> None:
    """A Bot's chat is shared with the people it lists, so the records stay out of
    it: the list is asked for in the built-in Slack's DM."""
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, {"action": "list"}) == cards.LIST_ON_BUILT_IN_TEXT
    assert server.calls == []
    turn.cancel()


@pytest.mark.asyncio
async def test_a_running_turn_reads_no_records_once_they_moved_to_another_workspace(
    world: SimpleNamespace,
) -> None:
    """The built-in Slack connected to another workspace while the owner's turn
    runs: the turn can neither list the records nor propose a card."""
    server = _Server()
    turn = await _bot_opens(world, server)
    opener = cards._openers[cards._mark_key(KEY)]
    cards._openers[cards._mark_key(KEY)] = opener._replace(records_hold=lambda: False)

    assert await cards.answer(KEY, {"action": "list"}) == cards.NOT_OWNER_TURN_TEXT
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.NOT_OWNER_TURN_TEXT
    assert server.calls == []
    turn.cancel()


@pytest.mark.asyncio
async def test_a_save_after_the_records_moved_to_another_workspace_stores_nothing(
    world: SimpleNamespace,
) -> None:
    """The built-in Slack connected to another workspace after the card was posted:
    the records are that workspace's now, so the owner's Save stores nothing."""
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting
    before = _records()

    assert await _bot_press(server, card_id, records_hold=lambda: False) is True

    assert _records() == before
    redrawn = json.loads(server.calls[-1][1]["blocks"])[-1]["text"]["text"]
    assert redrawn == f"*{cards.LAPSED_TEXT}*"
    turn.cancel()


@pytest.mark.asyncio
async def test_a_press_through_the_built_in_slack_on_a_bot_card_stores_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.slack import handler

    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting
    before = _records()
    # Even when the built-in Slack's owner is the same person.
    monkeypatch.setattr(handler, "is_owner", lambda user: user in (OWNER, BOT_OWNER))
    payload = {
        "channel": {"id": ROOM},
        "user": {"id": BOT_OWNER},
        "message": {"ts": CARD_TS, "thread_ts": THREAD},
        "actions": [{"action_id": cards.SAVE_ACTION_ID, "value": card_id}],
    }

    assert await cards.handle_press(None, payload) is True

    assert _records() == before
    assert card_id in cards._waiting
    turn.cancel()


@pytest.mark.asyncio
async def test_a_lapsed_card_stores_nothing(world: SimpleNamespace) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting
    before = _records()
    world.now[0] += cards.LAPSE_SECS + 1

    assert await _bot_press(server, card_id) is True

    assert _records() == before
    assert server.tools()[-1] == "card_notice"
    assert server.calls[-1][1]["text"] == cards.LAPSED_TEXT
    turn.cancel()


@pytest.mark.asyncio
async def test_after_the_owners_turn_ends_no_card_is_posted(world: SimpleNamespace) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)
    turn.cancel()
    await asyncio.sleep(0)

    assert await cards.answer(KEY, MAKE_SAM_A_MEMBER) == cards.NOT_OWNER_TURN_TEXT
    assert server.calls == [] and cards._waiting == {}


@pytest.mark.asyncio
async def test_moving_old_lessons_stays_on_the_built_in_slack(world: SimpleNamespace) -> None:
    server = _Server()
    turn = await _bot_opens(world, server)
    assert await cards.answer(KEY, {"action": "move", "items": []}) == cards.MOVE_ON_BUILT_IN_TEXT
    assert server.calls == []
    turn.cancel()


# ── the channel host's door ───────────────────────────────────────────────────


def _event(kind: str = "interactive", **data: str) -> dict[str, Any]:
    return {
        "vouched": lambda: True,
        "data": {
            "kind": kind,
            "action_id": cards.SAVE_ACTION_ID,
            "value": "card-1",
            "conversation_id": ROOM,
            "message_id": CARD_TS,
            "thread_id": THREAD,
            "user_id": BOT_OWNER,
            "live": "true",
            "sender_is_bot": "false",
            "workspace": "T0BOTAPP",
            **data,
        },
    }


def test_only_a_live_press_from_a_person_counts() -> None:
    from kiro_crew.slack import bot_permission_door as door

    assert door.is_card_press(_event()) and door.live_press(_event())
    assert not door.is_card_press(_event(kind="message"))
    assert not door.is_card_press(_event(action_id="other_button"))
    for stale in ({"live": "false"}, {"sender_is_bot": "true"}, {"workspace": ""}):
        assert not door.live_press(_event(**stale))
    unvouched = _event()
    unvouched["vouched"] = lambda: False
    assert not door.live_press(unvouched)


@pytest.mark.asyncio
async def test_the_host_hands_a_press_to_the_card_code_through_its_own_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.slack import bot_permission_door as door

    host = MagicMock()
    host.call_as_harness = AsyncMock(return_value={"ok": True})
    pressed = AsyncMock(return_value=True)
    monkeypatch.setattr(cards, "handle_bot_press", pressed)
    monkeypatch.setattr(cards, "card_door", lambda card_id: DOOR if card_id == "card-1" else None)

    # Another Bot of the same server sees the same press: it answers nothing.
    await door.take_press(host, "slack-momo", "nemo", _event(), _is_bot_owner, BOT_OWNER)
    # Nor does a press on a card no door waits on.
    await door.take_press(host, *DOOR, _event(value="card-9"), _is_bot_owner, BOT_OWNER)
    pressed.assert_not_awaited()

    await door.take_press(host, *DOOR, _event(), _is_bot_owner, BOT_OWNER)

    (door_arg, poster, owner), kwargs = pressed.await_args
    assert door_arg == DOOR and owner is _is_bot_owner
    holds = kwargs.pop("records_hold")
    # No built-in Slack is connected in this test: no records workspace holds.
    assert holds() is False
    assert kwargs == {
        "workspace": WS,
        "channel": ROOM,
        "user": BOT_OWNER,
        "msg_ts": CARD_TS,
        "thread_ts": THREAD,
        "action_id": cards.SAVE_ACTION_ID,
        "card_id": "card-1",
    }
    await poster.post_ephemeral(ROOM, BOT_OWNER, "hi", thread_ts=THREAD)
    host.call_as_harness.assert_awaited_with(
        *DOOR,
        "card_notice",
        {"conversation": ROOM, "user": BOT_OWNER, "text": "hi", "thread_id": THREAD},
    )


def test_a_card_reads_the_records_only_in_the_built_in_slacks_own_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The records hold the built-in Slack's member ids: a card on a Bot's app reads
    or writes them only in that Slack's workspace, while it is connected and
    validated. Not connected, not validated, or another workspace: never."""
    from kiro_crew.slack import enterprise
    from kiro_crew.slack.sender_label import records_hold

    monkeypatch.setattr(enterprise, "_validated_team_id", WS)
    monkeypatch.setattr(enterprise, "_validated_enterprise_id", "")
    monkeypatch.setattr(enterprise, "_workspace_connected", False)
    assert records_hold(WS) is False  # down, reconnecting, refused or a relay
    enterprise.note_workspace_connected(True)
    assert records_hold(WS) is True
    assert records_hold("T0ELSEWHERE") is False and records_hold("") is False
    monkeypatch.setattr(enterprise, "_validated_team_id", "")
    assert records_hold(WS) is False  # never validated

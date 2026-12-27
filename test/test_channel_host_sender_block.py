"""A Slack channel server's message gives its turn the ``[SLACK SENDER]`` block.

A Bot connected to Slack through its own app hears a person through the channel host.
For a person's own live post the host proved, the turn carries what a built-in Slack
turn carries: the ``[CURRENT USER]`` line with the role word, the sender's block with
the lines the owner saved for them when it is due, and the rule sentence. The owner's
message reads as before. A bot's post, an unproven message, another chat app's entry and
a workspace the people record does not cover get no lines.

Every name and id below is made up.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from chat_test_helpers import drain_background_tasks
from test_channel_host_owner_turn import OTHER, OWNER, WORKSPACE, _host_delivery, _message
from test_shared_crew_speaker_prompts import _turn_state

from kiro_crew.channel_host import deliver
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS
from kiro_crew.dashboard.chat_turn import turn_ledgers
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.slack import enterprise, handler, people, permission_store
from kiro_crew.slack.sender_label import (
    BLOCK_END,
    BLOCK_HEAD,
    RULE_SENTENCE,
    SENDER_META_KEY,
    ChannelServerDoor,
    channel_server_door,
    turn_sender,
)
from kiro_crew.testing.wait import finished

#: Not on the built-in Slack's shared list: the Bot's own list alone admits them.
ZOE = "U0ZOE00003"
LINES = ("may ask for PRs in the docs repo", "may ask to rerun a failed CI job")


@pytest.fixture
def shared(monkeypatch: pytest.MonkeyPatch) -> Any:
    """OTHER is a guest on the built-in list with two saved lines; Slack is connected."""
    listed = SimpleNamespace(enabled=True, user_ids=[OTHER])
    cfg = SimpleNamespace(slack=SimpleNamespace(shared_access=listed))
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(handler, "_owner_id", OWNER)
    monkeypatch.setattr(enterprise, "_validated_team_id", WORKSPACE)
    monkeypatch.setattr(enterprise, "_validated_enterprise_id", "")
    monkeypatch.setattr(enterprise, "_workspace_connected", True)
    key = people.person_key(people.CHANNEL_SLACK, OTHER)
    assert people.set_role(key, people.ROLE_GUEST) == people.OK
    assert permission_store.set_lines(key, LINES) == people.OK
    return cfg


def _meta(user: str = OTHER, **data: str) -> Any:
    return deliver.sender_meta(_message(user, **data), owner=False, trusted=True, member="slack")


#: Where the host proved a post came from: the built-in Slack's own workspace.
HOME = ChannelServerDoor(WORKSPACE, "")


class TestTheHostStamp:
    def test_a_proven_person_s_post_is_stamped_with_where_it_came_from(self, shared):
        meta = _meta(user_name="Sam")
        assert meta == {
            SENDER_META_KEY: "Sam (Slack id U0OTHER22, shared user)",
            "slack_sender": {
                "user_id": OTHER,
                "channel_server": {"workspace": WORKSPACE, "entry_owner": ""},
            },
        }
        assert channel_server_door({"meta": meta}) == HOME

    @pytest.mark.parametrize(
        "case",
        [
            {"trusted": False},
            {"member": "telegram"},
            {"data": {"sender_is_bot": "true"}},
            {"data": {"sender_is_bot": ""}},
            {"data": {"user_id": "B0BOT0001"}},
            {"owner": True},
        ],
        ids=[
            "unproven",
            "another chat app",
            "a bot's post",
            "no bot mark",
            "no member id",
            "the owner, whom the role bracket names",
        ],
    )
    def test_no_stamp_where_no_listed_person_spoke(self, shared, case):
        event = _message(OTHER, **case.get("data", {}))
        meta = deliver.sender_meta(
            event,
            owner=case.get("owner", False),
            trusted=case.get("trusted", True),
            member=case.get("member", "slack"),
        )
        assert meta is None

    def test_the_stamp_keeps_the_proven_workspace_and_the_entry_owner(self, shared):
        event = _message(OTHER, workspace="T0ELSEWHERE")
        meta = deliver.sender_meta(
            event, owner=False, trusted=True, member="slack", entry_owner=OWNER
        )
        assert channel_server_door({"meta": meta}) == ChannelServerDoor("T0ELSEWHERE", OWNER)

    @pytest.mark.parametrize(
        "sender",
        [
            {"user_id": OTHER},
            {"user_id": OTHER, "channel_server": {"workspace": 1, "entry_owner": ""}},
            {"user_id": OTHER, "channel_server": ["workspace"]},
        ],
        ids=["the built-in Slack's", "a workspace that is no string", "not a mapping"],
    )
    def test_a_row_without_a_well_formed_stamp_has_no_door(self, sender):
        assert channel_server_door({"meta": {"slack_sender": sender}}) is None

    @pytest.mark.parametrize("enabled", [True, False], ids=["empty list", "sharing off"])
    def test_with_nobody_listed_nothing_is_stamped(self, shared, enabled):
        shared.slack.shared_access.user_ids[:] = [] if enabled else [OTHER]
        shared.slack.shared_access.enabled = enabled
        assert _meta(user_name="Sam") is None

    def test_no_request_can_supply_the_stamp(self):
        assert {"slack_sender", SENDER_META_KEY} <= RESERVED_ROW_META_KEYS


class TestTheTurnSender:
    def test_a_listed_guest_gets_their_saved_lines(self, shared):
        sender = turn_sender(OTHER, "Sam", door=HOME)
        assert sender is not None
        assert sender.line == "Sam (Slack id U0OTHER22, guest)"
        assert f"1. {LINES[0]}\n2. {LINES[1]}\n" in sender.block

    def test_a_sender_only_the_bot_lists_is_a_guest_with_no_lines(self, shared):
        sender = turn_sender(ZOE, "Zoe", door=HOME)
        assert sender is not None and "(no lines)" in sender.block
        assert "can't start that for you yet" in sender.block

    @pytest.mark.parametrize(
        ("door", "connected"),
        [
            (ChannelServerDoor("T0ELSEWHERE", ""), True),
            (ChannelServerDoor("", ""), True),
            # Proven in the record's workspace, then the built-in Slack went away
            # before the turn (a retry, a queued row): checked again, so no record.
            (HOME, False),
        ],
        ids=["another workspace", "no proven workspace", "built-in Slack gone since"],
    )
    def test_no_record_is_read_where_the_workspace_does_not_pass_now(
        self, shared, monkeypatch, door, connected
    ):
        def refuse(*_args: Any) -> Any:
            raise AssertionError("the people record was read")

        monkeypatch.setattr(enterprise, "_workspace_connected", connected)
        monkeypatch.setattr(people, "resolve", refuse)
        sender = turn_sender(OTHER, "Sam", door=door)
        assert sender is not None and "(no lines)" in sender.block
        assert LINES[0] not in sender.block

    def test_an_entry_owner_reads_the_record_in_its_own_workspace(self, shared, monkeypatch):
        monkeypatch.setattr(enterprise, "_workspace_connected", False)
        sender = turn_sender(OTHER, "Sam", door=ChannelServerDoor("T0BOTAPP", OWNER))
        assert sender is not None and LINES[0] in sender.block

    def test_a_look_up_that_raises_gives_the_strict_form(self, shared, monkeypatch):
        def broken(*_args: Any) -> Any:
            raise OSError("disk")

        monkeypatch.setattr(people, "resolve", broken)
        sender = turn_sender(OTHER, "Sam", door=HOME)
        assert sender is not None and "cannot be read right now" in sender.block

    def test_with_nobody_listed_a_door_changes_nothing(self, shared):
        shared.slack.shared_access.user_ids[:] = []
        assert turn_sender(OTHER, "Sam", door=HOME) is None

    def test_a_member_s_block_promises_no_lesson_saved_as_their_tip(self, shared):
        key = people.person_key(people.CHANNEL_SLACK, OTHER)
        assert people.set_role(key, people.ROLE_MEMBER) == people.OK
        sender = turn_sender(OTHER, "Sam", door=HOME)
        assert sender is not None and "Role: member." in sender.block
        assert "saved as their tip" not in sender.block
        assert "Never save a permission or a role as a lesson." in sender.block
        # The built-in Slack's own member block keeps its promise.
        assert "saved as their tip" in turn_sender(OTHER, "Sam").block

    def test_the_built_in_path_is_unchanged_without_a_door(self, shared):
        # ZOE is on no built-in list: the built-in door admits nobody like her.
        assert turn_sender(ZOE, "Zoe") is None


def _queued(text: str, meta: dict[str, Any]) -> dict[str, Any]:
    return {"id": text, "content": text, "kind": "", "meta": dict(meta)}


def test_two_queued_posts_whose_door_differs_never_share_a_turn(shared):
    from kiro_crew.dashboard.chat_utils_injected_rows import _dequeue_next_message

    first = _meta(user_name="Sam")
    second = _meta(user_name="Sam", workspace="T0ELSEWHERE")
    assert first[SENDER_META_KEY] == second[SENDER_META_KEY]
    queue = [_queued("one", first), _queued("two", second)]
    slot = SimpleNamespace(_queue=queue, queue_pop=queue.pop)
    text, taken = _dequeue_next_message(slot, merge_enabled=True)
    assert (text, [item["id"] for item in taken]) == ("one", ["one"])
    # Two posts from one door still share one, as two of the built-in Slack's do.
    again = [_queued("one", first), _queued("two", first)]
    slot = SimpleNamespace(_queue=again, queue_pop=again.pop)
    _text, taken = _dequeue_next_message(slot, merge_enabled=True)
    assert [item["id"] for item in taken] == ["one", "two"]


def _bot_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, list[str]]:
    """A Bot chat with the real builder; every prompt its provider is sent."""
    state = _turn_state(tmp_path, monkeypatch)
    del state.context_builder.build_message  # the real method again
    slot = state.get_or_create_slot("momo-chat")
    prompts: list[str] = []

    async def stream(message: Any, *_args: Any, **_kwargs: Any) -> Any:
        prompts.append(str(message))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state.sessions.get_or_create.return_value[0].stream = stream
    return state, slot, prompts


async def _turn(state: Any, slot: Any, host_deliver: Any, event: dict[str, Any]) -> None:
    assert await host_deliver(event) is True
    await finished(asyncio.shield(slot.task), "the channel turn")
    await finished(drain_background_tasks(state), "draining the background tasks")


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_resources")
async def test_a_listed_guest_s_v2_turn_reaches_the_provider_with_their_lines(
    shared: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host's real delivery and the real builder: block once, line and rule each time."""
    state, slot, prompts = _bot_chat(tmp_path, monkeypatch)
    allow = (OWNER, OTHER, ZOE)
    # Zoe's grant is the host's stub (``recorded_access``), so her message starts a
    # turn of the chat; what the turn reads about her is the real record's.
    async with _host_delivery(
        monkeypatch, tmp_path, state, slot, allow_senders=allow, granted=frozenset(allow)
    ) as host_deliver:
        await _turn(state, slot, host_deliver, _message(OTHER, user_name="Sam"))
        await _turn(state, slot, host_deliver, _message(OTHER, user_name="Sam", message_id="171.2"))
        await _turn(state, slot, host_deliver, _message(OWNER, message_id="171.3"))
        await _turn(
            state, slot, host_deliver, _message(OTHER, sender_is_bot="true", message_id="171.4")
        )
        await _turn(state, slot, host_deliver, _message(ZOE, user_name="Zoe", message_id="171.5"))

    guest, again, owner, app, zoe = prompts
    line = "[CURRENT USER] Sam (Slack id U0OTHER22, guest)\n" + RULE_SENTENCE
    assert guest.count(BLOCK_HEAD) == 1 and guest.count(BLOCK_END) == 1
    assert f"1. {LINES[0]}\n2. {LINES[1]}\n" in guest and line in guest
    assert guest.index(BLOCK_HEAD) < guest.index("[CURRENT USER REQUEST")
    # The block is sent once per sender per context window; the line and rule each time.
    assert BLOCK_HEAD not in again and line in again
    # The owner's message reads as before: its role bracket names the owner.
    assert "[CURRENT USER]" not in owner and BLOCK_HEAD not in owner
    assert "[Channel message, owner]" in owner
    # An app's post under a listed id is no person's: no line, no block.
    assert "[CURRENT USER]" not in app and BLOCK_HEAD not in app
    # Only the Bot's own list admits Zoe: the built-in Slack's list does not name her.
    assert zoe.count(BLOCK_HEAD) == 1 and "(no lines)" in zoe
    assert "[CURRENT USER] Zoe (Slack id U0ZOE00003, guest)\n" + RULE_SENTENCE in zoe


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_resources")
async def test_a_retry_of_a_v2_guest_s_turn_keeps_the_host_s_decision(
    shared: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, slot, _prompts = _bot_chat(tmp_path, monkeypatch)
    queued: list[dict[str, Any]] = []

    async def retry(turn: Any) -> None:
        turn_ledgers._queue_recovery(turn, 0, turn._message_without_merge_cards, kind="hook")
        queued.extend(dict(item.get("meta") or {}) for item in slot._queue)
        slot._queue.clear()

    with patch.object(chat_runner, "_turn_stop_hook", new=AsyncMock(side_effect=retry)):
        async with _host_delivery(monkeypatch, tmp_path, state, slot) as host_deliver:
            await _turn(state, slot, host_deliver, _message(OTHER, user_name="Sam"))

    assert [channel_server_door({"meta": meta}) for meta in queued] == [HOME]
    assert queued[0][SENDER_META_KEY] == "Sam (Slack id U0OTHER22, shared user)"

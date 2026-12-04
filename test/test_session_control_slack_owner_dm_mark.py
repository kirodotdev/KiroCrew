"""A dashboard chat whose link the gateway opened in the owner's own DM may conduct; a room never.

The gateway marks a Slack thread it posts as a NEW anchor in the configured owner's
DM (``dashboard.chat_slack.link_slot_to_slack``: the auto-link hook and the default
Connect). Every link a writer writes, replaces or clears that is not the owner's
verified DM records a sticky room fact for the session (``room_facts``), which
unlinking, pruning, deleting and takeover never remove. One test per row of the
link-writer table in ``docs/system-specs/modules/session-control.md`` and per way the
fact could be lost.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_session_control_owner_dm import open_ledger_gate  # noqa: F401 - fixture
from test_session_control_owner_dm import (
    DISCORD_DM_CONVERSATION,
    DISCORD_DM_PAIRING,
    TELEGRAM_DM_CONVERSATION,
    TELEGRAM_DM_PAIRING,
    _key,
    _ledger_gate,
    _mirrored_slot,
    _owner_discord,
    _owner_telegram,
    _state,
)

from kiro_crew import room_facts
from kiro_crew.dashboard import chat_slack
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.owner_dm_mark import sign_owner_dm_mark

OWNER = "U0OWNER01"
OWNER_DM = "D0OWNERDM01"
ANCHOR = "1796324248.053789"
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"
ROOM = "the outbound mirror points somewhere other than this conversation"


def _slack_state(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    state.owner_id = OWNER
    state.slack_client = MagicMock()
    state.slack_client.open_dm = AsyncMock(return_value=OWNER_DM)
    state.slack_client.post_message = AsyncMock(return_value=ANCHOR)
    state.sessions.aflush = AsyncMock()
    monkeypatch.setattr(chat_slack, "_spawn_slack_backfill", lambda *a, **k: None)
    return state


def _tab(state, name="chat-conductor"):
    slot = state.get_or_create_slot(name, origin=SlotOrigin.USER)
    slot.append("user", "start a worker")
    slot.drain()
    return slot


def _link(state, slot, **kwargs):
    return asyncio.run(chat_slack.link_slot_to_slack(state, slot, governed=False, **kwargs))


def _creates(state, slot) -> bool:
    try:
        asyncio.run(sc.create_session(state, caller_session_key=_key(slot)))
    except sc.SessionControlError as exc:
        assert exc.code == "mirrored_caller"
        return False
    return True


def _room(slot) -> bool:
    return room_facts.pointed_at_room(effective_session_key(slot))


# ── Row 1: the one minter, a new anchor the gateway posts in the owner's DM. ──


@pytest.mark.usefixtures("open_ledger_gate")
def test_a_new_anchor_in_the_owners_dm_is_marked_and_conducts(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ""
    assert not _room(slot)
    assert _creates(state, slot)
    key, refusal = _ledger_gate(state, _key(slot))
    assert refusal is None and key == slot.key


def test_connect_to_dm_by_name_is_the_same_anchor(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="dm")
    assert sc.owner_dm_refusal(state, slot) == ""


def test_the_inbound_rewrite_of_the_same_thread_is_not_a_room(tmp_path, monkeypatch):
    """The inbound registry and the turn entry re-write the same coordinates each turn."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert not _room(slot)
    assert sc.owner_dm_refusal(state, slot) == ""


# ── Rows 2-10: every other way a Slack link is made is a room. ──


def test_connect_to_a_channel_is_a_room(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    assert _room(slot)
    assert not _creates(state, slot)


def test_a_link_to_an_existing_thread_is_a_room(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, existing_thread="1786300000.000200")
    assert _room(slot)
    assert not _creates(state, slot)


@pytest.mark.parametrize("writer", ["link_slack", "persisted", "set_slack_link"])
def test_other_slack_writers_are_rooms(tmp_path, monkeypatch, writer):
    """Import, resume, bot join (``link_slack``); channel claim and code channel
    (``_link_slack_persisted``); the inbound registry (``set_slack_link``)."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    if writer == "link_slack":
        state.link_slack(slot.key, ANCHOR, OWNER_DM)
    elif writer == "persisted":
        with state.sessions.batched_save():
            state._link_slack_persisted(slot, slot.key, ANCHOR, OWNER_DM)
    else:
        state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert _room(slot)
    assert sc.owner_dm_refusal(state, slot) != ""
    assert not _creates(state, slot)


@pytest.mark.parametrize(
    "tamper", ["other session", "other channel", "other thread", "other owner", "garbage"]
)
def test_a_planted_or_moved_mark_does_not_verify(tmp_path, monkeypatch, tamper):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    key = effective_session_key(slot)
    forged = {
        "other session": sign_owner_dm_mark("dashboard:chat-other", OWNER_DM, ANCHOR, OWNER),
        "other channel": sign_owner_dm_mark(key, "D0SOMEONE1", ANCHOR, OWNER),
        "other thread": sign_owner_dm_mark(key, OWNER_DM, "1786300000.000200", OWNER),
        "other owner": sign_owner_dm_mark(key, OWNER_DM, ANCHOR, "U0SOMEONE"),
        "garbage": "zz",
    }[tamper]
    state.sessions.set_slack_link(key, ANCHOR, OWNER_DM, owner_dm_mark=forged)
    assert sc.owner_dm_refusal(state, slot) != ""
    assert _room(slot)


def test_an_owner_change_invalidates_the_mark(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.owner_id = "U0NEWOWNER"
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED


def test_an_unattended_tab_is_never_exempt(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state, "workflow-run-1")
    _link(state, slot)
    assert (
        sc.owner_dm_refusal(state, slot)
        == "the session is unattended, not a person's dashboard tab"
    )


# ── Owner DM to owner DM is not a room (the normal path). ──


def test_the_owners_slack_dm_then_the_owners_discord_dm_conducts(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    # Both still bound: two audiences, refused as before.
    assert sc.owner_dm_refusal(state, slot) != ""
    state.sessions.clear_slack_link(effective_session_key(slot))
    assert not _room(slot)
    assert sc.owner_dm_refusal(state, slot) == ""


def test_an_unlink_and_a_new_anchor_in_the_owners_dm_conducts(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.clear_slack_link(effective_session_key(slot))
    state.slack_client.post_message = AsyncMock(return_value="1796324300.000100")
    _link(state, slot)
    assert not _room(slot)
    assert sc.owner_dm_refusal(state, slot) == ""


# ── F3: a relink after a room, on Slack, Discord and Telegram. ──


def test_a_slack_relink_after_a_channel_thread_is_refused(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    state.sessions.clear_slack_link(effective_session_key(slot))
    state.slack_client.post_message = AsyncMock(return_value="1796324300.000100")
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ROOM
    assert not _creates(state, slot)


@pytest.mark.parametrize(
    ("register", "pairing", "dm"),
    [
        (_owner_discord, DISCORD_DM_PAIRING, DISCORD_DM_CONVERSATION),
        (_owner_telegram, TELEGRAM_DM_PAIRING, TELEGRAM_DM_CONVERSATION),
    ],
    ids=["discord", "telegram"],
)
def test_a_tab_relinked_to_the_owners_dm_is_not_exempt(
    tmp_path, monkeypatch, register, pairing, dm
):
    """A tab that mirrored a room first and is then pointed at the owner's DM -- mid-turn
    or later -- is never admitted: the words its turn acts on came from that room."""
    state = _state(tmp_path, monkeypatch)
    register(state, dm_pairings=pairing)
    slot = _mirrored_slot(state, "chat-conductor", ChannelLink(dm.channel_type, channel_id="-1009"))
    state.sessions.set_mirror_link(slot_history_key(slot), dm)
    assert sc.owner_dm_refusal(state, slot) == ROOM
    assert not _creates(state, slot)


def test_a_tab_only_ever_mirrored_to_the_owners_dm_is_exempt(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _mirrored_slot(state, "chat-conductor", DISCORD_DM_CONVERSATION)
    state.sessions.clear_mirror_link(slot_history_key(slot))
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    assert sc.owner_dm_refusal(state, slot) == ""


# ── Ways the fact could be lost: none of them removes it. ──


def _tainted(tmp_path, monkeypatch):
    """A tab that was linked to a channel thread and then unlinked."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    state.sessions.clear_slack_link(effective_session_key(slot))
    assert _room(slot)
    return state, slot


def _relink_in_owner_dm(state, slot):
    state.slack_client.post_message = AsyncMock(return_value="1796324300.000100")
    _link(state, slot)
    return sc.owner_dm_refusal(state, slot)


def test_the_fact_survives_an_unlink(tmp_path, monkeypatch):
    state, slot = _tainted(tmp_path, monkeypatch)
    assert _relink_in_owner_dm(state, slot) == ROOM


def test_the_fact_survives_a_startup_prune_and_a_restart(tmp_path, monkeypatch):
    state, slot = _tainted(tmp_path, monkeypatch)
    store = state.sessions.get_slack_link.__self__
    store.prune()
    room_facts.reset_for_tests()  # a new process reads the file again
    from kiro_crew.dashboard.session_control_parts.link_history_clause import install_classifier

    install_classifier(state)
    assert _room(slot)
    assert _relink_in_owner_dm(state, slot) == ROOM


def test_the_fact_survives_a_session_delete(tmp_path, monkeypatch):
    state, slot = _tainted(tmp_path, monkeypatch)
    store = state.sessions.get_slack_link.__self__
    store.delete(effective_session_key(slot))
    assert _relink_in_owner_dm(state, slot) == ROOM


def test_the_fact_survives_a_takeover_by_another_session(tmp_path, monkeypatch):
    """The thread is handed to another tab (handoff, rival eviction): both keep their facts."""
    state = _slack_state(tmp_path, monkeypatch)
    first = _tab(state, "chat-first")
    _link(state, first, channel="C0PUBLIC01")
    second = _tab(state, "chat-second")
    state.link_slack(second.key, ANCHOR, "C0PUBLIC01")
    assert state.sessions.get_slack_link(effective_session_key(first)) == ("", "")
    assert _room(first) and _room(second)
    assert _relink_in_owner_dm(state, first) == ROOM


def test_the_fact_survives_a_restore_of_the_session_map(tmp_path, monkeypatch):
    """A session map restored from a backup taken before the room link holds no row
    for it; the fact is in its own file, which a map restore does not replace."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    store = state.sessions.get_slack_link.__self__
    key = effective_session_key(slot)
    # The restored map: the row as it was before the link, i.e. none.
    store._data.pop(key, None)
    store._thread_to_session.clear()
    slot._slack_linked = False
    slot._slack_thread_ts = ""
    slot._slack_channel = ""
    state._slack_to_slot.clear()
    room_facts.reset_for_tests()
    from kiro_crew.dashboard.session_control_parts.link_history_clause import install_classifier

    install_classifier(state)
    assert _room(slot)
    assert _relink_in_owner_dm(state, slot) == ROOM


def test_a_row_from_before_the_upgrade_keeps_its_answer_until_it_changes(tmp_path, monkeypatch):
    """Upgrade: no fact exists for a pre-upgrade row; a mirror on the owner's DM keeps
    today's answer, and the first post-upgrade write records the link it replaces."""
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    room_facts.set_classifier(lambda *a: True)  # the pre-upgrade build recorded nothing
    slot = _mirrored_slot(state, "chat-conductor", ChannelLink("discord", channel_id="-1009"))
    from kiro_crew.dashboard.session_control_parts.link_history_clause import install_classifier

    install_classifier(state)
    assert not _room(slot)
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    assert _room(slot)
    assert sc.owner_dm_refusal(state, slot) == ROOM


def test_an_unreadable_or_full_store_turns_the_exemption_off(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ""
    monkeypatch.setattr(room_facts, "_full", True)
    assert sc.owner_dm_refusal(state, slot) == ROOM


def test_only_keys_that_could_be_exempt_are_recorded():
    assert room_facts.could_be_exempt("dashboard:chat-1")
    assert room_facts.could_be_exempt("chat-1")
    assert room_facts.could_be_exempt("discord:kirocrew:direct:123:gen1")
    assert not room_facts.could_be_exempt("discord:kirocrew:group:9:gen1")
    assert not room_facts.could_be_exempt("slack:1796324248.053789")

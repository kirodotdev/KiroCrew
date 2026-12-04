"""A dashboard chat whose only link is a Slack thread the gateway opened in the owner's DM may conduct.

The gateway marks that thread when it posts a NEW anchor in the configured owner's
DM (``dashboard.chat_slack.link_slot_to_slack``, the auto-link hook and the
default Connect). Every other way a link is made, changed, restored or removed
leaves no mark, and a session whose link ever named a second conversation is
never exempt again, on Slack, Discord and Telegram alike. One test per row of the
link-writer table in ``docs/system-specs/modules/session-control.md``.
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

from kiro_crew.dashboard import chat_slack
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.owner_dm_mark import sign_owner_dm_mark, verify_owner_dm_mark
from kiro_crew.session_map import SessionMap

OWNER = "U0OWNER01"
OWNER_DM = "D0OWNERDM01"
ANCHOR = "1796324248.053789"
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"
RETIRED = "the outbound mirror points somewhere other than this conversation"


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


# ── Row 1: the one minter, a new anchor the gateway posts in the owner's DM. ──


@pytest.mark.usefixtures("open_ledger_gate")
def test_a_new_anchor_in_the_owners_dm_is_marked_and_conducts(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ""
    assert _creates(state, slot)
    key, refusal = _ledger_gate(state, _key(slot))
    assert refusal is None and key == slot.key


def test_connect_to_dm_by_name_is_the_same_anchor(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="dm")
    assert sc.owner_dm_refusal(state, slot) == ""


# ── Rows 2-3: the link handler's other shapes never mint. ──


def test_connect_to_a_channel_is_not_marked(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


def test_a_link_to_an_existing_thread_in_the_owners_dm_is_not_marked(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, existing_thread="1786300000.000200")
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


# ── Rows 5-10: every other Slack writer goes through set_slack_link, which never mints. ──


@pytest.mark.parametrize(
    "writer",
    ["link_slack", "set_slack_link"],
    ids=["link_slack (import, resume, bot join, channel claim, code channel)", "inbound registry"],
)
def test_other_slack_writers_leave_no_mark(tmp_path, monkeypatch, writer):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    if writer == "link_slack":
        state.link_slack(slot.key, ANCHOR, OWNER_DM)
    else:
        state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


def test_rewriting_the_same_thread_keeps_the_mark(tmp_path, monkeypatch):
    """The inbound registry and the turn entry re-write the same coordinates each turn."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, slot) == ""


# ── Rows 11-14: a relink, a handoff and an unlink retire the exemption for good. ──


def test_a_relink_to_a_channel_thread_retires_it(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_slack_link(effective_session_key(slot), "1786300000.000200", "C0PUBLIC01")
    assert sc.owner_dm_refusal(state, slot) != ""
    # Back to the same owner-DM thread: still refused, the link named another room.
    state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, slot) != ""
    assert not _creates(state, slot)


def test_an_unlink_then_a_new_anchor_is_a_relink(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.clear_slack_link(effective_session_key(slot))
    state.slack_client.post_message = AsyncMock(return_value="1796324300.000100")
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) != ""
    assert not _creates(state, slot)


def test_a_thread_handed_to_another_tab_is_not_marked_there(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    first = _tab(state, "chat-first")
    _link(state, first)
    second = _tab(state, "chat-second")
    state.link_slack(second.key, ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, second) == NOT_VERIFIED
    assert state.sessions.get_slack_link(effective_session_key(first)) == ("", "")


def test_a_chat_linked_to_a_channel_first_never_earns_the_mark(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    state.sessions.clear_slack_link(effective_session_key(slot))
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) != ""


# ── Rows 15-16: a restored or planted row carries only what the gateway signed. ──


def test_a_restored_row_without_the_mark_is_not_exempt(tmp_path, monkeypatch):
    """A row written before the mark existed (or by a restore) has none."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    key = effective_session_key(slot)
    state.sessions.set_slack_link(key, ANCHOR, OWNER_DM)
    reloaded = SessionMap()
    assert reloaded.link_history(key)[2] == ""
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED


def test_the_mark_survives_a_restart(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    key = effective_session_key(slot)
    mark = state.sessions.link_history(key)[2]
    assert verify_owner_dm_mark(key, OWNER_DM, ANCHOR, OWNER, mark)


@pytest.mark.parametrize(
    "tamper",
    ["other session", "other channel", "other thread", "other owner", "garbage"],
)
def test_a_planted_or_moved_mark_does_not_verify(tmp_path, monkeypatch, tamper):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    key = effective_session_key(slot)
    state.sessions.set_slack_link(key, ANCHOR, OWNER_DM)
    forged = {
        "other session": sign_owner_dm_mark("dashboard:chat-other", OWNER_DM, ANCHOR, OWNER),
        "other channel": sign_owner_dm_mark(key, "D0SOMEONE1", ANCHOR, OWNER),
        "other thread": sign_owner_dm_mark(key, OWNER_DM, "1786300000.000200", OWNER),
        "other owner": sign_owner_dm_mark(key, OWNER_DM, ANCHOR, "U0SOMEONE"),
        "garbage": "zz",
    }[tamper]
    assert state.sessions.mark_slack_owner_dm(key, ANCHOR, OWNER_DM, forged)
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED


def test_an_owner_change_invalidates_the_mark(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.owner_id = "U0NEWOWNER"
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED


def test_a_mirror_row_beside_the_marked_thread_is_a_second_audience(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    assert sc.owner_dm_refusal(state, slot) != ""
    assert not _creates(state, slot)


def test_an_unattended_tab_is_never_exempt(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state, "workflow-run-1")
    _link(state, slot)
    assert (
        sc.owner_dm_refusal(state, slot)
        == "the session is unattended, not a person's dashboard tab"
    )


# ── Row 17: F3 on Discord and Telegram, a relink retires the exemption for good. ──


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
    assert sc.owner_dm_refusal(state, slot) == RETIRED
    assert not _creates(state, slot)


def test_a_tab_first_mirrored_to_the_owners_dm_is_still_exempt(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _mirrored_slot(state, "chat-conductor", DISCORD_DM_CONVERSATION)
    # Re-binding the same DM (a dispatcher rebind, an unlink and relink) is not a relink.
    state.sessions.clear_mirror_link(slot_history_key(slot))
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    assert sc.owner_dm_refusal(state, slot) == ""


def test_a_row_from_before_the_history_is_judged_on_its_link(tmp_path, monkeypatch):
    """Upgrade: a mirror row with no history keeps today's answer until it is relinked."""
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _mirrored_slot(state, "chat-conductor", DISCORD_DM_CONVERSATION)
    store = state.sessions.link_history.__self__
    entry = store._data[store._mirror_key(slot_history_key(slot))]
    entry.pop("link_first", None)
    assert sc.owner_dm_refusal(state, slot) == ""
    state.sessions.set_mirror_link(slot_history_key(slot), ChannelLink("discord", channel_id="x"))
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    assert sc.owner_dm_refusal(state, slot) == RETIRED

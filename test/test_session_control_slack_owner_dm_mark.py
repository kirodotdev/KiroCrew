"""A dashboard chat whose Slack link the gateway opened in the owner's own DM may conduct.

The gateway marks a Slack thread it posts as a NEW anchor in the configured owner's
DM (``dashboard.chat_slack.link_slot_to_slack``: the auto-link hook and the default
Connect). The exemption reads only the link row as it is now: the mark must verify
for this session, channel, thread and owner. Every other Slack link is not exempt.
One test per row of the link-writer table in
``docs/system-specs/modules/session-control.md``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_session_control_owner_dm import open_ledger_gate  # noqa: F401 - fixture
from test_session_control_owner_dm import (
    DISCORD_DM_CONVERSATION,
    DISCORD_DM_PAIRING,
    _key,
    _ledger_gate,
    _owner_discord,
    _state,
)

from kiro_crew.dashboard import chat_slack
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.owner_dm_mark import sign_owner_dm_mark

OWNER = "U0OWNER01"
OWNER_DM = "D0OWNERDM01"
ANCHOR = "1796324248.053789"
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"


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


def test_the_inbound_rewrite_of_the_same_thread_keeps_the_mark(tmp_path, monkeypatch):
    """The inbound registry and the turn entry re-write the same coordinates each turn."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_slack_link(effective_session_key(slot), ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, slot) == ""


# ── Rows 2-10: every other way a Slack link is made is not exempt. ──


def test_connect_to_a_channel_is_not_exempt(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    assert not _creates(state, slot)


def test_a_link_to_an_existing_thread_is_not_exempt(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, existing_thread="1786300000.000200")
    assert not _creates(state, slot)


@pytest.mark.parametrize("writer", ["link_slack", "persisted", "set_slack_link"])
def test_other_slack_writers_are_not_exempt(tmp_path, monkeypatch, writer):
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


# ── Owner DM to owner DM, and the normal reconnect. ──


def test_the_owners_slack_dm_then_the_owners_discord_dm_conducts(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    _owner_discord(state, dm_pairings=DISCORD_DM_PAIRING)
    slot = _tab(state)
    _link(state, slot)
    state.sessions.set_mirror_link(slot_history_key(slot), DISCORD_DM_CONVERSATION)
    # Both still bound: two audiences, refused as before.
    assert sc.owner_dm_refusal(state, slot) != ""
    state.sessions.clear_slack_link(effective_session_key(slot))
    assert sc.owner_dm_refusal(state, slot) == ""


def test_an_unlink_and_a_new_anchor_in_the_owners_dm_conducts(tmp_path, monkeypatch):
    """Also the upgrade path: an unmarked link is reconnected in the owner's DM."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot, channel="C0PUBLIC01")
    assert not _creates(state, slot)
    state.sessions.clear_slack_link(effective_session_key(slot))
    state.slack_client.post_message = AsyncMock(return_value="1796324300.000100")
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ""
    assert _creates(state, slot)


# ── The current row only: what moves it off the marked thread ends the exemption. ──


@pytest.mark.parametrize(
    "relink",
    [
        ("C0PUBLIC01", "1796324300.000100"),  # a channel thread
        (OWNER_DM, "1786300000.000200"),  # an existing thread, even in the owner's DM
    ],
    ids=["channel-thread", "existing-thread"],
)
def test_a_relink_mid_turn_ends_the_exemption_at_the_next_gate_call(tmp_path, monkeypatch, relink):
    """The gate reads the live row on every call, so a turn that started exempt is
    refused at its next create once the chat points anywhere else."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    assert _creates(state, slot)
    channel, thread = relink
    state.sessions.set_slack_link(effective_session_key(slot), thread, channel)
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


def test_a_relink_back_to_the_marked_thread_is_not_exempt(tmp_path, monkeypatch):
    """The mark dies with the link it was minted for; relinking to the same thread
    by its coordinates (``!link-to-dashboard``, an existing-thread Connect) brings no
    new mark."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    key = effective_session_key(slot)
    state.sessions.set_slack_link(key, "1796324300.000100", "C0PUBLIC01")
    state.sessions.set_slack_link(key, ANCHOR, OWNER_DM)
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED


def test_a_restored_row_without_the_mark_is_not_exempt(tmp_path, monkeypatch):
    """A row restored from a backup, or written before the upgrade, has no mark."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    store = state.sessions.get_slack_link.__self__
    store._data[effective_session_key(slot)].pop("slack_owner_dm_mark")
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


def test_a_thread_another_session_claims_takes_the_mark_with_it(tmp_path, monkeypatch):
    """A rival claim evicts the first row's link, and its mark goes in the same write."""
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    key = effective_session_key(slot)
    state.sessions.set_slack_link("dashboard:chat-rival", ANCHOR, OWNER_DM)
    store = state.sessions.get_slack_link.__self__
    assert "slack_owner_dm_mark" not in store._data[key]
    assert state.sessions.slack_owner_dm_mark(key) == ""
    assert sc.owner_dm_refusal(state, slot) != ""


def test_a_new_signing_key_retires_every_mark(tmp_path, monkeypatch):
    """A mark minted under the old token signing key does not verify under a new one."""
    from kiro_crew import owner_dm_mark

    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    assert sc.owner_dm_refusal(state, slot) == ""
    monkeypatch.setattr(owner_dm_mark.token_secret, "_get_secret", lambda: b"\x01" * 32)
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert not _creates(state, slot)


def test_an_owner_lookup_that_misses_refuses_that_call_only(tmp_path, monkeypatch):
    state = _slack_state(tmp_path, monkeypatch)
    slot = _tab(state)
    _link(state, slot)
    key = effective_session_key(slot)
    mark = state.sessions.slack_owner_dm_mark(key)
    assert mark
    state.owner_id = None
    assert sc.owner_dm_refusal(state, slot) == NOT_VERIFIED
    assert state.sessions.slack_owner_dm_mark(key) == mark
    state.owner_id = OWNER
    assert sc.owner_dm_refusal(state, slot) == ""

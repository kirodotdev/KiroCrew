"""A turn's opening row put back after a restart keeps its send id and its marks.

While a local turn runs, the metadata line holds a copy of the row that opened it,
so a restart that lost the row (it rides the periodic flush) puts it back before it
lands the interruption row. The copy keeps the row's identity, including the
client's send id, and the marks that say whose text the row is. A Shared Crew
send's restart note then finds the row by that send id: one send has one user row
and one interruption row after the restart, not two of each. The person-typed mark
and every directive flag stay off the copy, so a hand-edited metadata line cannot
grant a restored row anything.

The tests write the marker through the real admission (``_begin_local_turn_marker``),
restore through the real ``_rehydrate_slot_from_history`` and its reconcile, and
deliver the note through the real ``reconcile_note`` and ``_deliver``, on a real
``ConversationLog`` in ``tmp_path``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.chat_runner import _begin_local_turn_marker
from kiro_crew.shared_crew import admission_entry, attribution, host_hooks
from kiro_crew.shared_crew.admission import OperationKind, OperationState
from kiro_crew.shared_crew.contracts import Principal

BOUND = 30.0
SLOT = "chat-1"
SEND_ID = "send-448"
_WRITER = Principal.system("writer-r448")
#: The writer's stored stamp (``attribution.author_stamp``), spelled out so the
#: tree prove.py builds without the fix, which has no ``author_stamp``, still collects.
AUTHOR = {**_WRITER.to_public_dict(), "provider": _WRITER.provider}
#: The row meta keys, spelled out so a revert of the fix cannot hide behind an import.
_CARD = "cardOrigin"
_MARK = "textInjected"
_RESTART_KIND = "gateway_restart_interruption"


def _state(tmp_path, monkeypatch) -> object:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    return state


async def _cut_mid_turn(tmp_path, monkeypatch, opener_meta: dict) -> tuple[dict, object]:
    """Admit a turn whose opening row never reached disk, then restart and restore.

    Returns the live opening row and the restored slot. The earlier answer is
    saved; the opener is appended after that save, so only the marker's copy of
    it is on disk when the process dies.
    """
    before = _state(tmp_path, monkeypatch)
    slot = before.get_or_create_slot(SLOT)
    slot.append("user", "earlier question", "msg msg-u")
    slot.append("assistant", "earlier answer", "msg msg-a")
    assert await asyncio.to_thread(_save_slot_to_history, before, slot, force=True)
    live = slot.append("user", "the send the restart cut", "msg msg-u", meta=dict(opener_meta))
    slot._turn_generation = 7
    await asyncio.wait_for(_begin_local_turn_marker(before, slot, 7), BOUND)

    after = _state(tmp_path, monkeypatch)
    restored = _rehydrate_slot_from_history(after, SLOT)
    assert restored is not None
    return live, (after, restored)


def _opener(restored) -> dict:
    users = [m for m in restored.messages if m.get("role") == "user"]
    assert users[-1]["content"] == "the send the restart cut"
    return users[-1]


def _note_work(state: OperationState) -> SimpleNamespace:
    return SimpleNamespace(
        operation=OperationKind.CHAT_TURN,
        state=state,
        extra={},
        reason=None,
        session_key=f"dashboard:{SLOT}",
    )


@pytest.mark.asyncio
async def test_a_shared_crew_send_cut_mid_turn_has_one_user_row_after_the_restart(
    tmp_path, monkeypatch
):
    _live, (after, restored) = await _cut_mid_turn(
        tmp_path, monkeypatch, {"sendId": SEND_ID, "author": AUTHOR}
    )
    note = host_hooks.reconcile_note(after)
    note(
        _note_work(OperationState.UNKNOWN_OUTCOME),
        {
            admission_entry.CHAT_PROMPT_PAYLOAD_KEY: "the send the restart cut",
            admission_entry.CHAT_AUTHOR_PAYLOAD_KEY: AUTHOR,
            admission_entry.CHAT_SEND_ID_PAYLOAD_KEY: SEND_ID,
        },
    )
    host_hooks.mark_sessions_restored(after)
    await asyncio.wait_for(getattr(after, "_shared_crew_note_delivery"), BOUND)

    tail = restored.messages[2:]
    assert [m["role"] for m in tail] == ["user", "error"]
    assert tail[0]["meta"]["sendId"] == SEND_ID
    # The one interruption row is the restore's, which carries the Resume.
    assert tail[1]["meta"]["kind"] == _RESTART_KIND


@pytest.mark.asyncio
async def test_a_send_the_restart_note_calls_not_started_keeps_its_own_note(tmp_path, monkeypatch):
    """A note that says something the restore's row does not still lands, once."""
    _live, (after, restored) = await _cut_mid_turn(tmp_path, monkeypatch, {"sendId": SEND_ID})
    note = host_hooks.reconcile_note(after)
    note(
        _note_work(OperationState.CANCELLED),
        {
            admission_entry.CHAT_PROMPT_PAYLOAD_KEY: "the send the restart cut",
            admission_entry.CHAT_SEND_ID_PAYLOAD_KEY: SEND_ID,
        },
    )
    host_hooks.mark_sessions_restored(after)
    await asyncio.wait_for(getattr(after, "_shared_crew_note_delivery"), BOUND)

    assert [m["role"] for m in restored.messages[2:]] == ["user", "error", "error"]
    assert restored.messages[-1]["content"] == host_hooks.NOTE_NOT_STARTED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marks",
    [
        {_CARD: True, _MARK: True, "author": AUTHOR, "sendId": SEND_ID},
        {"turnActor": "app", "appLabel": "Status page", _MARK: True},
        {"turnActor": "cron", "slackText": True},
        {"slackText": True, "personAuthorityWithheld": True, "channelOrigin": True},
        {"outOfMemory": True, "webhookLabel": "CI"},
    ],
    ids=["dashboard-card", "app-send", "slack-copy", "channel-row", "webhook"],
)
async def test_a_marked_opener_comes_back_with_its_marks(tmp_path, monkeypatch, marks):
    live, (_after, restored) = await _cut_mid_turn(tmp_path, monkeypatch, marks)

    row = _opener(restored)
    assert row["meta"] == {"mid": live["meta"]["mid"], **marks}


@pytest.mark.asyncio
async def test_a_granting_flag_on_the_opener_does_not_come_back(tmp_path, monkeypatch):
    """Control: the person-typed mark and a directive flag stay off the copy."""
    live, (_after, restored) = await _cut_mid_turn(
        tmp_path,
        monkeypatch,
        {"human": True, "_directive_user_origin": True, "sendId": SEND_ID},
    )

    row = _opener(restored)
    assert row["meta"]["mid"] == live["meta"]["mid"]
    assert "human" not in row["meta"]
    assert "_directive_user_origin" not in row["meta"]


def test_a_planted_copy_keeps_only_well_formed_marks(tmp_path, monkeypatch):
    """Control: the metadata line is a writable file, so each mark is re-checked."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot(SLOT)
    slot.append("user", "earlier question", "msg msg-u")
    slot.append("assistant", "earlier answer", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    state.conversation_log.update_metadata(
        f"dashboard:{SLOT}",
        {
            "turn_in_flight_generation": 4,
            "turn_in_flight_prompt": {
                "role": "user",
                "content": "planted",
                "ts": "",
                "meta": {
                    "mid": "m-planted",
                    "human": True,
                    _CARD: "yes",
                    _MARK: 1,
                    "slackText": True,
                    "channelOrigin": "yes",
                    "turnActor": 3,
                    "appLabel": "",
                    "sendId": "not a send id",
                    "author": {"id": 5},
                },
            },
        },
    )

    after = _state(tmp_path, monkeypatch)
    restored = _rehydrate_slot_from_history(after, SLOT)

    assert restored is not None
    row = [m for m in restored.messages if m.get("role") == "user"][-1]
    assert row["meta"]["mid"] == "m-planted"
    for dropped in ("human", _CARD, _MARK, "channelOrigin", "turnActor", "appLabel", "sendId"):
        assert dropped not in row["meta"]
    # An unreadable author comes back as Unknown, if at all: it loses its label,
    # never gains one.
    assert row["meta"].get("author", attribution.author_stamp(Principal.unknown())) == (
        attribution.author_stamp(Principal.unknown())
    )


@pytest.mark.asyncio
async def test_a_typed_opener_comes_back_with_no_mark_it_did_not_have(tmp_path, monkeypatch):
    """Control: the person's own row gains no mark through the restore."""
    live, (_after, restored) = await _cut_mid_turn(tmp_path, monkeypatch, {"sendId": SEND_ID})

    row = _opener(restored)
    assert row["meta"]["mid"] == live["meta"]["mid"]
    for mark in (_CARD, _MARK, "turnActor", "appLabel", "slackText", "channelOrigin", "author"):
        assert mark not in row["meta"]

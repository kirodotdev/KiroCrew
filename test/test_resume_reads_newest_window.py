"""Opening a large chat from History reads only its newest window.

``POST /api/chat/slots/{slot}/resume`` hydrates a slot from its transcript. For a
chain over ``slot_window_tail.TAIL_WINDOW_THRESHOLD_BYTES`` it now decodes the
newest window through the page index and counts the older rows, the way the
startup restore already did, instead of parsing every row the chat ever wrote.
The cost is pinned by counting the rows the full reader parses, never by timing.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import slot_window_tail
from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history
from kiro_crew.dashboard.chat_handlers import resume_slot_from_history
from kiro_crew.dashboard.state import durable_row_count
from kiro_crew.history import ConversationLog

ROWS = 1200
WINDOW = 500


@pytest.fixture(autouse=True)
def home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def parsed(monkeypatch) -> list[int]:
    """Rows each full transcript read parsed, in call order."""
    calls: list[int] = []
    real = ConversationLog._read_messages

    def counted(self, *args, **kwargs):
        out = real(self, *args, **kwargs)
        calls.append(len(out))
        return out

    monkeypatch.setattr(ConversationLog, "_read_messages", counted)
    return calls


def _boot(tmp_path):
    state = _make_state(tmp_path / "sessions")
    state.sessions._session_map.get = MagicMock(return_value="")
    return state


async def _saved_chat(tmp_path, meta: dict | None = None) -> str:
    """A closed chat of ROWS rows on disk, with *meta* merged into its first line."""
    state = _boot(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(ROWS // 2):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    key = _history_key_for("s1")
    if meta:
        await asyncio.to_thread(state.conversation_log.update_metadata, key, meta)
    return key


async def _resume(tmp_path, key: str):
    state = _boot(tmp_path)
    outcome = await resume_slot_from_history(state, name="s1", history_key=key)
    assert outcome.refusal is None
    return outcome


@pytest.mark.asyncio
async def test_a_large_chat_resumes_without_a_full_read(home, monkeypatch, parsed):
    key = await _saved_chat(home)
    monkeypatch.setattr(slot_window_tail, "TAIL_WINDOW_THRESHOLD_BYTES", 0)
    parsed.clear()

    outcome = await _resume(home, key)

    assert max(parsed, default=0) < WINDOW, parsed
    slot = outcome.slot
    assert outcome.total == ROWS
    assert [m["content"] for m in slot.messages] == [
        f"{'question' if i % 2 == 0 else 'answer'} {i // 2}" for i in range(ROWS - WINDOW, ROWS)
    ]
    assert slot._disk_older_count == ROWS - WINDOW
    assert slot._disk_older_durable_count == ROWS - WINDOW


@pytest.mark.asyncio
async def test_the_window_resume_places_rows_as_the_full_read_does(home, monkeypatch):
    key = await _saved_chat(home)
    full = (await _resume(home, key)).slot
    fields = (
        "_disk_older_count",
        "_disk_older_durable_count",
        "_disk_older_rotated_rows",
        "_disk_older_chained_rows",
        "_disk_window_len",
    )
    expected = {name: getattr(full, name) for name in fields}

    monkeypatch.setattr(slot_window_tail, "TAIL_WINDOW_THRESHOLD_BYTES", 0)
    windowed = (await _resume(home, key)).slot

    assert {name: getattr(windowed, name) for name in fields} == expected
    assert [m["content"] for m in windowed.messages] == [m["content"] for m in full.messages]
    assert windowed._disk_older_durable_count + durable_row_count(windowed.messages) == ROWS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta",
    [
        {"turn_in_flight_generation": 3, "turn_in_flight_prompt": "question 599"},
        {"deferred_notes": [{"id": "n1", "text": "held"}]},
    ],
    ids=["local_turn_marker", "held_notes"],
)
async def test_a_line_settled_against_every_row_still_reads_in_full(
    home, monkeypatch, parsed, meta
):
    key = await _saved_chat(home, meta)
    monkeypatch.setattr(slot_window_tail, "TAIL_WINDOW_THRESHOLD_BYTES", 0)
    parsed.clear()

    await _resume(home, key)

    assert max(parsed, default=0) == ROWS, parsed


@pytest.mark.asyncio
async def test_a_marker_written_after_the_window_was_chosen_refuses(home, monkeypatch):
    key = await _saved_chat(home)
    monkeypatch.setattr(slot_window_tail, "TAIL_WINDOW_THRESHOLD_BYTES", 0)
    real = slot_window_tail.read_resumed

    def then_mark(conv_log, k, meta):
        rows = real(conv_log, k, meta)
        conv_log.update_metadata(k, {"deferred_notes": [{"id": "n1", "text": "held"}]})
        return rows

    monkeypatch.setattr(slot_window_tail, "read_resumed", then_mark)
    state = _boot(home)

    outcome = await resume_slot_from_history(state, name="s1", history_key=key)

    assert outcome.refusal is not None and outcome.refusal.code == "resume_conflict"
    assert "s1" not in state._slots


def test_a_small_chat_is_not_read_as_a_window(home):
    log = ConversationLog(home / "sessions")
    log.append("k", "user", "hello")
    assert slot_window_tail.restored_tail(log, "k", {}, WINDOW) is None

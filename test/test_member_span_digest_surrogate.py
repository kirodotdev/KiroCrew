"""A member store's span digest covers a transcript row that holds a lone surrogate.

A row can hold half of an emoji's escape pair (``json.loads('"\\ud83d"')``): a chat
message sent as a JSON escape, or a reply clipped by code unit by another program,
keeps it through the transcript round trip. The digest hashes the row as it is, so
the span commits on its one model call and a replay finds its receipt.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import memory_stores
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.vector_memory import (
    consolidation_source_digest,
    create_member_database,
    open_member_database,
)

HALF_EMOJI = json.loads('"\\ud83d"')
WHOLE_EMOJI = "\U0001f600"
ORDINARY_DIGEST = "cfc2450525bd52ee5ea160b2778682ec504cd815ca67fb46bd223155be0ea6dd"


@pytest.fixture
def member_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    path = tmp_path / "memory_stores" / "alice-store" / "memory.db"
    create_member_database(path, member_id="alice-id", store_id="alice-store")
    store = open_member_database(path, member_id="alice-id", store_id="alice-store")
    try:
        yield store
    finally:
        store.close()


def _digest_or_fail(rows: list[dict]) -> str:
    try:
        return consolidation_source_digest(rows)
    except UnicodeEncodeError as exc:
        pytest.fail(f"the span digest refused a row holding a lone surrogate: {exc}")


def _row(text: str) -> dict:
    return {"role": "user", "content": text, "index": 0}


def _turns(first_text: str) -> list[dict]:
    meta = {HUMAN_TURN_META_KEY: True}
    return [
        {"role": "user", "content": first_text, "meta": meta},
        {"role": "assistant", "content": "Noted."},
        {"role": "user", "content": "My shell is zsh.", "meta": meta},
    ]


_EXTRACTION = {
    "history_entry": "The person named their shell.",
    "semantic": [{"key": "pref.shell", "value": "zsh", "confidence": 0.9}],
}


async def _one_pass(member_db, monkeypatch, turns: list[dict]):
    """Run one consolidation pass of ``chat:alice`` over *turns*, its model answering
    ``_EXTRACTION``; returns the consolidator and its transcript log."""
    from consolidation_lease_helpers import lease_aware_log

    from kiro_crew.context import ContextBuilder
    from kiro_crew.history_consolidation import HistoryConsolidator

    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (turns, len(turns), 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    writer = HistoryConsolidator(log, memory, vector_store=member_db, migrated=True)
    writer._call_llm = AsyncMock(return_value=dict(_EXTRACTION))
    writer._note_failed_attempt = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.store_of_session", lambda *_: "alice-store")
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda *_: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=member_db))
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda **_: memory)
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", lambda **_: None)
    try:
        await writer._consolidate("chat:alice")
    except UnicodeEncodeError as exc:
        pytest.fail(f"the pass raised from the span digest: {exc}")
    return writer, log


def _receipt_count(store) -> int:
    return store.db.execute("SELECT COUNT(*) FROM memory_consolidations").fetchone()[0]


def test_digest_of_a_row_with_a_lone_surrogate_is_a_hash_that_tells_it_from_a_replacement():
    held = _digest_or_fail([_row(f"I use vim {HALF_EMOJI} now.")])

    assert len(held) == 64 and set(held) <= set("0123456789abcdef")
    assert held != consolidation_source_digest([_row("I use vim ? now.")])
    assert held != consolidation_source_digest([_row("I use vim \ufffd now.")])
    assert held != consolidation_source_digest([_row("I use vim  now.")])


def test_digest_of_text_that_encodes_is_unchanged():
    assert consolidation_source_digest([_row("I use zsh.")]) == ORDINARY_DIGEST


@pytest.mark.asyncio
async def test_pass_commits_a_span_whose_row_holds_a_lone_surrogate_on_one_model_call(
    member_db, monkeypatch
):
    turns = _turns(f"My editor is vim {HALF_EMOJI} now.")

    writer, log = await _one_pass(member_db, monkeypatch, turns)

    assert writer._call_llm.await_count == 1
    writer._note_failed_attempt.assert_not_awaited()
    log.mark_consolidated.assert_called_once_with("chat:alice", len(turns), 0)
    assert json.loads(member_db.get_semantic("pref.shell")["value_json"]) == "zsh"
    assert _receipt_count(member_db) == 1


def test_replaying_the_committed_span_returns_its_receipt(member_db):
    rows = [_row(f"I use vim {HALF_EMOJI} now."), _row("My shell is zsh.")]
    arguments = dict(
        source_id="span-1",
        session_key="chat:alice",
        source_total=len(rows),
        snapshot={},
        messages=rows,
        result={"semantic": [{"key": "pref.shell", "value": "zsh", "confidence": 0.9}]},
    )
    try:
        first = member_db.apply_consolidation(**arguments)
    except UnicodeEncodeError as exc:
        pytest.fail(f"the span digest refused a row holding a lone surrogate: {exc}")

    assert member_db.apply_consolidation(**arguments) == first
    assert first["semantic"] == 1
    assert _receipt_count(member_db) == 1


@pytest.mark.asyncio
async def test_pass_commits_a_span_whose_row_holds_a_whole_emoji_on_one_model_call(
    member_db, monkeypatch
):
    turns = _turns(f"My editor is vim {WHOLE_EMOJI} now.")

    writer, log = await _one_pass(member_db, monkeypatch, turns)

    assert writer._call_llm.await_count == 1
    writer._note_failed_attempt.assert_not_awaited()
    log.mark_consolidated.assert_called_once_with("chat:alice", len(turns), 0)
    assert _receipt_count(member_db) == 1

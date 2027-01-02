"""An edit of a chat with archived rows goes by the row's own id, or it is refused.

A size rotation moves the oldest rows into the archive. Rewind and edit-resend cut
the live file only when the prompt and every row after it are in no archive.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_rotated_chat_reads import _corpus, _edit_resend_app, _rotated_open_chat

ROUTES = pytest.mark.parametrize("route", ["rewind", "edit-resend"])


@pytest.fixture(autouse=True)
def _no_agent_run(_floor_monkeypatch):
    """An accepted edit starts no agent."""
    for module in ("chat_rewind", "chat_regenerate"):
        _floor_monkeypatch.setattr(
            f"kiro_crew.dashboard.{module}._run_chat", AsyncMock(return_value=None)
        )


def _sessions_double(state) -> None:
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.aflush = AsyncMock()
    state.sessions._session_map.get = MagicMock(return_value="")


def _row(slot, content: str) -> dict:
    return next(m for m in slot.messages if m.get("content") == content)


def _archive(state) -> dict[str, bytes]:
    folder = state.conversation_log._dir / "archive"
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*.jsonl"))}


async def _edit(state, route: str, body: dict) -> tuple[int, dict]:
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/chat/slots/s1/{route}", json={"content": "edited", **body})
        return resp.status, await resp.json()


async def _refused(state, slot, key, route: str, body: dict) -> None:
    """The edit answers 409 and changes no row, no file and no conversation."""
    before = [m.get("content") for m in slot.messages]
    live, archive = state.conversation_log._path(key).read_bytes(), _archive(state)
    status, answer = await _edit(state, route, body)
    assert status == 409, answer
    assert answer["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before
    assert state.conversation_log._path(key).read_bytes() == live
    assert _archive(state) == archive
    state.sessions.discard_conversation.assert_not_awaited()


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("prompt", ["question 149", "question 120"])
async def test_a_live_prompt_of_a_rotated_chat_edits_by_id(tmp_path, monkeypatch, route, prompt):
    """The live rows are cut at the prompt; every archived row stays, byte for byte."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row = _row(slot, prompt)
    corpus, archive = _corpus(state, key), _archive(state)
    assert archive
    status, answer = await _edit(
        state, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]}
    )
    assert status == 200, answer
    assert _corpus(state, key) == [*corpus[: corpus.index(prompt)], "edited"]
    assert slot.messages[-1]["content"] == "edited"
    after = _archive(state)
    assert {name: after.get(name) for name in archive} == archive


@pytest.mark.asyncio
@ROUTES
async def test_the_id_wins_over_a_shared_ts(tmp_path, monkeypatch, route):
    """Two prompts carry one stamp; the edit lands on the row the id names."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row, twin = _row(slot, "question 149"), _row(slot, "question 140")
    corpus = _corpus(state, key)
    status, answer = await _edit(
        state, route, {"ts": twin["ts"], "at_message_id": row["meta"]["mid"]}
    )
    assert status == 200, answer
    assert _corpus(state, key) == [*corpus[: corpus.index("question 149")], "edited"]


@pytest.mark.asyncio
@ROUTES
async def test_a_prompt_the_archive_or_no_row_holds_is_refused(tmp_path, monkeypatch, route):
    """An archived prompt, an unknown id, an answer's id, and no id at all: nothing is cut."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    archived, live = _row(slot, "question 10"), _row(slot, "question 149")
    for body in (
        {"ts": archived["ts"], "at_message_id": archived["meta"]["mid"]},
        {"ts": live["ts"], "at_message_id": "no-such-row"},
        {"ts": live["ts"], "at_message_id": _row(slot, "answer 149")["meta"]["mid"]},
        {"ts": live["ts"]},
    ):
        await _refused(state, slot, key, route, body)


def _add_line(path, row: dict) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("extra", ["duplicate", "no_id", "torn"])
async def test_a_live_file_that_cannot_vouch_for_the_cut_is_refused(
    tmp_path, monkeypatch, route, extra
):
    """The id twice, a later row without one, a line that does not parse: nothing is cut."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row, path = _row(slot, "question 149"), state.conversation_log._path(key)
    if extra == "torn":
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"role": "user", "content": "cut of\n')
    else:
        meta = {"mid": row["meta"]["mid"]} if extra == "duplicate" else {}
        _add_line(path, {"role": "user", "content": "again", "ts": row["ts"], "meta": meta})
    await _refused(state, slot, key, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]})


@pytest.mark.asyncio
@ROUTES
async def test_a_later_row_with_an_archived_copy_is_refused(tmp_path, monkeypatch, route):
    """The prompt is live-only, but a row the cut would drop is also in the archive."""
    from kiro_crew.history_archive_text import rotated_segment_paths

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row, later = _row(slot, "question 149"), _row(slot, "answer 149")
    log = state.conversation_log
    _add_line(rotated_segment_paths(log._dir, log._path(key).stem)[-1], later)
    await _refused(state, slot, key, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]})


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("check", [1, 2])
async def test_a_file_that_changes_after_the_read_refuses_the_edit(
    tmp_path, monkeypatch, route, check
):
    """A row lands before the teardown (1) or before the write (2): 409, and it is kept."""
    from kiro_crew.dashboard import rotated_edit

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row, path = _row(slot, "question 149"), state.conversation_log._path(key)
    real, calls = rotated_edit.holds, []

    def row_lands_first(log, k, tail):
        calls.append(k)
        if len(calls) == check:
            _add_line(path, {"role": "assistant", "content": "late", "meta": {"mid": "late-1"}})
        return real(log, k, tail)

    monkeypatch.setattr(rotated_edit, "holds", row_lands_first)
    status, answer = await _edit(
        state, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]}
    )
    assert status == 409, answer
    assert answer["code"] == "rewind_rotated_chat"
    assert len(calls) >= check
    assert state.sessions.discard_conversation.await_count == check - 1
    corpus = _corpus(state, key)
    assert "late" in corpus and "question 149" in corpus and "edited" not in corpus


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("change", ["archive", "chain"])
async def test_another_file_that_changes_after_the_read_refuses_the_edit(
    tmp_path, monkeypatch, route, change
):
    """An archive segment or another file of the chat changes before the write: 409."""
    from kiro_crew.dashboard import rotated_edit
    from kiro_crew.history_archive_text import rotated_segment_paths

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row, log = _row(slot, "question 149"), state.conversation_log
    path = rotated_segment_paths(log._dir, log._path(key).stem)[-1]
    if change == "chain":
        path = _older_chain_file(monkeypatch, log, key)
    real, calls = rotated_edit.holds, []

    def file_changes_first(conv_log, k, tail):
        calls.append(k)
        if len(calls) == 2:  # the check under the transcript lock
            _add_line(path, {"role": "assistant", "content": "late", "meta": {"mid": "late-1"}})
        return real(conv_log, k, tail)

    monkeypatch.setattr(rotated_edit, "holds", file_changes_first)
    status, answer = await _edit(
        state, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]}
    )
    assert (status, answer.get("code")) == (409, "rewind_rotated_chat"), answer
    live = [m.get("content") for m in log.read_messages(key)]
    assert "question 149" in live and "edited" not in live


def _older_chain_file(monkeypatch, log, key: str, *rows: dict):
    """An older transcript of the same chat, holding *rows*."""
    older = f"{key}-older"
    log._path(older).write_text(json.dumps({"_type": "metadata", "created_at": "x"}) + "\n")
    for row in rows:
        _add_line(log._path(older), row)
    monkeypatch.setattr(log, "chained_keys", lambda _key: [older, key])
    return log._path(older)


@pytest.mark.asyncio
async def test_a_dropped_row_with_a_copy_in_an_older_file_of_the_chat_is_refused(
    tmp_path, monkeypatch
):
    """The older file holds a row the cut would drop, so the cut cannot be placed."""
    from kiro_crew.dashboard import rotated_edit

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    log, mid = state.conversation_log, _row(slot, "question 149")["meta"]["mid"]
    other = {"role": "user", "content": "other", "meta": {"mid": "other-1"}}
    _older_chain_file(monkeypatch, log, key, other)
    assert rotated_edit.read(log, key, mid, slot.messages) is not None
    _older_chain_file(monkeypatch, log, key, other, _row(slot, "answer 149"))
    assert rotated_edit.read(log, key, mid, slot.messages) is None


@pytest.mark.asyncio
@ROUTES
async def test_archived_rows_with_no_recorded_rotation_refuse_the_edit(
    tmp_path, monkeypatch, route
):
    """Nothing says which side of an unrecorded rotation the window was loaded on."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    row = _row(slot, "question 149")
    await asyncio.to_thread(state.conversation_log.update_metadata, key, {"rotation_generation": 0})
    slot._disk_older_generation = 0
    await _refused(state, slot, key, route, {"ts": row["ts"], "at_message_id": row["meta"]["mid"]})


@pytest.mark.asyncio
async def test_a_rewind_that_keeps_sub_agents_refuses_a_rotated_chat(tmp_path, monkeypatch):
    """A save refused after the swap could not undo it: 409 before the swap."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    _sessions_double(state)
    size = state.conversation_log._path(key).stat().st_size
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", size * 100)  # far from it
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async",
        AsyncMock(return_value=True),
    )
    state.sessions.swap_conversation = AsyncMock(return_value="swapped")
    row = _row(slot, "question 149")
    body = {"ts": row["ts"], "at_message_id": row["meta"]["mid"]}
    await _refused(state, slot, key, "rewind", body)
    state.sessions.swap_conversation.assert_not_awaited()


@pytest.mark.asyncio
@ROUTES
async def test_the_next_turns_save_clears_the_refusal_after_a_rotation(
    tmp_path, monkeypatch, route
):
    """Rotated while open and not saved since: refused. One turn later the same prompt edits."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150, save=False)
    _sessions_double(state)
    row = _row(slot, "question 149")
    body = {"ts": row["ts"], "at_message_id": row["meta"]["mid"]}
    await _refused(state, slot, key, route, body)
    slot.append("user", "one more")
    slot.append("assistant", "sure")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    status, answer = await _edit(state, route, body)
    assert status == 200, answer
    corpus = _corpus(state, key)
    assert corpus[-1] == "edited" and "one more" not in corpus


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("mid", [None, "own", "no-such-row"])
async def test_a_chat_with_no_archived_rows_edits_by_ts_as_before(
    tmp_path, monkeypatch, route, mid
):
    """With no archive the id is not read: the ``ts`` places the row, whatever the id says."""
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    _sessions_double(state)
    slot = state.get_or_create_slot("s1")
    for i in range(3):
        slot.append("user", f"question {i}", ts=f"2026-05-21T16:00:0{i}Z")
        slot.append("assistant", f"answer {i}", ts=f"2026-05-21T16:00:0{i}.5Z")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    row = _row(slot, "question 1")
    body = {"ts": row["ts"]}
    if mid is not None:
        body["at_message_id"] = row["meta"]["mid"] if mid == "own" else mid
    status, answer = await _edit(state, route, body)
    assert status == 200, answer
    assert _corpus(state, _history_key_for("s1")) == ["question 0", "answer 0", "edited"]


@pytest.mark.asyncio
@ROUTES
@pytest.mark.parametrize("mid", ["", "  ", 7, ["m1"], "m" * 257])
async def test_an_id_of_the_wrong_shape_is_a_400(tmp_path, monkeypatch, route, mid):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "question", ts="2026-05-21T16:00:00Z")
    status, answer = await _edit(state, route, {"ts": "2026-05-21T16:00:00Z", "at_message_id": mid})
    assert status == 400, answer
    assert answer["code"] == "invalid_field_type"
    assert [m["content"] for m in slot.messages] == ["question"]

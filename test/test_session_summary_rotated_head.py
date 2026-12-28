"""A summary pass reads the whole transcript, its size-rotated head included.

``session-summary.md`` says the pass reads the full on-disk transcript, and
``render_bounded_input`` keeps the first user turns on purpose. No model is
called: ``run_bg_oneliner`` is patched and keeps the prompt.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, move_transcript_past

from kiro_crew.config.loader import KiroCrewConfig, SessionSummaryConfig
from kiro_crew.dashboard import chat_handlers, chat_summary
from kiro_crew.dashboard.chat import api_chat_slot_summary
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.session_summary import count_user_turns_in_records

_TURNS = 20

_REPLY = json.dumps(
    {
        "intents": [
            {
                "title": "set up the build",
                "ranges": [[1, _TURNS]],
                "status": "active",
                "verified": None,
                "initial_intent": "get the project building",
                "progress": ["the build runs"],
                "next_steps": [],
            }
        ],
        "constraints": [],
    }
)


class _State:
    def __init__(self, log: ConversationLog) -> None:
        self.conversation_log = log
        self.sessions = object()

    def push_session_summary(self, key: str) -> None:
        """No dashboard to notify."""

    def flush_slot_now(self, slot) -> None:
        """Nothing to land: the rows were written to the log directly."""


@pytest.fixture
def rotated(tmp_path, monkeypatch):
    """A chat of ``_TURNS`` user turns whose transcript rotated."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1200)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 6)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    slot._last_stop_reason = "end_turn"
    key = slot_history_key(slot)
    for i in range(_TURNS):
        log.append(key, "user", f"request number {i:02d}, with enough words to fill the file")
        log.append(key, "assistant", f"reply number {i:02d}, also long enough to count")
    assert list((tmp_path / "archive").glob("*.jsonl")), "the fixture must rotate"
    live_users = sum(1 for r in log.read_messages_chained(key) if r.get("role") == "user")
    assert live_users < _TURNS, "the live file must have lost the head"
    return _State(log), slot, key


async def _summarize(state: _State, slot, monkeypatch) -> str:
    prompts: list[str] = []

    async def fake(_sessions, prompt, **_kwargs):
        prompts.append(prompt)
        return _REPLY

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=1)
    assert await chat_summary.generate_session_summary(state, slot, cfg=cfg, force=True)
    assert len(prompts) == 1
    return prompts[0]


_TWO_REQUESTS = (
    "the first request, with enough words to fill the file",
    "the second request, with enough words to fill the file",
)


def _turns_then_a_tool_run(log: ConversationLog, key: str, users=_TWO_REQUESTS) -> None:
    """User rows, then enough tool rows that the live file keeps none of them."""
    for text in users:
        log.append(key, "user", text)
    for i in range(30):
        log.append(key, "tool", f"{'x' * 100} {i}")
    live = log.read_messages_chained(key)
    assert count_user_turns_in_records(live) == 0, "the live rows must lack the turns"


@pytest.mark.asyncio
async def test_the_stored_summary_counts_every_user_turn_of_a_rotated_chat(rotated, monkeypatch):
    state, slot, key = rotated
    await _summarize(state, slot, monkeypatch)
    stored = state.conversation_log.get_cached_intent_summary(key)
    assert stored is not None
    assert stored["user_turns"] == _TURNS


@pytest.mark.asyncio
async def test_the_prompt_numbers_the_rotated_chats_first_request_turn_1(rotated, monkeypatch):
    state, slot, _key = rotated
    prompt = await _summarize(state, slot, monkeypatch)
    assert sum(f"request number {i:02d}," in prompt for i in range(_TURNS)) == _TURNS
    assert re.search(r"^USER \(turn 1\)[^\n]*\nrequest number 00,", prompt, re.M)


@pytest.mark.asyncio
async def test_a_turn_end_pass_reads_the_archive_only_for_a_new_user_turn(rotated, monkeypatch):
    state, slot, key = rotated
    log = state.conversation_log
    await _summarize(state, slot, monkeypatch)
    sig = log.session_mtime(key)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 10_000_000)
    full_reads: list[str] = []
    read_full = log.derive_messages_chained_full_with_keys
    monkeypatch.setattr(
        log,
        "derive_messages_chained_full_with_keys",
        lambda k: full_reads.append(k) or read_full(k),
    )
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=1)

    log.append(key, "user", "[cron notification] the nightly job finished")
    log.append(key, "assistant", "noted")
    assert not await chat_summary.generate_session_summary(state, slot, cfg=cfg)
    assert full_reads == []

    log.append(key, "user", "one more request from the person")
    log.append(key, "assistant", "done")
    move_transcript_past(log, key, sig)  # don't rely on the OS tick
    assert await chat_summary.generate_session_summary(state, slot, cfg=cfg)
    assert full_reads == [key]
    assert log.get_cached_intent_summary(key)["user_turns"] == _TURNS + 1


@pytest.mark.asyncio
async def test_a_summary_cut_from_the_archive_reads_stale_once_its_segments_change(
    rotated, monkeypatch, tmp_path
):
    state, slot, key = rotated
    log = state.conversation_log
    await _summarize(state, slot, monkeypatch)
    assert log.read_intent_summary(key)[1] is False
    for segment in (tmp_path / "archive").glob("*.jsonl"):
        segment.unlink()
    payload, stale = log.read_intent_summary(key)
    assert payload is not None and stale is True
    assert log.get_cached_intent_summary(key) is None


@pytest.mark.asyncio
async def test_a_sweep_of_rows_a_rewrite_dropped_leaves_the_summary_current(tmp_path, monkeypatch):
    """A rewrite archives the rows it drops as well, and no summary reads them."""
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    key = slot_history_key(slot)
    for i in range(3):
        log.append(key, "user", f"request number {i}")
        log.append(key, "assistant", f"reply number {i}")
    log.rewrite_session(key, list(log.read_messages(key))[:-2])
    segments = list((tmp_path / "archive").glob("*.jsonl"))
    assert segments, "the rewrite must archive the rows it drops"
    await _summarize(_State(log), slot, monkeypatch)
    for segment in segments:
        segment.unlink()
    assert log.read_intent_summary(key)[1] is False
    assert log.get_cached_intent_summary(key) is not None


@pytest.mark.asyncio
async def test_a_summary_is_not_stored_over_an_archive_change_during_the_model_call(
    rotated, monkeypatch, tmp_path
):
    state, slot, key = rotated

    async def fake(_sessions, _prompt, **_kwargs):
        for segment in (tmp_path / "archive").glob("*.jsonl"):
            segment.unlink()
        return _REPLY

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=1)
    assert not await chat_summary.generate_session_summary(state, slot, cfg=cfg, force=True)
    assert state.conversation_log.read_intent_summary(key) == (None, False)


async def _panel_generate_state(
    tmp_path, monkeypatch, write, window=None, unsaved=(), name="s1", ahead=0
) -> str:
    """The GET's ``generate_state`` for slot *name*'s saved window holding the live rows
    only (a restored slot's), or the rows *window* reads, then the *unsaved* rows, with
    the save's boundary *ahead* rows past the saved ones."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1200)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 6)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=2)
    monkeypatch.setattr(chat_handlers.KiroCrewConfig, "load", staticmethod(lambda: cfg))
    state = _make_state(tmp_path)
    log = state.conversation_log
    slot = _ChatSlot(name)
    key = slot_history_key(slot)
    await asyncio.to_thread(write, log, key)
    rows = await asyncio.to_thread(window or ConversationLog.read_messages_chained, log, key)
    slot.messages, slot._disk_older_count = rows + list(unsaved), 0
    slot._disk_window_len = len(rows) + ahead
    state._slots[slot.key] = slot
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/chat/slots/{slot}/summary", api_chat_slot_summary)
    async with TestClient(TestServer(app)) as client:
        body = await (await client.get(f"/api/chat/slots/{name}/summary")).json()
    return body["generate_state"]


@pytest.mark.asyncio
async def test_the_panel_offers_generate_when_the_archive_holds_the_turns(tmp_path, monkeypatch):
    """A restored window holds the live rows only, which can lack every user turn."""
    assert await _panel_generate_state(tmp_path, monkeypatch, _turns_then_a_tool_run) == "ready"


@pytest.mark.asyncio
async def test_the_panel_says_too_few_when_the_archive_holds_automation(tmp_path, monkeypatch):
    """Archived rows that are not the person's are no turn to summarize."""
    users = ("the one request", "[cron notification] the nightly job finished")

    def write(log, key):
        _turns_then_a_tool_run(log, key, users)

    assert await _panel_generate_state(tmp_path, monkeypatch, write) == "too_few_turns"


@pytest.mark.asyncio
async def test_the_panel_counts_the_rows_an_open_window_kept_through_the_rotation_once(
    tmp_path, monkeypatch
):
    """An open slot keeps the rows a rotation in this process archived in its window."""

    def write(log, key):
        _turns_then_a_tool_run(log, key, ("the one request",))

    window = ConversationLog.read_messages_chained_full
    assert await _panel_generate_state(tmp_path, monkeypatch, write, window) == "too_few_turns"


@pytest.mark.asyncio
async def test_the_panel_counts_the_window_rows_the_save_has_not_written(tmp_path, monkeypatch):
    """The generator flushes the window before it reads, so a request not yet on disk
    counts with the archived one."""

    def write(log, key):
        _turns_then_a_tool_run(log, key, ("the one request",))

    unsaved = [{"role": "user", "content": "one more request", "meta": {"mid": "m-new"}}]
    assert await _panel_generate_state(tmp_path, monkeypatch, write, unsaved=unsaved) == "ready"


@pytest.mark.asyncio
async def test_the_panel_counts_an_unsaved_row_below_a_boundary_left_ahead(tmp_path, monkeypatch):
    """A mid-stream flush drops a chunk run without moving the save's boundary, so a
    request the window gained after it sits below that boundary and is still not on disk."""

    def write(log, key):
        _turns_then_a_tool_run(log, key, ("the one request",))

    unsaved = [{"role": "user", "content": "one more request", "meta": {"mid": "m-new"}}]
    state = await _panel_generate_state(tmp_path, monkeypatch, write, unsaved=unsaved, ahead=3)
    assert state == "ready"


def _a_tool_run_with_ids(log: ConversationLog, key: str) -> None:
    """Tool rows that each carry an id and rotate the file: no user turn yet."""
    for i in range(30):
        log.append(key, "tool", f"{'x' * 100} {i}", mid=f"t{i}")
    assert log.read_rotated_messages_chained(key), "the fixture must rotate"


def _saved_rows_then_the_save_and_another_writer(log: ConversationLog, key: str) -> list:
    """The window's saved rows; then the save writes its one request, and another writer's
    row follows it on disk, while the save's boundary has not moved yet."""
    rows = log.read_messages_chained(key)
    log.append(key, "user", "the one request", mid="m-new")
    log.append(key, "assistant", "another writer's row", mid="f1")
    return rows


@pytest.mark.asyncio
async def test_the_panel_counts_a_request_the_save_wrote_once_when_a_row_follows_it(
    tmp_path, monkeypatch
):
    """A request in the window and on disk counts once, wherever the boundary is and
    whatever row follows it on disk."""
    unsaved = [{"role": "user", "content": "the one request", "meta": {"mid": "m-new"}}]
    window = _saved_rows_then_the_save_and_another_writer
    state = await _panel_generate_state(
        tmp_path, monkeypatch, _a_tool_run_with_ids, window, unsaved
    )
    assert state == "too_few_turns"


def _saved_rows_then_another_writers_request(log: ConversationLog, key: str) -> list:
    """The window's saved rows, none with a row id; then another writer's request
    reaches the disk with the text of the person's own request, which the save owes."""
    rows = log.read_messages_chained(key)
    log.append(key, "user", "yes")
    return rows


_OWED_YES = {"role": "user", "content": "yes", "meta": {"mid": "m-new"}}


@pytest.mark.asyncio
async def test_the_panel_counts_an_unsaved_request_another_writers_row_repeats(
    tmp_path, monkeypatch
):
    """The join can take an unsaved request for another writer's row with the same text,
    and the save still writes it, so both count."""

    def write(log, key):
        _turns_then_a_tool_run(log, key, ())

    unsaved = [dict(_OWED_YES)]
    window = _saved_rows_then_another_writers_request
    assert await _panel_generate_state(tmp_path, monkeypatch, write, window, unsaved) == "ready"


def _a_save_writes_the_request(log: ConversationLog, key: str, slot) -> None:
    """A save writes the person's request and moves its boundary past it."""
    log.append(key, "user", "yes", mid="m-new")
    slot._disk_window_len = len(slot.messages)


def _the_request_arrives_and_a_save_writes_it(log: ConversationLog, key: str, slot) -> None:
    slot.messages.append(dict(_OWED_YES))
    _a_save_writes_the_request(log, key, slot)


def _a_save_writes_the_request_and_a_rewind_copies_the_window(
    log: ConversationLog, key: str, slot
) -> None:
    _a_save_writes_the_request(log, key, slot)
    slot.messages = [dict(m) for m in slot.messages]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "owed, during_the_read",
    [
        ([_OWED_YES], _a_save_writes_the_request),
        ([], _the_request_arrives_and_a_save_writes_it),
        ([_OWED_YES], _a_save_writes_the_request_and_a_rewind_copies_the_window),
    ],
    ids=["held-before-the-read", "gained-during-the-read", "copied-by-a-rewind"],
)
async def test_the_panel_counts_a_request_a_save_writes_after_its_read(
    tmp_path, monkeypatch, owed, during_the_read
):
    """A save that writes the request after the panel's read, and moves its boundary
    before the panel takes the window, still leaves the request counted: one the window
    held before the read, one it gained during the read, and one a rewind or Regenerate
    then replaced with a copy."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1200)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 6)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    key = slot_history_key(slot)
    await asyncio.to_thread(_turns_then_a_tool_run, log, key, ())
    rows = await asyncio.to_thread(_saved_rows_then_another_writers_request, log, key)
    slot.messages, slot._disk_older_count = rows + [dict(m) for m in owed], 0
    slot._disk_window_len = len(rows)
    read = log.derive_messages_chained_full_with_keys

    def read_then_save(history_key):
        out = read(history_key)
        during_the_read(log, key, slot)
        return out

    monkeypatch.setattr(log, "derive_messages_chained_full_with_keys", read_then_save)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=2)
    assert await chat_handlers._generate_state(cfg, slot, log) == "ready"


def _saved_rows_then_a_saved_request(log: ConversationLog, key: str) -> list:
    """The window's rows of a chat with no row ids, the last one a request the save wrote
    and moved its boundary past, with another writer's row after it on disk."""
    rows = log.read_messages_chained(key)
    log.append(key, "user", "the one request")
    log.append(key, "assistant", "another writer's row")
    return rows + [{"role": "user", "content": "the one request"}]


@pytest.mark.asyncio
async def test_the_panel_counts_a_saved_request_once_in_a_chat_with_no_row_ids(
    tmp_path, monkeypatch
):
    """A request below the save's boundary is on disk, so the join's match counts once."""

    def write(log, key):
        _turns_then_a_tool_run(log, key, ())

    window = _saved_rows_then_a_saved_request
    state = await _panel_generate_state(tmp_path, monkeypatch, write, window)
    assert state == "too_few_turns"


def _a_chain_whose_later_member_rotated(log: ConversationLog, key: str) -> None:
    """The one request in an earlier chain member, then this key's tool run, which rotates
    it: the corpus holds this key's archive between the two members' live rows."""
    earlier = "dashboard:chat-earlier"
    log.append(earlier, "user", "the one request, with enough words", tab_id="tab-1")
    for i in range(30):
        log.append(key, "tool", f"{'x' * 100} {i}", tab_id="tab-1")
    log.invalidate_tab_id_cache()
    assert log.chained_keys(key) == [earlier, key]
    assert log.chain_mid_rotation(key)
    assert count_user_turns_in_records(log.read_messages_chained_full(key)) == 1


@pytest.mark.asyncio
async def test_the_panel_counts_a_chained_window_once_when_its_later_member_rotated(
    tmp_path, monkeypatch
):
    """A restored chained window holds the members' live rows side by side, and the corpus
    holds the later member's archive between them: each row still counts once. A chain
    joins dashboard chats only, so the slot is one."""
    write = _a_chain_whose_later_member_rotated
    state = await _panel_generate_state(tmp_path, monkeypatch, write, name="chat-s1")
    assert state == "too_few_turns"


def _a_steer_superseded_across_the_rotation(log: ConversationLog, key: str) -> None:
    """One request, sent as a steer the queue superseded: the steer is archived and its
    successor is a live row."""
    text = "fix the build, with enough words to fill the file"
    steer = {"steer": True, "steerState": "superseded", "supersededBy": "m2"}
    log.append(key, "user", text, mid="m1", extra_meta=steer)
    for i in range(30):
        log.append(key, "tool", f"{'x' * 100} {i}")
    log.append(key, "user", text, mid="m2")
    assert count_user_turns_in_records(log.read_rotated_messages_chained(key)) == 1
    assert count_user_turns_in_records(log.read_messages_chained(key)) == 1
    assert count_user_turns_in_records(log.read_messages_chained_full(key)) == 1


@pytest.mark.asyncio
async def test_the_panel_counts_a_steer_superseded_across_the_rotation_once(tmp_path, monkeypatch):
    """The generator reads the archive and the live rows as one list, which hides the steer."""
    write = _a_steer_superseded_across_the_rotation
    assert await _panel_generate_state(tmp_path, monkeypatch, write) == "too_few_turns"


@pytest.mark.asyncio
async def test_the_panel_says_private_when_the_transcript_withholds_derivation(
    tmp_path, monkeypatch
):
    """The archive is counted through the seam the generator reads, which refuses a
    restricted line the slot's own mode has not caught up with."""

    assert await _panel_generate_state(tmp_path, monkeypatch, _turns_then_an_incognito_line) == (
        "private"
    )


def _turns_then_an_incognito_line(log: ConversationLog, key: str) -> None:
    """The archived turns, then a line another writer made incognito."""
    _turns_then_a_tool_run(log, key)
    log.update_metadata(key, {"memory_mode": "incognito"})


@pytest.mark.asyncio
async def test_a_wake_after_summarizing_only_archived_turns_calls_no_model(tmp_path, monkeypatch):
    """The mark such a pass leaves is 0, the value a chat with no summary has."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1200)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 6)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    slot._last_stop_reason = "end_turn"
    key = slot_history_key(slot)
    _turns_then_a_tool_run(log, key)
    prompts: list[str] = []

    async def fake(_sessions, prompt, **_kwargs):
        prompts.append(prompt)
        return _REPLY

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True, min_user_turns=2)
    state = _State(log)
    assert await chat_summary.generate_session_summary(state, slot, cfg=cfg)
    sig = log.session_mtime(key)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 10_000_000)
    full_reads: list[str] = []
    read_full = log.derive_messages_chained_full_with_keys
    monkeypatch.setattr(
        log,
        "derive_messages_chained_full_with_keys",
        lambda k: full_reads.append(k) or read_full(k),
    )

    log.append(key, "user", "[cron notification] the nightly job finished")
    log.append(key, "assistant", "noted")
    assert not await chat_summary.generate_session_summary(state, slot, cfg=cfg)
    assert (len(prompts), full_reads) == (1, [])

    log.append(key, "user", "one more request from the person")
    log.append(key, "assistant", "done")
    move_transcript_past(log, key, sig)  # don't rely on the OS tick
    assert await chat_summary.generate_session_summary(state, slot, cfg=cfg)
    assert (len(prompts), full_reads) == (2, [key])

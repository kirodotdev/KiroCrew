"""Which request a Continue reads its limits from.

The prompt that opened the turn decides, in the window and in the saved rows older
than it. A steer is part of the turn above it.
"""

from __future__ import annotations

import itertools
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history as history_module
from kiro_crew import history_files
from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import limit_continue, outside_text, prompt_above
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.crew_api_app_turn import APP_ROW_REPLAY_CODE
from kiro_crew.dashboard.crew_api_responses import _GRANT_ROW_MARKS
from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
from kiro_crew.history_archive_text import rotated_segment_paths

_CARD = {CARD_ORIGIN_META_KEY: True}
_OUTSIDE = {OUTSIDE_TEXT_META_KEY: True}
_STEER = {"steer": True, "steerState": "consumed"}
_RETRACTED = {"steer": True, "steerState": "retracted"}
_LOOP = {"role": "nudge", "content": "go on", "meta": {OUTSIDE_TEXT_META_KEY: False}}
_COMPLETION = "[Subagent completion event]\nAgent `a1` (demo) completed\n\nresult"


_TOOL = {"role": "tool", "content": "read", "meta": {"done": True}}


def _user(meta: dict | None = None, content: str = "do it") -> dict:
    return {"role": "user", "content": content, "meta": dict(meta or {})}


def _holds_request(rows: list[dict]) -> bool:
    return any(row["role"] == "user" and not row["meta"].get("steer") for row in rows)


@pytest.fixture(autouse=True)
def _no_dispatch(_floor_monkeypatch):
    _floor_monkeypatch.setattr(ch, "_start_next_queued_turn", AsyncMock(return_value=True))
    _floor_monkeypatch.setattr(ch, "sel", lambda: MagicMock())


def _chat(
    tmp_path, rows: list[dict], *, long_turn: bool, name: str = "chat", tools_last: bool = False
):
    """A saved chat of *rows*. With *long_turn* a restore keeps only the turn's end;
    its tool rows go before the first steer, or with *tools_last* after every row."""
    state = _make_state(tmp_path)
    state.owner_id = ""
    slot = state.get_or_create_slot(name)
    if long_turn:
        steers = [i for i, row in enumerate(rows) if row["meta"].get("steer")]
        split = len(rows) if tools_last or not steers else steers[0]
        tools = [
            {"role": "tool", "content": f"read {i}", "meta": {"done": True}} for i in range(600)
        ]
        rows = [*rows[:split], *tools, *rows[split:]]
    for row in rows:
        slot.append(row["role"], row["content"], "msg", meta=dict(row["meta"]))
    slot.append("assistant", "working on it", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    del state._slots[name]
    slot = _rehydrate_slot_from_history(state, name)
    assert _holds_request(slot.messages) is not long_turn
    return state, slot


async def _continued(state, slot) -> tuple[bool, bool]:
    """The (card, outside) marks of the entry the owner's own Continue queues."""
    await ch.continue_slot_turn(
        state, slot, directive_user_origin=True, directive_owner_origin=True
    )
    (entry,) = list(slot._queue)
    card = entry["meta"].get(CARD_ORIGIN_META_KEY) is True
    outside = entry["meta"][OUTSIDE_TEXT_META_KEY]
    # A marked continuation never carries the authority of the person who pressed.
    assert bool(entry.get("_directive_user_origin")) is not card
    assert bool(entry.get("_directive_owner_origin")) is not (card or outside)
    return card, outside


@pytest.mark.asyncio
@pytest.mark.parametrize("long_turn", [False, True], ids=["in_window", "older"])
@pytest.mark.parametrize(
    ("rows", "marks"),
    [
        ([_user(_CARD), _user(_STEER)], (True, False)),
        ([_user(_OUTSIDE), _user(_STEER)], (False, True)),
        ([_user(_CARD | _OUTSIDE), _user(_STEER), _user(_STEER)], (True, True)),
        ([_user(_CARD), _user(_RETRACTED)], (True, False)),
        ([_user(_OUTSIDE), _user(_RETRACTED)], (False, True)),
        ([_user(), _user(_STEER)], (False, False)),
        ([_user(), _user(_STEER | _OUTSIDE), _user(_STEER)], (False, True)),
        ([_user(), _user(_STEER | _CARD), _user(_STEER)], (True, False)),
        ([_user(_CARD), _user(), _user(_STEER)], (False, False)),
        ([_user(_CARD), _user(content=_COMPLETION), _user(_STEER)], (True, False)),
        ([_user(_OUTSIDE), _user(content=_COMPLETION), _user(_STEER)], (False, True)),
    ],
    ids=[
        "card",
        "outside",
        "both_several_steers",
        "card_retracted_steer",
        "outside_retracted_steer",
        "owner",
        "steer_ended_the_mode",
        "steer_with_card_mark",
        "owner_after_card",
        "card_then_completion",
        "outside_then_completion",
    ],
)
async def test_the_prompt_that_opened_the_turn_decides(tmp_path, rows, marks, long_turn):
    state, slot = _chat(tmp_path, rows, long_turn=long_turn)
    assert await _continued(state, slot) == marks


def _unreadable(state, slot, monkeypatch) -> None:
    monkeypatch.setattr(
        state.conversation_log,
        "read_messages_chained_page",
        MagicMock(side_effect=OSError("unreadable")),
    )


def _past_the_row_budget(state, slot, monkeypatch) -> None:
    monkeypatch.setattr(prompt_above, "PROMPT_ABOVE_SCAN_ROWS", 10)


def _rotate(state, slot, monkeypatch, keep: int = 500) -> list[Path]:
    """Rotate *slot*'s transcript to its newest *keep* rows; the archive's segments."""
    log, key = state.conversation_log, slot_history_key(slot)
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", log._path(key).stat().st_size - 1)
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", keep)
    before = len(log.read_messages(key))
    with log._lock:
        log._maybe_rotate(log._path(key), key)
    assert len(log.read_messages(key)) == keep < before, "fixture must rotate"
    slot._disk_older_count = max(0, len(log.read_messages_chained(key)) - len(slot.messages))
    return rotated_segment_paths(log._dir, log._path(key).stem)


def _damage(how: str, segment: Path) -> None:
    text = segment.read_text(encoding="utf-8")
    if how == "gone":
        segment.unlink()
    elif how == "empty":
        segment.write_text("", encoding="utf-8")
    elif how == "cut":
        segment.write_text("".join(text.splitlines(keepends=True)[:-1]), encoding="utf-8")
    elif how == "damaged":
        segment.write_text(text[:-20], encoding="utf-8")


def _archive_unread(how: str):
    def apply(state, slot, monkeypatch) -> None:
        (segment,) = _rotate(state, slot, monkeypatch)
        _damage(how, segment)

    return apply


def _transcript_gone(state, slot, monkeypatch) -> None:
    state.conversation_log._path(slot_history_key(slot)).unlink()


def _transcript_and_archive_apart(state, slot, monkeypatch) -> None:
    _rotate(state, slot, monkeypatch)
    _transcript_gone(state, slot, monkeypatch)


def _changing(state, slot, monkeypatch) -> None:
    reads = state.conversation_log._read_projection
    monkeypatch.setattr(reads, "_file_stamp", MagicMock(side_effect=itertools.count()))


_OUT_OF_REACH = pytest.mark.parametrize(
    "out_of_reach",
    [
        _unreadable,
        _past_the_row_budget,
        _changing,
        _transcript_gone,
        _transcript_and_archive_apart,
        *(_archive_unread(how) for how in ("gone", "empty", "cut", "damaged")),
    ],
    ids=[
        "unreadable",
        "row_budget",
        "changing",
        "transcript_gone",
        "only_the_archive_left",
        "gone",
        "empty",
        "cut",
        "damaged",
    ],
)


@pytest.mark.asyncio
@_OUT_OF_REACH
@pytest.mark.parametrize("crew_opened", [False, True], ids=["a_prompts_turn", "a_loops_turn"])
async def test_a_request_out_of_reach_takes_both_limits(
    tmp_path, monkeypatch, out_of_reach, crew_opened
):
    """Unless the window says the crew's own row opened the turn, and in its chat's mode."""
    steer = _user(_STEER)
    rows = [_user(), steer, _LOOP, steer] if crew_opened else [_user(), steer]
    state, slot = _chat(tmp_path, rows, long_turn=True)
    out_of_reach(state, slot, monkeypatch)
    assert await _continued(state, slot) == (not crew_opened, not crew_opened)


@pytest.mark.asyncio
@pytest.mark.parametrize("long_turn", [False, True], ids=["in_window", "older"])
async def test_an_archive_alone_adds_no_limit(tmp_path, monkeypatch, long_turn):
    """The owner's request is still among the live rows, so it answers for its steer."""
    rows = [_user(content=f"earlier {i}") for i in range(20)]
    state, slot = _chat(tmp_path, [*rows, _user(), _user(_STEER)], long_turn=long_turn)
    total = len(state.conversation_log.read_messages_chained(slot_history_key(slot)))
    _rotate(state, slot, monkeypatch, total - 10)
    assert await _continued(state, slot) == (False, False)


@pytest.mark.asyncio
async def test_a_loops_turn_keeps_a_limit_the_older_rows_hold(tmp_path):
    rows = [_user(_CARD), _user(_STEER), _LOOP]
    state, slot = _chat(tmp_path, rows, long_turn=True)
    assert await _continued(state, slot) == (True, False)


def test_the_newest_row_of_the_crews_own_says_how_its_turn_ran():
    outside = {"role": "inject", "content": "carry on", "meta": dict(_OUTSIDE)}
    assert outside_text.crew_opened([_LOOP]) is True
    assert outside_text.crew_opened([_LOOP, outside]) is False
    assert outside_text.crew_opened([outside, _LOOP, _user(_STEER)]) is True


@pytest.mark.asyncio
async def test_a_chat_no_prompt_opened_stays_as_it_was(tmp_path):
    """A loop's own chat the owner steered: no request to take a limit from."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat")
    for row in (_LOOP, _user(_STEER)):
        slot.append(row["role"], row["content"], "msg", meta=dict(row["meta"]))
    assert _save_slot_to_history(state, slot, force=True)
    assert await _continued(state, slot) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("long_turn", [False, True], ids=["in_window", "older"])
async def test_both_marks_come_from_one_request(tmp_path, long_turn):
    rows = [_user(_OUTSIDE), _user(_CARD), _user(_STEER)]
    state, slot = _chat(tmp_path, rows, long_turn=long_turn)
    assert await _continued(state, slot) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", [0, 1, 2], ids=["in_window", "request_older", "both_older"])
async def test_the_crews_own_row_answers_wherever_the_window_starts(tmp_path, hidden):
    """A loop's row says its turn took the chat's mode, whoever asked before it."""
    rows = [_user(_OUTSIDE), _LOOP, *[_user(_STEER)] * 2]
    state, slot = _chat(tmp_path, rows, long_turn=False)
    del slot.messages[:hidden]
    slot._disk_older_count = slot._disk_older_durable_count = hidden
    assert await _continued(state, slot) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "marks"),
    [
        ([_user()], (False, False)),
        ([_user(_CARD)], (True, False)),
        ([_user(_OUTSIDE)], (False, True)),
        ([_user(_CARD), _user()], (False, False)),
        ([_user(_OUTSIDE), _LOOP], (False, False)),
        ([_user(), _user(_STEER | _OUTSIDE)], (False, True)),
    ],
    ids=["owner", "card", "outside", "owner_after_card", "loop_after_outside", "steer_with_mark"],
)
async def test_an_archived_request_answers_like_any_other(tmp_path, monkeypatch, rows, marks):
    state, slot = _chat(tmp_path, rows, long_turn=True, tools_last=True)
    assert _rotate(state, slot, monkeypatch, 200)
    assert await _continued(state, slot) == marks


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("broken", "marks"), [(0, (False, False)), (1, (True, True))], ids=["older", "on_the_way"]
)
async def test_only_a_segment_on_the_way_counts(tmp_path, monkeypatch, broken, marks):
    rows = [_user(_CARD), _user()]
    state, slot = _chat(tmp_path, rows, long_turn=True, tools_last=True)
    _rotate(state, slot, monkeypatch, 602)
    segments = _rotate(state, slot, monkeypatch, 200)
    assert len(segments) == 2
    _damage("damaged", segments[broken])
    assert await _continued(state, slot) == marks


@pytest.mark.asyncio
@pytest.mark.parametrize("one_second", [False, True], ids=["days_apart", "one_second"])
@pytest.mark.parametrize("later", ["read", "rotation"])
@pytest.mark.parametrize("gone", [0, 1, 2], ids=["first_gone", "middle_gone", "last_gone"])
@pytest.mark.parametrize("holds", [0, 1, 2], ids=["in_first", "in_middle", "in_last"])
async def test_a_gone_segment_keeps_its_place(
    tmp_path, monkeypatch, holds, gone, later, one_second
):
    """Three segments, the card's request in one, an owner's in each before it. A later
    full read or rotation of the archive does not change what is known of the gone one."""
    days = itertools.chain([1] * 3 if one_second else [1, 2, 3], itertools.count(4))
    clock = MagicMock(now=lambda: datetime(2026, 1, next(days)))
    monkeypatch.setattr(history_files, "datetime", clock)
    first = [_user()] * holds + [_user(_CARD)] + [_TOOL] * (2 - holds)
    rows = [row for head in first for row in (head, *[_TOOL] * 49)]
    state, slot = _chat(tmp_path, rows, long_turn=True, tools_last=True)
    for keep in (701, 651, 601):
        segments = _rotate(state, slot, monkeypatch, keep)
    assert len(segments) == 3
    segments[gone].unlink()
    log, key = state.conversation_log, slot_history_key(slot)
    log._invalidate_cache(key)
    log.read_messages_chained_full(key)
    if later == "rotation":
        assert len(_rotate(state, slot, monkeypatch, 550)) == 3
    assert await _continued(state, slot) == ((True, False) if gone < holds else (True, True))


def _two_transcripts(tmp_path, monkeypatch, rows, *, earlier, kept=0, max_bytes=0, damage=""):
    """A restored tab of two transcripts: *earlier*'s row, then *rows*, of which a size
    rotation archived all but the newest *kept*, or all that do not fit *max_bytes*."""
    state = _make_state(tmp_path)
    state.owner_id = ""
    log = state.conversation_log
    slot = state.get_or_create_slot("chat-2-200")
    slot._tab_id = "tab"
    older = state.get_or_create_slot("chat-1-100")
    older._tab_id = "tab"
    older.append("user", "an earlier request", "msg", meta=dict(earlier))
    assert _save_slot_to_history(state, older, force=True)
    for row in rows:
        slot.append(row["role"], row["content"], "msg", meta=dict(row["meta"]))
    slot.append("assistant", "working on it", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    key = slot_history_key(slot)
    assert log.chained_keys(key) == ["dashboard:chat-1-100", key]
    if max_bytes:
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", max_bytes)
        with log._lock:
            log._maybe_rotate(log._path(key), key)
        (segment,) = rotated_segment_paths(log._dir, log._path(key).stem)
    else:
        (segment,) = _rotate(state, slot, monkeypatch, kept)
    _damage(damage, segment)
    del state._slots["chat-2-200"]
    return state, _rehydrate_slot_from_history(state, "chat-2-200")


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False], ids=["tab_listed", "tab_not_listed"])
@pytest.mark.parametrize("kept", [10, 100, 1200], ids=["gap_near", "gap_in_window", "gap_older"])
@pytest.mark.parametrize(
    ("archived", "newest", "damage", "marks"),
    [
        (_user(_CARD), None, "", (True, False)),
        (_user(_CARD), _user(), "", (False, False)),
        (_user(_CARD), None, "cut", (True, True)),
        (_user(_STEER), None, "", (False, True)),
        (_user(_STEER), None, "gone", (True, True)),
    ],
    ids=["archived", "live", "cut", "earlier_transcript", "gone"],
)
async def test_two_transcripts_of_one_tab_are_read_in_order(
    tmp_path, monkeypatch, kept, archived, newest, damage, marks, listed
):
    """The later one rotated: its archived rows come between the two."""
    tools = [_TOOL] * kept
    if newest is not None:
        tools.insert(1, newest)
    state, slot = _two_transcripts(
        tmp_path,
        monkeypatch,
        [archived, _TOOL, *tools],
        earlier=_OUTSIDE,
        kept=len(tools) + 1,
        damage=damage,
    )
    if not listed:
        state.conversation_log.invalidate_tab_id_cache()
    assert await _continued(state, slot) == marks


@pytest.mark.asyncio
@pytest.mark.parametrize(("meta", "marks"), [(_CARD, (True, False)), (_OUTSIDE, (False, True))])
async def test_rows_that_leave_memory_meanwhile_still_answer(tmp_path, meta, marks):
    state, slot = _chat(tmp_path, [_user(meta), *[_TOOL] * 20], long_turn=False)
    assert _save_slot_to_history(state, slot, force=True)

    async def release() -> None:
        assert slot.release_saved_head(5)
        assert not _holds_request(slot.messages)

    await ch.continue_slot_turn(
        state,
        slot,
        directive_user_origin=True,
        directive_owner_origin=True,
        prepare_dispatch=release,
    )
    (entry,) = list(slot._queue)
    card = entry["meta"].get(CARD_ORIGIN_META_KEY) is True
    assert (card, entry["meta"][OUTSIDE_TEXT_META_KEY]) == marks


@pytest.mark.asyncio
async def test_a_large_row_leaves_few_rows_live(tmp_path, monkeypatch):
    """A rotation by size keeps only the short replies after a large tool row."""
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 200)
    large = {**_TOOL, "content": "x" * 50_000}
    state, slot = _two_transcripts(
        tmp_path, monkeypatch, [_user(_CARD), large, _TOOL], earlier={}, max_bytes=20_000
    )
    assert len(slot.messages) == 3
    state.conversation_log.invalidate_tab_id_cache()
    assert await _continued(state, slot) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("meta", "marks"), [(_CARD, (True, False)), (_STEER, (True, True))], ids=["archived", "earlier"]
)
async def test_a_rewritten_transcript_may_have_lost_rows(tmp_path, monkeypatch, meta, marks):
    """Its header counts more rotations than it has segments, so nothing above them is read."""
    state, slot = _two_transcripts(tmp_path, monkeypatch, [_user(meta), _TOOL], earlier={}, kept=1)
    path = state.conversation_log._path(slot_history_key(slot))
    head, _, body = path.read_text(encoding="utf-8").partition("\n")
    header = json.loads(head)
    header["rotation_generation"] += 1
    path.write_text(json.dumps(header) + "\n" + body, encoding="utf-8")
    assert await _continued(state, slot) == marks


_APP = dict.fromkeys(_GRANT_ROW_MARKS, True)
_GONE_GRANT = "resp-g-chat"


async def _continue_is_refused(state, slot) -> bool:
    try:
        await _continued(state, slot)
    except ch.SlotContinueRefusal as refusal:
        assert refusal.code == APP_ROW_REPLAY_CODE
        assert slot.queue_depth == 0
        return True
    return False


async def _limit_continue_is_refused(state, slot) -> bool:
    app = _make_app(state)
    app.router.add_post(
        "/api/chat/slots/{slot}/limit-continue", limit_continue.api_chat_slot_limit_continue
    )
    async with TestClient(TestServer(app)) as client:
        response = await client.post(f"/api/chat/slots/{slot.key}/limit-continue")
        body = await response.json()
    assert response.status == 200 or body["code"] == APP_ROW_REPLAY_CODE
    return response.status == 409


_PATHS = pytest.mark.parametrize(
    "refused", [_continue_is_refused, _limit_continue_is_refused], ids=["continue", "limit"]
)


@pytest.mark.asyncio
@_PATHS
@pytest.mark.parametrize("place", ["in_window", "older", "archived"])
@pytest.mark.parametrize(
    ("name", "rows", "expected"),
    [
        ("chat", [_user(_APP), _user(_STEER)], True),
        (_GONE_GRANT, [_user(_CARD), _user(_STEER)], True),
        ("chat", [_user(_APP), _user(), _user(_STEER)], False),
        (_GONE_GRANT, [_user(_APP), _user(), _user(_STEER)], False),
        ("chat", [_user(), _user(_STEER), _user(_STEER)], False),
    ],
    ids=["app", "app_on_a_gone_grant", "owner_after_app", "owner_on_a_gone_grant", "owner"],
)
async def test_an_apps_request_is_judged_whole(
    tmp_path, monkeypatch, refused, name, rows, expected, place
):
    state, slot = _chat(tmp_path, rows, long_turn=place != "in_window", name=name)
    if place == "archived":
        _rotate(state, slot, monkeypatch)
    assert await refused(state, slot) is expected


@pytest.mark.asyncio
@_PATHS
@pytest.mark.parametrize(
    ("earlier", "archived", "expected"), [(_APP, {}, False), ({}, _APP, True)], ids=["owner", "app"]
)
async def test_an_earlier_transcripts_request_does_not_answer(
    tmp_path, monkeypatch, refused, earlier, archived, expected
):
    """The archived request opened the turn, whoever asked in the transcript before it."""
    rows = [_user(archived), _TOOL, _user(_STEER)]
    state, slot = _two_transcripts(tmp_path, monkeypatch, rows, earlier=earlier, kept=2)
    assert await refused(state, slot) is expected


@pytest.mark.asyncio
@_PATHS
@_OUT_OF_REACH
@pytest.mark.parametrize("name", ["chat", _GONE_GRANT])
async def test_only_a_gone_grants_session_refuses_a_request_out_of_reach(
    tmp_path, monkeypatch, refused, out_of_reach, name
):
    state, slot = _chat(tmp_path, [_user(), _user(_STEER)], long_turn=True, name=name)
    out_of_reach(state, slot, monkeypatch)
    assert await refused(state, slot) is (name == _GONE_GRANT)


@pytest.mark.asyncio
async def test_an_armed_continue_is_judged_again_when_it_fires(tmp_path):
    """The wait was armed on the owner's request; the continue it fires still checks."""
    state, slot = _chat(tmp_path, [_user(), _user(_STEER)], long_turn=False)
    row = {"kind": "usage_limit", "reset_at": "2999-01-01T00:00:00+00:00"}
    slot.append("error", "limit", "msg", meta=row)
    armed = limit_continue.arm(state, slot, limit_continue.limit_reset_of(slot.messages))
    try:
        next(r for r in slot.messages if r["role"] == "user")["meta"].update(_APP)
        await limit_continue._continue(state, armed)
        assert not armed.queued
        assert slot.queue_depth == 0
    finally:
        await limit_continue.cancel_all()

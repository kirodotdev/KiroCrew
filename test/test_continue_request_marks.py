"""Continue and limit-continue judge an app's request whole.

The request runs from the prompt that opened the turn to its last steer, in the window
or in the saved rows older than it.
"""

from __future__ import annotations

import itertools
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history as history_module
from kiro_crew.dashboard import archived_prefix, card_send
from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import limit_continue, prompt_above
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.crew_api_app_turn import APP_ROW_REPLAY_CODE
from kiro_crew.dashboard.crew_api_responses import _GRANT_ROW_MARKS
from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
from kiro_crew.history_archive_text import rotated_segment_paths

_APP = dict.fromkeys(_GRANT_ROW_MARKS, True)
_GONE_GRANT = "resp-g-chat"
_CARD = {CARD_ORIGIN_META_KEY: True}
_STEER = {"steer": True, "steerState": "consumed"}
_LATER = "2999-01-01T00:00:00+00:00"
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


def _unreadable(state, slot, monkeypatch) -> None:
    monkeypatch.setattr(
        state.conversation_log,
        "read_messages_chained_page",
        MagicMock(side_effect=OSError("unreadable")),
    )


def _past_the_row_budget(state, slot, monkeypatch) -> None:
    for module in (prompt_above, card_send):
        monkeypatch.setattr(module, "PROMPT_ABOVE_SCAN_ROWS", 10)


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


def _two_transcripts(tmp_path, monkeypatch, rows, *, earlier, kept=0):
    """A restored tab of two transcripts: *earlier*'s row, then *rows*, of which a size
    rotation archived all but the newest *kept*."""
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
    _rotate(state, slot, monkeypatch, kept)
    del state._slots["chat-2-200"]
    return state, _rehydrate_slot_from_history(state, "chat-2-200")


async def _continue_is_refused(state, slot) -> bool:
    try:
        await ch.continue_slot_turn(
            state, slot, directive_user_origin=True, directive_owner_origin=True
        )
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
async def test_only_a_gone_session_refuses_a_request_out_of_reach(
    tmp_path, monkeypatch, refused, out_of_reach, name
):
    state, slot = _chat(tmp_path, [_user(), _user(_STEER)], long_turn=True, name=name)
    out_of_reach(state, slot, monkeypatch)
    assert await refused(state, slot) is (name == _GONE_GRANT)


@pytest.mark.asyncio
async def test_an_armed_continue_is_judged_again_when_it_fires(tmp_path):
    """The wait was armed on the owner's request; the continue it fires still checks."""
    state, slot = _chat(tmp_path, [_user(), _user(_STEER)], long_turn=False)
    row = {"kind": "usage_limit", "reset_at": _LATER}
    slot.append("error", "limit", "msg", meta=row)
    armed = limit_continue.arm(state, slot, limit_continue.limit_reset_of(slot.messages))
    try:
        next(r for r in slot.messages if r["role"] == "user")["meta"].update(_APP)
        await limit_continue._continue(state, armed)
        assert not armed.queued
        assert slot.queue_depth == 0
    finally:
        await limit_continue.cancel_all()


@pytest.mark.asyncio
@_PATHS
async def test_the_ordered_read_replaces_the_live_one(tmp_path, monkeypatch, refused):
    """The opener's archive is gone: an earlier transcript's app request does not answer."""
    tools = [dict(_TOOL) for _ in range(600)]
    rows = [_user(), *tools, _user(_STEER)]
    state, slot = _two_transcripts(tmp_path, monkeypatch, rows, earlier=_APP, kept=602)
    log = state.conversation_log
    (segment,) = rotated_segment_paths(log._dir, log._path(slot_history_key(slot)).stem)
    _damage("gone", segment)
    assert await refused(state, slot) is False


@pytest.mark.asyncio
@_PATHS
@pytest.mark.parametrize("how", ["gone", "empty", "cut", "damaged"])
async def test_an_apps_row_that_was_read_decides(tmp_path, monkeypatch, refused, how):
    """The turn's opener cannot be read; an app's row that could be read still counts."""
    steer = _user({**_APP, **_STEER})
    state, slot = _chat(tmp_path, [_user(), steer], long_turn=True, tools_last=True)
    (segment,) = _rotate(state, slot, monkeypatch, keep=602)
    _damage(how, segment)
    assert await refused(state, slot) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "step"),
    [(archived_prefix, "continued_request_marks"), (limit_continue, "_sent_reset_at")],
    ids=["marks", "body"],
)
async def test_a_chat_closed_during_the_check_is_not_armed(tmp_path, monkeypatch, module, step):
    state, slot = _chat(tmp_path, [_user()], long_turn=False)
    slot.append("error", "limit", "msg", meta={"kind": "usage_limit", "reset_at": _LATER})
    awaited = getattr(module, step)

    async def closes(*args):
        del state._slots[slot.key]
        return await awaited(*args)

    monkeypatch.setattr(module, step, closes)
    arm = MagicMock()
    monkeypatch.setattr(limit_continue, "arm", arm)
    app = _make_app(state)
    app.router.add_post("/limit/{slot}", limit_continue.api_chat_slot_limit_continue)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(f"/limit/{slot.key}")
    assert response.status == 404
    arm.assert_not_called()


def _hook(meta: dict | None = None, kind: str = "webhook") -> dict:
    return {
        "role": "inject",
        "content": "report the build",
        "meta": {"injectKind": kind, **(meta or {})},
    }


_CUT = {"role": "error", "content": "cut", "meta": {"kind": "gateway_restart_interruption"}}
_IN_MODE = {OUTSIDE_TEXT_META_KEY: False}
_NOT_IN_MODE = {OUTSIDE_TEXT_META_KEY: True}


@pytest.mark.asyncio
@pytest.mark.parametrize("older_unread", [False, True])
@pytest.mark.parametrize(
    "press",
    [
        {"directive_owner_origin": True},
        {"directive_owner_origin": False, "directive_teammate_origin": ("ssm:mate",)},
    ],
    ids=["owner", "teammate"],
)
@pytest.mark.parametrize(
    ("rows", "card", "outside"),
    [
        ([_hook(_IN_MODE), _CUT], False, False),
        ([_hook(_NOT_IN_MODE), _CUT], False, True),
        ([_hook(), _CUT], True, False),
        # The message before it had its own turn, with its own limits.
        ([_hook({**_CARD, **_NOT_IN_MODE}), _CUT, _hook(_IN_MODE), _CUT], False, False),
        ([_hook(_IN_MODE), _CUT, _hook(), _CUT], True, False),
        # A Resume of it that was cut too goes on with the same turn.
        ([_hook(_IN_MODE), _CUT, _hook(_IN_MODE, "recovery"), _CUT], False, False),
    ],
    ids=["mode", "no-mode", "does-not-say", "after-a-card", "after-one-in-mode", "resumed"],
)
async def test_a_message_nobody_typed_goes_on_with_its_own_turns_rights(
    tmp_path, monkeypatch, rows, card, outside, older_unread, press
):
    """The owner or a teammate presses Resume in a chat where nobody has spoken. The text is a webhook
    sender's: the press must not make its turn theirs, and what the turn before it
    was allowed says nothing for it."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("hook")
    for row in rows:
        slot.append(row["role"], row["content"], "msg", meta=dict(row["meta"]))
    if older_unread:
        slot._disk_older_count = 3
        _unreadable(state, slot, monkeypatch)

    await ch.continue_slot_turn(state, slot, directive_user_origin=True, **press)

    (entry,) = list(slot._queue)
    assert entry["meta"].get(CARD_ORIGIN_META_KEY, False) is card
    assert entry["meta"][OUTSIDE_TEXT_META_KEY] is outside
    assert not entry.get("_directive_user_origin")
    assert not entry.get("_directive_owner_origin")
    assert not entry.get("_directive_teammate_origin")


@pytest.mark.asyncio
async def test_a_heartbeats_prompt_is_the_owners_own_and_goes_on_as_theirs(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("beat")
    slot.append("inject", "report", "msg", meta={"injectKind": "heartbeat"})
    slot.append("error", "cut", "msg", meta=dict(_CUT["meta"]))

    await ch.continue_slot_turn(
        state, slot, directive_user_origin=True, directive_owner_origin=True
    )

    (entry,) = list(slot._queue)
    assert entry["_directive_owner_origin"] is True
    assert CARD_ORIGIN_META_KEY not in entry["meta"]


@pytest.mark.parametrize(
    ("senders", "page"),
    [(("open",), False), ((), True), (("open", "steer"), False), (("steer",), True)],
    ids=["a sender's", "a page's or from before a restart", "a sender's alone", "both"],
)
def test_a_card_mark_is_a_senders_only_when_every_card_row_is_noted(tmp_path, senders, page):
    """An untrusted chat app sender's row holds the card mark too; one row nobody noted as a
    sender's makes the request a page's, whose turn may start no workflow run."""
    slot = _make_state(tmp_path).get_or_create_slot("chat")
    rows = [_user({**_CARD, "mid": "open"})]
    if senders != ("open",):
        rows.append(_user({**_CARD, **_STEER, "mid": "steer"}))
    for row in rows:
        if row["meta"]["mid"] in senders:
            card_send.note_sender_row(slot, row)

    marks = archived_prefix.request_marks(reversed(rows), "owner", slot)

    assert (marks.is_card(), marks.is_page()) == (True, page)


def test_a_chat_remembers_a_bounded_number_of_senders_rows(tmp_path):
    slot = _make_state(tmp_path).get_or_create_slot("chat")
    rows = [_user({**_CARD, "mid": f"m{i}"}) for i in range(card_send._MAX_SENDER_ROWS + 1)]
    for row in [*rows, _user(_CARD)]:
        card_send.note_sender_row(slot, row)
    assert len(slot._sender_rows) == card_send._MAX_SENDER_ROWS
    assert not card_send.is_sender_row(slot, rows[0])
    assert card_send.is_sender_row(slot, rows[-1]) and not card_send.is_sender_row(slot, _user())

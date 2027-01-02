"""An answered decision card in its chat: what its row keeps, what is sent, and what is read later."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import _answer, _open, _user_rows, env  # noqa: F401

from kiro_crew.dashboard import chat_history_search, chat_runner, decision_card_face
from kiro_crew.dashboard.chat_delivery import queue_view
from kiro_crew.dashboard.chat_utils import _prepare_messages, slot_history_key
from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_FACE_META_KEY,
    DECISION_CARD_ID_META_KEY,
)
from kiro_crew.dashboard.decision_card_face import INLINE_PAGE_MAX, PAGE_HELD_KEY, answered_face
from kiro_crew.dashboard.state_parts.transcript_rows import chat_message_note
from kiro_crew.history import ConversationLog

CARD = "c" * 32
PAGE = "/api/chat/slots/{slot}/answered-card/{card_id}/page"
#: Long in bytes and low on the card: a tall page is refused.
LONG = '<svg role="img" aria-label="' + "Measured on Monday. " * 1200 + '"></svg>'
#: Over the bound in bytes only: three bytes a character.
WIDE = "\u4e00" * (INLINE_PAGE_MAX // 2)


def _face(page="", **over):
    return {
        "title": "Which page?",
        "owner_name": "ada",
        "answers": [{"id": "a", "label": "Use A"}, {"id": "b", "label": "Take the blue one"}],
        "chosen": "b",
        **({"body_html": page} if page else {}),
        **over,
    }


def _row(mid, page="", *, ts="2026-11-01T10:00:00+00:00", card_id=CARD, **face):
    return {
        "role": "user",
        "content": "[Decision card: Which page?] Go with B",
        "cls": "msg msg-u",
        "ts": ts,
        "meta": {
            "mid": mid,
            DECISION_CARD_ID_META_KEY: card_id,
            DECISION_CARD_FACE_META_KEY: _face(page, **face),
        },
    }


@pytest.mark.asyncio
async def test_every_part_of_a_stored_card_is_kept_unless_it_is_named_as_not_shown(
    env,  # noqa: F811
):
    state, slot, *_ = env
    rec = await _open(state, slot, subtitle="Two are ready.", body_html="<p>Seen at noon.</p>")
    # A new field of the store lands in the chat for good: name it here, or in NOT_SHOWN.
    assert set(answered_face(rec, "b")) == {
        "title",
        "subtitle",
        "owner_name",
        "answers",
        "big",
        "body_html",
        "chosen",
    }
    big = {"name": "Load", "now": "180 ms", "to": "410 ms"}
    later = {**rec, "big": big}
    later["answers"] = [{**a, "send": "old words", "effect": "Slower."} for a in rec["answers"]]
    face = answered_face(later, "b")
    assert face["big"] == big
    assert [a["effect"] for a in face["answers"]] == ["Slower.", "Slower."]
    assert "old words" not in json.dumps(face)


@pytest.mark.parametrize("page", [LONG, WIDE], ids=["long", "wide"])
def test_a_long_page_is_kept_on_the_row_and_named_in_what_is_sent(page):
    row = _row("m1", page)
    (read,) = _prepare_messages([row], False, live_child="")
    note = chat_message_note("s", row)
    frame = decision_card_face.frame_card_meta(row["meta"])
    for meta in (read["meta"], note["meta"], frame):
        face = meta[DECISION_CARD_FACE_META_KEY]
        assert "body_html" not in face and face[PAGE_HELD_KEY] is True
        assert face["title"] == "Which page?"
    assert row["meta"][DECISION_CARD_FACE_META_KEY]["body_html"] == page


def test_a_short_page_is_sent_with_the_chat():
    page = "x" * INLINE_PAGE_MAX
    (read,) = _prepare_messages([_row("m1", page)], False, live_child="")
    assert read["meta"][DECISION_CARD_FACE_META_KEY]["body_html"] == page
    assert PAGE_HELD_KEY not in read["meta"][DECISION_CARD_FACE_META_KEY]


@pytest.mark.asyncio
async def test_a_steered_answer_and_a_drained_one_are_drawn_as_cards_from_their_frames(
    env,  # noqa: F811
):
    state, slot, _, _, _, app = env
    sent: list[tuple[str, dict]] = []
    steered = await _open(state, slot, body_html=LONG)
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock(supports_steer=True, awaiting_permission=False)
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    with patch.object(state, "broadcast_ws", lambda kind, data, *a, **k: sent.append((kind, data))):
        async with TestClient(TestServer(app)) as http:
            body = _answer(slot, steered, steer=True)
            assert (await http.post("/api/chat?ws=1", json=body)).status == 200
            queued = await _open(state, slot, title="Which name?")
            assert (await http.post("/api/chat?ws=1", json=_answer(slot, queued))).status == 200
        slot.task = slot._acp_client = state.subagents = None
        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
        ):
            assert await chat_runner._start_next_queued_turn(state, slot) is True
    frames = {kind: data["meta"] for kind, data in sent if kind in ("steer_push", "queue_pop")}
    push, pop = frames["steer_push"], frames["queue_pop"]
    assert push[DECISION_CARD_ID_META_KEY] == steered["card_id"]
    assert push[DECISION_CARD_FACE_META_KEY]["chosen"] == "b"
    assert push[DECISION_CARD_FACE_META_KEY][PAGE_HELD_KEY] is True
    assert pop[DECISION_CARD_FACE_META_KEY]["title"] == "Which name?"
    # The rows keep what the frames left out.
    assert _user_rows(slot)[0]["meta"][DECISION_CARD_FACE_META_KEY]["body_html"] == LONG


#: How an answer goes into its chat, and the frame an open tab first draws it from.
_WAYS = {
    "idle": "chat_message",
    "steered": "steer_push",
    "requeued": "queue_push",
    "queued": "queue_push",
    "held": "queue_push",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True], ids=["picked", "typed"])
@pytest.mark.parametrize("way", list(_WAYS))
async def test_the_first_frame_of_an_answer_has_its_card(env, way, typed):  # noqa: F811
    """Whether its Bot is idle, at work or waiting for sub-agents, it never starts as text."""
    state, slot, _, _, _, app = env
    sent: list[tuple[str, dict]] = []
    rec = await _open(state, slot, body_html=LONG)
    if way in ("steered", "requeued", "queued"):
        slot.task = MagicMock(done=MagicMock(return_value=False))
        client = MagicMock(supports_steer=True, awaiting_permission=False)
        client.has_active_turn = lambda: True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client
    elif way == "held":
        state.subagents = MagicMock()
        state.subagents.running_agents_for.return_value = [{"id": "child-1"}]
    slot._on_message = lambda key, msg: sent.append(("chat_message", chat_message_note(key, msg)))
    how = {"steer": True} if way in ("steered", "requeued") else {}
    answer = ("_typed", {"message": "Only to Ann."}) if typed else ("b", {})
    with patch.object(state, "broadcast_ws", lambda kind, data, *a, **k: sent.append((kind, data))):
        async with TestClient(TestServer(app)) as http:
            body = _answer(slot, rec, answer[0], **how, **answer[1])
            assert (await http.post("/api/chat?ws=1", json=body)).status == 200
        if way == "requeued":
            chat_runner._requeue_unconsumed_steers(state, slot)
    if way == "requeued":
        # Its row is drawn already: the shared id is what keeps a tab from drawing it twice.
        (row,) = _user_rows(slot)
        assert slot._queue[0]["meta"]["sendId"] == row["meta"]["sendId"]
    metas = [data["meta"] for kind, data in sent if kind == _WAYS[way]]
    # What a tab that reads the chat meanwhile is told: a reload, a second tab, a reconnect.
    metas += [view["meta"] for view in queue_view(slot._queue)]
    assert len(metas) == (1 if way in ("idle", "steered") else 2)
    for meta in metas:
        assert meta[DECISION_CARD_ID_META_KEY] == rec["card_id"]
        face = meta[DECISION_CARD_FACE_META_KEY]
        assert (face["chosen"], face.get("reply")) == (answer[0], answer[1].get("message"))
        # An idle answer's own echo carries its page whole; every other one names it.
        assert way == "idle" or (face[PAGE_HELD_KEY] is True and "body_html" not in face)


@pytest.fixture
def chat(tmp_path):
    """A chat of 3,000 rows on disk with one answered card far back, none of it in memory."""
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:chat-1", "user", "hello")
    path = log._path("dashboard:chat-1")
    rows = []
    for i in range(3000):
        ts = f"2026-11-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00"
        plain = {"role": "user", "content": f"line {i}", "ts": ts, "meta": {"mid": f"m{i}"}}
        rows.append(_row("m400", LONG, ts=ts) if i == 400 else plain)
    with path.open("a", encoding="utf-8") as out:
        out.writelines(json.dumps(r) + "\n" for r in rows)
    slot = SimpleNamespace(
        key="chat-1",
        _app="",
        linked_session_key="",
        workspace=None,
        _history_key="",
        _queue=[],
        loaded_messages=lambda: [],
    )
    assert slot_history_key(slot) == "dashboard:chat-1"
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={"chat-1": slot}, _chat_pins=[])
    app.router.add_get(PAGE, decision_card_face.api_chat_slot_answered_card_page)
    return app, slot, rows


async def _page(app, card_id=CARD, **query):
    async with TestClient(TestServer(app)) as client:
        path = PAGE.format(slot="chat-1", card_id=card_id)
        resp = await client.get(path, params=query)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_page_left_out_is_read_from_its_row_and_not_by_reading_the_chat(chat, monkeypatch):
    app, _, rows = chat
    seen: list[int] = []
    real = decision_card_face._read_page

    def counted(log, key, **kwargs):
        read = log.read_messages_chained_page

        def page(*args, **kw):
            found = read(*args, **kw)
            seen.append(len(found.messages))
            return found

        return real(SimpleNamespace(**_reader(log), read_messages_chained_page=page), key, **kwargs)

    monkeypatch.setattr(decision_card_face, "_read_page", counted)
    assert await _page(app, mid="m400", ts=rows[400]["ts"]) == (200, {"html": LONG})
    assert sum(seen) < 120


def _reader(log):
    names = ("rotation_generation", "chained_keys", "archive_segments")
    return {n: getattr(log, n) for n in names if hasattr(log, n)}


@pytest.mark.asyncio
async def test_a_page_is_the_named_cards_own(chat):
    app, slot, rows = chat
    at = rows[400]["ts"]
    assert (await _page(app, "d" * 32, mid="m400", ts=at))[0] == 404
    assert (await _page(app, mid="m401", ts=at))[0] == 404
    # Without the row's time it is still found, among the chat's recent rows.
    assert (await _page(app, mid="m400"))[0] == 200
    # A row drawn as it left the queue has no id yet: the rows in memory hold it.
    assert (await _page(app))[0] == 404
    slot.loaded_messages = lambda: [_row("m9", "<p>first</p>"), _row("m10", "<p>second</p>")]
    assert await _page(app) == (200, {"html": "<p>second</p>"})
    assert await _page(app, mid="m9") == (200, {"html": "<p>first</p>"})
    # Nor has an answer that still waits in the queue.
    slot._queue = [{"id": "q1", **_row("", "<p>waiting</p>", card_id="e" * 32)}]
    assert await _page(app, "e" * 32) == (200, {"html": "<p>waiting</p>"})


@pytest.mark.asyncio
async def test_an_app_that_may_not_read_the_chat_may_not_read_its_page(chat):
    app, slot, rows = chat
    slot.loaded_messages = lambda: [_row("m9", "<p>first</p>")]

    @web.middleware
    async def _as_app(request, handler):
        request["app"] = "someone-elses-app"
        return await handler(request)

    app.middlewares.append(_as_app)
    status, body = await _page(app, mid="m9")
    assert status in (403, 404) and "html" not in body


def test_a_search_in_the_chat_finds_the_cards_title_and_the_answer_picked():
    def finds(text, row):
        query = chat_history_search.message_query(text)
        read = chat_history_search._read_row(row)
        return chat_history_search._row_matches(read, query), read

    row = _row("m1")
    for words in ("Which page", "Take the blue", "Go with B"):
        found, read = finds(words, row)
        assert found, words
        assert "Take the blue one" in read.shown
    # An answer that was not picked is not what the person said.
    assert not finds("Use A", row)[0]
    # A row written before cards were kept is searched by its text alone.
    old = {**row, "meta": {"mid": "m1", DECISION_CARD_ID_META_KEY: CARD}}
    assert finds("Which page", old)[0] and not finds("blue", old)[0]

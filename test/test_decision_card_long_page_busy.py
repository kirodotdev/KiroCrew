"""A card with a long page is answered while its Bot is busy, and keeps the page.

The saved queue rides one bounded line of the chat's file, so the page stays in the card's
own record and comes back from there when a restarted gateway runs the answer.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _filed_cards,
    _open,
    _store,
    _user_rows,
    env,
)

from kiro_crew.dashboard import chat_delivery, chat_runner, decision_cards, decision_cards_busy
from kiro_crew.dashboard.chat_turn import turn_marker
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY as FACE
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.decision_card_face import PAGE_HELD_KEY
from kiro_crew.dashboard.decision_cards_kept import KEPT_KEY
from kiro_crew.dashboard.slot_queue_repository import (
    MAX_DURABLE_QUEUE_BYTES,
    sanitize_restored_queue,
)

#: Long in bytes and low on the card: a tall page is refused.
LONG = '<svg role="img" aria-label="' + "Measured on Monday. " * 5000 + '"></svg>'
_START_PERSIST = chat_delivery.start_queue_persist


@pytest.fixture(autouse=True)
def _real_writes(env, _floor_monkeypatch):  # noqa: F811
    _floor_monkeypatch.setattr(chat_delivery, "start_queue_persist", _START_PERSIST)


def _busy(slot):
    slot.task = MagicMock()
    slot.task.done.return_value = False
    client = slot._acp_client = MagicMock()
    client.supports_steer, client.awaiting_permission = True, False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)


async def _press(app, slot, rec, **extra):
    async with TestClient(TestServer(app)) as http:
        return (await http.post("/api/chat?ws=1", json=_answer(slot, rec, **extra))).status


def _saved(state, slot):
    """What is on disk for a restart: the card's record has each waiting answer."""
    line = state.conversation_log.get_metadata(slot_history_key(slot)).get("queued_prompts")
    cards = _filed_cards(decision_cards.store_for(state)._path).values()
    return (line or []) + [rec[KEPT_KEY]["entry"] for rec in cards if KEPT_KEY in rec]


async def _run_next(state, slot, entry_id=None):
    slot.task = slot._acp_client = state.subagents = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        started = await chat_runner._start_next_queued_turn(state, slot, required_queue_id=entry_id)
    assert started is True
    return _user_rows(slot)[-1]["meta"][FACE]


@pytest.mark.asyncio
@pytest.mark.parametrize("steer", [True, False])
async def test_a_busy_answer_to_a_card_with_a_long_page_is_taken_and_keeps_it(
    env, steer  # noqa: F811
):
    state, slot, _, _, _, app = env
    assert len(LONG) > MAX_DURABLE_QUEUE_BYTES
    rec = dict(await _open(state, slot, body_html=LONG))
    _busy(slot)
    assert await _press(app, slot, rec, **({"steer": True} if steer else {})) == 200
    (entry,) = _saved(state, slot)
    assert "Measured" not in json.dumps(entry) and entry["meta"][FACE][PAGE_HELD_KEY] is True
    if steer:
        assert _user_rows(slot)[-1]["meta"][FACE]["body_html"] == LONG
    else:
        face = await _run_next(state, slot)
        assert face["body_html"] == LONG and PAGE_HELD_KEY not in face


@pytest.mark.asyncio
async def test_two_long_pages_wait_together_and_a_restart_gives_each_its_own(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    _busy(slot)
    pages = [LONG, LONG.replace("Monday", "Friday")]
    for n, page in enumerate(pages):
        rec = dict(await _open(state, slot, title=f"Page {n}?", body_html=page))
        assert await _press(app, slot, rec) == 200
    restored = sanitize_restored_queue(_saved(state, slot))
    assert len(restored) == 2
    # The new gateway has not read its card store when the first answer runs.
    state._decision_card_store = _store(tmp_path)
    slot._queue[:] = restored
    # A restored card runs when the owner presses Run now on it.
    for page, entry in zip(pages, restored):
        assert (await _run_next(state, slot, entry["id"]))["body_html"] == page


@pytest.mark.asyncio
async def test_a_restored_answer_whose_record_is_gone_or_opened_again_says_nothing_of_a_page(
    env,  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot, body_html=LONG))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    (restored,) = sanitize_restored_queue(_saved(state, slot))
    store = decision_cards.store_for(state)
    store._cards[rec["card_id"]]["open_id"] = "another-open"
    slot._queue[:] = [restored]
    assert await decision_cards_busy.put_pages_back(state, slot) is True
    face = slot._queue[0]["meta"][FACE]
    assert face["title"] and "body_html" not in face and PAGE_HELD_KEY not in face
    assert await decision_cards_busy.put_pages_back(state, slot) is False


@pytest.mark.asyncio
async def test_the_row_that_opens_a_turn_is_saved_with_its_long_page_and_not_on_the_first_line(
    env,  # noqa: F811
):
    state, slot, *_ = env
    slot.append("user", "Go with B", meta={FACE: {"title": "Q?", "body_html": LONG}})
    await turn_marker._begin_local_turn_marker(state, slot, 1, slot.messages[-1])
    path = state.conversation_log._path(slot_history_key(slot))
    first, *rows = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[-1])["meta"][FACE]["body_html"] == LONG
    assert "Measured" not in first and "turn_in_flight_prompt" not in json.loads(first)

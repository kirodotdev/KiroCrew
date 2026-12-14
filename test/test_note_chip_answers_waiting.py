# SPDX-License-Identifier: Apache-2.0
"""A note chip's pick answers a Bot's ask on its "Waiting on you" list too.

A Bot reply that ends in ``[OPTIONS: ...]`` with a ``<!-- option-action:note=... -->``
tag offers a note chip. Pressing it posts the label through
``POST /api/chat/slots/{slot}/note`` with ``optionAction: "note"``: a note row, no
model turn. The chat's chip bar and the sidebar's question badge read that row as the
person's answer (``website/src/app-sdk/protocol/options.ts``,
``slot_row_memo.summarize_rows``'s ``note_answered``), so the Bot's own Dashboard list
(``member_waiting.waiting_items``) and the warm brief's copied choices
(``member_waiting.pending_options``) must too. The note writes nothing to the crew
log, so the feed must also be told to read the list again.

Counts: items on the list, choices copied, and feed refreshes asked for.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import crewmate_feed, member_waiting
from kiro_crew.dashboard.chat_handlers import api_chat_slot_note
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.members import DM_SLOT_MODE

KEY = "member-atlas"
OFFER = "[OPTIONS: Merge it | Not yet]"
ASK = (
    "The release PR is green. Merge it now?\n"
    f"{OFFER}\n"
    "<!-- option-action:note=Wait for the review -->"
)


@asynccontextmanager
async def _client(state: DashboardState):
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/note", api_chat_slot_note)
    async with TestClient(TestServer(app)) as c:
        yield c


def _bot_thread(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(KEY, agent="Atlas", mode=DM_SLOT_MODE)
    slot._titled = True
    slot.append("assistant", ASK)
    return state, slot


def _told(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(crewmate_feed, "question_retired", lambda key: calls.append(key))
    return calls


async def _post(state: DashboardState, body: dict) -> int:
    async with _client(state) as client:
        resp = await client.post(f"/api/chat/slots/{KEY}/note", json=body)
        return resp.status


@pytest.mark.asyncio
async def test_a_note_chip_pick_takes_the_ask_off_the_bots_waiting_list(
    tmp_path: Path, monkeypatch
):
    state, slot = _bot_thread(tmp_path, monkeypatch)
    told = _told(monkeypatch)
    # Before the pick the ask waits on the person.
    before = member_waiting.waiting_items(state, KEY, cards=False)
    assert [i["kind"] for i in before] == ["options"]
    assert await _post(state, {"content": "Wait for the review", "optionAction": "note"}) == 200
    left = member_waiting.waiting_items(state, KEY, cards=False)
    assert left == [], (
        "the person answered with the note chip, yet the Bot's Dashboard still lists "
        f"{len(left)} item(s) waiting on them: {[i['text'] for i in left]}"
    )
    # The note grows no crew log, so the feed must be asked to read the list again.
    assert told.count(KEY) == 1, f"feed told {told.count(KEY)} time(s) that the list changed"


@pytest.mark.asyncio
async def test_the_warm_brief_copies_no_choices_a_note_chip_answered(tmp_path: Path, monkeypatch):
    state, slot = _bot_thread(tmp_path, monkeypatch)
    _told(monkeypatch)
    assert await _post(state, {"content": "Wait for the review", "optionAction": "note"}) == 200
    copied = member_waiting.pending_options(list(slot.messages))
    assert copied == "", f"the warm brief would copy answered choices back: {copied!r}"


@pytest.mark.asyncio
async def test_a_plain_note_is_no_answer_and_keeps_the_ask(tmp_path: Path, monkeypatch):
    # Sibling: a note posted without optionAction is context, not a pick.
    state, slot = _bot_thread(tmp_path, monkeypatch)
    told = _told(monkeypatch)
    assert await _post(state, {"content": "CI is green"}) == 200
    kinds = [i["kind"] for i in member_waiting.waiting_items(state, KEY, cards=False)]
    assert kinds == ["options"]
    assert member_waiting.pending_options(list(slot.messages)) == OFFER
    assert told == []

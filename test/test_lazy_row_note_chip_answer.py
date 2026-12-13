"""A restored sidebar row answers like its loaded window after a posted note.

Past ``EAGER_WINDOW_RESTORES`` the startup restore builds an open tab as a
sidebar row from a bounded tail (``restore_drivers._display_tail``). The summary
reads a posted note by its ``meta.noteSession`` stamp (``is_posted_note_row``)
and a note chip's pick by ``meta.optionAction`` (``is_option_note_row``). Both
stamps reach disk, so the tail must keep them, or the row reads an answered ask
as still waiting on the person and previews the older reply until the tab opens.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard.chat_handlers import api_chat_slot_note
from kiro_crew.dashboard.chat_persistence_parts import restore_drivers as rd
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import _save_slot_to_history

# The last key is long enough that its session key, the note's ``noteSession``
# stamp, runs past the tail's scalar bound.
_KEYS = ["chat-1-alpha", "chat-2-beta", "chat-3-gamma", "chat-4-" + "d" * (rd._TAIL_SCALAR_BOUND)]
_FIELDS = (
    "last_message",
    "has_options",
    "options",
    "prompt_preview",
    "waiting_for_input",
    "interrupted",
    "last_ts",
)
NOTE = "Queue changed: 3 waiting, 1 in progress."


def _offer(label: str) -> str:
    return f"Waiting.\n[OPTIONS: Show the log]\n<!-- option-action:note={label} -->"


@asynccontextmanager
async def _client(state):
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/note", api_chat_slot_note)
    async with TestClient(TestServer(app)) as client:
        yield client


async def _post_notes(state, body: dict) -> None:
    async with _client(state) as client:
        for key in _KEYS:
            slot = state.get_or_create_slot(key)
            slot._titled = True
            slot.append("user", "Ship it when CI is green")
            slot.append("assistant", _offer("Wait for CI"))
            resp = await client.post(f"/api/chat/slots/{key}/note", json=body)
            assert resp.status == 200, await resp.text()


def _seed(tmp_path, body: dict) -> None:
    state = _make_state(tmp_path / "sessions")
    asyncio.run(_post_notes(state, body))
    # Saved off the loop, as the periodic flush saves: the rows reach disk in
    # the slot save's line shape, ``meta`` stamps included.
    for key in _KEYS:
        _save_slot_to_history(state, state._slots[key], force=True)
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": _KEYS, "ts": 0.0}), encoding="utf-8"
    )


def _restore(tmp_path, monkeypatch, driver: str):
    state = _make_state(tmp_path / "sessions")
    if driver == "open-tabs":
        # Every listed tab past the eager budget, so each one is built as a row.
        monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
        asyncio.run(cp.restore_open_slots_async(state))
    else:
        # No auto-nudge loop drives these tabs, so the recent restore builds rows.
        monkeypatch.setattr(cp, "live_loop_slot_keys", lambda: set())
        asyncio.run(cp.restore_recent_sessions_async(state, window_minutes=60))
    return state


@pytest.mark.parametrize("driver", ["open-tabs", "recent-sessions"])
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"content": "Wait for CI", "optionAction": "note"}, id="note-chip-pick"),
        pytest.param({"content": NOTE}, id="plain-note"),
    ],
)
def test_a_pending_row_reads_a_posted_note_as_its_window_does(tmp_path, monkeypatch, body, driver):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _seed(tmp_path, body)
    if driver == "recent-sessions":
        (tmp_path / "open_slots.json").unlink()

    state = _restore(tmp_path, monkeypatch, driver)
    assert all(state._slots[key].window_pending for key in _KEYS)
    lazy = {row["key"]: row for row in state.serialize_slots()}
    for key in _KEYS:
        state._slots[key].load_window()
    loaded = {row["key"]: row for row in state.serialize_slots()}

    mismatched = [
        (key, field, lazy[key][field], loaded[key][field])
        for key in _KEYS
        for field in _FIELDS
        if lazy[key][field] != loaded[key][field]
    ]
    assert not mismatched, "\n".join(map(repr, mismatched))
    assert loaded[_KEYS[0]]["last_message"] == body["content"]

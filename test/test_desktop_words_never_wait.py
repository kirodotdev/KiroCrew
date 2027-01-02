"""A request of the desktop panel starts now, or goes back to the panel.

It never waits in the chat: one that starts later, after the person pressed Stop or
went on to something else, is one nobody sees coming. Sends go through the real
``POST /api/chat``. A message of the chat page in the same state is held to its own way.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import steer_requeue_helpers
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.dashboard import desktop_run
from kiro_crew.dashboard.chat_utils_injected_rows import SIGNOUT_RETAINED_KEY
from kiro_crew.dashboard.queue_edit_hold import place_edit_hold
from kiro_crew.dashboard.state import SlotOrigin

_patch_sel = steer_requeue_helpers._patch_sel
pytestmark = pytest.mark.usefixtures("_patch_sel")
WORDS = "and close the window"


@pytest.fixture
def chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The desktop chat while its turn runs."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state)
    slot._origin = SlotOrigin.DESKTOP_AGENT
    return state, slot


def _idle(slot: Any) -> None:
    slot.task.cancel()
    slot.task = None


async def _send(state: Any, *, panel: bool = True) -> "tuple[int, Any]":
    meta = {"sendId": "desktop-1" if panel else "page-1"}
    body = {"slot": "test", "message": WORDS, "meta": meta}
    async with TestClient(TestServer(_make_app(state))) as http:
        answer = await http.post("/api/chat?ws=1", json=body)
        return answer.status, await answer.json()


def _keeps(state: Any, slot: Any, how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bring *slot* into the state *how*, in which it queues a message for later."""
    if how != "a turn runs":
        _idle(slot)
    if how == "an open editor":
        slot.queue_append("another", meta={})
        place_edit_hold(state, slot, slot._queue[0], "tab")
    elif how == "a Stop that goes on":
        slot._desktop_stopping = True
    elif how == "a crew's Pause all":
        monkeypatch.setattr("kiro_crew.crew_pause.holds_turn", lambda *_: True)
    elif how == "a reset still to come":
        slot._pending_discard_conversation_key = "dashboard:test"
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers.teardown_hold_active", lambda *_: True
        )
    elif how == "a missing sign-in":
        slot.queue_append("another", meta={})
        slot._queue[0][SIGNOUT_RETAINED_KEY] = True
        slot._last_turn_auth_required = True


STATES = {
    "a turn runs": "",
    "an open editor": "editor",
    "a Stop that goes on": "stopping",
    "a crew's Pause all": "paused",
    "a reset still to come": "",
    "a missing sign-in": "sign_in",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", STATES)
async def test_a_request_that_would_wait_is_refused_and_nothing_of_it_is_kept(
    chat: Any, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    state, slot = chat
    _keeps(state, slot, how, monkeypatch)
    before = [entry["content"] for entry in slot._queue]
    status, answer = await _send(state)
    assert (status, answer["code"], answer["why"]) == (
        409,
        desktop_run.ERR_NOT_TAKEN,
        STATES[how],
    )
    assert [entry["content"] for entry in slot._queue] == before
    assert WORDS not in [row.get("content") for row in slot.messages]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [how for how in STATES if how != "a missing sign-in"])
async def test_a_message_of_the_chat_page_waits_there_as_before(
    chat: Any, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    state, slot = chat
    _keeps(state, slot, how, monkeypatch)
    status, answer = await _send(state, panel=False)
    assert (status, answer.get("queued")) == (200, True)

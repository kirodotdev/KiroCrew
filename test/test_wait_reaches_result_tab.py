"""A sleeping ``wait`` reaches a tab whose name is not its session key folded.

The ``wait`` tool pings ``POST /api/session-keepalive`` while it sleeps, and the ping is
tracked on the tab showing the calling session: the transcript shows a countdown and an
End-wait button there, and a steer sent during the sleep ends it. A Task Runner result chat
is the tab ``task-review-<token>`` running on ``taskrunner:<task>:chat:<token>``, and a
workflow result tab minted for a closed chat is ``workflow-<run>`` running on that chat's
``dashboard:<chat>`` key, so the key folded (``dashboard_slot_key``) names a slot that does
not exist. The ping must still find the tab. A session no tab shows tracks nothing.

Driven through the real ping service and the real End-wait route against a real
``DashboardState``, its slots and the real surface registry; the provider is a stand-in
holding the one stamp the ping reads.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_chat_slot_end_wait import _make_app
from test_session_notices_reach_named_tab import _FOLDED_TABS, _IDS, _RESULT_TABS

from kiro_crew.dashboard.handlers.sessions import _service_wait_ping
from kiro_crew.session_surface import set_dashboard_surfaced

_CLOSED_CHAT = "dashboard:chat-closed-42"
_BODY = {"wait_id": "w1", "seconds": 600, "remaining": 600, "interval": 5}


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.broadcast_ws = lambda kind, data: None
    yield made
    set_dashboard_surfaced(())


def _provider() -> SimpleNamespace:
    """The session's provider as the ping reads it: only a steer moves the stamp."""
    return SimpleNamespace(last_steer_monotonic=0.0)


def _ping(state, session_key: str, provider=None, **changed) -> dict:
    """One keepalive ping of the sleeping tool, as the route hands it on; the reply."""
    reply: dict = {"ok": True}
    _service_wait_ping(state, session_key, "w1", {**_BODY, **changed}, reply, provider)
    return reply


def _countdown(slot) -> str | None:
    """The id of the sleep whose countdown *slot* publishes to the browser, ``None`` with none."""
    shown = slot.to_dict()["wait_state"]
    return shown["wait_id"] if shown else None


@pytest.mark.parametrize("name,key", _RESULT_TABS + _FOLDED_TABS, ids=_IDS)
def test_a_sleeping_wait_shows_its_countdown_in_the_tab(state, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    assert _ping(state, key) == {"ok": True}

    assert _countdown(slot) == "w1"


@pytest.mark.parametrize("name,key", _RESULT_TABS + _FOLDED_TABS, ids=_IDS)
def test_a_steer_sent_during_the_sleep_ends_it(state, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)
    provider = _provider()
    _ping(state, key, provider)

    provider.last_steer_monotonic = 500.0
    reply = _ping(state, key, provider, remaining=595)

    assert reply == {"ok": True, "end_wait": "w1"}
    assert _countdown(slot) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS + _FOLDED_TABS, ids=_IDS)
async def test_the_end_wait_button_ends_the_sleep(state, name, key):
    state.get_or_create_slot(name, linked_session_key=key)
    _ping(state, key)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{name}/end-wait", json={"wait_id": "w1"})
        assert resp.status == 200

    assert _ping(state, key, remaining=595) == {"ok": True, "end_wait": "w1"}


def test_the_countdown_goes_to_the_tab_running_the_turn(state):
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    result._active_turn_session_key = _CLOSED_CHAT

    _ping(state, _CLOSED_CHAT)

    assert _countdown(result) == "w1"
    assert _countdown(origin) is None


def test_the_countdown_goes_to_a_reopened_origin_chat_when_no_tab_runs_the_turn(state):
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    _ping(state, _CLOSED_CHAT)

    assert _countdown(origin) == "w1"
    assert _countdown(result) is None


def test_a_channel_chat_shown_only_in_a_result_tab_gets_the_countdown_there(state):
    key = "telegram:5501:77"
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)

    _ping(state, key)

    assert _countdown(result) == "w1"


@pytest.mark.parametrize(
    "caller",
    ["dashboard:chat-gone", "taskrunner:task-7c2e", "telegram:5501:78", "cron:weekly"],
    ids=["closed-chat", "task-run-with-no-chat", "channel-chat-with-no-tab", "cron-with-no-tab"],
)
def test_a_session_no_tab_shows_tracks_nothing(state, caller):
    other = state.get_or_create_slot("chat-1")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    provider = _provider()

    first = _ping(state, caller, provider)
    provider.last_steer_monotonic = 500.0
    second = _ping(state, caller, provider, remaining=595)

    # The ping still answers ok: the tool keeps sleeping to its deadline, as before.
    assert first == second == {"ok": True}
    assert _countdown(other) is None
    assert _countdown(result) is None

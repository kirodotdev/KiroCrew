"""The work fold route keeps a Bot's board when its ACP session is not live.

``GET /api/sessions/{slot}/crew-log/projection/work`` is the command center's work
board (``useCommandCenter`` -> ``api.sessionWorkProjection(root)``). The fold is
keyed by SLOT and joins every unit the slot ran under, so it does not depend on a
live ACP session. A slot whose session was torn down (idle recycle, a restart
before its next turn) still owns its record on disk, and every other reader of
the board (``card_lifecycle``, ``work_ledger``) reads it by slot key.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_log_routes_helpers import _fresh_dispatch_scan  # noqa: F401
from crew_log_routes_helpers import _is_owner  # noqa: F401
from crew_log_routes_helpers import _isolated_home  # noqa: F401
from crew_log_routes_helpers import _Sessions, _Slot

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.dashboard.handlers import crew_log as routes

SLOT = "chat-9"
UNIT = "s-conductor"
CHANNEL_SLOT = "slack_1789822000.42"
CHANNEL_KEY = "slack:1789822000.42"


def _record_goal(unit: str = UNIT, slot: str = SLOT, goal: str = "ship it") -> None:
    handle = CrewLog.create(lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=slot)
    handle.append(
        "work/recorded",
        {
            "slot": slot,
            "actor": "conductor",
            "by": slot,
            "action": "goal",
            "goal": goal,
            "round": 1,
            "depth": 0,
            "event": "goal set",
            "event_kind": "decision",
        },
        src="gateway",
    )


def _request(mapping: dict[str, str], key: str = SLOT):
    state = MagicMock()
    state.sessions = _Sessions(mapping)
    # The open dashboard slots, by name: a plain tab, and a channel-born tab whose
    # turns run on the channel's session (``linked_session_key``).
    slots = {
        SLOT: _Slot(key=SLOT),
        CHANNEL_SLOT: _Slot(key=CHANNEL_SLOT, linked_session_key=CHANNEL_KEY),
    }
    state.get_slot = lambda name: slots.get(name)
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", f"/api/sessions/{key}/crew-log/projection/work", app=app)
    request.match_info["id"] = key
    request.match_info["name"] = "work"
    return request


def _value(response) -> object:
    assert response.status == 200, response.text
    return json.loads(response.body)["value"]


def _goal(response) -> object:
    return (_value(response).get("conductor") or {}).get("goal")


@pytest.mark.asyncio
async def test_board_reads_the_same_with_and_without_a_live_acp_session():
    await asyncio.to_thread(_record_goal)
    # The registry holds a dashboard slot's provider under its session key,
    # ``effective_session_key`` -> ``dashboard:chat-9``.
    live = await routes.api_session_crew_log_projection(_request({f"dashboard:{SLOT}": UNIT}))
    assert _goal(live) == "ship it"
    # The same slot after its ACP session was torn down: nothing in the registry.
    idle = await routes.api_session_crew_log_projection(_request({}))
    assert _goal(idle) == "ship it"


@pytest.mark.asyncio
async def test_board_of_an_idle_root_read_by_its_dashboard_key():
    await asyncio.to_thread(_record_goal)
    idle = await routes.api_session_crew_log_projection(_request({}, key=f"dashboard:{SLOT}"))
    assert _goal(idle) == "ship it"


@pytest.mark.asyncio
async def test_board_of_an_idle_channel_born_root():
    """A channel-born tab files its log under its own name, not the channel key."""
    await asyncio.to_thread(_record_goal, "s-channel", CHANNEL_SLOT)
    live = await routes.api_session_crew_log_projection(
        _request({CHANNEL_KEY: "s-channel"}, key=CHANNEL_SLOT)
    )
    assert _goal(live) == "ship it"
    idle = await routes.api_session_crew_log_projection(_request({}, key=CHANNEL_SLOT))
    assert _goal(idle) == "ship it"


@pytest.mark.asyncio
async def test_an_open_slot_wins_over_a_unit_header_under_the_same_name():
    """A unit whose id is the slot's key but whose header names another slot is not
    this slot's record: the open slot the caller named decides which fold is read."""
    await asyncio.to_thread(_record_goal)
    await asyncio.to_thread(_record_goal, SLOT, "chat-other", "not mine")
    idle = await routes.api_session_crew_log_projection(_request({}))
    assert _goal(idle) == "ship it"


@pytest.mark.asyncio
async def test_a_key_naming_no_slot_still_reads_empty():
    """No open slot and no live session: nothing proves a slot, so the fold stays empty."""
    await asyncio.to_thread(_record_goal)
    other = await routes.api_session_crew_log_projection(_request({}, key="chat-unknown"))
    empty = await asyncio.to_thread(routes._crew_log().read_slot_projection, "", "work")
    assert _value(other) == empty.value

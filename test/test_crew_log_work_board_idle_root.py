"""A conductor's work board reads the same whether or not its ACP session is live.

``GET /api/sessions/{slot}/crew-log/projection/work`` is the command center's board.
The ``work`` fold is keyed by SLOT, so it does not need a live ACP session: a slot
whose session timed out, one restored by a gateway restart before its next turn, or
one whose new session has not run a turn yet still owns its record on disk.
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


def _record_goal() -> None:
    """A unit whose header names SLOT, holding one conductor goal on SLOT's board."""
    handle = CrewLog.create(lg.KIND_SESSION, UNIT, owner="raymond", agent="kirocrew", slot=SLOT)
    handle.append(
        "work/recorded",
        {"slot": SLOT, "actor": "conductor", "by": SLOT, "action": "goal", "goal": "ship it"},
        src="gateway",
    )


def _read(registry: dict[str, str], key: str = SLOT):
    """The work fold route, with SLOT open in the dashboard and *registry* live."""
    state = MagicMock()
    state.sessions = _Sessions(registry)
    state.get_slot = lambda name: _Slot(key=SLOT) if name == SLOT else None
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", f"/api/sessions/{key}/crew-log/projection/work", app=app)
    request.match_info["id"] = key
    request.match_info["name"] = "work"
    return routes.api_session_crew_log_projection(request)


def _goal(response) -> str:
    assert response.status == 200, response.text
    return json.loads(response.body)["value"]["conductor"]["goal"]


@pytest.mark.asyncio
async def test_board_reads_the_same_with_and_without_a_live_acp_session():
    await asyncio.to_thread(_record_goal)
    # A dashboard slot's provider is registered under ``dashboard:<slot>``.
    assert _goal(await _read({f"dashboard:{SLOT}": UNIT})) == "ship it"
    # The same slot once its ACP session is gone: nothing in the registry.
    assert _goal(await _read({})) == "ship it"


@pytest.mark.asyncio
async def test_board_of_a_live_session_that_has_not_run_a_turn_yet():
    """A session started ahead of its first message has no crew log header yet."""
    await asyncio.to_thread(_record_goal)
    assert _goal(await _read({f"dashboard:{SLOT}": "s-not-yet-turned"})) == "ship it"


@pytest.mark.asyncio
async def test_board_of_an_idle_root_read_by_its_dashboard_key():
    await asyncio.to_thread(_record_goal)
    assert _goal(await _read({}, key=f"dashboard:{SLOT}")) == "ship it"


@pytest.mark.asyncio
async def test_an_id_naming_no_open_slot_still_reads_empty():
    await asyncio.to_thread(_record_goal)
    assert _goal(await _read({}, key="chat-unknown")) == ""

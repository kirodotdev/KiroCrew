"""A rename and a close that reach the sidebar as patches still reach the chat list.

A title patch and a slot removal send one ``slot_patch`` frame and no slots pass,
so the instance stream hears of them only through the comparison each asks for
itself. These tests run the real ``DashboardState`` methods and swallow every
slots pass after the chat list was first read, so a line can come from no other
path.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_crew_api_chat_list_events import _chat, _lines, log  # noqa: F401 -- fixture
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.state import DashboardState, SlotOrigin
from kiro_crew.dashboard.state_parts import slots_push
from kiro_crew.dashboard.websocket_hub import SLOT_PATCH_WS_FLAG
from kiro_crew.testing.wait import await_until

_KEY = "chat-a"


class _PatchSocket:
    """A dashboard tab that declared the ``slot_patch`` capability."""

    def __init__(self) -> None:
        self.closed = False
        self.send_str = AsyncMock()
        self._flags = {"_is_dashboard_user": True, SLOT_PATCH_WS_FLAG: True}

    def get(self, key: str, default: Any = None) -> Any:
        return self._flags.get(key, default)

    def frames(self) -> list[dict[str, Any]]:
        return [json.loads(call.args[0]) for call in self.send_str.call_args_list]


async def _settle(state: DashboardState) -> None:
    for _ in range(3):
        await asyncio.sleep(0)  # flake-ok: lets call_soon run; the tasks are awaited next
    task = turn_events._NEWEST.get(state)
    if task is not None:
        await await_until(task)


async def _served(stream: Any, monkeypatch: Any, tmp_path: Any) -> tuple[Any, Any, list[str]]:
    """A served state whose chat list was read once, then no slots pass at all."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.get_or_create_slot(_KEY, origin=SlotOrigin.USER)
    socket = _PatchSocket()
    state.register_ws(socket)  # type: ignore[arg-type]
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert [line["type"] for line in _lines(stream)] == ["chat.created"]
    passes: list[str] = []
    # Every way a slots pass reaches the comparison: none may run from here on.
    monkeypatch.setattr(state, "push_slots_update", lambda *a, **k: passes.append("push"))
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda *a, **k: passes.append("pass"))
    monkeypatch.setattr(
        slots_push, "broadcast", lambda *a, **k: passes.append("broadcast"), raising=False
    )
    socket.send_str.reset_mock()
    return state, socket, passes


@pytest.mark.asyncio
async def test_a_title_patch_with_no_slots_pass_after_it_reports_the_rename(
    log, monkeypatch, tmp_path  # noqa: F811 -- the imported fixture
) -> None:
    state, socket, passes = await _served(log, monkeypatch, tmp_path)
    state._slots[_KEY].title = "Renamed"
    state.push_slot_patch(_KEY, ["title"])
    await _settle(state)
    assert [frame["type"] for frame in socket.frames()] == ["slot_patch"]
    assert passes == []
    updated = [line for line in _lines(log) if line["type"] == "chat.updated"]
    assert [line["data"] for line in updated] == [
        {"chat": _chat(_KEY), "changed": ["title"], "status": "idle"}
    ]
    assert "Renamed" not in json.dumps(_lines(log))


@pytest.mark.asyncio
async def test_a_removed_slot_with_no_slots_pass_after_it_reports_the_close(
    log, monkeypatch, tmp_path  # noqa: F811 -- the imported fixture
) -> None:
    state, socket, passes = await _served(log, monkeypatch, tmp_path)
    # The close path pops the slot from the registry, then publishes the removal.
    state._slots.pop(_KEY)
    state.push_slot_removed(_KEY)
    await _settle(state)
    assert [frame["type"] for frame in socket.frames()] == ["slot_patch"]
    assert passes == []
    assert [(line["type"], line["data"]) for line in _lines(log)][1:] == [
        ("chat.closed", {"chat": _chat(_KEY)})
    ]

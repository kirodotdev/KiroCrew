"""An unstarted chat's greeting comes back after a gateway restart.

A chat created on an agent that carries a ``welcomeMessage`` shows the greeting on
its welcome page before the first message (``dashboard.agent_welcome``): the slot
summary ships it as ``welcome_message``. The reading is cached on the slot and not
persisted, so a gateway start that rebuilds the chat must read it again, or the
chat comes back bound to the same agent with an empty welcome page.

Two dashboard states over one data home: the first creates the chats through the
real create route and saves them the way a stopping gateway does; the second boots
through the gateway's restore seam (``_restore_dashboard_sessions``) as a new
process. What is counted is the greeting each restored chat's summary ships.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state
from test_agent_welcome_message import TestTheWelcomePageShowsTheGreeting as _Page
from test_agent_welcome_message import TestWelcomeMessageInARunnerTurn as _Turn

from kiro_crew import kept_grants
from kiro_crew.dashboard import agent_welcome, chat_handlers, chat_persistence, chat_trust_restart
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import await_until

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

_HINT = "Drop a URL and I will turn it into slides."
KEY = "chat-1-slides"
STARTED = "chat-2-started"
PLAIN = "chat-3-plain"


def _cfg() -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(
            restore_window_minutes=30,
            restore_sessions=True,
            idle_slot_sweep_days=0,
            surface_channel_sessions=False,
        )
    )


async def _create_and_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chats: dict[str, str],
    started: tuple[str, ...] = (),
) -> None:
    """Create each chat (key -> agent), give the *started* ones a turn, and save them.

    ``helper`` carries the greeting and ``plain`` none.
    """
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _Turn._install_agent("helper", _HINT)
    _Turn._install_agent("plain", "")
    before = _make_state(tmp_path / "sessions")
    before.sessions.reset = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **kw: None)
    for key, agent in chats.items():
        status, body = await _Page._post(
            before, "/api/chat/slots", {"name": key, "agent": agent, "agent_kind": "template"}
        )
        assert status == 200, body
        assert body["welcome_message"] == (_HINT if agent == "helper" else "")
        assert before._slots[key].messages == [], "an unstarted chat holds no row"
    for key in started:
        slot = before._slots[key]
        slot.append("user", "Make slides from my notes", "msg msg-user", broadcast=False)
        slot.append("assistant", "Here are your slides.", "msg msg-assistant", broadcast=False)
    before._flush_dirty_slots()
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": list(chats), "ts": 0.0}), encoding="utf-8"
    )


async def _boot(tmp_path: Path) -> DashboardState:
    """A new process's dashboard state, restored over the same data home, once the
    greeting reads the restore dispatches are done."""
    kept_grants._reset_for_tests()
    chat_trust_restart._reset_for_tests()
    after = _make_state(tmp_path / "sessions")
    await await_until(
        asyncio.ensure_future(srv._restore_dashboard_sessions(after, _cfg())),
        what="dashboard restore",
    )
    reads = [task for task in after._background_tasks if task.get_name() == "welcome-reads"]
    await await_until(asyncio.gather(*reads), what="the restored chats' greeting reads")
    return after


def _greeting(state: DashboardState, key: str) -> str:
    slot = state.get_slot(key)
    assert slot is not None, f"the open chat {key} was not restored"
    return state.serialize_slot(slot)["welcome_message"]


@pytest.mark.asyncio
async def test_an_unstarted_chat_keeps_its_greeting_across_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _create_and_save(tmp_path, monkeypatch, {KEY: "helper"})
    after = await _boot(tmp_path)
    slot = after.get_slot(KEY)
    assert slot is not None, "the open chat was not restored"
    assert slot.agent == "helper" and slot.messages == []

    # The restored chat still has no row, so its welcome page draws the summary's
    # greeting: the same one it showed before the restart.
    assert _greeting(after, KEY) == _HINT


@pytest.mark.asyncio
async def test_a_started_chat_and_an_agent_with_no_greeting_read_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _create_and_save(
        tmp_path,
        monkeypatch,
        {KEY: "helper", STARTED: "helper", PLAIN: "plain"},
        started=(STARTED,),
    )
    reads: list[str] = []
    real_read = agent_welcome._read_preview

    def _counted(binding: tuple[str, str, str], read: Callable[..., str]) -> str:
        reads.append(binding[0])
        return real_read(binding, read)

    monkeypatch.setattr(agent_welcome, "_read_preview", _counted)
    after = await _boot(tmp_path)

    # A started chat ships no greeting (its first row carries it), and an agent
    # with no welcomeMessage has none to show, both as without the restart.
    assert {key: _greeting(after, key) for key in (KEY, STARTED, PLAIN)} == {
        KEY: _HINT,
        STARTED: "",
        PLAIN: "",
    }
    # Only the two chats with no row were read for: a started one reads nothing.
    assert sorted(reads) == ["helper", "plain"]

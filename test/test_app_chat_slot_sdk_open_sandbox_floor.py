"""``ctx.chat_slots.open(sandbox=)``: an app's chat at a stricter tier than the gateway's.

App Kit seam level 104. What this pins is the happy path the owner asked for: on a gateway
whose ``agent.sandbox`` is ``auto``, a chat opened with ``sandbox="strict"`` carries the
floor, every start of its session key is raised to ``strict``, and ``status`` reads both
back.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from kiro_crew import chat_sandbox_floor, sandbox
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-job-1"


class _Slot:
    def __init__(self, key: str, app: str) -> None:
        self.key = key
        self._app = app
        self.project = ""
        self.sandbox_floor = ""
        self._dirty = False


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, _Slot] = {}
        self.conversation_log = None
        # The gateway's live config, as the session manager holds it, and no live session.
        self.sessions = SimpleNamespace(
            _cfg=SimpleNamespace(agent=SimpleNamespace(sandbox="auto")),
            get_provider=lambda key: None,
        )

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **fields: Any) -> _Slot:
        return self._slots.setdefault(name, _Slot(name, app))


def test_a_chat_opened_strict_on_an_auto_gateway_runs_and_reports_strict(monkeypatch):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _State()
    sdk = ChatSlotSDK(APP)

    slot, created = asyncio.run(asyncio.wait_for(sdk.open(state, KEY, sandbox="strict"), 30.0))

    assert created
    assert slot.sandbox_floor == "strict"
    assert slot._dirty is True
    # The provider factory raises every start of the chat's session key to the floor.
    assert chat_sandbox_floor.session_tier("auto", f"dashboard:{KEY}") == "strict"
    status = sdk.status(state, KEY)
    assert status is not None
    assert (status["sandbox_floor"], status["sandbox_level"]) == ("strict", "strict")

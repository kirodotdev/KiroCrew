"""A teammate's rebuilt restart row reaches an open chat, which is then told the session is idle.

``host_hooks._deliver`` rebuilds the user row of a send a restart cut and appends the
note after it. The row is pushed live (an open chat drew nothing of it), and since an
open chat takes a pushed user row as a turn start while no turn follows, a slots push
comes after the note.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.shared_crew import host_hooks


class _Slot:
    key = "chat-1"

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.events: list[str] = []
        self._has_reader = False

    def append(self, role, content, cls="", *, meta=None, broadcast_user=False):
        self.events.append(f"{role}:pushed" if broadcast_user else role)
        row = {"role": role, "content": content, "meta": meta or {}}
        self.messages.append(row)
        return row


class _State:
    def __init__(self, slot: _Slot) -> None:
        self.slot = slot

    def push_slots_update(self) -> None:
        self.slot.events.append("slots")


def test_the_rebuilt_row_is_pushed_and_the_chat_then_told_it_is_idle(monkeypatch):
    slot = _Slot()
    monkeypatch.setattr(host_hooks, "slot_for_session", lambda state, key: slot)
    note = host_hooks._Note("dashboard:chat-1", "cut by a restart", "build it", None)
    assert asyncio.run(host_hooks._deliver(_State(slot), note)) is True
    assert slot.events == ["user:pushed", "error", "slots"]

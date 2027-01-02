"""Turning a chat's YOLO on reads the deny-override switch on a worker, never on the loop.

The sweep of the override cards waiting in the chat and the chats it created is handed
the verdict, so it does no config read on the gateway loop.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_chat_yolo import SESSION, _boot, _runs, _slot, home  # noqa: F401 -- home is a fixture

from kiro_crew.dashboard import chat_yolo


class TestTurningItOnReadsTheOverrideSwitchOffTheLoop:
    @pytest.mark.asyncio
    async def test_the_sweep_gets_the_switch_read_on_a_worker(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        import threading

        from kiro_crew.dashboard import (
            chat_handlers,
            child_deny_override,
            deny_override,
            kas_workflow_triggers,
            mode_scope,
        )

        _boot()
        chat_yolo.set_available(True)
        slot = _slot(SESSION)
        state = SimpleNamespace(
            _slots={slot.key: slot},
            _approval_futures={},
            _pending_approvals={},
            push_slots_update=lambda: None,
            subagents=_runs((SESSION, True)),
        )
        read_on: list[int] = []
        swept: list[object] = []

        def _switch() -> bool:
            read_on.append(threading.get_ident())
            return True

        monkeypatch.setattr(deny_override, "deny_override_enabled", _switch)
        monkeypatch.setattr(child_deny_override, "deny_override_enabled", _switch)
        monkeypatch.setattr(chat_handlers, "_sweep_pending_approvals", lambda *_a: None)
        monkeypatch.setattr(chat_handlers, "end_approve_for_me", AsyncMock())
        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        monkeypatch.setattr(
            child_deny_override,
            "sweep_yolo_override_cards",
            lambda *_a, enabled=None, **_k: swept.append(enabled),
        )
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        monkeypatch.setattr(kas_workflow_triggers, "recheck_step_approvals", AsyncMock())
        pick = mode_scope.begin_pick(state, slot)
        answer = await mode_scope.chat_yolo_pick(
            state, slot, owner_set=True, audit_caller=lambda label: label, pick=pick
        )
        assert answer.status == 200
        assert swept == [True], "the sweep is handed the switch, so it reads no config"
        assert read_on and threading.get_ident() not in read_on

"""``ctx.chat_slots.arm_nudge`` carries the commit-time admission check a worker passed by hand.

A former built-in armed its worker's AutoNudge loop with ``svc.add(...,
admission_check=lambda: state.get_slot(slot.key) is slot)``, so a slot replaced between
the arm and its commit gets no loop (App Kit seam level 24 asks for that check on the
seam). The seam already arms through ``authorize_and_add_nudge``, which hands the
service its own dashboard admission check. What these tests pin is that the check an
app's arm commits under is at least the one the built-in wrote: the armed slot must
still be the live slot under its key, and also in its mode and not closing; and that
the runtime of an app's loop stays bounded whatever its cycle count.

The real chokepoint runs against a recording service; nothing is stored.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import autonudge_authz
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-crew-1"
CEILING = 3600


class _Svc:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    def get_by_slot(self, slot_key: str) -> Any:
        return None

    async def add(self, **kwargs: Any) -> Any:
        self.added.append(kwargs)
        return SimpleNamespace(id="loop-1", slot_key=kwargs["slot_key"])


def _slot() -> SimpleNamespace:
    return SimpleNamespace(
        key=KEY,
        _app=APP,
        workspace="default",
        mode="",
        memory_mode="persistent",
        is_closing=False,
    )


class _State(SimpleNamespace):
    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)


@pytest.fixture
def armed(monkeypatch, tmp_path):
    """An app loop armed through the seam; the admission check it committed under."""
    svc = _Svc()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    monkeypatch.setattr("kiro_crew.monitoring.limits.runtime_ceiling_secs", lambda: CEILING)
    monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    slot = _slot()
    state = _State(_slots={KEY: slot}, sessions=None, channel_transports={})
    loop, error, status = asyncio.run(
        asyncio.wait_for(
            ChatSlotSDK(APP).arm_nudge(
                state,
                slot,
                message="next cycle",
                idle_secs=60,
                max_cycles=0,
                stop_sentinel_path=str(tmp_path / "STOP"),
            ),
            30.0,
        )
    )
    assert (error, status) == (None, 200) and loop is not None
    return SimpleNamespace(slot=slot, state=state, added=svc.added[0])


def test_the_arm_commits_only_while_the_armed_slot_is_the_live_one(armed):
    check = armed.added["admission_check"]
    assert check() is True
    armed.state._slots[KEY] = _slot()
    assert check() is False
    del armed.state._slots[KEY]
    assert check() is False


def test_the_arm_commits_only_while_the_slot_keeps_its_mode_and_is_not_closing(armed):
    check = armed.added["admission_check"]
    armed.slot.is_closing = True
    assert check() is False
    armed.slot.is_closing = False
    armed.slot.mode = "crew"
    assert check() is False


def test_an_app_loop_with_no_cycle_cap_still_ends_at_the_owners_ceiling(armed):
    assert armed.added["max_cycles"] == 0
    assert armed.added["max_runtime_secs"] == CEILING

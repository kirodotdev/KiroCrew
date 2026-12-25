"""A pre-warm on a shared chat runtime and the pre-warm population cap.

With the runtime fabric off, main's rule holds even when main's "ACP runtime sharing"
preview shares the process: every pre-warm, shared or not, reads the allowance again
after its handshake and takes a place under the cap. With the switch on, a session that
joined a process others hold costs none of its own and skips the cap; the one that
started the process takes a place.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.state import _ChatSlot


def _shared_sessions() -> MagicMock:
    provider = MagicMock()
    provider._shared_runtime = True  # what a provider on a shared chat process carries
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.release = MagicMock()
    sessions.remove = AsyncMock()
    sessions.remove_if_unclaimed = AsyncMock(return_value=True)
    sessions.resumable_hint = MagicMock(return_value=True)
    return sessions


async def _allowance_reads(monkeypatch) -> list[str]:
    """One fresh shared pre-warm; which allowance reads it makes, in order."""
    reads: list[str] = []
    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)

    def allowance() -> int:
        reads.append("allowance")
        return 10

    def start_allowance() -> int:
        reads.append("start")
        return 10

    cfg_load = _cfg(True)
    # Main's "ACP runtime sharing" preview stored on, as a person who shares turns it on.
    cfg_load.return_value.dashboard.feature_previews = {"chat_runtime_sharing": True}
    slot = _ChatSlot("shared-t0")
    state = _mock_state(slot)
    state.sessions = _shared_sessions()
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", cfg_load),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", allowance),
        patch.object(chat_runner, "_prewarm_start_allowance", start_allowance),
        patch.object(chat_runner, "_cap_armed_prefetches", AsyncMock()),
    ):
        await asyncio.wait_for(chat_runner._eager_spawn(state, slot), 30)
    assert state.sessions.get_or_create.await_count == 1
    return reads


@pytest.mark.asyncio
async def test_off_a_shared_prewarm_still_takes_a_place_under_the_cap(monkeypatch):
    """Main at MAIN_BASE (run): admission reads the allowance and the start allowance, and the
    finished handshake reads the allowance again for the population cap."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert await _allowance_reads(monkeypatch) == ["allowance", "start", "allowance"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("leases", [1, 2], ids=["started_it", "joined_it"])
async def test_on_only_a_prewarm_that_joined_others_skips_the_population_cap(monkeypatch, leases):
    """The fabric's rule: no second allowance read after a handshake on a process other
    sessions hold. Alone on it, the pre-warm is what keeps that process, so it counts."""
    from kiro_crew import runtime_ownership as ro

    ownership = ro.table()
    monkeypatch.setattr(type(ownership), "leases_on_runtime", lambda _self, _runtime: leases)
    with patch.object(type(ownership), "join_place_free", return_value=True):
        reads = await _allowance_reads(monkeypatch)
    assert reads == ["allowance", "start"] + (["allowance"] if leases == 1 else [])

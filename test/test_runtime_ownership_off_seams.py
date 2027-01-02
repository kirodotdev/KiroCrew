"""With the runtime fabric off, two shutdown paths keep main's lease rules.

Off, a shared chat whose close went unconfirmed returns its lease and leaves the
process open to the next chat (main has no close-to-joins there), and a gateway
shutdown has no warm spare to kill (main has none, and does not load
``runtime_spare``). The expected values come from a run on main.
"""

from __future__ import annotations

import sys

import pytest

import kiro_crew
import kiro_crew.runtime_ownership as ro
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp_backends import ACP_BACKEND_KIRO
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.ids import unallocatable_pids


class _Runtime:
    acp_backend = ACP_BACKEND_KIRO

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.killed: list[str] = []
        self._unconfirmed_teardowns: set[str] = set()

    def is_alive(self) -> bool:
        return not self.killed

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.killed.append(reason)


class _UnconfirmedHandle:
    """A handle whose ``session/close`` the host never confirmed."""

    is_turn_active = False
    keep_transcript = False
    memory_mode = "persistent"

    def __init__(self, runtime: _Runtime) -> None:
        self.session_id = "sid-1"
        self._runtime = runtime

    async def destroy(self) -> None:
        self._runtime._unconfirmed_teardowns.add(self.session_id)

    async def cancel(self) -> None:
        return None


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ro._reset_for_tests()
    yield ro.RUNTIME_OWNERSHIP
    ro._reset_for_tests()


def _spawn(rt):
    async def spawn():
        return rt

    return spawn


@pytest.mark.asyncio
async def test_off_an_unconfirmed_shared_close_leaves_the_process_open_to_joins(off, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.bot_chat_app_tools.note_unconfirmed_close", lambda *_a, **_k: None
    )
    (pid,) = unallocatable_pids(1)
    rt = _Runtime(pid)
    one = await off.acquire("k", "dashboard:chat-1-1", _spawn(rt), cap=10)
    await off.acquire("k", "dashboard:chat-2-1", _spawn(rt), cap=10)
    provider = AcpSessionProvider(
        _UnconfirmedHandle(rt),  # type: ignore[arg-type]
        rt,  # type: ignore[arg-type]
        owns_runtime=True,
        runtime_lease=one.lease,
        shared_runtime=True,
        session_key="dashboard:chat-1-1",
    )
    await provider.shutdown()
    assert provider._kas_shutdown_unconfirmed is True
    assert off.leases_on_runtime(rt) == 1
    assert [e.closed for e in off._entries if e.runtime is rt] == [False]
    third = await off.acquire("k", "dashboard:chat-3-1", _spawn(_Runtime(pid)), cap=10)
    assert third.runtime is rt
    assert rt.killed == []


@pytest.mark.asyncio
async def test_off_shutdown_kills_no_spare_and_never_loads_the_spare_module(off, monkeypatch):
    monkeypatch.delitem(sys.modules, "kiro_crew.runtime_spare", raising=False)
    monkeypatch.delattr(kiro_crew, "runtime_spare", raising=False)
    (pid,) = unallocatable_pids(1)
    rt = _Runtime(pid)
    await off.acquire("k", "dashboard:chat-1-1", _spawn(rt), cap=10)
    mgr = SessionManager(KiroCrewConfig())
    await mgr.close_all()
    assert "kiro_crew.runtime_spare" not in sys.modules
    assert rt.killed == []
    assert off.leases_on_runtime(rt) == 1

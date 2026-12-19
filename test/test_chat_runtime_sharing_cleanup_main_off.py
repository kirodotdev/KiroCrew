"""Main's own tests for ``test_chat_runtime_sharing_cleanup.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from chat_runtime_sharing_helpers import confirming, make_placement
from test_chat_runtime_sharing import (
    FakeRuntime,
    spawner,
)

from kiro_crew.acp_backends import (
    ACP_BACKEND_KIRO,
)
from kiro_crew.runtime_ownership import RuntimeOwnership

# ── What a joining session must not do ──


# ── The reset path must not reap a co-tenant's process ──


# ── A failed start on a shared process must not try to kill a co-tenant's process ──


# ── The placement on the start path (providers.chat_share) ──


class _PlacedRuntime(FakeRuntime):
    """A runtime the placement may evict a session from and kill."""

    def __init__(self, pid: int = 4242, backend: str = ACP_BACKEND_KIRO) -> None:
        super().__init__(pid)
        self.acp_backend = backend
        self.kills: list[str] = []
        self.terminated: list[str] = []
        self.evicted: list[str] = []

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self._alive = False

    async def terminate_session(self, session_id: str) -> None:
        self.terminated.append(session_id)

    async def evict_session(self, session_id: str) -> bool:
        self.evicted.append(session_id)
        return True


@pytest.fixture
def fresh_table(monkeypatch):
    import kiro_crew.providers.chat_share as share_mod

    table = RuntimeOwnership()
    monkeypatch.setattr(share_mod, "RUNTIME_OWNERSHIP", table)
    # The post-acquisition admission re-read (a KAS key carries no spec): no
    # native subagents, as the fake agents here grant none.
    monkeypatch.setattr(share_mod, "agent_spawns_native_subagents", lambda w, a, b="": False)
    monkeypatch.setattr(share_mod, "agent_pins_tool_surface", lambda w, a, t: False)
    return table


class TestChatSharePlacement:
    """``ChatSharePlacement`` driven against a real lease table and fake runtimes."""

    def test_a_founded_start_logs_which_key_fields_kept_it_off(self, fresh_table, caplog):
        # Names and emptiness only: the work directory is the one field that differs.
        own, fresh = _PlacedRuntime(pid=1), _PlacedRuntime(pid=2)
        spawn = spawner(own, fresh)
        ok = confirming(("gen-1", "acct-A", "auto", False, True))
        tree = "/home/u/oss/other-worktree"

        async def scenario():
            b = make_placement(session_key="dashboard:chat-b-1", work_dir=tree)
            b._read_confirmation = ok
            c = make_placement(session_key="dashboard:chat-c-1")
            c._read_confirmation = ok
            await b.place(spawn)
            await c.place(spawn)

        with caplog.at_level(logging.INFO, logger="kiro_crew.providers.chat_share"):
            asyncio.run(scenario())
        lines = [r.getMessage() for r in caplog.records if "founded:" in r.getMessage()]
        assert lines[0].startswith("chat-runtime-sharing founded: no live process in this tree")
        assert "differs from candidate 0 in work_dir(ours=set,theirs=set)" in lines[1]
        assert tree not in "\n".join(lines)

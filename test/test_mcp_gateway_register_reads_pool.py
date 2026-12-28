"""gatewayd identifies a registering stub while it is killing stuck backends.

A Register's peer walk and start-token snapshot, and a ``recaller``'s peer walk,
read ``/proc`` off the event loop. They ran on ``executors.subprocess_executor()``,
the pool gatewayd's Windows backend kills also run on (``taskkill`` through
``kill_process_tree_async``). With every worker held by a kill, a new connection
waited for the kills to end before it could be identified, so its tools stalled.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from test_mcp_gateway_claim import _register

from kiro_crew import executors, platform_compat, platform_compat_kill
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import socketsec
from kiro_crew.mcp_gateway.daemon import identity
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_PEER = 9100
_HOST_CHAIN = [_PEER, 9050, 9020]
_SESSION = "dashboard:chat-busy-kills"


@pytest.fixture(autouse=True)
def _clean_index() -> Any:
    gw._CONN_INDEX.clear()
    gw._TOKEN_BINDINGS.clear()
    yield
    gw._CONN_INDEX.clear()
    gw._TOKEN_BINDINGS.clear()


@pytest.mark.asyncio
async def test_a_register_and_a_recaller_are_identified_while_backend_kills_hold_the_teardown_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    all_running = threading.Barrier(executors._MAX_SUBPROCESS_WORKERS + 1)

    def _blocked_kill(_pid: int, _sig: int) -> bool:
        # Stands in for a taskkill that waits on a wedged backend; kills nothing.
        # Held past the reads' own bound, so a read queued behind the kills
        # fails by name instead of starting once a kill gives up.
        all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        if not release.wait(timeout=2 * FALLBACK_TIMEOUT_SECS):
            raise TimeoutError("the test never released the backend kills")
        return True

    # The Windows branch of kill_process_tree_async: the kill runs on the pool.
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat_kill, "kill_process_tree", _blocked_kill)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _w: _PEER)
    monkeypatch.setattr(socketsec, "check_peer_is_self", lambda _w: socketsec.PeerCredResult.MATCH)
    monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: (_SESSION, list(_HOST_CHAIN)))
    monkeypatch.setattr(gw, "_get_process_start_id", lambda pid: f"start-{pid}")

    kills = [
        asyncio.create_task(
            platform_compat_kill.kill_process_tree_async(424242 + n, platform_compat_kill.SIGKILL)
        )
        for n in range(executors._MAX_SUBPROCESS_WORKERS)
    ]
    try:
        await asyncio.sleep(0)  # each kill task's first step hands its kill to the pool
        all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        register = _register("")
        conn = await finished(
            identity._resolve_register_identity(
                register, object(), "busy-kill-stub", PoolKey.from_register(register)
            ),
            what="a Register identified while every teardown worker is killing a backend",
        )
        attested = await finished(
            identity._attested_session_key(object(), "busy-kill-stub"),
            what="a recaller's peer walk while every teardown worker is killing a backend",
        )
        assert not release.is_set(), "the reads waited for the kills to end"
    finally:
        release.set()
        await asyncio.gather(*kills)

    assert conn.caller is not None and conn.caller.session_key == _SESSION
    assert conn.pid_start_ids[_PEER] == f"start-{_PEER}"
    assert attested == _SESSION

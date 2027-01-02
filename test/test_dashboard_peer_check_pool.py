"""The internal-request peer check does not queue behind the subprocess pool.

Every internal request on the unix socket waits on the peer check
(``token_auth._verify_unix_peer``). When it ran on ``subprocess_executor()``, a pool
whose eight workers were all walking a shared runtime's process tree for the liveness
oracle, each request waited minutes. The check now has a pool of its own.
"""

from __future__ import annotations

import threading

import pytest
from test_dashboard_peer_auth import (
    INTERNAL,
    SECRET,
    _make_request,
    _ok_handler,
    _posix_only,
    _wire_peer,
)

import kiro_crew.dashboard.token_auth as ta
from kiro_crew import executors
from kiro_crew.testing.wait import finished

# How long a check that does not queue may take on a loaded CI host.
_ANSWER_WITHIN_SECS = 10.0


@pytest.fixture
def held_subprocess_pool():
    """Every subprocess-pool worker busy, and more work queued behind them."""
    release = threading.Event()
    pool = executors.subprocess_executor()
    # No bound of their own: a hold that ran out would free the pool under the check. The
    # check has its deadline (``finished``), and the ``finally`` lets every worker go.
    futures = [pool.submit(release.wait) for _ in range(executors._MAX_SUBPROCESS_WORKERS * 2)]
    try:
        yield
    finally:
        release.set()
        for future in futures:
            future.result(timeout=30)


@_posix_only
@pytest.mark.asyncio
async def test_the_peer_check_answers_while_the_subprocess_pool_is_full(
    monkeypatch: pytest.MonkeyPatch, held_subprocess_pool: None
) -> None:
    _wire_peer(monkeypatch, resolved="dashboard:chat-1-abc")
    mw = ta.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    req, store = _make_request(
        headers={"X-Internal-Secret": SECRET, "X-Session-Key": "dashboard:chat-1-abc"},
        unix=True,
    )
    resp = await finished(mw(req, _ok_handler), "mw(req, _ok_handler)")
    assert resp.status == 200
    assert store.get("peer_verified") is True


@_posix_only
@pytest.mark.asyncio
async def test_the_shared_pid_token_check_answers_while_the_subprocess_pool_is_full(
    monkeypatch: pytest.MonkeyPatch, held_subprocess_pool: None
) -> None:
    """Step 5's token check is the second hop; it leaves the shared pool too."""
    _wire_peer(
        monkeypatch,
        tenants=("dashboard:chat-1-abc", "dashboard:chat-2-def"),
        tenant_count=2,
        attests="dashboard:chat-1-abc",
        bound_keys=("dashboard:chat-1-abc",),
    )
    mw = ta.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    req, store = _make_request(
        headers={
            "X-Internal-Secret": SECRET,
            "X-Session-Key": "dashboard:chat-1-abc",
            "X-Session-Token": "a-token",
        },
        unix=True,
    )
    resp = await finished(mw(req, _ok_handler), "mw(req, _ok_handler)")
    assert resp.status == 200
    assert store.get("peer_verified") is True

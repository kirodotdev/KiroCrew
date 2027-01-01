"""Tests for connection-private (non-poolable) backend acquisition.

A stub is emitted for every server; ``poolable`` decides only whether the
backend behind it may be shared. These tests pin the four properties that make
the private path safe, each of which a shared-bucket implementation breaks:

* two connections under an IDENTICAL PoolKey never resolve onto one backend
* their storage digests differ, so an MCP Apps callback cannot cross sessions
* they sit outside the ``max_backends`` budget and cannot starve a pooled acquire
* release hands the backend back for shutdown, and is a no-op for a pooled stub
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_mcp_gateway_spawn_gate import _within_ceiling

from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.pool import BackendPool, PoolAtCapacity, PoolKey
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def _make_pool_key(server: str = "srv") -> PoolKey:
    return PoolKey(
        server_name=server,
        command_args_hash="abc123",
        effective_env_hash="def456",
        work_dir="/tmp/test",
        binary_version="1.0",
        os_uid=1000,
    )


def _make_mock_backend(pool_key: PoolKey, *, pid: int = 1) -> Backend:
    proc = MagicMock()
    proc.returncode = None
    proc.pid = pid
    proc.kill = MagicMock()
    proc.wait = AsyncMock(return_value=0)
    stdin = MagicMock()
    stdin.close = MagicMock()
    stdin.write = MagicMock()
    stdin.drain = AsyncMock()
    now = time.monotonic()
    return Backend(
        pool_key=pool_key,
        process=proc,
        stdin=stdin,
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )


def _spawner(backend: Backend):
    async def _spawn() -> Backend:
        return backend
    return _spawn


@pytest.mark.asyncio
async def test_identical_keys_do_not_share_a_private_backend() -> None:
    """The property PoolKey cannot express, so the acquisition path must.

    Both connections compute the SAME digest — that is why routing them through
    the shared bucket would silently collapse them onto one process.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    first, second = _make_mock_backend(key, pid=1), _make_mock_backend(key, pid=2)

    got_first = await pool.acquire_exclusive(key, "stub-a", _spawner(first))
    got_second = await pool.acquire_exclusive(key, "stub-b", _spawner(second))

    assert got_first is first
    assert got_second is second
    assert key.stable_hash() == key.stable_hash()  # same key, by construction
    # Neither is reachable through the shared index, so a later pooled acquire
    # for the same key cannot land on one of them.
    assert await pool.get(key) is None
    assert len(pool) == 0


@pytest.mark.asyncio
async def test_private_backends_get_distinct_storage_digests() -> None:
    """The MCP Apps callback guarantee.

    ``get_by_digest`` is the ONLY way an app callback resolves a backend. If two
    private backends for the same server shared a digest, a callback issued by
    one session could execute against another session's process.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    first, second = _make_mock_backend(key, pid=1), _make_mock_backend(key, pid=2)

    await pool.acquire_exclusive(key, "stub-a", _spawner(first))
    await pool.acquire_exclusive(key, "stub-b", _spawner(second))

    assert first.storage_digest != second.storage_digest
    assert await pool.get_by_digest(first.storage_digest) is first
    assert await pool.get_by_digest(second.storage_digest) is second
    # The bare PoolKey digest addresses neither: it is not a private backend's
    # identity, so it must not resolve to an arbitrary one of them.
    assert await pool.get_by_digest(key.stable_hash()) is None


@pytest.mark.asyncio
async def test_private_backends_are_outside_the_capacity_budget() -> None:
    """A private backend sits at refcount 1 for life, so it can never be an
    eviction victim. Counting it against ``max_backends`` would let private
    connections accumulate as unevictable occupants until a POOLED acquire found
    nothing to evict and was rejected — connections that opted out of sharing
    denying service to one that opted in.
    """
    pool = BackendPool(max_backends=1)
    key_a, key_b = _make_pool_key(server="a"), _make_pool_key(server="b")

    for i in range(5):
        await pool.acquire_exclusive(
            key_a, f"stub-{i}", _spawner(_make_mock_backend(key_a, pid=i))
        )

    assert pool.stats()["exclusive"] == 5
    assert len(pool) == 0  # none of them consumed the budget

    # The single budgeted slot is still free for a pooled acquire.
    shared = _make_mock_backend(key_b, pid=99)
    assert await pool.get_or_create(key_b, _spawner(shared)) is shared
    assert len(pool) == 1


# --- resident slots: capacity decided BEFORE the fork ------------------------


@pytest.mark.asyncio
async def test_a_resident_slot_is_refused_before_anything_is_spawned() -> None:
    """A capacity check made only in ``add`` runs after the spawn, so a full
    pool pays for a fork it then reaps. The slot puts the decision in front of
    the fork: at capacity with nothing evictable it raises with no process in
    existence."""
    pool = BackendPool(max_backends=1)
    occupant = _make_mock_backend(_make_pool_key(server="a"))
    await pool.add(_make_pool_key(server="a"), occupant)
    await occupant.attach_stub("s")  # attached: not an eviction victim

    with pytest.raises(PoolAtCapacity):
        await pool.reserve_resident_slot(_make_pool_key(server="b"))
    assert pool.stats()["capacity_rejects"] == 1
    assert pool.resident_pending == 0


@pytest.mark.asyncio
async def test_a_pending_slot_counts_against_capacity_until_add_consumes_it() -> None:
    pool = BackendPool(max_backends=1)
    key_a, key_b = _make_pool_key(server="a"), _make_pool_key(server="b")
    slot = await pool.reserve_resident_slot(key_a)
    assert slot.pending and pool.resident_pending == 1
    # Another key sees the pool as full while the first spawn is in flight.
    with pytest.raises(PoolAtCapacity):
        await pool.reserve_resident_slot(key_b)
    # The same key asking again gets the SAME pending slot (blue-green retry).
    assert await pool.reserve_resident_slot(key_a) is slot
    # ``add`` consumes it: the entry now owns the capacity, no double count.
    await pool.add(key_a, _make_mock_backend(key_a))
    assert slot.consumed and pool.resident_pending == 0 and len(pool) == 1
    slot.release()  # a consumed slot's release is a no-op
    assert len(pool) == 1


@pytest.mark.asyncio
async def test_releasing_a_pending_slot_frees_the_capacity() -> None:
    pool = BackendPool(max_backends=1)
    slot = await pool.reserve_resident_slot(_make_pool_key(server="a"))
    slot.release()
    slot.release()
    assert pool.resident_pending == 0
    # The unit is free again for whoever asks next.
    await pool.reserve_resident_slot(_make_pool_key(server="b"))
    assert pool.resident_pending == 1


@pytest.mark.asyncio
async def test_a_slot_for_a_key_with_a_live_entry_is_a_noop() -> None:
    pool = BackendPool(max_backends=1)
    key = _make_pool_key(server="a")
    await pool.add(key, _make_mock_backend(key))
    slot = await pool.reserve_resident_slot(key)
    assert slot.consumed and pool.resident_pending == 0


@pytest.mark.asyncio
async def test_a_slot_evicts_an_idle_entry_like_add_did() -> None:
    pool = BackendPool(max_backends=1)
    idle_key = _make_pool_key(server="idle")
    idle = _make_mock_backend(idle_key)
    await pool.add(idle_key, idle)  # refcount 0, unreserved: evictable
    slot = await pool.reserve_resident_slot(_make_pool_key(server="new"))
    assert slot.pending and len(pool) == 0 and pool.stats()["evictions_lru"] == 1
    await asyncio.gather(*pool._shutdown_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_get_or_create_reaps_a_slot_its_spawn_left_behind() -> None:
    """A spawn that takes a slot and then raises past its own cleanup must not
    leave a phantom occupant: the pool's own finally drops it."""
    pool = BackendPool(max_backends=1)
    key = _make_pool_key(server="a")

    async def _spawn() -> Backend:
        await pool.reserve_resident_slot(key)
        raise OSError(12, "ENOMEM")

    with pytest.raises(OSError):
        await pool.get_or_create(key, _spawn)
    assert pool.resident_pending == 0
    assert len(pool) == 0


@pytest.mark.asyncio
async def test_private_backends_take_no_resident_slot() -> None:
    """Exclusivity stays a topology property: the host budget bounds private
    backends, the resident slot does not."""
    pool = BackendPool(max_backends=1)
    key = _make_pool_key(server="a")
    await pool.reserve_resident_slot(_make_pool_key(server="pooled"))  # pool is now "full"
    got = await pool.acquire_exclusive(key, "stub-x", _spawner(_make_mock_backend(key)))
    assert got is not None and pool.stats()["exclusive"] == 1


@pytest.mark.asyncio
async def test_release_returns_the_backend_and_is_a_noop_for_pooled() -> None:
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    backend = _make_mock_backend(key)
    await pool.acquire_exclusive(key, "stub-a", _spawner(backend))

    assert await pool.release_exclusive("stub-a") is backend
    assert pool.stats()["exclusive"] == 0
    # Idempotent, and safe on a stub that never had a private backend — the
    # disconnect path calls this unconditionally.
    assert await pool.release_exclusive("stub-a") is None
    assert await pool.release_exclusive("never-existed") is None


@pytest.mark.asyncio
async def test_shutdown_all_reaps_private_backends() -> None:
    """Daemon teardown races a stub disconnect. Without collecting these, a
    private backend outlives the gateway holding its pipes open.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    backend = _make_mock_backend(key)
    backend.shutdown = AsyncMock()  # type: ignore[method-assign]
    await pool.acquire_exclusive(key, "stub-a", _spawner(backend))

    await pool.shutdown_all(timeout=0.1)

    backend.shutdown.assert_awaited()
    assert pool.stats()["exclusive"] == 0


@pytest.mark.asyncio
async def test_double_register_on_one_connection_reaps_the_loser() -> None:
    """``stub_uuid`` is a fresh uuid4 per connection, so a collision means the
    same connection registered twice (the respawn path). Overwriting the entry
    would orphan a live subprocess.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    first, second = _make_mock_backend(key, pid=1), _make_mock_backend(key, pid=2)
    first.shutdown = AsyncMock()  # type: ignore[method-assign]

    await pool.acquire_exclusive(key, "stub-a", _spawner(first))
    await pool.acquire_exclusive(key, "stub-a", _spawner(second))

    first.shutdown.assert_awaited()
    assert pool.stats()["exclusive"] == 1
    assert await pool.get_by_digest(second.storage_digest) is second


@pytest.mark.asyncio
async def test_daemon_shutdown_joins_a_cancelled_double_register_reap() -> None:
    """A cancellation cannot detach the private backend that lost registration."""
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    first = _make_mock_backend(key, pid=1)
    second = _make_mock_backend(key, pid=2)
    shutdown_started = asyncio.Event()
    finish_shutdown = asyncio.Event()
    shutdown_finished = asyncio.Event()

    async def slow_shutdown(*, timeout: float) -> None:
        assert timeout == 2.0
        shutdown_started.set()
        try:
            await finish_shutdown.wait()
        finally:
            shutdown_finished.set()

    first.shutdown = AsyncMock(side_effect=slow_shutdown)  # type: ignore[method-assign]
    second.shutdown = AsyncMock()  # type: ignore[method-assign]
    await pool.acquire_exclusive(key, "stub-a", _spawner(first))
    acquire = asyncio.create_task(pool.acquire_exclusive(key, "stub-a", _spawner(second)))
    await _within_ceiling(shutdown_started.wait(), "the replaced backend reap starting")
    acquire.cancel()
    with pytest.raises(asyncio.CancelledError):
        await acquire

    registered = await pool.release_exclusive("stub-a")
    assert registered is second
    await registered.shutdown()
    daemon_shutdown = asyncio.create_task(pool.shutdown_all())
    try:
        await asyncio.sleep(0)
        assert not daemon_shutdown.done(), "shutdown_all returned without joining the reap"
    finally:
        finish_shutdown.set()
        await _within_ceiling(shutdown_finished.wait(), "the replaced backend reap finishing")
        await _within_ceiling(daemon_shutdown, "daemon shutdown joining the replaced backend reap")

    first.shutdown.assert_awaited_once()
    second.shutdown.assert_awaited_once()
    assert shutdown_finished.is_set()
    assert not pool._shutdown_tasks


@pytest.mark.asyncio
async def test_pooled_backend_digest_is_the_plain_poolkey_hash() -> None:
    """The shared path is unchanged: reuse depends on two connections computing
    one digest, so a pooled backend must NOT carry a per-connection suffix.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    backend = _make_mock_backend(key)

    await pool.get_or_create(key, _spawner(backend))

    assert backend.exclusive_token == ""
    assert backend.storage_digest == key.stable_hash()
    assert await pool.get_by_digest(key.stable_hash()) is backend


@pytest.mark.asyncio
async def test_cancel_between_spawn_and_registration_reaps_the_child() -> None:
    """The window where the child is reachable from nothing.

    Registration needs ``_lock``, and acquiring it yields — so a cancel landing
    between ``spawn()`` returning and the entry appearing leaves a live process
    that neither the connection teardown (which looks it up by stub_uuid) nor
    ``shutdown_all`` (which walks the maps) can find.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    backend = _make_mock_backend(key)
    backend.shutdown = AsyncMock()  # type: ignore[method-assign]

    # Hold the pool lock so the acquire parks exactly inside the window.
    await pool._lock.acquire()
    task = asyncio.create_task(
        pool.acquire_exclusive(key, "stub-a", _spawner(backend))
    )
    # Let it run up to the lock wait, then cancel it there.
    for _ in range(20):
        await asyncio.sleep(0)
        if backend.shutdown.await_count or task.done() or pool._lock.locked():
            break
    task.cancel()
    pool._lock.release()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The reap is scheduled as a task so a cancelled caller cannot skip it.
    for _ in range(50):
        await asyncio.sleep(0)
        if backend.shutdown.await_count:
            break
    backend.shutdown.assert_awaited()
    assert pool.stats()["exclusive"] == 0


@pytest.mark.asyncio
async def test_private_acquire_takes_no_reservation_to_release() -> None:
    """A private acquire leaves the digest's reservation count as it found it.

    The refcount is per digest and ``poolable`` is not a PoolKey dimension, so a
    pooled and a private connection can share one digest (an allowlist change under
    a daemon that outlives the gateway). A reserve here would inflate the pooled
    connection's eviction protection.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    digest = key.stable_hash()

    # A pooled connection is mid-handout: reserved, not yet attached.
    pool.reserve(key)
    assert pool._reserved_digests.get(digest) == 1

    await pool.acquire_exclusive(
        key, "private-stub", _spawner(_make_mock_backend(key, pid=7))
    )

    # Untouched — the private acquire neither added nor consumed a reservation.
    assert pool._reserved_digests.get(digest) == 1


@pytest.mark.asyncio
async def test_private_backends_appear_in_lifecycle_enumerators() -> None:
    """Private backends stay out of reuse and budget, but not out of the lifecycle.

    ``all_backends()`` feeds the shutdown drain and abort handler, and
    ``live_backend_identities()`` the pidfile; missing from either leaks the process.
    """
    pool = BackendPool(max_backends=10)
    key = _make_pool_key()
    private = _make_mock_backend(key, pid=4242)
    await pool.acquire_exclusive(key, "stub-a", _spawner(private))

    assert private in pool.all_backends()
    assert 4242 in [pid for pid, _ in pool.live_backend_identities()]


@pytest.mark.asyncio
async def test_concurrent_private_acquires_do_not_interleave_registrations() -> None:
    """Distinct connections arriving on the same tick each keep their own entry."""
    pool = BackendPool(max_backends=2)
    key = _make_pool_key()
    backends = [_make_mock_backend(key, pid=i) for i in range(8)]

    await asyncio.gather(*[
        pool.acquire_exclusive(key, f"stub-{i}", _spawner(b))
        for i, b in enumerate(backends)
    ])

    assert pool.stats()["exclusive"] == 8
    assert len({b.storage_digest for b in backends}) == 8


# --- connection-handler half of the reservation contract ---------------------
#
# The pool test above proves ``acquire_exclusive`` takes no reservation. This
# half proves the handler does not RELEASE one on a private connection's behalf,
# which is where the unbalanced decrement actually lived.


def _register_frame(*, poolable: bool) -> dict[str, Any]:
    return {
        "type": "register",
        "stub_uuid": "ex-stub-0001",
        "server_name": "echo-mcp",
        "agent_name": "ex-agent",
        "command_args_hash": "0" * 64,
        "effective_env_hash": "1" * 64,
        "work_dir": "/tmp",
        "binary_version": "deadbeef",
        "os_uid": 1000,
        "sandbox_mode": "standard",
        "autoapprove_set_hash": "2" * 64,
        "approval_mode": "interactive",
        "trust_all_tools": False,
        "poolable": poolable,
        "channel_id": "C_EX",
        "config_snapshot_hash": "3" * 64,
        "session_key": "dashboard:chat-EX-1",
        "session_type": "dashboard",
        "principal_id": "ex",
    }


_TOOL_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x"}}


class _FrameReader:
    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self._q = [(json.dumps(f) + "\n").encode() for f in frames]

    async def readuntil(self, sep: bytes = b"\n") -> bytes:
        if not self._q:
            raise asyncio.IncompleteReadError(b"", None)
        return self._q.pop(0)


class _NullWriter:
    def write(self, _b: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False

    def get_extra_info(self, _name: str, default: Any = None) -> Any:
        return default


class _HandlerBackend:
    supports_caller_identity = True
    control_plane = False
    quarantined = False
    exclusive_token = ""
    # What ``launch.bound_to_owner_port`` reads before each forward: a backend
    # bound to no owner port, which no announce in these tests replaces.
    pool_key = SimpleNamespace(server_name="")
    owner_port = 0

    def __init__(self) -> None:
        self._pending_requests: dict = {}

    async def attach_stub(self, _uuid: str, *, agent: str = "") -> "asyncio.Queue[bytes]":
        return asyncio.Queue()

    async def detach_stub(self, _uuid: str) -> int:
        return 0

    async def cancel_in_flight_for_stub(self, _stub_uuid: str) -> list[str]:
        return []

    async def recycle_if_idle(self) -> bool:
        return False

    async def forward_from_stub(
        self,
        _uuid: str,
        _msg: dict,
        caller: Any = None,
        tenant_nonce: str = "",
        admitted: Any = None,
    ) -> None:
        pass


class _RecordingPool:
    """Records whether the handler released a hand-out reservation."""

    dropped_servers: frozenset[str] = frozenset()

    def __init__(self) -> None:
        self.unreserved: list[Any] = []
        #: Every kwargs dict the handler passed to ``_acquire_backend``. The
        #: retreat is only observable here: it changes which backend the handler
        #: ASKS for, and the fake acquire below is what the real pool would see.
        self.acquire_kwargs: list[dict[str, Any]] = []

    def unreserve(self, key: Any) -> None:
        self.unreserved.append(key)

    async def release_exclusive(self, _stub_uuid: str) -> None:
        return None


async def _drive_handler(monkeypatch: pytest.MonkeyPatch, *, poolable: bool) -> _RecordingPool:
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import socketsec

    monkeypatch.setattr(socketsec, "PEER_IDENTITY_SUPPORTED", True)
    monkeypatch.setattr(
        socketsec, "check_peer_is_self", lambda _w: socketsec.PeerCredResult.MATCH
    )
    monkeypatch.setattr(socketsec, "socket_owner_only", lambda _path: True)

    class _NullSEL:
        def log_api_access(self, **kwargs: Any) -> None:
            pass

    pool = _RecordingPool()

    async def _fake_acquire(_pool: Any, _key: Any, _resolver: Any, **_kw: Any):
        pool.acquire_kwargs.append(dict(_kw))
        return _HandlerBackend(), True

    async def _fake_drain(_inbox: Any, _writer: Any, _stub_uuid: str = "") -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(gw, "SecurityEventLog", _NullSEL)
    monkeypatch.setattr(gw, "_acquire_backend", _fake_acquire)
    monkeypatch.setattr(gw, "_drain_inbox_to_stub", _fake_drain)

    await finished(
        gw._handle_connection(
            _FrameReader([_register_frame(poolable=poolable), _TOOL_CALL]),
            _NullWriter(),
            pool=pool,
            resolver=object(),
            socket_path=Path("/tmp/ex.sock"),
            hot_keys=None,
        ),
        "the connection handler draining its frames",
    )
    return pool


@pytest.mark.asyncio
async def test_handler_does_not_release_a_reservation_for_a_private_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decrement that would drop a pooled connection's eviction protection.

    A private connection reserved nothing, so releasing is not a harmless no-op:
    ``unreserve`` decrements the shared per-digest refcount, and a pooled
    connection with an identical PoolKey would lose its protection before its
    stub attaches.
    """
    pool = await _drive_handler(monkeypatch, poolable=False)
    assert pool.unreserved == []


@pytest.mark.asyncio
async def test_handler_still_releases_for_a_pooled_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard must not leak the other way: a pooled connection DID reserve, so
    failing to release would pin its backend against idle and LRU eviction for
    the life of the process."""
    pool = await _drive_handler(monkeypatch, poolable=True)
    assert len(pool.unreserved) == 1


def _install_hazard_sink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    command_args_hash: str = "0" * 64,
    env_hash: str = "1" * 64,
    binary_version: str = "deadbeef",
) -> None:
    """Bind a hazard sink carrying one observation for ``echo-mcp``.

    The defaults are exactly the launch fields ``_register_frame`` reports, so a
    caller that overrides one is describing a DIFFERENT program -- which is the
    whole point of the identity-checked read.
    """
    from kiro_crew.mcp_gateway import hazards

    ledger = hazards.HazardLedger(tmp_path / hazards.HAZARDS_FILENAME)
    ledger.record(
        "echo-mcp",
        hazards.HAZARD_UNROUTABLE_SERVER_REQUEST,
        hazards.launch_identity(command_args_hash, env_hash, binary_version),
    )
    monkeypatch.setattr(hazards, "_sink", ledger)


@pytest.mark.asyncio
async def test_an_observed_hazard_retreats_a_poolable_connection_to_private(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The consuming half of the ledger: an observation reaches the routing decision.

    Before this wiring, recording a hazard changed a label on the MCP page and
    nothing else -- the stub still registered ``poolable`` and still landed on a
    shared backend, so "share by default, retreat when observed" had no retreat.
    """
    _install_hazard_sink(monkeypatch, tmp_path)
    pool = await _drive_handler(monkeypatch, poolable=True)
    assert pool.acquire_kwargs, "handler never reached the acquire"
    assert pool.acquire_kwargs[0]["exclusive_stub_uuid"] == "ex-stub-0001"


@pytest.mark.asyncio
@pytest.mark.parametrize("other_hazard", [False, True])
async def test_roots_observation_retreats_only_with_another_hazard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, other_hazard: bool
) -> None:
    from kiro_crew.mcp_gateway import hazards

    ledger = hazards.HazardLedger(tmp_path / hazards.HAZARDS_FILENAME)
    identity = hazards.launch_identity("0" * 64, "1" * 64, "deadbeef")
    ledger.record("echo-mcp", hazards.HAZARD_ROOTS_REQUESTED, identity)
    if other_hazard:
        ledger.record("echo-mcp", hazards.HAZARD_UNROUTABLE_SERVER_REQUEST, identity)
    monkeypatch.setattr(hazards, "_sink", ledger)

    pool = await _drive_handler(monkeypatch, poolable=True)

    assert pool.acquire_kwargs[0]["exclusive_stub_uuid"] == ("ex-stub-0001" if other_hazard else "")
    assert len(pool.unreserved) == (0 if other_hazard else 1)
    assert hazards.HAZARD_ROOTS_REQUESTED in ledger.codes_for("echo-mcp", identity)


@pytest.mark.asyncio
async def test_a_retreated_connection_releases_no_reservation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A retreat must not decrement a reservation it never took.

    Only ``pool.get_or_create`` reserves. The refcount is per digest, so a release
    here would drop a concurrent pooled connection's eviction protection.
    """
    _install_hazard_sink(monkeypatch, tmp_path)
    pool = await _drive_handler(monkeypatch, poolable=True)
    assert pool.acquire_kwargs[0]["exclusive_stub_uuid"] == "ex-stub-0001"
    assert pool.unreserved == [], "retreat released a reservation it never took"


@pytest.mark.asyncio
async def test_a_hazard_from_another_launch_identity_does_not_retreat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An upgrade or a config edit re-earns pooling.

    The evidence described the program that was replaced, so answering with it
    would strand a server for ever on behaviour its current build never showed.
    """
    _install_hazard_sink(monkeypatch, tmp_path, binary_version="a-different-build")
    pool = await _drive_handler(monkeypatch, poolable=True)
    assert pool.acquire_kwargs[0]["exclusive_stub_uuid"] == ""


@pytest.mark.asyncio
async def test_clearing_the_record_lets_the_server_pool_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The retreat is undoable, which is what makes it safe to switch on.

    A record can come from a gateway misattribution, which no launch-identity change
    clears. Pins the round trip: retreat, clear, pool again. The clear is
    ``hazards.clear_observed`` plus a flush, as an operator does offline by
    deleting the record from ``observed-hazards.json``.
    """
    from kiro_crew.mcp_gateway import hazards

    _install_hazard_sink(monkeypatch, tmp_path)

    retreated = await _drive_handler(monkeypatch, poolable=True)
    assert retreated.acquire_kwargs[0]["exclusive_stub_uuid"] == "ex-stub-0001"

    assert hazards.clear_observed("echo-mcp") is True

    restored = await _drive_handler(monkeypatch, poolable=True)
    assert restored.acquire_kwargs[0]["exclusive_stub_uuid"] == ""


@pytest.mark.asyncio
async def test_clearing_a_server_with_nothing_recorded_reports_no_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """False is the honest answer, not an error: there was nothing to forget."""
    from kiro_crew.mcp_gateway import hazards

    _install_hazard_sink(monkeypatch, tmp_path)

    assert hazards.clear_observed("some-other-mcp") is False

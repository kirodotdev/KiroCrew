"""One lease table in use: what a path leases, counts or asks is what the kill gate asks.

With the runtime fabric on, ``runtime_ownership.table()`` is the fabric's table and
``RUNTIME_OWNERSHIP`` is main's, two objects. A product path that still reads the
constant would lease or count where ``authorize_runtime_kill`` does not look.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest
from test_chat_runtime_sharing import a_key, shared_provider, spawner
from test_session_provider_shared import KasRuntime

import kiro_crew
import kiro_crew.runtime_ownership as ro
from kiro_crew import session_cleanup_spare
from kiro_crew.notifications import resource_pressure
from kiro_crew.testing.ids import unallocatable_pids

SRC = Path(kiro_crew.__file__).resolve().parent

#: Files allowed to name the constant: the table's own modules.
_OWNERS = {"runtime_ownership.py"}

#: Product files that read ``RUNTIME_OWNERSHIP`` for good: main's chat sharing
#: preview, which runs only with the switch off, where ``table()`` is that
#: constant. With the switch on these paths go to the fabric's modules.
_OFF_ONLY = {
    "providers/chat_share.py",  # main's bytes; on is chat_share_fabric
    "session_lifecycle_parts/teardown.py",  # the ``elif holders is None`` off branch
}

#: Product files still reading ``RUNTIME_OWNERSHIP`` because their lane has not
#: landed ``table()`` on this branch. This list may only shrink.
_WAITING = {
    # The chat lane (L9) handed over without it (rework-l6b-to-l9.md).
    "dashboard/chat_turn/eager_spawn.py",
    # Done on their lanes' branches; drop at integration.
    "cron_service/service/run_kill.py",  # L7b (rf/rw-l7b)
    "metrics/chat_runtime_share.py",  # L1 (rf/rw-l1)
}


def _readers() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel in _OWNERS or rel.startswith("runtime_ownership_leases"):
            continue
        text = path.read_text(encoding="utf-8")
        if "RUNTIME_OWNERSHIP" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            named = (isinstance(node, ast.Name) and node.id == "RUNTIME_OWNERSHIP") or (
                isinstance(node, ast.Attribute) and node.attr == "RUNTIME_OWNERSHIP"
            )
            imported = isinstance(node, ast.ImportFrom) and any(
                alias.name == "RUNTIME_OWNERSHIP" for alias in node.names
            )
            if named or imported:
                found.add(rel)
                break
    return found


def test_no_product_module_reads_the_constant_but_the_waiting_list():
    assert _readers() <= _OFF_ONLY | _WAITING, sorted(_readers() - _OFF_ONLY - _WAITING)
    # Shrink-only: a file that stopped reading it leaves the list.
    assert _WAITING <= _readers(), sorted(_WAITING - _readers())
    # The off-only readers are main's lines: they still read main's table.
    assert _OFF_ONLY <= _readers(), sorted(_OFF_ONLY - _readers())


@pytest.fixture
def fabric(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    ro._reset_for_tests()
    yield ro.table()
    ro._reset_for_tests()


def _held(table, rt, key: str):
    return asyncio.run(table.acquire(a_key(), key, spawner(rt), cap=10))


def test_on_the_cleanup_and_pressure_readers_count_the_gates_leases(fabric, monkeypatch):
    (pid,) = unallocatable_pids(1)
    rt = KasRuntime(pid=pid)
    one = _held(fabric, rt, "dashboard:chat-1-1")
    two = _held(fabric, rt, "dashboard:chat-2-1")
    assert fabric is not ro.RUNTIME_OWNERSHIP
    assert ro.authorize_runtime_kill(rt, reason="t", caller="t") is False
    # What the RSS watchdog and the growth wake count is the table the gate asked.
    state = type("S", (), {"rss_max_mb": 100})()
    cleanup = type("C", (), {"state": state})()
    assert session_cleanup_spare.rss_limit_for(cleanup, pid, None) == 200
    sizes: list[dict] = []
    monkeypatch.setattr(resource_pressure, "note_session_rss", lambda got: sizes.append(dict(got)))
    resource_pressure.note_watchdog_sizes([("k", pid, object())], {pid: 5})
    assert sizes == [{}]  # a shared tree (two leases on the gate's table) is left out
    asyncio.run(fabric.release(one.lease))
    asyncio.run(fabric.release(two.lease))
    assert ro.authorize_runtime_kill(rt, reason="t", caller="t") is True


def test_on_a_shared_chat_leaving_returns_its_lease_to_the_gates_table(fabric):
    (pid,) = unallocatable_pids(1)
    rt = KasRuntime(pid=pid)
    one = _held(fabric, rt, "dashboard:chat-1-1")
    provider, _handle = shared_provider(rt, "dashboard:chat-1-1", one.lease)
    assert ro.authorize_runtime_kill(rt, reason="t", caller="t") is False
    asyncio.run(provider.shutdown())
    assert fabric.leases_on_runtime(rt) == 0


def test_off_every_path_uses_mains_table(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ro._reset_for_tests()
    try:
        (pid,) = unallocatable_pids(1)
        rt = KasRuntime(pid=pid)
        assert ro.table() is ro.RUNTIME_OWNERSHIP
        held = asyncio.run(ro.table().acquire(rt, "dashboard:chat-1-1", spawner(rt)))
        assert ro.authorize_runtime_kill(rt, reason="t", caller="t") is False
        state = type("S", (), {"rss_max_mb": 100})()
        cleanup = type("C", (), {"state": state})()
        assert session_cleanup_spare.rss_limit_for(cleanup, pid, None) == 100
        provider, _handle = shared_provider(rt, "dashboard:chat-1-1", held.lease)
        asyncio.run(provider.shutdown())
        assert ro.RUNTIME_OWNERSHIP.leases_on_runtime(rt) == 0
    finally:
        ro._reset_for_tests()

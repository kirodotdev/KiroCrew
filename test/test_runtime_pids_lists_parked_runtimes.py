"""A parked (draining) runtime is a live process and keeps a ``runtime_pids`` row.

``runtime_pids`` is the snapshot the Sessions tab's rows and its "used" total, and
the MCP footprint route, are built from. ``_companion_runtime_pids`` already counts
a parked ``_bg`` runtime (``_draining_bg_runtimes``) and a parked companion
(``_draining_subagent_runtimes``) as live, owned processes. A ``_bg`` runtime is
parked busy exactly when it was recycled for being too big, for up to
``BG_PARK_MAX_SECS``, so a row list that skips it under-reports by the whole tree.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.session_allocation import SessionAllocationService


class _FakeRuntime:
    """Stands in for AcpRuntime: only the attributes the row builder reads."""

    def __init__(self, pid: int, *, alive: bool = True) -> None:
        self._pid = pid
        self._alive = alive
        self.config_mcp_server_names = ("github",)
        self.config_mcp_servers_unnamed = 1

    @property
    def pid(self) -> int:
        return self._pid

    def is_alive(self) -> bool:
        return self._alive


def _manager():
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    return SessionManager(cfg=cfg, provider_factory=None)


def test_every_claimed_runtime_process_has_one_row() -> None:
    mgr = _manager()
    mgr._bg_runtime = _FakeRuntime(5000)  # the replacement in the slot
    mgr._draining_bg_runtimes.append(_FakeRuntime(4711))  # recycled, still draining
    mgr._draining_bg_runtimes.append(_FakeRuntime(4713))  # a second one (BG_PARKED_MAX)
    mgr._subagent_runtimes = {"dashboard:parent": _FakeRuntime(6000)}
    mgr._draining_subagent_runtimes.append(_FakeRuntime(4712))

    rows = mgr.runtime_pids()
    listed = [r["pid"] for r in rows]
    assert sorted(listed) == sorted(mgr._companion_runtime_pids())
    # Row ids on the Sessions tab are the key, so two parked at once differ.
    keys = [r["key"] for r in rows]
    assert len(keys) == len(set(keys))
    parked = [r for r in rows if r["pid"] in {4711, 4712, 4713}]
    assert len(parked) == 3
    for row in parked:
        # Not a session: no ``sid``, so the identity readers skip it.
        assert "sid" not in row
        assert row["config_mcp"] == ["github"] and row["config_mcp_more"] == 1
        assert row["owns_runtime"] is True


def test_a_parked_companion_has_one_row() -> None:
    mgr = _manager()
    mgr._draining_subagent_runtimes.append(_FakeRuntime(4712))

    assert [r["pid"] for r in mgr.runtime_pids()] == [4712]


def test_a_dead_parked_runtime_has_no_row() -> None:
    mgr = _manager()
    mgr._draining_bg_runtimes.append(_FakeRuntime(4711, alive=False))
    mgr._draining_subagent_runtimes.append(_FakeRuntime(4712, alive=False))

    assert mgr.runtime_pids() == []


def test_a_service_without_drain_lists_keeps_its_rows() -> None:
    runtime = _FakeRuntime(4711)
    service = SimpleNamespace(
        _runtime_pid=SessionAllocationService._runtime_pid,
        _deps=SimpleNamespace(logger=MagicMock(), constants=SimpleNamespace(background_agent="bg")),
        _owner=SimpleNamespace(_bg_runtime=runtime),
        _subagent_runtimes={"dashboard:chat-1": runtime},
    )
    rows: list[dict] = []
    SessionAllocationService._append_companion_runtime_rows(service, rows)  # type: ignore[arg-type]

    assert [r["key"] for r in rows] == ["Background runtime", "Subagent runtime (dashboard:chat-1)"]


@pytest.mark.asyncio
async def test_the_sessions_tab_total_counts_a_parked_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the Sessions tab's own sampler: "used" includes the parked tree."""
    from kiro_crew.dashboard import session_memory as sm

    sizes = {5000: 300.0, 4711: 1600.0}
    monkeypatch.setattr(sm.sys, "platform", "linux")
    monkeypatch.setattr(sm, "_get_rss_tree_mb", lambda pid, **kw: sizes.get(pid, 0.0))
    monkeypatch.setattr(sm, "_iter_descendant_pids", lambda pid, **kw: [pid])
    monkeypatch.setattr(sm, "process_matches", lambda pid, needles: True)
    monkeypatch.setattr(sm, "_subtree_cpu_jiffies", lambda pid, **kw: 0)
    monkeypatch.setattr(sm, "proc_child_map", lambda: {})
    monkeypatch.setattr(sm, "_get_static_system_info", lambda: {"mem_total_gb": 16.0})

    mgr = _manager()
    mgr._bg_runtime = _FakeRuntime(5000)
    mgr._draining_bg_runtimes.append(_FakeRuntime(4711))

    out = await sm.SessionMemorySampler().sample(mgr, None)

    assert out["totals"]["runtimes"] == 2  # type: ignore[index]
    assert out["totals"]["rss_mb"] == 1900.0  # type: ignore[index]

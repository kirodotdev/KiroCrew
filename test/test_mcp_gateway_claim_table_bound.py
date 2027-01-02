"""The gateway's two claim tables past their bound walk once per doubling, not per call.

``claim._SENT_CLAIMS`` and ``claim._BOUND_AGENTS`` keep every live session's entry
past ``MAX_SESSION_BINDINGS``. A pass that finds every runtime live is not run
again until the table has doubled, and that overflow is logged once per table.
Liveness is a counting stub, so no real pid lifetime decides a result.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any

import pytest

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import claim_fabric

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_LIVE, _DEAD = 1000, 1001


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every pid the tables probe; only ``_LIVE`` is alive."""
    seen: list[int] = []

    def _pid_exists(pid: int) -> bool:
        seen.append(pid)
        return pid == _LIVE

    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", _pid_exists)
    return seen


def _fill(n: int, pid: int = _LIVE, prefix: str = "tok") -> None:
    for i in range(n):
        token = f"{prefix}{i:06d}"
        claim_mod._BOUND_AGENTS[token] = (pid, None, frozenset({"kirocrew-core"}))
        claim_mod._SENT_CLAIMS[token] = {"pid": pid, "caller": {"session_key": f"k{i}"}}


def _reclaim(token: str) -> None:
    """One reclaim's two table writes, as ``_claim_and_rebind`` makes them."""
    claim_mod._remember_claim(token, claim_mod._SENT_CLAIMS[token])
    entry = claim_mod._BOUND_AGENTS.pop(token)
    claim_mod._BOUND_AGENTS[token] = entry
    claim_mod._evict_dead_bindings_over_cap()


def _overflow_lines(caplog: pytest.LogCaptureFixture, name: str) -> int:
    return sum(r.getMessage().startswith(f"{name} cache holds") for r in caplog.records)


def test_fifty_reclaims_at_1000_live_probe_each_table_once(probes: list[int]) -> None:
    _fill(1000)
    for i in range(50):
        _reclaim(f"tok{i:06d}")

    # One pass per table, not 50, and the one runtime all 1,000 share is probed once in it.
    assert len(probes) == 2
    assert len(claim_mod._SENT_CLAIMS) == len(claim_mod._BOUND_AGENTS) == 1000


def test_the_overflow_is_logged_once_per_table(
    probes: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    _fill(1000)
    with caplog.at_level(logging.WARNING, logger=claim_mod.logger.name):
        for i in range(50):
            _reclaim(f"tok{i:06d}")

    assert _overflow_lines(caplog, "agent-binding") == 1
    assert _overflow_lines(caplog, "claim") == 1


def test_a_dead_entry_waits_for_the_table_to_double_then_goes(probes: list[int]) -> None:
    _fill(1000)
    _reclaim("tok000000")  # the all-live pass; the next waits for 2,000
    claim_mod._CONFINED_BINDINGS.add("gone")
    claim_mod._SENT_CLAIMS["gone"] = {"pid": _DEAD, "caller": {"session_key": "gone"}}
    claim_mod._BOUND_AGENTS["gone"] = (_DEAD, None, frozenset())
    _reclaim("gone")
    assert "gone" in claim_mod._SENT_CLAIMS and "gone" in claim_mod._BOUND_AGENTS

    _fill(1000, prefix="new")  # 2,001 entries: past double the last pass's 1,000
    _reclaim("new000999")

    assert "gone" not in claim_mod._SENT_CLAIMS
    assert "gone" not in claim_mod._BOUND_AGENTS
    assert "gone" not in claim_mod._CONFINED_BINDINGS
    assert len(claim_mod._SENT_CLAIMS) == len(claim_mod._BOUND_AGENTS) == 2000


@pytest.mark.parametrize("size", [513, 1024, 2049])
def test_all_live_keeps_every_entry(probes: list[int], size: int) -> None:
    _fill(size)
    claim_mod._CONFINED_BINDINGS.update(claim_mod._BOUND_AGENTS)
    for i in range(0, size, max(1, size // 20)):
        _reclaim(f"tok{i:06d}")

    assert len(claim_mod._SENT_CLAIMS) == len(claim_mod._BOUND_AGENTS) == size
    assert len(claim_mod._CONFINED_BINDINGS) == size


def _today_keeps(table: dict[str, Any], pid_of: Any, cap: int) -> list[str]:
    """The kept tokens by the earlier walk: oldest gone ones dropped until at the cap."""
    kept = dict(table)
    for token, value in list(kept.items()):
        if len(kept) <= cap:
            break
        if pid_of(value) != _LIVE:
            del kept[token]
    return list(kept)


def test_a_pass_that_runs_keeps_what_the_old_walk_kept(probes: list[int]) -> None:
    for i in range(600):
        pid = _DEAD if i % 7 == 0 else _LIVE
        token = f"t{i:04d}"
        claim_mod._BOUND_AGENTS[token] = (pid, None, frozenset())
        claim_mod._SENT_CLAIMS[token] = {"pid": pid}
    cap = claim_mod.MAX_SESSION_BINDINGS
    want_claims = _today_keeps(claim_mod._SENT_CLAIMS, lambda v: v["pid"], cap)
    want_bindings = _today_keeps(claim_mod._BOUND_AGENTS, lambda v: v[0], cap)
    claim_mod._CONFINED_BINDINGS.update(claim_mod._BOUND_AGENTS)

    claim_mod._remember_claim("t0599", claim_mod._SENT_CLAIMS["t0599"])
    claim_mod._evict_dead_bindings_over_cap()

    assert list(claim_mod._SENT_CLAIMS) == want_claims  # t0599 was already newest
    assert list(claim_mod._BOUND_AGENTS) == want_bindings
    assert claim_mod._CONFINED_BINDINGS == set(want_bindings)


def test_a_pass_that_stops_at_the_cap_forgets_its_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early exit (back at the cap mid-walk) ends the overflow: the next write walks."""
    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda alive: alive)
    table: "OrderedDict[str, bool]" = OrderedDict((f"t{i:05d}", True) for i in range(1000))
    claim_fabric._drop_dead_over_cap(table, "t", lambda v: v)  # all live: the mark is 2,000
    for i in range(600):
        table[f"t{i:05d}"] = False  # 600 of them die; 400 stay live
    for i in range(1000, 2001):
        table[f"t{i:05d}"] = False  # 2,001 entries: past the mark, the walk runs
    claim_fabric._drop_dead_over_cap(table, "t", lambda v: v)
    assert len(table) == claim_mod.MAX_SESSION_BINDINGS
    assert "t" not in claim_fabric._NEXT_PASS

    table["late"] = False  # 513: a new overflow, so a dead entry goes at once
    claim_fabric._drop_dead_over_cap(table, "t", lambda v: v)
    assert len(table) == claim_mod.MAX_SESSION_BINDINGS


def test_a_walk_that_lands_on_the_cap_logs_nothing(
    probes: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    """The newest entry's drop brings the table to the cap: nothing is over, so no mark or line."""
    _fill(claim_mod.MAX_SESSION_BINDINGS)
    claim_mod._SENT_CLAIMS["last"] = {"pid": _DEAD}
    with caplog.at_level(logging.WARNING, logger=claim_mod.logger.name):
        claim_fabric._drop_dead_over_cap(claim_mod._SENT_CLAIMS, "claim", lambda v: v["pid"])

    assert len(claim_mod._SENT_CLAIMS) == claim_mod.MAX_SESSION_BINDINGS
    assert "claim" not in claim_fabric._NEXT_PASS
    assert _overflow_lines(caplog, "claim") == 0


def test_one_overflow_over_two_passes_logs_once(
    probes: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    """Growing past its mark runs a second pass in the same overflow: still one line."""
    with caplog.at_level(logging.WARNING, logger=claim_mod.logger.name):
        for i in range(1100):  # passes at 513 (mark 1,026) and at 1,027 (mark 2,054)
            claim_mod._remember_claim(f"t{i}", {"pid": _LIVE})

    assert claim_fabric._NEXT_PASS["claim"] == 2054
    assert _overflow_lines(caplog, "claim") == 1


def test_a_new_overflow_after_a_fall_under_the_cap_walks_and_logs(
    probes: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    """Forgets take the table under the cap; the next crossing is a new overflow."""
    with caplog.at_level(logging.WARNING, logger=claim_mod.logger.name):
        for i in range(600):
            claim_mod._remember_claim(f"t{i}", {"pid": _LIVE})
        for i in range(100):
            claim_mod.forget_agent_binding(f"t{i}")  # 500: under the cap
        claim_mod._remember_claim("dead", {"pid": _DEAD})  # 501, still under
        for i in range(13):
            claim_mod._remember_claim(f"u{i}", {"pid": _LIVE})  # crosses 512 again

    assert "dead" not in claim_mod._SENT_CLAIMS
    assert _overflow_lines(caplog, "claim") == 2

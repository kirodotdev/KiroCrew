"""The gateway log names the cold-start widths the queues run at after a widening.

The boot task logs ``Cold-start concurrency: cold_start_concurrency=N (auto)
runtime_spawn_concurrency=N (auto)`` once, then re-reads free memory every 60 s
(``start_gate_widening``) and, when the ``auto`` width rises, logs the new
session-start width and grows both cold-start queues. The queues' new widths must
reach the log too, or the only cold-start line a person or Bot can read names the
floors the gateway left behind.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from kiro_crew import cold_start_sizing
from kiro_crew import session_start_sizing as sss
from kiro_crew import start_gate_widening as widening


def _agent(session_start: object = "auto", **widths: object) -> SimpleNamespace:
    return SimpleNamespace(
        session_start_concurrency=session_start,
        cold_start_concurrency=widths.get("cold", "auto"),
        runtime_spawn_concurrency=widths.get("spawn", "auto"),
    )


@pytest.fixture
def host(monkeypatch):
    """A 32-core host that boots with 7.9 GB free; ``host.free_gb`` is re-read."""
    state = SimpleNamespace(cpus=32, free_gb=7.9)

    def _probe() -> sss.HostCapacity:
        return sss.HostCapacity(
            affinity_cpus=state.cpus, quota_cpus=None, cpus=state.cpus, available_gb=state.free_gb
        )

    sss._reset_for_tests()
    monkeypatch.setattr(sss, "probe_host_capacity", _probe)
    monkeypatch.setattr(sss, "_read_available_gb", lambda: state.free_gb)
    monkeypatch.setattr(cold_start_sizing, "_configured_runtime_spawn_width", None)
    yield state
    sss._reset_for_tests()


class _Sessions:
    """Stands in for the SessionManager: widens from the same agent, as it does."""

    def __init__(self, agent: object) -> None:
        self.agent = agent
        self.widened_to: list[tuple[int, int]] = []

    def widen_cold_start_queues(self) -> None:
        cold_start_sizing.configure_runtime_spawn_width(self.agent)
        self.widened_to.append(
            (
                cold_start_sizing.cached_cold_start_concurrency(self.agent),
                cold_start_sizing.configured_runtime_spawn_width() or 0,
            )
        )


def _cold_start_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == widening.logger.name and "cold_start_concurrency=" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_widening_logs_the_cold_start_widths_it_moved_the_queues_to(host, caplog):
    agent = _agent()
    # Boot: the post-bind reading (7.9 GB free) gives session-start 2, so 4 / 2.
    assert cold_start_sizing.describe_cold_start_limits(agent) == (
        "cold_start_concurrency=4 (auto) runtime_spawn_concurrency=2 (auto)"
    )
    sessions = _Sessions(agent)
    caplog.set_level(logging.INFO)

    host.free_gb = 40.0  # 40 GB free a minute later: session-start 8, so 8 / 4
    assert await widening.reread_host_and_widen(agent, sessions) is True

    assert sessions.widened_to == [(8, 4)]
    lines = _cold_start_lines(caplog)
    assert any(
        "cold_start_concurrency=8 (auto) runtime_spawn_concurrency=4 (auto)" in line
        for line in lines
    ), (
        "the queues now run at 8 / 4, but no log line names them; the last cold-start "
        f"line is still the boot one (4 / 2). Lines logged: {lines!r}"
    )


@pytest.mark.asyncio
async def test_a_re_read_that_widens_nothing_logs_no_cold_start_line(host, caplog):
    agent = _agent()
    cold_start_sizing.describe_cold_start_limits(agent)
    caplog.set_level(logging.INFO)
    host.free_gb = 7.0  # less than at boot: nothing widens
    assert await widening.reread_host_and_widen(agent, _Sessions(agent)) is False
    assert _cold_start_lines(caplog) == []


@pytest.mark.asyncio
async def test_a_widening_that_leaves_the_cold_start_widths_logs_no_cold_start_line(host, caplog):
    agent = _agent()
    cold_start_sizing.describe_cold_start_limits(agent)
    sessions = _Sessions(agent)
    caplog.set_level(logging.INFO)
    host.free_gb = 10.0  # session-start 2 -> 3, still under the 4 / 2 floors
    assert await widening.reread_host_and_widen(agent, sessions) is True
    assert sessions.widened_to == [(4, 2)]
    assert _cold_start_lines(caplog) == []


@pytest.mark.asyncio
async def test_explicit_cold_start_widths_do_not_move_and_log_no_cold_start_line(host, caplog):
    agent = _agent(cold=12, spawn=5)
    cold_start_sizing.describe_cold_start_limits(agent)
    sessions = _Sessions(agent)
    caplog.set_level(logging.INFO)
    host.free_gb = 40.0
    assert await widening.reread_host_and_widen(agent, sessions) is True
    assert sessions.widened_to == [(12, 5)]
    assert _cold_start_lines(caplog) == []

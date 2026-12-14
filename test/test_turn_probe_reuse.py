"""A message build reuses one resource reading for at most two seconds, host-wide.

Only the build's own call site (``context_turn_fabric``, the runtime fabric's
rail) reuses it; every other
caller of ``resource_status.probe`` stays fresh. The clock is the module's own
binding, replaced here, so no test sleeps.
"""

from __future__ import annotations

import pytest

from kiro_crew import context_turn_fabric as turn_fabric
from kiro_crew import resource_status
from kiro_crew.context_assembly import turn

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def clock(monkeypatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(turn_fabric, "_probe_clock", lambda: now[0])
    return now


@pytest.fixture
def probes(monkeypatch) -> list[object]:
    """Each real probe taken, as the reading it returned."""
    taken: list[object] = []

    def probe() -> object:
        taken.append(object())
        return taken[-1]

    monkeypatch.setattr(resource_status, "probe", probe)
    return taken


def test_one_reading_serves_two_seconds(clock, probes):
    first = turn_fabric._turn_probe()
    clock[0] += 1.0
    assert turn_fabric._turn_probe() is first
    clock[0] += 0.999
    assert turn_fabric._turn_probe() is first
    assert len(probes) == 1
    clock[0] += 0.002
    second = turn_fabric._turn_probe()
    assert second is not first and len(probes) == 2


def test_a_clock_that_moved_back_takes_a_new_reading(clock, probes):
    first = turn_fabric._turn_probe()
    clock[0] -= 0.5
    assert turn_fabric._turn_probe() is not first
    assert len(probes) == 2


def test_another_probe_function_is_never_served_the_old_reading(clock, probes, monkeypatch):
    first = turn_fabric._turn_probe()
    replaced = object()
    monkeypatch.setattr(resource_status, "probe", lambda: replaced)
    assert turn_fabric._turn_probe() is replaced is not first


def test_other_callers_of_probe_stay_fresh(clock, probes):
    turn_fabric._turn_probe()
    resource_status.probe()
    resource_status.probe()
    assert len(probes) == 3


def test_the_message_rails_read_through_the_reuse():
    import inspect

    rails = inspect.getsource(turn.rail_parts)
    assert "_fabric.probe()" in rails
    assert inspect.getsource(turn_fabric.Rail.probe).count("_turn_probe()") == 1


def test_with_the_fabric_off_the_rails_read_fresh_and_load_no_fabric_module(monkeypatch, probes):
    """Off, every build takes main's own fresh reading and no budget module loads."""
    import sys

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    for name in ("kiro_crew.agent_budget", "kiro_crew.budget_report"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.delitem(sys.modules, "kiro_crew.context_turn_fabric", raising=False)
    for _ in range(2):
        turn.rail_parts(
            project=None,
            context_groups=None,
            board_tags=None,
            minimal_context=False,
            folder_path=None,
            session_key=None,
            agent=None,
            request_prefix_context=None,
        )
    assert len(probes) == 2
    assert not {
        "kiro_crew.agent_budget",
        "kiro_crew.budget_report",
        "kiro_crew.context_turn_fabric",
    } & set(sys.modules)

"""The runtime-fabric switch's fixtures: off around every test, on when a test asks.

Part of ``test/conftest.py``, which imports and re-binds the name so pytest registers
the fixture as the suite conftest's own. Plain module, never collected.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _runtime_fabric_off(_floor_monkeypatch) -> None:
    """Hold the runtime fabric off around every test unless the test asks for it.

    The rootdir floor (``conftest_floor_home``) clears ``KIROCREW_RUNTIME_FABRIC`` when the process
    starts, so every fixture of any scope sees it absent. This floor keeps it so:
    the ``setenv`` records "absent" as the value to put back, and the ``delenv``
    leaves the test starting with nothing. At teardown the private floor stack
    unwinds after the public ``monkeypatch`` (``runtime_fabric_on`` sets ``1`` there
    for its own test), so whatever the test wrote, a raw ``os.environ`` write by
    ``freeze_runtime_fabric`` included, is removed and the next fixture, of any
    scope, reads off.
    """
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _floor_monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")


@pytest.fixture
def runtime_fabric_on(monkeypatch) -> None:
    """Run as a gateway started with the ``runtime_fabric`` preview on.

    The gateway freezes the preview into ``KIROCREW_RUNTIME_FABRIC`` at start
    (``edition_locks.freeze_runtime_fabric``); a suite that tests the fabric's own
    behaviour asks for this by name, and every other test runs with it off, as main.
    The host-memory lift is pinned to Linux's and macOS's answer, so a suite about a
    lifted reading means the same on a Windows runner; the Windows answer has its own
    test (``test_rf_row_14_*``). A spare is kept whatever memory the test machine has
    free; the rule that ends one has its own tests (``test_rf_row_60_*``).
    """
    from kiro_crew import limits_off, runtime_spare

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(limits_off, "HOST_MEMORY_LIFTS", True)
    monkeypatch.setattr(runtime_spare, "_memory_short", lambda: False)


@pytest.fixture
def runtime_fabric_off(request, monkeypatch) -> None:
    """Hold the switch off for one test: a case of main's in a module that turns it on
    for the rest, and in a run that forces it on (``scripts/ci_runtime_fabric_on.py``)."""
    if "runtime_fabric_on" in request.fixturenames:
        request.getfixturevalue("runtime_fabric_on")  # set up first, so off is what stays
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def reading_lands(monkeypatch):
    """A host reading taken on a thread is waited for to its end: the case is about what
    the gate does with the reading, not about one that comes late."""
    from kiro_crew import agent_budget
    from kiro_crew.testing.wait import default_timeout

    monkeypatch.setattr(agent_budget, "READING_WAIT_SECS", default_timeout())


@pytest.fixture
def drain_open(monkeypatch) -> None:
    """A stopping gatewayd's drain never runs out: only the end of its work ends it."""
    from kiro_crew.mcp_gateway import gatewayd

    monkeypatch.setattr(gatewayd, "_SHUTDOWN_DRAIN_SECS", 3600.0)  # flake-ok: never waited out


@pytest.fixture(params=["off", "on"])
def fabric_off_and_on(request) -> bool:
    """Run the test twice, off as on main and on; the value says which."""
    request.getfixturevalue(f"runtime_fabric_{request.param}")
    return request.param == "on"


@pytest.fixture
def fabric(fabric_off_and_on) -> bool:
    """``fabric_off_and_on``, by the name the switch-off suites read it under."""
    return fabric_off_and_on


@pytest.fixture
def budget_reads_planted_memory(monkeypatch) -> None:
    """Run as off a Mac, for a suite that plants the agent budget's free-memory reading.

    ``AgentBudget.limit`` never takes that reading on a Mac (``platform_compat.IS_MACOS``),
    so a planted one only means something off a Mac; on a Mac runner those suites
    would otherwise judge a width that no reading bounds.
    """
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_MACOS", False)

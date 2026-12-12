"""The autouse fixtures for this line's lifted limits and its runtime-fabric switch.

Part of ``test/conftest.py``, which imports and re-binds the name so pytest registers
the fixture as the suite conftest's own. Plain module, never collected.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _memory_guards_on(_floor_monkeypatch) -> None:
    """Run with the memory-only limits on (``limits_off.OFF_BY_DEFAULT``).

    They are lifted by default, and the suites written for them exercise them; a
    test of the default deletes ``KIROCREW_MEMORY_GUARDS`` itself.
    """
    _floor_monkeypatch.setenv("KIROCREW_MEMORY_GUARDS", "1")
    # The per-process start limits (``limits_off.START_OFF_BY_DEFAULT``) likewise.
    _floor_monkeypatch.setenv("KIROCREW_START_LIMITS", "1")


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
    """
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")


@pytest.fixture
def budget_reads_planted_memory(monkeypatch) -> None:
    """Run as off a Mac, for a suite that plants the agent budget's free-memory reading.

    ``AgentBudget.limit`` never takes that reading on a Mac (``platform_compat.IS_MACOS``),
    so a planted one only means something off a Mac; on a Mac runner those suites
    would otherwise judge a width that no reading bounds.
    """
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_MACOS", False)

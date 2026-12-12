"""Fixtures and doubles shared by ``test_dev_fleet_release_worktree.py`` and
``test_dev_fleet_release_worktree_real_git.py``.

``_default_agent_tier`` is autouse, so both modules import it by name: it resolves the
agent tier to ``standard`` for every test, and ``_set_agent_tier`` pins another one.
``_Completed`` is the ``subprocess.CompletedProcess`` stand-in that the fake git layer
and the direct real-git runners both return. A helper only one module reads stays in
that module.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.builtins.dev_fleet import release_worktree


class _Completed:
    """A stand-in for ``subprocess.CompletedProcess`` as ``_run_git`` returns it."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture(autouse=True)
def _default_agent_tier(_floor_monkeypatch):
    """Resolve the agent tier to ``standard`` by default, so the composition tests do
    not depend on the host's ``agent.sandbox`` (and skip a real config load). The two
    tier-specific tests override this with :func:`_set_agent_tier`.

    Patches through ``_floor_monkeypatch`` (D11): an autouse fixture must not use the
    shared ``monkeypatch``, which a test calling ``monkeypatch.undo()`` would lift."""
    _set_agent_tier(_floor_monkeypatch, "standard")


def _set_agent_tier(monkeypatch, tier: str) -> None:
    """Pin what :func:`release_worktree._network_tier` reads as the effective agent tier.

    ``effective_sandbox_mode`` is stubbed to identity (its governance-floor clamp is the
    sandbox layer's own contract, tested there); this fixes the *input* so the test
    exercises the threading of that tier into the network calls, which is this module's
    job."""
    monkeypatch.setattr(release_worktree.sandbox_tiers, "configured_sandbox_mode", lambda: tier)
    monkeypatch.setattr(release_worktree.sandbox_tiers, "effective_sandbox_mode", lambda m: m)

"""Per-test reset of the branch switch's busy registry (``kiro_crew.repo_checkout_guard``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _reset_checkout_guard_tracking(_floor_monkeypatch):
    """Each test gets a fresh branch-switch busy registry (repo_checkout_guard),
    so one test's tracked work or unanswered prompt never reads as running work
    in the next."""
    from kiro_crew import repo_checkout_guard

    _floor_monkeypatch.setattr(repo_checkout_guard, "_reserved", {})
    _floor_monkeypatch.setattr(repo_checkout_guard, "_tracked", {})
    _floor_monkeypatch.setattr(repo_checkout_guard, "_prompts", {})
    _floor_monkeypatch.setattr(repo_checkout_guard, "_lingering", {})
    _floor_monkeypatch.setattr(repo_checkout_guard, "_steers", set())
    _floor_monkeypatch.setattr(repo_checkout_guard, "_adapter_turns", set())
    _floor_monkeypatch.setattr(repo_checkout_guard, "_turns", set())
    _floor_monkeypatch.setattr(repo_checkout_guard, "_prompt_sessions", {})

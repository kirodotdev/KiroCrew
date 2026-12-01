"""The suite floor forgets Dev Fleet's trusted-program answers around every test.

``runtime._trusted_bin`` caches ``None`` for a program it could not find under a
patched ``platform_compat.IS_WINDOWS``, and ``runtime._GIT_TRUSTED_HELPERS`` keeps the
credential helpers read from the first ``git config`` a test answered; the floor guard
must drop both before a test and after it, or the next test on the worker inherits them.
"""

from __future__ import annotations


def test_the_floor_guard_empties_the_trusted_bin_cache_on_both_sides(monkeypatch):
    from conftest_resets_launcher import _forget_resolved_bins

    from kiro_crew.apps.builtins.dev_fleet import runtime

    monkeypatch.setattr(runtime, "_TRUSTED_BIN_CACHE", {"git": None})
    guard = _forget_resolved_bins()
    next(guard)
    assert runtime._TRUSTED_BIN_CACHE == {}

    runtime._TRUSTED_BIN_CACHE["git"] = None
    next(guard, None)  # the guard's teardown
    assert runtime._TRUSTED_BIN_CACHE == {}


def test_the_floor_guard_unloads_the_trusted_git_helpers_on_both_sides(monkeypatch):
    from conftest_resets_launcher import _forget_resolved_bins

    from kiro_crew.apps.builtins.dev_fleet import runtime

    helpers = {"GIT_CONFIG_KEY_9": "credential.helper"}
    monkeypatch.setattr(runtime, "_GIT_TRUSTED_HELPERS", helpers)
    guard = _forget_resolved_bins()
    next(guard)
    assert runtime._GIT_TRUSTED_HELPERS is None

    runtime._GIT_TRUSTED_HELPERS = helpers
    next(guard, None)  # the guard's teardown
    assert runtime._GIT_TRUSTED_HELPERS is None

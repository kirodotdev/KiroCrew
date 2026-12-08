"""The test floor clears the required-run session marks around every test.

``required_harness._SESSION_PICKS`` holds the required pick of every live session
until the provider that holds it shuts down, keyed by session key, which tests reuse.
``_reset_required_harness_session_picks`` in ``conftest_resets_required_harness.py`` is the floor's
guard for it; these tests drive the guard itself.
"""

from __future__ import annotations

import sys

from conftest_resets_required_harness import _reset_required_harness_session_picks

from kiro_crew import required_harness

KEY = "dashboard:reused"


def _pick():
    return required_harness.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), "2.0.0")


def test_a_mark_left_by_an_earlier_test_is_gone_at_setup_and_after_teardown():
    required_harness.note_session_pick(KEY, _pick(), object())
    guard = _reset_required_harness_session_picks()
    next(guard)
    assert required_harness.session_pick(KEY) is None
    required_harness.note_session_pick(KEY, _pick(), object())
    for _ in guard:
        pass
    assert not required_harness._SESSION_PICKS


def test_the_control_without_the_guard_the_mark_stays():
    required_harness.note_session_pick(KEY, _pick(), object())
    try:
        assert required_harness.session_pick(KEY) is not None
    finally:
        required_harness.forget_session_pick(KEY)


def test_the_guard_never_imports_the_module(monkeypatch):
    # A None entry makes an import in this window raise instead of building a
    # second module, and monkeypatch puts the real module back at teardown.
    monkeypatch.setitem(sys.modules, "kiro_crew.required_harness", None)
    for _ in _reset_required_harness_session_picks():
        pass
    assert sys.modules["kiro_crew.required_harness"] is None

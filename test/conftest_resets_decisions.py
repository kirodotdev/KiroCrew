"""Per-test resets of process-global ``kiro_crew.decisions`` and decision metrics state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_decision_provider_error_warnings():
    """No provider failure warned about yet: ``gate._provider_error_warned`` logs the
    first failure per point and exception class at WARNING and repeats at INFO, so a
    pair an earlier test on the same worker filled would turn this test's WARNING into
    INFO. Cleared in place, only when the module is already imported."""

    def clear():
        module = sys.modules.get("kiro_crew.decisions.gate")
        if module is not None:
            module._provider_error_warned.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_decision_model_offers():
    """No edition entry's check has answered yet: ``decision_models._offers`` keeps the
    last answer of each registered entry's check, and the gate sends nothing to an entry
    whose last answer was not "offered". An answer an earlier test on the same worker
    left would stop, or list, an entry this test registers under the same id.
    ``_started`` names the check that started last for each entry, and one left behind
    would make this test's first answer read as an older check's. Both cleared in place,
    only when the module is already imported."""

    def clear():
        module = sys.modules.get("kiro_crew.decision_models")
        if module is not None:
            module._offers.clear()
            module._started.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_telegram_approval_nonces(_floor_monkeypatch):
    from kiro_crew.telegram.dispatch import spawn_approval

    _floor_monkeypatch.setattr(spawn_approval, "ONE_TIME_NONCES", {})


@per_test_guard
def _fresh_spawn_guard_locks(_floor_monkeypatch):
    import weakref

    from kiro_crew import subagent_backend_guards

    _floor_monkeypatch.setattr(subagent_backend_guards, "_say_locks", weakref.WeakKeyDictionary())


@per_test_guard
def _reset_built_metrics_recorder():
    """End each test with no metrics recorder built.

    ``metrics.provider._recorder`` and its ``_built_consent`` stamp outlive the test
    that built them, and the decision metrics read both without building: a later
    test that turns recording on would otherwise get this test's no-op recorder,
    and its decision points would be dropped. Reset at teardown, and only when a
    recorder was built, so a test that never reached telemetry pays one lookup.
    """
    yield
    provider = sys.modules.get("kiro_crew.metrics.provider")
    if provider is not None and getattr(provider, "_recorder", None) is not None:
        provider.reset_for_testing()


@per_test_guard
def _reset_app_event_consent_counts():
    """Start and end each test with the app-event drain's consent counts at zero.

    ``consent_pins._opt_outs`` counts every recorder installed with recording off and
    every newly exporting one, and ``app_events._SEEN_OPT_OUTS`` / ``_OFF`` remember
    per folder what the drain last saw. Any provider test that installs a recorder
    moves the count, so a later drain test on the worker would read it and discard
    what it should count. Looked up, not imported, so a test that never touches
    telemetry does not load either module.
    """

    def clear():
        pins = sys.modules.get("kiro_crew.metrics.consent_pins")
        if pins is not None:
            pins.reset_for_testing()  # _opt_outs, _last_export, _last_personal, _changing
        drain = sys.modules.get("kiro_crew.metrics.app_events")
        if drain is not None:
            drain._OFF.clear()
            drain._SEEN_OPT_OUTS.clear()

    clear()
    yield
    clear()


@per_test_guard
def _reset_decision_burst_windows():
    """Start each test with no one-second decision burst window carried over.

    ``decision_calls._burst_windows`` holds the current second and its call count
    per provider kind, so a test that decides within the same second as the last
    one would otherwise start from that test's count. Looked up, not imported, so a
    test that never decides does not load the decision modules.
    """

    def clear():
        module = sys.modules.get("kiro_crew.metrics.decision_calls")
        if module is not None:
            module.reset_burst_windows()

    clear()
    yield
    clear()

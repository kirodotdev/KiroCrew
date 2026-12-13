"""Deterministic fault injection for the extracted runtime helpers."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from kiro_byo.cardinal.module_registry import owner_of
from kiro_byo.host.crew_capability_projection import CrewCapabilityProjectionMixin
from kiro_byo.runtime.tool_projection import ToolProjectionMixin
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.session.run_lease import RunLeaseMixin
from kiro_byo.session.turn_recovery import TurnRecoveryMixin


def test_helpers_have_one_implementation_and_functional_owner():
    for cls, name, path, owner in [
        (CrewCapabilityProjectionMixin, '_mcp_visible_to_agent', 'host/crew_capability_projection.py', 'Core'),
        (ToolProjectionMixin, '_deferred_tool_search_result', 'runtime/tool_projection.py', 'Tool'),
        (RunLeaseMixin, '_start_run_lease_heartbeat', 'session/run_lease.py', 'Session'),
        (TurnRecoveryMixin, '_recover_current_turn', 'session/turn_recovery.py', 'Session'),
    ]:
        assert owner_of(path) == owner
        assert getattr(TurnRunnerMixin, name) is getattr(cls, name)
        assert name not in TurnRunnerMixin.__dict__


def test_denied_agent_never_projects_or_discovers_tools():
    s = SimpleNamespace(agent=SimpleNamespace(denies_all_tools=True))
    assert TurnRunnerMixin._active_tools_for_turn(s) == []
    result, wait, count = ToolProjectionMixin()._deferred_tool_search_result(s, {'query': 'shell'})
    assert 'zero tools' in result and wait == count == 0


def test_missing_lease_fails_closed(monkeypatch):
    from kiro_byo.session import run_lease
    monkeypatch.setattr(run_lease, 'RUN_LEASE_HEARTBEAT_SECONDS', 0)
    h = RunLeaseMixin(); h.trace = Mock()
    store = Mock(); store.renew_lease.return_value = None
    h._durable_run_store = Mock(return_value=store)
    s = SimpleNamespace()
    h._start_run_lease_heartbeat(s, 'r', 'owner')
    try:
        s.active_run_lease_thread.join(1)
        assert not s.active_run_lease_thread.is_alive()
        assert s.active_run_lease_lost is True
        store.renew_lease.assert_called_once_with('r', owner_token='owner', lease_ttl=120.0)
    finally:
        h._stop_run_lease_heartbeat(s)


def test_stale_lease_failure_does_not_poison_successor(monkeypatch):
    from kiro_byo.session import run_lease
    monkeypatch.setattr(run_lease, 'RUN_LEASE_HEARTBEAT_SECONDS', 0)
    entered, release = Event(), Event()
    h = RunLeaseMixin(); h.trace = Mock()
    def renew(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return None
    h._durable_run_store = Mock(return_value=SimpleNamespace(renew_lease=renew))
    s = SimpleNamespace(); h._start_run_lease_heartbeat(s, 'old', 'old-owner')
    old = s.active_run_lease_thread
    try:
        assert entered.wait(1)
        h._stop_run_lease_heartbeat(s)
        s.active_run_lease_stop = Event()
        s.active_run_lease_lost = False
        release.set(); old.join(1)
        assert not old.is_alive()
        assert s.active_run_lease_lost is False
        h.trace.assert_not_called()
    finally:
        release.set(); old.join(1)
        h._stop_run_lease_heartbeat(s)


def test_admission_and_tool_policy_have_one_owner():
    from kiro_byo.session.prompt_admission import PromptAdmissionMixin
    from kiro_byo.runtime.tool_effect_policy import ToolEffectPolicyMixin
    assert owner_of('session/prompt_admission.py') == 'Session'
    assert owner_of('runtime/tool_effect_policy.py') == 'Tool'
    for cls, names in [(PromptAdmissionMixin, ('_handle_prompt_request',)),
                       (ToolEffectPolicyMixin, ('_tool_interrupt_reason', '_pre_dispatch_tool_interrupt',
                                                '_tool_effect_class', '_relay_gathering_tool'))]:
        for name in names:
            assert name not in TurnRunnerMixin.__dict__
            assert getattr(TurnRunnerMixin, name) is getattr(cls, name)


def test_effect_policy_never_trusts_external_readonly_hint():
    from kiro_byo.runtime.tool_effect_policy import ToolEffectPolicyMixin, SAFE_TOOL_EFFECTS
    h = ToolEffectPolicyMixin()
    s = SimpleNamespace(native=None, mcp=SimpleNamespace(annotations={'readOnlyHint': True}))
    assert h._tool_effect_class(s, 'third_party_write') == 'unknown_write'
    assert h._tool_effect_class(s, 'third_party_write') not in SAFE_TOOL_EFFECTS
    assert not h._relay_gathering_tool(s, 'third_party_write')


def test_effect_policy_blocks_post_approval_cancel_and_steer():
    from kiro_byo.runtime.tool_effect_policy import ToolEffectPolicyMixin
    h = ToolEffectPolicyMixin()
    h._emit_tool_status = Mock()
    h._runtime_event = Mock()
    s = SimpleNamespace(cancel_event=Event(), steer_event=Event())
    assert h._pre_dispatch_tool_interrupt(s, 'call', 'write', kind='native') == ('', '')
    h._emit_tool_status.assert_not_called()
    s.steer_event.set()
    _, outcome = h._pre_dispatch_tool_interrupt(s, 'call', 'write', kind='native')
    assert outcome == 'steered'
    s.cancel_event.set()
    _, outcome = h._pre_dispatch_tool_interrupt(s, 'call', 'write', kind='native')
    assert outcome == 'cancelled'  # cancellation wins even if both are set
    assert h._emit_tool_status.call_count == 2
    assert h._runtime_event.call_args.kwargs['data']['reason'] == 'cancelled'

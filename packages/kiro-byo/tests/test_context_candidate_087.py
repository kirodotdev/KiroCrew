"""Offline context regressions. No live provider or Crew calls."""
from types import SimpleNamespace

from kiro_byo.cardinal.context_budget import project_context
from kiro_byo.runtime.provider_round_invocation import ProviderInvocationMixin
from kiro_byo.providers.base import UsageInfo


def test_recent_full_tool_result_is_retained_when_it_fits():
    rows = [
        {'role': 'user', 'content': 'obsolete ' * 5000},
        {'role': 'user', 'content': 'read source'},
        {'role': 'assistant', 'content': 'reading'},
        {'role': 'tool', 'content': 'x' * 6000},
        {'role': 'user', 'content': 'continue'},
    ]
    result = project_context(rows, [], context_window=3500, max_output_tokens=200, active_from=4)
    assert result.messages == rows[1:]
    assert result.clipped_tools == 0
    assert result.after <= result.input_budget


def test_only_lead_round_updates_host_meter():
    class Harness(ProviderInvocationMixin):
        def __init__(self): self.updates = []
        def emit_usage_update(self, session_id, **kwargs): self.updates.append((session_id, kwargs))
    h = Harness()
    session = SimpleNamespace(session_id='main')
    usage = UsageInfo(input_tokens=100, output_tokens=20)
    h._publish_round_context_usage(session, 'lead', SimpleNamespace(context_window=1000000), usage)
    h._publish_round_context_usage(session, 'worker', SimpleNamespace(context_window=128000), usage)
    h._publish_round_context_usage(session, 'reviewer', SimpleNamespace(context_window=64000), usage)
    h._publish_round_context_usage(session, 'lead', SimpleNamespace(context_window=None), usage)
    h._publish_round_context_usage(session, 'lead', SimpleNamespace(context_window=128000), UsageInfo())
    assert h.updates == [('main', {'used': 120, 'size': 1000000})]

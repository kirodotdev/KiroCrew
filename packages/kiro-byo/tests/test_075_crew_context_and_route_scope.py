"""KiroCrew rc.5 context boundary regression (synthetic, no Windows/API)."""
from types import SimpleNamespace

from kiro_byo.acp.acp_content import prompt_message
from kiro_byo.cardinal.context_budget import project_context
from kiro_byo.host.crew_context_probe import crew_section_flags
from kiro_byo.host.crew_turn_context import (
    prime_crew_subagent_intents, wants_crew_artifact_tools,
    wants_crew_subagent_delegation, crew_browser_action_requested,
)
from kiro_byo.cardinal.mode_router import _routing_user_text, build_signals, infer_tools_required


ENVELOPE = (
    "[SESSION CONTEXT — background reference only, NOT a task to act on.]\n"
    "[USER PROFILE]\nI like Python automation.\n"
    "[Memory — relevant]\n曾经要求通过浏览器打开网页并修改文件和并行执行任务。\n"
    "[Skills:]\nSkill: browser and document actions.\n"
    "[END OF SESSION CONTEXT]\n\n"
    "[CURRENT USER REQUEST — respond to this]\n你好"
)


def test_official_rc5_request_marker_separates_hints_without_dropping_wire_context():
    task, wrapped = _routing_user_text(ENVELOPE)
    assert wrapped and task == "你好"
    # ACP/user content MUST keep the full Crew-owned context.
    projected, image = prompt_message({"prompt": [{"type": "text", "text": ENVELOPE}]})
    assert not image and projected["content"] == ENVELOPE
    assert len(projected["content"]) > len(task)


def test_router_uses_request_shape_not_memory_but_budgets_full_wire_bytes():
    signals = build_signals(ENVELOPE, [], has_image=False,
                            tools_required=False, tools_available=True)
    clean = build_signals("你好", [], has_image=False,
                          tools_required=False, tools_available=True)
    assert signals.code_task == clean.code_task is False
    assert signals.task_intents == clean.task_intents
    assert signals.prompt_chars == 2
    assert signals.estimated_input_tokens > clean.estimated_input_tokens


def test_tool_and_crew_host_hints_are_scoped_to_actual_user_task():
    task, _ = _routing_user_text(ENVELOPE)
    assert infer_tools_required(task, tools=[], history=[]) is False
    assert not wants_crew_subagent_delegation(task)
    assert not wants_crew_artifact_tools(task)
    assert not crew_browser_action_requested(task)
    session = SimpleNamespace(crew_subagent_tools_requested=True,
                              crew_subagent_status_requested=True)
    prime_crew_subagent_intents(session, task)
    assert session.crew_subagent_tools_requested is False
    assert session.crew_subagent_status_requested is False
    # Without this fix, an irrelevant memory/Skill could set these hints.
    assert crew_browser_action_requested(ENVELOPE)


def test_unwrapped_requests_keep_existing_routing_semantics():
    text = "打开浏览器，访问网页并检查内容"
    assert _routing_user_text(text) == (text, False)
    assert crew_browser_action_requested(text)
    assert infer_tools_required(text, tools=(), history=())


def test_rc5_ascii_fallback_marker_is_understood():
    ascii_prompt = ENVELOPE.replace("[CURRENT USER REQUEST —", "[CURRENT USER REQUEST --")
    assert _routing_user_text(ascii_prompt) == ("你好", True)


def test_budget_prefers_small_existing_crew_envelope_over_old_tool_chatter():
    messages = [
        {"role": "system", "content": "Agent host system rules"},
        {"role": "user", "content": ENVELOPE},
        {"role": "assistant", "content": "ordinary earlier reply " * 40},
        {"role": "user", "content": "irrelevant filler " * 200},
        {"role": "assistant", "content": "reply " * 200},
        {"role": "user", "content": "目前的任务是什么？"},
    ]
    kwargs = dict(context_window=1250, max_output_tokens=160,
                  active_from=len(messages) - 1)
    legacy = project_context(messages, [], **kwargs)
    guarded = project_context(messages, [], retain_crew_session_context=True, **kwargs)
    assert "[USER PROFILE]" not in str(legacy.messages)
    assert "[USER PROFILE]" in str(guarded.messages)
    assert guarded.messages[-1]["content"] == "目前的任务是什么？"
    assert guarded.messages[1]["role"] == "user"  # no privilege promotion


def test_giant_crew_envelope_does_not_starve_active_turn():
    giant = ENVELOPE + ("context " * 5000)
    messages = [{"role": "user", "content": giant},
                {"role": "user", "content": "现在回答我"}]
    got = project_context(messages, [], context_window=1100, max_output_tokens=200,
                          active_from=1, retain_crew_session_context=True)
    assert len(got.messages) == 1
    assert got.messages[0]["content"] == "现在回答我"


def test_crew_marker_probe_never_returns_profile_content_or_identity():
    before = crew_section_flags([{"role": "system", "content": "[USER PROFILE] private"}])
    assert not any(before.values())
    flags = crew_section_flags([{"role": "user", "content": ENVELOPE}])
    assert flags["user_profile"] and flags["memory"] and flags["skills"]
    assert flags["session_context"]
    assert all(isinstance(v, bool) for v in flags.values())
    assert "I like Python" not in str(flags)


def test_prompt_routing_preparation_scopes_host_helper_hints_only():
    from kiro_byo.cardinal.prompt_routing import PromptRoutingMixin
    class Harness(PromptRoutingMixin):
        def __init__(self):
            self.calls = {}
        def _prepare_crew_browser_for_turn(self, session, text):
            self.calls['browser'] = text
        def _sync_host_capabilities(self, session):
            pass
        def _ensure_selection_truth(self, session, config):
            return {"id": "concrete", "kind": "concrete", "source": "test"}
        def _type_for_selection(self, config, selection):
            return None
        def _apply_reasoning_language_policy(self, session, pref, text):
            self.calls['language'] = text
        def _select_concrete_prompt_route(self, req_id, session_id, session, config, text, truth):
            self.calls['provider_prompt'] = text
            return SimpleNamespace(provider=SimpleNamespace(product_id="api"), marker="prepared")
    fake = Harness()
    assert fake._prepare_prompt_routing(
        1, 'sid', SimpleNamespace(model='fixed'), SimpleNamespace(
            response_language='auto', ui_language='auto', reasoning_language='auto'),
        ENVELOPE, False,
    ).marker == 'prepared'
    assert fake.calls == {
        'browser': '你好', 'language': '你好',
        'provider_prompt': ENVELOPE,
    }


def test_rc5_candidate_is_not_whitelisted_or_declared_windows_certified():
    import json
    from pathlib import Path
    compat = json.loads((Path(__file__).resolve().parents[1] /
        'integration/kiro_crew/current/compatibility.json').read_text())
    assert compat['min_version'] == '0.15.0-rc.6'
    assert '0.13.0-rc.5' not in compat['verified_versions']
    assert 'No exact-version whitelist' in compat['candidate_policy']


def test_provider_projection_records_memory_delivery_without_exposing_body():
    from kiro_byo.runtime.provider_round_invocation import ProviderInvocationMixin
    class FakeRound(ProviderInvocationMixin):
        def __init__(self): self.events = []
        def _runtime_event(self, name, session, data): self.events.append((name, data))
    fake = FakeRound()
    model = SimpleNamespace(context_window=50000, max_output_tokens=1000)
    session = object()
    memory = [{"role": "user", "content": ENVELOPE}]
    result = fake._fit_provider_context(session, memory, [], model, 0)
    assert result == memory
    name, details = fake.events[0]
    assert name == 'context.crew_delivery'
    assert details['memory_delivery'] == 'observed_in_provider_input'
    assert details['raw_text_recorded'] is False
    assert 'I like Python automation' not in str(details)
    fake.events.clear()
    result = fake._fit_provider_context(session, [{"role": "user", "content": "我是谁"}], [], model, 0)
    assert result[0]['content'] == '我是谁'
    assert fake.events[0][1]['memory_delivery'] == 'not_observed_in_acp_transcript'


def test_missing_crew_profile_after_budget_is_marked_not_implicitly_trusted():
    from kiro_byo.runtime.provider_round_invocation import ProviderInvocationMixin
    class FakeRound(ProviderInvocationMixin):
        def __init__(self): self.events = []
        def _runtime_event(self, name, session, data): self.events.append((name, data))
    fake = FakeRound()
    model = SimpleNamespace(context_window=1100, max_output_tokens=200)
    session = object()
    giant = ENVELOPE + ('context ' * 5000)
    messages = [{"role": "user", "content": giant}, {"role": "user", "content": "现在回答我"}]
    got = fake._fit_provider_context(session, messages, [], model, 1)
    assert len(got) == 1
    assert fake.events[0][1]['memory_delivery'] == 'absent_after_context_budget'
    assert fake.events[0][1]['missing_after_budget']


def test_memory_context_hint_is_conditional_and_never_grants_recall():
    from kiro_byo.acp.acp_server import AcpServer
    provider = SimpleNamespace(name='Provider')
    model = SimpleNamespace(name='Model', model_id='test')
    baseline = AcpServer._runtime_system_message(provider, model)['content']
    guided = AcpServer._runtime_system_message(provider, model, crew_memory_reference=True)['content']
    assert 'check the existing Crew profile/memory' not in baseline
    assert 'check the existing Crew profile/memory' in guided
    assert 'host-supplied tools with Crew permission' in guided
    assert 'allow without approval' not in guided


def test_context_fit_does_not_rescan_identical_projection(monkeypatch):
    from kiro_byo.runtime import provider_round_invocation as invocation
    calls = []
    original = invocation.crew_section_flags
    def counted(messages):
        calls.append(messages)
        return original(messages)
    monkeypatch.setattr(invocation, 'crew_section_flags', counted)
    class Harness(invocation.ProviderInvocationMixin):
        def _runtime_event(self, name, session, data):
            self.data = data
    harness = Harness()
    messages = [{'role': 'user', 'content': ENVELOPE}]
    assert harness._fit_provider_context(None, messages, [], SimpleNamespace(
        context_window=50000, max_output_tokens=1000), 0) is messages
    assert len(calls) == 1
    assert harness.data['observed'] == harness.data['sent_to_provider_projection']
    assert harness.data['observed'] is not harness.data['sent_to_provider_projection']


def test_context_budget_reuses_unmodified_row_costs(monkeypatch):
    from kiro_byo.cardinal import context_budget as budget
    rows = [{'role': 'system', 'content': 'instructions'},
            {'role': 'user', 'content': 'old ' * 2000},
            {'role': 'user', 'content': 'recent'},
            {'role': 'assistant', 'content': 'reply'},
            {'role': 'user', 'content': 'current'}]
    calls = {id(row): 0 for row in rows}
    original = budget._token_estimate
    def counted(value):
        if id(value) in calls:
            calls[id(value)] += 1
        return original(value)
    monkeypatch.setattr(budget, '_token_estimate', counted)
    projection = budget.project_context(rows, [], context_window=300,
                                        max_output_tokens=40, active_from=4)
    assert projection.messages == [rows[0], *rows[2:]]
    assert projection.omitted == 1
    assert list(calls.values()) == [1] * len(rows)


def test_marker_probe_avoids_line_allocation_for_unrelated_text():
    class NoSplit(str):
        def splitlines(self, *args, **kwargs):
            raise AssertionError('no memory prefix can occur in this chunk')
    flags = crew_section_flags([{'role': 'user', 'content': NoSplit('ordinary text\n' * 1000)}])
    assert not any(flags.values())


def test_context_cost_recomputed_for_clipped_and_stateless_rows():
    from kiro_byo.cardinal.context_budget import _token_estimate
    rows = [
        {'role': 'user', 'content': 'old'},
        {'role': 'assistant', 'content': '', '_kiro_provider_context': {
            'data': {'response_id': 'a' * 6000, 'signed': 'keep'}}},
        {'role': 'tool', 'content': 'x' * 12000},
        {'role': 'user', 'content': 'current'},
    ]
    got = project_context(rows, [], context_window=2300, max_output_tokens=100, active_from=3)
    assert got.clipped_tools == 1 and got.omitted == 0
    assert got.after == 16 + _token_estimate([]) + sum(8 + _token_estimate(row) for row in got.messages)
    assert got.after <= got.input_budget
    assert got.messages[1]['_kiro_provider_context']['data'] == {'signed': 'keep'}
    assert 'response_id' in rows[1]['_kiro_provider_context']['data']
    assert len(rows[2]['content']) == 12000


def test_memory_marker_preserves_line_boundary_and_multimodal_semantics():
    for separator in ('\n', '\r', '\r\n', '\x85', '\u2028', '\u2029', '\x1c'):
        content = [{'type': 'text', 'text': 'text' + separator + '[Memory — fact]'},
                   {'type': 'image_url', 'image_url': {'url': '[Skills:]'}}]
        flags = crew_section_flags([{'role': 'user', 'content': content}])
        assert flags['memory'] and not flags['skills']
    for text in ('prefix [Memory — fact]', '[Memory tools]', '[Memory activity index x]'):
        assert not crew_section_flags([{'role': 'user', 'content': text}])['memory']


def test_incomplete_widget_is_not_prior_artifact_evidence():
    from kiro_byo.host.crew_turn_context import has_recent_crew_widget
    for text in ['<mcwidget title="broken">partial', '<mcwidgetish>not a widget</mcwidgetish>',
                 'Example: `<mcwidget>`']:
        assert not has_recent_crew_widget([{'role': 'assistant', 'content': text}])
    assert has_recent_crew_widget([{'role': 'assistant', 'content': '<mcwidget title="ok"><p>Hello</p></mcwidget>'}])
    assert not has_recent_crew_widget([{'role': 'tool', 'content': '<mcwidget><p>Hello</p></mcwidget>'}])


def test_explanation_only_does_not_preload_artifact_tools():
    from kiro_byo.host.crew_turn_context import extend_crew_context
    session = SimpleNamespace(messages=[{'role': 'assistant', 'content': '<mcwidget title="ok">data</mcwidget>'}])
    text = '解释一下之前的 widget 如何修改，不需要生成界面'
    context = extend_crew_context('', session, SimpleNamespace(), None, text, lambda *_: True)
    assert not session.crew_artifact_tools_requested
    assert 'Crew artifact request:' not in context


def test_widget_guidance_uses_host_auto_registration_and_user_confirmation():
    from kiro_byo.host.crew_turn_context import crew_turn_context
    context = crew_turn_context(user_text='制作一个交互式计算器', verified_tool_names=['mcp__kirocrew-core__artifact_save'])
    assert 'auto-register' in context
    assert 'do not duplicate' in context
    assert 'prefills' in context and 'never auto-submits' in context

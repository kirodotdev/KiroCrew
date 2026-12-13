"""Regression for model-scoped seven-Type reasoning and post-seal ACP errors.

These are isolated contract tests, not claims about a live Provider/Windows Crew.
"""
import time
from types import SimpleNamespace

from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.cardinal.reasoning_control import ReasoningInvocation, resolve_effort_level, resolve_thinking_mode, transport_effort_level
from kiro_byo.cardinal.reasoning_options import ReasoningOptionsMixin
from kiro_byo.protocol import EFFORT_CONFIG_ID
from kiro_byo.models.model_intelligence import normalize_reasoning_capability, model_reasoning_fields, resolve_manual_capabilities
from kiro_byo.providers.openai_compatible import _body as openai_body
from kiro_byo.runtime import provider_loop_terminal as terminal


def model(name, supported, levels=(), requires=None, preference='auto', can_disable=None,
          default=''):
    return ModelSpec('fixture', 'Fixture', name, name, reasoning_supported=supported,
                     reasoning_can_disable=can_disable,
                     thinking_preference=preference,
                     effort_supported_levels=levels, effort_requires_thinking=requires,
                     effort_default_level=default)


def test_effort_levels_come_from_declared_fields_not_model_name():
    """Block 3: Crew's effort control reads the drawer's declared vocabulary.

    Crew's own effort name-heuristic (``kiro_crew.effort.model_supports_effort``)
    keys on substrings like 'opus'/'gpt'. BYO must never let a model NAME decide:
    a model named to trip that heuristic but declaring NO levels exposes no
    selector, and a model with an unrecognised name but declared levels does.
    """
    # Name would pass Crew's heuristic, but the drawer declares no levels.
    name_looks_capable = model('claude-opus-5', True, (), can_disable=True)
    assert name_looks_capable.selectable_effort_levels == ()
    assert ReasoningOptionsMixin._effort_config(name_looks_capable, '') is None

    # Name a heuristic would never recognise, but the drawer declares levels.
    name_looks_plain = model('zhipu-glm-4.6', True, ('low', 'medium', 'high'), can_disable=True)
    assert name_looks_plain.selectable_effort_levels == ('low', 'medium', 'high')
    cfg = ReasoningOptionsMixin._effort_config(name_looks_plain, '')
    assert cfg is not None
    assert cfg['id'] == EFFORT_CONFIG_ID
    assert [row['value'] for row in cfg['options']] == ['low', 'medium', 'high']


def test_drawer_default_level_drives_effort_default_and_current_value():
    """Block 3: editing the drawer's default档位 changes the effort default live.

    The effort control's default comes from ``effort_default_level``, a declared
    drawer field. Changing it (the user hand-edits the drawer) changes both
    ``_effort_default`` and the currentValue a fresh/normalized session shows,
    with no model-name rule in between.
    """
    low_default = model('m', True, ('low', 'medium', 'high'), can_disable=True, default='low')
    high_default = model('m', True, ('low', 'medium', 'high'), can_disable=True, default='high')
    assert ReasoningOptionsMixin._effort_default(low_default) == 'low'
    assert ReasoningOptionsMixin._effort_default(high_default) == 'high'

    # A session that has not had the user pin effort adopts the declared default
    # for whichever model the drawer now describes.
    session = SimpleNamespace(effort='', thinking_mode='', effort_user_set=False,
                              thinking_user_set=False)
    ReasoningOptionsMixin._normalize_session_reasoning(session, high_default)
    assert session.effort == 'high'
    assert ReasoningOptionsMixin._effort_config(high_default, session.effort)['currentValue'] == 'high'

    # Hand-edit the drawer default to 'low': the next normalize follows it.
    session.effort = ''
    session.effort_user_set = False
    ReasoningOptionsMixin._normalize_session_reasoning(session, low_default)
    assert session.effort == 'low'
    assert ReasoningOptionsMixin._effort_config(low_default, session.effort)['currentValue'] == 'low'


def test_C_no_thinking_control_still_has_three_effort_levels():
    c = model('C', False, ('low', 'medium', 'high'))
    assert c.selectable_effort_levels == ('low', 'medium', 'high')
    assert ReasoningOptionsMixin._thinking_choices(c) == ()
    assert [row['value'] for row in ReasoningOptionsMixin._effort_config(c, '')['options']] == ['low', 'medium', 'high']
    assert resolve_thinking_mode(c, 'auto', 'on') == 'off'
    assert resolve_effort_level(c, strategy='adaptive_per_call',
                                context=ReasoningInvocation(complexity=0.7), effective_thinking='off') in c.selectable_effort_levels
    assert transport_effort_level(c, 'off', 'medium') == 'medium'


def test_D_dependent_off_suppresses_effort_but_independent_off_keeps_it():
    dependent = model('D', True, ('minimal','low','medium','high','max'), True, 'off', True)
    independent = model('D2', True, ('minimal','low','medium','high','max'), False, 'off', True)
    for m, expected in ((dependent,''),(independent,'high')):
        assert resolve_thinking_mode(m, m.thinking_preference, 'on') == 'off'
        assert resolve_effort_level(m, strategy='highest', effective_thinking='off') == ('' if not expected else 'max')
        assert transport_effort_level(m, 'off','high') == expected


def test_model_capability_json_keeps_independent_effort_without_thinking():
    normalized = normalize_reasoning_capability(raw_reasoning={
        'thinking': {'supported': False}, 'effort': {'levels': ['low', 'medium', 'high']}})
    fields = model_reasoning_fields(normalized)
    assert fields['reasoning_supported'] is False
    assert fields['effort_requires_thinking'] is False
    assert fields['effort_supported_levels'] == ('low','medium','high')


def test_manual_thinking_off_and_independent_effort_are_not_contradictory():
    baseline = {'reasoning': normalize_reasoning_capability(raw_reasoning={})}
    effective, _ = resolve_manual_capabilities(baseline, ['agent_chat'], {
        'reasoning_supported': False,
        'effort_supported_levels': ['low','medium','high'],
    })
    assert effective['reasoning']['thinking']['supported'] is False
    assert effective['reasoning']['effort']['levels'] == ['low','medium','high']


def test_openai_shaped_independent_effort_encodes_without_forcing_thinking():
    c = model('C', False, ('low','medium','high'))
    provider = ProviderSpec(id='test', name='test', type='openai-compatible', base_url='https://example.invalid', api_key='fixture', models=())
    body = openai_body(provider, 'C', [{'role':'user','content':'test'}], model=c,
                       thinking_mode='off', reasoning_effort=transport_effort_level(c,'off','high'))
    assert body['reasoning_effort'] == 'high'
    assert 'thinking' not in body


def test_post_seal_optional_telemetry_valueerror_never_breaks_acp_completion(monkeypatch):
    monkeypatch.setattr(terminal, 'settle_turn_affinity', lambda *a, **k: None)
    monkeypatch.setattr(terminal, 'append_lifecycle', lambda *a, **k: None)
    monkeypatch.setattr(terminal, 'build_turn_telemetry', lambda *a, **k: (_ for _ in ()).throw(ValueError('synthetic projection failure')))

    class Harness(terminal.ProviderLoopTerminalMixin):
        def __init__(self):
            self.logs=[]
        def _finish_durable_run(self,*a,**k): return True
        def _finalize_agent_plan(self,*a,**k): pass
        def _runtime_event(self,*a,**k): pass
        def _persist_session(self,*a,**k): return True
        def _reasoning_summary(self,*a): return ''
        def trace(self,s): self.logs.append(s)

    session=SimpleNamespace(session_id='s',model='type',active_turn_id='s:1')
    state=SimpleNamespace(telemetry_recorded=False,served_provider_id='p',served_model_id='m',
                          side_effect_risk_seen=False,provider=SimpleNamespace(id='p'),
                          model=SimpleNamespace(model_id='m'),tool_calls_total=0,provider_rounds_total=1,
                          turn_trace_id='t',turn_run_id='r',execution_guard=SimpleNamespace(tool_calls_seen=0),
                          execution_guard_halted=False,execution_guard_reason='',
                          first_visible_at=None)
    h=Harness()
    assert h._record_provider_turn_telemetry(session,state,outcome='success',t_prompt=time.perf_counter()) is True
    assert state.terminal_record_committed is True
    assert h.logs


def test_seven_type_selects_per_concrete_model_not_session_global_thinking():
    """A routed Type delegates independently at every provider invocation."""
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin

    # A is user-locked off; B/D locked on; C has effort but no Thinking;
    # E is always on and has no effort. No global Type control is invented.
    pool = (
        model('A', True, ('low','medium','high'), True, 'off', True),
        model('B', True, (), None, 'on', True),
        model('C', False, ('low','medium','high'), False, 'auto', None),
        model('D', True, ('minimal','low','medium','high','max'), True, 'on', True),
        model('E', True, (), None, 'auto', False),
    )
    type_session = SimpleNamespace(model='kiro-byo-type:tiga:multi', effort='', effort_user_set=False)
    profile = SimpleNamespace(thinking='prefer_on', effort='highest')
    signals = SimpleNamespace(complexity=.9, code_task=True, tools_expected=True, has_image=False)
    actual = [TurnRunnerMixin._resolve_invocation_reasoning_impl(
        m, type_session, profile, signals, stage='analysis') for m in pool]
    assert actual == [
        ('off',''), ('on',''), ('off','high'), ('on','max'), ('on','')
    ]


def test_manual_independent_effort_is_model_scoped_and_explicit():
    baseline = {'reasoning': normalize_reasoning_capability(raw_reasoning={
        'thinking': {'supported': True, 'can_disable': True},
        'effort': {'levels': ['low','medium','high']},
    })}
    effective, _ = resolve_manual_capabilities(baseline, ['agent_chat'], {
        'effort_requires_thinking': False,
    })
    assert effective['reasoning']['effort']['requires_thinking'] is False
    assert model_reasoning_fields(effective['reasoning'])['effort_requires_thinking'] is False


def test_postseal_graph_projection_failure_marks_join_unconfirmed(monkeypatch):
    monkeypatch.setattr(terminal, 'settle_turn_affinity', lambda *a, **k: None)
    monkeypatch.setattr(terminal, 'append_lifecycle', lambda *a, **k: None)
    monkeypatch.setattr(terminal, 'build_turn_telemetry', lambda *a, **k: SimpleNamespace())

    class Harness(terminal.ProviderLoopTerminalMixin):
        def __init__(self):
            self.telemetry=SimpleNamespace(record=lambda turn: None)
            self.logs=[]
        def _finish_durable_run(self,*a,**k): return True
        def _finalize_agent_plan(self,*a,**k): raise ValueError('bad graph projection')
        def _runtime_event(self,*a,**k): pass
        def _persist_session(self,*a,**k): return True
        def _reasoning_summary(self,*a): return ''
        def trace(self,s): self.logs.append(s)

    session=SimpleNamespace(session_id='s', model='type', active_turn_id='s:1', active_agent_join_status='completed')
    state=SimpleNamespace(telemetry_recorded=False,served_provider_id='p',served_model_id='m',
                          side_effect_risk_seen=False,provider=SimpleNamespace(id='p'),
                          model=SimpleNamespace(model_id='m'),tool_calls_total=0,provider_rounds_total=1,
                          turn_trace_id='t',turn_run_id='r',execution_guard=SimpleNamespace(tool_calls_seen=0),
                          execution_guard_halted=False,execution_guard_reason='',
                          first_visible_at=None)
    h=Harness()
    assert h._record_provider_turn_telemetry(session,state,outcome='success',t_prompt=time.perf_counter()) is True
    assert session.active_agent_join_status=='not_observed'
    assert any('stage=agent_plan' in s for s in h.logs)


def test_independent_effort_native_encoders_have_no_synthetic_thinking_toggle():
    from kiro_byo.providers import qwen_chat, zhipu_chat, moonshot_chat, responses_api, gemini_interactions
    c = model('C', False, ('low','medium','high'))
    provider = ProviderSpec(id='test', name='test', type='openai-compatible',
        base_url='https://example.invalid', api_key='fixture', models=())
    messages=[{'role':'user','content':'hi'}]
    kw={'reasoning_effort':'high','thinking_mode':'off','model':c,'tools':None}
    for builder in (qwen_chat._body,zhipu_chat._body,moonshot_chat._body):
        body=builder(provider,'C',messages,**kw)
        assert body['reasoning_effort']=='high'
        assert 'thinking' not in body
        assert body.get('enable_thinking') is not True
    # Responses has one effort wire and no OFF switch on C.
    response_provider=ProviderSpec(id='r', name='r', type='openai-responses',base_url='https://example.invalid',api_key='fixture',models=())
    assert responses_api._reasoning_effort(response_provider,c,'off','high') == 'high'
    gemini_provider=ProviderSpec(id='g',name='g',type='gemini-interactions',base_url='https://example.invalid',api_key='fixture',models=())
    body=gemini_interactions._body(gemini_provider,'C',messages, reasoning_effort='high',thinking_mode='off',model=c,tools=None)
    assert body['generation_config']['thinking_level']=='high'

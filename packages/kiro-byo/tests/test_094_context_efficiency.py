"""Align routing estimates and output headroom with the actual context projection."""
from dataclasses import replace

import pytest

from kiro_byo.cardinal import mode_router as router
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.context_budget import ContextBudgetExceeded, project_context


def fixture(window, output=None, limit=None):
    m = ModelSpec(provider_id='p', provider_name='P', model_id='m', name='Model',
                  context_window=window, max_output_tokens=output, tool_use=True, routing_tiers=("fast",))
    p = ProviderSpec(id='p', name='P', type='openai-compatible',
                     base_url='https://fixture.invalid/v1', api_key='', models=(m,))
    return KiroByoConfig(providers=(p,), mode_pack='core', mode_type='auto', context_limit=limit), p, m


def select(config, prompt, history=(), **kwargs):
    return router.route_model(config, prompt=prompt, history=history, has_image=False,
                              use_runtime_evidence=False, **kwargs)


@pytest.mark.parametrize('prompt,history', [
    ('中文日文混合テスト' * 100, []),
    ('continue', [{'role': 'assistant', 'content': 'result', 'tool_calls': [{'id': '1', 'function': {'name': 'f', 'arguments': 'x'*1000}}]}]),
    ('continue', [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,'+'A'*10000}}]}]),
])
def test_route_estimate_matches_shared_projection(prompt, history):
    rows = [*history, {'role': 'user', 'content': prompt}]
    expected = project_context(rows, [], context_window=100000, max_output_tokens=100,
                               active_from=len(history)).before
    signals = router.build_signals(prompt, history, has_image=False)
    assert signals.estimated_input_tokens == expected


def test_output_reserve_is_not_an_arbitrary_eight_percent():
    config, p, m = fixture(4096, 3000)
    prompt = 'a' * 4000
    with pytest.raises(ContextBudgetExceeded):
        project_context([{'role':'user','content':prompt}], [], context_window=4096,
                        max_output_tokens=3000, active_from=0)
    assert select(config, prompt) is None


def test_manual_ceiling_blocks_active_prompt_even_for_unknown_window():
    for window in (None, 100000):
        config, _, _ = fixture(window, 512, 1024)
        assert select(config, 'a'*2000) is None


def test_manual_ceiling_does_not_reject_just_because_old_history_can_be_projected():
    config, _, _ = fixture(100000, 512, 1024)
    history = [{'role':'user','content':'old '*2000}, {'role':'assistant','content':'old answer'}]
    assert select(config, 'new task', history) is not None


def test_tool_schema_capacity_is_included_in_route_when_available():
    config, _, _ = fixture(4096, 3000)
    tools = [{'type':'function','function':{'name':'f','description':'a'*4000}}]
    assert select(config, 'hello', tool_schemas=tools) is None


def test_collaboration_obeys_same_active_capacity():
    config, p, m = fixture(100000, 512, 1024)
    lead = replace(m, model_id='lead', name='Lead')
    p = replace(p, models=(m,lead))
    config = replace(config, providers=(p,))
    d = select(config, 'hello')
    assert d is not None
    assert router.route_collaboration_group(config, d.execution_intent, d.signals,
        leader_provider=p, leader_model=lead, count=1, use_runtime_evidence=False)
    signals = router.build_signals('a'*2000, [], has_image=False)
    rows = router.route_collaboration_group(config, d.execution_intent, signals,
        leader_provider=p, leader_model=lead, count=1, use_runtime_evidence=False)
    assert not rows


def test_host_requested_compaction_can_resolve_type_after_history_exceeds_all_windows(monkeypatch):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.protocol import type_selection_id
    from kiro_byo.session.session_events import append_message
    from test_121_seven_form_interactions import _packs
    packs = _packs()
    monkeypatch.setattr(router, 'get_policy_pack', packs.get)
    monkeypatch.setattr('kiro_byo.acp.acp_server.get_policy_pack', packs.get)
    config, p, m = fixture(4096, 512)
    config = replace(config, mode_pack='tiga', mode_type='multi')
    session = Session('s', '.', type_selection_id('tiga','multi'))
    append_message(session, {'role':'user','content':'history '*3000})
    before = list(session.messages)
    assert router.route_model(config, prompt='new task', history=before, has_image=False,
                              use_runtime_evidence=False) is None
    assert AcpServer._resolved_model(config, session) == (p, m)
    assert session.messages == before

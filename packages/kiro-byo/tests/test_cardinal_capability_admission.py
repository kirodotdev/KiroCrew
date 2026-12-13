"""Shared eligibility and specialist health, no live API requests."""
from dataclasses import replace

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.specialist_router import specialist_candidates, choose_specialist
from kiro_byo.specialized_structured import structured_candidates
from kiro_byo.specialized_vision import vision_candidates
from kiro_byo.models.connection_health import ConnectionHealth, specialist_health_scope


def config_for(*, lifecycle='active', status='', transport=''):
    m = ModelSpec('p', 'P', 'chat', 'Chat', lifecycle=lifecycle, transport=transport,
                  task_types=('agent_chat',), input_modalities=('text','image'),
                  output_modalities=('text',), active_profile=(('structured_outputs', True), ('version_status', status)))
    image = replace(m, model_id='img', name='Image', task_types=('image_generation',),
                    input_modalities=('text',), output_modalities=('image',),
                    active_profile=(('api_mode','image'), ('version_status',status)))
    p = ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','', (m,image))
    return KiroByoConfig((p,), mode_pack='core',mode_type='auto')


@pytest.mark.parametrize('lifecycle,status', [('removed',''),('offline',''),('disabled',''),('deleted',''),('unavailable',''),('retired',''),('active','retired'),('active','unavailable')])
def test_unavailable_model_not_advertised_or_selected(lifecycle,status):
    c = config_for(lifecycle=lifecycle,status=status)
    assert c.public_models == ()
    for key in ('Chat','p/chat','chat'):
        assert c.resolve_model(key) is None
    assert not model_execution_coverage(c)[('p','chat')]['agent_chat_eligible']
    assert not structured_candidates(c)
    assert not vision_candidates(c)
    assert not specialist_candidates(c,'image_generation')


def test_unknown_transport_not_advertised_or_resolved():
    c = config_for(transport='uninstalled-test-wire')
    assert not c.public_models
    assert c.resolve_model('p/chat') is None
    row = model_execution_coverage(c)[('p','chat')]
    assert not row['agent_chat_eligible']
    assert row['protocol_family']['id'] == 'unknown'
    assert not structured_candidates(c)
    assert not vision_candidates(c)


def test_deprecated_chat_remains_available_but_not_specialist():
    c = config_for(lifecycle='deprecated')
    assert c.resolve_model('p/chat') is not None
    assert not structured_candidates(c)
    assert not vision_candidates(c)
    assert not specialist_candidates(c,'image_generation')


def test_common_specialist_selection_obeys_private_cooldown(monkeypatch):
    c = config_for()
    options = structured_candidates(c)
    health = ConnectionHealth()
    monkeypatch.setattr(health, 'remaining_many', lambda providers: (30.0,) * len(providers))
    token = specialist_health_scope.set(health)
    try:
        with pytest.raises(ValueError, match='no eligible specialist'):
            choose_specialist(c, options)
        assert choose_specialist(c, options, model='p/chat')[1] == options[0][1]
    finally:
        specialist_health_scope.reset(token)


def test_saved_unavailable_default_does_not_break_config_loading(tmp_path):
    import json
    from kiro_byo.config import load_catalog_config
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.paths import use_app_home
    with use_app_home(tmp_path):
        path = tmp_path / 'config' / 'providers.json'
        path.parent.mkdir()
        path.write_text(json.dumps({'default_model':'p/old','providers':[
            {'id':'p','name':'P','type':'openai-compatible','base_url':'https://example.invalid/v1',
             'models':[{'id':'old','name':'Old','lifecycle':'offline'}, {'id':'new','name':'New'}]}]}))
        before = path.read_bytes()
        c = load_catalog_config(path)
        assert c.default_model == 'p/old'
        assert c.resolve_model(c.default_model) is None
        assert AcpServer.default_model(c) == 'New'
        assert path.read_bytes() == before


def test_ambiguous_raw_id_never_switches_deployment_after_disable():
    c = config_for(lifecycle='offline')
    p = c.providers[0]
    active = replace(p.models[0], provider_id='q', provider_name='Q', name='Other Chat', lifecycle='active')
    q = replace(p, id='q', name='Q', models=(active,))
    c = replace(c, providers=(p,q))
    assert c.resolve_model('chat') is None
    assert c.resolve_model('p/chat') is None
    assert c.resolve_model('Chat') is None
    assert c.resolve_model('q/chat') == (q,active)
    from kiro_byo.cardinal.mode_router import route_model
    route = route_model(c, prompt='hello', history=[], has_image=False)
    assert route is not None and route.provider.id == 'q'

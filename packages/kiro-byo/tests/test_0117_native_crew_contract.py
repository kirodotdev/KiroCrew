"""Native source identity and explicit rejection; no real API requests."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile
import pytest
from kiro_byo.cardinal.prompt_routing import PromptRoutingMixin
from kiro_byo.host.crew_workload import commercial_turn_purpose
from kiro_byo.providers.admission import admitted_dispatch, registry_admission
from kiro_byo.resource_contracts import ProviderSpec
from kiro_byo.diagnostics.utility_purpose import NATIVE_DECISION_PURPOSES, PURPOSES
from kiro_byo.diagnostics.resource_attribution import attribute_session, source_group
from kiro_byo.host import crew_utility_identity as bridge
from kiro_byo import provider_products
from test_0103_utility_identity import session


@pytest.fixture(autouse=True)
def enforce_commercial_scope(monkeypatch):
    monkeypatch.setattr(provider_products, "COMMERCIAL_SCOPE_ENFORCED", True)

@pytest.mark.parametrize('url', [
    'https://api.openai.com/v1', 'https://api.anthropic.com/v1',
    'https://generativelanguage.googleapis.com/v1beta', 'https://api.deepseek.com/v1',
    'https://api.x.ai/v1', 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'https://api.xiaomimimo.com/v1', 'https://api.example.invalid/v1',
])
@pytest.mark.parametrize('utility', ['chat_title_regenerate', 'dynamic_dashboard_card', 'native_decision_model_route', 'memory_dream_merge'])
def test_native_background_regular_api_keeps_pin_and_admission(url, utility):
    p = ProviderSpec('fixture','Fixture','openai-compatible',url,'fixture-key',())
    s=session(utility); server=Mock(); server._type_for_selection.return_value=None
    route=SimpleNamespace(provider=p,model=SimpleNamespace(model_id='pinned'))
    server._select_concrete_prompt_route.return_value=route
    assert PromptRoutingMixin._prepare_prompt_routing(server,1,'s',s,SimpleNamespace(resolve_model=lambda key: (p, SimpleNamespace(model_id="pinned")) if key==s.model else None),'hello',False) is route
    with admitted_dispatch(p,purpose=commercial_turn_purpose(s)), registry_admission(p):
        pass
    server.error.assert_not_called(); server.result.assert_not_called()
    server._select_concrete_prompt_route.assert_called_once()

@pytest.mark.parametrize('utility', ['chat_title_regenerate', 'chat_title_explicit', 'chat_title', 'memory_dream_merge', 'native_decision_nudge_wake'])
def test_restricted_utility_has_error_not_empty_success_or_fake_generated_text(utility):
    p=ProviderSpec('plan','Plan','openai-compatible','https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1','sk-sp-fixture',())
    s=session(utility); server=Mock(); server._type_for_selection.return_value=None
    server._select_concrete_prompt_route.return_value=SimpleNamespace(provider=p,model=SimpleNamespace(model_id='pinned'))
    assert PromptRoutingMixin._prepare_prompt_routing(server,1,'s',s,SimpleNamespace(resolve_model=lambda key: (p, SimpleNamespace(model_id="pinned")) if key==s.model else None),'hello',False) is None
    server.error.assert_called_once(); server.result.assert_not_called(); server.emit_runtime_error.assert_not_called()
    facts=server._runtime_event.call_args.kwargs['data']
    assert facts['attempted'] is False and facts['status']=='rejected' and facts['utility']==utility
    assert commercial_turn_purpose(s)=='unspecified'

def test_native_gate_point_inventory_from_supplied_crew():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('Crew source not supplied')
    with zipfile.ZipFile(archive) as z:
        text=z.read('kiro_crew/decisions/gate.py').decode('utf-8-sig').replace('\r\n','\n') if 'kiro_crew/decisions/gate.py' in z.namelist() else z.read('decisions/gate.py').decode('utf-8-sig').replace('\r\n','\n')
        tree=ast.parse(text)
        points=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='DECISION_POINT_NAMES' for t in n.targets))
    assert {'native_decision_'+point.replace('.','_') for point in points} == NATIVE_DECISION_PURPOSES
    patched=bridge.patch_owner('src/kiro_crew/decisions/gate.py',text)
    assert 'if lane == LANE_LLM:' in patched and 'point.replace(".", "_")' in patched
    assert bridge.patch_owner('src/kiro_crew/decisions/gate.py',patched)==patched
    for purpose in NATIVE_DECISION_PURPOSES:
        assert purpose in PURPOSES
        assert source_group(attribute_session(session(purpose))[0]) in {'chat','system','knowledge'}

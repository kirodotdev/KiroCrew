from dataclasses import replace
import pytest
from kiro_byo.cardinal import mode_router as router
from kiro_byo.paths import use_app_home
from kiro_byo.config import load_catalog_config
from kiro_byo.models.provider_admin import exploration_settings, set_exploration_preference
from kiro_byo.cardinal.context_budget import project_context, ContextBudgetExceeded
from test_121_seven_form_interactions import _packs, _config


def test_exploration_explicit_opt_in(tmp_path):
    with use_app_home(tmp_path):
        assert exploration_settings() == {"value": False}
        assert not load_catalog_config().exploration_enabled
        for bad in ("true", 1, None):
            with pytest.raises(ValueError): set_exploration_preference(bad)
        assert set_exploration_preference(True) == {"value": True}
        assert load_catalog_config().exploration_enabled
        set_exploration_preference(False)
        assert not load_catalog_config().exploration_enabled


def test_lead_exploration_is_gated(monkeypatch, tmp_path):
    monkeypatch.setattr(router, 'get_policy_pack', _packs().get)
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    calls=[]
    def probe(*args, **kwargs):
        calls.append(1)
        return args[0][0]
    monkeypatch.setattr(router, '_cold_start_choice', probe)
    monkeypatch.setattr(router, '_rare_unprofiled_probe', probe)
    args=dict(pack='tiga', policy='multi', prompt='hello', history=[], has_image=False)
    cfg=_config()
    assert router.route_model(cfg, **args).selection_source == 'policy_ranked'
    assert not calls
    assert router.route_model(replace(cfg, exploration_enabled=True), **args).selection_source == 'bounded_cold_start'
    assert calls


def test_worker_exploration_is_gated(monkeypatch):
    from test_cardinal_complementary_workers import fixture
    cfg,p,lead,signals=fixture()
    calls=[]
    def probe(rows,*args,**kwargs):
        calls.append(1)
        return rows[0]
    monkeypatch.setattr(router,'_worker_discovery_choice',probe)
    policy=_packs()['tiga'].policy('glitter').execution
    args=dict(leader_provider=p,leader_model=lead,count=1,use_runtime_evidence=False)
    assert router.route_collaboration_group(cfg,policy,signals,**args)
    assert not calls
    assert router.route_collaboration_group(replace(cfg,exploration_enabled=True),policy,signals,**args)
    assert calls


def test_too_small_working_window_fails_without_truncating_active_turn():
    messages=[{'role':'system','content':'mandatory'},{'role':'user','content':'x'*8000}]
    with pytest.raises(ContextBudgetExceeded):
        project_context(messages, [], context_window=1024,max_output_tokens=512,active_from=1)
    assert len(messages[1]['content'])==8000

from types import SimpleNamespace
import pytest
from kiro_byo.cardinal.cardinal_context import effective_context_window, normalize_context_limit
from kiro_byo.providers.chat_completions_common import usage_info
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
from kiro_byo.providers.base import UsageInfo
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore


def test_limit_never_expands_model():
    assert effective_context_window(1_000_000, 512_000) == 512_000
    assert effective_context_window(128_000, 512_000) == 128_000
    assert effective_context_window(1_000_000, None) == 1_000_000
    assert effective_context_window(None, 512_000) == 512_000
    assert normalize_context_limit('auto') is None
    with pytest.raises(ValueError): normalize_context_limit('100')
    with pytest.raises(ValueError): normalize_context_limit(True)


def test_deepseek_legacy_cache_counter():
    u=usage_info({'prompt_tokens':1000,'prompt_cache_hit_tokens':800,'prompt_cache_miss_tokens':200})
    assert u.cached_tokens == 800 and u.cached_tokens_reported
    assert not usage_info({'prompt_tokens':1000}).cached_tokens_reported
    assert usage_info({'prompt_tokens':1000,'prompt_cache_hit_tokens':0}).cached_tokens_reported


def test_mixed_rounds_cache_share(tmp_path):
    state=_ProviderLoopState(None,None,[],None,'','','','')
    state.add_usage(UsageInfo(input_tokens=1000,cached_tokens=800,cached_tokens_reported=True))
    state.add_usage(UsageInfo(input_tokens=9000))
    assert state.cache_observed_input_tokens == 1000
    assert state.cache_observed_read_tokens == 800
    row={'input_tokens':state.input_tokens,'cached_tokens':state.cached_tokens,'cache_usage_reported':True,
         'cache_observed_input_tokens':state.cache_observed_input_tokens,'cache_observed_read_tokens':state.cache_observed_read_tokens}
    s=TurnTelemetryStore().summary(rows=[row])
    assert s['cache_read_token_share']==.8


def test_child_partial_cache_observation():
    state=_ProviderLoopState(None,None,[],None,'','','','')
    state.add_usage({'input_tokens':10000,'cached_tokens':800,'cached_tokens_reported':True,
                     'cache_observed_input_tokens':1000,'cache_observed_read_tokens':800})
    assert state.cache_observed_input_tokens==1000
    assert state.cache_observed_read_tokens==800


def test_official_chat_cache_key_only_on_native_endpoint():
    from kiro_byo.config import ProviderSpec
    from kiro_byo.providers.openai_compatible import _body
    from dataclasses import replace
    p = ProviderSpec('p','OpenAI','openai-compatible','https://api.openai.com/v1','secret',())
    messages=[{'role':'user','content':'hi'}]
    a=_body(p,'gpt-x',messages,cache_key='session-a')
    b=_body(p,'gpt-x',messages,cache_key='session-a')
    c=_body(p,'gpt-y',messages,cache_key='session-a')
    assert a['prompt_cache_key']==b['prompt_cache_key']
    assert a['prompt_cache_key']!=c['prompt_cache_key']
    assert 'prompt_cache_key' not in _body(replace(p,base_url='https://relay.example/v1'),'gpt-x',messages,cache_key='session-a')


def test_crew_shared_config_compare_and_set():
    from backend.context_settings import _read, write_crew_context
    import copy
    base={'session':{'autocompact_pct':70,'compact_wait_secs':0},'other':{'preserve':True}}
    local={}
    def load():
        return SimpleNamespace(session=SimpleNamespace(**(base['session']|local.get('session',{}))))
    def update(path,*,mutate):
        assert path=='base'
        new=mutate(copy.deepcopy(base));base.clear();base.update(new)
    loader=SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=load),config_path=lambda:'base',config_local_path=lambda:'local',read_config_for_update=lambda p:copy.deepcopy(base if p=='base' else local),update_config_locked=update)
    first=_read(loader)
    after=write_crew_context('autocompact_pct',85,70,first['revision'],loader=loader)
    assert after['values']['autocompact_pct']==85 and base['other']['preserve']
    with pytest.raises(ValueError):write_crew_context('autocompact_pct',90,70,first['revision'],loader=loader)
    local['session']={'compact_wait_secs':120}
    after=_read(loader)
    assert not after['writable']['compact_wait_secs']
    with pytest.raises(ValueError):write_crew_context('compact_wait_secs',300,120,after['revision'],loader=loader)

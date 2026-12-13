"""Gaia is a data-only, governed integration mode, not a research extension."""
import json
from pathlib import Path
from types import SimpleNamespace as NS
from io import BytesIO
from zipfile import ZipFile
import pytest
from kiro_byo.paths import use_app_home
from kiro_byo.mode_registry import load_mode_registry
from kiro_byo.mode_plugin_install import install, uninstall, set_enabled, ModePluginInstallError
from kiro_byo.cardinal import mode_router as router
from kiro_byo.modes.gaia_strategy import integration_fit
from kiro_byo.policy_packs import capability_strategy_context
from test_209_capability_derived_priors import _capability_pool, _route
ROOT=Path(__file__).resolve().parents[2]
FORMS={'tiga':('sky','multi','power','glitter'),'dyna':('miracle','flash','strong'),'gaia':('v1','v2','sv','ssv')}
def archive(mid, extra=None):
    b=BytesIO()
    with ZipFile(b,'w') as z:
        for name in ('manifest.json','policy.json'):
            z.writestr(name,(ROOT/mid.capitalize()/name).read_bytes())
        if extra: z.writestr(extra,b'not allowed')
    return b.getvalue()
@pytest.fixture
def installed(tmp_path):
    with use_app_home(tmp_path):
        for mid in FORMS: install(mid,archive(mid))
        yield

def test_install_independent_modes_and_reject_code(installed):
    for mid, forms in FORMS.items():
        assert load_mode_registry().get(mid).type_ids == forms
    with pytest.raises(ModePluginInstallError): install('gaia',archive('gaia','gaia_private/runner.py'))
    assert load_mode_registry().get('gaia').type_ids == FORMS['gaia']
    set_enabled('gaia',False)
    assert load_mode_registry().get('gaia') is None
    set_enabled('gaia',True)
    assert load_mode_registry().get('gaia').type_ids == FORMS['gaia']
    uninstall('gaia')
    assert load_mode_registry().get('gaia') is None
    assert load_mode_registry().get('tiga').type_ids == FORMS['tiga']
    assert load_mode_registry().get('dyna').type_ids == FORMS['dyna']

@pytest.mark.parametrize('mid,form',[(m,f) for m,fs in FORMS.items() for f in fs])
def test_all_eleven_forms_route_visual_task(installed,mid,form):
    route=_route(_capability_pool(),pack=mid,policy=form,prompt='请分析截图',has_image=True)
    assert route.pack==mid and route.policy==form
    assert 'image' in route.model.input_modalities

@pytest.mark.parametrize('form',FORMS['gaia'])
def test_gaia_distinct_context_and_bounded_fit(form):
    assert 'Crew' in capability_strategy_context('gaia',form)
    no_need=NS(breadth=.8,tools_available=False,tools_required=False,has_image=False)
    need=NS(breadth=.8,tools_available=True,tools_required=True,has_image=True)
    assert integration_fit(form,NS(tool_use=True),no_need,NS(samples=0))[0]==0
    assert integration_fit(form,NS(tool_use=False),need,NS(samples=0))[0]==0
    assert integration_fit(form,NS(tool_use=True),need,NS(samples=0))[0]>0

def test_progressive_policy_and_no_extra_permission(installed):
    pack=load_mode_registry().get('gaia').pack
    policies=pack.policies
    assert [p.execution.orchestration.max_agents for p in policies]==[2,4,5,6]
    assert [p.execution.orchestration.max_parallel for p in policies]==[1,2,3,4]
    assert all(p.execution.orchestration.single_writer for p in policies)
    assert len(set(capability_strategy_context('gaia',p.id) for p in policies))==4
    from kiro_byo.tooling.native_specs import advertised_native_tool_names
    assert 'rsi_semantic_query' not in advertised_native_tool_names()

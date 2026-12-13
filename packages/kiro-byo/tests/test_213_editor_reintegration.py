"""Offline compiled-shape and installation diagnostic regression, not RC1 E2E."""
import json
import shutil
import subprocess
import pytest
from kiro_byo.host import model_labels as adapter
from kiro_byo.host.crew_pin_effort_patch import OWNERS, PREFIX, MARK


def run_js(tmp_path, source, trailer):
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    path=tmp_path/'test.js'
    path.write_text(source+'\n'+trailer, encoding='utf-8')
    return json.loads(subprocess.check_output(['node',str(path)]))


@pytest.mark.parametrize('source',[
    'function read(r,m){const f=()=>false;return{effortCapable:r?.effort_supported??f(m),effortLevels:r?.effort_levels?.length?r.effort_levels:void 0}}',
    'function read(r,m){const f=()=>false,l=r?.effort_levels??undefined,c=r?.effort_supported??f(m);return{effortCapable:c,effortLevels:l}}',
    'function read(r,m){const f=()=>false,c=r?.effort_supported??f(m);return{effortCapable:c,effortLevels:r?.effort_levels??undefined}}',
])
def test_editor_inline_and_elided_model_field(tmp_path,source):
    patched=adapter._patch_bot_editor_effort(source)
    assert adapter._BOT_EFFORT_V3 in patched
    assert adapter._patch_bot_editor_effort(patched)==patched
    out=run_js(tmp_path,patched,'''const r={effort_supported:false,kiro_byo_model_efforts:{m:['minimal','low','medium','high','xhigh','max'],one:['high'],plain:[]},models_backend:'kiro-byo'};console.log(JSON.stringify([read(r,'m'),read(r,'one'),read(r,'plain'),read(r,'kiro-byo-type:tiga:multi'),read({...r,models_backend:'kas'},'m')]));''')
    assert [(x['effortCapable'],x.get('effortLevels')) for x in out]==[(True,['minimal','low','medium','high','xhigh','max']),(True,['high']),(False,[]),(False,[]),(False,None)]


@pytest.mark.parametrize('reverse',[False,True])
def test_exact_v2_upgrade_both_declaration_orders(tmp_path,reverse):
    choice='(r?.kiro_byo_model_efforts?(Object.prototype.hasOwnProperty.call(r?.kiro_byo_model_efforts,m)?r?.kiro_byo_model_efforts[m]:[]):undefined)'
    cap=f'c={adapter._BOT_EFFORT_V2}({choice}!==undefined?{choice}.length>0:(r?.effort_supported??f(m)))'
    lev=f'l={choice}??(r?.effort_levels?.length?r.effort_levels:void 0)'
    old='function read(r,m){const f=()=>false,'+','.join([lev,cap] if reverse else [cap,lev])+';return{effortCapable:c,effortLevels:l,effortModel:m}}'
    new=adapter._patch_bot_editor_effort(old)
    assert adapter._BOT_EFFORT_V3 in new and adapter._BOT_EFFORT_V2 not in new
    assert adapter._patch_bot_editor_effort(new)==new
    out=run_js(tmp_path,new,"console.log(JSON.stringify(read({kiro_byo_model_efforts:{m:['high']}},'m')))")
    assert out['effortCapable'] and out['effortLevels']==['high']


def test_native_backend_does_not_use_stale_byo_placeholder(tmp_path):
    source='''function read(r,m,rows){const useQuery=()=>({data:rows}),f=()=>false;const q=useQuery({enabled:true,backend:r?.models_backend}),options=(q.data||[]).map(a=>a.name);return{effortCapable:r?.effort_supported??f(m),effortLevels:r?.effort_levels?.length?r.effort_levels:void 0}}'''
    new=adapter._patch_bot_editor_effort(source)
    assert adapter._BOT_EFFORT_V3 in new and 'q.data||[]).find' in new
    out=run_js(tmp_path,new,'''const rows=[{name:'m',kiro_byo_pin_effort_levels:['minimal']}];console.log(JSON.stringify([read({models_backend:'kiro-byo'},'m',rows),read({models_backend:'kas',effort_supported:true,effort_levels:['max']},'m',rows)]));''')
    assert out==[{'effortCapable':True,'effortLevels':['minimal']},{'effortCapable':True,'effortLevels':['max']}]


def test_actual_disk_report_distinguishes_source_and_runtime(tmp_path):
    dist=tmp_path/'static'/'dist';dist.mkdir(parents=True)
    p=dist/'editor.js';p.write_text('effortCapable effortLevels '+adapter._BOT_EFFORT_V2)
    report=adapter.dashboard_effort_report(tmp_path)
    assert not report['static_complete'] and not report['runtime_verified']
    assert report['editor_candidates']==['static/dist/editor.js']
    assert 'legacy_editor_upgrade' in report['missing']
    p.write_text('effortCapable effortLevels '+adapter._BOT_EFFORT_V3+' '+adapter._BOT_CATALOG_MARKER+' '+adapter._BOT_QUERY_MARKER)
    for owner in OWNERS:
        f=tmp_path/owner[len(PREFIX):];f.parent.mkdir(parents=True,exist_ok=True);f.write_text(MARK)
    report=adapter.dashboard_effort_report(tmp_path)
    assert report['static_complete'] and not report['runtime_verified'] and not report['missing']


def test_model_directory_gap_matches_provider_cards():
    from pathlib import Path
    styles=(Path(__file__).resolve().parents[1]/'ui/styles.mjs').read_text()
    assert '--ka-model-group-gap:11px' in styles
    assert 'minmax(330px,35%);gap:var(--ka-model-group-gap)' in styles
    assert 'margin:0 0 var(--ka-model-group-gap,11px)' in styles

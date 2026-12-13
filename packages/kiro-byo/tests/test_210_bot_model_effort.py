from types import SimpleNamespace
from kiro_byo.host.crew_model_effort import project_resolved_model

class Catalog:
    mode_pack='tiga'
    mode_type='multi'
    models=[object()]
    default_model='Flash'
    public_models=[('Flash', SimpleNamespace(selectable_effort_levels=('low','high','max'))), ('plain', SimpleNamespace(selectable_effort_levels=()))]
    def resolve_model(self, key):
        return next(((None,m) for k,m in self.public_models if k==key),None)
    def public_model_id(self, model):
        return next(k for k,m in self.public_models if m is model)

def test_concrete_pin_and_draft_map_are_independent():
    body={'model':'Flash','pinned':True,'harness_model':'Flash','harness':'kiro-byo'}
    projected=project_resolved_model(body,Catalog(),{'low','high'})
    assert projected['model']=='Flash' and projected['harness_model']=='Flash'
    assert projected['kiro_byo_model_efforts']=={'Flash':['low','high'],'plain':[]}
    assert 'kiro_byo_model_efforts' not in body

def test_auto_type_only_for_the_matching_route():
    body={'model':'','harness_model':'','harness':'kiro-byo'}
    result=project_resolved_model(body,Catalog(),{'low','high'})
    assert result['model']==result['harness_model']=='kiro-byo-type:tiga:multi'
    assert project_resolved_model({'model':'plain','harness':'kas','models_backend':'kiro-byo'},Catalog(),{'low'})['model']=='plain'
    assert project_resolved_model({'model':'missing','pinned':True},Catalog(),{'low'})['model']=='missing'

def test_editor_minified_pair_uses_draft_model_and_native_fallback():
    from kiro_byo.host.model_labels import _patch_bot_editor_effort
    source = 'const q="agent-resolved-model",c=r?.effort_supported??f(m),l=r?.effort_levels?.length?r.effort_levels:void 0;return{effortCapable:c,effortLevels:l,effortModel:m,models_backend:r?.models_backend}'
    out = _patch_bot_editor_effort(source)
    assert out != source and 'kiro_byo_model_efforts' in out
    assert _patch_bot_editor_effort(out) == out
    assert _patch_bot_editor_effort('const c=r?.effort_supported??f(m)') == 'const c=r?.effort_supported??f(m)'

def test_editor_expression_behaves_with_native_values_and_switches(tmp_path):
    import json, shutil, subprocess
    import pytest
    from kiro_byo.host.model_labels import _patch_bot_editor_effort
    if not shutil.which('node'):
        pytest.skip('node not installed')
    source = '''function read(r,m){const q="agent-resolved-model",f=()=>true,c=r?.effort_supported??f(m),l=r?.effort_levels?.length?r.effort_levels:void 0;return{effortCapable:c,effortLevels:l,effortModel:m,models_backend:r?.models_backend}}'''
    patched = _patch_bot_editor_effort(source)
    assert patched != source
    script = tmp_path/'test.js'
    script.write_text(patched+'''\nconst r={kiro_byo_model_efforts:{Flash:['low','high'],plain:[]}};console.log(JSON.stringify([read(r,'Flash'),read(r,'plain'),read(r,'kiro-byo-type:tiga:multi'),read({effort_supported:true,effort_levels:['max']},'official')]));''')
    rows=json.loads(subprocess.check_output(['node',str(script)]))
    assert [(r['effortCapable'],r['effortLevels']) for r in rows]==[(True,['low','high']),(False,[]),(False,[]),(True,['max'])]

def test_header_thinking_column_centered():
    from pathlib import Path
    source=(Path(__file__).resolve().parents[1]/'ui/styles.mjs').read_text()
    assert '.ka-model-provider-colhead:last-child{padding-left:0;text-align:center;justify-self:stretch}' in source


def test_live_pin_catalogue_is_authoritative_and_preserves_native_fallback(tmp_path):
    import json, shutil, subprocess
    import pytest
    from kiro_byo.host.model_labels import _patch_bot_editor_effort, _patch_catalogue_metadata
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    # RC1 API -> ModelInfo normalization and the separately scoped pin query.
    adapter = '''function fetchAvailableModels(rows){return rows.map(a=>({name:a.model_name,displayName:a.display_name,contextWindow:a.context_window,rateMultiplier:a.rate_multiplier,hidden:a.hidden_by_account}))}'''
    editor = '''function read(r,m,rows){const useQuery=()=>({data:fetchAvailableModels(rows)}),f=()=>true;const q=useQuery({enabled:true,backend:r?.models_backend}),options=(q.data||[]).map(a=>a.name);const c=r?.effort_supported??f(m);const l=r?.effort_levels?.length?r.effort_levels:void 0;return{effortCapable:c,effortLevels:l,effortModel:m}}'''
    patched_adapter = _patch_catalogue_metadata(adapter)
    patched_editor = _patch_bot_editor_effort(editor)
    assert patched_adapter != adapter and 'q.data||[]).find' in patched_editor
    assert _patch_catalogue_metadata(patched_adapter) == patched_adapter
    assert _patch_bot_editor_effort(patched_editor) == patched_editor
    script = tmp_path/'live.js'
    script.write_text(patched_adapter+'\n'+patched_editor+'''
const r={kiro_byo_model_efforts:{Flash:['max'],removed:['max']},models_backend:'kiro-byo'};
const rows=[{model_name:'Flash',kiro_byo_effort_levels:['low','high','custom'],kiro_byo_pin_effort_levels:['low','high']},{model_name:'kiro-byo-type:tiga:multi',kiro_byo_pin_effort_levels:[]}];
const result=[read(r,'Flash',rows),read(r,'kiro-byo-type:tiga:multi',rows),read(r,'removed',rows)];rows[0].kiro_byo_pin_effort_levels=['medium'];result.push(read(r,'Flash',rows));result.push(read({effort_supported:true,effort_levels:['max']},'official',[{model_name:'official'}]));console.log(JSON.stringify(result));''')
    rows=json.loads(subprocess.check_output(['node',str(script)]))
    assert [(r['effortCapable'],r['effortLevels']) for r in rows]==[(True,['low','high']),(False,[]),(False,[]),(True,['medium']),(True,['max'])]


def test_refresh_retains_native_interval_and_no_identifier_shadowing(tmp_path):
    import json, shutil, subprocess
    import pytest
    from kiro_byo.host.model_labels import _patch_catalogue_refresh
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    source='''const q=()=>false;const options={queryKey:['available-models'],queryFn:()=>fetchAvailableModels(),placeholderData:null,refetchInterval:q};'''
    out=_patch_catalogue_refresh(source)
    assert out!=source and _patch_catalogue_refresh(out)==out
    script=tmp_path/'refresh.js';script.write_text(out+'''console.log(JSON.stringify([options.refetchInterval({state:{data:[{kiro_byo_pin_effort_levels:[]}]}}),options.refetchInterval({state:{data:[]}})]));''')
    assert json.loads(subprocess.check_output(['node',str(script)]))==[10000,False]


def test_native_pin_vocabulary_is_intersection_not_default():
    from kiro_byo.host.crew_model_effort import native_pin_levels
    assert native_pin_levels(SimpleNamespace(selectable_effort_levels=('custom','high','low','high')), {'low','high','max'}) == ['high','low']
    assert native_pin_levels(SimpleNamespace(selectable_effort_levels=()), {'low','max'}) == []

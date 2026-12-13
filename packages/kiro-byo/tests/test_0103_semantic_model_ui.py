"""Semantic model picker contracts: portable structural fixtures and optional real RC4/RC5 source."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import pytest
from kiro_byo.host.crew_dashboard_patch import DashboardPatchError
from kiro_byo.host.crew_model_ui_contract import patch_profile, patch_editor_labels, PROFILE_MARK, EDITOR_LABEL_MARK

# Reduced declarations and render expressions from the RC4 profile contract.
# This is a structural fixture, not a copy of the complete upstream component.
PROFILE = '''/* crew-profile-setting- profile_worker_effort */
function profile(){const t=0,Ge=ge({enabled:!0}),{data:P,error:F}=g({queryKey:[`agent-resolved-model`,e.name],queryFn:()=>u.agentResolvedModel(e.name)}),I=P,Je=I.model,Ye=me(Je),{data:B}=g({}),V=L(`acp_backend`),Qe=I?.kas_pin_harnesses?.includes(V)?I.kas_pin_landing||`kas`:V,$e=g({queryKey:[`available-models`,`harness`,Qe],queryFn:()=>u.harnessModels(Qe),enabled:!!Qe}),H=e=>e.trim(),it=U===O?Je:U,W=L(`worker_reasoning_effort`),at=me(it)||!!W,ot=U===O?`same`:`default`,st=Je||y(`pages.membersPage.profile_worker_own_model_fallback`,{name:R}),mt=e=>e===`auto`?y(`pages.kiroCrewAgentsPage.inherited`):e,Ot=e=>e===O?y(`pages.membersPage.profile_worker_same_as`,{name:R}):e===k?y(`pages.membersPage.profile_worker_auto`):e,fn=(t,n)=>[y(`pages.membersPage.profile_harness_keeps_model`,{model:t}),y(`pages.membersPage.profile_harness_keeps_worker`,{model:n})],rows=[{desc:I?.model?y(`pages.membersPage.profile_model_inherited_hint`,{model:I.model}):void 0},...Ye||L(`reasoning_effort`)?[{options:he.map(e=>({value:e,label:e===``?y(`pages.kiroCrewAgentsPage.inherited`):x(e)}))}]:[],{hint:y(`pages.membersPage.profile_worker_model_hint`,{name:R,model:U,own:st})},...at?[{options:he.map(e=>({value:e,label:e===``?ot:x(e)}))}]:[]];return rows}
'''

# Rename local identifiers only in this controlled fixture, including $ identifiers.
RENAMES = dict(Ge='catalogResult', ge='useCatalog', P='rawProfile', I='resolvedProfile', Je='mainModel', Ye='mainCanThink', me='canThink', V='selectedBackend', Qe='actualBackend', **{'$e':'harnessRows'}, it='workerModel', W='workerEffort', at='workerCanThink', ot='workerDefaultLabel', st='ownModelLabel', he='levels', g='useQuery', y='translate', x='effortLabel', L='getSetting')

@pytest.mark.parametrize('rename',[False,True])
def test_profile_identifiers_are_not_version_pins(tmp_path,rename):
    source = PROFILE
    if rename:
        source = re.sub(r'(?<![\w$])(?:'+ '|'.join(map(re.escape, RENAMES))+r')(?![\w$])',lambda m: RENAMES[m.group()],source)
    out=patch_profile(source,{})
    assert out.count(PROFILE_MARK)==1
    assert 'backend:_kiroByoBackend' in out and 'refetchInterval:' in out
    assert '_kiroByoDmLevels===undefined?' in out and '_kiroByoWorkerLevels===undefined?' in out
    assert patch_profile(out,{})==out
    if shutil.which('node'):
        p=tmp_path/'profile.js'; p.write_text(out,encoding='utf-8')
        subprocess.run(['node','--check',str(p)],check=True,capture_output=True)

@pytest.mark.parametrize('change',[
    lambda s:s.replace('at=me(it)||!!W','at=!!W'),
    lambda s:s.replace('enabled:!!Qe','enabled:!!V'),
    lambda s:s.replace('model:I.model}):void 0','model:P.model}):void 0'),
    lambda s:s+s,
])
def test_profile_changed_contract_fails_closed(change):
    with pytest.raises(DashboardPatchError): patch_profile(change(PROFILE),{})

@pytest.mark.parametrize('harness,picked,model',[('Tt','M','H'),('Et','M','U'),('selectedBackend','$picked','nextModel')])
def test_editor_matches_complete_shared_identifiers(harness,picked,model):
    s=f'/* next-model-uses-line model_runs_instead */ t({{harness:{harness},picked:{picked}?.model,model:{model}.model}});t({{harness:{harness},picked:{picked}?.model}});t(`model_uses`,{{model:{model}.model}});'
    out=patch_editor_labels(s,{})
    assert out.count(EDITOR_LABEL_MARK)==1
    assert out.count(f'_kiroByoDisplay({picked}?.model)')==2
    assert out.count(f'_kiroByoDisplay({model}.model)')==2
    assert patch_editor_labels(out,{})==out
    with pytest.raises(DashboardPatchError): patch_editor_labels(s.replace(f'harness:{harness},picked:{picked}?.model}}',f'harness:other,picked:{picked}?.model}}'),{})


def test_actual_rc4_rc5_assets_when_supplied(tmp_path):
    root=os.environ.get('KIROCREW_PACKAGE_DIR')
    if not root: pytest.skip('Crew source not supplied')
    root=Path(root)
    if not re.search(r'''(?m)^__version__\s*=\s*["']0\.15\.0-rc\.[45]["']''', (root/'__init__.py').read_text(encoding='utf-8-sig')):
        pytest.skip('RC4 or RC5 source not supplied')
    for pattern,patch,marker in [('CrewProfileSettings-*.js',patch_profile,PROFILE_MARK),('CrewEditorModal-*.js',patch_editor_labels,EDITOR_LABEL_MARK)]:
        files=list((root/'static/dist/assets').glob(pattern)); assert len(files)==1
        original=files[0].read_bytes(); raw=original.decode('utf-8')
        out=patch(raw,{})
        assert out!=raw and out.count(marker)==1 and patch(out,{})==out
        assert files[0].read_bytes()==original
        if shutil.which('node'):
            path=tmp_path/(files[0].stem+'.mjs'); path.write_text(out,encoding='utf-8')
            subprocess.run(['node','--check',str(path)],check=True,capture_output=True)

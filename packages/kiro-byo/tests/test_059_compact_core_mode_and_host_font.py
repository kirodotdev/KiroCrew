"""RC3 Core must be a neutral runtime, not an eighth user-selectable Type."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.host import crew_patch_common, crew_slot_patch, crew_current_patch
from tests._ui_sources import read_all_ui

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / 'ui/index.mjs'


def test_core_session_advertises_concrete_models_but_no_type():
    model = ModelSpec(provider_id='test', provider_name='Test', model_id='m1', name='M1')
    provider = ProviderSpec(id='test', name='Test', type='openai-compatible',
                            base_url='https://example.invalid/v1', api_key='', models=(model,))
    config = KiroByoConfig(providers=(provider,), mode_pack='core', mode_type='auto')
    payload = AcpServer.models_payload('auto', config, include_types=True)
    ids = [m['modelId'] for m in payload['availableModels']]
    assert ids == ['M1']  # Auto is a shared-discovery sentinel, not a chat selection
    assert payload['currentModelId'] == 'M1'
    assert not any(value.startswith('kiro-byo-type:') for value in ids)
    # Crew shared catalogue and default model reconciliation must agree.
    assert 'if model_rows and mode_pack and mode_pack != "core":' in crew_patch_common._KIRO_BYO_MODEL_HELPER
    # Since 0.9.3 the native resolver delegates its read-only projection to
    # crew_model_effort. Verify the actual Core behaviour instead of an old
    # inline implementation's string (also verify the delegation remains).
    from kiro_byo.host.crew_model_effort import project_resolved_model
    assert "project_resolved_model(payload, catalog, native_effort_values)" in crew_patch_common._KIRO_BYO_RESOLVED_MODEL_HELPER
    for selected in ("auto", "M1"):
        result = project_resolved_model({"model": selected, "harness_model": selected,
                                         "harness": "kiro-byo", "models_backend": "kiro-byo"},
                                        config, {"low", "high"})
        assert result["model"] == result["harness_model"] == selected
        assert not any(key.startswith("kiro-byo-type:") for key in result["kiro_byo_model_efforts"])
    assert 'or name.endswith(":auto")' in crew_patch_common._KIRO_BYO_MODEL_HELPER
    assert 'if _cfg.mode_pack and _cfg.mode_pack != "core" and _cfg.mode_type:' in crew_slot_patch._KIRO_BYO_SLOT_RECONCILE_HELPER


def test_host_font_is_inherited_without_changing_weight_or_colors():
    css = UI.with_name('styles.mjs').read_text(encoding='utf-8')
    assert css.count('font-family:inherit;') >= 2
    assert 'font-family:var(--font-body,Inter' not in css
    assert 'font-size:14px;font-weight:400;line-height:1.45' in css
    assert '.ka-root button,.ka-root input,.ka-root textarea{font:inherit}' in css
    standalone = (ROOT / 'src/kiro_byo/web_ui.py').read_text(encoding='utf-8')
    assert '--font-sans:var(--font-body,' in standalone
    assert '--font-mono:var(--mono,' in standalone


@pytest.mark.skipif(shutil.which('node') is None, reason='Node is needed for UI functional smoke')
def test_overview_shows_compact_ready_and_dash_for_core_but_tiga_label_for_tiga():
    source = read_all_ui()
    start = source.index('function OverviewPage({status,ops,onNavigate,verificationError,onRetry}){')
    end = source.index('\nexport {OverviewPage}', start)
    fn = source[start:end]
    js = r'''
const vm=require('node:vm');
const assert=require('node:assert/strict');
const create=(type,props,...children)=>({type,props:props||{},children});
const enabledModelCount=vm.runInNewContext('('+process.argv[2]+')');
const fn=vm.runInNewContext('('+process.argv[1]+')',{enabledModelCount,
 h:create, Panel:'Panel', Metrics:'Metrics', LatencyTrend:'LatencyTrend',
 tr:k=>k,tOptional:k=>k,nfmt:String,pct:String,ms:String,dot:()=>null,modePackName:mode=>mode.pack_short_name||mode.pack_label||mode.pack||'—'
});
const root={
 providers:[{id:'p',name:'P',models:['m']}],diagnostics:{last24:{requests:1,success:1,failed:0},hourly:[]},
 overview:{provider_count:1,model_count:1,health:{state:'ready'},integration:{deployment_mode:'source-guarded-acp-gateway',installed:true,active:true}},
 integration:{deployment_mode:'source-guarded-acp-gateway',installed:true,active:true},
 harness:{kiro_byo_selected:true},mode:{pack:'core',pack_short_name:'Core'}
};
function metric(key){
 const page=fn({status:root,ops:{},onNavigate:()=>{}});
 const metrics=page.children.find(x=>x?.type==='Metrics').props.items;
 return metrics.find(x=>x.k===key);
}
assert.equal(metric('ui.23ba1958581f').v,'—');
assert.equal(metric('KiroCrew').v,'ui.df74584c3c8b');
root.mode={pack:'tiga',pack_short_name:'Tiga'};
assert.equal(metric('ui.23ba1958581f').v,'Tiga');
'''
    run = subprocess.run(['node','-e',js,fn,_count_helper()],capture_output=True,text=True,timeout=15)
    assert run.returncode==0,(run.stdout,run.stderr)


def test_strict_upgrade_probe_does_not_accept_unrelated_slot_edits():
    # The helper proof is byte-for-byte outside exactly two owned changes.
    current = crew_slot_patch._KIRO_BYO_SLOT_RECONCILE_HELPER
    assert 'not a real' in current
    assert not crew_slot_patch.is_owned_core_mode_upgrade('foreign', current)
    assert not crew_slot_patch.is_owned_core_mode_upgrade(current, current)
    assert callable(crew_current_patch.inspect)

def _count_helper():
    source=(UI.parent / "model_display.mjs").read_text(encoding="utf-8")
    return source[source.index("function enabledModelCount("):].strip()

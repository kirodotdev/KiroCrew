"""Operational Core sessions should render the full dashboard even with a stale selector flag."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests._ui_sources import read_all_ui

UI = Path(__file__).resolve().parents[1] / "ui" / "index.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required for UI smoke")
def test_overview_uses_authoritative_health_not_harness_selector_cache() -> None:
    source = read_all_ui()
    assert "showOperationalDashboard?readyOverview:setupOverview" in source
    start = source.index("function OverviewPage({status,ops,onNavigate,verificationError,onRetry}){")
    end = source.index("\nexport {OverviewPage}", start)
    function = source[start:end]
    js = r'''
const vm = require('node:vm');
const assert = require('node:assert/strict');
const enabledModelCount=vm.runInNewContext('('+process.argv[2]+')');
const fn = vm.runInNewContext('('+process.argv[1]+')', {enabledModelCount,
  h: (type,props,...children)=>({type,props:props||{},children}),
  Panel: 'Panel', Metrics: 'Metrics', LatencyTrend: 'LatencyTrend',
  tr: (key)=>key, tOptional:(key)=>key, nfmt:String,
  pct:(n)=>String(n), ms:(n)=>String(n), modePackName:()=> 'Core',
  dot:(value)=>value,
});
const base={
  providers:[{id:'xiaomi', name:'Xiaomi', models:['a','b']}],
  diagnostics:{turns:10,failed:0,hourly:[],last24:{requests:2,success:2,failed:0}},
  overview:{provider_count:1,model_count:2,health:{state:'ready'},integration:{}},
  integration:{}, harness:{kiro_byo_selected:false},mode:{}
};
function isDashboard(status){
  const root=fn({status,ops:{},onNavigate:()=>{}});
  const surfaces=root.children.filter(Boolean).map(node=>node.props?.className);
  return {dashboard:surfaces.includes('ka-overview-main ka-overview-trend-layout'),
          setup:surfaces.includes('ka-overview-main ka-overview-setup')};
}
assert.deepEqual(isDashboard(base),{dashboard:true,setup:false});
const visible=structuredClone(base);
visible.providers=[{id:'p',models:[{id:'m'},{id:'n'},{id:'hidden',hidden:true}]},{id:'off',enabled:false,models:[{id:'m'}]}];
visible.overview.model_count=3; // stale older inventory total must not leak into UI
for(const partial of [true,false]){
  visible.partial=partial;
  const page=fn({status:visible,ops:{},onNavigate:()=>{}});
  assert.equal(page.children.find(x=>x?.type==='Metrics').props.items.find(x=>x.k==='ui.98fd0cbd9c31').v,'2');
}
const fresh = structuredClone(base);
fresh.overview.health.state='needs_integration';
fresh.overview.provider_count=0;fresh.providers=[];
assert.deepEqual(isDashboard(fresh),{dashboard:false,setup:true});
console.log('overview conditional smoke passed');
'''
    run = subprocess.run(
        ["node", "-e", js, function, _count_helper()],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
    assert "overview conditional smoke passed" in run.stdout

@pytest.mark.skipif(shutil.which('node') is None, reason='Node is needed for UI functional smoke')
def test_partial_status_failure_replaces_spinner_with_retry():
    source=read_all_ui()
    start=source.index('function OverviewPage({status,ops,onNavigate,verificationError,onRetry}){')
    fn=source[start:source.index('\nexport {OverviewPage}',start)]
    js=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const enabledModelCount=vm.runInNewContext('('+process.argv[2]+')');
const fn=vm.runInNewContext('('+process.argv[1]+')',{enabledModelCount,h:(type,props,...children)=>({type,props:props||{},children}),Panel:'Panel',Metrics:'Metrics',tr:k=>k,modePackName:()=> 'Dyna'});
const status={partial:true,providers:[]};let retried=0;
const pending=fn({status});assert.equal(pending.children[1].props.title,'perf.verifying_host');
const failure=fn({status,verificationError:'test failure',onRetry:()=>retried++});
const panel=failure.children[1];assert.equal(panel.props.title,'perf.host_failed');
assert.equal(panel.children[0].children[0].props.role,'alert');
panel.children[0].children[1].props.onClick();assert.equal(retried,1);
'''
    run=subprocess.run(['node','-e',js,fn,_count_helper()],capture_output=True,text=True,timeout=20)
    assert run.returncode==0,(run.stdout,run.stderr)

def _count_helper():
    source=(UI.parent / "model_display.mjs").read_text(encoding="utf-8")
    return source[source.index("function enabledModelCount("):].strip()

@pytest.mark.skipif(shutil.which('node') is None, reason='Node is needed for UI functional smoke')
def test_setup_progress_counts_disk_install_before_restart_and_current_selector():
    source=read_all_ui()
    start=source.index('function OverviewPage({status,ops,onNavigate,verificationError,onRetry}){')
    fn=source[start:source.index('\nexport {OverviewPage}',start)]
    js=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const enabledModelCount=vm.runInNewContext('('+process.argv[2]+')');
const fn=vm.runInNewContext('('+process.argv[1]+')',{enabledModelCount,h:(type,props,...children)=>({type,props:props||{},children}),Panel:'Panel',Metrics:'Metrics',LatencyTrend:'LatencyTrend',tr:k=>k,tOptional:k=>k,nfmt:String,pct:String,ms:String,modePackName:()=> 'Tiga',dot:()=>null});
function flatten(node){return !node||typeof node!=='object'?[]:[node,...(node.children||[]).flatMap(flatten)]}
function run({installed=false,restart_required=false,repairable=false,supported=true,active=false,restart_observed=false,backend='kas',legacy=false,count=2,health='needs_integration',verified=false,readable=true}){
 const integration={deployment_mode:'source-guarded-acp-gateway',installed,restart_required,repairable,supported,active,restart_observed,host_acp_verified:verified};
 const status={providers:count?[{id:'p',models:['m']}]:[],overview:{provider_count:count,health:{state:health},integration,alerts:restart_required?[{id:'integration-restart',action:'integration',tone:'warning'}]:[]},harness:{configured_backend:backend,readable,kiro_byo_selected:legacy},mode:{}};
 const nodes=flatten(fn({status,ops:{},onNavigate:()=>{}}));
 const bar=nodes.find(n=>n.type==='progress');
 const steps=nodes.filter(n=>n.props?.className==='ka-card soft ka-setup-step');
 const descriptions=nodes.filter(n=>n.props?.className==='ka-muted ka-setup-step-desc').map(n=>n.children[0]);
 const dashboard=nodes.some(n=>n.props?.className==='ka-overview-main ka-overview-trend-layout');
 const banner=nodes.some(n=>n.props?.className==='ka-banner warn');
 if(bar){assert.equal(bar.props.value,steps.filter(s=>s.props['data-ka-complete']==='yes').length);assert.ok(nodes.some(n=>n.type==='span'&&n.children[0]===`${bar.props.value} / 3`));}
 return {progress:bar?.props.value,steps:steps.map(s=>s.props['data-ka-complete']),descriptions,dashboard,banner};
}
assert.equal(run({count:0}).progress,0);
assert.equal(run({}).progress,1);
for(const backend of ['kas','kiro-byo']){
 const pending=run({installed:true,restart_required:true,backend,legacy:true,health:'restart_pending'});
 assert.equal(pending.progress,2);assert.deepEqual(pending.steps,['yes','yes','no']);assert.equal(pending.descriptions[1],'setup.integration_restart');assert.equal(pending.descriptions[2],'setup.harness_restart');assert.equal(pending.banner,true);assert.equal(pending.dashboard,false);
}
assert.equal(run({installed:true,restart_required:true,repairable:true,backend:'kiro-byo',legacy:true}).progress,1);
assert.equal(run({installed:true,supported:false,backend:'kiro-byo',active:true,health:'ready'}).progress,1);
assert.equal(run({installed:true,backend:'kiro-byo'}).progress,2);
assert.equal(run({installed:true,restart_observed:true,backend:'kas',legacy:true,health:'ready'}).progress,2);
assert.equal(run({installed:true,restart_observed:true,backend:'kiro-byo',legacy:false,health:'ready'}).dashboard,true);
assert.equal(run({installed:true,active:true,backend:'kiro-byo',verified:true,health:'ready'}).dashboard,true);
assert.equal(run({installed:true,active:true,readable:false,health:'ready'}).dashboard,true);
console.log('setup progress transitions passed');
'''
    run=subprocess.run(['node','-e',js,fn,_count_helper()],capture_output=True,text=True,timeout=20)
    assert run.returncode==0,(run.stdout,run.stderr)

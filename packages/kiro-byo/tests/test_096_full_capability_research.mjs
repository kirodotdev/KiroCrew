import test from 'node:test'
import assert from 'node:assert/strict'
import {capabilityResearchTemplate,capabilityAiGuide,inspectCapabilityImport} from '../ui/model_capability_json.mjs'
const groups=[['agent',[['tool_use','boolean','capability']]],['inference',[['temperature_adjustable','bool','profile']]],['limits',[['context_window','positive','capability']]],['compatibility',[['open_weights','bool','profile']]]]
const providers=['direct','hosted'].map(id=>({id,name:id,models:[{id:'same-model',name:'Same Model',edit_revision:id+'-r',capabilities:{tool_use:true,context_window:1000}}]}))
const rows=providers.map(provider=>({provider,model:provider.models[0]}))
const source={url:'https://api-docs.deepseek.com/quick_start/pricing',checked_on:'2026-12-03',source_type:'official_docs'}
const make=()=>capabilityResearchTemplate(groups,rows)
const review=d=>inspectCapabilityImport(d,groups,providers)
const record=(status,value=null,apply=false,note='')=>({status,value,apply,sources:[source],note})

test('all fields are prefilled with explicit unverified status and no inferred values',()=>{
  const d=make();assert.equal(d.schema_version,'kiro-byo-model-capabilities/v3')
  assert.deepEqual(d.models.map(m=>m.provider_id),['direct','hosted'])
  for(const m of d.models){assert.equal(Object.keys(m.research).length,4);assert.ok(Object.values(m.research).every(r=>r.status==='unverified'&&r.value===null&&!r.apply));assert.equal(m.current.agent.tool_use,true)}
  for(const r of review(d)){assert.equal(r.research.total,4);assert.equal(r.research.reviewed,0);assert.deepEqual(r.differences,[])}
})
test('known unchanged, conditional and nonapplicable fields count independently of changes',()=>{
  const d=make(),m=d.models[0];m.research.tool_use=record('confirmed',true);m.research.temperature_adjustable=record('conditional',null,false,'Only outside thinking mode.');m.research.open_weights=record('not_applicable',null,false,'No model weights in this service.')
  const r=review(d)[0];assert.equal(r.research.reviewed,3);assert.equal(r.differences.length,0);assert.equal(r.research.records[1].note,'Only outside thinking mode.')
})
test('only explicit applied values reach existing write path, separately for identical model names',()=>{
  const d=make();d.models[0].research.context_window=record('confirmed',2000,true);d.models[1].research.tool_use=record('unsupported',false,true,'Not supported by hosted endpoint.');d.models[1].research.open_weights=record('confirmed',true,true,'Base weights only.')
  const [a,b]=review(d);assert.deepEqual(a.changes,[{field:'context_window',mode:'manual',value:2000}]);assert.deepEqual(b.changes,[{field:'tool_use',mode:'manual',value:false}]);assert.deepEqual(b.profileChanges,[{field:'open_weights',mode:'manual',value:true}]);assert.equal(a.profileChanges.length,0)
})
test('missing, extra or malformed field records are rejected',()=>{
  for(const mutate of [d=>delete d.models[0].research.tool_use,d=>{d.models[0].research.fake=record('confirmed',true)},d=>{d.models[0].research.tool_use={status:'confirmed'}},d=>{d.models[0].research.tool_use=record('nonsense',true)}]){const d=make();mutate(d);assert.throws(()=>review(d))}
})
test('unresolved records cannot write values or falsely erase existing values',()=>{
  for(const status of ['unverified','undisclosed','conditional','not_applicable']){
    for(const [value,apply] of [[false,false],[null,true],[true,true]]){const d=make();d.models[0].research.tool_use=record(status,value,apply,'Conditions.');assert.throws(()=>review(d),{code:'research_record'})}
  }
  const d=make();d.models[0].research.tool_use=record('unsupported',null,true,'No');assert.throws(()=>review(d),{code:'research_record'})
})
test('evidence and notes are validated even when no changes are requested',()=>{
  for(const bad of [{...record('confirmed',true),sources:[]},{...record('undisclosed',null,false,'No public value in document.'),sources:[{...source,url:'http://bad.test/'}]},{...record('conditional'),note:''},{...record('confirmed',true),sources:[{...source,checked_on:'2026-02-31'}]}]){const d=make();d.models[0].research.tool_use=bad;assert.throws(()=>review(d))}
})
test('identity, stale revisions, hidden models and duplicate targets remain fail-closed',()=>{
  for(const [mutate,code] of [[d=>{d.models[0].baseline_edit_revision='stale'},'stale_revision'],[d=>{d.models[0].provider_id='missing'},'missing_model'],[d=>{d.models.push(d.models[0])},'duplicate_model']]){const d=make();mutate(d);assert.throws(()=>review(d),{code})}
  const d=make();const hidden=structuredClone(providers);hidden[0].models[0].hidden=true;assert.throws(()=>inspectCapabilityImport(d,groups,hidden),{code:'hidden_model'})
})
test('v2 sparse documents still work and do not imply completeness',()=>{
  const d=make();d.schema_version='kiro-byo-model-capabilities/v2';d.ai_fill_guide=capabilityAiGuide(groups);d.models=d.models.map(({research,...rest})=>({...rest,proposals:[]}));d.models[0].proposals.push({field:'context_window',value:2000,sources:[source]});const r=review(d)[0];assert.equal(r.research,undefined);assert.equal(r.changes[0].value,2000)
  d.models[0].proposals[0].value=null;assert.throws(()=>review(d),{code:'value'})
})

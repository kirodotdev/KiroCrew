import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {routeReasoningPlan} from '../ui/records_sync.mjs'
import {readFileSync} from 'node:fs'
test('root preview is selected deployment even when omitted in candidates',()=>{
  assert.deepEqual(routeReasoningPlan({provider_id:'p',resolved_model:'m',planned_thinking:'off',planned_effort:'default',candidates:[{provider_id:'q',model:'m',planned_thinking:'on',planned_effort:'max'}]}),{thinking:'off',effort:'default'})
})
test('legacy records match both provider and model and never use actual turn controls',()=>{
  const d={provider_id:'p',resolved_model:'m',thinking_mode:'off',effort:'max',candidates:[{provider_id:'q',model:'m',planned_thinking:'on',planned_effort:'max'},{provider_id:'p',model:'m',planned_thinking:'on',planned_effort:'low'}]}
  assert.deepEqual(routeReasoningPlan(d),{thinking:'on',effort:'low'})
  d.candidates.pop()
  assert.deepEqual(routeReasoningPlan(d),{thinking:null,effort:null})
})
test('records replace two card fields without removing raw diagnostics',()=>{
  const src=readAllUi()
  const route=src.slice(src.indexOf('  const routing=()=>h(Panel'),src.indexOf('  const recovery=()=>h(Panel'))
  assert.ok(route.includes('records.route.planned_thinking'))
  assert.ok(route.includes('records.route.planned_effort'))
  assert.ok(!route.includes('sig.risk')&&!route.includes('sig.verification_value'))
  assert.ok(route.includes('JSON.stringify(d,null,2)'))
})
test('route summary has exactly six facts even on fallback and legacy events; raw audit is intact',()=>{
  const src=readAllUi()
  const route=src.slice(src.indexOf('  const routing=()=>h(Panel'),src.indexOf('  const recovery=()=>h(Panel'))
  const code=route.slice(route.indexOf('      const audit='),route.indexOf('      const percent='))
  const get=new Function('d','form','tr','resolveModel','resolveProvider','ms','recordNumber',code+'\nreturn facts')
  for(const audit of [{status:'ai',judge_model:'m',elapsed_ms:823,input_tokens:817,output_tokens:15,attempted:true,queue_ms:0,upstream_ms:823,http_status:200},{status:'fallback',judge_model:'m',reason:'invalid_decision',elapsed_ms:1354,input_tokens:359,output_tokens:32,decision_validation:'illegal_controls',attempted:true}, {status:'local'}, {status:'skipped',configured_model:'m',attempted:false}, undefined]){
    const data={form_decision:audit,provider_id:'p',resolved_model:'target'}
    const facts=get(data,'Strong',x=>x,(_p,m)=>m,p=>p,x=>`${x} ms`,String)
    assert.equal(facts.length,6)
    assert.equal(facts[1][1],'target')
    if(audit?.status==='fallback')assert.match(facts[3][1],/invalid_decision/)
    if(audit?.status==='ai')assert.equal(facts[5][1],'823 ms · 832 Token')
  }
  assert.ok(route.includes('JSON.stringify(d,null,2)'))
})

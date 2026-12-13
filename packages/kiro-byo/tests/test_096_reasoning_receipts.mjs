import test from 'node:test'
import assert from 'node:assert/strict'
import {requestReasoningDetails} from '../ui/records_sync.mjs'

test('concrete default and manual remain distinct from form auto',()=>{
  for(const mode of ['default','manual','auto']){
    const result=requestReasoningDetails({requested_effort_mode:mode,requested_effort_level:mode==='auto'?'':'high',reasoning_calls:[{thinking:'on',effort:'high',thinking_preference:'auto'}]})
    assert.equal(result.effortMode,mode)
    assert.equal(result.effortLevel,mode==='auto'?null:'high')
    assert.deepEqual(result.actualEffort,['high'])
  }
})
test('multiple completed controls visible with or without individual rows',()=>{
  const r=requestReasoningDetails({requested_effort_mode:'auto',reasoning_calls:[],reasoning_call_count:9,reasoning_completed_modes:['off','on'],reasoning_completed_efforts:['inactive','low','max']})
  assert.equal(r.omitted,9)
  assert.deepEqual(r.actualThinking,['off','on'])
  assert.deepEqual(r.actualEffort,['inactive','low','max'])
})
test('old summary remains labeled legacy and does not use route plan as evidence',()=>{
  const r=requestReasoningDetails({thinking_mode:'on',effort:'mixed',route_diagnostics:{planned_effort:'max'}})
  assert.equal(r.recorded,false)
  assert.equal(r.effortMode,null)
  assert.deepEqual(r.actualEffort,['mixed'])
})
test('no completed calls never invent a level from plan or session default',()=>{
  const r=requestReasoningDetails({requested_effort_mode:'default',requested_effort_level:'high',reasoning_calls:[],thinking_mode:'on',effort:'high'})
  assert.deepEqual(r.actualThinking,[])
  assert.deepEqual(r.actualEffort,[])
  assert.equal(r.effortLevel,'high')
})

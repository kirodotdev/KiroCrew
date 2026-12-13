import test from 'node:test'
import assert from 'node:assert/strict'
import {modelDisplayName,createModelDisplayResolver,turnModelName,enabledModelCount} from '../ui/model_display.mjs'
const providers=[{id:'deepseek',models:[{id:'deepseek-flash',name:'DeepSeek-V4.1-Flash',display_name:'我的 Flash'}]},{id:'relay',models:[{id:'deepseek-flash',name:'Relay Flash'},{id:'deployment',name:'Managed',invocation_target:'wire-a'},{id:'deployment-b',name:'Other',invocation_target:'shared'},{id:'deployment-c',name:'Other 2',invocation_target:'shared'}]}]
test('same name source for all providers and legacy records',()=>{
  const resolve=createModelDisplayResolver(providers)
  assert.equal(modelDisplayName(providers[0].models[0]),'我的 Flash')
  assert.equal(turnModelName(resolve,{provider_id:'deepseek',served_model:'deepseek-flash'}),'我的 Flash')
  assert.equal(resolve('relay','deepseek-flash'),'Relay Flash')
  assert.equal(resolve('relay','wire-a'),'Managed')
  assert.equal(resolve('relay','shared'),'shared')
  assert.equal(resolve('missing','deepseek-flash'),'deepseek-flash')
  assert.equal(resolve('deepseek','unexpected-version'),'unexpected-version')
})
test('new names propagate, snapshots survive removal without changing IDs',()=>{
  const turn={provider_id:'deepseek',served_model:'deepseek-flash',served_model_name:'Old Flash'}
  assert.equal(turnModelName(createModelDisplayResolver(providers),turn),'我的 Flash')
  assert.equal(turnModelName(createModelDisplayResolver([]),turn),'Old Flash')
  assert.equal(turn.served_model,'deepseek-flash')
  assert.equal(modelDisplayName({id:'x',name:'API Name',display_name:' '}),'API Name')
})

test('provider labels use recorded or configured connection name, never model vendor inference',async()=>{
  const {createProviderDisplayResolver}=await import('../ui/model_display.mjs')
  const resolve=createProviderDisplayResolver([{id:'deepseek',name:'DeepSeek'},{id:'relay',name:'我的中转站'},{id:'qwen',name:'Qwen',enabled:false}])
  assert.equal(resolve('deepseek'),'DeepSeek')
  assert.equal(resolve('relay'),'我的中转站')
  assert.equal(resolve('qwen'),'Qwen')
  assert.equal(resolve('deepseek','Old Connection'),'Old Connection')
  assert.equal(resolve('deleted','Old Relay'),'Old Relay')
  assert.equal(resolve('deleted'),'deleted')
  assert.equal(resolve(''),'—')
  assert.equal(resolve('deepseek','  '),'DeepSeek')
  assert.equal(resolve('','Unbound'),'—')
})

test('enabled models exclude hidden models and disabled providers, including all-hidden and duplicate IDs',()=>{
  const rows=[{id:'p',models:[{id:'m'},{id:'special',agent_candidate:false},{id:'hidden',hidden:true}]},{id:'q',enabled:false,models:[{id:'m'}]}]
  assert.equal(enabledModelCount(rows),2)
  rows[1].enabled=true; assert.equal(enabledModelCount(rows),3)
  rows[0].models[2].hidden=false; assert.equal(enabledModelCount(rows),4)
  rows[0].models.forEach(m=>m.hidden=true); rows[1].enabled=false
  assert.equal(enabledModelCount(rows),0)
  assert.equal(enabledModelCount([]),0)
})

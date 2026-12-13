import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {createThinkingWriteQueue,mergeConfirmedThinking} from '../ui/thinking_queue.mjs'

const ui=readAllUi()

function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no});return {promise,resolve,reject}}
const flush=()=>new Promise(resolve=>setImmediate(resolve))

test('thinking click previews synchronously and serializes latest intent without full status reload',async()=>{
  const waits=[],writes=[],previews=[],commits=[],failures=[]
  const q=createThinkingWriteQueue({
    write:(model,mode)=>{writes.push([model,mode]);const w=deferred();waits.push(w);return w.promise},
    preview:(model,mode)=>previews.push([model,mode]),
    committed:(model,mode,result)=>commits.push([model,mode,result]),
    failed:(model,e)=>failures.push([model,e.message])
  })
  q.choose('provider/model','on')
  assert.deepEqual(previews,[['provider/model','on']]); assert.deepEqual(writes,[['provider/model','on']])
  q.choose('provider/model','off');q.choose('provider/model','auto')
  assert.deepEqual(previews.map(x=>x[1]),['on','off','auto'])
  assert.equal(writes.length,1)
  waits[0].resolve({value:'on'});await flush()
  assert.deepEqual(writes,[['provider/model','on'],['provider/model','auto']])
  waits[1].resolve({value:'auto'});await flush()
  assert.deepEqual(commits.map(x=>x[1]),['auto']);assert.deepEqual(failures,[])
})

test('failed latest thinking write rolls back UI, without a whole snapshot refresh',async()=>{
  const previews=[],errors=[];const q=createThinkingWriteQueue({
    write:async()=>{throw Error('backend refused')},
    preview:(...x)=>previews.push(x),committed:()=>assert.fail('cannot commit'),
    failed:(model,e,confirmed)=>errors.push({model,error:e.message,confirmed})
  })
  q.choose('p/m','off');await flush()
  assert.equal(errors.length,1);assert.equal(errors[0].error,'backend refused')
  assert.equal(previews.length,1)
})

test('confirmed thinking update changes only matching model without losing other provider data',()=>{
  const data={mode:{pack:'tiga'},providers:[{id:'p',name:'Provider',models:[{id:'a',thinking_preference:'auto',display_name:'A'},{id:'b',thinking_preference:'on'}]},{id:'q',models:[]}]}
  const saved={id:'p',models:[{id:'a',thinking_preference:'off'}]}
  const next=mergeConfirmedThinking(data,'p','a',saved)
  assert.equal(next.providers[0].models[0].thinking_preference,'off')
  assert.equal(next.providers[0].models[0].display_name,'A')
  assert.equal(next.providers[0].models[1],data.providers[0].models[1])
  assert.equal(next.providers[1],data.providers[1])
  assert.equal(next.mode,data.mode)
  assert.equal(data.providers[0].models[0].thinking_preference,'auto')
  assert.throws(()=>mergeConfirmedThinking(data,'p','missing',saved),/not confirmed/)
})

test('model thinking commit path is not coupled to full /status refresh',()=>{
  const target=ui.slice(ui.indexOf('  const setThinking='),ui.indexOf('  // A user-set display name',ui.indexOf('  const setThinking=')))
  assert.ok(target.includes('createThinkingWriteQueue')||target.includes('thinkingQueueRef'))
  assert.ok(!target.includes('await onReload()'))
  assert.ok(!target.includes('alert('))
  assert.ok(ui.includes('onThinkingSaved:')||ui.includes('onThinkingSaved='))
})

test('two model rows save independently and a later failed selection preserves last confirmed value',async()=>{
  const waits=new Map(),events=[]
  const queue=createThinkingWriteQueue({
    write:(key,mode)=>{const pending=deferred();waits.set(key+':'+mode,pending);events.push(['write',key,mode]);return pending.promise},
    preview:(key,mode)=>events.push(['preview',key,mode]),
    confirmed:(key,mode)=>events.push(['confirmed',key,mode]),
    committed:(key,mode)=>events.push(['committed',key,mode]),
    failed:(key,error)=>events.push(['failed',key,error.message])
  })
  queue.choose('p/a','on');queue.choose('p/b','off');queue.choose('p/a','auto')
  assert.ok(waits.has('p/a:on')&&waits.has('p/b:off'))
  waits.get('p/b:off').resolve({value:'off'});await flush()
  assert.ok(events.some(row=>row[0]==='committed'&&row[1]==='p/b'))
  waits.get('p/a:on').resolve({value:'on'});await flush()
  assert.ok(events.some(row=>row[0]==='confirmed'&&row[1]==='p/a'&&row[2]==='on'))
  assert.ok(waits.has('p/a:auto'))
  waits.get('p/a:auto').reject(Error('network error'));await flush()
  assert.ok(events.some(row=>row[0]==='failed'&&row[1]==='p/a'))
  assert.ok(!events.some(row=>row[0]==='committed'&&row[1]==='p/a'))
})

test('malformed confirmation cannot overwrite a valid model Thinking preference',()=>{
  const status={providers:[{id:'p',models:[{id:'a',thinking_preference:'on'}]}]}
  for(const bad of [undefined,null,'invalid',false,{}]){
    const saved={id:'p',models:[{id:'a',thinking_preference:bad}]}
    assert.throws(()=>mergeConfirmedThinking(status,'p','a',saved),/not confirmed/)
    assert.equal(status.providers[0].models[0].thinking_preference,'on')
  }
})

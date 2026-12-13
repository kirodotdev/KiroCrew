import test from 'node:test'
import assert from 'node:assert/strict'
import {reorderVisibleModelIds,orderedProviderModels,edgeScrollVelocity,createModelOrderQueue} from '../ui/model_order.mjs'
import {inspectPluginZip} from '../ui/plugin_zip_picker.mjs'

const tick=()=>new Promise(resolve=>setImmediate(resolve))
const file=(name,bytes)=>({name,size:bytes.length,slice:(_start,end)=>({arrayBuffer:async()=>Uint8Array.from(bytes.slice(0,end)).buffer})})

for(const [name,source,target,after,expected] of [
  ['one down','b','c',true,['a','c','b','d','e','f']],
  ['one up','c','b',false,['a','c','b','d','e','f']],
  ['long down','a','f',true,['b','c','d','e','f','a']],
  ['long up','f','a',false,['f','a','b','c','d','e']],
])test('visible '+name,()=>{
  assert.deepEqual(reorderVisibleModelIds(['a','b','c','d','e','f'],['a','b','c','d','e','f'],source,target,after),expected)
})
test('hidden rows occupy identical slots, other provider untouched, no duplicates',()=>{
  const all=['a','secret1','b','c','secret2','d']
  const reordered=reorderVisibleModelIds(all,['a','b','c','d'],'d','a',false)
  assert.deepEqual(reordered,['d','secret1','a','b','secret2','c'])
  assert.deepEqual(reorderVisibleModelIds(all,['a','b','c','d'],'d','secret1',false),null)
  assert.deepEqual(reorderVisibleModelIds(all,['a','b','c','d'],'d','d',false),null)
  assert.equal(new Set(reordered).size,reordered.length)
  const provider={id:'first',models:all.map(id=>({id,enabled:id!=='secret1',metadata:{id}}))}
  assert.deepEqual(orderedProviderModels(provider,{first:reordered}).map(m=>m.id),reordered)
  assert.equal(orderedProviderModels(provider,{first:reordered})[0],provider.models[5])
  assert.deepEqual(orderedProviderModels(provider,{another:['x']}).map(m=>m.id),all)
  assert.deepEqual(orderedProviderModels(provider,{first:['a','b']}).map(m=>m.id),all)
})
test('auto-scroll accelerates near both edges, interior has no velocity',()=>{
  assert.equal(edgeScrollVelocity(200,0,500),0)
  assert.ok(edgeScrollVelocity(1,0,500)<edgeScrollVelocity(55,0,500)&&edgeScrollVelocity(55,0,500)<0)
  assert.ok(edgeScrollVelocity(499,0,500)>edgeScrollVelocity(450,0,500)&&edgeScrollVelocity(450,0,500)>0)
  assert.equal(edgeScrollVelocity(5,0,0),0)
})
test('optimistic render before save returns; last durable state retained after reload',async()=>{
  const writes=[],views=[]
  const queue=createModelOrderQueue(async(id,order,expected)=>{writes.push({id,order,expected})},(id,ids)=>views.push({id,ids}),()=>assert.fail('unexpected error'))
  queue.enqueue('a',['1','2','3'],['2','1','3'])
  assert.deepEqual(views.at(-1).ids,['2','1','3'])
  await tick()
  assert.deepEqual(writes,[{id:'a',order:['2','1','3'],expected:['1','2','3']}])
  assert.deepEqual(queue.displayed('a'),writes[0].order)
})
test('failed first save rolls back, no old request follows it',async()=>{
  const views=[],errors=[]
  const queue=createModelOrderQueue(async()=>{throw Error('disk denied')},(id,ids)=>views.push(ids),(_,e)=>errors.push(e.message))
  queue.enqueue('a',['a','b'],['b','a'])
  await tick()
  assert.deepEqual(views,[['b','a'],['a','b']])
  assert.deepEqual(errors,['disk denied'])
  assert.deepEqual(queue.displayed('a'),['a','b'])
})
test('rapid reorder requests are serialized and coalesced for one provider',async()=>{
  const writes=[],views=[]
  let resolveFirst
  const first=new Promise(resolve=>{resolveFirst=resolve})
  const queue=createModelOrderQueue(async(id,ids,expected)=>{
    writes.push([id,ids,expected]);if(writes.length===1)await first
  },(id,ids)=>views.push([id,ids]),(_,error)=>assert.fail(error.message))
  queue.enqueue('p',['a','b','c'],['b','a','c'])
  queue.enqueue('p',['b','a','c'],['c','b','a'])
  queue.enqueue('p',['c','b','a'],['a','c','b'])
  assert.equal(writes.length,1)
  assert.deepEqual(views.at(-1),['p',['a','c','b']])
  resolveFirst()
  await tick()
  assert.equal(writes.length,2)
  assert.deepEqual(writes[1],['p',['a','c','b'],['b','a','c']])
  assert.deepEqual(queue.displayed('p'),['a','c','b'])
})
test('two providers write independently',async()=>{
  const seen=[]
  const queue=createModelOrderQueue(async(id,ids)=>{seen.push([id,ids])},()=>{},()=>{})
  queue.enqueue('p',['a','b'],['b','a'])
  queue.enqueue('q',['x','y'],['y','x'])
  await tick()
  assert.deepEqual(seen.map(x=>x[0]),['p','q'])
})
for(const [reason,name,bytes,max] of [
  [null,'Tiga.zip',[0x50,0x4b,3,4,1],1024],
  ['name','bad.zip',[0x50,0x4b,3,4,1],1024],
  ['size','Tiga.zip',[0x50,0x4b,3,4,1],4],
  ['format','Tiga.zip',[0,1,2,3,4],1024],
  ['size','Tiga.zip',[1,2],1024],
])test('ZIP selection validation: '+String(reason),async()=>{
  assert.equal(await inspectPluginZip(file(name,bytes),'Tiga.zip',max),reason)
})

test('idle queue adopts a reloaded provider baseline after external edits',async()=>{
  const writes=[],views=[],errors=[]
  let backend=['a','b']
  const queue=createModelOrderQueue(async(id,order,expected)=>{
    writes.push({id,order,expected})
    assert.deepEqual(expected,backend)
    backend=[...order]
  },(id,ids)=>views.push([id,ids]),(_,error)=>errors.push(error.message))
  queue.enqueue('p',['a','b'],['b','a'])
  await tick()
  // An added model and a different persisted order arrive through /status.
  backend=['a','b','c']
  queue.enqueue('p',['a','b','c'],['c','a','b'])
  await tick()
  assert.deepEqual(writes[1].expected,['a','b','c'])
  assert.deepEqual(backend,['c','a','b'])
  assert.equal(errors.length,0)
  assert.deepEqual(views.at(-1)[1],backend)
})

test('visible reorder validates long lists without mutating input metadata',()=>{
  const all=Array.from({length:1600},(_,i)=>`m${i}`)
  const visible=all.filter((_,i)=>i%5!==0)
  const result=reorderVisibleModelIds(all,visible,visible[0],visible.at(-1),true)
  assert.equal(result.length,all.length)
  assert.deepEqual(all.filter((_,i)=>i%5===0),result.filter((_,i)=>i%5===0))
  assert.equal(new Set(result).size,all.length)
})

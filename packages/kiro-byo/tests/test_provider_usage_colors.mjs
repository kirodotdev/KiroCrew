import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {PROVIDER_USAGE_PALETTE,createUsageColorResolver,usagePresentation,usageShare,usageRowKey} from '../ui/provider_usage_colors.mjs'
import {modelUsageSegments} from '../ui/mode_switch.mjs'
const read=name=>JSON.parse(readFileSync(new URL('../src/kiro_byo/catalog/'+name,import.meta.url),'utf8'))
const presets=read('provider_catalog.v1.json').presets,groups=read('provider_products.v1.json').platform_groups
const providers=presets.map(p=>({id:p.id,preset_id:p.id,platform_id:groups[p.id]||p.id}))
const resolve=createUsageColorResolver(providers)
function luminance(hex){return [1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0)}
function contrast(a,b){const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)}
test('all catalog platforms have agreed colors; no extra presets or plan colors',()=>{
 assert.equal(Object.keys(PROVIDER_USAGE_PALETTE).length,19)
 assert.deepEqual(new Set(Object.keys(PROVIDER_USAGE_PALETTE)),new Set(providers.map(p=>p.platform_id)))
 assert.equal(PROVIDER_USAGE_PALETTE.xiaomi,'#FF6900');assert.equal(PROVIDER_USAGE_PALETTE.qwen,'#8965E8')
})
test('stable per-model tones independent of connection instances, products, ordering, and form',()=>{
 const a={provider_id:'a',model:'deepseek-v4.1-flash'},b={...a,provider_id:'b'}
 const rows=[{id:'a',platform_id:'qwen'},{id:'b',preset_id:'qwen-tokenplan'}]
 const f=createUsageColorResolver(rows),g=createUsageColorResolver([...rows].reverse())
 assert.deepEqual(f(a),f(b));assert.deepEqual(f(a),g(a));assert.notDeepEqual(f(a),resolve({...a,provider_id:'deepseek'}))
 assert.notDeepEqual(f({...a,model:'qwen3.7-plus'}),f({...a,model:'qwen3.8-max'}))
 assert.notEqual(usageRowKey(a),usageRowKey(b))
})
test('all 19 palettes across 50 model IDs maintain graphical contrast on reference themes',()=>{
 for(const p of providers)for(let i=0;i<50;i++){
  const c=resolve({provider_id:p.id,model:`model-${i}`})
  assert.ok(contrast(c.light,'#ffffff')>=3.2);assert.ok(contrast(c.dark,'#303846')>=3.2)
 }
 assert.equal(resolve({provider_id:'deleted-connection',model:'qwen3.7-plus'}).platform,null)
 assert.equal(resolve({provider_id:'__proto__',model:'x'}).platform,null)
})
test('50-model ledger keeps all identities and original shares; ring groups 43 as other',()=>{
 const rows=Array.from({length:50},(_,i)=>({provider_id:'qwen',model:`m${i}`,calls:1,share:1/50}))
 const p=usagePresentation(rows)
 assert.equal(p.head.length,7);assert.equal(p.tail.length,43);assert.equal(p.ringRows.length,8)
 assert.ok(Math.abs(p.other.share-.86)<1e-10)
 assert.equal(new Set([...p.head,...p.tail].map(usageRowKey)).size,50)
 assert.ok(Math.abs(modelUsageSegments(p.ringRows).reduce((a,b)=>a+b.percent,0)-100)<1e-8)
 assert.equal(rows[0].share,.02)
})
test('incomplete or invalid distributions keep list and do not invent pie or count',()=>{
 for(const rows of [[{share:.4}],[{share:null}],[{share:1.2}],[{share:'1'}]]){
  const p=usagePresentation(rows);assert.equal(p.head.length,1);assert.deepEqual(p.ringRows,[])
 }
 const rows=Array.from({length:50},(_,i)=>({share:i===49?null:.01}))
 const p=usagePresentation(rows);assert.equal(p.other.share,null);assert.deepEqual(p.ringRows,[])
 assert.equal(usageShare({share:0}),0)
 assert.equal(usagePresentation([{share:1}]).ringRows.length,1)
})
test('relay-hosted GLM and DeepSeek use Alibaba palette, not author prefix',()=>{
 const f=createUsageColorResolver([{id:'ali',platform_id:'qwen'},{id:'ds',platform_id:'deepseek'},{id:'glm',platform_id:'zhipu'}])
 for(const [model,original] of [['deepseek-v4.1-flash','ds'],['glm-5.4','glm']]){
  const hosted=f({provider_id:'ali',model}),direct=f({provider_id:original,model})
  assert.equal(hosted.platform,'qwen');assert.notEqual(direct.platform,'qwen')
  assert.notEqual(hosted.dark,direct.dark);assert.notEqual(hosted.light,direct.light)
 }
})

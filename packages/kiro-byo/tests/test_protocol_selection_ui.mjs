import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
const ui=readAllUi()
const form=ui.slice(ui.indexOf('function ProviderForm('),ui.indexOf('\nfunction ',ui.indexOf('function ProviderForm(')+1))
const preset={id:'gemini',category:'global',display_name:'Google Gemini',default_base_url:'https://generativelanguage.googleapis.com/v1beta',transport:'gemini-interactions',available:true,requires_api_key:true,transport_options:[{value:'gemini-interactions',label:'Interactions'},{value:'gemini-generate-content',label:'GenerateContent'}]}
function harness(base){
  const states=['gemini','gemini-generate-content',base,'fixture','','',false,false,null,''];let i=0;const calls=[]
  const fn=vm.runInNewContext('('+form+')',{
    useState:v=>[states[i++]??v,()=>{}],useEffect:()=>{},useMemo:fn=>fn(),useRef:v=>({current:v}),tr:x=>x,Spinner:()=>null,
    h:(type,props,...children)=>({type,props:props||{},children}),KSelect:'KSelect',
    api:async (path,opts)=>{calls.push([path,JSON.parse(opts.body)]);return {ok:true,provider:{id:'g'}}}
  })
  const tree=fn({presets:[preset]})
  const find=(n,p)=>!n||typeof n!=='object'?null:p(n)?n:(n.children||[]).map(c=>find(c,p)).find(Boolean)
  return {tree,calls,find:p=>find(tree,p)}
}
test('official protocol choice is passed to both test and save',async()=>{
  const h=harness(preset.default_base_url)
  assert.equal(h.find(n=>n.type==='KSelect'&&n.props.options)?.props.value,'gemini-generate-content')
  await h.find(n=>n.type==='button'&&n.props.className==='ka-btn').props.onClick()
  await h.find(n=>n.type==='button'&&n.props.className==='ka-btn primary').props.onClick()
  assert.equal(h.calls.length,2)
  assert.ok(h.calls.every(([,body])=>body.transport==='gemini-generate-content'))
})
test('relay endpoint does not silently claim native protocol',async()=>{
  const h=harness('https://relay.test/v1')
  assert.equal(h.find(n=>n.type==='KSelect'&&n.props.options),undefined)
  await h.find(n=>n.type==='button'&&n.props.className==='ka-btn').props.onClick()
  assert.ok(!('transport' in h.calls[0][1]))
})

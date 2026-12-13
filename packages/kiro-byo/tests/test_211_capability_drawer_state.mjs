import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const src=readAllUi()
const section=src.slice(src.indexOf('const MODALITIES='),src.indexOf('function ModelsPage('))
// Exercise the actual editor's event handlers using an offline hook/render harness.
// This does not simulate React DOM reconciliation or Windows WebView layout.
function fixture({fail=false,reference=null}={}){
  const slots=[];let cursor=0,layout=[],tree,model={id:'custom/model',name:'Custom Model',edit_revision:'rev1',task_types:['agent_chat'],capabilities:{context_window:100,reasoning:{thinking:{supported:true,can_disable:true},effort:{levels:['low','high','max']}}}},writes=[],notified=0
  const h=(type,props,...children)=>({type,props:props||{},children})
  const useState=initial=>{const n=cursor++;if(!(n in slots))slots[n]=typeof initial==='function'?initial():initial;return [slots[n],v=>{slots[n]=typeof v==='function'?v(slots[n]):v}]}
  const useRef=value=>{const n=cursor++;return slots[n]??(slots[n]={current:value})}
  const useLayoutEffect=fn=>layout.push(fn)
  const useEffect=()=>{}
  const tr=key=>key, KSelect=()=>{}, Modal=()=>{}, Fragment=Symbol(), modelDisplayName=m=>m.name, humanSize=String
  const notifyCrewModeChanged=()=>notified++
  const editor=new Function('h','useState','useRef','useEffect','useLayoutEffect','KSelect','Modal','Fragment','tOptional','modelDisplayName','humanSize','labelModality','notifyCrewModeChanged',section+'\nreturn ModelCapabilityEditor')(h,useState,useRef,useEffect,useLayoutEffect,KSelect,Modal,Fragment,tr,modelDisplayName,humanSize,String,notifyCrewModeChanged)
  const provider={id:'p',name:'P'},leaveGuard={current:null},scroll={scrollTop:0};let nextModel
  const api=async(path,opts)=>{
    if(opts){const payload=JSON.parse(opts.body);writes.push(payload);if(fail)throw Error('write failed');nextModel={...model,edit_revision:'rev2',manual_capabilities:{fields:Object.fromEntries(payload.changes.map(c=>[c.field,c.value])),field_status:Object.fromEntries(payload.changes.map(c=>[c.field,'active']))},capabilities_preview:{...model.capabilities,context_window:200}};return {provider:{models:[nextModel]}}}
    return {providers:[{id:'p',models:[nextModel]}]}
  }
  const walk=(root,pred)=>{if(root==null||typeof root!=='object')return [];if(Array.isArray(root))return root.flatMap(x=>walk(x,pred));return [...(pred(root)?[root]:[]),...walk(root.children,pred),...walk(root.props?.actions,pred)]}
  const render=()=>{cursor=0;layout=[];tree=editor({provider,model,api,tr,reference,embedded:true,leaveGuard,onClose:()=>{},onSaved:async committed=>{model=committed}});const content=walk(tree,n=>n.props?.className==='ka-cap-drawer-content')[0];content.props.ref.current=scroll;layout.forEach(fn=>fn());return tree}
  const find=pred=>walk(tree,pred)[0]
  const button=key=>find(n=>n.type==='button'&&n.children.includes(key))
  const press=async key=>{const b=button(key);assert.ok(b,key);await b.props.onClick();render()}
  const edit=async()=>{await press('adaptive.manual');assert.equal(button('adaptive.manual').props['aria-pressed'],true)}
  const setContext=value=>{const n=find(x=>x.type==='input'&&x.props['aria-label']==='adaptive.field.context_window');assert.ok(n);n.props.onChange({target:{value}});render()}
  const groups=()=>walk(tree,n=>n.props?.className==='ka-cap-v4-section').map(n=>[n.props.key,n.props.defaultOpen])
  render()
  return {render,button,press,edit,setContext,groups,scroll,leaveGuard,writes,tree:()=>tree,notified:()=>notified,refresh:()=>{model={...model,edit_revision:'rev-external',capabilities:{...model.capabilities,context_window:999}};render()},dialog:()=>find(n=>n.type===Modal)}
}
test('clean edit toggle preserves section identity, default collapse and scroll',async()=>{
 const f=fixture(),groups=f.groups();assert.equal(groups.length,8);assert.ok(groups.every(([,open])=>!open));f.scroll.scrollTop=314;await f.edit();assert.deepEqual(f.groups(),groups);assert.equal(f.scroll.scrollTop,314);await f.press('adaptive.manual');assert.equal(f.dialog(),undefined);assert.equal(f.button('adaptive.manual').props['aria-pressed'],false);assert.equal(f.scroll.scrollTop,314)
})
test('direct save verifies persistence and immediately exits manual mode',async()=>{
 const f=fixture();await f.edit();f.setContext('200');f.scroll.scrollTop=400;await f.press('adaptive.save_all');assert.equal(f.button('adaptive.manual').props['aria-pressed'],false);assert.equal(f.button('adaptive.save_all').props.disabled,true);assert.equal(f.scroll.scrollTop,400);assert.equal(f.writes[0].expected_revision,'rev1');assert.equal(f.writes[0].changes[0].value,200);assert.equal(f.notified(),1)
})
test('dirty exit supports keep editing, discard, and save-then-navigate',async()=>{
 const f=fixture();await f.edit();f.setContext('200');await f.press('adaptive.manual');assert.ok(f.dialog());await f.press('adaptive.keep_editing');assert.equal(f.button('adaptive.manual').props['aria-pressed'],true);let left=0;f.leaveGuard.current(()=>left++);f.render();assert.ok(f.dialog());await f.press('adaptive.discard_action');assert.equal(left,1);assert.equal(f.writes.length,0);assert.equal(f.button('adaptive.manual').props['aria-pressed'],false)
 await f.edit();f.setContext('200');f.leaveGuard.current(()=>left++);f.render();const action=f.dialog().props.actions.children.find(n=>n.children.includes('adaptive.save_all'));await action.props.onClick();f.render();assert.equal(left,2);assert.equal(f.writes.length,1);assert.equal(f.button('adaptive.manual').props['aria-pressed'],false)
})
test('failed save does not leave editor or run pending navigation',async()=>{
 const f=fixture({fail:true});await f.edit();f.setContext('200');let left=false;f.leaveGuard.current(()=>left=true);f.render();const save=f.dialog().props.actions.children.find(n=>n.children.includes('adaptive.save_all'));await save.props.onClick();f.render();assert.equal(left,false);assert.equal(f.button('adaptive.manual').props['aria-pressed'],true);assert.equal(f.button('adaptive.save_all').props.disabled,false);assert.equal(f.notified(),0)
})
test('background refresh neither manufactures edits nor replaces original optimistic concurrency revision',async()=>{
 const f=fixture();await f.edit();f.refresh();assert.equal(f.button('adaptive.save_all').props.disabled,true);f.setContext('200');await f.press('adaptive.save_all');assert.equal(f.writes[0].expected_revision,'rev1')
})
test('all internal model navigation shares guard and identity-keyed remount',()=>{
 assert.match(src,/leaveDetail\(\(\)=>setEditing/);assert.match(src,/key:modelSelectionKey\(activeRow.provider.id,activeRow.model.id\)/);assert.match(src,/const openModelProvider=id=>leaveModels/);assert.match(src,/leaveGuard:modelLeaveGuard/);assert.match(src,/leaveModels\(\(\)=>\{/)
})

test('public metadata is labelled, does not override deployment facts or populate manual drafts',async()=>{
 const f=fixture({reference:{fields:{context_window:1048576,max_output_tokens:131072,tool_use:true,structured_outputs:true}}});
 const auto=JSON.stringify(f.tree());assert.match(auto,/131072 · adaptive.metadata_short/);assert.match(auto,/adaptive.metadata_reference/);assert.doesNotMatch(auto,/1048576/);
 await f.edit();const manual=JSON.stringify(f.tree());assert.doesNotMatch(manual,/131072/);assert.equal(f.writes.length,0);
})

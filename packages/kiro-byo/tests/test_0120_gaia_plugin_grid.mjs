import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {WORKSPACE_COPY} from '../ui/ux_locale_fallback.mjs'
const src=readAllUi()
const section=src.slice(src.indexOf('  const modeCards='),src.indexOf('  // Source mode stays visible'))
const picker=src.slice(src.indexOf('function PluginZipField('),src.indexOf('function SettingsPage('))
const h=(tag,props,...children)=>typeof tag==='function'?tag({...props,children}):({tag,props:props||{},children})
const nodes=(v)=>v&&typeof v==='object'?[v,...(v.children||[]).flatMap(nodes)]:[]
const render=new Function('h','tr','modePluginInfo','modePluginBusy','modePluginFiles','zipValidation','choosePluginZip','modePluginAction','modePluginMessage',picker+section+';return plugins')
for(const locale of ['zh-CN','zh-TW','en','ja','ko']){
 const d=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
 const tr=(key,args={})=>{assert.ok(d[key],key);return d[key].replace(/\{(v\d+)\}/g,(_,k)=>args[k]??'')}
 test(`${locale}: three real slots and one inert reserved slot`,()=>{
  const rows=[{id:'gaia',installed:true,enabled:true},{id:'dyna',installed:true,enabled:false},{id:'tiga',installed:true,enabled:true}]
  for(const state of [null,{plugins:rows},{plugins:[rows[0]]}]){
   const tree=render(h,tr,state,'',{},{},()=>{},()=>{},'')
   const cards=nodes(tree).filter(n=>n.props?.className?.split(' ').includes('ka-plugin-card'))
   assert.deepEqual(cards.map(n=>n.props.key),['tiga','dyna','gaia','reserved'])
   assert.ok(nodes(cards[2]).some(n=>n.children?.includes(d['plugin.gaia_name'])))
   assert.ok(nodes(cards[3]).every(n=>n.tag!=='button'&&n.tag!=='input'&&!n.props.onClick))
   assert.ok(nodes(cards[3]).some(n=>n.children?.includes(d['plugin.reserved_help'])))
  }
  for(const form of ['v1','v2','sv','ssv'])for(const key of ['short','model_strategy'])assert.ok(d[`mode.gaia.${form}.${key}`])
  for(const suffix of ['','_medium','_compact']){const k='mode.gaia.sidebar_description'+suffix;assert.equal(d[k],WORKSPACE_COPY[locale][k])}
 })
}

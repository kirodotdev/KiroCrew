import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {uiCopy,workspaceCopy,RECORD_METRIC_FALLBACK} from '../ui/ux_locale_fallback.mjs'
const source=readAllUi()
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')
const page=source.slice(source.indexOf('function RecordsPage('),source.indexOf('function PluginZipField('))
// Execute the same tr function as the app, not a substitute dictionary lookup.
const makeTr=new Function('uiCopy','workspaceCopy','ACTIVE_UI_LOCALE','ACTIVE_MESSAGES','EN_MESSAGES',source.slice(source.indexOf('function tr('),source.indexOf('function tOptional('))+'\nreturn tr')
test('runtime record metric translations survive stale backend payloads in five languages',()=>{
 for(const locale of Object.keys(RECORD_METRIC_FALLBACK)){
  const dictionary=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
  const en=RECORD_METRIC_FALLBACK.en
  for(const key of Object.keys(en)){
   assert.equal(RECORD_METRIC_FALLBACK[locale][key],dictionary[key])
   for(const active of [{},{[key]:key},{[key]:' '},dictionary]){
    assert.equal(makeTr(uiCopy,workspaceCopy,locale,active,en)(key),dictionary[key],`${locale}:${key}`)
   }
   assert.equal(makeTr(uiCopy,workspaceCopy,locale,{[key]:'Custom label'},en)(key),'Custom label')
  }
 }
})
test('all record tabs share one card, with the request count in its fixed navigation',()=>{
 const workspace=page.slice(page.indexOf("h('section',{className:'ka-record-workspace'}"),page.lastIndexOf('groupDrawer'))
 assert.ok(workspace.includes("h('div',{className:'ka-record-tabbar'},h(Tabs"))
 assert.ok(workspace.includes("tab==='requests'?h('span',{className:'ka-record-count ka-muted'}"))
 assert.ok(workspace.includes("h('div',{className:'ka-record-body'},body)"))
 assert.ok(page.includes("const requests=()=>h(Panel,{className:'fill ka-requests-panel'}"))
 assert.ok(css.includes('.ka-record-page{gap:16px}'))
 assert.ok(css.includes('td{text-align:center;vertical-align:middle}'))
})
test('capability drawer removes redundant automatic and manual explanations',()=>{
 const drawer=source.slice(source.indexOf('function ModelCapabilityEditor('),source.indexOf('function ModelsPage('))
 for(const key of ['adaptive.auto_note','adaptive.manual_note','adaptive.unchecked_unknown','adaptive.user_claim','adaptive.field_source_short','ui.965be4248d2f','provider.manage.undeclared','provider.manage.manual_unverified']) assert.ok(!drawer.includes(key),key)
 assert.ok(drawer.includes('adaptive.stale'))
})

test('all five embedded record panels omit redundant headings and descriptions',()=>{
 for(const [start,end] of [['const runtime=()=>','const formLabel='],['const requests=()=>','const routing=()=>'],['const routing=()=>','const recovery=()=>'],['const recovery=()=>','const workview=()=>'],['const workview=()=>','const body=tab']]){
  const block=page.slice(page.indexOf(start),page.indexOf(end,page.indexOf(start)));
  assert.match(block,/h\(Panel,\{className:'fill[^']*'\}/);
  assert.doesNotMatch(block,/h\(Panel,\{[^}]*\b(?:title|description):/);
 }
 assert.ok(page.includes("tr('ux.recovery.no_entries')"));
 assert.ok(page.includes("tr('ux.recovery.no_entries_detail')"));
 assert.ok(page.includes("tr('ux.work.empty_title')"));
})

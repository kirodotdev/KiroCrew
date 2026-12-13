import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {UX_LOCALE_FALLBACK,uiCopy} from '../ui/ux_locale_fallback.mjs'

const source=readAllUi()
const records=source.slice(source.indexOf('function RecordsPage('),source.indexOf('\nfunction PluginZipField('))
const languages=['zh-CN','zh-TW','en','ja','ko']

test('UX labels survive an old backend locale bundle, all five languages',()=>{
 for(const locale of languages){
  for(const key of ['ux.runtime.title','ux.runtime.description','ux.recovery.title','ux.recovery.no_entries','ux.work.title','ux.work.empty_title','ux.work.diagnostics','records.center.crew_context_note']){
   const translated=uiCopy(key,locale,{},{});
   assert.ok(translated && translated!==key,`${locale}:${key}`)
  }
  assert.equal(uiCopy('ux.runtime.title',locale,{'ux.runtime.title':'Dynamic label'},{}),'Dynamic label')
 }
})

test('record request source is separate from strategy details',()=>{
 assert.ok(records.includes('formLabel(selectedTurn)'))
 assert.ok(records.includes('sourceLabel(t)'))
 assert.ok(records.includes('selectionSourceZh(selectedTurn.selection_source)'))
 assert.ok(!records.includes('selectionSourceZh(t.selection_source)'))
 assert.ok(!records.includes("${tr('records.center.background')} Auto · ${tr('records.center.policy_reference')}"))
 assert.ok(records.includes('catalogPolicyName(modeCatalog,f.pack,f.policy)'))
})

test('Crew current context and BYO cumulative usage are not silently conflated',()=>{
 for(const locale of languages){
  assert.ok(UX_LOCALE_FALLBACK[locale]['records.center.crew_context_note'].length>80)
 }
 assert.ok(!records.includes("tr('records.center.crew_context_note')"))
 assert.ok(!records.includes('ka-record-context-note'))
 assert.ok(records.includes("tr('records.center.cache_note')"))
})

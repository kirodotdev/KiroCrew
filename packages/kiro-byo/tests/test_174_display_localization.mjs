import assert from 'node:assert/strict'
import {readAllUi} from './_ui_sources.mjs'
import {readFileSync} from 'node:fs'
import test from 'node:test'
import {inspectCapabilityImport} from '../ui/model_capability_json.mjs'

const ui=readAllUi()
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')

test('historical traces and settings use the full English form label from the stable ID',()=>{
  const records=ui.slice(ui.indexOf('function RecordsPage('),ui.indexOf('function PluginZipField('))
  assert.ok(records.includes('catalogPolicyName(modeCatalog,d.pack,d.policy,d.policy_label)'))
  assert.ok(!records.includes('.replace(/ Type$/'))
  assert.match(ui,/function modePolicyName\(mode\)\{return canonicalFormName\(mode\?\.policy,/)
})

test('provider list supplement labels come from locale resources',()=>{
  for(const key of ['provider.manage.add_ids','provider.manage.ids_field','provider.manage.save_ids']){
    assert.ok(ui.includes(`tr('${key}')`),key)
  }
})

test('an invalid JSON template carries a translation key without weakening validation',()=>{
  assert.throws(()=>inspectCapabilityImport({schema_version:'obsolete'},[],[]),{
    name:'CapabilityImportError',code:'schema_version',
  })
})

test('Tasks keeps schedules and model settings; source filters live only in Records',()=>{
  assert.match(css,/grid-template-areas:"schedules models";/)
  assert.match(css,/grid-template-areas:"schedules" "models";/)
  assert.match(css,/grid-template-rows:minmax\(0,1fr\);/)
  const zh=JSON.parse(readFileSync(new URL('../src/kiro_byo/locales/zh-CN.json',import.meta.url),'utf8'))
  assert.equal(zh['task_view.background_model'],'后台模型')
  const tasks=readFileSync(new URL('../ui/tasks_page.mjs',import.meta.url),'utf8')
  // the background model value is normalised through backgroundPin before use
  assert.ok(tasks.includes('const configuredBackground=backgroundPin(background.model)'))
  assert.ok(tasks.includes('expected_model:configuredBackground'))
  assert.ok(!tasks.includes('ka-task-source-list'))
  assert.ok(ui.includes('const filterGroups=Object.keys(RECORD_SOURCE_GROUPS)'))
})

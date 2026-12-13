import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
const src=readAllUi()

test('cold status preview and full status start in the same tick',()=>{
  const boot=src.slice(src.indexOf('let mounted=true\n    // Start both'),src.indexOf('return()=>{mounted=false;localeCoordinatorRef.current?.cancel()}'))
  assert.ok(boot.indexOf("api('/status/preview')")<boot.indexOf('loadStatus().catch'))
  assert.ok(!boot.includes("await api('/status/preview')"))
  assert.ok(boot.includes('fullStatusCommitted.current'))
  assert.ok(boot.includes('(!previous||previous.partial)?preview:previous'))
})

test('Records loads turns first and reuses the full snapshot on revisit',()=>{
  const app=src.slice(src.indexOf('function KiroByoAppBody()'))
  assert.ok(app.includes("api('/records/quick')"))
  assert.ok(app.includes("loadQuickRecords().catch(()=>{}).finally(()=>{"))
  assert.ok(app.includes("if(active)loadDashboard().catch(()=>{})"))
  assert.ok(app.includes("return()=>{active=false;clearInterval(timer);"))
  assert.ok(app.includes("if(!dashboardUpdatedAt.current)"))
  assert.ok(src.includes("api('/records/revision')"))
  assert.ok(app.includes("await readRevision()"))
  assert.ok(app.includes('dataReadVersions.current.quick=(dataReadVersions.current.quick||0)+1'))
  assert.ok(app.includes('if(dashboardUpdatedAt.current!==startedAt)return'))
})

test('Records builds only the selected tab and displays a truthful loading notice',()=>{
  const records=src.slice(src.indexOf('function RecordsPage('),src.indexOf('function PluginZipField('))
  for(const name of ['runtime','requests','routing','recovery','workview']){
    assert.match(records,new RegExp(`const ${name}=\\(\\)=>(?:h\\(Panel,|\\{)`))
  }
  assert.ok(records.includes("useState('requests'),[runtimeScope"))
  assert.ok(!records.includes("{id:'all',label:tr('records.center.overview')}"))
  assert.ok(!records.includes('const all=()=>'))
  assert.ok(records.includes("tab==='work'?workview():requests()"))
  assert.ok(src.includes("if(tab==='overview')body=h(OverviewPage"))
  assert.ok(records.includes("loading&&!error?h('div',{className:'ka-note',role:'status'"))
})

import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {WORKSPACE_CSS} from '../ui/workspace.mjs'
import {modelUsageSegments} from '../ui/mode_switch.mjs'
const ui=readAllUi()
const modesPage=readFileSync(new URL('../ui/modes_page.mjs',import.meta.url),'utf8')
const tasksPage=readFileSync(new URL('../ui/tasks_page.mjs',import.meta.url),'utf8')
test('brand subline spans available rail and mode description has natural height',()=>{
  assert.match(WORKSPACE_CSS,/\.ka-side \.ka-brand-copy small\{grid-column:1\/-1;white-space:normal;overflow:visible;text-overflow:clip/)
  assert.match(WORKSPACE_CSS,/\.ka-side-config-desc\{[^}]*display:block;[^}]*height:auto;[^}]*max-height:none;[^}]*overflow:visible/)
  assert.match(WORKSPACE_CSS,/\.ka-side-config\{margin:0;padding:14px 12px;flex:0 0 auto/)
  assert.doesNotMatch(WORKSPACE_CSS,/ka-side-config-desc\{[^}]*-webkit-line-clamp:[23]/)
})
test('mode selector and model affordance reuse existing action and drawer',()=>{
  assert.match(ui,/className:'ka-mode-segment'/)
  assert.match(ui,/onClick:\(\)=>changePack\(p.id\)/)
  assert.match(ui,/className:'ka-model-open-indicator'/)
  assert.match(ui,/onSelectMode\(value,policy\)/)
})
test('ring renders only complete real distributions with unchanged percentages',()=>{
  assert.deepEqual(modelUsageSegments([{share:.7},{share:.3}]),[{percent:70,start:0,index:0},{percent:30,start:70,index:1}])
  assert.deepEqual(modelUsageSegments([{share:1},{share:0}]),[{percent:100,start:0,index:0}])
  for(const bad of [[],[{share:null}],[{share:.6}],[{share:1.2}],[{share:-.1},{share:1}],[{share:'1'}],Array(9).fill({share:1/9})]) assert.equal(modelUsageSegments(bad),null)
})

test('mode saves stay silent while failure and host sync notices remain visible',()=>{
  const modes=modesPage
  assert.doesNotMatch(modes,/mode\.save_pending/)
  assert.match(modes,/className:'ka-mode-feedback'/)
  assert.match(ui,/className:'ka-page-actions'\},headerNotice\?h\(HeaderNotice/)
  assert.match(ui,/tr\('mode.save_failed_rollback'/)
  assert.match(ui,/role:error\?'alert':'status'/)
  assert.match(ui,/setModeOverride\(null\);setModeSaving\(false\);setModeError/)
})

test('mode totals stay above local scroll and empty totals are zero',()=>{
  assert.match(ui,/displayCount=hasActualCalls\?providerCalls.calls:\(usage.turns\?\?0\)/)
  assert.match(ui,/displayCount===0\?tr\('ui.0cc05a38ad9b',\{v0:0\}\)/)
  assert.match(ui,/className:'ka-scroll ka-mode-usage-scroll'/)
  assert.match(WORKSPACE_CSS,/ka-mode-usage-summary\{flex:0 0 auto\}/)
  assert.match(WORKSPACE_CSS,/ka-mode-usage-scroll\{[^}]*overflow-y:auto/)
})
test('raw route data has a bounded scroll region and all request cells share gutters',()=>{
  assert.match(WORKSPACE_CSS,/ka-raw-event>pre\{[^}]*max-height:[^}]*overflow:auto;overscroll-behavior:contain/)
  assert.match(WORKSPACE_CSS,/nth-child\(n\)\{padding:8px 10px;text-align:center/)
  assert.match(ui,/const judge=audit.judge_model&&audit.attempted!==false\?resolveModel/); assert.ok(ui.includes("['local','ai','fallback','skipped'].includes(status)"))
})

test('mode summary is outside scrolling report and selected nav icon is circular',()=>{
  const modes=modesPage
  assert.ok(modes.indexOf("className:'ka-mode-usage-summary'")<modes.indexOf("className:'ka-scroll ka-mode-usage-scroll'"))
  assert.equal(modes.split("className:'ka-scroll ka-mode-usage-scroll'").length,2)
  assert.equal(modes.split("className:'ka-mode-feedback'").length,2)
  assert.match(WORKSPACE_CSS,/ka-navbtn \.ka-ic\{[^}]*box-sizing:border-box;[^}]*width:22px;[^}]*height:22px;[^}]*flex:0 0 22px;[^}]*border:0;[^}]*border-radius:50%/)
  assert.match(WORKSPACE_CSS,/ka-navbtn.on \.ka-nav-ring\{visibility:visible/)
  assert.match(ui,/className:'ka-nav-ring',cx:11,cy:11,r:10.5/)
})

test('task configuration cards align content at the top without duplicated resolved row',()=>{
  const task=tasksPage
  assert.ok(task.includes('task_decision.title'))
  assert.doesNotMatch(task,/ka-task-background-resolved|task_console\.crew_resolved|resolvedBackground/)
  assert.match(task,/onChange:saveDecision/)
  assert.match(task,/expected_model:configuredBackground/)
  assert.match(WORKSPACE_CSS,/ka-task-models>\.ka-panel-body\{display:flex;flex-direction:column;justify-content:flex-start/)
  assert.match(WORKSPACE_CSS,/grid-template-areas:"schedules models" "activity activity"/)
})

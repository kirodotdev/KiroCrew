import assert from 'node:assert/strict'
import {readAllUi} from './_ui_sources.mjs'
import {readFileSync} from 'node:fs'
import test from 'node:test'

const ui=readAllUi()
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')
const tasks=readFileSync(new URL('../ui/tasks_page.mjs',import.meta.url),'utf8')+readFileSync(new URL('../ui/records_page.mjs',import.meta.url),'utf8')
const settings=ui.slice(ui.indexOf('function SettingsPage('))
const toolbar=ui.slice(ui.indexOf("className:'ka-quiet-search-row ka-model-topbar'"),ui.indexOf("className:'ka-model-workspace'"))

test('account page uses selected-provider split workspace and shared detail renderer',()=>{
  const accounts=ui.slice(ui.indexOf('function AccountsPage('),ui.indexOf('function TasksPage('))
  const view=readFileSync(new URL('../ui/account_view.mjs',import.meta.url),'utf8')
  assert.match(accounts,/accountView\(/)
  assert.match(accounts,/api\('\/accounts'\)/)
  assert.match(view,/ka-account-sidebar/)
  assert.match(view,/ka-account-detail/)
  assert.match(css,/\.ka-account-workspace\{[^}]*grid-template-columns:/s)
})

test('Gaia uses the common mode plugin lifecycle',()=>{
  assert.match(settings,/\['tiga','dyna','gaia'\]\.map/)
  assert.match(settings,/className:'ka-card ka-plugin-card'/)
  for(const action of ["modePluginAction(plugin.id,'toggle'","modePluginAction(plugin.id,'uninstall'","modePluginAction(plugin.id,'install'"]) assert.ok(settings.includes(action))
  assert.ok(!settings.includes('rsiAction('))
})

test('Tasks omits duplicate source card; video jobs remain accessible in Records',()=>{
  assert.match(tasks,/ka-task-dashboard/)
  const taskPage=tasks.slice(0,tasks.indexOf('function VideoJobRecords('))
  assert.doesNotMatch(taskPage,/task_sources\.title/)
  assert.match(ui,/const filterGroups=Object\.keys\(RECORD_SOURCE_GROUPS\)/)
  assert.doesNotMatch(taskPage,/task_view\.activity|api\('\/video-jobs'\)/)
  assert.match(tasks,/api\('\/video-jobs'\)/)
  assert.match(ui,/runtimeScope==='execution'\?h\(VideoJobRecords\)/)
  for(const key of ['expected_model','expected_approval_mode','expected_hide_in_chat']) assert.ok(tasks.includes(key))
  assert.doesNotMatch(tasks,/persistent_session|minimal_context|contextOptions/)
  assert.match(tasks,/role:'switch'/)
})

test('model toolbar has only provider selection, download and upload, on one desktop row',()=>{
  const workspace=readFileSync(new URL('../ui/workspace.mjs',import.meta.url),'utf8')
  assert.match(toolbar,/ka-model-actions/)
  assert.doesNotMatch(toolbar,/ka-model-count/)
  assert.match(workspace,/grid-template-columns:var\(--ka-model-columns\)/)
  assert.equal((toolbar.match(/h\(KSelect/g)||[]).length,1)
  assert.doesNotMatch(toolbar,/taskFilter|abilityOptions|model_filter\.(task_label|ability_label)/)
  assert.ok(toolbar.indexOf('onChange:changeProvider')<toolbar.indexOf('ka-quiet-export'))
  assert.ok(toolbar.indexOf('ka-quiet-export')<toolbar.indexOf('ka-quiet-import'))
  assert.match(toolbar,/M12 3v12/);assert.match(toolbar,/M12 16V4/)
  assert.match(workspace,/grid-template-areas:"search controls"/)
  assert.match(workspace,/grid-template-areas:"search" "controls"/)
})

test('overview and account use the same continuous summary bar',()=>{
  const workspace=readFileSync(new URL('../ui/workspace.mjs',import.meta.url),'utf8')
  assert.match(workspace,/\.ka-root :is\(\.ka-account-page,\.ka-overview-page\)>\.ka-metrics\{gap:0;border:1px/)
  assert.match(workspace,/\.ka-metrics>\.ka-metric\+\.ka-metric\{border-inline-start:1px/)
})

test('execution scope, ordering and completion rely on recorded evidence',async()=>{
  const {groupTrace,stageTrace,traceOutcome}=await import('../ui/execution_view.mjs')
  const rows=[
    {event:'turn.completed',timestamp:6,run_id:'r1',data:{outcome:'error'}},
    {event:'tool.call.completed',timestamp:4,run_id:'r1',data:{status:'completed'}},
    {event:'turn.phase',timestamp:3,run_id:'r1'},
    {event:'provider.round.started',timestamp:2,run_id:'r1'},
    {event:'provider.round.failed',timestamp:5,run_id:'r1'},
    {event:'model.route.selected',timestamp:1,run_id:'r1'},
    {event:'turn.completed',timestamp:7,session_id:'s1',turn_id:'other',run_id:'r2',data:{outcome:'success'}},
    {event:'acp.session.loaded',timestamp:.5,session_id:'s1'},
  ]
  const exact=groupTrace(rows,{group_type:'run',group_id:'r1'})
  assert.equal(exact.length,6)
  assert.deepEqual(stageTrace(exact).map(s=>s.kind),['routing','model','tools','model','result'])
  assert.equal(traceOutcome(exact),'error')
  assert.equal(traceOutcome([{event:'turn.completed',data:{}}]),'')
  assert.equal(traceOutcome([{event:'provider.round.completed',data:{}}]),'')
  assert.equal(groupTrace(rows,{group_type:'session',group_id:'s1'}).length,1)
})

test('task schedules scroll independently without a duplicate sources footer',()=>{
  assert.match(css,/\.ka-task-dashboard \.ka-task-console-scroll\{[^}]*overflow:hidden/)
  const workflow=readFileSync(new URL('../ui/workspace.mjs',import.meta.url),'utf8')
  assert.match(workflow,/\.ka-task-dashboard-grid\{[^}]*flex:1 1 0;min-height:0/)
  assert.match(css,/\.ka-task-dashboard \.ka-task-schedules\.fill>\.ka-panel-body\{[^}]*overflow-y:auto;[^}]*overscroll-behavior-y:contain/)
})

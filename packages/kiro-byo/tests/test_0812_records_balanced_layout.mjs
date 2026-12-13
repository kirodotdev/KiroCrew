import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const src=readAllUi()
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')
const page=src.slice(src.indexOf('function RecordsPage('),src.indexOf('function PluginZipField('))
const table=page.slice(page.indexOf('  const requests='),page.indexOf('  const routing='))
test('records open on requests and keep the system overview separate',()=>{
  assert.ok(page.includes("useState('requests'),[runtimeScope"))
  assert.ok(!page.includes("label:tr('records.center.overview')"))
  assert.ok(src.includes("if(tab==='overview')body=h(OverviewPage"))
})
test('seven columns retain start/end, outcome, provider, source, first/total and visible token metrics',()=>{
  assert.ok(table.includes("['time','model','form','source','outcome','latency','usage']"))
  for(const x of ['t.started_at','t.completed_at','outcomeZh(t.outcome)','providerLabel(t)','sourceLabel(t)','ms(t.total_ms)','t.first_visible_ms',"reportedNumber(t,'input_tokens')","reportedNumber(t,'output_tokens')"])assert.ok(table.includes(x),x)
  assert.ok(table.includes("onClick:()=>openDetail(t)"))
  assert.ok(table.includes('filterGroups.map'))
})
test('readable minimum table width and nonwrapping status and token values',()=>{
  assert.ok(css.includes('min-width:880px'))
  assert.ok(css.includes('.ka-request-table .ka-request-outcome{white-space:nowrap}'))
  assert.ok(css.includes('.ka-request-metrics{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);width:100%;justify-content:center'))
})

test('latency and usage share metric alignment and leave a scrollbar gutter',()=>{
  assert.ok(table.includes("className:'ka-request-metrics ka-request-latency'"))
  assert.ok(table.includes("className:'ka-request-metrics ka-request-usage'"))
  assert.ok(table.includes("tr('records.metric.total')"))
  assert.ok(table.includes("tr('records.metric.first')"))
  assert.ok(css.includes('td.ka-request-metric-cell{vertical-align:middle}'))
  assert.ok(css.includes('scrollbar-gutter:stable;padding-right:6px'))
  assert.ok(css.includes('padding-left:10px;padding-right:10px;text-align:center'))
})

test('metric values precede their labels to their right and retain reported data',()=>{
  assert.ok(table.includes("h('b',null,value),h('span',{className:'ka-muted'},label)"))
  assert.ok(table.includes("h('b',null,ms(t.total_ms)),h('span'"))
  assert.ok(css.includes('.ka-request-metrics>div{display:contents}'))
  assert.ok(css.includes('font-size:11px;white-space:normal;overflow-wrap:anywhere;text-align:left;line-height:17px'))
  assert.ok(css.includes('font-weight:650;text-align:right;white-space:nowrap;line-height:17px'))
})

 test('reasoning remains in summary and detail, not in request rows',()=>{
  const stats=page.slice(page.indexOf('const usage='),page.indexOf('const userFacingSelection='))
  assert.ok(stats.includes("className:'ka-record-reasoning'},h('span',null,tr('ui.c9d3b085e2f4')),h('b'"))
  assert.ok(stats.indexOf('ka-record-reasoning')<stats.indexOf('ka-record-stat-row left top'))
  assert.ok(!table.includes("reportedNumber(t,'reasoning_tokens'"))
  assert.ok(page.includes("reportedNumber(selectedTurn,'reasoning_tokens','reasoning_usage_reported')"))
  assert.ok(table.indexOf("reportedNumber(t,'input_tokens')")<table.indexOf("reportedNumber(t,'output_tokens')"))
  assert.ok(css.includes('.ka-record-stats-card.left{grid-column:1;grid-row:1/4}'))
  assert.ok(css.includes('.ka-record-stats-card.right{grid-column:2;grid-row:2/4}'))
  assert.ok(css.includes('.ka-record-stat-row.top{grid-row:2}'))
  assert.ok(css.includes('.ka-record-stat-row.bottom{grid-row:3;'))
 })
 test('clear controls are visible and destructive operations still require confirmation',()=>{
  assert.ok(page.includes("className:'ka-record-stats-controls'"))
  assert.ok(!page.includes("className:'ka-record-management'"))
  assert.ok(page.includes('if(!confirm(tr(confirmation,{v0:label})))return'))
  assert.ok(page.includes('confirm=erase-all-byo-history'))
  assert.ok(page.includes('HISTORY_TURN_BUSY'))
  assert.ok(page.includes('clearFeedback.message'))
 })

test('numeric and label tracks have shared proportions across request rows',()=>{
  assert.ok(css.includes('grid-template-columns:minmax(0,1fr) minmax(0,1fr);width:100%'))
  assert.ok(css.includes('.ka-record-page .ka-request-usage{grid-template-columns:minmax(0,3fr) minmax(0,2fr)}'))
})

test('summary groups all model usage on the left and execution records on the right',()=>{
  const stats=page.slice(page.indexOf('const usage='),page.indexOf('const userFacingSelection='))
  const row=(key)=>stats.split(`className:'ka-record-stat-row ${key}'`)[1].split("className:'ka-record-stat-row ")[0]
  for(const [key,fields] of [['left top',['s.input_tokens','s.output_tokens']],['left bottom',['s.cached_tokens','s.cache_read_token_share']],['right top',['s.turns','recordSummary.routing']],['right bottom',['recordSummary.runtime','recordSummary.protected_runs']]]){
    for(const field of fields)assert.ok(row(key).includes(field),`${key}: ${field}`)
  }
})

test('reasoning occupies the upper right quadrant with a themed L-shaped divider and centered content',()=>{
  const heading=css.match(/\.ka-record-stats-heading\{([^}]+)\}/)[1]
  const reasoning=css.match(/\.ka-record-reasoning\{([^}]+)\}/)[1]
  assert.match(heading,/grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/)
  assert.match(heading,/align-items:stretch/)
  assert.match(heading,/gap:0;padding:0/)
  assert.match(reasoning,/align-items:center/)
  assert.match(reasoning,/justify-content:center/)
  assert.match(reasoning,/border-left:1px dashed var\(--ka-border-soft\)/)
  assert.match(reasoning,/border-bottom:1px dashed var\(--ka-border-soft\)/)
  assert.doesNotMatch(reasoning,/border-(?:right|top):/)
})

test('outcome and latency headers and cells share a small rightward offset without changing widths',()=>{
  assert.ok(css.includes('.ka-record-page .ka-request-table :is(th,td):nth-child(5){padding-left:14px;padding-right:2px}'))
  assert.ok(css.includes('.ka-record-page .ka-request-table :is(th,td):nth-child(6){padding-left:16px;padding-right:4px}'))
})

test('search, source filter and column header stay fixed while only the row list scrolls',()=>{
  // The requests panel body is a non-scrolling flex column, so the filters
  // stay put instead of scrolling away with the rows.
  assert.ok(css.includes('.ka-record-page .ka-requests-panel.fill>.ka-panel-body{display:flex;flex-direction:column;min-height:0;overflow:hidden}'))
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-request-filters{flex:0 0 auto}'))
  assert.ok(css.includes('.ka-record-page .ka-request-filters{gap:12px;padding-bottom:12px;margin-bottom:3px;border-bottom:1px solid var(--ka-border-soft)}'))
  assert.ok(!table.includes('records.source.retained_note'))
  assert.ok(!table.includes('ka-request-scope'))
  assert.ok(!css.includes('.ka-request-scope'))
  // The table wrap is the only scroll region for the request rows.
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-table-wrap{flex:1 1 0;min-height:0;height:auto;max-height:none;overflow:auto}'))
  // The header stays visible: the table's own thead sticks to the top of that scroller.
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-request-table thead th{position:sticky;top:0;z-index:2;background:var(--ka-surface)}'))
  // The filters and the table wrap are siblings in one scroll-free body, so the
  // header cannot scroll out from under a non-sticky search bar.
  assert.ok(table.indexOf("className:'ka-request-filters'")<table.indexOf("className:'ka-table-wrap'"))
})

test('six source groups are retained and the table shows the concrete source, filterable by group',()=>{
  // Six fixed groups drive the filter dropdown; concrete sources are not collapsed away.
  assert.ok(src.includes("const filterGroups=Object.keys(RECORD_SOURCE_GROUPS)"))
  assert.ok(table.includes('filterGroups.map(value=>({value,label:`${tr(`records.group.${value}`)} (${groupCounts[value]||0})`}))'))
  // Each row's source column renders the concrete source label, not just its group.
  assert.ok(table.includes("'aria-label':sourceLabel(t)"))
  assert.ok(table.includes("className:'ka-record-source-purpose'"))
  assert.ok(table.includes("label.slice(0,separator)")&&table.includes("label.slice(separator+3)"))
  assert.ok(src.includes("const sourceLabel=t=>{const base=tr(`records.source.${sourceKey(t)}`)"))
  assert.ok(src.includes("utilityCopy(t.request_utility_purpose,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES)"))
  // Filtering compares the row's group to the chosen group, so a group filter keeps every concrete source under it.
  assert.ok(src.includes("requestSource==='all'||sourceGroup(t)===requestSource"))
})

test('request separator belongs to scrolling rows instead of sticky headers',()=>{
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-request-table{border-collapse:separate;border-spacing:0}'));
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-request-table thead th{border-bottom:0}'));
  assert.ok(css.includes('.ka-record-page .ka-requests-panel .ka-request-table tbody tr:first-child td{border-top:1px solid var(--ka-border-soft)}'));
});

 test('request rows show provider and form, with strategy evidence in the drawer',()=>{
  assert.ok(page.includes("const providerLabel=t=>`${tr('records.center.provider')} · ${turnProvider(t)}`"))
  assert.ok(table.includes('providerLabel(t)'))
  assert.ok(table.includes('formName(requestFormIdentity(t))'))
  assert.ok(page.includes('turnProvider(t),sourceLabel(t)'))
  assert.ok(page.includes('formLabel(selectedTurn)'))
  assert.ok(page.includes('providerLabel(selectedTurn)'))
 })

import {Fragment, createElement as h, useEffect, useLayoutEffect, useRef, useState} from 'react'
import {createPortal} from 'react-dom'
import {createModelDisplayResolver} from './model_display.mjs'
import {isTextComposing, trapDialogTab} from './interaction_keys.mjs'
import {uiCopy, workspaceCopy} from './ux_locale_fallback.mjs'
import {modeDetailsTitle} from './mode_detail_locale.mjs'
import {taskSourceCopy} from './task_source_locale.mjs'
import {taskDecisionCopy} from './task_decision_locale.mjs'
import {capabilityFieldCopy} from './capability_field_locale.mjs'
import {MODEL_JSON_MESSAGES} from './model_json_messages.mjs'

// Shared UI layer for the Kiro BYO management pages. Pure primitives,
// formatters and the live locale state. No page imports another page;
// the assembly (index.mjs) owns api/warmReads/activity and injects them
// into page factories at bind time.

function appVisible(){
  if(document.hidden)return false
  const root=document.querySelector('.ka-root')
  return !!root&&root.getClientRects().length>0&&getComputedStyle(root).visibility!=='hidden'
}

function ActivityBar({activity}){

  const [pending,setPending]=useState(()=>activity.count())
  useEffect(()=>activity.subscribe(setPending),[])
  return pending>0?h('div',{className:'ka-top-loading','aria-hidden':true},h('i')):null
}
function Spinner(){return h('span',{className:'ka-spinner','aria-hidden':true})}
function DataSkeleton(){return h('div',{className:'ka-data-skeleton','aria-hidden':true},h('i'),h('i'),h('i'))}
function ColdPageSkeleton({page='overview',sectionOnly=false}){
  const bar=(key,kind='')=>h('i',{key,className:`ka-sk-bar ${kind}`})
  const rows=(count)=>Array.from({length:count},(_,i)=>h('div',{key:i,className:'ka-sk-row'},bar('a','short'),bar('b'),bar('c','medium')))
  const panel=(key,content)=>h('section',{key,className:'ka-sk-panel'},bar('title','heading'),content)
  const metrics=(count)=>h('div',{className:'ka-sk-metrics',style:{'--sk-cols':count}},...Array.from({length:count},(_,i)=>h('div',{key:i},bar('label','short'),bar('value','value'),bar('sub','medium'))))
  const layout=(left,right,kind='')=>h('div',{className:`ka-sk-grid ${kind}`},left,right)
  const blocks=(count)=>h('div',{className:'ka-sk-blocks'},...Array.from({length:count},(_,i)=>h('div',{key:i,className:'ka-sk-block'},bar('a','medium'),bar('b'),bar('c','button'))))
  const split=()=>layout(panel('left',rows(3)),panel('right',rows(5)),'split')
  let content
  switch(page){
    case 'providers': content=layout(panel('form',blocks(2)),panel('detail',rows(5)),'split');break
    case 'models': content=h(Fragment,null,h('div',{className:'ka-sk-toolbar'},bar('search'),bar('filter','medium'),bar('actions','short')),split());break
    case 'modes': content=h(Fragment,null,metrics(4),panel('modes',blocks(3)),panel('usage',rows(3)));break
    case 'accounts': content=h(Fragment,null,sectionOnly?null:metrics(4),layout(panel('providers',rows(2)),panel('detail',h('div',{className:'ka-sk-account-content'},h('div',{className:'ka-sk-quota'},h('div',{className:'ka-sk-ring'}),h('div',null,...rows(3))),h('div',{className:'ka-sk-account-usage'},...Array.from({length:6},(_,i)=>h('div',{key:i},bar('label','medium'),bar('value','value')))))),'account'));break
    case 'tasks': content=h(Fragment,null,layout(panel('schedules',rows(3)),panel('models',rows(3))),panel('scope',blocks(6)));break
    case 'records': content=h(Fragment,null,metrics(4),panel('records',h(Fragment,null,h('div',{className:'ka-sk-toolbar'},bar('search'),bar('filter','medium')), ...rows(6))));break
    case 'settings': content=layout(panel('sections',rows(4)),panel('settings',rows(5)),'split');break
    default: content=h(Fragment,null,metrics(4),layout(panel('setup',h(Fragment,null,bar('desc'),bar('progress','progress'),blocks(3))),panel('system',rows(3)),'overview'))
  }
  return h('div',{className:'ka-cold-page','data-ka-skeleton-page':page,'aria-hidden':true},content)
}

// Kiro BYO owns its UI language; ACP sessions and model language policy do not.
const UI_LOCALES=['zh-CN','zh-TW','en','ja','ko']
const LOCALE_OPTIONS=[['auto','Follow KiroCrew / System'],['zh-CN','简体中文'],['zh-TW','繁體中文'],['en','English'],['ja','日本語'],['ko','한국어']]
const LOCALE_CACHE=new Map()
let ACTIVE_MESSAGES={},EN_MESSAGES={},ACTIVE_UI_LOCALE='en'
function tr(key,variables={}){
  const value=workspaceCopy(key,ACTIVE_UI_LOCALE) ?? (key==='mode.details_title'
    ?modeDetailsTitle(ACTIVE_UI_LOCALE,ACTIVE_MESSAGES)
    :key==='records.group.chat'
    ?taskSourceCopy(key,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES)
    :key.startsWith('task_decision.')
    ?taskDecisionCopy(key,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES,EN_MESSAGES)
    :key.startsWith('adaptive.field.')
    ?capabilityFieldCopy(key,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES,EN_MESSAGES)
    :key.startsWith('ux.')||key.startsWith('records.center.crew_context_')||key.startsWith('records.metric.')
    ?uiCopy(key,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES,EN_MESSAGES)
    :ACTIVE_MESSAGES[key]??(key.startsWith('model_json.')?MODEL_JSON_MESSAGES[ACTIVE_UI_LOCALE]?.[key]:undefined)??EN_MESSAGES[key]??MODEL_JSON_MESSAGES.en[key]??key)
  return String(value).replace(/\{(v\d+)\}/g,(_,slot)=>String(variables[slot]??''))
}
function tOptional(key,fallback,variables={}){
  const value=ACTIVE_MESSAGES[key]??EN_MESSAGES[key]
  return typeof value==='string'?tr(key,variables):fallback
}
function localizedType(pack,id,kind,fallback){
  return tOptional(`mode.${pack}.${id}.${kind}`,fallback)
}
function localizedModeDescription(pack,fallback){
  return tOptional(`mode.${pack}.description`,fallback)
}
// A tier_pool is an internal routing preference, not a user-facing model class.
// Present the same localized strategy in the Type card and its detail panel.
function modeModelStrategy(pack,id,tier){
  const fallback=tOptional(`mode.strategy.${tier||'any'}`,tier||'—')
  return tOptional(`mode.${pack}.${id}.model_strategy`,fallback)
}
function modeModelStrategyNote(pack,id){
  return tOptional(`mode.${pack}.${id}.model_strategy_note`,'')
}
function localizedHealth(health,installed){
  return tOptional(`health.${health?.state}`,health?.label||(installed?tr('ui.644fe1d5daf6'):tr('ui.e07fd6e05785')))
}
function resolveUiLocale(preference){
  if(UI_LOCALES.includes(preference))return preference
  // No assumed undocumented KiroCrew API; DOM lang is used only if provided.
  const declared=String(document.documentElement.lang||'').toLowerCase()
  const lang=declared||String(navigator.languages?.[0]||navigator.language||'en').toLowerCase()
  if(lang.startsWith('zh'))return /(?:hant|tw|hk|mo)/.test(lang)?'zh-TW':'zh-CN'
  const base=lang.split('-')[0]
  return UI_LOCALES.includes(base)?base:'en'
}

// English labels mirror en.json. Cold-start failures can happen before
// /status activates locale messages, so the shell must never show a raw key.
const ERROR_LABELS_EN={
  'error.SESSION_BUSY':'Session is busy; try again later',
  'error.INTEGRATION_INCOMPATIBLE':'KiroCrew integration is incompatible',
  'error.PROVIDER_AUTH_FAILED':'Provider authentication failed',
  'error.MODEL_NOT_AVAILABLE':'Model is unavailable',
  'error.INVALID_ARGUMENT':'Invalid request parameters',
  'error.NOT_FOUND':'Resource not found',
  'error.PERMISSION_DENIED':'Permission denied',
  'error.RATE_LIMITED':'Too many requests; try again later',
  'error.UPSTREAM_FAILED':'Upstream service unavailable',
  'error.NETWORK':'Network connection failed',
  'error.UNKNOWN':'Operation failed'
}
function errorLabel(code){
  const key=`error.${code}`
  const translated=tr(key)
  if(translated!==key)return translated
  return ERROR_LABELS_EN[key]??(tr('error.UNKNOWN')!=='error.UNKNOWN'?tr('error.UNKNOWN'):ERROR_LABELS_EN['error.UNKNOWN'])
}

// Cross-surface notification only. Crew owns model selection and its query cache.
// The event never rewrites a concrete model pin or a running ACP session.
function notifyCrewModeChanged(mode){
  const message={kind:'catalog-changed',mode:String(mode||'').toLowerCase()};
  try{window.dispatchEvent(new CustomEvent('kiro-byo:catalog-changed',{detail:message}))}catch(_){/* embedded host may isolate events */}
  try{const channel=new BroadcastChannel('kiro-byo:mode-catalog');channel.postMessage(message);channel.close()}catch(_){/* older WebViews */}
}

function ms(v){const n=Number(v||0);if(!Number.isFinite(n)||n<=0)return '—';return n>=1000?tr("ui.0cc05a38ad9b",{v0:((n/1000).toFixed(n>=10000?1:2))}):`${Math.round(n)} ms`}
function nfmt(v){const n=Number(v||0);return Number.isFinite(n)?n.toLocaleString(ACTIVE_UI_LOCALE):'0'}
function reportedNumber(row,key,flag=''){if(!row||!Object.prototype.hasOwnProperty.call(row,key))return '—';if(flag&&!row[flag]&&Number(row[key]||0)===0)return '—';if(!flag&&['input_tokens','output_tokens'].includes(key)&&Number(row[key])===0&&row[`${key}_reported`]!==true)return '—';if(row[key]==null)return '—';const n=Number(row[key]);return Number.isFinite(n)?n.toLocaleString(ACTIVE_UI_LOCALE):'—'}
// Single-call observations are optional: never derive a peak from a turn sum,
// a child aggregate or a missing provider counter.
function directUsageDisplay(row){const valid=v=>Number.isSafeInteger(v)&&v>=0;const fmt=v=>valid(v)?v.toLocaleString(ACTIVE_UI_LOCALE):'—';const count=row?.direct_input_observations,total=row?.direct_usage_rounds;const known=valid(count)&&count>0&&valid(total)&&count<=total;return {direct:known?fmt(row.direct_input_tokens):'—',peak:known?fmt(row.peak_direct_input_tokens):'—',coverage:valid(count)&&valid(total)&&total>0&&count<=total?`${fmt(count)} / ${fmt(total)}`:'—',child:fmt(row?.child_input_tokens)}}
function outcomeZh(v){return ({success:tr("ui.33246f6a5e5b"),completed:tr("ui.33246f6a5e5b"),error:tr("ui.3e3c8068bb0e"),failed:tr("ui.3e3c8068bb0e"),cancelled:tr("ui.a5ffdc95eeb0"),interrupted:tr("ui.8dd5ad764e4b")})[String(v||'').toLowerCase()]||String(v||tr("ui.d9c32a4c3dda"))}
function selectionSourceZh(v){return ({default_type:tr("ui.dad7bf8e4606"),default_model:tr("ui.b5bff31cdd01"),host_session_new:tr("ui.eabc5c2a23c2"),user_set_config:tr("ui.2b832b7bf9d5"),background_type:tr('ux.detail.background'),background_auto:tr('ux.detail.background'),background_auto_restore:tr('ui.65e3f3bb2c69'),host_session_restore:tr('ui.65e3f3bb2c69'),restore_fallback:tr("ui.9f1ebf998e30"),restored_legacy:tr("ui.3bc5e57cf857"),restored:tr("ui.65e3f3bb2c69")})[String(v||'').toLowerCase()]||String(v||'—')}
function pct(v){const n=Number(v);return Number.isFinite(n)?`${(n*100).toFixed(1)}%`:'—'}
function dateLabel(timestamp,options,locale=ACTIVE_UI_LOCALE){
  const stamp=Number(timestamp)
  const date=new Date(stamp*1000)
  if(!stamp||!Number.isFinite(date.getTime()))return '—'
  return date.toLocaleString(locale,options)
}
function when(ts){return dateLabel(ts,{hour:'2-digit',minute:'2-digit',second:'2-digit'})}
function ago(ts){const n=Number(ts||0);if(!n)return '—';const d=Math.max(0,Date.now()/1000-n);if(d<60)return tr("ui.4dd1fe7b4410",{v0:(Math.round(d))});if(d<3600)return tr("ui.8b57684641ae",{v0:(Math.round(d/60))});if(d<86400)return tr("ui.2cde41fb3126",{v0:(Math.round(d/3600))});return tr("ui.e3f51ebedf11",{v0:(Math.round(d/86400))})}
function duration(start,end=0){const a=Number(start||0),b=Number(end||0)||Date.now()/1000;if(!a)return '—';const d=Math.max(0,b-a);if(d<60)return tr("ui.0cc05a38ad9b",{v0:(d.toFixed(d<10?1:0))});if(d<3600)return tr("ui.aa3b9a346645",{v0:(Math.floor(d/60)),v1:(Math.round(d%60))});return tr("ui.26fd45c24cf5",{v0:(Math.floor(d/3600)),v1:(Math.round((d%3600)/60))})}
function shortId(v,n=8){const s=String(v||'');return s?s.slice(0,n):'—'}
function humanSize(v){const n=Number(v);if(!Number.isFinite(n)||n<=0)return tr("ui.6cad9198f25d");if(n>=1_000_000)return `${(n/1_000_000).toFixed(1)}M`;if(n>=1000)return `${Math.round(n/1000)}K`;return String(n)}
function labelModality(v){return ({text:tr("ui.f1926e9b3365"),image:tr("ui.be8da62ea113"),audio:tr("ui.461189f186ab"),video:tr("ui.fa4e33b69853"),file:tr("ui.49deaf7da20d"),pdf:'PDF'})[String(v||'').toLowerCase()]||String(v||'')}
function statusZh(v){return ({running:tr("ui.0a7f07c38d74"),planned:tr("ui.25d23b92b225"),completed:tr("ui.e99b48a29bdf"),failed:tr("ui.3e3c8068bb0e"),cancelled:tr("ui.a5ffdc95eeb0"),paused:tr("ui.fcbae46bf890"),interrupted:tr("ui.8dd5ad764e4b"),skipped:tr("ui.9f38afd41e89"),active:tr("ui.b2548636f024"),ready:tr("ui.b796f2d4ca85"),clean:tr("ui.f78d037abccd"),pending_restart:tr("ui.27500c2eebaf"),unknown_side_effect:tr("ui.6b3e2e728632"),resuming:tr("ui.d6426a51e583"),retrying:tr("ui.b780130147a0"),replanning:tr("ui.1f4bc0ae8d31")})[String(v||'').toLowerCase()]||String(v||tr("ui.d9c32a4c3dda"))}
const CANONICAL_FORM_NAMES=Object.freeze({sky:'Sky Type',multi:'Multi Type',power:'Power Type',glitter:'Glitter Type',miracle:'Miracle Type',flash:'Flash Type',strong:'Strong Type',v1:'V1',v2:'V2',sv:'SV',ssv:'SSV'})
function canonicalFormName(id,fallback=''){
  const key=String(id||'').trim().toLowerCase()
  return Object.hasOwn(CANONICAL_FORM_NAMES,key)?CANONICAL_FORM_NAMES[key]:fallback||String(id||'')||'—'
}
function modePackName(mode){return mode?.pack_short_name||mode?.pack_label||mode?.pack||'—'}
function modePolicyName(mode){return canonicalFormName(mode?.policy,mode?.policy_label||mode?.policy_short_name)}
function catalogPack(catalog,packId){return (catalog?.packs||[]).find(p=>String(p.id)===String(packId))||null}
function catalogPolicyName(catalog,packId,policyId,fallback=''){
  const policy=catalogPack(catalog,packId)?.policies?.find(row=>row.id===policyId)
  return canonicalFormName(policyId,policy?.display_name||fallback)
}
function catalogPackName(catalog,packId){const pack=catalogPack(catalog,packId);return pack?.short_name||pack?.display_name||packId||'Mode'}
function traceEventLabel(v){const e=String(v||'');const exact={
  'selection.changed':tr("ui.16a7ffe2cb93"),'selection.resolved':tr("ui.39dd76a98dc5"),'selection.truth.corrected':tr("ui.cf4c0e2cc998"),
  'model.route.commercial_scope':tr('task_decision.commercial_preflight'),
  'model.background.admission_rejected':tr('task_decision.background_admission_rejected'),
  'model.route.selected':tr("ui.6a9a70d4f864"),'model.route.bypassed':tr("ui.7a3fa4031a2d"),'model.route.failed':tr("ui.7ce558f0b86c"),'model.route.fallback':tr("ui.aa0e1429cb6f"),
  'provider.round.started':tr("ui.c06f797917ad"),'provider.round.completed':tr("ui.6d1d5d894ac6"),'provider.round.failed':tr("ui.c4973fc6f7fb"),'provider.retry':tr("ui.c4ad7956ba97"),
  'tool.call.started':tr("ui.8f575364b6b1"),'tool.call.completed':tr("ui.a7977ccccd5c"),'tool.search.completed':tr("ui.bc406aea95c1"),'tool.effect.classified':tr("ui.d071721560fd"),
  'run.checkpoint':tr("ui.4d0bb80d4197"),'run.recovery.requested':tr("ui.d763f5b7e4dc"),'run.recovery.pending':tr("ui.27500c2eebaf"),'run.recovery.rewound':tr("ui.fdf98891579a"),
  'turn.completed':tr("ui.da7931911ee1"),'turn.failed':tr("ui.8fdc4112a445"),'turn.cancelled':tr("ui.f2187b0114d3"),'turn.interrupted':tr("ui.e55694b68aef"),'turn.phase':tr("ui.c660d858935a"),
  'agent.plan.created':tr("ui.508fcc213a9c"),'agent.plan.completed':tr("ui.7ce214760278"),'agent.subagents.started':tr("ui.0d3fa1c60e8c"),'agent.subagent.provider_started':tr("ui.65f077df8a95"),'agent.subagent.provider_completed':tr("ui.aefaeef0adca"),'agent.subagent.retry':tr("ui.b99b37fba584"),'agent.subagent.continued':tr("ui.da6da95669c2"),'agent.team.created':tr("ui.7be95316b28f")
};if(exact[e])return exact[e];if(e.startsWith('agent.'))return tr("ui.702e924409eb");if(e.startsWith('run.'))return tr("ui.639e68d6945d");if(e.startsWith('acp.'))return tr("ui.39bc371a17d5");if(e.startsWith('execution.guard.'))return tr("ui.8e2d00b45e62");return e||tr("ui.550e3280629d")}
function toneForStatus(v){const s=String(v||'').toLowerCase();if(['completed','success','ok','ready','clean'].includes(s))return 'ok';if(['failed','error','unknown_side_effect'].includes(s))return 'err';if(['running','planned','paused','interrupted','pending_restart','cancelled'].includes(s))return 'warn';return ''}
function dot(tone=''){return h('span',{className:`ka-dot ${tone==='err'?'err':tone==='warn'?'warn':''}`})}
function statusColor(v){const tone=toneForStatus(v);return tone==='err'?'ka-err':tone==='warn'?'ka-warn':tone==='ok'?'ka-ok':''}
function traceEventColor(v){return /(?:^|[._])(?:failed|error)(?:$|[._])/i.test(String(v||''))?'ka-err':''}
function thinkingText(r){const t=r?.thinking||{};if(t.supported===false)return tr("ui.ef8274b96890");if(t.supported!==true)return tr("ui.6cad9198f25d");if(t.can_disable===true)return tr("ui.846a2fc20e24");if(t.can_disable===false)return tr("ui.8279cf29368b");return tr("ui.454244e3279e")}
function effortText(r){const t=r?.thinking||{},e=r?.effort||{},xs=Array.isArray(e.levels)?e.levels:[];if(xs.length>1)return tr("ui.d5333c537d11",{v0:(xs.length),v1:(xs.join(' / '))});if(xs.length===1)return tr("ui.6e0192f0b2a2",{v0:(xs[0])});if(t.supported===false)return tr("ui.eec46c136f61");if(t.supported===true&&t.can_disable===true)return tr("ui.417a8508a868");return tr("ui.6cad9198f25d")}


// Keep management navigation recognizable without relying on font glyph variants.
const NAV_ICON_PATHS={
  overview:['M3 10.5 12 3l9 7.5','M5 9.5V21h14V9.5','M9 21v-7h6v7'],
  providers:['M8.5 7.5 6 5','M15.5 7.5 18 5','M8 3v5','M16 3v5','M7 8h10v4a5 5 0 0 1-10 0V8Z','M12 17v4'],
  models:['M9 9h6v6H9z','M4 9V5a1 1 0 0 1 1-1h4','M15 4h4a1 1 0 0 1 1 1v4','M20 15v4a1 1 0 0 1-1 1h-4','M9 20H5a1 1 0 0 1-1-1v-4','M9 1v3','M15 1v3','M9 20v3','M15 20v3','M1 9h3','M1 15h3','M20 9h3','M20 15h3'],
  modes:['M4 7h16','M4 17h16','M8 4v6','M16 14v6','M8 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6','M16 20a3 3 0 1 0 0-6 3 3 0 0 0 0 6'],
  accounts:['M20 21a8 8 0 0 0-16 0','M12 13a5 5 0 1 0 0-10 5 5 0 0 0 0 10'],
  tasks:['M5 4h14a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z','M8 2v4','M16 2v4','M3 10h18','M8 15l2 2 5-5'],
  records:['M3 12a9 9 0 1 0 3-6.7','M3 4v5h5','M12 7v5l4 2'],
  settings:['M12 2l1.7 2.3 2.8-.4.9 2.7 2.7.9-.4 2.8L22 12l-2.3 1.7.4 2.8-2.7.9-.9 2.7-2.8-.4L12 22l-1.7-2.3-2.8.4-.9-2.7-2.7-.9.4-2.8L2 12l2.3-1.7-.4-2.8 2.7-.9.9-2.7 2.8.4L12 2Z','M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7']
}
const NAV_ICON_VIEWBOX={"tasks":"0.0000 -0.5000 24 24","records":"-0.0000 0.0082 24 24"}
function NavIcon({name,framed=false}){
  const paths=(NAV_ICON_PATHS[name]||NAV_ICON_PATHS.overview).map((d,i)=>h('path',{key:i,d}))
  const viewBox=NAV_ICON_VIEWBOX[name]||'0 0 24 24'
  const attrs={fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true}
  if(!framed)return h('svg',{...attrs,viewBox},...paths)
  // The ring and glyph share one coordinate system and one rasterization.
  // Keep the original 15-unit glyph viewport and its corrected path bounds.
  const [x,y]=viewBox.split(' ').map(Number)
  return h('svg',{...attrs,className:'ka-nav-pictogram',viewBox:'0 0 22 22',width:22,height:22},
    h('circle',{className:'ka-nav-ring',cx:11,cy:11,r:10.5,strokeWidth:1}),
    h('g',{className:'ka-nav-glyph',transform:`translate(11 11) scale(0.625) translate(${-12-x} ${-12-y})`},...paths))
}

function sidebarModeDetails(mode){
  // Mode-pack metadata is authoritative here. Never show a Type's
  // policy label, worker limits or review policy in the Mode summary.
  const pack=catalogPack(mode.catalog||{},mode.pack)
  return {
    name:pack?.short_name||modePackName(mode),
    description:workspaceCopy(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description`,ACTIVE_UI_LOCALE) ?? tOptional(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description`,tr("ui.c7cb1e2fc295")),
    medium:workspaceCopy(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description_medium`,ACTIVE_UI_LOCALE) ?? tOptional(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description_medium`,undefined),
    compact:workspaceCopy(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description_compact`,ACTIVE_UI_LOCALE) ?? tOptional(`mode.${String(mode.pack||'').toLowerCase()}.sidebar_description_compact`,undefined),
  }
}

function Panel({title,description,action,children,className=''}){return h('section',{className:`ka-panel ${className}`},(title||description||action)?h('div',{className:'ka-panel-head'},h('div',null,title?h('h2',null,title):null,description?h('p',null,description):null),action?h('div',{className:'ka-panel-actions'},action):null):null,h('div',{className:'ka-panel-body'},children))}
function Tabs({items,value,onChange,className=''}){return h('div',{className:`ka-tabs ${className}`},...items.map(x=>h('button',{key:x.id,className:`ka-tab ${value===x.id?'on':''}`,onClick:()=>onChange(x.id)},x.label,x.count!=null?` ${x.count}`:'')))}
function Metrics({items,cols=4}){return h('div',{className:'ka-metrics',style:{'--cols':String(cols)}},...items.map((x,i)=>h('div',{className:'ka-metric',key:x.k||i},h('div',{className:'k'},x.k),h('div',{className:`v ${x.tone||''}`},x.v),x.sub?h('div',{className:'sub'},x.sub):null)))}
function Modal({title,children,onClose,actions,large=false,focusTrap=true}){
  const dialogRef=useRef(null)
  useEffect(()=>{
    if(!focusTrap)return
    const previous=document.activeElement
    dialogRef.current?.focus()
    return()=>{if(previous?.isConnected)previous.focus()}
  },[focusTrap])
  return h('div',{className:'ka-modal-backdrop',onMouseDown:e=>{if(e.target===e.currentTarget)onClose?.()}},
    h('div',{className:`ka-modal ${large?'large':''}`,role:'dialog','aria-modal':'true','aria-label':title,
      ref:dialogRef,...(focusTrap?{tabIndex:-1}:{}),onKeyDown:e=>{
        if(e.key==='Escape'&&!isTextComposing(e)){e.preventDefault();e.stopPropagation();onClose?.()}
        else if(focusTrap)trapDialogTab(e,dialogRef.current)
      }},h('div',{className:'ka-modal-head'},h('h2',null,title),h('button',{className:'ka-btn ghost small',onClick:onClose},tr("ui.6c14bd7f6f9e"))),h('div',{className:'ka-modal-body'},children),actions?h('div',{className:'ka-modal-foot'},actions):null))
}
// Coordinates are in the viewport; an explicit direction never flips.
function taskSelectPlacement(anchor,viewport,contentHeight,side){
  const gap=4,edge=6,cap=360
  const above=Math.max(0,anchor.top-gap-viewport.top-edge),below=Math.max(0,viewport.bottom-edge-anchor.bottom-gap)
  const wanted=Math.min(cap,contentHeight)
  const placement=side==='top'||(side!=='bottom-only'&&below<wanted&&above>below)?'top':'bottom'
  const maxHeight=Math.min(cap,placement==='top'?above:below)
  const width=Math.min(anchor.width,Math.max(0,viewport.right-viewport.left-edge*2))
  const left=Math.max(viewport.left+edge,Math.min(anchor.left,viewport.right-edge-width))
  return {placement,left,top:placement==='bottom'?anchor.bottom+gap:null,bottom:placement==='top'?anchor.top-gap:null,maxHeight}
}

function KSelect({value,onChange,options=[],groups=[],ariaLabel=tr("ui.70b208202ce5"),placeholder=tr("ui.382f4b5559b3"),disabled=false,side="bottom",floating:preferFloating=true}){
  const floating=preferFloating
  const [open,setOpen]=useState(false),[focus,setFocus]=useState(-1),ref=useRef(null),menuRef=useRef(null),triggerRef=useRef(null),scrollFocus=useRef(false)
  const flat=[...(groups||[]).flatMap(g=>g.options||[]),...(options||[])]
  const selected=flat.find(o=>String(o.value)===String(value))
  const available=flat.map((o,i)=>!o.disabled?i:-1).filter(i=>i>=0)
  const selectedIndex=flat.findIndex(o=>!o.disabled&&String(o.value)===String(value))
  const closeMenu=(restore=false)=>{if(restore)triggerRef.current?.focus({preventScroll:true});setOpen(false)}
  const choose=o=>{if(!o||o.disabled)return;closeMenu(true);onChange?.(o.value)}
  const openMenu=()=>{scrollFocus.current=true;setFocus(selectedIndex>=0?selectedIndex:available[0]??-1);setOpen(true)}
  const onKeys=e=>{
    if(disabled||isTextComposing(e))return
    // Native option buttons handle Enter/Space themselves; do not steal activation.
    if(e.target?.classList?.contains('ka-select-option')&&e.key!=='Escape'){
      if(!floating||!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return
      triggerRef.current?.focus({preventScroll:true})
    }
    if(e.key==='Escape'&&open){e.preventDefault();e.stopPropagation();closeMenu(true);return}
    if(e.key==='ArrowDown'||e.key==='ArrowUp'||e.key==='Home'||e.key==='End'){
      e.preventDefault()
      if(!open){openMenu();return}
      if(!available.length)return
      scrollFocus.current=true
      if(e.key==='Home'||e.key==='End'){setFocus(e.key==='Home'?available[0]:available[available.length-1]);return}
      const at=available.indexOf(focus)
      setFocus(available[(at+(e.key==='ArrowDown'?1:-1)+available.length)%available.length])
      return
    }
    if(open&&e.key==='Tab'){setOpen(false);return}
    if(open&&(e.key==='Enter'||e.key===' ')){
      e.preventDefault();choose(flat[focus]);return
    }
  }
  useEffect(()=>{
    if(!open)return
    const close=e=>{const path=e.composedPath?.()||[];if(ref.current&&!ref.current.contains(e.target)&&!menuRef.current?.contains(e.target)&&!path.includes(ref.current)&&!path.includes(menuRef.current))setOpen(false)}
    document.addEventListener('pointerdown',close,true)
    return()=>document.removeEventListener('pointerdown',close,true)
  },[open])
  useLayoutEffect(()=>{
    if(!floating||!open||disabled)return
    const menu=menuRef.current,trigger=triggerRef.current,wrap=ref.current
    if(!menu||!trigger||!wrap)return
    // Mount the picker directly in BYO's root, outside every scroll panel.
    // Crew provides ReactDOM; this also works in WebViews without native Popover.
    const root=wrap.closest('.ka-root')
    if(!root)return
    const place=()=>{
      const r=trigger.getBoundingClientRect(),bounds=root.getBoundingClientRect()
      const viewport={left:Math.max(0,bounds?.left??0),top:Math.max(0,bounds?.top??0),right:Math.min(window.innerWidth,bounds?.right??window.innerWidth),bottom:Math.min(window.innerHeight,bounds?.bottom??window.innerHeight)}
      // A shared picker must also respect the clipping ancestors of model, record
      // and settings panels; close the overlay when the anchor scrolls out of view.
      let clip={...viewport}
      for(let parent=wrap.parentElement;parent&&parent!==root;parent=parent.parentElement){
        const css=getComputedStyle(parent),b=parent.getBoundingClientRect()
        if(/auto|scroll|hidden|clip/.test(css.overflowY)){clip.top=Math.max(clip.top,b.top);clip.bottom=Math.min(clip.bottom,b.bottom)}
        if(/auto|scroll|hidden|clip/.test(css.overflowX)){clip.left=Math.max(clip.left,b.left);clip.right=Math.min(clip.right,b.right)}
      }
      if(r.top<clip.top-1||r.bottom>clip.bottom+1||r.left<clip.left-1||r.right>clip.right+1){setOpen(false);return}
      const sx=bounds.width/(root.offsetWidth||bounds.width)||1,sy=bounds.height/(root.offsetHeight||bounds.height)||1
      const width=Math.max(0,Math.min(r.width,viewport.right-viewport.left-12))
      menu.style.width=`${width/sx}px`
      const {placement,left,top,bottom,maxHeight}=taskSelectPlacement(r,viewport,(menu.scrollHeight+2)*sy,side)
      if(maxHeight<20||width<20){setOpen(false);return}
      wrap.dataset.placement=placement
      Object.assign(menu.style,{left:`${(left-bounds.left)/sx}px`,top:top==null?'auto':`${(top-bounds.top)/sy}px`,bottom:bottom==null?'auto':`${(bounds.bottom-bottom)/sy}px`,maxHeight:`${maxHeight/sy}px`,visibility:'visible'})
    }
    place()
    const onScroll=e=>{if(e.target!==menu&&!(e.target instanceof Node&&menu.contains(e.target)))place()}
    // A capture listener observes the real scroll container; menu scrolling never moves the anchor.
    window.addEventListener('scroll',onScroll,true)
    window.addEventListener('resize',place)
    const observer=typeof ResizeObserver==='function'?new ResizeObserver(place):null
    observer?.observe(trigger)
    if(wrap.closest('.ka-root'))observer?.observe(wrap.closest('.ka-root'))
    return()=>{
      window.removeEventListener('scroll',onScroll,true);window.removeEventListener('resize',place);observer?.disconnect()
      delete wrap.dataset.placement
    }
  },[floating,open,disabled,side])
  useEffect(()=>{if(disabled&&open)setOpen(false)},[disabled,open])
  useLayoutEffect(()=>{
    if(!open||focus<0)return
    const option=menuRef.current?.querySelectorAll('.ka-select-option')?.[focus]
    if(!floating&&!scrollFocus.current)return
    if(!scrollFocus.current||!option||!menuRef.current)return
    scrollFocus.current=false
    const menu=menuRef.current,r=option.getBoundingClientRect(),m=menu.getBoundingClientRect()
    // Only scroll the popup itself: scrollIntoView would also move its ancestor task panel.
    if(r.top<m.top+menu.clientTop)menu.scrollTop+=r.top-m.top-menu.clientTop
    else if(r.bottom>m.top+menu.clientTop+menu.clientHeight)menu.scrollTop+=r.bottom-m.top-menu.clientTop-menu.clientHeight
  },[focus,open,floating])
  let idx=-1
  const option=o=>{
    idx+=1
    const i=idx
    return h('button',{type:'button',key:String(o.value),className:`ka-select-option ${String(o.value)===String(value)?'selected':''} ${focus===i?'focused':''}`,
      role:'option','aria-selected':String(o.value)===String(value),disabled:!!o.disabled,onMouseEnter:()=>{if(!floating)scrollFocus.current=true;setFocus(i)},onClick:()=>choose(o),tabIndex:open?0:-1},
      h('span',{className:'ka-select-option-label'},o.label),String(o.value)===String(value)?h('span',{className:'ka-select-check','aria-hidden':true},'✓'):null)
  }
  const root=floating&&open?ref.current?.closest('.ka-root'):null
  const menu=open&&!disabled?h('div',{ref:menuRef,className:`ka-select-menu${root?' ka-select-overlay':''}`,role:'listbox','aria-label':ariaLabel,...(root?{style:{visibility:'hidden'}}:{})},
      ...(groups||[]).map(g=>h('div',{key:g.label},h('div',{className:'ka-select-group-label'},g.label),...(g.options||[]).map(option))),
      ...(options||[]).map(option)):null
  return h('div',{className:`ka-select-wrap${side==='top'?' ka-select-up':''}${floating?' ka-select-floating':''}`,ref,onKeyDown:onKeys,onBlur:e=>{if(open&&e.relatedTarget&&!e.currentTarget.contains(e.relatedTarget)&&!menuRef.current?.contains(e.relatedTarget))setOpen(false)}},
    h('button',{type:'button',ref:triggerRef,className:'ka-select-trigger','aria-expanded':open,'aria-haspopup':'listbox','aria-label':ariaLabel,
      title:selected?.label||placeholder,disabled,onClick:()=>open?closeMenu():openMenu()},
      h('span',null,selected?.label||placeholder),
      h('span',{className:'ka-select-arrow'},h('svg',{viewBox:'0 0 20 20',width:14,height:14,'aria-hidden':'true'},
        h('path',{d:'M7 5 L14 10 L7 15 Z',fill:'currentColor'})))),
    menu&&root?createPortal(menu,root):menu)
}

function RouteDiagnosticDetails({diagnostic,tr,resolveModel=createModelDisplayResolver()}){
  const d=diagnostic||{},candidates=Array.isArray(d.candidates)?d.candidates:[],excluded=Array.isArray(d.excluded_models)?d.excluded_models:[]
  return h('div',{className:'ka-r43-list'},
    h('div',{className:'ka-r43-line'},h('span',null,tr('routing.eligible_models')),h('strong',null,String(d.eligible_models??'—'))),
    h('div',{className:'ka-r43-line'},h('span',null,tr('routing.r43_excluded',{v0:d.excluded_models_count??excluded.length}))),
    d.selected_rank!=null?h('div',{className:'ka-r43-line'},tr('routing.r43_selected_rank',{v0:d.selected_rank,v1:d.eligible_models??'—'})):null,
    d.score_gap_to_best!=null?h('div',{className:'ka-r43-line'},tr('routing.r43_score_gap',{v0:d.score_gap_to_best})):null,
    ...((Array.isArray(d.reasons)?d.reasons:[]).slice(0,4).map((value,i)=>h('div',{className:'ka-r43-excluded',key:`reason-${i}`},String(value)))),
    candidates.length?h('div',{className:'ka-card-title'},tr('routing.r43_candidates')):h('div',{className:'ka-r43-note'},tr('routing.r43_no_detail')),
    ...candidates.map((row,i)=>h('div',{className:'ka-r43-row',key:`candidate-${row.provider_id}-${row.model}-${i}`},
      h('span',null,`${row.provider_id} / ${resolveModel(row.provider_id,row.model,row.name)}`),
      h('strong',null,`${Number(row.score||0).toFixed(3)}${row.selected?' · '+tr('routing.r43_selected'):''}${row.served?' · '+tr('routing.r43_served'):''}`),
      row.reasons?.length?h('span',{className:'meta'},row.reasons.join(' · ')):null)),
    excluded.length?h('div',{className:'ka-card-title'},tr('routing.r43_excluded_detail')):null,
    ...excluded.map((row,i)=>h('div',{className:'ka-r43-excluded',key:`excluded-${i}`},`${row.provider_id} / ${resolveModel(row.provider_id,row.model)}: ${row.reason}`)),
    h('div',{className:'ka-r43-note'},tr('routing.r43_priors'))
  )
}

// One header slot for page-level feedback; normal writes never show a banner.
function HeaderNotice({message,error,onRetry}){
  const [open,setOpen]=useState(false),ref=useRef(null),trigger=useRef(null)
  useEffect(()=>{setOpen(false)},[message])
  useEffect(()=>{
    if(!open)return
    const outside=e=>{if(!ref.current?.contains(e.target))setOpen(false)}
    document.addEventListener('pointerdown',outside,true)
    return()=>document.removeEventListener('pointerdown',outside,true)
  },[open])
  return h('div',{className:'ka-header-notice',ref,onKeyDown:e=>{if(e.key==='Escape'&&!isTextComposing(e)){e.preventDefault();e.stopPropagation();setOpen(false);trigger.current?.focus()}}},
    h('span',{className:'ka-header-live',role:error?'alert':'status'},message),
    h('button',{type:'button',ref:trigger,className:`ka-badge ka-header-notice-trigger ${error?'err':'warn'}`,title:message,'aria-expanded':open,'aria-label':message,onClick:()=>setOpen(v=>!v)},dot(error?'err':'warn'),error?tr('header.notice_error'):tr('header.notice_sync')),
    open?h('div',{className:'ka-header-notice-pop'},h('div',null,message),onRetry?h('button',{className:'ka-btn small',onClick:onRetry},tr('perf.retry_host')):null):null)
}

function compactTypeLabel(value){return String(value||'').replace(/\bkiro-byo-type:([a-z0-9_-]+):([a-z0-9_-]+)\b/gi,'byo:$1:$2')}

// The assembly owns the locale bootstrap flow; the shared dictionary state
// lives here so every page module reads the same live bindings.
function setLocaleState(locale,en,messages){EN_MESSAGES=en;ACTIVE_MESSAGES=messages;ACTIVE_UI_LOCALE=locale}

export {
  ACTIVE_MESSAGES,EN_MESSAGES,ACTIVE_UI_LOCALE,
  UI_LOCALES,LOCALE_OPTIONS,LOCALE_CACHE,
  tr,tOptional,localizedType,localizedModeDescription,modeModelStrategy,modeModelStrategyNote,localizedHealth,
  resolveUiLocale,ERROR_LABELS_EN,errorLabel,setLocaleState,
  ms,nfmt,reportedNumber,directUsageDisplay,outcomeZh,selectionSourceZh,pct,dateLabel,when,ago,duration,shortId,humanSize,labelModality,statusZh,
  CANONICAL_FORM_NAMES,canonicalFormName,modePackName,modePolicyName,catalogPack,catalogPolicyName,catalogPackName,
  traceEventLabel,toneForStatus,dot,statusColor,traceEventColor,thinkingText,effortText,
  NAV_ICON_PATHS,NAV_ICON_VIEWBOX,NavIcon,sidebarModeDetails,
  Panel,Tabs,Metrics,Modal,taskSelectPlacement,KSelect,HeaderNotice,RouteDiagnosticDetails,
  ActivityBar,Spinner,DataSkeleton,ColdPageSkeleton,
  appVisible,notifyCrewModeChanged,compactTypeLabel,
}

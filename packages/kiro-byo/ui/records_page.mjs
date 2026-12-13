import {Fragment, createElement as h, useCallback, useEffect, useMemo, useRef, useState} from 'react'
import {createModelDisplayResolver,createProviderDisplayResolver,turnModelName} from './model_display.mjs'
import {RECORD_SOURCE_GROUPS,recordSourceGroup,routeReasoningPlan,requestReasoningDetails,requestFormIdentity,requestFormFilterKey,formatRecordTimestamp,sharedUsageMetrics} from './records_sync.mjs'
import {groupTrace,stageTrace,traceOutcome} from './execution_view.mjs'
import {trapDialogTab} from './interaction_keys.mjs'
import {utilityCopy} from './utility_purpose_locale.mjs'
import {ACTIVE_UI_LOCALE,ACTIVE_MESSAGES,tr,ms,pct,shortId,statusZh,statusColor,toneForStatus,traceEventColor,traceEventLabel,outcomeZh,selectionSourceZh,directUsageDisplay,reportedNumber,dateLabel,when,catalogPolicyName,catalogPackName,compactTypeLabel,RouteDiagnosticDetails,KSelect,Panel,Tabs,NavIcon} from './ui_common.mjs'

export function createRecordsPage({api,invalidateAccountPageCache}){
function VideoJobRecords(){
  const [snapshot,setSnapshot]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(false)
  const [open,setOpen]=useState(false),serial=useRef(0)
  useEffect(()=>()=>{serial.current+=1},[])
  const load=useCallback(async()=>{
    const id=++serial.current;setLoading(true);setError('')
    try{const value=await api('/video-jobs');if(id===serial.current)setSnapshot(value)}
    catch(e){if(id===serial.current)setError(e.message||String(e))}
    finally{if(id===serial.current)setLoading(false)}
  },[])
  const activityTime=stamp=>dateLabel(stamp,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})
  const taskNotice=(message,key)=>message?h('div',{className:'ka-task-error',key,role:'alert'},message):null
  const videoStateLabel=status=>{
    const key=({queued:'queued',in_progress:'running',completed:'completed',failed:'failed',
                cancelled:'cancelled',expired:'expired',submission_unknown:'unknown',journal_unreadable:'unreadable'})[status]
    return key?tr(`video_jobs.${key}`):String(status||'—')
  }
  const runRow=job=>{
    const tone=['failed','expired','submission_unknown','journal_unreadable'].includes(job.status)?'err':job.status==='completed'?'ok':'warn'
    return h('li',{className:'ka-task-activity-row',key:`video:${job.local_id}`},
      h('div',{className:'ka-task-activity-main'},
        h('small',{className:'ka-muted'},tr('task_view.video_event')),
        h('strong',null,compactTypeLabel(job.model)||'—'),
        h('details',{className:'ka-task-console-details'},
          h('summary',null,tr('task_view.job_details')),
          h('div',{className:'ka-task-console-helper'},`${tr('video_jobs.local_id')} · ${job.local_id}`),
          job.remote_id?h('div',{className:'ka-task-console-helper'},`${tr('video_jobs.remote_id')} · ${job.remote_id}`):null,
          h('div',{className:'ka-task-console-helper'},[job.execution_protocol,job.seconds?tr('ui.0cc05a38ad9b',{v0:job.seconds}):'',job.size].filter(Boolean).join(' · ')),
          job.path?h('div',{className:'ka-task-console-helper'},job.path):null,
          job.cancel_requested&&['queued','in_progress'].includes(job.status)?h('p',{className:'ka-warn'},tr('video_jobs.cancel_pending')):null,
          job.path&&job.integrity_recorded===false?h('p',{className:'ka-warn'},tr('video_jobs.legacy_integrity')):null,
          job.detail?h('div',{className:'ka-task-console-helper'},job.detail):null,
          h('p',{className:'ka-task-console-helper'},tr('video_jobs.readonly')))),
      h('div',{className:'ka-task-activity-end'},
        h('span',{className:`ka-chip ${tone}`},videoStateLabel(job.status)),
        h('time',null,activityTime(job.updated_at||job.created_at))))
  }
  return h('details',{className:'ka-record-disclosure ka-video-records',open,onToggle:e=>{
      const next=e.currentTarget.open;setOpen(next);if(next&&!snapshot&&!loading)load()
    }},h('summary',null,tr('video_jobs.title')),
    open?h('div',null,
      h('button',{type:'button',className:'ka-btn small',disabled:loading,onClick:load},tr(loading?'records.center.loading':'linkage.refresh')),
      taskNotice(error,'video'),
      taskNotice(snapshot?.unreadable_count?tr('video_jobs.unreadable_warning',{v0:snapshot.unreadable_count}):'','unreadable'),
      taskNotice(snapshot?.scan_truncated?tr('video_jobs.scan_truncated'):'','truncated'),
      snapshot?.has_more?h('div',{className:'ka-task-console-helper'},tr('video_jobs.more_warning')):null,
      snapshot?.jobs?.length?h('ul',{className:'ka-task-activity-list'},snapshot.jobs.map(runRow)):
        snapshot&&!snapshot.unreadable_count&&!snapshot.scan_truncated?h('div',{className:'ka-task-console-empty'},tr('video_jobs.empty')):null):null)
}

function RecordsPage({data,trace,records,work,loading=false,error='',onRetry,modeCatalog,locale,onReload,providers=[]}){
  const resolveModel=useMemo(()=>createModelDisplayResolver(providers),[providers])
  const resolveProvider=useMemo(()=>createProviderDisplayResolver(providers),[providers])
  const turnProvider=t=>resolveProvider(t.provider_id,t.provider_name)
  const providerLabel=t=>`${tr('records.center.provider')} · ${turnProvider(t)}`
  const turnName=t=>turnModelName(resolveModel,t)
  const [tab,setTab]=useState('requests'),[runtimeScope,setRuntimeScope]=useState('execution')
  const [requestSource,setRequestSource]=useState('all'),[requestQuery,setRequestQuery]=useState(''),[requestForm,setRequestForm]=useState('all')
  const recordWhen=ts=>formatRecordTimestamp(ts,locale,true)
  const recordDate=stamp=>formatRecordTimestamp(stamp,locale)
  const runtimeLabel=group=>tr(`ux.runtime.${['run','turn','session','event'].includes(group.group_type)?group.group_type:'other'}`,{
    v0:group.group_type==='event'?traceEventLabel(group.group_id):String(group.group_id||'').slice(-12)||'—',
  })
  const recordNumber=v=>{const n=Number(v||0);return Number.isFinite(n)?n.toLocaleString(locale||'en'):'—'}
  const [busy,setBusy]=useState(false)
  const [clearScope,setClearScope]=useState('all')
  const [clearFeedback,setClearFeedback]=useState(null)
  const [selectedGroup,setSelectedGroup]=useState(null)
  const [selectedTurn,setSelectedTurn]=useState(null)
  const [detailTrace,setDetailTrace]=useState([])
  const [detailBusy,setDetailBusy]=useState(false)
  const [detailError,setDetailError]=useState('')
  const [showEventRows,setShowEventRows]=useState(false)
  // A request is allowed to update the drawer only while it is the latest
  // selection. Closing it or unmounting the Records tab invalidates in-flight IO.
  const detailRequestVersion=useRef(0),groupCloseButton=useRef(null),groupTrigger=useRef(null)
  useEffect(()=>{if(selectedGroup)groupCloseButton.current?.focus()},[selectedGroup])
  useEffect(()=>()=>{detailRequestVersion.current+=1},[])
  const s=sharedUsageMetrics(data?.summary||{},data?.usage_summary??data?.summary?.usage_summary)
  const recordSummary=records?.summary||{}
  const unifiedEvents=Array.isArray(records?.events)?records.events:[]
  const runtimeGroups=Array.isArray(records?.runtime_groups)?records.runtime_groups:[]
  const turns=(data?.turns||[]).slice().reverse()
  const sourceKeys=['native_decision','form_decision','session','background','knowledge','bot','conductor','worker','research','heartbeat','cron','subagent','taskrunner','workflow','workflow_author','consolidation','side','thread','secretary','guest','dashboard_agent','custom_agent','unknown']
  const sourceKey=t=>sourceKeys.includes(t.request_source)?t.request_source:t.is_background_role===true?'background':t.selection_source==='knowledge_model'?'knowledge':'unknown'
  const sourceLabel=t=>{const base=tr(`records.source.${sourceKey(t)}`);const purpose=utilityCopy(t.request_utility_purpose,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES);return purpose?`${base} · ${purpose}`:base}
  const basisLabel=t=>tr(`records.basis.${['agent_id','host_role','host_channel','work_link','legacy_role','legacy_selection','decision_request'].includes(t.request_source_basis)?t.request_source_basis:'unknown'}`)
  const sourceGroup=t=>recordSourceGroup(sourceKey(t))
  const groupCounts=turns.reduce((counts,t)=>{const k=sourceGroup(t);counts[k]=(counts[k]||0)+1;return counts},{})
  const filterGroups=Object.keys(RECORD_SOURCE_GROUPS)
  const formName=f=>f.kind==='form'?catalogPolicyName(modeCatalog,f.pack,f.policy):'—'
  const formLabel=t=>{const f=requestFormIdentity(t);return f.kind==='form'?`${catalogPackName(modeCatalog,f.pack)} · ${formName(f)}`:formName(f)}
  const formEvidence=t=>{const f=requestFormIdentity(t);return f.basis==='turn_route'?tr('records.form.turn_route'):f.basis==='background_route'?tr('records.form.background_route'):f.basis==='concrete_selection'?tr('records.form.direct'):f.basis==='not_applicable'?tr('records.form.none'):tr('records.form.unknown')}
  const formGroups=new Map()
  for(const t of turns){const f=requestFormIdentity(t),key=requestFormFilterKey(t),prior=formGroups.get(key);formGroups.set(key,{...f,key,count:(prior?.count||0)+1})}
  const formOptions=[{value:'all',label:tr('records.form.all')},...[...formGroups.values()].sort((a,b)=>a.key.localeCompare(b.key)).map(f=>({value:f.key,label:`${f.kind==='form'?catalogPackName(modeCatalog,f.pack)+' · '+formName(f):tr('records.form.none')} (${f.count})`}))]
  if(requestForm!=='all'&&!formGroups.has(requestForm))formOptions.push({value:requestForm,label:`${requestForm==='none'?tr('records.form.none'):requestForm} (0)`})
  const visibleTurns=turns.filter(t=>(requestSource==='all'||sourceGroup(t)===requestSource)&&(requestForm==='all'||requestFormFilterKey(t)===requestForm)&&[turnName(t),t.served_model,t.provider_id,turnProvider(t),sourceLabel(t),formLabel(t),requestFormFilterKey(t),requestFormFilterKey(t)==='none'?tr('records.form.none'):''].some(x=>String(x||'').toLocaleLowerCase().includes(requestQuery.trim().toLocaleLowerCase())))
  const runs=data?.runs||[]
  const events=trace?.events||[]
  const routeEvents=events.filter(e=>e.event==='model.route.selected').slice().reverse()
  const recoveredRuns=runs.filter(r=>Number(r.retry_count||0)>0||Number(r.resume_count||0)>0||Number(r.replan_count||0)>0||['pending_restart','resuming','retrying','replanning','unknown_side_effect'].includes(String(r.recovery_state||'')))
  const linkedWork=Array.isArray(work?.tasks)?work.tasks:[]
  const unlinkedCrewRuns=Array.isArray(work?.unlinkedCrewRuns)?work.unlinkedCrewRuns:[]
  const attentionItems=Array.isArray(work?.attention?.items)?work.attention.items:[]
  const safetyItems=Array.isArray(work?.attention?.safetyVerificationItems)?work.attention.safetyVerificationItems:attentionItems.filter(x=>x.executionSignal==='unknown_side_effect')
  const diagnosticItems=Array.isArray(work?.attention?.executionDiagnosticItems)?work.attention.executionDiagnosticItems:attentionItems.filter(x=>x.executionSignal!=='unknown_side_effect')
  const attentionTotal=Number(work?.attention?.totalInWindow||0)
  const attentionTriage=work?.attention?.triage||{}
  const manualVerification=Number(attentionTriage.manualVerificationInWindow||0)
  const executionDiagnostics=Number(attentionTriage.executionDiagnosticsInWindow||0)
  const workSignal=key=>tr(`work.signal.${key||'unknown'}`)

  const clearOptions=[
    ['all',tr('records.center.scope_all')],
    ['turns',tr('records.center.scope_turns')],
    ['trace',tr('records.center.scope_trace')],
    ['safe_runs',tr('records.center.scope_runs')]
  ]
  const clear=async()=>{
    if(busy)return
    const label=clearOptions.find(([v])=>v===clearScope)?.[1]||clearScope
    const confirmation=clearScope==='all'?'records.center.clear_confirm_full':'records.center.clear_confirm_scoped'
    if(!confirm(tr(confirmation,{v0:label})))return
    setBusy(true)
    setClearFeedback(null)
    try{
      const full=clearScope==='all'?'&confirm=erase-all-byo-history':''
      const result=await api(`/records?scope=${encodeURIComponent(clearScope)}${full}`,{method:'DELETE'})
      invalidateAccountPageCache()
      closeDetail()
      // Clearing may commit several ledgers before an error; re-read even on
      // failure, and distinguish an API success from a failed UI refresh.
      let refreshed=true
      try{await onReload({afterClear:true,clearResult:result})}catch(_){refreshed=false}
      const removed=result?.removed||{}
      const remaining=result?.remaining||{}
      const remainingHistory=Number(remaining.turns||0)+Number(remaining.routing||0)+Number(remaining.runtime||0)+Number(remaining.recovery||0)+Number(remaining.runs||0)
      const summary=tr('records.center.clear_result',{v0:removed.turns||0,v1:removed.trace_events||0,v2:removed.safe_runs||0})
      const note=clearScope==='all'?tr('records.center.clear_learning_preserved'):''
      const warning=(result?.verified_empty===false||remainingHistory)?tr('records.center.clear_incomplete'):(!refreshed?tr('records.center.clear_refresh_failed'):'')
      const protectedNotice=result?.retained_protected_runs?tr(result.run_page_saturated?'records.center.clear_protected_limited':'records.center.clear_protected_notice',{v0:result.retained_protected_runs}):''
      setClearFeedback({kind:warning?'warn':'ok',message:[summary,note,warning,protectedNotice].filter(Boolean).join('\n')})
    }catch(e){
      let refreshed=true
      // A partial disk clear can occur even when the endpoint reports an error.
      invalidateAccountPageCache()
      try{await onReload({afterClear:true})}catch(_){refreshed=false}
      const preflightBusy=e?.code==='HISTORY_TURN_BUSY'
      setClearFeedback({kind:preflightBusy?'warn':'err',message:(preflightBusy?tr('records.center.clear_turn_busy'):tr('records.center.clear_failed',{v0:String(e?.message||e)}))+'\n'+tr(refreshed?(preflightBusy?'records.center.clear_busy_reloaded':'records.center.clear_after_failure'):'records.center.clear_refresh_failed')})
    }finally{setBusy(false)}
  }
  const closeDetail=()=>{
    detailRequestVersion.current+=1
    setSelectedTurn(null);setSelectedGroup(null);setDetailTrace([]);setDetailError('');setDetailBusy(false);setShowEventRows(false)
    groupTrigger.current?.focus();groupTrigger.current=null
  }
  const openGroup=async (group,trigger)=>{
    groupTrigger.current=trigger
    const version=++detailRequestVersion.current
    setSelectedTurn(null);setSelectedGroup(group);setDetailTrace([]);setDetailError('');setShowEventRows(false)
    setDetailBusy(true)
    const key=group.group_type==='run'?'run_id':group.group_type==='turn'?'turn_id':group.group_type==='session'?'session_id':'event'
    try{
      const result=await api(`/runtime-trace?limit=500&${key}=${encodeURIComponent(group.group_id)}`)
      if(detailRequestVersion.current===version)setDetailTrace(result.events||[])
    }catch(e){if(detailRequestVersion.current===version)setDetailError(e.message)}
    finally{if(detailRequestVersion.current===version)setDetailBusy(false)}
  }
  const openDetail=async turn=>{
    const version=++detailRequestVersion.current
    setSelectedGroup(null);setSelectedTurn(turn);setDetailTrace([]);setDetailError('');setShowEventRows(false)
    const turnId=String(turn?.turn_id||'').trim(),runId=String(turn?.run_id||'').trim()
    if(!turnId&&!runId){setDetailBusy(false);return}
    setDetailBusy(true)
    const filter=turnId?`turn_id=${encodeURIComponent(turnId)}`:`run_id=${encodeURIComponent(runId)}`
    try{
      const r=await api(`/runtime-trace?limit=500&${filter}`)
      if(detailRequestVersion.current===version)setDetailTrace(r.events||[])
    }catch(e){if(detailRequestVersion.current===version)setDetailError(e.message)}
    finally{if(detailRequestVersion.current===version)setDetailBusy(false)}
  }

  const stat=(label,value,title)=>h('div',{className:'ka-record-stat'},h('span',{title},label),h('b',null,value))
  const emptyUsage=!loading&&!error&&data!=null&&turns.length===0&&Number(s.turns||0)===0&&!(data?.usage_summary?.completed_rounds>0)
  const emptyRecords=!loading&&records!=null&&unifiedEvents.length===0
  const usageUnknown=emptyUsage?'0':'—'
  const knownNumber=value=>value==null?(emptyRecords?'0':'—'):recordNumber(value)
  const usage=h('div',{className:'ka-record-stats'},
    h('div',{className:'ka-record-stats-card left','aria-hidden':true}),
    h('div',{className:'ka-record-stats-card right','aria-hidden':true}),
    h('div',{className:'ka-record-stats-heading'},h('strong',{title:tr('records.usage_shared_scope')},tr('records.metric.model_usage')),
      h('div',{className:'ka-record-reasoning'},h('span',null,tr('ui.c9d3b085e2f4')),h('b',null,(s.reasoning_usage_reported_turns||0)>0?recordNumber(s.reasoning_tokens):usageUnknown))),
    h('div',{className:'ka-record-stats-controls'},
      h(KSelect,{value:clearScope,disabled:busy,onChange:setClearScope,ariaLabel:tr('records.center.clear_scope'),options:clearOptions.map(([value,label])=>({value,label}))}),
      h('button',{className:'ka-btn danger small',disabled:busy,onClick:clear},tr(clearScope==='all'?'records.center.clear_all_action':'records.center.clear_selected'))),
    h('div',{className:'ka-record-stat-row left top'},
      stat(tr('ui.e8850440f247'),s.input_tokens!=null&&Number.isFinite(Number(s.input_tokens))?recordNumber(s.input_tokens):usageUnknown),
      stat(tr('ui.ded698ae1e7e'),s.output_tokens!=null&&Number.isFinite(Number(s.output_tokens))?recordNumber(s.output_tokens):usageUnknown)),
    h('div',{className:'ka-record-stat-row left bottom'},
      stat(tr('ui.987b1086b2c4'),(s.cache_usage_reported_turns||0)>0?recordNumber(s.cached_tokens):usageUnknown),
      stat(tr('records.center.cache_share'),s.cache_read_token_share==null?(emptyUsage?'0%':'—'):pct(s.cache_read_token_share),tr('records.center.cache_note'))),
    h('div',{className:'ka-record-stat-row right top'},
      stat(tr('records.center.turns'),knownNumber(s.turns??recordSummary.turns)),stat(tr('records.center.routes'),knownNumber(recordSummary.routing))),
    h('div',{className:'ka-record-stat-row right bottom'},
      stat(tr('records.center.runtime_events'),knownNumber(recordSummary.runtime)),stat(tr('records.center.protected'),knownNumber(recordSummary.protected_runs))))

  const userFacingSelection=selected=>{
    const raw=String(selected||'')
    const match=/^(?:kiro-byo-type|byo):([a-z0-9_-]+):([a-z0-9_-]+)$/.exec(raw)
    return match?(match[2]==='auto'?`${catalogPackName(modeCatalog,match[1])} · ${match[1]==='gaia'?'V1':match[1]==='dyna'?'Flash':'Multi'}`:`${catalogPackName(modeCatalog,match[1])} · ${catalogPolicyName(modeCatalog,match[1],match[2])}`):raw||'—'
  }

  const runtime=()=>{
    const scopes=[
      {id:'execution',label:tr('execution.scope_execution')},
      {id:'session',label:tr('execution.scope_session')},
      {id:'event',label:tr('execution.scope_event')},
    ]
    const scopeOf=g=>g.group_type==='run'||g.group_type==='turn'?'execution':g.group_type
    const groups=runtimeGroups.filter(g=>scopeOf(g)===runtimeScope)
    return h(Panel,{className:'fill ka-execution-panel'},
      h('div',{className:'ka-execution-filters',role:'group','aria-label':tr('execution.scope_label')},
        scopes.map(scope=>h('button',{key:scope.id,type:'button',className:'ka-execution-filter','aria-pressed':scope.id===runtimeScope,
          onClick:()=>setRuntimeScope(scope.id)},scope.label))),
      groups.length?h('ul',{className:'ka-execution-list'},groups.map(group=>{
        const turn=turns.find(row=>group.group_type==='run'?row.run_id===group.group_id:group.group_type==='turn'&&row.turn_id===group.group_id)
        const outcome=turn?.outcome
        const types=group.event_types||{}
        const attention=['turn.failed','provider.round.failed','model.route.failed','model.route.commercial_scope','model.background.admission_rejected','run.recovery.rejected'].some(key=>Number(types[key]||0)>0)
        const outcomeLabel=outcome?outcomeZh(outcome):attention?tr('execution.error_event'):''
        const model=turn?.served_model?[turnProvider(turn),turnName(turn)].filter(Boolean).join(' / '):''
        return h('li',{key:group.group_type+':'+group.group_id},
          h('button',{type:'button',className:'ka-execution-item',onClick:event=>openGroup(group,event.currentTarget)},
            h('span',{className:'ka-execution-icon'},h(NavIcon,{name:group.group_type==='event'?'settings':'records'})),
            h('span',{className:'ka-execution-item-main'},
              h('strong',null,runtimeLabel(group)),
              model?h('span',{className:'ka-muted',title:model},model):null),
            h('span',{className:'ka-execution-item-time'},recordDate(group.last_at),
              h('small',null,tr('ux.runtime.event_count',{v0:group.count}))),
            outcomeLabel?h('span',{className:`ka-chip ${outcome?toneForStatus(outcome):'warn'}`},outcomeLabel):null,
            h('span',{className:'ka-execution-action'},tr('ux.runtime.inspect'),h('i',{'aria-hidden':true}))))
      })):h('div',{className:'ka-record-empty'},tr(loading?'records.center.loading':'records.center.no_events')),
      runtimeGroups.length>=100?h('div',{className:'ka-note'},tr('records.center.group_limit')):null,
      runtimeScope==='execution'?h(VideoJobRecords):null)
  }
  const requests=()=>h(Panel,{className:'fill ka-requests-panel'},
    h('div',{className:'ka-request-filters'},
      h('input',{className:'ka-input',type:'search',value:requestQuery,onChange:e=>setRequestQuery(e.target.value),placeholder:tr('records.form.search'),'aria-label':tr('records.form.search')}),
      h(KSelect,{value:requestSource,onChange:setRequestSource,ariaLabel:tr('records.source.filter'),options:[{value:'all',label:tr('records.source.all')},...filterGroups.map(value=>({value,label:`${tr(`records.group.${value}`)} (${groupCounts[value]||0})`}))]}),
      h(KSelect,{value:requestForm,onChange:setRequestForm,ariaLabel:tr('records.form.filter'),options:formOptions})),
    visibleTurns.length?h('div',{className:'ka-table-wrap'},h('table',{className:'ka-table ka-request-table'},
      h('colgroup',null,...['time','model','form','source','outcome','latency','usage'].map(k=>h('col',{key:k,className:`req-${k}`}))),
      h('thead',null,h('tr',null,...[`${tr('ui.79cc871ca992')} / ${tr('ui.76b9880829e0')}`,tr('ui.800bc641b018'),tr('records.form.title'),tr('ui.c63f79e6361e'),tr('ui.0a2c91cec6c8'),tr('records.metric.latency'),tr('ux.detail.usage')].map(x=>h('th',{key:x,scope:'col'},x)))),
      h('tbody',null,...visibleTurns.map((t,i)=>h('tr',{key:t.turn_id||i,className:'ka-record-table-row',onClick:()=>openDetail(t)},
        h('td',null,h('button',{type:'button',className:'ka-request-time',title:recordDate(t.started_at||((Number(t.timestamp||0))-(Number(t.total_ms||0)/1000))),onClick:e=>{e.stopPropagation();openDetail(t)}},recordWhen(t.started_at||((Number(t.timestamp||0))-(Number(t.total_ms||0)/1000)))),h('small',{className:'ka-muted',title:recordDate(t.completed_at||t.timestamp)},recordWhen(t.completed_at||t.timestamp))),
        h('td',null,h('strong',{title:t.served_model||'—'},turnName(t)),h('small',{className:'ka-muted'},providerLabel(t))),
        h('td',{className:'ka-request-form',title:requestFormIdentity(t).kind==='form'?formEvidence(t):undefined},h('strong',null,formName(requestFormIdentity(t))),requestFormIdentity(t).kind==='form'?h('small',{className:'ka-muted'},catalogPackName(modeCatalog,requestFormIdentity(t).pack)):null),
        h('td',{title:basisLabel(t),'aria-label':sourceLabel(t)},(()=>{const label=sourceLabel(t),separator=label.indexOf(' · ');return separator<0?h('strong',null,label):h(Fragment,null,h('strong',null,label.slice(0,separator)),h('small',{className:'ka-record-source-purpose'},label.slice(separator+3)))})()),
        h('td',{className:'ka-request-outcome',title:outcomeZh(t.outcome)},h('span',{className:statusColor(t.outcome)},outcomeZh(t.outcome))),
        h('td',{className:'ka-request-metric-cell'},h('div',{className:'ka-request-metrics ka-request-latency'},
          h('div',null,h('b',null,ms(t.total_ms)),h('span',{className:'ka-muted'},tr('records.metric.total'))),
          h('div',null,h('b',{title:tr('ui.29e30496a650')},t.first_visible_basis==='acp_reply_enqueued'?ms(t.first_visible_ms):'—'),h('span',{className:'ka-muted',title:tr('ui.29e30496a650')},tr('records.metric.first'))))),
        h('td',{className:'ka-request-metric-cell'},h('div',{className:'ka-request-metrics ka-request-usage'},
          ...[[tr('ui.e8850440f247'),reportedNumber(t,'input_tokens')],[tr('ui.ded698ae1e7e'),reportedNumber(t,'output_tokens')]].map(([label,value])=>h('div',{key:label},h('b',null,value),h('span',{className:'ka-muted'},label)))))
      )))
    )):h('div',{className:'ka-record-empty'},tr('ui.37b58f32f4bd'))
  )

  const routing=()=>h(Panel,{className:'fill'},
    routeEvents.length?h('div',{className:'ka-scroll ka-record-routing'},...routeEvents.map((e,i)=>{
      const d=e.data||{}, sig=d.signals||{}, candidates=Array.isArray(d.candidates)?d.candidates:[]
      const form=catalogPolicyName(modeCatalog,d.pack,d.policy,d.policy_label)
      const audit=d.form_decision||{}, status=audit.status||(d.selection_source==='ai_form_decision'?'ai':'')
      const method=['local','ai','fallback','skipped'].includes(status)?tr(`task_decision.record_${status}`):'—'
      const reasonKey=audit.reason?`task_decision.reason_${audit.reason}`:'', reason=reasonKey?tr(reasonKey):''
      const reasonText=['fallback','skipped'].includes(status)&&audit.reason?(reason===reasonKey?String(audit.reason):reason):''
      const judge=audit.judge_model&&audit.attempted!==false?resolveModel(audit.judge_provider,audit.judge_model):audit.configured_model?String(audit.configured_model):'—'
      const cost=Number.isFinite(audit.elapsed_ms)?`${ms(audit.elapsed_ms)}${Number.isFinite(audit.input_tokens)&&Number.isFinite(audit.output_tokens)?` · ${recordNumber(audit.input_tokens+audit.output_tokens)} Token`:''}`:'—'
      const facts=[[tr('records.center.type'),form],
        [tr('ux.detail.chosen_model'),resolveModel(d.provider_id,d.resolved_model,d.resolved_model_name)],
        [tr('records.center.provider'),resolveProvider(d.provider_id,d.provider_name)],
        [tr('task_decision.method'),reasonText?`${method} · ${reasonText}`:method],
        [tr(audit.configured_model&&(!audit.judge_model||audit.attempted===false)?'task_decision.configured_model':'task_decision.model'),judge],
        [tr('task_decision.cost'),cost]]
      const percent=value=>typeof value==='number' &&Number.isFinite(value)&&value>=0&&value<=1?`${Math.round(value*100)}%`:'—'
      const plan=routeReasoningPlan(d)
      const thinking=plan.thinking==='on'?tr('ui.b4217093bce3'):plan.thinking==='off'?tr('ui.a3332f1c9467'):plan.thinking==='default'?tr('records.route.default'):tr('records.route.unrecorded')
      const effort=plan.effort==='default'?tr('records.route.default'):plan.effort||tr('records.route.unrecorded')
      const signalRows=[[tr("ui.8a53ded169c6"),percent(sig.complexity)],[tr("ui.cc9c5d304794"),percent(sig.breadth)],[tr("ui.969642d75a78"),percent(sig.parallelizability)],[tr('records.route.planned_thinking'),thinking],[tr('records.route.planned_effort'),effort]]
      return h('article',{className:'ka-card ka-route-card',key:`${e.timestamp}-${i}`},
        h('div',{className:'ka-between'},h('b',{title:d.timestamp_basis==='turn_completion_only'?tr('records.route_time_unknown'):recordDate(audit.route_selected_at||audit.completed_at||e.timestamp)},d.timestamp_basis==='turn_completion_only'?'—':recordWhen(audit.route_selected_at||audit.completed_at||e.timestamp)),h('span',{className:'ka-muted'},d.pack?`${catalogPackName(modeCatalog,d.pack)} · ${form}`:'')),
        h('div',{className:'ka-route-grid'},...facts.map(([k,v])=>h('div',{className:'ka-route-fact',key:k},h('div',{className:'k'},k),h('div',{className:'v'},v)))),
        h('div',{className:'ka-route-signals'},...signalRows.map(([k,value])=>h('div',{className:'ka-route-signal',key:k},h('span',null,k),h('b',null,value)))),
        candidates.length?h('div',{className:'ka-route-candidates'},...candidates.slice(0,8).map((c,j)=>{const selected=String(c.provider_id||'')===String(d.provider_id||'')&&String(c.model||'')===String(d.resolved_model||'');return h('div',{className:`ka-route-candidate ${selected?'selected':''}`,key:j},h('span',null,resolveModel(c.provider_id,c.model,c.name)),h('span',null,resolveProvider(c.provider_id,c.provider_name)),h('span',null,selected?tr("ui.743aaf951e5d"):tr("ui.0461e4db1948")))})):null,
        h('details',{className:'ka-raw-event'},h('summary',null,tr("ui.7d21073549b4")),h('pre',{tabIndex:0,'aria-label':tr('ui.7d21073549b4')},JSON.stringify(d,null,2)))
      )
    })):h('div',{className:'ka-record-empty'},loading?tr('records.center.loading'):trace?.status?.mode==='off'?tr('records.trace_disabled'):tr("ui.64637cec9988"))
  )

  const recovery=()=>h(Panel,{className:'fill'},
    recoveredRuns.length?h('div',{className:'ka-record-work-list'},...recoveredRuns.map(r=>{
      const turn=turns.find(t=>String(t.run_id||'')===String(r.run_id||''))
      return h('article',{className:'ka-card ka-record-card',key:r.run_id},
        h('div',{className:'ka-record-card-head'},
          h('div',null,h('strong',null,tr('ux.recovery.entry_title')),
            h('div',{className:'ka-muted'},statusZh(r.status))),
          h('span',{className:statusColor(r.recovery_state)||'ka-muted'},statusZh(r.recovery_state))),
        h('div',{className:'ka-record-meta'},
          h('span',null,tr('ui.40354a74c249',{v0:(r.retry_count||0)})),
          h('span',null,tr('ui.b7ffa0686c65',{v0:(r.resume_count||0)})),
          h('span',null,tr('ui.be6a9c3bbfc0',{v0:(r.replan_count||0)}))),
        turn?h('button',{type:'button',className:'ka-btn small',style:{marginTop:9},onClick:()=>openDetail(turn)},tr('ux.recovery.view_request')):null,
        h('details',{className:'ka-record-disclosure'},h('summary',null,tr('ux.detail.technical')),
          h('div',{className:'ka-record-detail-grid'},
            h('div',{className:'k'},'Run ID'),h('div',{className:'v'},r.run_id),
            h('div',{className:'k'},tr('ux.detail.chosen_model')),h('div',{className:'v'},resolveModel(r.metadata?.provider_id,r.metadata?.model_id)))))
    })):h('div',{className:'ka-record-work-message'},
      h('strong',null,tr('ux.recovery.no_entries')),
      h('div',null,tr('ux.recovery.no_entries_detail')))
  )
  const workview=()=>h(Panel,{className:'fill'},
    h('div',{className:'ka-record-work-summary'},
      h('div',{className:'ka-record-work-stat'},h('span',{className:'k'},tr('ux.work.linked')),h('span',{className:'v'},linkedWork.length)),
      h('div',{className:'ka-record-work-stat'},h('span',{className:'k'},tr('ux.work.check')),h('span',{className:'v'},manualVerification)),
      h('div',{className:'ka-record-work-stat'},h('span',{className:'k'},tr('ux.work.diagnostics')),h('span',{className:'v'},executionDiagnostics))),
    attentionTotal>0?h('div',{className:'ka-record-work-message'},
      h('strong',null,tr('ux.work.attention')),
      tr('ux.work.attention_note'),
      attentionTotal>attentionItems.length?h('small',null,tr('work.attention.more',{v0:attentionTotal-attentionItems.length})):null):null,
    linkedWork.length?h('div',{className:'ka-record-work-list'},...linkedWork.map(task=>h('article',{className:'ka-card ka-record-card',key:task.taskId},
      h('div',{className:'ka-record-card-head'},
        h('div',null,h('strong',null,tr('ux.work.task_ref',{v0:shortId(task.taskId,16)})),
          h('div',{className:'ka-muted'},tr('ux.work.last_updated',{v0:recordWhen(task.lastUpdatedAt)}))),
        h('span',{className:task.requiresReview?'ka-warn':'ka-muted'},workSignal(task.executionSignal))),
      h('div',{className:'ka-record-meta'},
        h('span',null,tr('work.run_count',{v0:task.runCount||0})),
        h('span',null,tr('work.assignment_count',{v0:task.assignmentCount||0})),
        h('span',null,tr('work.session_count',{v0:task.sessionCount||0}))),
      h('details',{className:'ka-record-disclosure'},h('summary',null,tr('ux.work.execution_details')),
        ...task.runs.map(run=>h('div',{className:'ka-record-meta',key:run.runId,style:{padding:'8px 0',borderTop:'1px solid var(--ka-border-soft)',overflowWrap:'anywhere'}},
          h('span',null,`${tr('ux.work.execution')} ${shortId(run.runId,10)}`),
          h('span',null,workSignal(run.executionSignal)),
          h('span',null,run.modelId||'—'))))
    ))):h('div',{className:'ka-record-work-message'},
      h('strong',null,tr('ux.work.empty_title')),
      h('div',null,tr('ux.work.empty_explain')),
      h('small',null,tr('ux.work.scope_note'))),
    h('details',{className:'ka-record-disclosure'},
      h('summary',null,tr('ux.work.technical')),
      h('div',{className:'ka-note ka-record-scope'},tr('work.attention.note')),
      h('div',{className:'ka-note ka-record-scope'},tr('work.scope',{v0:work?.summary?.linkedTasksInWindow??0,v1:work?.summary?.linkedRunsInWindow??0}),work?.summary?.windowSaturated?' '+tr('work.retention'):''),
      ...attentionItems.map(item=>h('div',{className:'ka-record-meta',key:'attention:'+item.kind+':'+(item.taskId||item.sessionId)},
        h('span',null,item.taskId||shortId(item.sessionId,12)),h('span',null,workSignal(item.executionSignal)))),
      h('div',{className:'ka-note ka-record-scope'},tr('work.unlinked_heading',{v0:work?.summary?.unlinkedCrewRunsInWindow??0})),
      unlinkedCrewRuns.length?h('div',{className:'ka-record-work-list'},...unlinkedCrewRuns.map(run=>
        h('div',{key:run.runId,className:'ka-record-meta'},
          h('span',null,shortId(run.runId,12)),h('span',null,workSignal(run.executionSignal)),
          h('span',null,run.modelId||'—')))):h('div',{className:'ka-muted'},tr('work.unlinked_empty')))
  )
  const body=tab==='routing'?routing():tab==='runtime'?runtime():tab==='recovery'?recovery():tab==='work'?workview():requests()
  const selectedRoute=detailTrace.find(e=>e.event==='model.route.selected')?.data||{}
  const failureEvent=[...detailTrace].reverse().find(e=>/failed|error/i.test(String(e.event||''))&&(e.data?.message||e.data?.error||e.data?.reason))
  const failureReason=String(failureEvent?.data?.message||failureEvent?.data?.reason||failureEvent?.data?.error||'').trim()
  const cancelledEvent=detailTrace.find(e=>e.event==='control.cancel.requested')
  const cancelOrigin=String(selectedTurn?.cancel_source||cancelledEvent?.data?.source||'')
  const reasoningDetails=requestReasoningDetails(selectedTurn)
  const reasoningValue=value=>({on:tr('ui.b4217093bce3'),off:tr('ui.a3332f1c9467'),auto:tr('records.reasoning.auto'),
    default:tr('records.reasoning.default'),inactive:tr('records.reasoning.inactive'),mixed:tr('records.reasoning.mixed'),
    manual:tr('records.reasoning.manual'),background:tr('records.reasoning.background'),xhigh:'Extra High'}[value]||value||tr('records.route.unrecorded'))
  const reasoningValues=values=>values.length?values.map(reasoningValue).join(' / '):tr('records.route.unrecorded')
  const requestedEffort=reasoningDetails.effortMode?reasoningValue(reasoningDetails.effortMode)+(reasoningDetails.effortLevel?` (${reasoningValue(reasoningDetails.effortLevel)})`:''):tr('records.route.unrecorded')
  const drawer=selectedTurn?h('div',{className:'ka-record-drawer-backdrop',onMouseDown:e=>{if(e.target===e.currentTarget)closeDetail()}},
    h('aside',{className:'ka-record-drawer',role:'dialog','aria-modal':true,'aria-label':tr('ux.detail.title')},
      h('div',{className:'ka-record-drawer-head'},
        h('div',null,h('h2',null,tr('ux.detail.title')),
          h('div',{className:'ka-muted'},`${recordWhen(selectedTurn.started_at||((Number(selectedTurn.timestamp||0))-(Number(selectedTurn.total_ms||0)/1000)))} → ${recordWhen(selectedTurn.completed_at||selectedTurn.timestamp)}`)),
        h('button',{className:'ka-btn small',onClick:closeDetail},tr('records.center.close'))),
      h('div',{className:'ka-record-drawer-hero'},
        h('strong',null,selectedTurn.served_model?turnName(selectedTurn):tr('ux.detail.model_unknown')),
        h('div',{className:'meta'},
          h('span',{className:statusColor(selectedTurn.outcome)},outcomeZh(selectedTurn.outcome)),
          ' · ',ms(selectedTurn.total_ms),' · ',providerLabel(selectedTurn))),
      selectedTurn.outcome!=='success'&&failureReason?h('div',{className:'ka-record-failure'},
        h('strong',null,tr('ux.detail.error')),h('div',null,failureReason)):null,
      h('div',{className:'ka-record-drawer-section'},h('h3',null,tr('ux.detail.overview')),
        h('div',{className:'ka-record-detail-grid'},
          h('div',{className:'k'},tr('records.form.title')),
          h('div',{className:'v'},formLabel(selectedTurn)),
          h('div',{className:'k'},tr('records.form.evidence')),h('div',{className:'v'},formEvidence(selectedTurn)),
          h('div',{className:'k'},tr('ux.detail.source')),
          h('div',{className:'v'},sourceLabel(selectedTurn)),
          h('div',{className:'k'},tr('records.source.evidence')),h('div',{className:'v'},basisLabel(selectedTurn)),
          h('div',{className:'k'},tr('records.source.selection')),h('div',{className:'v'},selectionSourceZh(selectedTurn.selection_source)),
          selectedTurn.request_parent_session_id?h('div',{className:'k'},tr('records.source.parent')):null,
          selectedTurn.request_parent_session_id?h('div',{className:'v'},selectedTurn.request_parent_session_id):null,
          h('div',{className:'k'},tr('records.reasoning.thinking')),h('div',{className:'v'},`${reasoningValues(reasoningDetails.preferences)} → ${reasoningValues(reasoningDetails.actualThinking)}`),
          h('div',{className:'k'},tr('records.reasoning.effort')),h('div',{className:'v'},`${requestedEffort} → ${reasoningValues(reasoningDetails.actualEffort)}`),
          h('div',{className:'k'},tr('ux.detail.first_reply')),
          h('div',{className:'v'},selectedTurn.first_visible_basis==='acp_reply_enqueued'?ms(selectedTurn.first_visible_ms):'—'))),
      h('div',{className:'ka-record-drawer-section'},h('h3',null,tr('ux.detail.usage')),
        selectedTurn.outcome==='cancelled'&&(Number(selectedTurn.input_tokens)===0||Number(selectedTurn.output_tokens)===0)?h('div',{className:'ka-note'},tr('records.usage_cancelled_unknown')):null,
        h('div',{className:'ka-record-detail-grid'},
          h('div',{className:'k'},tr('records.usage_turn_input')),h('div',{className:'v'},reportedNumber(selectedTurn,'input_tokens')),
          h('div',{className:'k'},tr('records.usage_direct_input')),h('div',{className:'v'},directUsageDisplay(selectedTurn).direct),
          h('div',{className:'k'},tr('records.usage_direct_peak')),h('div',{className:'v'},directUsageDisplay(selectedTurn).peak),
          h('div',{className:'k'},tr('records.usage_direct_coverage')),h('div',{className:'v'},directUsageDisplay(selectedTurn).coverage),
          h('div',{className:'k'},tr('records.usage_child_input')),h('div',{className:'v'},directUsageDisplay(selectedTurn).child),
          h('div',{className:'k'},tr('ui.ded698ae1e7e')),h('div',{className:'v'},reportedNumber(selectedTurn,'output_tokens')),
          h('div',{className:'k'},tr('ui.c9d3b085e2f4')),h('div',{className:'v'},reportedNumber(selectedTurn,'reasoning_tokens','reasoning_usage_reported')),
          h('div',{className:'k'},tr('ui.987b1086b2c4')),h('div',{className:'v'},reportedNumber(selectedTurn,'cached_tokens','cache_usage_reported')),
          h('div',{className:'k'},tr('records.center.cache_share')),h('div',{className:'v'},Number(selectedTurn.cache_observed_input_tokens)>0?pct(selectedTurn.cache_observed_read_tokens/selectedTurn.cache_observed_input_tokens):'—'),
          h('div',{className:'k'},tr('context.cache_coverage')),h('div',{className:'v'},selectedTurn.cache_observed_input_tokens!=null?`${recordNumber(selectedTurn.cache_observed_input_tokens)} / ${recordNumber(selectedTurn.input_tokens)}`:'—'))),
      h('details',{className:'ka-record-disclosure'},h('summary',null,tr('ux.detail.model_details')),
        h('div',{className:'ka-record-detail-grid'},
          h('div',{className:'k'},tr('ux.detail.requested_model')),h('div',{className:'v'},userFacingSelection(selectedTurn.selection_requested)),
          h('div',{className:'k'},tr('adaptive.wire_id')),h('div',{className:'v'},selectedTurn.served_model||'—'),
          selectedTurn.served_model_name&&selectedTurn.served_model_name!==turnName(selectedTurn)?h('div',{className:'k'},tr('records.model_name_at_execution')):null,
          selectedTurn.served_model_name&&selectedTurn.served_model_name!==turnName(selectedTurn)?h('div',{className:'v'},selectedTurn.served_model_name):null,
          h('div',{className:'k'},tr('ux.detail.retry')),h('div',{className:'v'},`${selectedTurn.transport_retries||0} / ${selectedTurn.fallbacks||0}`),
          ...(selectedTurn.outcome==='cancelled'?[h('div',{className:'k',key:'ck'},tr('records.cancel_origin')),
            h('div',{className:'v',key:'cv'},cancelOrigin?(cancelOrigin==='client_session_cancel'?tr('records.cancel_origin_client_detail'):cancelOrigin==='client_session_close'?tr('records.cancel_origin_close_detail'):tr('records.cancel_origin_other',{v0:cancelOrigin})):tr('records.cancel_origin_unrecorded'))]:[])),
        h('div',{className:'ka-note'},reasoningDetails.recorded?tr('records.reasoning.basis'):tr('records.reasoning.legacy')),
        reasoningDetails.omitted?h('div',{className:'ka-note'},tr('records.reasoning.omitted',{v0:reasoningDetails.omitted})):null,
        reasoningDetails.calls.length?h('details',{className:'ka-record-disclosure'},
          h('summary',null,tr('records.reasoning.calls',{v0:reasoningDetails.count})),
          ...reasoningDetails.calls.map((row,i)=>h('div',{className:'ka-record-detail-grid',key:i},
            h('div',{className:'k'},`#${row.index||i+1} · ${row.role} / ${row.stage}`),
            h('div',{className:'v'},`${row.provider_id}/${row.model_id} · ${reasoningValue(row.thinking_preference)} → ${reasoningValue(row.thinking)} · ${reasoningValue(row.effort)}`)))):null,
        selectedTurn.route_diagnostics&&selectedTurn.mode_type!=='concrete'?h('details' ,{className:'ka-record-disclosure'},
          h('summary',null,tr('ux.detail.route_details')),
          h(RouteDiagnosticDetails,{diagnostic:selectedTurn.route_diagnostics,tr,resolveModel}),
          h('details',{className:'ka-raw-event'},h('summary',null,tr('ux.detail.raw_json')),
            h('pre',null,JSON.stringify(selectedTurn.route_diagnostics,null,2)))):null,
        selectedRoute&&Object.keys(selectedRoute).length?h('div',{className:'ka-record-detail-grid'},
          h('div',{className:'k'},tr('ux.detail.chosen_model')),
          h('div',{className:'v'},resolveModel(selectedRoute.provider_id,selectedRoute.resolved_model,selectedRoute.resolved_model_name))):null),
      h('details',{className:'ka-record-disclosure'},h('summary',null,tr('ux.detail.technical')),
        h('div',{className:'ka-record-detail-grid'},
          h('div',{className:'k'},tr('records.center.session')),h('div',{className:'v'},selectedTurn.session_id||'—'),
          h('div',{className:'k'},`${tr('records.center.provider')} ID`),h('div',{className:'v'},selectedTurn.provider_id||'—'),
          h('div',{className:'k'},'Turn ID'),h('div',{className:'v'},selectedTurn.turn_id||'—'),
          h('div',{className:'k'},'Run ID'),h('div',{className:'v'},selectedTurn.run_id||'—')),
        h('details',{className:'ka-record-disclosure',onToggle:event=>setShowEventRows(event.currentTarget.open)},h('summary',null,tr('ux.detail.events',{v0:detailTrace.length})),
          !selectedTurn.turn_id&&!selectedTurn.run_id?h('div',{className:'ka-note'},tr('ui.51e14f31ab30')):
          detailBusy?h('div',{className:'ka-muted'},tr('ui.902c64c0cc7a')):
          detailError?h('div',{className:'ka-err'},detailError):
          detailTrace.length&&!showEventRows?null:detailTrace.length?h('div',{className:'ka-record-trace'},...detailTrace.map((e,i)=>
            h('div',{className:'ka-record-trace-row',key:`${e.timestamp}-${i}`},
              h('span',{className:'seq'},`#${i+1}`),
              h('span',{className:`event ${traceEventColor(e.event)}`},traceEventLabel(e.event)),
              h('span',{className:'time'},recordWhen(e.timestamp)),
              h('details',null,h('summary',null,tr('ux.detail.raw_json')),
                h('pre',null,JSON.stringify(e.data||{},null,2)))))):
          h('div',{className:'ka-muted'},tr('ui.cb8f458c10d5')))))
  ):null
  const groupEvents=selectedGroup?groupTrace(detailTrace,selectedGroup):[]
  const stages=stageTrace(groupEvents)
  const groupOutcome=traceOutcome(groupEvents)
  const stageTitle=kind=>tr({
    context:'execution.stage_context',routing:'execution.stage_routing',model:'execution.stage_model',
    tools:'execution.stage_tools',agents:'execution.stage_agents',review:'execution.stage_review',
    recovery:'execution.stage_recovery',result:'execution.stage_result',
  }[kind])
  const stageFact=entry=>{
    const facts=entry.data||{}
    const model=facts.served_model||facts.resolved_model||facts.chosen_model||facts.model||facts.review_model||facts.worker_model
    const provider=facts.provider_id||facts.chosen_provider||facts.review_provider||facts.worker_provider
    const name=typeof model==='string'&&model?[provider?resolveProvider(provider,facts.provider_name):'',resolveModel(provider,model,facts.served_model?facts.served_model_name:model===facts.resolved_model?facts.resolved_model_name:'')].filter(Boolean).join(' / '):''
    const elapsed=facts.total_ms??facts.upstream_elapsed_ms??facts.elapsed_ms
    if(entry.event==='context.compaction.committed'&&facts.estimate_kind==='transcript_only'){
      return tr('context.compaction_estimate',{v0:facts.before,v1:facts.after})
    }
    if(entry.event==='context.crew_delivery'&&facts.estimate_kind==='local_heuristic'){
      return tr('context.trace_estimate',{v0:facts.estimate_before,v1:facts.estimate_after,v2:facts.input_budget,v3:facts.omitted_messages,v4:facts.clipped_tool_results})
    }
    if(entry.event==='model.background.admission_rejected'){
      return [tr(facts.reason==='unavailable_pin'?'task_decision.background_unavailable_pin':'task_decision.background_missing_pin'),tr('task_decision.not_dispatched')].join(' · ')
    }
    if(entry.event==='model.route.commercial_scope'){
      const utility=utilityCopy(facts.utility,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES)
      return [name,utility,facts.status==='skipped'?statusZh('skipped'):tr('task_decision.reason_decision_commercial_scope'),tr('task_decision.not_dispatched')].filter(Boolean).join(' · ')
    }
    return [name,facts.tool,facts.status?statusZh(facts.status):'',elapsed?ms(elapsed):'',facts.error_kind||facts.error_type].filter(Boolean).join(' · ')
  }
  const stageEventTitle=entry=>{
    if(entry.event==='turn.completed'&&entry.data?.outcome)return outcomeZh(entry.data.outcome)
    if(entry.event==='context.crew_received')return tr('execution.context_received')
    if(entry.event==='context.crew_delivery')return tr('execution.context_delivered')
    if(entry.event==='context.budget.applied')return tr('execution.context_budget')
    if(entry.event==='context.compaction.committed')return tr('context.compaction_committed')
    if(entry.event==='tool.dispatch.blocked')return tr('execution.tool_blocked')
    if(entry.event.startsWith('model.execution.'))return tr('execution.stage_review')
    if(/^model\.background_(?:type|auto)\.routed$/.test(entry.event))return tr('ui.6a9a70d4f864')
    return traceEventLabel(entry.event)
  }
  const processRow=(entry,index)=>{
    const facts=stageFact(entry)
    const tone=entry.event==='turn.completed'?statusColor(entry.data?.outcome):traceEventColor(entry.event)
    return h('li',{key:index,className:'ka-execution-step'},
      h('span',null,h('strong',{className:tone},stageEventTitle(entry)),facts?h('small',null,facts):null),
      h('time',null,recordWhen(entry.timestamp)))
  }
  const groupDrawer=selectedGroup?h('div',{className:'ka-record-drawer-backdrop',onMouseDown:e=>{if(e.target===e.currentTarget)closeDetail()}},
    h('aside',{className:'ka-record-drawer ka-execution-drawer',role:'dialog','aria-modal':true,'aria-label':tr('ux.runtime.title'),tabIndex:-1,
      onKeyDown:e=>{if(e.key==='Escape'){e.stopPropagation();closeDetail()}else trapDialogTab(e,e.currentTarget)}},
      h('div',{className:'ka-record-drawer-head'},
        h('div',null,h('h2',null,tr('ux.runtime.title')),h('div',{className:'ka-muted'},runtimeLabel(selectedGroup))),
        h('button',{type:'button',ref:groupCloseButton,className:'ka-btn small',onClick:closeDetail},tr('records.center.close'))),
      h('div',{className:'ka-execution-summary'},
        h('div',null,h('strong',null,recordDate(selectedGroup.first_at)),h('small',null,tr('ux.runtime.event_count',{v0:selectedGroup.count}))),
        groupOutcome?h('span',{className:`ka-chip ${toneForStatus(groupOutcome)}`},outcomeZh(groupOutcome)):null),
      detailBusy?h('div',{className:'ka-record-empty',role:'status'},tr('records.center.loading')):
        detailError?h('div',{className:'ka-record-failure',role:'alert'},detailError):
        h('div',{className:'ka-execution-drawer-content'},
          groupEvents.length<selectedGroup.count?h('div',{className:'ka-note'},tr('execution.partial_trace',{v0:groupEvents.length,v1:selectedGroup.count})):null,
          stages.length?h('ol',{className:'ka-execution-timeline','aria-label':tr('ux.runtime.title')},
            stages.map(({kind,events:steps},index)=>h('li',{key:index,className:`ka-execution-stage ${kind}`},
              h('div',{className:'ka-execution-stage-head'},h('strong',null,stageTitle(kind)),h('time',null,recordWhen(steps[0].timestamp))),
              steps.length>1?h('details',{className:'ka-execution-more'},
                h('summary',{tabIndex:0},tr('execution.earlier_steps',{v0:steps.length-1})),
                h('ul',{className:'ka-execution-steps'},steps.slice(0,-1).map(processRow))):null,
              h('ul',{className:'ka-execution-steps'},processRow(steps.at(-1),steps.length-1))))
          ):h('div',{className:'ka-record-empty'},tr(groupEvents.length?'execution.technical_only':'records.center.no_events')),
          h('details',{className:'ka-record-disclosure',onToggle:event=>setShowEventRows(event.currentTarget.open)},
            h('summary',{tabIndex:0},tr('ux.detail.technical')),
            h('div',{className:'ka-record-detail-grid'},
              h('div',{className:'k'},tr('ux.detail.group_id')),h('div',{className:'v'},selectedGroup.group_id)),
            showEventRows&&groupEvents.length?h('div',{className:'ka-record-trace'},groupEvents.map((e,i)=>
              h('div',{className:'ka-record-trace-row',key:`${e.timestamp}-${i}`},
                h('span',{className:'seq'},`#${i+1}`),h('span',{className:`event ${traceEventColor(e.event)}`},e.event||'—'),
                h('span',{className:'time'},recordWhen(e.timestamp)),
                h('details',null,h('summary',{tabIndex:0},tr('ux.detail.raw_json')),h('pre',null,JSON.stringify(e.data||{},null,2)))))):null))
    )
  ):null
  return h('div',{className:'ka-page ka-record-page',style:{position:'relative'}},
    loading&&!error?h('div',{className:'ka-note',role:'status','aria-live':'polite'},tr('records.center.loading')):null,
    error?h('div',{className:'ka-note err',role:'alert','aria-live':'polite'},
      h('div',null,error),
      onRetry?h('button',{type:'button',className:'ka-btn small',style:{marginTop:'6px'},onClick:()=>onRetry()},tr("ui.38108eaa1d32")):null):null,
    usage,
    clearFeedback?h('div',{className:`ka-record-clear-feedback ${clearFeedback.kind}`,role:clearFeedback.kind==='err'?'alert':'status','aria-live':'polite'},clearFeedback.message):null,
    h('section',{className:'ka-record-workspace'},
      h('div',{className:'ka-record-tabbar'},h(Tabs,{items:[{id:'requests',label:tr('records.center.requests')},{id:'routing',label:tr('records.center.routes')},{id:'runtime',label:tr('ux.runtime.title')},{id:'recovery',label:tr('ux.recovery.title')},{id:'work',label:tr('ux.work.title')}],value:tab,onChange:setTab}),
        tab==='requests'?h('span',{className:'ka-record-count ka-muted'},`${visibleTurns.length} / ${turns.length}`):null),
      h('div',{className:'ka-record-body'},body)),
    drawer,
    groupDrawer
  )
}

return {RecordsPage}
}

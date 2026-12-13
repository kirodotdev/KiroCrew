// Keep Overview, sidebar and Records consistent after a successful history
// mutation. This is a pure UI projection, never an authorization decision.
export function emptyTurnSummary(){
  return {
    turns:0,success:0,failed:0,cancelled:0,interrupted:0,
    input_tokens:0,output_tokens:0,cached_tokens:0,cache_write_tokens:0,
    reasoning_tokens:0,cache_usage_reported_turns:0,reasoning_usage_reported_turns:0,
    median_first_visible_ms:null,median_total_ms:null,cache_hit_rate:null,
    last24:{requests:0,success:0,failed:0,avg_total_ms:null,
      median_upstream_ms:null,median_tool_ms:null},
    hourly:[],error_categories:{},
  }
}

export function projectTurnSummary(status,summary){
  if(!status||status.partial||!summary||!Array.isArray(summary.hourly))return status
  // Avoid redundant renders during a no-change revision poll.
  if(JSON.stringify(status.diagnostics)===JSON.stringify(summary))return status
  const outcome={
    turns:Number(summary.turns||0),success:Number(summary.success||0),
    failed:Number(summary.failed||0),cancelled:Number(summary.cancelled||0),
    interrupted:Number(summary.interrupted||0),
    error_categories:summary.error_categories||{},
  }
  return {
    ...status,
    diagnostics:summary,
    overview:{...status.overview,diagnostics:{...status.overview?.diagnostics,...summary},
      request_outcome:outcome},
  }
}

// A fast turn preview gets a short head start. If its read is slow, start
// fetching the authoritative snapshot while the preview can still paint.
export function waitForRecordsPreview(request, budgetMs=120){
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(resolve,budgetMs)
    request.then(
      value=>{clearTimeout(timer);resolve(value)},
      error=>{clearTimeout(timer);reject(error)}
    )
  })
}

// Group filters for readability; individual source identities remain intact.
export const RECORD_SOURCE_GROUPS = Object.freeze({
  chat: Object.freeze(['session','bot','guest','side','thread','form_decision','native_decision']),
  system: Object.freeze(['background','secretary','dashboard_agent']),
  knowledge: Object.freeze(['knowledge','consolidation']),
  collaboration: Object.freeze(['conductor','worker','subagent']),
  automation: Object.freeze(['cron','heartbeat','taskrunner','workflow','workflow_author','research']),
  unknown: Object.freeze(['custom_agent','unknown']),
})
export function recordSourceGroup(source){
  return Object.keys(RECORD_SOURCE_GROUPS).find(k=>RECORD_SOURCE_GROUPS[k].includes(source))||'unknown'
}

// Route-time plan, never the provider's actual or aggregate turn controls.
export function routeReasoningPlan(data){
  const rows=Array.isArray(data?.candidates)?data.candidates:[]
  const selected=data?.provider_id&&data?.resolved_model?rows.find(row=>
    row?.provider_id===data.provider_id&&row?.model===data.resolved_model):null
  const thinking=data?.planned_thinking??selected?.planned_thinking
  const effort=data?.planned_effort??selected?.planned_effort
  return {thinking:['on','off','default'].includes(thinking)?thinking:null,
    effort:typeof effort==='string'&&effort.length>0&&effort.length<=64&&/^[a-z0-9_-]+$/i.test(effort)?effort:null}
}

// Historical request controls, not current model configuration or route plan.
export function requestReasoningDetails(turn){
  const recorded=Array.isArray(turn?.reasoning_calls)
  const calls=recorded?turn.reasoning_calls.filter(row=>row&&typeof row==='object').slice(0,64):[]
  const allowed=(v,keys)=>typeof v==='string'&&keys.includes(v)?v:null
  const levels=['minimal','low','medium','high','xhigh','max','default','inactive','mixed']
  const modes=['auto','on','off','default','mixed']
  const unique=xs=>[...new Set(xs.filter(Boolean))]
  const summary=(field,key,keys)=>unique((Array.isArray(turn?.[field])?turn[field]:calls.map(r=>r[key])).map(v=>allowed(v,keys)))
  const actualThinking=recorded?summary('reasoning_completed_modes','thinking',modes):unique([allowed(turn?.thinking_mode,modes)])
  const actualEffort=recorded?summary('reasoning_completed_efforts','effort',levels):unique([allowed(turn?.effort,levels)])
  const observedPreferences=summary('reasoning_completed_preferences','thinking_preference',modes)
  const preferences=recorded&&observedPreferences.length?observedPreferences:unique([allowed(turn?.thinking_preference,modes)])
  const count=recorded&&Number.isSafeInteger(turn?.reasoning_call_count)?Math.max(calls.length,turn.reasoning_call_count):calls.length
  return {recorded,calls,count,omitted:count-calls.length,actualThinking,actualEffort,preferences,
    effortMode:allowed(turn?.requested_effort_mode,['auto','manual','default','background']),
    effortLevel:allowed(turn?.requested_effort_level,levels.slice(0,6))}
}

// The backend projects only recorded execution evidence. No inference from
// the current selected form, provider identity, or a neighbouring request.
export function requestFormIdentity(turn){
  const f=turn?.request_form
  if(f?.kind==='none')return {key:'none',kind:'none',pack:'',policy:'',basis:'not_applicable'}
  if(f?.kind==='form'&&[f.pack,f.policy].every(v=>typeof v==='string'&&/^[a-z0-9_-]{1,64}$/.test(v))){
    return {key:`${f.pack}:${f.policy}`,kind:'form',pack:f.pack,policy:f.policy,basis:f.basis}
  }
  return {key:f?.kind==='direct'?'direct':'unknown',kind:f?.kind==='direct'?'direct':'unknown',pack:'',policy:'',basis:f?.kind==='direct'?'concrete_selection':'unknown'}
}

// Display filtering groups all requests without recorded forms; keep evidence intact.
export function requestFormFilterKey(turn){
  const f=requestFormIdentity(turn)
  return f.kind==='form'?f.key:'none'
}

// Timestamp units for BYO metadata are epoch seconds, rendered in the host's
// local timezone. Official provider dates retain their own parsing contract.
export function formatRecordTimestamp(stamp,locale,timeOnly=false){
  if(typeof stamp!=='number'||!Number.isFinite(stamp)||stamp<=0)return '—'
  const d=new Date(stamp*1000)
  if(!Number.isFinite(d.getTime()))return '—'
  return d.toLocaleString(locale,{...(timeOnly?{}:{year:'numeric',month:'2-digit',day:'2-digit'}),hour:'2-digit',minute:'2-digit',second:'2-digit'})
}

export function sharedUsageMetrics(base,usage){
  if(!usage)return base
  const counters=Object.fromEntries(['input_tokens','output_tokens','cached_tokens','cache_write_tokens','reasoning_tokens'].map(k=>[k,usage[k]??null]))
  return {...base,...counters,cache_read_token_share:usage.cache_read_token_share??null,cache_hit_rate:usage.cache_read_token_share??null,
    cache_usage_reported_turns:usage.reported_rounds?.cached_tokens||0,reasoning_usage_reported_turns:usage.reported_rounds?.reasoning_tokens||0,
    cache_write_usage_reported_turns:usage.reported_rounds?.cache_write_tokens||0}
}

export function mergeAccountLocalUsage(accounts,snapshot){
  if(!snapshot)return accounts
  return accounts.map(row=>({...row,local_usage:snapshot.usage?.[row.provider_id]||{completed_rounds:0,source:'retained_records',recording_enabled:snapshot.recording_enabled,
    unassigned_turns:snapshot.total?.unassigned?.turns||0}}))
}

import {createElement as h, useCallback, useEffect, useMemo, useRef, useState} from 'react'
import {selectRecentModeRoute,visibleModeChoices,modelUsageSegments} from './mode_switch.mjs'
import {createModelDisplayResolver,createProviderDisplayResolver} from './model_display.mjs'
import {createUsageColorResolver,usageRowKey,usageColorStyle,usageShare,usagePresentation,OTHER_USAGE_COLOR} from './provider_usage_colors.mjs'
import {tr,nfmt,ms,when,duration,statusColor,canonicalFormName,localizedType,modeModelStrategy,modeModelStrategyNote,catalogPolicyName,Panel,KSelect,HeaderNotice,appVisible} from './ui_common.mjs'

export function createModesPage({api,warmReads}){
// Visualize only valid ledger shares. Unknown or inconsistent totals do not
// become an artificial 100% pie. The existing textual ledger remains authoritative.
function UsageRing({rows,label,labelFor,colorFor,modelCount,active,onActive}){
  const segments=modelUsageSegments(rows)
  if(!segments)return null
  return h('svg',{className:'ka-usage-ring',viewBox:'0 0 100 100',role:'img','aria-label':label},
    h('circle',{cx:50,cy:50,r:39,fill:'none',stroke:'var(--ka-border-soft)',strokeWidth:9}),
    ...segments.map(({percent,start,index})=>{
      const row=rows[index],key=row.other?'other':usageRowKey(row)
      return h('circle',{key,cx:50,cy:50,r:39,pathLength:100,fill:'none',stroke:'var(--ka-usage-color)',strokeWidth:9,strokeDasharray:`${percent} ${100-percent}`,strokeDashoffset:-start,transform:'rotate(-90 50 50)',style:usageColorStyle(row.other?OTHER_USAGE_COLOR:colorFor(row)),className:'ka-usage-segment'+(active&&active!==key?' is-dim':''),onPointerEnter:()=>onActive(key),onPointerLeave:()=>onActive(null)},h('title',null,`${labelFor(row)} · ${Math.round(percent)}%`))
    }),
    h('text',{x:50,y:54,textAnchor:'middle',fill:'currentColor',fontSize:18,fontWeight:650},String(modelCount)))
}
function UsageDistribution({rows,providers,usageLabel}){
  const [expanded,setExpanded]=useState(false),[active,setActive]=useState(null)
  const colorFor=useMemo(()=>createUsageColorResolver(providers),[providers])
  const {head,tail,other,ringRows}=useMemo(()=>usagePresentation(rows),[rows])
  const labelFor=row=>row.other?tr('mode.usage_other',{v0:tail.length}):usageLabel(row)
  const tailKeys=new Set(tail.map(usageRowKey))
  const ringActive=tailKeys.has(active)?'other':active
  const renderRow=row=>{
    const key=usageRowKey(row),share=usageShare(row)
    return h('div',{className:'ka-usage-row'+(active===key||(active==='other'&&tailKeys.has(key))?' is-active':''),key,style:usageColorStyle(colorFor(row)),tabIndex:0,onPointerEnter:()=>setActive(key),onPointerLeave:()=>setActive(null),onFocus:()=>setActive(key),onBlur:()=>setActive(null)},
      h('div',{className:'ka-usage-name',title:`${row.provider_id} / ${row.model}`},h('span',{className:'ka-usage-swatch','aria-hidden':true}),usageLabel(row)),
      h('div',{className:'ka-bar'},share==null?null:h('i',{style:{width:`${share*100}%`,background:'var(--ka-usage-color)'}})),
      h('span',{className:'ka-usage-pct'},share==null?'—':`${Math.round(share*100)}%`),
      h('span',{className:'ka-muted ka-usage-count'},tr('ui.7953844ec64d',{v0:row.calls??row.turns??0})))
  }
  return h('div',{className:'ka-usage-visual'+(rows.length<=3?' is-compact':'')},h(UsageRing,{rows:ringRows,label:tr('ui.2e6e3c2d2418'),labelFor,colorFor,modelCount:rows.length,active:ringActive,onActive:setActive}),
    h('div',{className:'ka-usage-list'},...head.map(renderRow),
      other?h('button',{type:'button',className:'ka-usage-other'+(active==='other'?' is-active':''),style:usageColorStyle(OTHER_USAGE_COLOR),'aria-expanded':expanded,onClick:()=>setExpanded(v=>!v),onPointerEnter:()=>setActive('other'),onPointerLeave:()=>setActive(null),onFocus:()=>setActive('other'),onBlur:()=>setActive(null)},
        h('span',{className:'ka-usage-swatch','aria-hidden':true}),labelFor(other),h('span',{className:'ka-muted'},other.share==null?'—':`${Math.round(other.share*100)}%`),h('span',{className:'ka-muted'},tr(expanded?'mode.usage_collapse':'mode.usage_expand'))):null,
      ...(expanded?tail.map(renderRow):[])))
}
function ModesPage({router,onSelectMode,modeSaving=false,onReadError,noticeText="",noticeError=false,providers=[]}){
  const resolveModel=useMemo(()=>createModelDisplayResolver(providers),[providers])
  const catalog=router?.catalog||{}
  const packs=Array.isArray(catalog.packs)?catalog.packs:[]
  // Backend catalogue owns built-in order; the declared default comes first.
  // No Mode ID may be hard-coded here when more first-party Modes are added.
  const orderedPacks=[...packs].sort((a,b)=>Number(b.default===true)-Number(a.default===true))
  // Cards browse details. A separate explicit action saves the new-chat default.
  // Neither browsing nor saving retargets a running session.
  const savedPackId=router?.pack||orderedPacks.find(p=>p.enabled!==false)?.id||''
  const packMap=new Map(packs.map(p=>[p.id,p]))
  const packId=savedPackId
  const visibleTypes=visibleModeChoices(orderedPacks,packId)
  const active=packMap.get(packId)||orderedPacks[0]||{policies:[]}
  const [routing,setRouting]=useState(()=>warmReads.value('routing')||null)
  const defaultType=router?.policy||active.default_policy||active.policies?.[0]?.id||''
  const [viewingType,setViewingType]=useState(defaultType)
  const viewingPackRef=useRef(packId)
  const routingPending=useRef(null)
  const lastRoutingLoad=useRef({pack:warmReads.value('routing')?.pack||null,time:warmReads.stamp('routing')})
  const load=useCallback(async(force=false)=>{
    if(routingPending.current?.pack===packId)return routingPending.current.promise
    if(!force&&lastRoutingLoad.current.pack===packId&&Date.now()-lastRoutingLoad.current.time<20000)return
    const pending=(async()=>{
      try{const epoch=warmReads.epoch('routing');const result=await warmReads.read('routing',()=>api('/routing?compact=1'));if(epoch===warmReads.epoch('routing')&&routingPending.current?.promise===pending&&result?.pack===packId){setRouting(result);lastRoutingLoad.current={pack:packId,time:Date.now()};onReadError('')}}
      catch(e){if(routingPending.current?.promise===pending)onReadError(e.message)}
    })()
    routingPending.current={pack:packId,promise:pending}
    try{await pending}finally{if(routingPending.current?.promise===pending)routingPending.current=null}
  },[packId,onReadError])
  useEffect(()=>{
    if(modeSaving)return
    load().catch(()=>{})
    // Visible-page refresh only; host diagnostics are not part of this view.
    const refresh=()=>{if(appVisible())load().catch(()=>{})}
    document.addEventListener('visibilitychange',refresh)
    window.addEventListener('focus',refresh)
    const timer=setInterval(refresh,60000) // while visible; 20 s cooldown
    return ()=>{clearInterval(timer);document.removeEventListener('visibilitychange',refresh);window.removeEventListener('focus',refresh)}
  },[load,packId,modeSaving])

  const policies=active.policies||[]
  const policyIds=policies.map(p=>p.id).join('|')
  useEffect(()=>{
    if(viewingPackRef.current!==packId){viewingPackRef.current=packId;setViewingType(defaultType);return}
    setViewingType(prev=>policies.some(p=>p.id===prev)?prev:defaultType)
  },[packId,policyIds,defaultType])
  const liveMap=new Map(((routing?.pack===packId?routing?.policies:[])||[]).map(p=>[p.id,p]))
  const selected=policies.some(p=>p.id===viewingType)?viewingType:defaultType
  const policy=liveMap.get(selected)||policies.find(p=>p.id===selected)||{}
  const currentId=policy.id||selected
  const recent=selectRecentModeRoute(policy,routing,packId,currentId)
  const workerMode=String(policy.worker_mode||'none')
  const splitText=workerMode==='always'?(policy.lightweight_single_pass?tr('mode.worker_substantive'):tr("ui.7964d1818505")):workerMode==='adaptive'?tr("ui.74b0d1125be7"):tr("ui.6246c440c794")
  const parallelText=workerMode==='none'?tr("ui.c19a9376c09e"):policy.max_parallel?tr("ui.4e3d02888833",{v0:(policy.max_parallel)}):tr("ui.74b0d1125be7")
  const modelRangeText=modeModelStrategy(packId,currentId,policy.tier_pool)
  const modelRangeNote=modeModelStrategyNote(packId,currentId)
  const reviewText=!policy.secondary_enabled?tr("ui.6c14bd7f6f9e"):policy.secondary_always?(policy.lightweight_single_pass?tr('mode.review_substantive'):tr("ui.ba368b24db61")):tr("ui.74b0d1125be7")
  const writerText=policy.single_writer===false?tr("ui.b895ef562db8"):tr("ui.03b9f476bce9")
  const signals=recent?.signals||{}
  const profileRows=[
    [tr("ui.8a53ded169c6"),signals.complexity??recent?.complexity],
    [tr("ui.cc9c5d304794"),signals.breadth],
    [tr("ui.969642d75a78"),signals.parallelizability],
    [tr("ui.96a9697379e2"),signals.risk],
    [tr("ui.689364eeecb4"),signals.write_intensity],
    [tr("ui.f4dcf66d6ca9"),signals.verification_value]
  ]
  const usage=policy?.recent_usage||{window_hours:60,turns:0,success:0,failed:0,other:0,models:[],recent_calls:[]}
  const usageModels=Array.isArray(usage.models)?usage.models:[]
  const providerCalls=usage.provider_calls||{}
  const hasActualCalls=Number(providerCalls.calls||0)>0
  const displayedModels=hasActualCalls?(providerCalls.models||[]):usageModels
  // Show a provider suffix only where a relay and a direct provider share a name.
  const usageNameProviders=new Map()
  for(const row of displayedModels){
    const name=resolveModel(row.provider_id,row.model,row.name)
    if(!usageNameProviders.has(name))usageNameProviders.set(name,new Set())
    usageNameProviders.get(name).add(row.provider_id)
  }
  const resolveProvider=useMemo(()=>createProviderDisplayResolver(providers),[providers])
  const usageLabel=row=>{
    const name=resolveModel(row.provider_id,row.model,row.name)
    return (usageNameProviders.get(name)?.size||0)>1?`${name} (${resolveProvider(row.provider_id)} · ${row.provider_id})`:name
  }
  // One ACP turn can involve several provider invocations. Prefer the actual
  // terminal-round ledger; a turn summary must never be mislabeled as calls.
  const recentCalls=hasActualCalls?(providerCalls.recent_calls||[]):(Array.isArray(usage.recent_calls)?usage.recent_calls:[])
  const displayCount=hasActualCalls?providerCalls.calls:(usage.turns??0)
  const displaySuccess=hasActualCalls?providerCalls.success:(usage.turns>0?usage.success:0)
  const displayFailed=hasActualCalls?providerCalls.failed:(usage.turns>0?usage.failed:0)
  const displayMedian=hasActualCalls?providerCalls.median_total_ms:usage.median_total_ms
  const diversity=usage.diversity||{}
  // Selecting a pack is an explicit configuration change. Use the existing
  // serialized save queue, shared optimistic state and failure rollback.
  const changePack=value=>{
    if(value===packId)return
    const target=packMap.get(value)
    if(!target||target.enabled===false)return
    const policy=target.default_policy||target.policies?.[0]?.id
    if(!policy||!target.policies?.some(p=>p.id===policy))return
    onSelectMode(value,policy)
  }
  const changeType=value=>{
    if(policies.some(p=>p.id===value))setViewingType(value)
  }

  const content=h('div',{className:'ka-mode-body'},
    h(Panel,{title:tr('mode.details_title'),description:localizedType(packId,currentId,'short',policy.short_description||policy.description||''),className:'fill ka-mode-detail'},
      h('div',{className:'ka-mode-detail-content'},
        h('dl',{className:'ka-kv ka-mode-kv'},
          h('dt',null,tr("ui.24575c56a20e")),h('dd',{title:modelRangeNote||undefined},modelRangeText),
          h('dt',null,tr("ui.a9fab3668d6a")),h('dd',null,splitText),
          h('dt',null,tr("ui.9656348a5dfa")),h('dd',null,parallelText),
          h('dt',null,tr("ui.7d3c79af948e")),h('dd',null,writerText),
          h('dt',null,tr("ui.bd31109c9bbc")),h('dd',null,reviewText),
          h('dt',null,tr("ui.2cb9f466c85d")),h('dd',{className:'ka-ok'},tr("ui.d78cde076b67"))
        ),
        h('div',{className:'ka-sep'}),
        h('div',{className:'ka-card-title'},tr("ui.8cb83534519e")),
        recent?h('div',{className:'ka-profile-bars'},...profileRows.map(([label,value])=>{
          const known=value!=null&&Number.isFinite(Number(value))
          const v=known?Math.max(0,Math.min(1,Number(value))):0
          return h('div',{className:'ka-bar-row',key:label},
            h('span',null,label),
            h('div',{className:'ka-bar'},known?h('i',{style:{width:`${v*100}%`}}):null),
            h('span',{className:'ka-muted'},known?`${Math.round(v*100)}%`:'—')
          )
        })):h('div',{className:'ka-mode-empty compact'},tr("ui.e1cabbe0a0fd"))
      )
    ),
    h(Panel,{title:tr("ui.d2e30f5367bc"),description:tr("ui.38d1cb640c3f",{v0:canonicalFormName(currentId,policy.display_name)}),className:'fill ka-mode-usage'},
        h('div',{className:'ka-mode-usage-summary'},
          h('div',{className:'ka-mode-usage-stat'},h('span',null,tr(hasActualCalls?'mode.actual_calls':usage.turns>0?'mode.turn_summaries':'mode.actual_calls')),h('b',null,displayCount==null?'—':nfmt(displayCount))),
          h('div',{className:'ka-mode-usage-stat'},h('span',null,tr("ui.51991a5d111a")),h('b',{className:'ka-ok'},displaySuccess==null?'—':nfmt(displaySuccess))),
          h('div',{className:'ka-mode-usage-stat'},h('span',null,tr("ui.3e3c8068bb0e")),h('b',{className:'ka-err'},displayFailed==null?'—':nfmt(displayFailed))),
          h('div',{className:'ka-mode-usage-stat'},h('span',null,tr("ui.4cbcfa332d26")),h('b',null,displayCount===0?tr('ui.0cc05a38ad9b',{v0:0}):ms(displayMedian)))
      ),
      h('div',{className:'ka-scroll ka-mode-usage-scroll'},
        // The Modes page is a normal usage report, not a Durable Run
        // administration view. Only show a small explanation when evidence
        // cannot support model-level counts; never display terminal jargon.
        !hasActualCalls&&(usage.turns>0||usage.terminal_runs>0)?h('div',{className:'ka-r43-note',role:'note'},
          tr(usage.turns>0?'mode.calls_source_turns':'mode.calls_unavailable')):null,
        h('div',{className:'ka-sep'}),
        h('div',{className:'ka-card-title'},tr('routing.r43_usage')),
        h('div',{className:'ka-r43-note'},tr(hasActualCalls?'mode.trace_sample':'routing.r43_sample',{v0:hasActualCalls?providerCalls.calls:diversity.sample_turns||0,v1:hasActualCalls?displayedModels.length:diversity.observed_models||0})),
        !hasActualCalls&&diversity.top_share!=null?h('div',{className:'ka-r43-note'},tr('routing.r43_top',{v0:Math.round(diversity.top_share*100)})):null,
        !hasActualCalls?h('div',{className:'ka-r43-note'},tr(diversity.sufficient_sample?'routing.r43_observed':'routing.r43_not_enough')):null,
        h('div',{className:'ka-sep'}),
        h('div',{className:'ka-card-title'},tr("ui.2e6e3c2d2418")),
        displayedModels.length?h(UsageDistribution,{key:`${packId}/${currentId}`,rows:displayedModels,providers,usageLabel}):h('div',{className:'ka-mode-empty'},tr("ui.7b81b4c10bb0")),
        h('div',{className:'ka-sep'}),
        h('div',{className:'ka-between'},h('div',{className:'ka-card-title'},tr("ui.2cea0cbc55fa")),h('span',{className:'ka-muted ka-window-note'},tr("ui.acbbb8e5a0c1"))),
        recentCalls.length?h('div',{className:'ka-recent-calls'},...recentCalls.map((row,i)=>h('div',{className:'ka-recent-call',key:`${row.timestamp}-${row.model}-${i}`},
          h('span',{className:'ka-muted'},when(row.timestamp)),
          h('span',{className:'ka-recent-model',title:`${row.provider_id} / ${row.model}`},usageLabel(row)),
          h('span',{className:statusColor(row.outcome)},row.outcome==='success'?tr("ui.51991a5d111a"):row.outcome==='cancelled'?tr("ui.4d0b4688c787"):row.outcome==='interrupted'?tr("ui.44e681a374ac"):tr("ui.3e3c8068bb0e")),
          h('span',{className:'ka-muted ka-recent-duration'},ms(row.total_ms))
        ))):h('div',{className:'ka-mode-empty compact'},tr("ui.bf21382ecd45"))
      )
    )
  )

  return h('div',{className:'ka-page ka-mode-page'},
    h('div',{className:'ka-between ka-mode-toolbar'},
      h('div',{className:'ka-row'},
        h('span',{className:'ka-muted',style:{fontSize:'10px'}},tr('ui.ed0eea8f20ba')),
        orderedPacks.length>=2&&orderedPacks.length<=3?h('div',{className:'ka-mode-segment',role:'group','aria-label':tr('ui.ed0eea8f20ba')},
          ...orderedPacks.map(p=>h('button',{type:'button',key:p.id,'aria-pressed':p.id===packId,disabled:modeSaving||p.enabled===false,onClick:()=>changePack(p.id)},p.short_name||p.display_name||p.id))):
          h('div',{className:'ka-mode-select'},h(KSelect,{value:packId,onChange:changePack,ariaLabel:tr('ui.ed0eea8f20ba'),
          options:orderedPacks.map(p=>({value:p.id,label:p.short_name||p.display_name||p.id,disabled:p.enabled===false}))}))
      ),
      h('div',{className:'ka-mode-feedback'},noticeText?h(HeaderNotice,{message:noticeText,error:noticeError}):null),
      h('span',{className:'ka-chip ok'},tr('mode.new_chat_default',{v0:catalogPolicyName(catalog,packId,defaultType)}))
    ),
    h('div',{className:'ka-type-grid ka-type-grid-all',style:{'--ka-type-count':String(Math.max(1,Math.min(4,visibleTypes.length)))}},...visibleTypes.map(({pack,policy:pol})=>{
      const live=(pack.id===packId?liveMap.get(pol.id):null)||pol
      const wm=String(live.worker_mode||'none')
      const card=wm==='always'&&live.lightweight_single_pass?tr('mode.substantive_only'):wm==='always'?tr("ui.fb68dd52a529"):wm==='adaptive'?tr("ui.4811f962a0f6"):tr("ui.6b0e2c811656")
      const chosen=pack.id===packId&&pol.id===selected
      return h('button',{key:`${pack.id}:${pol.id}`,type:'button',className:`ka-type-card ${chosen?'on':''}`,onClick:()=>changeType(pol.id),
          'aria-pressed':chosen,title:`${pack.short_name||pack.display_name||pack.id} · ${canonicalFormName(pol.id,live.display_name)}`},
        h('div',{className:'ka-type-name'},canonicalFormName(pol.id),pol.id===defaultType&&pack.id===packId?h('span',{className:'ka-chip ok',style:{marginLeft:6}},tr('mode.default_badge')):null),
        h('div',{className:'ka-type-desc'},localizedType(pack.id,pol.id,'short',live.short_description||live.description||'')),
        h('div',{className:'ka-type-meta'},h('span',{className:'ka-chip',title:modeModelStrategyNote(pack.id,pol.id)||undefined},modeModelStrategy(pack.id,pol.id,live.tier_pool)),h('span',{className:'ka-chip'},card))
      )
    })),
    content
  )
}
return {ModesPage}
}

import {createElement as h, useEffect, useRef, useState} from 'react'
import {enabledModelCount} from './model_display.mjs'
import {tr,tOptional,ms,nfmt,pct,dateLabel,dot,modePackName,Panel,Metrics} from './ui_common.mjs'

function LatencyTrend({hourly=[]}){
  // Measure the actual plot area instead of letterboxing a fixed-size SVG in a
  // taller overview panel. No external chart dependency or synthetic samples.
  const containerRef=useRef(null)
  const [bounds,setBounds]=useState({width:600,height:310})
  useEffect(()=>{
    const container=containerRef.current
    if(!container)return
    const measure=()=>{
      const width=Math.max(260,Math.round(container.clientWidth))
      const height=Math.max(160,Math.round(container.clientHeight))
      setBounds(prev=>prev.width===width&&prev.height===height?prev:{width,height})
    }
    measure()
    if(typeof ResizeObserver==='undefined')return
    const observer=new ResizeObserver(measure)
    observer.observe(container)
    return ()=>observer.disconnect()
  },[])
  const {width,height}=bounds
  const padL=48,padR=16,padT=20,padB=26
  const plotW=width-padL-padR,plotH=height-padT-padB
  const samples=hourly.map((bucket,i)=>({index:i,ms:Number(bucket.avg_ms),hour:Number(bucket.hour),n:Number(bucket.requests||0)}))
  const valid=samples.filter(x=>Number.isFinite(x.ms)&&x.ms>0)
  if(!valid.length)return h('div',{className:'ka-latency-chart-wrap',ref:containerRef},h('div',{className:'ka-empty'},tr('chart.no_samples')))
  const maxMs=Math.max(...valid.map(x=>x.ms))*1.12
  const x=i=>padL+(samples.length<=1?plotW/2:i*plotW/(samples.length-1))
  const y=ms=>padT+plotH-Math.min(1,ms/maxMs)*plotH
  const group=[];let segment=[]
  for(const row of samples){
    if(Number.isFinite(row.ms)&&row.ms>0)segment.push(row)
    else if(segment.length){group.push(segment);segment=[]}
  }
  if(segment.length)group.push(segment)
  return h('div',{className:'ka-latency-chart-wrap',ref:containerRef},h('svg',{viewBox:`0 0 ${width} ${height}`,className:'ka-latency-chart',role:'img','aria-label':tr('chart.aria'),preserveAspectRatio:'xMidYMid meet'},
    ...[0,0.25,0.5,0.75,1].map((v,i)=>h('g',{key:i},
      h('line',{x1:padL,y1:y(maxMs*v),x2:width-padR,y2:y(maxMs*v),stroke:'currentColor',strokeOpacity:0.12}),
      h('text',{x:padL-7,y:y(maxMs*v)+3,fill:'currentColor',fontSize:10,textAnchor:'end'},(maxMs*v/1000).toFixed(1)+'s')
    )),
    ...group.map((run,i)=>h('polyline',{key:i,fill:'none',stroke:'var(--ka-accent)',strokeWidth:2.6,strokeLinecap:'round',strokeLinejoin:'round',points:run.map(row=>`${x(row.index)},${y(row.ms)}`).join(' ')})),
    ...valid.map(row=>h('circle',{key:row.index,cx:x(row.index),cy:y(row.ms),r:3.7,fill:'var(--ka-accent)',stroke:'var(--ka-surface)',strokeWidth:1.5},
      h('title',null,`${dateLabel(row.hour)} · ${ms(row.ms)} (${nfmt(row.n)})`)
    ))
  ))
}

function OverviewPage({status,ops,onNavigate,verificationError,onRetry}){
  if(status?.partial){
    const providers=(status.providers||[]).filter(p=>p.enabled!==false)
    const count=enabledModelCount(providers)
    return h('div',{className:'ka-page ka-overview-page'},
      h(Metrics,{items:[
        {k:tr('ui.703c9eb0f092'),v:String(providers.length)},
        {k:tr('ui.98fd0cbd9c31'),v:String(count)},
        {k:tr('ui.23ba1958581f'),v:modePackName(status.mode||{})},
        {k:'KiroCrew',v:'…'}
      ]}),
      h(Panel,{title:tr(verificationError?'perf.host_failed':'perf.verifying_host'),description:tr(verificationError?'perf.host_failed_note':'perf.verifying_note')},
        verificationError?h('div',null,h('div',{className:'ka-err',role:'alert'},verificationError),h('button',{className:'ka-btn small',onClick:onRetry},tr('perf.retry_host'))):h('div',{className:'ka-muted',role:'status','aria-busy':true},tr('perf.background_validation'))))
  }
  const o=status.overview||{}
  const d=Array.isArray(status.diagnostics?.hourly)?status.diagnostics:(Array.isArray(ops?.summary?.hourly)?ops.summary:(o.diagnostics||status.diagnostics||{}))
  const providers=(status.providers||[]).filter(p=>p.enabled!==false)
  const pc=o.provider_count??providers.length
  const mc=enabledModelCount(providers)
  const integ=o.integration||status.integration||{}
  const mode=status.mode||{}
  const harness=status.harness||integ.harness||{}
  const configured=pc>0
  const backendReady=o.health?.state==='ready'
  // Source-guarded ACP uses Crew's configured backend, not the legacy
  // executable-override flag. Keep the fallback for older status payloads.
  const hostIntegrationMode=integ.deployment_mode==='source-guarded-acp-gateway'
  const sourceSelectionKnown=hostIntegrationMode&&harness.readable===true&&typeof harness.configured_backend==='string'
  const harnessSelected=sourceSelectionKnown?harness.configured_backend==='kiro-byo':!!harness.kiro_byo_selected
  // Installation and activation are separate facts. Restart pending counts
  // as installed, but not as activated. A repairable/unsupported install
  // cannot count as complete or allow a stale selected flag to bypass it.
  const hostInstalled=hostIntegrationMode&&!!integ.installed
  const hostInstallComplete=hostInstalled&&integ.supported!==false&&!integ.repairable
  const hostReady=hostInstallComplete&&!integ.restart_required&&
    (!!integ.active||!!integ.restart_observed)
  const integrated=hostIntegrationMode
    ?hostReady
    :!!integ.native_engine?.verified_by_session&&!integ.legacy_patches_present
  const integrationComplete=hostIntegrationMode?hostInstallComplete:integrated
  const harnessComplete=integrated&&harnessSelected
  const setupProgress=[configured,integrationComplete,harnessComplete].filter(Boolean).length
  // Health is authoritative when a selector is missing/stale, but an explicit
  // current source selection or a pending/repairable install must not hide setup.
  const showOperationalDashboard=hostIntegrationMode
    ?hostReady&&(sourceSelectionKnown?(configured&&harnessComplete):backendReady||(configured&&harnessComplete))
    :backendReady||(configured&&harnessComplete)
  const integrationStepDescription=integrationComplete
    ?integ.restart_required?tr('setup.integration_restart'):hostReady||integrated?tr('integration.legacy_ready'):tr('integration.legacy_verification_pending')
    :tr("ui.564aad5ca53d")
  const harnessStepDescription=hostIntegrationMode&&integrationComplete&&!hostReady
    ?integ.restart_required?tr('setup.harness_restart'):tr('setup.harness_wait_host')
    :harnessSelected?tr("ui.fe0e37449253"):sourceSelectionKnown?tr('setup.harness_select'):tr("ui.727d65957cca")
  const failed=d.failed||0
  const banner=(o.alerts||[])[0]

  // Overview is for aggregate health/trends. Completed request details and
  // recoverable run checkpoints have their own pages and must not be treated
  // as a live activity feed merely because a saved Run says "running".
  const hourly=Array.isArray(d.hourly)?d.hourly:[]
  const hoursWithLatency=hourly.filter(bucket=>Number(bucket.requests||0)>0&&Number(bucket.avg_ms)>0).length
  const last24=d.last24||{}
  const total24=Number(last24.requests||0)
  const success24=Number(last24.success||0)
  const failure24=Number(last24.failed||0)
  const performancePanel=h(Panel,{
    title:tr("ui.f82648443829"),
    description:tr("ui.5efa61683f7f"),
    action:h('button',{className:'ka-btn ghost small',onClick:()=>onNavigate('records')},tr("ui.485bf02b047a"))
  },h('div',{className:'ka-overview-trends'},
    h('div',{className:'ka-overview-trend-metrics'},
      h('div',{className:'ka-perf-item'},h('div',{className:'label'},tr("ui.3b97aae18731")),h('div',{className:'value'},nfmt(total24))),
      h('div',{className:'ka-perf-item'},h('div',{className:'label'},tr("ui.df9dc72f2d6e")),h('div',{className:total24?'value ka-ok':'value'},total24?pct(success24/total24):'—')),
      h('div',{className:'ka-perf-item'},h('div',{className:'label'},tr("ui.3e3c8068bb0e")),h('div',{className:'value ka-err'},nfmt(failure24))),
      h('div',{className:'ka-perf-item'},h('div',{className:'label'},tr("ui.b83484682e7b")),h('div',{className:'value'},ms(last24.avg_total_ms)))
    ),
    h('div',{className:'ka-overview-chart-head'},tr('chart.hourly_average'),h('span',{className:'ka-muted'},tr('chart.actual_samples'))),
    h(LatencyTrend,{hourly}),
    hoursWithLatency===1?h('div',{className:'ka-overview-single-note'},tr('chart.single_hour_sample')):null,
    h('div',{className:'ka-overview-chart-axis'},h('span',null,tr("ui.eb3f3f03b43b")),h('span',null,tr("ui.a511e8442ff2"))),
    !total24?h('div',{className:'ka-muted',style:{fontSize:'10px'}},tr("ui.6dea020d8cec")):null
  ))

  const providerPanel=h(Panel,{title:tr("ui.ed8f7c5676e5"),className:'ka-overview-providers',action:h('button',{className:'ka-btn ghost small',onClick:()=>onNavigate('providers')},tr('ui.703c9eb0f092'))},
    h('div',{className:'ka-provider-health-list'},
      ...providers.map(p=>h('div',{className:'ka-provider-health-row',key:p.id},
        h('div',{className:'ka-provider-health-name'},dot(p.credential?.configured||!p.credential?.required?'':'warn'),h('span',null,p.name)),
        h('div',{className:'ka-provider-health-meta'},
          h('div',null,tr("ui.46f98924944e",{v0:enabledModelCount([p])})),
          h('div',null,p.transport_label||'Provider')
        )
      ))
    )
  )

  const readyOverview=h('div',{className:'ka-overview-main ka-overview-trend-layout'},
    performancePanel,
    h('div',{className:'ka-overview-side'},providerPanel,
      h(Panel,{className:'ka-overview-measures'},
        h('div',{className:'ka-overview-mini'},
          ...[[tr('ui.f4b9b82a1821'),ms(last24.median_upstream_ms)],[tr('ui.cd53a7b1b38f'),ms(last24.median_tool_ms)],[tr('ui.fa5077f212e3'),(d.usage_summary?d.usage_summary.cache_read_token_share:d.cache_hit_rate)==null?'—':pct(d.usage_summary?d.usage_summary.cache_read_token_share:d.cache_hit_rate)]].map(([label,value],i)=>
            h('div',{className:'ka-overview-mini-stat',key:i},h('span',null,label),h('b',null,value),
              i===2&&d.cache_hit_rate!=null&&Number.isFinite(Number(d.cache_hit_rate))&&Number(d.cache_hit_rate)>=0&&Number(d.cache_hit_rate)<=1?h('div',{className:'ka-bar','aria-hidden':true},h('i',{style:{width:`${Number(d.cache_hit_rate)*100}%`}})):null)))))
  )

  const setupOverview=h('div',{className:'ka-overview-main ka-overview-setup'},
    h(Panel,{title:tr("ui.60ff13354933"),description:tr("ui.46b8eeb03fc9"),className:'ka-setup-panel'},
      h('div',{className:'ka-setup-steps'},
        h('div',{className:'ka-setup-progress'},h('progress',{max:3,value:setupProgress,'aria-label':tr('ui.60ff13354933')}),h('span',null,`${setupProgress} / 3`)),
        h('div',{className:'ka-card soft ka-setup-step','data-ka-complete':configured?'yes':'no'},
          h('div',{className:'ka-setup-step-copy'},
            h('div',{className:'ka-card-title'},tr("ui.5b2a5cfa0dda")),
            h('div',{className:'ka-muted ka-setup-step-desc'},tr("ui.061a2091ba95"))
          ),
          h('button',{className:'ka-btn primary',onClick:()=>onNavigate('providers')},configured?tr("ui.5be9cb29c036"):tr("ui.3f55a222eae4"))
        ),
        h('div',{className:'ka-card soft ka-setup-step','data-ka-complete':integrationComplete?'yes':'no'},
          h('div',{className:'ka-setup-step-copy'},
            h('div',{className:'ka-card-title'},tr("ui.127d6d58af42")),
            h('div',{className:'ka-muted ka-setup-step-desc'},integrationStepDescription)
          ),
          h('button',{className:'ka-btn',onClick:()=>onNavigate('integration')},integrated?tr("ui.857329ea0167"):tr("ui.c6597da6a476"))
        ),
        h('div',{className:'ka-card soft ka-setup-step','data-ka-complete':harnessComplete?'yes':'no'},
          h('div',{className:'ka-setup-step-copy'},
            h('div',{className:'ka-card-title'},tr("ui.d6672a63fbea")),
            h('div',{className:'ka-muted ka-setup-step-desc'},harnessStepDescription)
          ),
          h('button',{className:'ka-btn',onClick:()=>onNavigate('integration')},harnessComplete?tr("ui.25d284315063"):integrationComplete&&integ.restart_required?tr("ui.857329ea0167"):tr("ui.e17629d98c86"))
        )
      )
    ),
    h(Panel,{title:tr("ui.d27e7c503367")},
      h('dl',{className:'ka-kv'},
        h('dt',null,tr("ui.112c8e39cb01")),h('dd',{className:'ka-ok'},tr("ui.516eef3948e0")),
        h('dt',null,tr("ui.1ad60374f24a")),h('dd',null,tr("ui.60930bc026c0",{v0:(o.native_tool_count??status.native_tools?.length??0)})),
        h('dt',null,tr("ui.87b911936bdc")),h('dd',null,tr("ui.61ac71edf17f",{v0:(o.session_capability_count??status.runtime_capabilities?.session_capabilities?.length??0)})),
        h('dt',null,tr("ui.acdf4e545ad5")),h('dd',{className:failed?'ka-err':'ka-ok'},tr("ui.60930bc026c0",{v0:(failed)}))
      )
    )
  )

  return h('div',{className:'ka-page ka-overview-page'},
    banner&&banner.id!=='ready'?h('div',{className:`ka-banner ${banner.tone==='error'?'err':'warn'}`},
      h('div',{className:'ka-banner-icon'},banner.tone==='error'?'×':'!'),
      h('div',{style:{flex:1}},h('strong',null,tOptional(`alert.${banner.id}.title`,banner.title)),h('small',null,banner.id==='integration-session-evidence'&&integ.host_acp_diagnostic?tOptional(`integration.host_acp_diagnostic.${integ.host_acp_diagnostic}`,banner.detail):tOptional(`alert.${banner.id}.detail`,banner.detail,{v0:failed}))),
      h('button',{className:'ka-btn small',onClick:()=>onNavigate(banner.action||'overview')},banner.action==='providers'?tr("ui.cb8504781dcf"):banner.action==='integration'?tr("ui.c6597da6a476"):banner.action==='records'?tr("ui.e1be09cd83b3"):tr("ui.f7acefd2d4cd"))
    ):null,
    h(Metrics,{items:[
      {k:tr("ui.703c9eb0f092"),v:String(pc),sub:pc?tr("ui.dc7cd22f34a0"):tr("ui.5838d0141870")},
      {k:tr("ui.98fd0cbd9c31"),v:String(mc),sub:tr("provider.manage.active_models")},
      {k:tr("ui.23ba1958581f"),v:String(mode?.pack||'').toLowerCase()==='core'?'—':modePackName(mode),sub:'Mode'},
      {k:'KiroCrew',v:hostInstalled?(hostReady?tr('ui.df74584c3c8b'):
        (integ.restart_required?tr('integration.legacy_restart'):tr('integration.legacy_verification_pending'))):
        integrated?(harnessSelected?tr("ui.df74584c3c8b"):tr("ui.db8cba8ce2ab")):tr("ui.6789578c2eba"),sub:o.crew_version||status.integration?.crew_version||'—',tone:(backendReady||integrated)?'ka-ok':'ka-warn'}
    ]}),
    showOperationalDashboard?readyOverview:setupOverview
  )
}


export {OverviewPage}

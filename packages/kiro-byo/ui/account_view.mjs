import {formatRecordTimestamp} from './records_sync.mjs'
// Shared account presentation rules. All financial values come from the API.
export function numeric(value){
  if(value==null||(typeof value!=='number'&&typeof value!=='string')||(typeof value==='string'&&!value.trim()))return null
  const n=Number(value);return Number.isFinite(n)?n:null
}
export function balanceComposition(b){
  const total=numeric(b.total)
  const components=(b.components||[]).filter(c=>!['frozen','credit_limit','debt'].includes(c.label_id))
  if(total==null||total<=0||!components.length)return []
  const vals=components.map(c=>numeric(c.value))
  if(vals.some(n=>n==null||n<0)||Math.abs(vals.reduce((a,b)=>a+b,0)-total)>Math.max(0.005,total*1e-8))return []
  return vals.map((v,i)=>({value:v/total*100,index:i,label:components[i].label_id}))
}
export function windowsFor(r){
  return [...(r.quotas||[]).map(w=>({...w})),...(r.quota_models||[]).flatMap(q=>[['five_hour',q.interval],['weekly',q.weekly]].filter(([,w])=>w).map(([id,w])=>({...w,label_id:id,model_name:q.model_name})))]
}
// Group only when returned scope metadata (or canonical team labels) distinguishes pools.
export function quotaGroups(r, windows=windowsFor(r)){
  const groups=new Map()
  for(const w of windows){
    const scope=w.scope||(['plan_total','team_shared','team_allocated','shared_pool'].includes(w.label_id)&&r.billing_type==='team_plan'?'team':'')
    const id=scope||'general'
    if(!groups.has(id))groups.set(id,[])
    groups.get(id).push(w)
  }
  return [...groups].map(([scope,windows])=>({scope,windows}))
}
export function visibleAccounts(accounts){return accounts.filter(r=>r.state!=='unsupported'&&r.query_capability!=='unsupported')}
export function resolveAccount(accounts,id){return accounts.find(r=>r.provider_id===id)||accounts[0]||null}
export function formatReset(value, locale){
  if(value==null||value==='')return ''
  let date
  if(typeof value==='number' || /^\d{10,13}$/.test(String(value))){const n=Number(value);date=new Date(n<1e12?n*1000:n)}
  else {const v=String(value);date=new Date(/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(v)?v.replace(' ','T')+'Z':v)}
  return Number.isFinite(date.getTime())?date.toLocaleString(locale):String(value)
}
export function accountView({h,tr,tOptional,nfmt,when,locale,account,accounts,onSelect,onRefresh,busy=false,error="",emptyMessage}){
  const type=r=>r.billing_type==='api_billing'?tr('account.type.api_billing'):tOptional(`account.type.${r.billing_type||'unknown'}`,tr('account.type.unknown'))
  const state=r=>r.state==='ok'?(r.available===false?tr('account.unavailable'):r.available===true?tr('ui.eabbc2c9be7f'):tr('account.query_ok')):r.state==='error'?tr('ui.381ea3ac5eeb'):r.state==='credential_missing'?tr('ui.bb442ddca300'):tr('account.no_query')
  const tone=r=>r.state==='error'?'ka-err':r.state==='ok'&&r.available!==false?'ka-ok':'ka-muted'
  const label=c=>tOptional(`account.balance.${c.label_id}`,c.label||c.label_id||'—')
  const colors=['var(--ka-accent)','var(--ka-account-secondary)','#a8a2c7','#91a9a0']
  const ring=(segments,value,sub)=>{
    let offset=0
    return h('div',{className:'ka-account-ring'},h('svg',{viewBox:'0 0 140 140','aria-hidden':'true'},
      h('circle',{cx:70,cy:70,r:59,fill:'none',stroke:'var(--ka-border-soft)',strokeWidth:9}),
      ...segments.filter(s=>s.value>0).map((s,i)=>{const start=offset;offset+=s.value;return h('circle',{key:i,cx:70,cy:70,r:59,fill:'none',stroke:colors[s.index%colors.length],strokeWidth:9,pathLength:100,strokeDasharray:`${s.value} ${100-s.value}`,strokeDashoffset:-start,transform:'rotate(-90 70 70)',strokeLinecap:segments.length===1&&s.value<100?'round':'butt'})})),
      h('div',{className:'ka-account-ring-center'},h('strong',null,value),h('span',null,sub)))
  }
  // Money balances and quota windows use the same chart + facts row.
  const fact=(key,chart,rows)=>h('div',{className:'ka-account-fact',key},chart,h('div',{className:'ka-account-fact-rows'},...rows.filter(Boolean)))
  const line=(key,name,value,dot=null)=>h('div',{className:'ka-account-component',key},h('span',null,dot?h('i',{style:{background:dot}}):null,name),h('b',null,value))
  const amount=(value,sub)=>h('div',{className:'ka-account-amount'},h('strong',null,value),h('span',null,sub))
  const balanceCard=(b,i)=>{
    const segments=balanceComposition(b)
    const value=`${b.currency||''} ${b.total??'—'}`.trim()
    const title=label({label_id:b.total_label_id,label:b.total_label})
    return fact(`balance-${i}`,segments.length?ring(segments,value,title):amount(value,title),[
      b.scope?h('small',{key:'scope',className:'ka-muted'},tOptional(`account.scope.${b.scope}`,b.scope)):null,
      ...(b.components||[]).filter(c=>c.value!=null&&c.value!=='').map((c,j)=>line(j,label(c),String(c.value),segments.some(s=>s.label===c.label_id)?colors[segments.find(s=>s.label===c.label_id).index%colors.length]:null))])
  }
  const quotaCard=(w,i)=>{
    const p=numeric(w.remaining_percent), title=tOptional(`account.quota.${w.label_id}`,w.label||w.label_id||'—')
    const ratio=p==null||p<0||p>100?null:p;const used=numeric(w.used_count),total=numeric(w.total_count),remaining=numeric(w.remaining_count)
    const chart=ratio==null?amount(remaining!=null?nfmt(remaining):used!=null?nfmt(used):'—',`${remaining!=null?tr('account.remaining'):used!=null?tr('account.used_count'):tr('account.remaining')}${w.unit?' · '+w.unit:''}`):ring([{index:0,value:ratio}],`${Math.round(ratio)}%`,tr('account.remaining'))
    return fact(`quota-${i}`,chart,[
      h('div',{className:'ka-account-fact-title',key:'title'},h('b',null,title),w.model_name?h('small',null,w.model_name):null,w.scope?h('small',null,tOptional(`account.scope.${w.scope}`,w.scope)):null),
      ratio!=null?line('used-percent',tr('account.used_ratio'),`${Math.round(100-ratio)}%`):null,
      total!=null&&(used!=null||remaining!=null)?line('count',used!=null?tOptional('account.used_count','Used'):tr('account.remaining'),`${nfmt(used??remaining)} / ${nfmt(total)} ${w.unit||''}`.trim()):null,
      w.reset_at||w.remaining_time?line('reset',tr('account.reset'),w.reset_at?formatReset(w.reset_at,locale):String(w.remaining_time)):null])
  }
  const reportCard=(report,i)=>h('section',{className:'ka-account-local',key:i},
    h('h4',null,tOptional(`account.metric.${report.metric}`,report.metric)),
    h('p',{className:'ka-muted'},tOptional(`account.scope.${report.scope}`,report.scope),report.period_start&&report.period_end?` · ${report.period_start} – ${report.period_end} (${tr('account.end_exclusive')})`:''),
    (report.amounts||[]).length?h('div',{className:'ka-account-report-money'},...(report.amounts||[]).map(a=>h('div',{key:a.currency},h('span',null,a.currency),h('b',null,a.amount)))):null,
    Object.entries(report.counts||{}).some(([,v])=>numeric(v)!=null)?h('div',{className:'ka-account-usage-grid'},...Object.entries(report.counts||{}).filter(([,v])=>numeric(v)!=null).map(([k,v])=>h('div',{key:k},h('span',null,tOptional(`account.usage.${k}`,k)),h('b',null,nfmt(v))))):null,
    !(report.amounts||[]).length&&!Object.values(report.counts||{}).some(v=>numeric(v)!=null)?h('p',{className:'ka-muted'},tr('account.no_report_rows')):null)
  const r=account
  const windows=r?windowsFor(r):[]
  const groups=r?quotaGroups(r,windows):[]
  const quotaGrid=(items)=>items.length===1?quotaCard(items[0],0):h('div',{className:'ka-account-quota-grid','data-count':items.length},...items.map(quotaCard))
  const renderQuotas=()=>groups.length<=1?(windows.length?quotaGrid(windows):null):h('div',{className:'ka-account-quota-groups'},...groups.map(g=>h('section',{className:'ka-account-quota-group',key:g.scope},h('h4',null,g.scope==='general'?tr('account.quota_group.general'):tOptional(`account.scope.${g.scope}`,g.scope)),quotaGrid(g.windows))))
  const localUsage=()=>{
    const u=r.local_usage||{}
    const n=numeric(u.completed_rounds)
    const disabled=u.recording_enabled===false
    const count=n==null?(disabled?'—':'0'):n===0&&disabled?'—':nfmt(n)
    return h('section',{className:'ka-account-local ka-account-local-usage'},h('h4',null,tr('account.local_recent')),
      h('div',{className:'ka-account-usage-grid'},...['completed_rounds','input_tokens','output_tokens','cached_tokens','cache_write_tokens','reasoning_tokens'].map(k=>h('div',{key:k},h('span',null,tOptional(`account.usage.${k}`,k)),h('b',null,k==='completed_rounds'?count:numeric(u[k])!=null?nfmt(u[k]):'—'),k!=='completed_rounds'&&numeric(u.reported_rounds?.[k])!=null&&u.reported_rounds[k]<n?h('small',{className:'ka-muted'},tr('account.local_coverage',{v0:u.reported_rounds[k],v1:n})):null))),
      h('p',{className:'ka-muted'},tr(disabled?'account.local_disabled':!n?'account.local_empty':'account.local_retained')),
      u.unassigned_turns>0?h('p',{className:'ka-muted'},tr('account.local_unassigned',{v0:u.unassigned_turns})):null,
      u.from!=null&&u.to!=null?h('p',{className:'ka-muted ka-account-local-range'},`${formatRecordTimestamp(u.from,locale)} – ${formatRecordTimestamp(u.to,locale)}`):null)
  }
  return h('div',{className:'ka-account-workspace'},
    h('aside',{className:'ka-account-sidebar'},h('div',{className:'ka-account-sidebar-head'},h('h3',null,tr('account.providers')),onRefresh?h('button',{type:'button',className:'ka-btn ka-account-refresh',disabled:busy,onClick:onRefresh},busy?tr('ui.ea0ab1492cb2'):tr('ui.38108eaa1d32')):null),h('div',{className:'ka-account-nav'},...accounts.map(a=>h('button',{type:'button',className:`ka-account-choice ${r?.provider_id===a.provider_id?'on':''}`,key:a.provider_id,onClick:()=>onSelect(a.provider_id),'aria-pressed':r?.provider_id===a.provider_id},h('strong',null,a.provider_name||a.provider_id),h('span',null,type(a)),h('small',{className:tone(a)},state(a)))))),
    r?h('article',{className:'ka-account-detail'},h('div',{className:'ka-between ka-account-heading'},h('div',null,h('h3',null,r.account_label||r.provider_name||r.provider_id),h('div',{className:'ka-muted'},type(r),r.plan_name?` · ${r.plan_name}`:''),r.connection_entitlement&&r.connection_entitlement!=='unknown'?h('div',{className:'ka-muted'},tOptional('account.connection_route','Connection route'),': ',tOptional(`account.route.${r.connection_entitlement}`,r.connection_entitlement),' · ',tOptional(`account.evidence.${r.billing_evidence||'unverified'}`,'Billing not verified')):null),h('span',{className:tone(r)},state(r))),
      h('div',{className:'ka-account-detail-scroll'},h('div',{className:'ka-account-detail-content'},
        r.state==='ok'?h('div',{className:'ka-account-facts'},...(r.balances||[]).map(balanceCard),
          renderQuotas(),
          r.key_usage?.usage!=null?h('div',{className:'ka-account-component'},tr('account.key_usage'),h('b',null,`USD ${r.key_usage.usage}`)):null):h('p',{className:'ka-muted'},r.state==='error'?tr('ui.381ea3ac5eeb'):r.state==='credential_missing'?tr('ui.bb442ddca300'):tr('account.no_query')),
        ...(r.official_reports||[]).map(reportCard),
        ...(r.team_seat_groups||[]).map(g=>h('div',{className:'ka-account-component',key:g.tier},h('span',null,tr('account.team_seats'),` · ${g.tier}`),h('b',null,`${g.assigned} / ${g.total}`))),
        r.team_key_counts?.used!=null?h('div',{className:'ka-account-component'},tr('account.team_keys'),h('b',null,`${r.team_key_counts.used}${r.team_key_counts.limit!=null?' / '+r.team_key_counts.limit:''}`)):null,
        r.subscription_cycle_end?h('div',{className:'ka-account-component'},tr('account.cycle_end'),h('b',null,formatReset(r.subscription_cycle_end,locale))):null,
        r.subscription_status?h('div',{className:'ka-account-component'},tr('account.subscription_status'),h('b',null,r.subscription_status)):null,
        r.report_errors?.length?h('p',{className:'ka-muted'},tr('account.report_partial')):null,
        r.state==='error'&&r.note?h('details',{className:'ka-account-unsupported'},h('summary',null,tr('ux.detail.technical')),h('p',null,r.note)):null,
        localUsage())),
      h('div',{className:'ka-account-foot'},h('span',null,r.state==='ok'?r.source==='community'?tr('account.compatible'):tr('ui.a54267d721a0'):state(r)),h('span',null,r.updated_at?tr('ui.ab6a98cbbde5',{v0:when(r.updated_at)}):'—'))):h('article',{className:'ka-account-detail ka-account-empty'},h('div',{className:error?'ka-record-empty ka-err':'ka-record-empty',role:error?'alert':undefined},error||emptyMessage||tr('ui.fd5c3559d1fc'))))
}

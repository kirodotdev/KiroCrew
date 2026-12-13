import {enabledModelCount} from './model_display.mjs'
import {Component, createElement as h, useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react'
import * as CrewSdk from '@kirocrew/app-sdk'
import {createModeSwitchQueue,optimisticMode} from './mode_switch.mjs'
import {sessionStatus,rememberStatus,createWarmReads,createActivity,PREFERENCE_PATHS,preferenceValue,patchPreference} from './perf_state.mjs'
import {mergeConfirmedThinking} from './thinking_queue.mjs'
import {createLocaleCoordinator,canShowLocalizedPage} from './locale_gate.mjs'
import {emptyTurnSummary,projectTurnSummary,waitForRecordsPreview} from './records_sync.mjs'
import {workspaceCopy} from './ux_locale_fallback.mjs'
import {CSS} from './styles.mjs'
import {WORKSPACE_CSS} from './workspace.mjs'
import {ACTIVE_MESSAGES,EN_MESSAGES,ACTIVE_UI_LOCALE,LOCALE_CACHE,tr,errorLabel,resolveUiLocale,setLocaleState,localizedHealth,modePackName,sidebarModeDetails,dot,NavIcon,ActivityBar,Spinner,ColdPageSkeleton,Panel,HeaderNotice,appVisible,notifyCrewModeChanged} from './ui_common.mjs'
import {OverviewPage} from './overview_page.mjs'
import {createProvidersPage} from './providers_page.mjs'
import {createModelsPage} from './models_page.mjs'
import {createModesPage} from './modes_page.mjs'
import {createAccountsPage} from './accounts_page.mjs'
import {createTasksPage} from './tasks_page.mjs'
import {createRecordsPage} from './records_page.mjs'
import {createSettingsPage} from './settings_page.mjs'
const { useTheme } = CrewSdk

const APP='kiro-byo'
const API=`/api/apps/${APP}`
const UI_ICON_URL=new URL('./icon.svg',import.meta.url).href
const warmReads=createWarmReads(['status','presets','ops','dashboard','tasks','routing','accounts','accountLocal','marker','modelMetadata'])
const modelMetadataState={signature:''}
const activity=createActivity()
let mutationsInFlight=0
// No hidden mounted pages, browser storage, raw credentials, or idle workers.
const viewMemory={tab:'overview',settings:'general',scroll:{},provider:'',account:'',overviewRevision:''}
// One page module per tab. The shared runtime (api/warmReads/activity/…) is
// passed into each page factory at bind time, so page modules never import
// this assembly module back (no cycles).
const accountsView=createAccountsPage({api,warmReads,readRevision,viewMemory})
const invalidateAccountPageCache=accountsView.invalidateAccountPageCache
const providersView=createProvidersPage({api,invalidateAccountPageCache,viewMemory})
const modelsView=createModelsPage({api,warmReads,modelMetadataState})
const modesView=createModesPage({api,warmReads})
const tasksView=createTasksPage({api,warmReads})
const recordsView=createRecordsPage({api,invalidateAccountPageCache})
const settingsView=createSettingsPage({api})
const {AccountsPage}=accountsView
const {ProvidersPage}=providersView
const {ModelsPage}=modelsView
const {ModesPage}=modesView
const {TasksPage}=tasksView
const {RecordsPage}=recordsView
const {SettingsPage}=settingsView

function invalidateAfterWrite(path){
  warmReads.invalidate('status',false);warmReads.invalidate('marker')
  if(/^\/(providers|accounts|modules|integration|reset)(?:[/?]|$)/.test(path)){
    invalidateAccountPageCache()
    warmReads.invalidate('tasks')
    warmReads.invalidate('routing')
  }
  if(/^\/(mode|tasks|preferences|integration|plugins|modules)(?:[/?]|$)/.test(path)){
    warmReads.invalidate('tasks');warmReads.invalidate('routing')
  }
  if(/^\/records(?:[/?]|$)/.test(path)){
    warmReads.invalidate('dashboard');warmReads.invalidate('ops');viewMemory.overviewRevision='';invalidateAccountPageCache()
  }
}
function readRevision(){
  if(warmReads.fresh('marker',750))return Promise.resolve(warmReads.value('marker'))
  return warmReads.read('marker',()=>api('/records/revision'))
}

async function loadLocale(locale){
  if(!LOCALE_CACHE.has(locale)){
    const promise=api(`/locales/${encodeURIComponent(locale)}`).then(result=>result.messages)
    LOCALE_CACHE.set(locale,promise)
  }
  try{return await LOCALE_CACHE.get(locale)}catch(error){LOCALE_CACHE.delete(locale);throw error}
}

// One tab order for the cold-start shell and the localized shell. The cold
// shell hides modes until status confirms that a policy is installed.
const TAB_META=[['overview','ui.e506baa7d7a6'],['providers','ui.703c9eb0f092'],['models','ui.98fd0cbd9c31'],['modes','ui.ed0eea8f20ba'],['accounts','ui.c3d92b20c8a3'],['tasks','ui.3172b317f9fc'],['records','ui.9058a1c2c59e'],['settings','ui.7debf9cb0372']]




function injectStyles(){const css=CSS+WORKSPACE_CSS;let el=document.getElementById('kiro-byo-app-style');if(!el){el=document.createElement('style');el.id='kiro-byo-app-style';document.head.appendChild(el)}if(el.textContent!==css)el.textContent=css}
injectStyles()

async function api(path,options={}){
  const method=String(options.method||'GET').toUpperCase()
  const mutation=!['GET','HEAD','OPTIONS'].includes(method)&&path!=='/providers/test'
  if(mutation){mutationsInFlight++;invalidateAfterWrite(path)}
  // Cheap revision probes never trigger a progress animation.
  const end=mutation||path==='/providers/test'||['/status','/status?refresh=1','/accounts','/tasks','/presets'].includes(path)||path.startsWith('/records/dashboard?')?activity.begin():()=>{}
  try{
    let r
    try{r=await fetch(`${API}${path}`,{headers:{'Content-Type':'application/json',...(options.headers||{})},...options})}
    catch(e){
      if(e?.name==='AbortError')throw e
      const error=new Error(`${errorLabel('NETWORK')}${e?.message?` — ${e.message}`:''}`);error.cause=e;throw error
    }
    const text=await r.text();let data={};try{data=text?JSON.parse(text):{}}catch(_){data={error:text||`HTTP ${r.status}`}}
    if(!r.ok){
      const code=data.code?String(data.code):''
      const detail=data.error||''
      if(code){
        // Known codes use their localized label (English before locale load);
        // unknown codes get the generic UNKNOWN label plus the server detail.
        const label=errorLabel(code)
        const error=new Error(detail?`${label} — ${detail}`:`${label} — HTTP ${r.status}`);error.status=r.status;error.code=code;throw error
      }
      const error=new Error(detail||`HTTP ${r.status}`);error.status=r.status;error.code=null;throw error
    }
    return data
  }finally{if(mutation){mutationsInFlight--;invalidateAfterWrite(path)}end()}
}

class KiroByoErrorBoundary extends Component{
  constructor(props){super(props);this.state={error:null}}
  static getDerivedStateFromError(error){return {error}}
  componentDidCatch(error,info){console.error('[Kiro BYO UI] render failure',error,info)}
  render(){
    if(this.state.error){
      return h('div',{className:'ka-root'},
        h('div',{className:'ka-app'},
          h('main',{className:'ka-main'},
            h('div',{className:'ka-shell'},
              h('div',{className:'ka-card'},
                h('h2',null,tr("ui.568c8f1d870a")),
                h('div',{className:'ka-err',style:{whiteSpace:'pre-wrap',margin:'8px 0'}},String(this.state.error?.message||this.state.error)),
                h('div',{className:'ka-muted',style:{fontSize:'9px',marginBottom:'8px'}},tr("ui.1e6bee862f17")),
                h('span',{className:'ka-muted'},tr('settings.error_navigation'))
              )
            )
          )
        )
      )
    }
    return this.props.children
  }
}

// Crew App SDK exposes the resolved mode, including custom theme packs.
// data-theme is a compatibility fallback for older SDKs and custom theme slugs.
// The OS preference matters only when Crew exposes no explicit mode.
function resolveCrewScheme(theme){
  const direct=String(theme?.mode||'').trim().toLowerCase()
  if(direct==='dark'||direct==='light')return direct
  const resolved=String(theme?.resolvedMode||'').trim().toLowerCase()
  if(resolved==='dark'||resolved==='light')return resolved
  const host=String(document.documentElement.getAttribute('data-theme')||'').trim().toLowerCase()
  if(host==='dark'||host.endsWith('-dark'))return 'dark'
  if(host==='light'||host.endsWith('-light'))return 'light'
  // Old KiroCrew builds used a standalone mode hint.
  const legacy=String(document.documentElement.getAttribute('data-mode')||'').trim().toLowerCase()
  if(legacy==='dark'||legacy==='light')return legacy
  return typeof window!=='undefined'&&window.matchMedia?.('(prefers-color-scheme: dark)').matches?'dark':'light'
}

function KiroByoAppBody(){
  const modelLeaveGuard=useRef(null)
  const theme=useTheme();void theme?.themeVersion
  // Crew owns the mode and all palette tokens; never override an explicit host choice with OS preferences.
  const scheme=resolveCrewScheme(theme)
  const [uiLocale,setUiLocale]=useState(ACTIVE_UI_LOCALE)
  // A status preview must never render raw translation IDs while the locale
  // request is still in flight. Retain a warmed module-level dictionary on remount.
  const [readyLocale,setReadyLocale]=useState(()=>
    Object.keys(EN_MESSAGES).length&&Object.keys(ACTIVE_MESSAGES).length?ACTIVE_UI_LOCALE:null)
  const presetsLoaded=useRef(!!warmReads.value('presets'))
  const [,invalidateLocales]=useState(0)
  const localeCoordinatorRef=useRef(null)
  if(!localeCoordinatorRef.current)localeCoordinatorRef.current=createLocaleCoordinator(loadLocale,(locale,en,messages)=>{
    setLocaleState(locale,en,messages)
    setUiLocale(locale);setReadyLocale(locale);invalidateLocales(value=>value+1)
  })
  const applyLocale=preference=>localeCoordinatorRef.current.request(resolveUiLocale(preference))
  const fullStatusCommitted=useRef(!!sessionStatus()&&!sessionStatus()?.partial)
  const latestStatusRequest=useRef(0)
  const lastStatusSuccessAt=useRef(warmReads.stamp('status'))
  const lastStatusAttemptAt=useRef(0)
  const [verificationError,setVerificationError]=useState('')
  const activePreferenceWrites=useRef(0)
  const pendingPreferenceKeys=useRef(new Set())
  const [preferenceBusy,setPreferenceBusy]=useState({})
  const dataReadVersions=useRef({})
  const recordsRevision=useRef(warmReads.value('dashboard')?.unstable?'':warmReads.value('dashboard')?.revision||'')
  const quickRecordsRequest=useRef(null)
  const quickRecordsPending=useRef(null)
  const statusRevision=useRef(sessionStatus()?.state_revision||'')
  const dashboardRequest=useRef(null)
  const dashboardUpdatedAt=useRef(warmReads.stamp('dashboard'))
  const guardedRead=useCallback(async(name,fetcher,commit)=>{
    const id=(dataReadVersions.current[name]||0)+1
    dataReadVersions.current[name]=id
    try{
      const value=await fetcher()
      if(rootLive.current&&dataReadVersions.current[name]===id)commit(value)
      return value
    }catch(e){
      if(dataReadVersions.current[name]===id)setError(e.message)
      throw e
    }
  },[])
  const [modeOverride,setModeOverride]=useState(null)
  const [modeSaving,setModeSaving]=useState(false)
  const [modeError,setModeError]=useState('')
  const [modeNotice,setModeNotice]=useState('')
  const [modeReadError,setModeReadError]=useState('')
  const modeQueueRef=useRef(null)
  if(!modeQueueRef.current)modeQueueRef.current=createModeSwitchQueue({
    write:choice=>api('/mode',{method:'PUT',body:JSON.stringify({mode:choice.pack,type:choice.policy})}),
    preview:choice=>{setModeOverride(choice);setModeSaving(true);setModeError('');setModeNotice('')},
    committed:(mode,result)=>{
      ++latestStatusRequest.current // discard stale /status started before the committed write
      setStatus(prev=>prev?{...prev,mode}:prev)
      setModeOverride(null);setModeSaving(false)
      const sync=String(result.host_sync||'')
      setModeNotice(sync==='pending'?tr('mode.host_sync_pending'):
        sync==='host_unavailable'||sync==='host_sync_unavailable'?tr('mode.host_sync_unavailable'):'')
      notifyCrewModeChanged(mode.pack)
    },
    failed:(error,lastSaved)=>{
      ++latestStatusRequest.current
      if(lastSaved)setStatus(prev=>prev?{...prev,mode:lastSaved}:prev)
      setModeOverride(null);setModeSaving(false);setModeError(error.message||String(error))
    }
  })
  const selectMode=(pack,policy)=>modeQueueRef.current.choose({pack,policy})
  const [modelFocus,setModelFocus]=useState('all')
  const [providerFocus,setProviderFocus]=useState(null)
  const [modelTarget,setModelTarget]=useState(null)
  const [tab,setTab]=useState(()=>viewMemory.tab),[settingsSection,setSettingsSection]=useState(()=>viewMemory.settings),[status,setStatus]=useState(()=>sessionStatus()),[presets,setPresets]=useState(()=>warmReads.value('presets')?.presets||[]),[ops,setOps]=useState(()=>warmReads.value('dashboard')?.diagnostics||warmReads.value('ops')||{turns:[],summary:{},runs:[]}),[trace,setTrace]=useState(()=>warmReads.value('dashboard')?.trace||{events:[],status:{}}),[records,setRecords]=useState(()=>warmReads.value('dashboard')?.records||null),[work,setWork]=useState(()=>warmReads.value('dashboard')?.work||{tasks:[],summary:{}}),[audit,setAudit]=useState(null),[error,setError]=useState('')
  const [recordsError,setRecordsError]=useState('')
  const contentRef=useRef(null)
  useLayoutEffect(()=>{
    viewMemory.tab=tab;viewMemory.settings=settingsSection
  },[tab,settingsSection])
  useLayoutEffect(()=>{
    const content=contentRef.current
    if(!content)return
    content.scrollTop=viewMemory.scroll[tab]||0
    const save=()=>{viewMemory.scroll[tab]=content.scrollTop}
    content.addEventListener('scroll',save,{passive:true})
    return()=>content.removeEventListener('scroll',save)
  },[tab,!!status,readyLocale])
  const rootLive=useRef(true)
  useLayoutEffect(()=>{rootLive.current=true;return()=>{rootLive.current=false;++latestStatusRequest.current}},[])

  const savePreference=async(key,value)=>{
    if(!Object.hasOwn(PREFERENCE_PATHS,key)||pendingPreferenceKeys.current.has(key))return
    const previous=preferenceValue(status,key)
    if(value===previous)return
    pendingPreferenceKeys.current.add(key)
    activePreferenceWrites.current+=1
    ++latestStatusRequest.current // reject in-flight stale full snapshots
    setPreferenceBusy(old=>({...old,[key]:true}))
    // No full-page loading or /status wait on this common settings path.
    if(key!=='ui_language')setStatus(old=>patchPreference(old,key,value))
    else loadLocale(resolveUiLocale(value)).catch(()=>{})
    try{
      const saved=await api(PREFERENCE_PATHS[key],{method:'PUT',body:JSON.stringify({value})})
      const accepted=key==='reasoning_language'
        ? saved.reasoning_language?.reasoning_language||value
        : saved.value||value
      if(key==='ui_language'){
        try{await applyLocale(accepted)}catch(e){setError(e.message)}
      }
      setStatus(old=>patchPreference(old,key,accepted))
    }catch(e){
      // Failed writes restore the previous preference without reverting another
      // field saved concurrently. The server remains authoritative.
      setStatus(old=>patchPreference(old,key,previous))
      setError(e.message)
    }finally{
      activePreferenceWrites.current-=1
      pendingPreferenceKeys.current.delete(key)
      setPreferenceBusy(old=>({...old,[key]:false}))
    }
  }
  const loadStatus=useCallback(async(force=false)=>{
    const requestId=++latestStatusRequest.current
    lastStatusAttemptAt.current=Date.now()
    setVerificationError('')
    const controller=new AbortController()
    const deadline=setTimeout(()=>controller.abort(),45000)
    try{
    const generation=warmReads.epoch('status')
    const s=await warmReads.read('status',()=>api(force===true?'/status?refresh=1':'/status',{signal:controller.signal}),false)
    if(rootLive.current&&generation===warmReads.epoch('status')&&requestId===latestStatusRequest.current&&activePreferenceWrites.current===0){
      // A re-mounted App can paint a prior snapshot, then reconcile in place.
      fullStatusCommitted.current=true
      rememberStatus(s);lastStatusSuccessAt.current=Date.now();warmReads.mark('status',lastStatusSuccessAt.current);statusRevision.current=s.state_revision||'';setStatus(s);setError('')
    }
    // A previous preview locale request may still be resolving. The coordinator
    // rejects stale completions. A mounted page keeps its last complete
    // dictionary until the authoritative preference is ready.
    if(rootLive.current&&generation===warmReads.epoch('status')&&requestId===latestStatusRequest.current&&activePreferenceWrites.current===0){
      try{await applyLocale(s.ui_language?.value||'auto')}
      catch(e){if(requestId===latestStatusRequest.current)setError(e.message)}
    }
    return s
  }catch(e){if(requestId===latestStatusRequest.current){const message=controller.signal.aborted?tr('perf.host_timeout'):e.message;setVerificationError(message);setError(message)}throw e}finally{clearTimeout(deadline)}},[]),loadPresets=useCallback(()=>guardedRead('presets',()=>warmReads.read('presets',()=>api('/presets')),p=>setPresets(p.presets||[])),[guardedRead]),
  loadOps=useCallback(()=>guardedRead('ops',()=>warmReads.read('ops',()=>api('/diagnostics?limit=50')),setOps),[guardedRead]),
  loadQuickRecords=useCallback((waitForCompletion=false)=>{
    if(quickRecordsRequest.current)return waitForCompletion?quickRecordsPending.current:quickRecordsRequest.current
    const startedAt=dashboardUpdatedAt.current
    const pending=guardedRead('quick',()=>api('/records/quick'),result=>{
      // A newer full ledger snapshot or a history purge always wins.
      if(dashboardUpdatedAt.current!==startedAt)return
      if(result?.partial&&result.diagnostics){
        setOps(previous=>({...result.diagnostics,runs:previous.runs||[]}))
        const summary=result.diagnostics.summary
        if(Array.isArray(summary?.hourly))setStatus(previous=>projectTurnSummary(previous,summary))
      }
    })
    const firstPaint=waitForRecordsPreview(pending)
    quickRecordsRequest.current=firstPaint;quickRecordsPending.current=pending
    pending.finally(()=>{if(quickRecordsRequest.current===firstPaint){quickRecordsRequest.current=null;quickRecordsPending.current=null}}).catch(()=>{})
    return waitForCompletion?pending:firstPaint
  },[guardedRead]),
  loadDashboard=useCallback(()=>{
    // One bounded snapshot replaces four independent, overlapping Records reads.
    // Coalesce focus, poll and manual refresh to avoid competing filesystem scans.
    if(dashboardRequest.current)return dashboardRequest.current
    const epoch=warmReads.epoch('dashboard')
    const version=(dataReadVersions.current.dashboard||0)+1
    const pending=guardedRead('dashboard',()=>warmReads.read('dashboard',()=>api('/records/dashboard?limit=100')),snapshot=>{
      if(epoch!==warmReads.epoch('dashboard'))return
      setOps(snapshot.diagnostics||{turns:[],summary:{},runs:[]})
      // The sidebar and Overview read status.diagnostics, not the Records
      // state. Reconcile them from the same post-commit Turn snapshot.
      if(Array.isArray(snapshot.diagnostics?.summary?.hourly)){
        setStatus(previous=>projectTurnSummary(previous,{...snapshot.diagnostics.summary,usage_summary:snapshot.diagnostics.usage_summary}))
      }
      setTrace(snapshot.trace||{events:[],status:{}})
      setRecords(snapshot.records||null)
      setWork(snapshot.work||{tasks:[],summary:{}})
      recordsRevision.current=snapshot.unstable?'':String(snapshot.revision||'')
      dashboardUpdatedAt.current=Date.now()
    })
    dashboardRequest.current=pending
    pending.then(
      ()=>{if(rootLive.current&&dataReadVersions.current.dashboard===version)setRecordsError('')},
      e=>{if(rootLive.current&&dataReadVersions.current.dashboard===version)setRecordsError(e?.message||String(e))})
    pending.finally(()=>{if(dashboardRequest.current===pending)dashboardRequest.current=null}).catch(()=>{})
    return pending
  },[guardedRead]),
  reloadRecordsAfterClear=useCallback(async({afterClear=false,clearResult=null}={})=>{
    if(afterClear){
      // Fence every in-flight read that started before DELETE completed. A
      // pre-clear /status or dashboard must never resurrect erased counters.
      ++latestStatusRequest.current
      dataReadVersions.current.ops=(dataReadVersions.current.ops||0)+1
      dataReadVersions.current.dashboard=(dataReadVersions.current.dashboard||0)+1
      dataReadVersions.current.quick=(dataReadVersions.current.quick||0)+1
      quickRecordsRequest.current=null;quickRecordsPending.current=null
      dashboardRequest.current=null
      recordsRevision.current=''
      dashboardUpdatedAt.current=0
      if(clearResult?.scope==='all'&&clearResult.verified_empty===true){
        // The server verified the zero-history postcondition. Update all three
        // visible projections in the same UI tick, before disk refresh finishes.
        const empty=emptyTurnSummary()
        setStatus(previous=>projectTurnSummary(previous,empty))
        setOps({turns:[],summary:empty,runs:[]})
        setTrace({events:[],status:{}})
        setRecords(null)
        setWork({tasks:[],summary:{}})
      }
    }
    return loadDashboard()
  },[loadDashboard]),
  loadAudit=useCallback(()=>guardedRead('audit',()=>api('/integration'),setAudit),[guardedRead])
  useEffect(()=>{if(status)rememberStatus(status)},[status])
  useEffect(()=>{
    // Language and status preview start independently. When the preview arrives,
    // activate its saved preference immediately rather than merely warming a
    // Promise cache: the initial React render must never expose UI key IDs.
    const initialStatus=sessionStatus()
    if(initialStatus)applyLocale(initialStatus.ui_language?.value||'auto').catch(e=>setError(e.message))
    else{
      loadLocale('en').catch(()=>{})
      loadLocale(resolveUiLocale('auto')).catch(()=>{})
    }
    let mounted=true
    // Start both requests immediately. The old bootstrap waited for /preview
    // before even sending /status, adding their latencies on cold installs.
    // A late preview cannot replace an already confirmed full snapshot.
    if(!sessionStatus()){
      api('/status/preview').then(preview=>{
        if(!mounted||fullStatusCommitted.current)return
        setStatus(previous=>(!previous||previous.partial)?preview:previous)
        applyLocale(preview.ui_language?.value||'auto').catch(e=>{if(mounted&&!fullStatusCommitted.current)setError(e.message)})
      }).catch(()=>{/* full status owns error reporting */})
    }
    if(!fullStatusCommitted.current||!warmReads.fresh('status',90000))loadStatus().catch(()=>{})
    return()=>{mounted=false;localeCoordinatorRef.current?.cancel()}
  },[loadStatus])
  // Built-in provider presets aren't needed for the first screen: fetch only
  // when the user actually opens Providers, and only once per mounted panel.
  useEffect(()=>{
    if(!status||tab!=='providers'||presetsLoaded.current)return
    loadPresets().then(()=>{presetsLoaded.current=true}).catch(()=>{})
  },[!!status,tab,loadPresets])
  // /status already owns the trend summary on current BYO builds. Avoid
  // immediately issuing a second diagnostics HTTP/JSONL read on first paint.
  // Retain the old endpoint as a compatibility fallback for legacy servers.
  useEffect(()=>{
    if(status&&!status.partial&&tab==='overview'&&!Array.isArray(status.diagnostics?.hourly))loadOps().catch(()=>{})
  },[tab,!!status,status?.diagnostics?.hourly,loadOps])
  useEffect(()=>{
    // An expensive installed /status fingerprint every 30 seconds competes with
    // the model editor. Preserve 30s records refresh, but schedule the full
    // read at most every 90s while visible; mutations update UI directly.
    const id=setInterval(()=>{
      if(!appVisible())return
      if(tab!=='records'&&!mutationsInFlight&&Date.now()-Math.max(lastStatusAttemptAt.current,lastStatusSuccessAt.current)>=90000)loadStatus().catch(()=>{})
      if(tab==='overview'&&status&&!status.partial&&!Array.isArray(status?.diagnostics?.hourly))loadOps().catch(()=>{})
    },30000)
    return()=>clearInterval(id)
  },[loadStatus,loadOps,tab,status?.diagnostics?.hourly])
  useEffect(()=>{
    // When Crew returns to this App, reconcile an old read-only snapshot
    // without waiting for another periodic timer. Do not hammer /status on
    // every focus event while a user is editing model settings.
    const refresh=()=>{
      if(tab==='records'||!appVisible()||mutationsInFlight||Date.now()-Math.max(lastStatusAttemptAt.current,lastStatusSuccessAt.current)<45000)return
      loadStatus().catch(()=>{})
    }
    window.addEventListener('focus',refresh)
    document.addEventListener('visibilitychange',refresh)
    return()=>{window.removeEventListener('focus',refresh);document.removeEventListener('visibilitychange',refresh)}
  },[loadStatus,tab])
  useEffect(()=>{
    if(!fullStatusCommitted.current)return
    let active=true,checking=false
    const tick=async()=>{
      if(!active||checking||!appVisible())return
      checking=true
      try{
        const marker=await readRevision()
        if(!active)return
        const state=String(marker.state_revision||'')
        // Ordinary local writes are reflected immediately; cross-process edits
        // are reconciled via the cheap marker, with the 90s fallback intact.
        if(state&&state!=='unavailable'&&statusRevision.current&&state!==statusRevision.current&&
          !mutationsInFlight&&!activePreferenceWrites.current&&!modeSaving){
          if(Date.now()-lastStatusAttemptAt.current>=4000)await loadStatus(true)
        }
        const next=String(marker.revision||'')
        if(tab==='overview'&&next&&next!=='unavailable'&&next!==viewMemory.overviewRevision){
          await loadQuickRecords(true);if(active)viewMemory.overviewRevision=next
        }
      }catch(_){/* Keep last verified counters. */}finally{checking=false}
    }
    const timer=setInterval(tick,5000)
    window.addEventListener('focus',tick)
    document.addEventListener('visibilitychange',tick)
    return()=>{active=false;clearInterval(timer);window.removeEventListener('focus',tick);document.removeEventListener('visibilitychange',tick)}
  },[tab,!!status&&!status?.partial,loadQuickRecords,loadStatus,modeSaving])
  useEffect(()=>{
    if(tab!=='records')return
    // When revisiting Records, paint the already-rendered snapshot immediately
    // and ask the cheap revision endpoint whether an expensive rescan is needed.
    // On the first visit, read only recent Turns before scanning Run/Trace files.
    let active=true
    if(!dashboardUpdatedAt.current){
      loadQuickRecords().catch(()=>{}).finally(()=>{
        if(active)loadDashboard().catch(()=>{})
      })
    }else{
      const markerCheck=async()=>{
        try{
          const marker=await readRevision()
          if(active&&(marker.revision!==recordsRevision.current||Date.now()-dashboardUpdatedAt.current>=60000)){
            loadQuickRecords().catch(()=>{})
            await loadDashboard()
          }
        }catch(_){if(active)loadDashboard().catch(()=>{})}
      }
      markerCheck()
    }
    // Only an open, visible Records page polls. The poll is three filesystem
    // stat calls on the backend, not another full provider/Run/trace scan.
    // A 60s fallback covers filesystem timestamp peculiarities on Windows.
    let checking=false
    const refreshIfChanged=async()=>{
      if(!active||!appVisible()||checking||dashboardRequest.current)return
      checking=true
      try{
        const marker=await readRevision()
        const revision=String(marker.revision||'')
        if(active&&((revision&&revision!=='unavailable'&&revision!==recordsRevision.current)||
           Date.now()-dashboardUpdatedAt.current>=60000)){
          loadQuickRecords().catch(()=>{})
          await loadDashboard()
        }
      }catch(_){/* keep the last valid Records snapshot on transient errors */}
      finally{checking=false}
    }
    const timer=setInterval(refreshIfChanged,1000)
    const onResume=()=>{if(!document.hidden)refreshIfChanged()}
    window.addEventListener('focus',onResume)
    document.addEventListener('visibilitychange',onResume)
    return()=>{active=false;clearInterval(timer);window.removeEventListener('focus',onResume);document.removeEventListener('visibilitychange',onResume)}
  },[tab,loadDashboard,loadQuickRecords])
  useEffect(()=>{
    if(!status)return
    if(tab==='modes'&&!status.mode_plugins?.mode_available)setTab('models')
    if(tab==='settings'&&settingsSection==='rsi')setSettingsSection('compat')
  },[tab,status])
  // The first visit after Crew/Gateway restart has no in-memory snapshot.
  // Show an honest interactive navigation shell immediately: expensive status
  // imports, credential migration and host fingerprinting remain asynchronous.
  // No placeholder is presented as a valid account/model/authorization fact.
  if(!canShowLocalizedPage(status,readyLocale,resolveUiLocale)){
    const shellLocale=resolveUiLocale(status?.ui_language?.value||'auto')
    // Nav labels come from the same synchronous fallback dictionary as the main
    // shell; workspaceCopy falls back to English for an unknown locale.
    const shellLabel=id=>workspaceCopy(`sidebar.nav.${id}`,shellLocale)
    // The cold shell renders before locale messages load, so these two strings
    // stay inline. Unlike the removed label table, nav copy no longer drifts.
    const shellLoading=({'zh-CN':'正在读取配置…','zh-TW':'正在讀取設定…',ja:'設定を読み込み中…',ko:'설정을 불러오는 중…'})[shellLocale]||'Loading configuration…'
    const shellRetry=({'zh-CN':'重试','zh-TW':'重試',ja:'再試行',ko:'다시 시도'})[shellLocale]||'Retry'
    const shellTabs=TAB_META.filter(([id])=>id!=='modes').map(([id])=>id)
    const activeTab=shellTabs.includes(tab)?tab:'overview'
    return h('div',{className:'ka-root','data-ka-scheme':scheme,lang:shellLocale,style:{colorScheme:scheme},'data-ka-loading':status?'locale':'status'},
      h('div',{className:'ka-app'},
        h('aside',{className:'ka-side'},
          h('div',{className:'ka-brand'},h('div',{className:'ka-logo'},h('img',{src:UI_ICON_URL,alt:'Kiro BYO'})),
            h('div',{className:'ka-brand-copy'},h('b',null,'Kiro BYO'),h('small',null,'ACP Harness'))),
          h('div',{className:'ka-side-status ka-shell-skeleton'},h('div',{className:'ka-skeleton-line'}),h('div',{className:'ka-skeleton-line short'})),
          h('div',{className:'ka-nav-title'},workspaceCopy('sidebar.nav.title',shellLocale)),
          h('div',{className:'ka-side-navwrap'},h('nav',{className:'ka-nav'},...shellTabs.map(id=>
            h('button',{key:id,type:'button',className:`ka-navbtn ${tab===id?'on':''}`,onClick:()=>setTab(id)},
              h('span',{className:'ka-ic'},h(NavIcon,{name:id,framed:true})),h('span',{className:'ka-nav-label'},shellLabel(id))))))) ,
        h('main',{className:'ka-main'},h(ActivityBar,{activity}),h('div',{className:'ka-shell'},
          h('header',{className:'ka-page-head'},h('div',{className:'ka-page-copy'},h('h1',null,shellLabel(activeTab)))),
          h('div',{className:'ka-content'},
            h('div',{className:'ka-shell-placeholder',role:'status','aria-live':'polite','aria-busy':!error},
              h('div',{className:'ka-shell-placeholder-title'},!error?h(Spinner):null,error||shellLoading),
              error?h('button',{type:'button',className:'ka-btn',onClick:()=>loadStatus().catch(()=>{})},shellRetry):null,
              !error?h(ColdPageSkeleton,{page:tab}):null))))))
  }


  const o=status.overview||{},health=status.partial&&verificationError?{state:'verification_failed',label:tr('perf.host_failed'),tone:'error'}:o.health||{},installed=!!(o.integration?.installed??status.integration?.installed),providers=status.providers||[],mode=modeOverride?optimisticMode(status.mode||{},modeOverride):status.mode||{}
  const hasModes=!!status.mode_plugins?.mode_available
  const nav=TAB_META.filter(([id])=>id!=='modes'||hasModes).map(([id,key])=>[id,tr(key)])
  const titles={overview:[tr("ui.e506baa7d7a6"),tr("ui.c7bd26ca84bf")],providers:[tr("ui.703c9eb0f092"),tr("ui.a120e8a58bfd")],models:[tr("ui.98fd0cbd9c31"),tr("ui.de4dbb22e17e")],modes:[tr("ui.ed0eea8f20ba"),tr("ui.40b5c915a0a0",{v0:(modePackName(mode))})],accounts:[tr("ui.c3d92b20c8a3"),tr("ui.3fc6a60652b2")],tasks:[tr("ui.3172b317f9fc"),tr("ui.910413710270")],records:[tr('records.center.title'),tr('records.center.subtitle')],settings:[tr("ui.7debf9cb0372"),tr("ui.8bfa1775b1bf")]}
  const leaveModels=action=>{if(tab==='models'&&modelLeaveGuard.current)modelLeaveGuard.current(action);else action()}
  const navigate=id=>{
    if(id===tab)return
    leaveModels(()=>{
    if(id==='integration'){setSettingsSection('crew');setTab('settings');return}
    if(id==='settings')setSettingsSection('general')
    if(id==='models'){setModelFocus('all');setModelTarget(null)}
    setTab(id||'overview')
    })
  }

  const openModelProvider=id=>leaveModels(()=>{setProviderFocus(id);setTab('providers')})

  const openProviderModels=(id,modelId=null)=>{
    setModelFocus(id);setModelTarget(modelId?{providerId:id,modelId}:null);setTab('models')
  }

  let body
  if(tab==='overview')body=h(OverviewPage,{status,ops,onNavigate:navigate,verificationError,onRetry:()=>loadStatus().catch(()=>{})})
  else if(tab==='providers'&&status.partial)body=h('div',{className:'ka-page'},h(Panel,{title:tr('perf.verifying_host')},h(ColdPageSkeleton,{page:'providers'})))
  else if(tab==='providers')body=h(ProvidersPage,{providers,presets,onReload:loadStatus,onNavigate:navigate,onOpenModels:openProviderModels,focusProvider:providerFocus})
  else if(tab==='models')body=h(ModelsPage,{providers:providers.filter(p=>p.enabled!==false),onReload:loadStatus,leaveGuard:modelLeaveGuard,onCapabilitySaved:(providerId,committed)=>{
    ++latestStatusRequest.current
    setStatus(previous=>previous?{...previous,providers:(previous.providers||[]).map(p=>p.id===providerId?{...p,models:(p.models||[]).map(m=>m.id===committed.id?{...m,...committed}:m)}:p)}:previous)
  },onThinkingSaved:(providerId,modelId,savedProvider)=>{
    ++latestStatusRequest.current;setStatus(previous=>mergeConfirmedThinking(previous,providerId,modelId,savedProvider))
  },focusProvider:modelFocus,focusModel:modelTarget,vocabulary:status.model_capability_vocabulary,onOpenProvider:openModelProvider})
  else if(tab==='modes'&&hasModes)body=h(ModesPage,{router:mode,onSelectMode:selectMode,modeSaving,onReadError:setModeReadError,noticeText:modeError?tr('mode.save_failed_rollback',{v1:modeError}):modeReadError||modeNotice,noticeError:!!(modeError||modeReadError),providers})
  else if(tab==='accounts')body=h(AccountsPage)
  else if(tab==='tasks')body=h(TasksPage,{providers,onNavigate:navigate,onDecisionSaved:formDecision=>{++latestStatusRequest.current;setStatus(previous=>previous?{...previous,mode:{...previous.mode,form_decision:formDecision}}:previous);notifyCrewModeChanged(mode.pack)}})
  else if(tab==='records')body=h(RecordsPage,{providers,data:ops,trace,records,work,loading:records===null&&!recordsError,error:recordsError,onRetry:loadDashboard,modeCatalog:mode.catalog||{},locale:uiLocale,onReload:reloadRecordsAfterClear})
  else if(tab==='settings'&&status.partial)body=h('div',{className:'ka-page'},h(Panel,{title:tr('perf.verifying_host'),description:tr('perf.settings_wait')},h(ColdPageSkeleton,{page:'settings'})))
  else if(tab==='settings')body=h(SettingsPage,{settings:status.reasoning_language||{},status,audit:audit||status.integration,section:settingsSection,onSectionChange:setSettingsSection,onReload:async()=>{await loadStatus()},onAuditReload:loadAudit,onPreferenceChange:savePreference,preferenceBusy})
  else{setTab('overview');return null}

  const providerCount=o.provider_count??status.provider_count??providers.length,modelCount=enabledModelCount(providers),turns=status.partial?'—':(o.diagnostics?.turns??status.diagnostics?.turns??0),failed=status.partial?'—':(o.diagnostics?.failed??status.diagnostics?.failed??0),[title,subtitle]=titles[tab]||titles.overview
  const tone=health.tone==='error'?'err':health.tone==='warning'?'warn':''
  const modeDetails=sidebarModeDetails(mode)
  const headerError=error||''
  const headerNotice=headerError

  return h('div',{className:'ka-root','data-ka-scheme':scheme,'data-ka-page':tab,lang:uiLocale,style:{colorScheme:scheme}},
    h('div',{className:'ka-app'},
      h('aside',{className:'ka-side'},
        h('button',{className:'ka-brand',onClick:()=>navigate('overview'),title:tr("ui.2ade598e30d7")},h('div',{className:'ka-logo'},h('img',{src:UI_ICON_URL,alt:'Kiro BYO',decoding:'async'})),h('div',{className:'ka-brand-copy'},h('b',null,'Kiro BYO'),h('small',{title:status.build_id||o.version||status.version},`ACP Harness · v${o.version||status.version}`))),
        h('div',{className:'ka-side-status'},
          h('div',{className:'ka-health-line'},h('div',{className:'ka-row'},dot(tone),h('strong',{title:localizedHealth(health,installed)},localizedHealth(health,installed))),h('span',{className:'ka-muted'},o.crew_version||status.integration?.crew_version||'Crew ?')),
          h('div',{className:'ka-quick'},h('span',null,h('b',null,providerCount),tr("ui.a05944829854")),h('span',null,h('b',null,modelCount),tr("ui.ed16beb8a362")),h('span',null,h('b',null,turns),tr("ui.ff45c410c613")),h('span',null,h('b',{className:'ka-err'},failed),tr("ui.1080a6069586")))
        ),
        // The section caption stays fixed; all navigation links share the available height.
        h('div',{className:'ka-nav-title'},tr("ui.4989b5cf9483")),
        h('div',{className:'ka-side-navwrap'},
          h('nav',{className:'ka-nav'},...nav.map(([id,label])=>h('button',{key:id,className:`ka-navbtn ${tab===id?'on':''}`,title:label,'aria-current':tab===id?'page':undefined,onClick:()=>navigate(id)},h('span',{className:'ka-ic'},h(NavIcon,{name:id,framed:true})),h('span',{className:'ka-nav-label'},workspaceCopy(`sidebar.nav.${id}`,uiLocale)??label))))
        ),
        hasModes?h('div',{className:'ka-side-config'},
          h('div',{className:'ka-side-config-title'},
            h('span',{className:'ka-side-config-heading',title:tr('ui.23ba1958581f')},workspaceCopy('sidebar.current_mode',uiLocale)),
            h('span',{className:'ka-chip',title:tr('ui.afbfcfa4e60e')},workspaceCopy('sidebar.runtime',uiLocale))),
          h('div',{className:'ka-side-config-mode',title:modeDetails.name},modeDetails.name),
          h('div',{className:'ka-side-config-desc',title:modeDetails.description},
            h('span',{className:'ka-side-copy-full'},modeDetails.description),
            h('span',{className:'ka-side-copy-medium'},modeDetails.medium??modeDetails.description),
            h('span',{className:'ka-side-copy-compact'},modeDetails.compact??modeDetails.description))
        ):null
      ),
      h('main',{className:'ka-main'},
        h(ActivityBar,{activity}),h('div',{className:'ka-shell'},
          h('header',{className:'ka-page-head'},
            h('div',{className:'ka-page-copy'},h('h1',null,title),h('p',null,subtitle)),
            h('div',{className:'ka-page-actions'},headerNotice?h(HeaderNotice,{message:headerNotice,error:!!headerError,onRetry:error&&status.partial?()=>loadStatus().catch(()=>{}):null}):h('span',{className:`ka-badge ${tone}`},dot(tone),localizedHealth(health,installed)))
          ),
          h('div',{className:'ka-content',ref:contentRef},body)
        )
      )
    )
  )
}

export default function KiroByoApp(){return h(KiroByoErrorBoundary,null,h(KiroByoAppBody))}


import {createElement as h, useCallback, useEffect, useRef, useState} from 'react'
import {inspectPluginZip} from './plugin_zip_picker.mjs'
import {tr,tOptional,when,modePackName,modePolicyName,KSelect,Panel,LOCALE_OPTIONS} from './ui_common.mjs'

export function createSettingsPage({api}){
// Use the actual browser file control: Windows WebView must perform the
// chooser operation in response to a real user gesture. No unverified native API.
function PluginZipField({id,file,validation,disabled,onSelect}){
  const expected=id==='gaia'?'Gaia.zip':id==='tiga'?'Tiga.zip':'Dyna.zip'
  const max=1
  const invalid=validation&&validation!=='checking'
  const issue=validation==='name'?tr('plugin.zip_invalid_name',{v1:expected}):
    validation==='size'?tr('plugin.zip_invalid_size',{v1:max}):
    validation==='format'?tr('plugin.zip_invalid_format'):
    validation==='read'?tr('plugin.zip_invalid_read'):''
  return h('div',{className:'ka-plugin-zip-field',
    onDragOver:event=>{if(!disabled)event.preventDefault()},
    onDrop:event=>{if(disabled)return;event.preventDefault();onSelect(id,event.dataTransfer?.files?.[0]||null)}},
    h('label',{htmlFor:'ka-plugin-zip-'+id,className:'ka-plugin-zip-label'},tr('plugin.zip_choose')),
    h('input',{id:'ka-plugin-zip-'+id,type:'file',className:'ka-plugin-zip-native',
      accept:'.zip',disabled,'aria-label':tr('plugin.zip_choose')+' '+expected,
      onChange:event=>{
        const chosen=event.currentTarget.files?.[0]||null
        // Make re-selecting the same path emit change in Chromium/WebView.
        event.currentTarget.value=''
        if(chosen)onSelect(id,chosen)
      }}),
    file?h('div',{className:'ka-plugin-zip-selection'},
      h('span',{title:file.name},tr('plugin.zip_chosen',{v1:file.name})),
      h('button',{type:'button',className:'ka-btn small',disabled,
        onClick:()=>onSelect(id,null)},tr('plugin.zip_clear'))):null,
    validation==='checking'?h('div',{className:'ka-muted',role:'status'},tr('plugin.zip_checking')):null,
    invalid?h('div',{className:'ka-note err',role:'alert'},issue):null,
    h('div',{className:'ka-muted ka-plugin-zip-hint'},tr('plugin.zip_drop_hint'))
  )
}

function SettingsPage({settings,status,audit,section,onSectionChange,onReload,onAuditReload,onPreferenceChange,preferenceBusy}){
  const value=settings?.reasoning_language||'auto'
  const uiValue=status?.ui_language?.value||'auto'
  const responseValue=status?.response_language?.value||'auto'
  const languageOptions=LOCALE_OPTIONS.map(([value,label])=>({value,label:value==='auto'?tr('settings.follow_system'):label}))
  const responseOptions=LOCALE_OPTIONS.map(([value,label])=>({value,label:value==='auto'?tr('settings.auto_user'):label}))
  // Preference writes update only their own field; a full /status refresh
  // would unnecessarily block a language selector behind provider probes.
  const options=(settings?.options||[]).map(x=>({value:x.value,label:x.value==='auto'?tr('settings.auto_user'):x.label}))
  const [conf,setConf]=useState(null)
  const [busy,setBusy]=useState(false)
  const [msg,setMsg]=useState(null)
  const i=audit||status?.integration||{}
  const harness=i.harness||status?.harness||{}
  const harnessSelected=!!harness.kiro_byo_selected
  const mode=status?.mode||{}

  const [modePluginInfo,setModePluginInfo]=useState(null)
  const [modePluginFiles,setModePluginFiles]=useState({})
  const [modePluginBusy,setModePluginBusy]=useState('')
  const [modePluginMessage,setModePluginMessage]=useState('')
  const [zipValidation,setZipValidation]=useState({})
  const zipChoiceSeq=useRef({})
  const choosePluginZip=async(id,file)=>{
    const seq=(zipChoiceSeq.current[id]||0)+1
    zipChoiceSeq.current[id]=seq
    setModePluginFiles(old=>({...old,[id]:file}))
    setZipValidation(old=>({...old,[id]:file?'checking':null}))
    if(!file)return
    const expected=id==='gaia'?'Gaia.zip':id==='tiga'?'Tiga.zip':'Dyna.zip'
    const issue=await inspectPluginZip(file,expected,1024*1024)
    if(zipChoiceSeq.current[id]!==seq)return
    setZipValidation(old=>({...old,[id]:issue}))
  }

  const loadModePlugins=useCallback(async()=>{
    try{setModePluginInfo(await api('/mode-plugins'))}
    catch(e){setModePluginMessage(e.message)}
  },[])
  const modePluginAction=async(id,action,enabled)=>{
    const file=modePluginFiles[id]
    if(action==='install'&&(!file||zipValidation[id]!==null)){setModePluginMessage(tr('plugin.select_zip'));return}
    const expectedFile=id==='gaia'?'Gaia.zip':id==='tiga'?'Tiga.zip':'Dyna.zip'
    if(action==='install'&&file.name!==expectedFile){setModePluginMessage(tr('plugin.filename_required',{v1:expectedFile}));return}
    if(action==='uninstall'&&!confirm(tr('plugin.confirm_uninstall_mode',{v1:id.toUpperCase()})))return
    setModePluginBusy(id);setModePluginMessage('')
    try{
      const url=`/mode-plugins/${id}/${action==='toggle'?'enabled':action}`
      const opts=action==='install'
        ?{method:'POST',headers:{'Content-Type':'application/zip','X-BYO-Plugin-Filename':file.name},body:file}
        :action==='uninstall'?{method:'POST',body:'{}'}
        :{method:'PUT',body:JSON.stringify({enabled})}
      const result=await api(url,opts)
      setModePluginInfo(result)
      if(action==='install')choosePluginZip(id,null)
      await onReload()
      setModePluginMessage(tr('plugin.updated'))
    }catch(e){setModePluginMessage(e.message)}finally{setModePluginBusy('')}
  }

  const loadConf=useCallback(async()=>{
    try{setConf(await api('/acp-conformance'));setMsg(null)}catch(e){setMsg({text:e.message,tone:'err'})}
  },[])

  useEffect(()=>{
    if(section==='crew')onAuditReload?.().catch(()=>{})
    if(section==='compat')loadConf()
    if(section==='data')loadModePlugins()
  },[section,onAuditReload,loadConf,loadModePlugins])

  const install=async()=>{
    if(!confirm(tr('integration.legacy_install_confirm')))return
    setBusy(true);setMsg(null)
    try{
      const r=await api('/integration/install',{method:'POST',body:JSON.stringify({confirm:true})})
      const baseMsg=r.restart_required?tr("ui.3984e79f869e"):tr("ui.a2d5c25624e3")
      const effortReport=r.dashboard_model_capabilities
      setMsg({text:effortReport&&!effortReport.static_complete?`${baseMsg} · ${tr('integration.bot_effort_incomplete')} (${(effortReport.missing||[]).join(', ')})`:baseMsg,tone:'ok'})
      await onReload()
      await onAuditReload?.()
    }catch(e){setMsg({text:e.message,tone:'err'})}finally{setBusy(false)}
  }

  const restoreIntegration=async()=>{
    if(!confirm(tr('integration.legacy_uninstall_confirm')))return
    setBusy(true);setMsg(null)
    try{
      const r=await api('/integration/uninstall',{method:'POST',body:JSON.stringify({confirm:true})})
      setMsg({text:r.restart_required?tr('integration.legacy_restart'):tr('integration.legacy_restored'),tone:'ok'})
      await onReload()
      await onAuditReload?.()
    }catch(e){setMsg({text:e.message,tone:'err'})}finally{setBusy(false)}
  }

  // RC3: source-guarded host integration is the only supported workflow.

  const uninstall=async purge=>{
    const text=purge?tr("ui.56d77cf39308"):tr("ui.45f0d3f5e2d9")
    if(!confirm(text))return
    setBusy(true);setMsg(null)
    try{
      await api('/integration/uninstall',{method:'POST',body:JSON.stringify({purge_data:purge})})
      setMsg({text:tr("ui.0a7d30ed1731"),tone:'ok'})
      await onReload()
      await onAuditReload?.()
    }catch(e){setMsg({text:e.message,tone:'err'})}finally{setBusy(false)}
  }

  const [exploration,setExploration]=useState(null)
  const [explorationBusy,setExplorationBusy]=useState(false)
  const [explorationError,setExplorationError]=useState('')
  const explorationSeq=useRef(0)
  useEffect(()=>{
    if(section!=='general')return
    const seq=++explorationSeq.current
    setExploration(null);setExplorationBusy(true);setExplorationError('')
    api('/preferences/exploration').then(data=>{if(seq===explorationSeq.current)setExploration(data.value===true)})
      .catch(e=>{if(seq===explorationSeq.current)setExplorationError(e.message)})
      .finally(()=>{if(seq===explorationSeq.current)setExplorationBusy(false)})
    return ()=>{++explorationSeq.current}
  },[section])
  const saveExploration=async value=>{
    if(explorationBusy||exploration===null)return
    const seq=++explorationSeq.current
    setExplorationBusy(true);setExplorationError('')
    try{const data=await api('/preferences/exploration',{method:'PUT',body:JSON.stringify({value})});if(seq===explorationSeq.current)setExploration(data.value===true)}
    catch(e){if(seq===explorationSeq.current)setExplorationError(e.message)}
    finally{if(seq===explorationSeq.current)setExplorationBusy(false)}
  }
  const general=h('div',null,
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('settings.exploration')),h('div',{className:'desc'},tr('settings.exploration_help'))),
      exploration===null?h('span',{className:'ka-chip'},'—'):h(KSelect,{value:String(exploration),disabled:explorationBusy,onChange:v=>saveExploration(v==='true'),options:[{value:'false',label:tr('plugin.disabled')},{value:'true',label:tr('plugin.enabled')}],ariaLabel:tr('settings.exploration')})),
    explorationError?h('div',{className:'ka-err',role:'alert'},explorationError):null,
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.57cd4edacebb")),h('div',{className:'desc'},tr("ui.df29b78c7e7a"))),
      h('span',{className:'ka-chip'},modePackName(mode))
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.cf074b00d7cb")),h('div',{className:'desc'},tr("ui.5305c7eaf24b"))),
      h('span',{className:'ka-chip'},`${modePackName(mode)} · ${modePolicyName(mode)}`)
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.e9f394a3ef29")),h('div',{className:'desc'},tr("ui.9402de147368"))),
      h('span',{className:'ka-chip ok'},tr("ui.1407c1687a47"))
    ),
    h('div',{className:'ka-note'},tr("ui.b85d0a25f497"))
  )

  const reasoning=h('div',null,
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('settings.ui_language')),h('div',{className:'desc'},tr('settings.ui_language_help'))),
      h(KSelect,{value:uiValue,disabled:!!preferenceBusy.ui_language,onChange:next=>onPreferenceChange('ui_language',next),options:languageOptions,ariaLabel:tr('settings.ui_language')})
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('settings.response_language')),h('div',{className:'desc'},tr('settings.response_language_help'))),
      h(KSelect,{value:responseValue,disabled:!!preferenceBusy.response_language,onChange:next=>onPreferenceChange('response_language',next),options:responseOptions,ariaLabel:tr('settings.response_language')})
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.9ad9cf95491e")),h('div',{className:'desc'},tr("ui.17046b89e64f"))),
      h(KSelect,{value,disabled:!!preferenceBusy.reasoning_language,onChange:next=>onPreferenceChange('reasoning_language',next),options,ariaLabel:tr("ui.a9e2d3173587")})
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('settings.visible_reasoning_note')),h('div',{className:'desc'},tr('settings.visible_reasoning_help'))),
      h('span',{className:'ka-chip'},tr('settings.provider_best_effort'))
    ),
    h('div',{className:'ka-note'},tr("ui.61ac8451619b"))
  )

  // One authoritative host config, and one BYO-local working window ceiling.
  const [contextSettings,setContextSettings]=useState(null)
  const [contextLimitDraft,setContextLimitDraft]=useState('auto')
  const [contextBusy,setContextBusy]=useState(false)
  const [contextError,setContextError]=useState('')
  const contextRequest=useRef(0)
  const contextWrite=useRef(false)
  const readContext=async()=>{
    if(contextWrite.current)return
    const seq=++contextRequest.current
    setContextBusy(true);setContextError('')
    try{
      const data=await api('/preferences/context')
      if(seq===contextRequest.current){setContextSettings(data);setContextLimitDraft(data.value)}
    }catch(e){if(seq===contextRequest.current){setContextSettings(null);setContextError(e.message)}}
    finally{if(seq===contextRequest.current)setContextBusy(false)}
  }
  useEffect(()=>{
    if(section!=='context')return
    readContext()
  },[section])
  const saveContext=async(key,value)=>{
    if(contextWrite.current||!contextSettings)return
    contextWrite.current=true;const seq=++contextRequest.current
    setContextBusy(true);setContextError('')
    try{
      if(key==='limit'){
        const data=await api('/preferences/context',{method:'PUT',body:JSON.stringify({value})})
        if(seq===contextRequest.current){setContextSettings(old=>({...old,value:data.value}));setContextLimitDraft(data.value)}
      }else{
        const crew=contextSettings.crew
        const data=await api('/preferences/crew-context',{method:'PUT',body:JSON.stringify({key,value,expected:crew.values[key],revision:crew.revision})})
        if(seq===contextRequest.current)setContextSettings(old=>({...old,crew:data}))
      }
    }catch(e){if(seq===contextRequest.current)setContextError(e.message)}
    finally{contextWrite.current=false;if(seq===contextRequest.current)setContextBusy(false)}
  }
  const contextRow=(name,desc,value)=>h('div',{className:'ka-setting-row'},
    h('div',null,h('div',{className:'name'},name),h('div',{className:'desc'},desc)),value)
  const crewContext=contextSettings?.crew
  const threshold=crewContext?.values?.autocompact_pct
  const timeout=crewContext?.values?.compact_wait_secs
  const thresholds=Array.from(new Set([...Array.from({length:18},(_,i)=>(i+1)*5),...(threshold==null?[]:[threshold])])).sort((a,b)=>a-b).map(v=>({value:String(v),label:`${v}%`}))
  const context=h('div',null,
    contextRow(tr('context.host'),tr('context.host_help'),h('span',{className:'ka-chip'},crewContext?.available?tr('context.host_connected'):tr('context.host_unavailable'))),
    contextRow(tr('context.host_threshold'),tr('context.host_threshold_help'),crewContext?.available?h(KSelect,{value:String(threshold),options:thresholds,disabled:contextBusy||!crewContext.writable?.autocompact_pct,onChange:v=>saveContext('autocompact_pct',Number(v)),ariaLabel:tr('context.host_threshold')}):h('span',{className:'ka-chip'},'—')),
    contextRow(tr('context.host_timeout'),tr('context.host_timeout_help'),crewContext?.available?h('input',{key:String(timeout),className:'ka-input',type:'number',min:0,max:3600,step:1,defaultValue:timeout,disabled:contextBusy||!crewContext.writable?.compact_wait_secs,ariaLabel:tr('context.host_timeout'),onBlur:e=>{const value=Number(e.target.value);const changed=e.target.value!==''&&value!==timeout;e.target.value=String(timeout);if(changed)saveContext('compact_wait_secs',value)},onKeyDown:e=>{if(e.key==='Enter')e.currentTarget.blur()}}):h('span',{className:'ka-chip'},'—')),
    contextRow(tr('context.limit'),tr('context.limit_help'),h('div',{className:'ka-row'},
      h('input',{className:'ka-input',value:contextLimitDraft,disabled:contextBusy||!contextSettings,ariaLabel:tr('context.limit'),placeholder:'auto',onChange:e=>setContextLimitDraft(e.target.value)}),
      h('button',{className:'ka-btn small',disabled:contextBusy||!contextSettings||contextLimitDraft===contextSettings.value,onClick:()=>saveContext('limit',contextLimitDraft.trim()||'auto')},tr('adaptive.save_all')))),
    contextRow(tr('context.capacity'),tr('context.capacity_help'),h('span',{className:'ka-chip'},tr('context.per_model'))),
    contextRow(tr('context.history'),tr('context.history_help'),h('span',{className:'ka-chip'},tr('context.full_first'))),
    contextError?h('div',{className:'ka-row'},h('span',{className:'ka-muted',role:'alert'},contextError)):null
  )

  const recovery=h('div',null,
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},'Durable Checkpoint'),h('div',{className:'desc'},tr("ui.bddd652d34d2"))),
      h('span',{className:'ka-chip ok'},tr("ui.25d284315063"))
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.5e2c13d44acd")),h('div',{className:'desc'},tr("ui.70f291f06d8f"))),
      h('span',{className:'ka-chip warn'},tr("ui.285338b19706"))
    ),
    h('div',{className:'ka-note'},tr("ui.7477e0f677ce"))
  )

  const data=h('div',null,
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.e685407c24c4")),h('div',{className:'desc'},tr("ui.aedaa0c9bf83"))),
      h('span',{className:'ka-chip ok'},tr("ui.d176bc8b831a"))
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr("ui.067e351d9058")),h('div',{className:'desc'},tr("ui.050a6c05fe20"))),
      h('span',{className:'ka-chip ok'},tr("ui.c5e68f651a85"))
    )
  )

  const modeCards=['tiga','dyna','gaia'].map(id=>(modePluginInfo?.plugins||[]).find(plugin=>plugin.id===id)||{id}).map(plugin=>
    h('div',{className:'ka-card ka-plugin-card',key:plugin.id},
      h('div',{className:'ka-between'},
        h('div',{className:'ka-card-title'},plugin.id==='gaia'?tr('plugin.gaia_name'):plugin.id==='tiga'?tr('plugin.tiga_name'):tr('plugin.dyna_name')),
        h('span',{className:`ka-chip ${plugin.enabled?'ok':plugin.installed?'warn':''}`},
          plugin.enabled?tr('plugin.enabled'):plugin.installed?tr('plugin.disabled'):tr('plugin.not_installed'))
      ),
      plugin.installed?h('div',{className:'ka-setting-row'},
        h('span',{className:'ka-muted'},tr('plugin.mode_installed')),
        h('div',{className:'ka-row'},
          h('button',{className:'ka-btn',disabled:!!modePluginBusy,onClick:()=>modePluginAction(plugin.id,'toggle',!plugin.enabled)},plugin.enabled?tr('plugin.disable'):tr('plugin.enable')),
          h('button',{className:'ka-btn danger',disabled:!!modePluginBusy,onClick:()=>modePluginAction(plugin.id,'uninstall')},tr('plugin.uninstall'))
        )
      ):h('div',{className:'ka-col',style:{marginTop:'10px'}},
        h(PluginZipField,{id:plugin.id,file:modePluginFiles[plugin.id],validation:zipValidation[plugin.id],
          disabled:!!modePluginBusy,onSelect:choosePluginZip}),
        h('button',{className:'ka-btn primary',disabled:!!modePluginBusy||!modePluginFiles[plugin.id]||zipValidation[plugin.id]!==null,onClick:()=>modePluginAction(plugin.id,'install')},tr('plugin.install_named',{v1:plugin.id==='gaia'?'Gaia.zip':plugin.id==='tiga'?'Tiga.zip':'Dyna.zip'}))
      )
    )
  )
  const plugins=h('details',{className:'ka-card ka-plugin-management',open:true},
    h('summary',{className:'ka-card-title',style:{cursor:'pointer'}},tr('plugin.management')),
    h('div',{className:'ka-plugin-grid'},
      ...modeCards,
      h('div',{className:'ka-card ka-plugin-card ka-plugin-reserved',key:'reserved'},
        h('div',{className:'ka-between'},h('div',{className:'ka-card-title'},'Cosmos'),h('span',{className:'ka-chip'},tr('plugin.reserved'))),
        h('div',{className:'ka-muted ka-plugin-reserved-copy'},tr('plugin.reserved_help'))
      )
    ),
    modePluginMessage?h('div',{className:'ka-note'},modePluginMessage):null
  )

  // Source mode stays visible even after a failed host audit.
  const hostPreflightPassed=i.source_contract_status==='passed'&&i.supported===true
  const hostPreflightPending=!i.source_contract_status
  // App updates may change the copied Crew runtime even when the public
  // version remains unchanged across an in-place App update. Keep a safe update path; never force uninstall
  // and risk losing a valid backup merely to refresh the runtime fingerprint.
  const hostUpdateNeeded=!!i.has_recorded_state&&(!i.installed||i.runtime_current===false||!!i.repairable)
  const hostOperational=!!i.installed&&!i.restart_required&&!i.repairable&&
    (!!i.active||!!i.restart_observed)
  const hostIntegrationPanel=h('div',{className:'ka-card soft'},
    h('div',{className:'ka-between'},
      h('div',null,h('div',{className:'ka-card-title'},tr('integration.legacy_title')),
        h('div',{className:'ka-muted'},tr('integration.legacy_gateway_help'))),
      h('span',{className:`ka-chip ${hostOperational?'ok':i.installed?'warn':''}`},
        hostOperational?tr('integration.legacy_ready'):
        i.installed?(i.restart_required?tr('integration.legacy_restart'):tr('integration.legacy_verification_pending')):
        i.has_recorded_state?tr('integration.legacy_repair_pending'):tr('integration.legacy_uninstalled'))
    ),
    h('div',{className:'ka-note'},tr('integration.legacy_host_warning')),
    h('div',{className:'ka-note'},tr('integration.restore_scope_note')),
    i.installed?h('div',{className:'ka-note'},i.host_acp_verified?tr('integration.legacy_host_acp_scope'):tr('integration.legacy_proof_boundary'),!i.host_acp_verified&&i.host_acp_diagnostic?h('div',{style:{marginTop:8}},tOptional(`integration.host_acp_diagnostic.${i.host_acp_diagnostic}`,i.host_acp_diagnostic)):null):null,
    i.dashboard_model_capabilities&&!i.dashboard_model_capabilities.static_complete?h('div',{className:'ka-note warn'},tr('integration.bot_effort_incomplete'),` (${(i.dashboard_model_capabilities.missing||[]).join(', ')})`):null,
    i.acp_child_response_observed?h('div',{className:'ka-note'},tr('integration.legacy_child_acp_observed')):null,
    i.native_registration?.bot_worker_source?.gates?.ACP_BACKENDS_MEMBER_CAPABILITIES!=='declared'
      ?h('div',{className:'ka-note warn'},tr('integration.legacy_bot_saved_spec_blocked'))
      :!i.native_registration?.bot_worker_source?.bot_worker_verified
        ?h('div',{className:'ka-note warn'},tr('integration.legacy_bot_unverified')):null,
    h('div',{className:'ka-note'},
      hostPreflightPassed?tr('integration.legacy_preflight_ok'):
      hostPreflightPending?tr('integration.legacy_preflight_pending'):
      `${tr('integration.legacy_preflight_failed')}: ${i.error||'—'}`),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('integration.legacy_check')),
        h('div',{className:'desc'},tr('integration.legacy_check_help'))),
      h('button',{className:'ka-btn',disabled:busy,onClick:()=>onAuditReload?.()},tr('integration.legacy_check'))
    ),
    h('div',{className:'ka-setting-row'},
      h('div',null,h('div',{className:'name'},tr('integration.legacy_status')),
        h('div',{className:'desc'},i.installed?(i.host_acp_verified?tr('integration.legacy_host_acp_scope'):tr('integration.legacy_selector_guide')):tr('integration.legacy_install_first'))),
      h('div',{className:'ka-row'},
        (!i.has_recorded_state||hostUpdateNeeded)?h('button',{className:'ka-btn primary',disabled:busy||!hostPreflightPassed,onClick:install},
          i.has_recorded_state?tr('integration.legacy_update'):tr('integration.legacy_install')):null,
        i.has_recorded_state?h('button',{className:'ka-btn danger',disabled:busy,onClick:restoreIntegration},tr('integration.legacy_uninstall')):null
      )
    )
  )
  const crew=h('div',{className:'ka-col'},hostIntegrationPanel)

  const standard=['initialize','session/new','session/prompt','session/cancel','session/load','session/resume','session/close']
  const compat=h('div',{className:'ka-col'},
    h('div',{className:'ka-card'},
      h('div',{className:'ka-between'},h('div',{className:'ka-card-title'},tr("ui.6983521384e9")),h('button',{className:'ka-btn small',onClick:loadConf},tr("ui.4fab98659cd2"))),
      h('div',{className:'ka-muted',style:{fontSize:'9px',marginTop:'3px'}},tr("ui.1d591b5c9a7b")),
      h('div',{className:'ka-sep'}),
      conf?h('div',{className:'ka-check-list'},
        ...standard.map(x=>{const ok=(conf.standard_request_methods||[]).includes(x)||(conf.standard_notification_methods||[]).includes(x);return h('div',{className:'ka-check',key:x},h('span',null,x),h('span',{className:ok?'ka-ok':'ka-warn'},ok?'✓':'—'))}),
        h('div',{className:'ka-check'},h('span',null,'initialize schema'),h('span',{className:conf.initialize_valid?'ka-ok':'ka-err'},conf.initialize_valid?'✓':'×'))
      ):h('div',{className:'ka-empty'},tr("ui.74ed4f9c1f03"))
    ),
    h('div',{className:'ka-card'},
      h('div',{className:'ka-card-title'},tr("ui.4823bb3ab625")),
      h('div',{className:'ka-muted',style:{fontSize:'9px',marginTop:'3px'}},tr("ui.5efbcf4df2fb")),
      h('div',{className:'ka-sep'}),
      h('div',{className:'ka-check-list'},
        h('div',{className:'ka-check'},h('span',null,'KiroCrew'),h('span',{className:i.installed?'ka-ok':'ka-warn'},i.installed?tr("ui.842f7de1d95f"):tr("ui.a1123260fd7d")))
      )
    )
  )

  const content=section==='reasoning'?reasoning:section==='context'?context:section==='recovery'?recovery:section==='data'?h('div',{className:'ka-col'},data,plugins):section==='crew'?crew:section==='compat'?compat:general
  const titles={general:tr("ui.f1484fa78b69"),reasoning:tr("ui.aac57c13e2bd"),context:tr("context.title"),recovery:tr("ui.79748ca1c6e5"),data:tr("ui.67f61d5b6a63"),crew:'KiroCrew',compat:tr("ui.cb7663faf617")}
  const navItems=[['general',tr("ui.f1484fa78b69")],['reasoning',tr("ui.aac57c13e2bd")],['context',tr('context.title')],['recovery',tr("ui.79748ca1c6e5")],['data',tr("ui.67f61d5b6a63")]]
  const integrationItems=[['crew','KiroCrew'],['compat',tr("ui.cb7663faf617")]]

  return h('div',{className:'ka-page'},
    h('div',{className:'ka-settings'},
      h(Panel,{title:tr("ui.f7bbde69e1e0"),className:'fill'},
        h('div',{className:'ka-setting-nav'},
          ...navItems.map(([id,label])=>h('button',{key:id,className:section===id?'on':'',onClick:()=>onSectionChange(id)},label)),
          h('div',{className:'ka-setting-nav-divider'}),
          ...integrationItems.map(([id,label])=>h('button',{key:id,className:section===id?'on':'',onClick:()=>onSectionChange(id)},label))
        )
      ),
      h(Panel,{title:titles[section]||tr("ui.f1484fa78b69"),className:'fill'},
        h('div',{className:'ka-scroll'},
          msg?h('div',{className:msg.tone==='ok'?'ka-ok':'ka-err',style:{fontSize:'9px',marginBottom:'8px'}},msg.text):null,
          content
        )
      )
    )
  )
}
return {SettingsPage}
}

import {createElement as h, useEffect, useMemo, useRef, useState} from 'react'
import {modelDisplayName} from './model_display.mjs'
import {tr,tOptional,humanSize,Panel,KSelect,Spinner,notifyCrewModeChanged} from './ui_common.mjs'

export function createProvidersPage({api,invalidateAccountPageCache,viewMemory}){
function ProviderForm({presets,onSaved}){
  const [presetId,setPresetId]=useState('')
  const [protocol,setProtocol]=useState('')
  const [base,setBase]=useState('')
  const [key,setKey]=useState('')
  const [name,setName]=useState('')
  const [baseEdited,setBaseEdited]=useState(false)
  const [models,setModels]=useState('')
  const [busy,setBusy]=useState(false)
  const [testing,setTesting]=useState(false)
  const [testResult,setTestResult]=useState(null)
  const [msg,setMsg]=useState('')
  const [notice,setNotice]=useState('')
  const operation=useRef(false)
  const preset=useMemo(()=>presets.find(p=>p.id===presetId)||{},[presets,presetId])
  const groups=[
    ['china',tr("ui.48693bef39a7")],['global',tr("ui.07d4aa2c3828")],['custom',tr("ui.61cb43475b3a")]
  ].map(([id,label])=>({
    label,
    options:presets.filter(p=>(p.category||'global')===id).map(p=>({
      value:p.id,
      label:`${p.display_name}${p.available?'':tr("ui.0cd31f6b2cef")}`,
      disabled:!p.available
    }))
  })).filter(g=>g.options.length)

  useEffect(()=>{
    if(!preset.id)return
    setProtocol('')
    setBase(preset.default_base_url||'')
    setBaseEdited(false)
    setKey('')
    setName('')
    setModels('')
    setMsg('')
    setNotice('')
    setTestResult(null)
  },[preset.id,preset.default_base_url])

  const currentBase=String(base||'').trim().replace(/\/+$/,'')
  const officialBases=useMemo(()=>[
    preset.default_base_url,...(preset.official_base_urls||[])
  ].map(v=>String(v||'').trim().replace(/\/+$/,'')).filter(Boolean),[preset.default_base_url,preset.official_base_urls])
  const customEndpoint=!!(preset.id&&preset.id!=='custom'&&currentBase&&!officialBases.includes(currentBase))
  const isCustom=preset.id==='custom'
  const invalidate=()=>{setTestResult(null);setMsg('');setNotice('')}
  const onPresetChange=value=>setPresetId(value)
  const onKeyChange=e=>{invalidate();setKey(e.target.value)}
  const onBaseChange=e=>{invalidate();setBaseEdited(true);setBase(e.target.value)}
  const onNameChange=e=>{invalidate();setName(e.target.value)}
  const onModelsChange=e=>{invalidate();setModels(e.target.value)}
  const protocolOptions=preset.transport_options||[]
  const selectedProtocol=customEndpoint?'':(protocolOptions.some(o=>o.value===protocol)?protocol:preset.transport)
  const subscriptionProbe=!customEndpoint&&(preset.subscription_probe_prefixes||[]).some(prefix=>key.trim().toLowerCase().startsWith(prefix.toLowerCase()))
  const payload=(reuseTest=false)=>({preset_id:preset.id,base_url:reuseTest&&testResult?.ok?testResult.base_url:base,auto_detect:!baseEdited&&!(reuseTest&&testResult?.ok),api_key:key,name,models,create_new:true,allow_inference_probe:subscriptionProbe,...(protocolOptions.length>1&&selectedProtocol?{transport:selectedProtocol}:{})})

  const testConnection=async()=>{
    if(!preset.id||operation.current)return
    operation.current=true
    setTesting(true);setMsg('');setTestResult(null)
    try{
      const result=await api('/providers/test',{method:'POST',body:JSON.stringify(payload())})
      setTestResult(result)
    }catch(e){setMsg(e.message)}finally{operation.current=false;setTesting(false)}
  }

  const save=async()=>{
    if(!preset.id||operation.current)return
    operation.current=true
    setBusy(true);setMsg('')
    try{
      const result=await api('/providers',{method:'POST',body:JSON.stringify(payload(true))})
      await onSaved?.(result.provider)
      const warnings=Array.isArray(result?.provider?.warnings)?result.provider.warnings:[]
      setNotice(warnings.join(' · '))
      setPresetId('');setBase('');setKey('');setName('');setModels('');setTestResult(null)
    }catch(e){setMsg(e.message)}finally{operation.current=false;setBusy(false)}
  }

  return h('div',{className:'ka-provider-add-form'},
    h(KSelect,{value:presetId,onChange:onPresetChange,groups,disabled:busy||testing,ariaLabel:tr("ui.df922fe2f1ef"),placeholder:tr("ui.fc0727d75e4f")}),
    preset.id?h('div',{className:'ka-provider-add-fields'},
      isCustom?h('label',{className:'ka-field'},h('span',null,tr("ui.acd8a5043158")),h('input',{className:'ka-input',value:base,disabled:testing||busy,onChange:onBaseChange,placeholder:'http://127.0.0.1:11434/v1'})):null,
      isCustom?h('div',{className:'ka-note'},tr('providers.custom_connection_hint')):null,
      h('label',{className:'ka-field'},
        h('span',null,'API Key'),
        h('input',{className:'ka-input',type:'password',value:key,disabled:testing||busy,onChange:onKeyChange,autoComplete:'new-password',placeholder:preset.requires_api_key?tr("ui.1bbd8de23659"):tr("ui.53e32830a538")})
      ),
      h('div',{className:'ka-provider-add-meta'},
        h('div',{className:'k'},tr("ui.acd8a5043158")),h('div',{className:'v'},testResult?.ok?testResult.base_url:(!baseEdited&&!isCustom?tr('adaptive.auto'):base||'—')),
        h('div',{className:'k'},tr("ui.b0c431675bce")),h('div',{className:'v'},protocolOptions.length>1&&!customEndpoint?h(KSelect,{value:selectedProtocol,options:protocolOptions,onChange:value=>{invalidate();setProtocol(value)},disabled:testing||busy,ariaLabel:tr("ui.b0c431675bce")}):customEndpoint?'OpenAI Compatible':preset.transport_strategy_label||preset.transport_label||'OpenAI Compatible')
      ),
      h('details',{className:'ka-advanced'},
        h('summary',null,tr("ui.dd07e641ca66")),
        h('div',{className:'ka-col',style:{marginTop:'8px'}},
          isCustom?null:h('label',{className:'ka-field'},h('span',null,tr("ui.acd8a5043158")),h('input',{className:'ka-input',value:base,disabled:testing||busy,onChange:onBaseChange,placeholder:'https://api.example.com/v1'})),
          h('label',{className:'ka-field'},h('span',null,tr("ui.9c0531d66ee4")),h('input',{className:'ka-input',value:name,disabled:testing||busy,onChange:onNameChange,placeholder:tr("ui.1b045ec30ff4")})),
          h('label',{className:'ka-field'},h('span',null,tr("ui.556506458b4e")),h('textarea',{className:'ka-textarea',value:models,disabled:testing||busy,onChange:onModelsChange,placeholder:tr("ui.ccedb5d48a49")}))
        ),
        customEndpoint?h('div',{className:'ka-callout warn',style:{marginTop:'8px'}},tr("ui.ec7e6d6a9c88")):null
      ),
      subscriptionProbe?h('div',{className:'ka-note'},tr('providers.subscription_validation_notice')):null,
      testResult?.ok?h('div',{className:'ka-provider-test-ok',role:'status'},testResult.connection_evidence==='inference-response'?tr('providers.subscription_validation_ok'):tr("providers.test.discovery_totals",{v0:(testResult.model_count??0),v1:(testResult.agent_model_count??0)})):null,
      msg?h('div',{className:'ka-provider-test-err',role:'alert'},msg,
        /provide model ids manually/i.test(msg)?h('div',{style:{marginTop:'5px'}},tr('providers.manual_catalogue_hint')):null):null,
      h('div',{className:'ka-provider-add-actions'},
        h('button',{className:'ka-btn',disabled:testing||busy||!preset.available||(preset.requires_api_key&&!key)||(isCustom&&!currentBase),onClick:testConnection,'aria-busy':testing},testing?h(Spinner):null,testing?tr("ui.49562bf14c82"):tr("ui.10b7d8ecccef")),
        h('button',{className:'ka-btn primary',disabled:busy||testing||!preset.available||(preset.requires_api_key&&!key)||(isCustom&&!currentBase),onClick:save,'aria-busy':busy},busy?h(Spinner):null,busy?tr("ui.af31a0f473da"):tr("ui.94191ce210d3"))
      )
    ):null,
    notice?h('div',{className:'ka-note warn',role:'status'},notice):null
  )
}
function ProvidersPage({providers,presets,onReload,onNavigate,onOpenModels,focusProvider=null}){
  const [selectedId,setSelectedId]=useState(()=>providers.some(p=>p.id===viewMemory.provider)?viewMemory.provider:providers[0]?.id||'')
  useEffect(()=>{viewMemory.provider=selectedId},[selectedId])
  const [key,setKey]=useState('')
  const [manualIds,setManualIds]=useState('')
  const [busy,setBusy]=useState(false)
  const [inventory,setInventory]=useState(null)
  const [inspecting,setInspecting]=useState(false)
  const [inventoryFilter,setInventoryFilter]=useState('all')
  const [modelSearch,setModelSearch]=useState('')
  const [modelVisibilityFilter,setModelVisibilityFilter]=useState('active')
  const [selectedModels,setSelectedModels]=useState([])
  const [notice,setNotice]=useState('')
  const [changingVisibility,setChangingVisibility]=useState(false)
  const [togglingProvider,setTogglingProvider]=useState(false)
  const providerToggleLock=useRef(false)
  const inventoryRevision=useRef(0)
  useEffect(()=>{
    if(focusProvider&&providers.some(p=>p.id===focusProvider))setSelectedId(focusProvider)
  },[focusProvider,providers])

  useEffect(()=>{
    if(providers.length&&!providers.some(p=>p.id===selectedId)) setSelectedId(providers[0].id)
  },[providers,selectedId])
  useEffect(()=>{inventoryRevision.current+=1;setInventory(null);setInspecting(false);setInventoryFilter('all');setModelSearch('');setModelVisibilityFilter('active');setSelectedModels([])},[selectedId])

  const p=providers.find(x=>x.id===selectedId)
  // Default-model repairs are server facts, not errors: surface them without
  // turning a successful save/refresh into a failure dialog.
  const reportWarnings=result=>{
    const warnings=result?.warnings??result?.provider?.warnings??[]
    if(Array.isArray(warnings)&&warnings.length)setNotice(warnings.join(' · '))
  }
  const inspectCatalog=async()=>{
    if(!p)return
    const revision=++inventoryRevision.current
    setInspecting(true)
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}/inspect-catalog`,{method:'POST',body:'{}'})
      if(revision===inventoryRevision.current){setInventory(result.inventory||null);setInventoryFilter('all')}
    }catch(e){if(revision===inventoryRevision.current)alert(e.message)}
    finally{if(revision===inventoryRevision.current)setInspecting(false)}
  }

  const refresh=async()=>{
    if(!p)return
    // A late inventory response must not restore a pre-refresh model list.
    inventoryRevision.current+=1
    setInspecting(false)
    setBusy(true)
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}/refresh`,{method:'POST',body:'{}'})
      reportWarnings(result)
      setInventory(null)
      await onReload()
    }catch(e){alert(e.message)}finally{setBusy(false)}
  }

  const addModels=async()=>{
    if(!p)return
    const ids=[...new Set(manualIds.split(/[\s,;]+/).map(x=>x.trim()).filter(Boolean))]
    if(!ids.length||ids.length>300)return
    setBusy(true)
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}/models/manual`,{
        method:'POST',body:JSON.stringify({model_ids:ids})
      })
      reportWarnings(result)
      setManualIds('')
      await onReload()
      notifyCrewModeChanged('models')
    }catch(e){alert(e.message)}finally{setBusy(false)}
  }

  const changeVisibility=async(modelIds,hidden)=>{
    if(!p||!modelIds.length||changingVisibility)return
    if(hidden&&!confirm(tr('provider.manage.confirm_hide',{v0:modelIds.length})))return
    setChangingVisibility(true)
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}/model-visibility`,{
        method:'PUT',body:JSON.stringify({model_ids:modelIds,hidden})
      })
      reportWarnings(result)
      setSelectedModels([])
      await onReload()
      notifyCrewModeChanged('models')
    }catch(e){alert(e.message)}finally{setChangingVisibility(false)}
  }
  const toggleSelectedModel=id=>setSelectedModels(prev=>prev.includes(id)?prev.filter(item=>item!==id):[...prev,id])

  const replace=async()=>{
    if(!p||!key)return
    setBusy(true)
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}/credential`,{method:'PUT',body:JSON.stringify({api_key:key})})
      reportWarnings(result)
      setKey('')
      await onReload()
    }catch(e){alert(e.message)}finally{setBusy(false)}
  }

  const remove=async()=>{
    if(!p||!confirm(tr("ui.5e82d26cd633",{v0:(p.name)})))return
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(p.id)}`,{method:'DELETE'})
      reportWarnings(result)
      setSelectedId('')
      await onReload()
    }catch(e){alert(e.message)}
  }

  const activeProviders=providers.filter(x=>x.enabled!==false)
  const disabledProviders=providers.filter(x=>x.enabled===false)
  const toggleProvider=async x=>{
    if(providerToggleLock.current)return
    providerToggleLock.current=true;setTogglingProvider(true)
    setNotice('')
    try{
      const result=await api(`/providers/${encodeURIComponent(x.id)}/enabled`,{method:'PUT',body:JSON.stringify({enabled:x.enabled===false})})
      reportWarnings(result)
      inventoryRevision.current+=1;setInventory(null);setInspecting(false);setSelectedModels([])
      invalidateAccountPageCache()
      notifyCrewModeChanged('models')
      await onReload()
      if(x.enabled!==false&&x.id===selectedId)setSelectedId(activeProviders.find(y=>y.id!==x.id)?.id||x.id)
    }catch(e){alert(e.message)}finally{providerToggleLock.current=false;setTogglingProvider(false)}
  }
  const providerRow=x=>h('div',{key:x.id,className:`ka-provider-list-row ${x.id===selectedId?'on':''} ${x.enabled===false?'off':''}`},
    h('button',{type:'button',className:'ka-provider-list-copy',onClick:()=>setSelectedId(x.id)},
      h('div',{className:'title',title:x.name},x.name),
      h('span',{className:`ka-chip ${x.enabled===false?'':x.credential?.configured||!x.credential?.required?'ok':'warn'}`},
        x.enabled===false?tr('provider.toggle.off'):x.credential?.configured||!x.credential?.required?tr('ui.dc7cd22f34a0'):tr('ui.a450ea05de9f')),
      h('div',{className:'sub'},tr('ui.46f98924944e',{v0:x.model_count||x.models?.length||0}))),
    h('button',{type:'button',role:'switch','aria-checked':x.enabled!==false,
      'aria-label':`${x.name} — ${tr('provider.toggle.label')}`,title:tr('provider.toggle.label'),
      className:`ka-provider-switch ${x.enabled!==false?'on':''}`,disabled:togglingProvider||busy||changingVisibility||inspecting,
      onClick:()=>toggleProvider(x)},h('span',{'aria-hidden':true})))
  const providerList=providers.length?h('div',{className:'ka-scroll ka-list'},
    ...activeProviders.map(providerRow),
    disabledProviders.length?h('details',{className:'ka-provider-disabled-group'},
      h('summary',null,tr('provider.toggle.group',{v0:disabledProviders.length})),
      h('div',{className:'ka-list'},...disabledProviders.map(providerRow))):null
  ):h('div',{className:'ka-empty'},tr('ui.95c48c97579d'))

  let detail=h('div',{className:'ka-empty'},tr("ui.25e1d91e8328"))
  if(p?.enabled===false){
    detail=h('div',{className:'ka-empty'},tr('provider.toggle.note'),h('button',{className:'ka-btn small',disabled:togglingProvider,onClick:()=>toggleProvider(p)},tr('provider.toggle.on')))
  }else if(p){
    // Supplier management is a compact inventory, not a second capability editor.
    // Internal invocation IDs and capability provenance remain available in
    // the model drawer, but are not repeated as tiny subtitles in this list.
    const allConfiguredModels=p.models||[]
    const visibilityCounts={all:allConfiguredModels.length,
      active:allConfiguredModels.filter(m=>!m.hidden).length,
      hidden:allConfiguredModels.filter(m=>m.hidden).length}
    const shownModels=allConfiguredModels.filter(m=>
      (modelVisibilityFilter==='all'||(modelVisibilityFilter==='hidden'?m.hidden:!m.hidden))&&
      (`${modelDisplayName(m)} ${m.name||''} ${m.id||''}`.toLowerCase().includes(modelSearch.trim().toLowerCase())))
    // A live projection of the same provider-instance effective model facts used
    // by the model drawer. Unknown is not unsupported, and profile declarations
    // are never represented as verified API capabilities.
    const keyAbilities=m=>{
      const caps=m.capabilities_preview??m.capabilities??{}
      const input=Array.isArray(caps.input_modalities)?caps.input_modalities:[]
      const output=Array.isArray(caps.output_modalities)?caps.output_modalities:[]
      const has=(items,name)=>items.some(value=>String(value).trim().toLowerCase()===name)
      const manual=m.manual_capabilities?.field_status||{}
      const declared=field=>manual[field]==='active'
      const tags=[]
      if(has(input,'image'))tags.push(['vision','provider.ability.vision',declared('input_modalities')])
      if(caps.tool_use===true)tags.push(['tools','provider.ability.tools',declared('tool_use')])
      if(caps.reasoning?.thinking?.supported===true)tags.push(['reasoning','provider.ability.reasoning',declared('reasoning_supported')])
      if(has(input,'audio')||has(output,'audio'))tags.push(['audio','provider.ability.audio',declared('input_modalities')||declared('output_modalities')])
      if(has(input,'video')||has(output,'video'))tags.push(['video','provider.ability.video',declared('input_modalities')||declared('output_modalities')])
      if(m.profile_notes?.field_status?.structured_outputs==='active'&&
          m.profile_notes?.fields?.structured_outputs===true)
        tags.push(['structured','provider.ability.structured',true])
      return tags
    }
    const limitsSummary=m=>{
      const caps=m.capabilities_preview??m.capabilities??{}
      const known=x=>Number.isSafeInteger(x)&&x>0?humanSize(x):''
      const context=known(caps.context_window),output=known(caps.max_output_tokens)
      return context||output?`${context} / ${output}`:''
    }
    const modelRows=shownModels.map(m=>{
      const abilities=keyAbilities(m)
      return h('div',{className:`ka-provider-model-line ${m.hidden?'is-hidden':''}`,key:m.id},
        h('label',{className:'ka-provider-model-name'},
          h('input',{type:'checkbox',checked:selectedModels.includes(m.id),
            onChange:()=>toggleSelectedModel(m.id),'aria-label':tr('provider.manage.select_model',{v0:modelDisplayName(m)})}),
          h('strong',{title:m.id},modelDisplayName(m))
        ),
        h('button',{className:'ka-provider-model-summary ka-provider-abilities',
          title:tr('provider.ability.open'),
          'aria-label':`${tr('provider.ability.open')} · ${p.name} / ${modelDisplayName(m)}`,
          onClick:()=>onOpenModels(p.id,m.id)},
          abilities.length?h('span',{className:'ka-provider-ability-tags'},
            ...abilities.slice(0,3).map(([id,key,declared])=>
              h('span',{key:id,className:`ka-provider-ability-tag ${declared?'declared':''}`,
                title:declared?tr('provider.ability.declared'):tr('provider.ability.open')},tr(key))),
            abilities.length>3?h('span',{className:'ka-provider-ability-more'},`+${abilities.length-3}`):null
          ):h('span',{className:'ka-provider-ability-unknown'},tr('provider.ability.unknown'))
        ),
        h('span',{className:'ka-provider-model-limits',title:tr('provider.manage.limits_title')},limitsSummary(m)),
        h('span',{className:`ka-provider-visibility ${m.hidden?'hidden':''}`,title:m.acp_chat_exclusion||undefined},m.hidden?tr('provider.manage.hidden'):m.acp_chat_exclusion?tr('provider.manage.acp_unavailable'):tr('provider.manage.active'))
      )
    })
    const inventoryRows=(inventory?.models||[]).slice(0,300)
    const itemIsUnknown=m=>(m.task_types||[]).includes('unknown')||m.classification_evidence==='id-only-unverified'
    const counts={all:inventoryRows.length,agent:inventoryRows.filter(m=>m.agent_candidate===true&&!itemIsUnknown(m)).length,
      other:inventoryRows.filter(m=>m.agent_candidate!==true&&!itemIsUnknown(m)).length,
      unknown:inventoryRows.filter(itemIsUnknown).length}
    const visibleInventoryRows=inventoryRows.filter(m=>inventoryFilter==='all'||
      inventoryFilter==='agent'&&m.agent_candidate===true&&!itemIsUnknown(m)||
      inventoryFilter==='other'&&m.agent_candidate!==true&&!itemIsUnknown(m)||
      inventoryFilter==='unknown'&&itemIsUnknown(m))
    const inventoryDisplay=visibleInventoryRows.map(m=>
      h('div',{className:'ka-provider-model-line ka-provider-inventory-line',key:m.id},
        h('strong',{title:m.id},modelDisplayName(allConfiguredModels.find(row=>row.id===m.id)||m)),
        h('span',null,(m.task_types||[]).filter(t=>t!=='unknown').map(x=>tOptional('adaptive.option.'+x,x)).join(' / ')||tr('provider.manage.unidentified')),
        h('span',null,m.agent_candidate?tr('provider.manage.agent_candidate'):tr('provider.manage.other_type')),
        h('span',null,m.classification_evidence==='id-only-unverified'?tr('provider.manage.unverified'):tr('provider.manage.discovered'))
      )
    )
    const selectedVisible=shownModels.filter(m=>selectedModels.includes(m.id))
    const selectedActive=selectedVisible.filter(m=>!m.hidden).map(m=>m.id)
    const selectedHidden=selectedVisible.filter(m=>m.hidden).map(m=>m.id)
    detail=h('div',{className:'ka-provider-detail'},
      h('div',{className:'ka-grid2'},
        h('dl',{className:'ka-kv'},
          h('dt',null,tr("ui.69fffaf196a3")),h('dd',null,p.instance_id||p.id),
          h('dt',null,tr("ui.b0c431675bce")),h('dd',null,p.transport_label||p.provider_transport_label||'OpenAI Compatible'),
          h('dt',null,tr("ui.131caf7289b9")),h('dd',{className:p.credential?.configured||!p.credential?.required?'ka-ok':'ka-warn'},p.credential?.configured||!p.credential?.required?tr("ui.dc7cd22f34a0"):tr("ui.568323ca97c9")),
          h('dt',null,tr("ui.98fd0cbd9c31")),h('dd',null,String(p.model_count||p.models?.length||0))
        ),
        h('div',null,
          h('label',{className:'ka-field'},
            h('span',null,tr("ui.cac94abd313a")),
            h('input',{className:'ka-input',type:'password',value:key,onChange:e=>setKey(e.target.value),placeholder:tr("ui.9f42daf7576e")})
          ),
          h('div',{className:'ka-row',style:{marginTop:'7px'}},
            h('button',{className:'ka-btn small',disabled:busy||!key,onClick:replace},tr("ui.310b4df5c9bf")),
            h('button',{className:'ka-btn small',disabled:busy,onClick:refresh},busy?tr("ui.ea0ab1492cb2"):tr("ui.d5500388c783")),
            h('button',{className:'ka-btn small',disabled:busy||inspecting,onClick:inspectCatalog},inspecting?tr('model_intelligence.loading'):tr('model_intelligence.inspect')),
            h('button',{className:'ka-btn danger small',onClick:remove},tr("ui.3755f56f2f83"))
          )
        )
      ),
      h('details',{className:'ka-provider-manual-catalog',style:{marginTop:'12px'}},
        h('summary',null,tr('provider.manage.add_ids')),
        h('p',{className:'ka-muted'},tr('provider.manage.ids_help')),
        h('textarea',{className:'ka-input',rows:3,value:manualIds,
          onChange:e=>setManualIds(e.target.value),
          placeholder:'model-id-1\nmodel-id-2\nmodel-id-3',
          'aria-label':tr('provider.manage.ids_field'),style:{marginTop:'8px',width:'100%'}}),
        h('button',{className:'ka-btn small',disabled:busy||!manualIds.trim(),onClick:addModels},tr('provider.manage.save_ids'))
      ),
      h('div',{className:'ka-sep'}),
      h('div',{className:'ka-between'},
        h('strong',{className:'ka-provider-section-title'},inventory?tr('provider.manage.inventory_title'):tr('provider.manage.manage_title')),
        h('button',{className:'ka-btn ghost small',onClick:()=>inventory?setInventory(null):onNavigate('models')},
          inventory?tr('model_intelligence.back'):tr('model_intelligence.view_agent'))
      ),
      h('div',{className:'ka-provider-model-stats'},
        inventory?tr('provider.manage.inventory_summary',{v0:inventory.total||inventoryRows.length,v1:counts.agent}):
         tr('provider.manage.model_summary',{v0:visibilityCounts.all,v1:visibilityCounts.active,v2:visibilityCounts.hidden})
      ),
      inventory?h('div',{className:'ka-provider-inventory-tabs'},...['all','agent','other','unknown'].map(key=>
        h('button',{key,className:`ka-btn small ${inventoryFilter===key?'on':''}`,onClick:()=>setInventoryFilter(key)},
          `${tr('adaptive.filter.'+key)} (${counts[key]})`))):
        h('div',{className:'ka-provider-model-toolbar'},
          h('input',{className:'ka-input',type:'search',placeholder:tr('provider.manage.search_models'),value:modelSearch,
            onChange:e=>setModelSearch(e.target.value),'aria-label':tr('provider.manage.search_models')}),
          h(KSelect,{value:modelVisibilityFilter,onChange:value=>{setModelVisibilityFilter(value);setSelectedModels([])},
            ariaLabel:tr('provider.manage.visibility_label'),options:[
              {value:'active',label:tr('provider.manage.active_models')},{value:'hidden',label:tr('provider.manage.hidden')},{value:'all',label:tr('provider.manage.all_visibility')} ]}),
          h('div',{className:'ka-provider-batch-actions'},
            h('button',{className:'ka-btn small',disabled:changingVisibility||busy||!selectedActive.length,
              onClick:()=>changeVisibility(selectedActive,true)},tr('provider.manage.hide_selected',{v0:selectedActive.length})),
            h('button',{className:'ka-btn small',disabled:changingVisibility||busy||!selectedHidden.length,
              onClick:()=>changeVisibility(selectedHidden,false)},tr('provider.manage.restore_selected',{v0:selectedHidden.length}))
          )
        ),
      h('div',{className:'ka-provider-model-scroll'},
        h('div',{className:`ka-provider-model-head ${inventory?'ka-provider-inventory-line':''}`},
          h('span',null,tr('provider.manage.model')),h('span',{title:tr('provider.ability.note')},inventory?tr('provider.manage.task_type'):tr('provider.ability.header')),
          h('span',null,inventory?tr('provider.manage.applicability'):tr('model_v4.context_output')),h('span',null,tr('provider.manage.status'))
        ),
        ...(inventory?inventoryDisplay:modelRows),
        !(inventory?inventoryDisplay:modelRows).length?h('div',{className:'ka-provider-empty-models'},tr('provider.manage.no_models')):null
      ),
      !inventory?h('div',{className:'ka-provider-model-footnote'},tr('provider.ability.note'),' · ',
        tr('provider.manage.visibility_note')):null,
      h('button',{className:'ka-btn small',style:{marginTop:'8px'},onClick:()=>onOpenModels(p.id)},tr('adaptive.manage_models'))
    )
  }

  return h('div',{className:'ka-page'},
    notice?h('div',{className:'ka-note warn',role:'status'},notice):null,
    h('div',{className:'ka-provider-layout'},
      h('div',{className:'ka-provider-left'},
        h(Panel,{title:tr("ui.3f55a222eae4"),className:'ka-provider-add'},
          h(ProviderForm,{presets,onSaved:async provider=>{await onReload();if(provider?.id)setSelectedId(provider.id)}})
        ),
        h(Panel,{title:tr("ui.e93fd8fe09b1"),description:tr("ui.bc32d0bd02f9",{v0:activeProviders.length}),className:'fill'},providerList)
      ),
      h(Panel,{title:p?p.name:tr("ui.50ab1ef28aa8"),description:p?p.base_url:tr("ui.4895ce96ce21"),className:'fill'},detail)
    )
  )
}


return {ProviderForm,ProvidersPage}
}

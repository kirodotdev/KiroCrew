import {Fragment, createElement as h, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react'
import {capabilityResearchTemplate,capabilityAiGuide,inspectCapabilityImport,CapabilityImportError,reorderModelIds,modelSelectionKey,resolveSelectedModelRows,resolveExportModelRows} from './model_capability_json.mjs'
import {reorderVisibleModelIds,orderedProviderModels,edgeScrollVelocity,createModelOrderQueue} from './model_order.mjs'
import {modelDisplayName} from './model_display.mjs'
import {createThinkingWriteQueue,confirmedThinkingPreference} from './thinking_queue.mjs'
import {isTextComposing,trapDialogTab} from './interaction_keys.mjs'
import {EN_MESSAGES,tr,tOptional,humanSize,labelModality,KSelect,Modal,notifyCrewModeChanged} from './ui_common.mjs'

export function createModelsPage({api,warmReads,modelMetadataState}){
// R3: display-only declarations. Runtime reasoning preference and Type effort
// deliberately remain in their original controls; this editor never probes.
const MODALITIES=['text','image','audio','video','file','spatial','action','state','vector']
const TASKS=['agent_chat','text_generation','embedding','rerank','image_generation',
  'image_edit','video_generation','video_edit','music_generation','speech_synthesis','transcription',
  'audio_generation','world_generation','world_reconstruction','simulation',
  'workflow','decision','classification','scoring','reward','moderation',
  'robotics','time_series','code_generation','multimodal_understanding',
  'information_extraction','translation_summarization','object_detection','image_segmentation',
  'three_d_generation_reconstruction','tabular_prediction','bio_sequence_protein',
  'molecular_materials','action_environment_prediction','video_understanding','ocr_document_understanding','unknown']
// The status API mirrors the backend's manual-capability validator. Keep the
// constants below for older BYO hosts and UI/offline tests; on a connected host
// both the filters and the editor use the same backend vocabulary.
// Fallback only for hosts that predate the read-only task group vocabulary.
// The server owns the canonical taxonomy; the editor keeps individual task IDs.
// Backend is authoritative for protocol choices; UI fallbacks are only used
// before the first /status response. Never infer executability from a model ID.
const PROFILE_VALUE_FALLBACK={
  api_mode:['chat','responses','messages','embedding','rerank','image','audio','video','other'],
  speech_protocol:['openai_audio_speech','chat_assistant_audio'],
  transcription_protocol:['openai_audio_transcriptions'],
  media_protocol:['byo_media_v1','media_json_v1','openai_images_edits'],
  video_protocol:['openai_videos_async','openai_videos_async_json','cmr_videos_async'],
  version_status:['active','preview','legacy','deprecated','retired','unknown'],
}
function capabilityVocabulary(server){
  const list=(key,fallback)=>Array.isArray(server?.[key])&&server[key].length&&
    server[key].every(x=>typeof x==='string')?[...new Set(server[key])]:fallback
  const profileValues=Object.fromEntries(Object.entries(PROFILE_VALUE_FALLBACK).map(([key,fallback])=>{
    const source=server?.profile_values?.[key]
    return [key,Array.isArray(source)&&source.length&&source.every(x=>typeof x==='string')?
      [...new Set(source)]:fallback]
  }))
  return {task_types:list('task_types',TASKS),modalities:list('modalities',MODALITIES),
    effort_levels:list('effort_levels',LEVELS),profile_values:profileValues}
}
// UI groups are not a provider capability assertion. All persisted IDs are stable.
const BASIC_TASKS=['agent_chat','text_generation','code_generation','multimodal_understanding',
  'image_generation','video_generation','transcription','speech_synthesis','embedding','rerank']
const SPECIAL_TASK_GROUPS=[
  ['language',['classification','information_extraction','translation_summarization','moderation']],
  ['vision',['object_detection','image_segmentation','video_understanding','ocr_document_understanding']],
  ['prediction',['tabular_prediction','time_series','reward']],
  ['science',['bio_sequence_protein','molecular_materials']],
  ['spatial',['three_d_generation_reconstruction','world_generation','robotics']]
]
const KNOWN_TASK_UI=new Set([...BASIC_TASKS,...SPECIAL_TASK_GROUPS.flatMap(row=>row[1])])
// Additional model metadata is informational and never switches on an Adapter.
// The backend validates these values per provider instance and deployment.
const PROFILE_GROUPS=[
  ['agent',[
    ['parallel_tool_calls','bool','并行工具调用'],['structured_outputs','bool','结构化输出 / JSON Schema'],
    ['json_mode','bool','JSON 模式'],['computer_use','bool','计算机操作接口']]],
  ['inference',[
    ['reasoning_budget_max','int','最大思考预算'],['temperature_adjustable','bool','可调 Temperature'],
    ['top_p_adjustable','bool','可调 Top-P'],['seed_supported','bool','支持 Seed'],
    ['logprobs_supported','bool','支持 Logprobs']]],
  ['limits',[
    ['streaming','bool','流式输出'],['batch_api','bool','批量 API'],
    ['prompt_cache','bool','提示词缓存'],['requests_per_minute','int','请求/分钟 (RPM)'],
    ['tokens_per_minute','int','Tokens/分钟 (TPM)']]],
  ['cost',[
    ['price_currency','currency','计费货币（ISO 4217）'],
    ['input_price_per_million','decimal','输入价格 / 百万 Tokens'],
    ['output_price_per_million','decimal','输出价格 / 百万 Tokens'],
    ['benchmark_note','note','评测或性能备注']]],
  ['compatibility',[
    ['api_mode','api','API 任务接口'],['speech_protocol','speech','TTS 执行协议（需核实）'],
    ['transcription_protocol','asr','ASR 执行协议（需核实）'],['video_protocol','video','视频执行协议（需核实）'],['media_protocol','media','共享媒体执行协议（需核实）'],['open_weights','bool','开放权重']]],
  ['lifecycle',[
    ['version_status','status','生命周期'],['release_date','date','发布日期'],
    ['deprecation_date','date','计划弃用日期'],['replacement_model','name','替代模型'],
    ['license','name','许可证']]],
]
const PROFILE_FIELDS=PROFILE_GROUPS.flatMap(group=>group[1])
function profileDraft(model){
  const saved=model.profile_notes||{},fields=saved.fields||{},statuses=saved.field_status||{}
  return Object.fromEntries(PROFILE_FIELDS.map(([key,type])=>[key,{mode:statuses[key]==='active'?'manual':'auto',
    value:statuses[key]==='active'?String(fields[key]):''}]))
}
function supplementalChanges(current,original){
  return PROFILE_FIELDS.flatMap(([field,type])=>{
    const now=current[field],before=original[field]
    if(!now||JSON.stringify(now)===JSON.stringify(before))return []
    if(now.mode==='auto')return [{field,mode:'auto'}]
    let value=now.value
    if(type==='bool'){
      if(value!=='true'&&value!=='false')return [{field,mode:'invalid'}]
      value=value==='true'
    }else if(type==='int'){
      const number=Number(value)
      if(!/^[0-9]+$/.test(value)||!Number.isSafeInteger(number)||number<1||number>4294967295)
        return [{field,mode:'invalid'}]
      value=number
    }else if(type==='decimal'){
      if(!/^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?$/.test(value))return [{field,mode:'invalid'}]
    }else if(type==='currency'){
      if(!/^[A-Z]{3}$/.test(value))return [{field,mode:'invalid'}]
    }else if(type==='date'){
      const d=new Date(value+'T00:00:00Z')
      if(!/^\d{4}-\d{2}-\d{2}$/.test(value)||!Number.isFinite(d.getTime())||d.toISOString().slice(0,10)!==value)
        return [{field,mode:'invalid'}]
    }else if(!value||value.trim()!==value||value.length>(type==='note'?1000:160))return [{field,mode:'invalid'}]
    return [{field,mode:'manual',value}]
  })
}
function supplementalPersisted(model,updates){
  const fields=model?.profile_notes?.fields||{},status=model?.profile_notes?.field_status||{}
  return updates.every(c=>c.mode==='auto'?!Object.hasOwn(fields,c.field):
    status[c.field]==='active'&&JSON.stringify(fields[c.field])===JSON.stringify(c.value))
}
const COMMON_MODALITIES=['text','image','audio','video']
const LEVELS=['minimal','low','medium','high','xhigh','max']
const FIELDS=[
  ['task_types','list',TASKS],['input_modalities','list',MODALITIES],
  ['output_modalities','list',MODALITIES],['tool_use','boolean'],
  ['reasoning_supported','boolean'],['reasoning_can_disable','boolean'],
  ['effort_supported_levels','list',LEVELS],['effort_requires_thinking','boolean'],['context_window','positive'],
  ['max_output_tokens','positive'],
]

// One field vocabulary for the drawer and both JSON interchange directions.
// Every routed/manual and supplemental field must belong to exactly one group.
const CAPABILITY_JSON_GROUPS=[
  ['tasks',['task_types']],
  ['modalities',['input_modalities','output_modalities']],
  ['agent',['tool_use','parallel_tool_calls','structured_outputs','json_mode','computer_use']],
  ['inference',['reasoning_supported','reasoning_can_disable','effort_supported_levels','effort_requires_thinking',
    'reasoning_budget_max','temperature_adjustable','top_p_adjustable','seed_supported','logprobs_supported']],
  ['limits',['context_window','max_output_tokens','streaming','batch_api','prompt_cache',
    'requests_per_minute','tokens_per_minute']],
  ['cost',['price_currency','input_price_per_million','output_price_per_million','benchmark_note']],
  ['compatibility',['api_mode','speech_protocol','transcription_protocol','video_protocol','media_protocol','open_weights']],
  ['lifecycle',['version_status','release_date','deprecation_date','replacement_model','license']]
].map(([group,names])=>[group,names.map(name=>{
  const base=FIELDS.find(field=>field[0]===name)
  const extra=PROFILE_FIELDS.find(field=>field[0]===name)
  if(!base&&!extra)throw new Error('Capability JSON mapping missing: '+name)
  return [name,(base||extra)[1],base?'capability':'profile',base?.[2]]
})])


// Keep the JSON guide and JSON validator aligned with current backend choices,
// just as the capability drawer does (rather than frozen fallback IDs).
function currentCapabilityJsonGroups(vocabulary){
  const choices=capabilityVocabulary(vocabulary)
  return CAPABILITY_JSON_GROUPS.map(([group,fields])=>[group,fields.map(([field,type,scope,options])=>[
    field,type,scope,
    field==='task_types'?choices.task_types:
      field==='input_modalities'||field==='output_modalities'?choices.modalities:
        field==='effort_supported_levels'?choices.effort_levels:
      choices.profile_values[field]||options
  ])])
}

function automaticValue(model,field){
  const caps=model.capabilities||{},thinking=caps.reasoning?.thinking||{},effort=caps.reasoning?.effort||{}
  if(field==='task_types')return model.task_types||['unknown']
  if(field==='reasoning_supported')return thinking.supported
  if(field==='reasoning_can_disable')return thinking.can_disable
  if(field==='effort_supported_levels')return effort.levels||[]
  if(field==='effort_requires_thinking')return effort.requires_thinking
  return caps[field]
}
function declaredValue(model,field){
  // Backend separates raw discovery from verified deployment-bound user declarations.
  const manual=model.manual_capabilities||{}
  if(manual.field_status?.[field]!=='active')return automaticValue(model,field)
  const caps=model.capabilities_preview||{},thinking=caps.reasoning?.thinking||{},effort=caps.reasoning?.effort||{}
  if(field==='task_types')return model.task_types_preview||model.task_types||['unknown']
  if(field==='reasoning_supported')return thinking.supported
  if(field==='reasoning_can_disable')return thinking.can_disable
  if(field==='effort_supported_levels')return effort.levels||[]
  if(field==='effort_requires_thinking')return effort.requires_thinking
  return Object.hasOwn(caps,field)?caps[field]:automaticValue(model,field)
}
function changesPersisted(model,changes){
  const manual=model?.manual_capabilities||{}, fields=manual.fields||{}
  return changes.every(change=>change.mode==='auto'?!Object.hasOwn(fields,change.field):
    manual.field_status?.[change.field]==='active' &&
    JSON.stringify(fields[change.field])===JSON.stringify(change.value))
}
function initialEdits(model){
  const records=model.manual_capabilities?.fields||{}
  return Object.fromEntries(FIELDS.map(([field,type])=>{
    const saved=Object.hasOwn(records,field)
    const raw=saved?records[field]:automaticValue(model,field)
    const value=type==='list'?Array.isArray(raw)?[...raw]:[]:
      type==='boolean'?raw===true?'true':raw===false?'false':'unknown':
      Number.isInteger(raw)&&raw>0?String(raw):''
    return [field,{mode:saved?'manual':'auto',value}]
  }))
}
function readable(value,trFn){
  if(Array.isArray(value))return value.map(v=>trFn('adaptive.option.'+v)).join(' · ')||trFn('adaptive.unknown')
  if(value===true)return trFn('adaptive.supported')
  if(value===false)return trFn('adaptive.unsupported')
  return value===null||value===undefined||value===''?trFn('adaptive.unknown'):String(value)
}
function draftChanges(edits,original){
  return FIELDS.flatMap(([field,type])=>{
    const now=edits[field],before=original[field]
    if(!now||JSON.stringify(now)===JSON.stringify(before))return []
    if(now.mode==='auto')return [{field,mode:'auto'}]
    let value=now.value
    if(type==='boolean'){
      if(value!=='true'&&value!=='false')return [{field,mode:'invalid'}]
      value=value==='true'
    }else if(type==='positive'){
      const number=Number(value)
      if(!/^[0-9]+$/.test(String(value))||!Number.isSafeInteger(number)||number<1||number>4294967295)
        return [{field,mode:'invalid'}]
      value=number
    }
    return [{field,mode:'manual',value}]
  })
}
function CapTriangle(){return h('svg',{className:'ka-cap-triangle',viewBox:'0 0 20 20',width:20,height:20,'aria-hidden':'true'},
  h('path',{d:'M8 5 L13 10 L8 15',fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round'}))}
function CapDetail({label,children,className='',defaultOpen=false}){
  const [opened,setOpened]=useState(defaultOpen)
  return h('details',{className:`ka-cap-detail ${className}`,open:opened,
    onToggle:event=>setOpened(event.currentTarget.open)},
    h('summary',null,h(CapTriangle),h('span',null,label)),children)
}
function ModelCapabilityEditor({provider,model,api,tr,onClose,onSaved,vocabulary=null,embedded=false,leaveGuard=null,reference=null,referenceState="idle"}){
  const drawerRef=useRef(null)
  const contentRef=useRef(null)
  const scrollRestore=useRef(null)
  const choices=capabilityVocabulary(vocabulary)
  const fields=FIELDS.map(([field,type,items])=>[field,type,
    field==='task_types'?choices.task_types:
    field==='input_modalities'||field==='output_modalities'?choices.modalities:
    field==='effort_supported_levels'?choices.effort_levels:items])
  const visibleTasks=choices.task_types.filter(task=>task!=='unknown')
  const basicTasks=BASIC_TASKS.filter(task=>visibleTasks.includes(task))
  const legacyTasks=visibleTasks.filter(task=>!KNOWN_TASK_UI.has(task))
  const commonModalities=COMMON_MODALITIES.filter(value=>choices.modalities.includes(value))
  const advancedModalities=choices.modalities.filter(value=>!COMMON_MODALITIES.includes(value))
  const [edits,setEdits]=useState(()=>initialEdits(model))
  const [supplemental,setSupplemental]=useState(()=>profileDraft(model))
  const [viewMode,setViewMode]=useState('auto')
  const [baseline,setBaseline]=useState(()=>({edits:initialEdits(model),profile:profileDraft(model),revision:model.edit_revision}))
  const [pendingLeave,setPendingLeave]=useState(null)
  const [busy,setBusy]=useState(false)
  const [feedback,setFeedback]=useState(null)
  const [moreOpen,setMoreOpen]=useState(false)
  const [nameEditing,setNameEditing]=useState(false)
  const [nameValue,setNameValue]=useState('')
  const [nameBusy,setNameBusy]=useState(false)
  // Runtime diagnostics remain backend-only. Opening the JSON capability editor
  // must not fetch execution traces or model delegation summaries.
  // Shares the exact same provider-config field the model list / Supplier page
  // write, so a rename here shows up there and vice versa. Never touches id.
  const saveName=async value=>{
    setNameBusy(true)
    try{
      const result=await api(`/providers/${encodeURIComponent(provider.id)}/model-display-name`,{method:'PUT',body:JSON.stringify({model_id:model.id,display_name:(value||'').trim()})})
      const committed=result.provider?.models?.find(row=>row.id===model.id)
      if(!committed)throw new Error(tr('adaptive.save_error'))
      setNameEditing(false)
      await onSaved?.(committed)
      notifyCrewModeChanged('models')
    }catch(e){alert(e.message)}finally{setNameBusy(false)}
  }
  const records=model.manual_capabilities||{}
  const fieldStatus=records.field_status||{}
  // An editing session owns a fixed baseline and revision. Background catalogue
  // updates must not turn untouched automatic fields into unsaved changes.
  const original=baseline.edits,profileOriginal=baseline.profile
  const changes=viewMode==='manual'?draftChanges(edits,original):[]
  const profileChanges=viewMode==='manual'?supplementalChanges(supplemental,profileOriginal):[]
  const dirtyCount=changes.length+profileChanges.length
  const adoptDraft=next=>{
    const nextEdits=initialEdits(next),nextProfile=profileDraft(next)
    setBaseline({edits:nextEdits,profile:nextProfile,revision:next.edit_revision})
    setEdits(nextEdits);setSupplemental(nextProfile)
  }
  const changeMode=next=>{
    scrollRestore.current=contentRef.current?.scrollTop??null
    setViewMode(next)
  }
  useLayoutEffect(()=>{
    if(scrollRestore.current!==null&&contentRef.current){
      contentRef.current.scrollTop=scrollRestore.current
      scrollRestore.current=null
    }
  },[viewMode])
  const changeField=(field,patch)=>{
    setEdits(previous=>({...previous,[field]:{...previous[field],...patch,mode:patch.mode||'manual'}}))
    setFeedback(null)
  }
  useEffect(()=>{
    if(embedded)return
    const previous=document.activeElement
    drawerRef.current?.focus()
    return()=>previous?.focus?.()
  },[embedded])
  // Every exit path uses the same three-way decision. Clean drafts never prompt.
  const requestLeave=action=>{
    if(busy||pendingLeave)return
    if(dirtyCount){setPendingLeave(()=>action);return}
    action()
  }
  useLayoutEffect(()=>{
    if(!leaveGuard)return
    leaveGuard.current=requestLeave
    return()=>{if(leaveGuard.current===requestLeave)leaveGuard.current=null}
  })
  useEffect(()=>{
    if(!dirtyCount&&!busy)return
    const protect=event=>{event.preventDefault();event.returnValue=''}
    window.addEventListener('beforeunload',protect)
    return()=>window.removeEventListener('beforeunload',protect)
  },[dirtyCount,busy])
  const close=()=>requestLeave(onClose)
  const switchMode=next=>{
    if(busy||next===viewMode)return
    if(next==='manual'){
      adoptDraft(model);changeMode('manual');setFeedback(null)
      return
    }
    requestLeave(()=>{changeMode('auto')})
  }
  useEffect(()=>{
    if(embedded)return // Never trap Tab or Escape in a permanent side pane.
    const keydown=event=>{
      if(pendingLeave||isTextComposing(event))return
      if(event.key==='Escape'){event.preventDefault();close();return}
      if(event.key!=='Tab')return
      trapDialogTab(event,drawerRef.current)
    }
    window.addEventListener('keydown',keydown)
    return()=>window.removeEventListener('keydown',keydown)
  },[busy,dirtyCount,onClose,tr,viewMode,original,pendingLeave])
  const save=async()=>{
    if(busy||!dirtyCount)return false
    if([...changes,...profileChanges].some(item=>item.mode==='invalid')){
      setFeedback({error:true,message:tr('adaptive.invalid_number_or_boolean')});return false
    }
    setBusy(true);setFeedback(null)
    try{
      // Preserve the literal wire ID, including '/' or other reserved characters.
      const result=await api(`/providers/${encodeURIComponent(provider.id)}/model-capabilities`,{
        method:'PUT',body:JSON.stringify({model_id:model.id,changes,profile_changes:profileChanges,
          ...(baseline.revision?{expected_revision:baseline.revision}:{})})
      })
      const updated=result.provider?.models?.find(row=>row.id===model.id)
      if(!updated||!changesPersisted(updated,changes)||!supplementalPersisted(updated,profileChanges))throw new Error(tr('adaptive.save_error'))
      // Verify the persisted record through a separate GET: a 200 on PUT alone
      // is not proof that the current connection actually stored the edits.
      const snapshot=await api('/providers')
      const committed=snapshot.providers?.find(p=>p.id===provider.id)?.models?.find(row=>row.id===model.id)
      if(!committed||!changesPersisted(committed,changes)||!supplementalPersisted(committed,profileChanges))throw new Error(tr('adaptive.save_error'))
      // Apply the verified GET snapshot locally before leaving edit mode; no
      // second status request is needed to clear dirty state or update the button.
      await onSaved(committed)
      notifyCrewModeChanged('models')
      adoptDraft(committed);changeMode('auto')
      setFeedback({error:false,message:tr('adaptive.saved')})
      return true
    }catch(error){setFeedback({error:true,message:error.status===404?tr('adaptive.save_route_missing'):(error.message||tr('adaptive.save_error'))});return false}
    finally{setBusy(false)}
  }
  const resetAll=async()=>{
    if(busy||(!Object.keys(records.fields||{}).length&&!Object.keys(model.profile_notes?.fields||{}).length))return
    if(!window.confirm(tr('adaptive.reset_confirm')))return
    setBusy(true);setFeedback(null);setMoreOpen(false)
    const resetChanges=Object.keys(records.fields||{}).filter(field=>fields.some(row=>row[0]===field))
      .map(field=>({field,mode:'auto'}))
    const profileReset=Object.keys(model.profile_notes?.fields||{}).map(field=>({field,mode:'auto'}))
    try{
      const path=`/providers/${encodeURIComponent(provider.id)}/model-capabilities`
      await api(path,{method:'PUT',body:JSON.stringify({model_id:model.id,changes:resetChanges,profile_changes:profileReset,
        ...(model.edit_revision?{expected_revision:model.edit_revision}:{})})})
      const snapshot=await api('/providers')
      const committed=snapshot.providers?.find(p=>p.id===provider.id)?.models?.find(row=>row.id===model.id)
      if(!committed||!changesPersisted(committed,resetChanges)||!supplementalPersisted(committed,profileReset))throw new Error(tr('adaptive.save_error'))
      await onSaved(committed);notifyCrewModeChanged('models')
      adoptDraft(committed);changeMode('auto')
      setFeedback({error:false,message:tr('adaptive.reset_done')})
    }catch(error){setFeedback({error:true,message:error.message||tr('adaptive.save_error')})}
    finally{setBusy(false)}
  }
  const copyModelInfo=async()=>{
    setMoreOpen(false)
    const snapshot={provider_id:provider.id,provider_name:provider.name,
      model_id:model.id,capabilities:model.capabilities_preview||model.capabilities,
      task_types:model.task_types_preview||model.task_types,
      manual_status:records.status||'none',profile_notes:model.profile_notes||{}}
    try{await navigator.clipboard.writeText(JSON.stringify(snapshot,null,2))
      setFeedback({error:false,message:tr('adaptive.copied')})}
    catch{setFeedback({error:true,message:tr('adaptive.copy_failed')})}
  }
  const taskCheckboxes=(items,selected,edited,field)=>h('div',{className:'ka-cap-check-grid'},
    ...items.map(item=>h('label',{className:'ka-cap-choice',key:item},
      h('input',{type:'checkbox',checked:selected.includes(item),disabled:busy||!edited,
        onChange:event=>{
          const next=event.target.checked?[...selected.filter(x=>x!=='unknown'),item]:selected.filter(x=>x!==item)
          changeField(field,{value:next})
        }}),tr('adaptive.option.'+item))))
  const taskList=(field,value,edited)=>{
    const selected=Array.isArray(value)?value:[]
    return h('div',{className:'ka-cap-list-editor'},
      h('div',{className:'ka-cap-section-caption'},tr('adaptive.basic_tasks')),
      taskCheckboxes(basicTasks,selected,edited,field),
      h(CapDetail,{label:tr('adaptive.more_specialized'),className:'ka-cap-special'},
        ...SPECIAL_TASK_GROUPS.map(([group,items])=>h('div',{className:'ka-cap-subgroup',key:group},
          h('div',{className:'ka-cap-section-caption'},tr('adaptive.task_group.'+group)),
          taskCheckboxes(items.filter(item=>visibleTasks.includes(item)),selected,edited,field))),
        h(CapDetail,{label:tr('adaptive.other_legacy_tasks')},taskCheckboxes(legacyTasks,selected,edited,field))
      )
    )
  }
  const modalityList=(field,value,edited)=>{
    const selected=Array.isArray(value)?value:[]
    return h('div',{className:'ka-cap-list-editor'},
      taskCheckboxes(commonModalities,selected,edited,field),
      h(CapDetail,{label:tr('adaptive.special_modalities')},taskCheckboxes(advancedModalities,selected,edited,field))
    )
  }
  const referenceValue=(field,value)=>{
    const missing=value==null||value===''||value==='unknown'||(Array.isArray(value)&&!value.some(x=>x!=='unknown'))
    const ref=reference?.fields?.[field]
    return viewMode!=='manual'&&missing&&ref!=null?{value:ref,used:true}:{value,used:false}
  }
  const referenceLabel=()=>tr(reference?.source==='public-snapshot'?'adaptive.metadata_snapshot':'adaptive.metadata_reference')
  const refLabel=()=>h('small',{className:'ka-cap-source'},referenceLabel())
  const fieldRow=([field,type,options])=>{
    const state=edits[field],saved=Object.hasOwn(records.fields||{},field)
    const status=fieldStatus[field]
    const edited=viewMode==='manual'
    const resolved=referenceValue(field,edited?state.value:declaredValue(model,field))
    const value=resolved.value
    const showValue=type==='boolean'?(value==='true'?true:value==='false'?false:value):value
    let fieldValue
    if(field==='task_types'){
      fieldValue=taskList(field,value,edited)
    }else if(field==='input_modalities'||field==='output_modalities'){
      fieldValue=modalityList(field,value,edited)
    }else if(!edited){
      fieldValue=h('span',null,readable(showValue,tr))
    }else if(type==='list'){
      const selected=Array.isArray(state.value)?state.value:[]
      fieldValue=h('details',{className:'ka-cap-options-detail',key:field},
        h('summary',null,h(CapTriangle),selected.length?selected.map(v=>tr('adaptive.option.'+v)).join(' · '):tr('adaptive.select_options')) ,
        h('div',{className:'ka-cap-options'},...options.map(item=>h('label',{className:'ka-cap-choice',key:item},
          h('input',{type:'checkbox',checked:selected.includes(item),disabled:busy,
            onChange:event=>{
              let next=event.target.checked?[...selected.filter(x=>x!=='unknown'),item]:selected.filter(x=>x!==item)
              if(item==='unknown'&&event.target.checked)next=['unknown']
              changeField(field,{value:next})
            }}),tr('adaptive.option.'+item)
        )))
      )
    }else if(type==='positive'){
      fieldValue=h('input',{className:'ka-input',type:'number',min:1,max:4294967295,step:1,
        value:state.value,disabled:busy,'aria-label':tr('adaptive.field.'+field),
        onChange:event=>changeField(field,{value:event.target.value})})
    }else{
      fieldValue=h(KSelect,{value:state.value,disabled:busy,ariaLabel:tr('adaptive.field.'+field),
        onChange:value=>value==='unknown'?changeField(field,{mode:'auto',value:original[field].value}):changeField(field,{value}),options:[
          {value:'unknown',label:tr('adaptive.unknown')},
          {value:'true',label:tr('adaptive.supported')},
          {value:'false',label:tr('adaptive.unsupported')}
        ]})
    }
    return h('div',{className:'ka-cap-field',key:field},
      h('div',{className:'ka-cap-field-meta'},h('div',{className:'ka-cap-field-name'},tr('adaptive.field.'+field),
        saved&&status==='stale'?h('span',{className:'ka-chip warn'},tr('adaptive.stale')):null),resolved.used?refLabel():null),
      h('div',{className:'ka-cap-field-value'},fieldValue,
        edited&&saved&&status==='stale'?h('button',{className:'ka-btn ghost small',disabled:busy,
          title:tr('adaptive.reconfirm'),onClick:()=>changeField(field,{mode:'manual',reconfirm:true})},'↻'):null,
        edited&&saved?h('button',{className:'ka-btn ghost small',disabled:busy,
          title:tr('adaptive.restore'),onClick:()=>changeField(field,{mode:'auto',value:original[field].value})},'↶'):null)
    )
  }
  const section=(title,fields,subtitle='')=>h('section',{className:'ka-cap-group',key:title},
    h('h3',{className:'ka-cap-group-title'},title),
    subtitle?h('p',{className:'ka-cap-explanation'},subtitle):null,
    ...fields.map(field=>fieldRow(fields.find(row=>row[0]===field))))
  const supplementalRows=group=>PROFILE_GROUPS.find(row=>row[0]===group)?.[1].map(([field,type,label])=>{
    const saved=model.profile_notes||{},status=saved.field_status?.[field]
    const active=status==='active',resolved=referenceValue(field,active?saved.fields?.[field]:undefined),value=resolved.value
    const edited=viewMode==='manual',state=supplemental[field]
    const update=(value,mode='manual')=>setSupplemental(prev=>({...prev,[field]:{mode,value}}))
    let shown
    if(!edited){
      shown=h('span',null,value===undefined?'—':type==='bool'?(value?tr('adaptive.supported'):tr('adaptive.unsupported')):String(value))
    }else if(type==='bool'||type==='api'||type==='status'||type==='speech'||type==='video'||type==='asr'||type==='media'){
      const entries=type==='bool'?[["",tr('adaptive.unknown')],['true',tr('provider.manage.declared_supported')],['false',tr('provider.manage.declared_unsupported')]]:
        [["","—"],...(vocabulary?.profile_values?.[field]||PROFILE_VALUE_FALLBACK[field]||[]).map(v=>[v,v])]
      shown=h(KSelect,{value:state.value,disabled:busy,ariaLabel:tOptional('model_v5.field.'+field,label),onChange:v=>update(v,v===''?'auto':'manual'),
        options:entries.map(([value,label])=>({value,label}))})
    }else{
      shown=h('input',{className:'ka-input',type:type==='int'?'number':type==='date'?'date':'text',
        value:state.value,disabled:busy,'aria-label':tOptional('model_v5.field.'+field,label),placeholder:'—',
        onChange:e=>update(e.target.value,e.target.value===''?'auto':'manual')})
    }
    return h('div',{className:'ka-cap-field',key:field},
      h('div',{className:'ka-cap-field-meta'},h('div',{className:'ka-cap-field-name'},tOptional('model_v5.field.'+field,label)),
        status==='stale'?h('div',{className:'ka-cap-source'},tr('provider.manage.stale_declaration')):null,resolved.used?refLabel():null),
      h('div',{className:'ka-cap-field-value'},shown))
  })||[]
  const overviewValue=field=>{
    const resolved=referenceValue(field,declaredValue(model,field)),raw=resolved.value
    if(field==='task_types'){
      const vals=Array.isArray(raw)?raw.filter(x=>x!=='unknown'):[]
      return vals.map(x=>tOptional('adaptive.option.'+x,x)).join(' / ')||'—'
    }
    if(field==='input_modalities'||field==='output_modalities'){
      return (Array.isArray(raw)?raw:[]).filter(x=>x!=='unknown').map(labelModality).join(' / ')||'—'
    }
    if(field==='tool_use'||field==='reasoning_supported'){
      return raw===true?tr('adaptive.supported'):raw===false?tr('adaptive.unsupported'):'—'
    }
    if(field==='context_window'||field==='max_output_tokens')return Number(raw)>0?humanSize(raw)+(resolved.used?' · '+tr('adaptive.metadata_short'):''):'—'
    return readable(raw,tr)
  }
  const overviewFields=[
    ['task_types','model_v4.overview.task'],['input_modalities','model_v4.overview.input'],
    ['output_modalities','model_v4.overview.output'],['tool_use','model_v4.overview.tools'],
    ['reasoning_supported','model_v4.overview.reasoning'],['context_window','model_v4.overview.context'],
    ['max_output_tokens','model_v4.overview.max_output']
  ]
  const detailGroup=(label,content)=>h(CapDetail,{label:tOptional(label,label),
    key:label,className:'ka-cap-v4-section'},...content)
  const overviewHeader=h(Fragment,null,
        h('section',{className:'ka-cap-v4-overview'},
          h('h3',{className:'ka-cap-group-title'},tr('model_v4.overview')),
          h('div',{className:'ka-cap-v4-overview-grid'},...(embedded?overviewFields.filter(([field])=>['context_window','max_output_tokens'].includes(field)):overviewFields).map(([field,key])=>
            h('div',{className:'ka-cap-v4-stat',key:field},
              h('span',null,tr(key)),h('strong',null,overviewValue(field))))),
        ),
        reference?h('div',{className:'ka-cap-source'},referenceLabel()):referenceState==='loading'?h('div',{className:'ka-cap-source',role:'status'},tr('adaptive.metadata_loading')):['unavailable','ready'].includes(referenceState)?h('div',{className:'ka-cap-source'},tr('adaptive.metadata_unavailable')):null,
        h('h3',{className:'ka-cap-group-title ka-cap-v4-heading'},tr('model_v4.details'))
  )
  const panel=h('aside',{className:embedded?'ka-cap-drawer ka-cap-inline':'ka-cap-drawer',
      role:embedded?'region':'dialog',...(embedded?{}:{'aria-modal':'true'}),
      'aria-label':tr('adaptive.editor_title'),ref:drawerRef,tabIndex:-1},
      h('div',{className:embedded?'ka-cap-drawer-head ka-cap-compact-head':'ka-cap-drawer-head'},
        h('div',{className:'ka-cap-drawer-headline'},h('h2',null,embedded?(modelDisplayName(model)):tr('adaptive.editor_title')),
          // Inline capability settings are permanently visible beside the directory.
          // Only the optional modal editor has a close button.
          embedded?null:h('button',{className:'ka-icon-btn ka-cap-close',type:'button',onClick:close,
            'aria-label':tr('ui.close_drawer'),title:tr('ui.close_drawer')},
            h('svg',{viewBox:'0 0 24 24',width:17,height:17,fill:'none',stroke:'currentColor',
              strokeWidth:1.8,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},
              h('path',{d:'M6 6l12 12M18 6L6 18'})))),
        h('div',{className:'ka-cap-identity'},
          embedded?null:h('div',{className:'ka-cap-model-info'},
            nameEditing?
              h('div',{className:'ka-model-rename'},
                h('input',{className:'ka-input ka-model-rename-input',autoFocus:true,maxLength:80,value:nameValue,
                  placeholder:model.provider_name||model.name||model.id,disabled:nameBusy,
                  onChange:e=>setNameValue(e.target.value),
                  onKeyDown:e=>{if(isTextComposing(e))return;if(e.key==='Enter'){e.preventDefault();saveName(nameValue)}else if(e.key==='Escape'){setNameEditing(false)}}}),
                h('button',{className:'ka-icon-btn ka-rename-ok',title:'OK',disabled:nameBusy,onClick:()=>saveName(nameValue)},
                  h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M20 6 9 17l-5-5'}))),
                model.display_name?h('button',{className:'ka-icon-btn',title:tr('model_rename.clear')||'恢复原名',disabled:nameBusy,onClick:()=>saveName('')},
                  h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M3 12a9 9 0 1 0 9-9 9 9 0 0 0-6.7 3'}),h('path',{d:'M3 3v5h5'}))):null,
                h('button',{className:'ka-icon-btn',title:tr('ui.6c14bd7f6f9e')||'取消',disabled:nameBusy,onClick:()=>setNameEditing(false)},
                  h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M18 6 6 18'}),h('path',{d:'M6 6l12 12'})))
              ):
              h('div',{className:'ka-model-name-wrap'},
                h('div',{className:'ka-model-card-name'},modelDisplayName(model)),
                h('button',{className:'ka-icon-btn ka-rename-pencil ka-rename-pencil-static',title:tr('model_rename.edit')||'改名',
                  onClick:()=>{setNameValue(model.display_name||'');setNameEditing(true)}},
                  h('svg',{viewBox:'0 0 24 24',width:14,height:14,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M12 20h9'}),h('path',{d:'M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z'})))),
            model.display_name?h('div',{className:'ka-model-card-id'},`${tr('model_rename.origin')} · ${model.provider_name||model.name||model.id}`):null,
            h('div',{className:'ka-model-card-id'},provider.name||provider.id),
            h('div',{className:'ka-model-card-id'},tr('adaptive.wire_id')+': '+model.id)),
          h('div',{className:'ka-cap-actions'},
            h('button',{className:`ka-btn ${viewMode==='manual'?'on':''}`,disabled:busy,
              'aria-pressed':viewMode==='manual',onClick:()=>switchMode(viewMode==='manual'?'auto':'manual')},
              tr('adaptive.manual')),
            h('button',{className:'ka-btn primary',disabled:busy||!dirtyCount||viewMode!=='manual',onClick:save},
              busy?tr('adaptive.saving'):tr('adaptive.save_all')),
            h('div',{className:'ka-cap-more'},
              h('button',{className:'ka-btn small',disabled:busy,'aria-expanded':moreOpen,
                'aria-label':tr('adaptive.more_actions'),title:tr('adaptive.more_actions'),onClick:()=>setMoreOpen(x=>!x)},
                h('svg',{viewBox:'0 0 24 24',width:16,height:16,fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('rect',{x:8,y:3,width:12,height:15,rx:3}),h('path',{d:'M16 18v1a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V9a3 3 0 0 1 3-3h1'}))),
              moreOpen?h('div',{className:'ka-cap-more-menu'},
                h('button',{onClick:copyModelInfo},tr('adaptive.copy_model')),
                h('button',{className:'danger',disabled:!Object.keys(records.fields||{}).length&&!Object.keys(model.profile_notes?.fields||{}).length,onClick:resetAll},tr('adaptive.reset_manual'))
              ):null)
          )
        ),
        feedback?h('div',{className:`ka-cap-feedback ${feedback.error?'error':'success'}`,role:'status'},feedback.message):null,
        dirtyCount?h('div',{className:'ka-cap-explanation ka-cap-unsaved'},tr('adaptive.unsaved_count',{v0:dirtyCount})):null
      ),
      embedded?h('div',{className:'ka-cap-fixed-overview'},overviewHeader):null,
      h('div',{className:'ka-cap-drawer-content',ref:contentRef},
        // Six read-only diagnostic groups are backend-only. Keep the concise
        // JSON capability overview and editable fields; no execution evidence
        // request is triggered merely by opening this drawer.
        embedded?null:overviewHeader,
        detailGroup('model_v4.tasks',[fieldRow(fields.find(x=>x[0]==='task_types'))]),
        detailGroup('model_v4.modalities',[
          fieldRow(fields.find(x=>x[0]==='input_modalities')),
          fieldRow(fields.find(x=>x[0]==='output_modalities'))
        ]),
        detailGroup('model_v4.agent',[
          fieldRow(fields.find(x=>x[0]==='tool_use')),
          ...supplementalRows('agent')
        ]),
        detailGroup('model_v5.inference',[
          fieldRow(fields.find(x=>x[0]==='reasoning_supported')),
          fieldRow(fields.find(x=>x[0]==='reasoning_can_disable')),
          fieldRow(fields.find(x=>x[0]==='effort_supported_levels')),
          fieldRow(fields.find(x=>x[0]==='effort_requires_thinking')),
          ...supplementalRows('inference')
        ]),
        detailGroup('model_v4.limits',[
          fieldRow(fields.find(x=>x[0]==='context_window')),
          fieldRow(fields.find(x=>x[0]==='max_output_tokens')),
          ...supplementalRows('limits')
        ]),
        detailGroup('model_v5.cost',supplementalRows('cost')),
        detailGroup('model_v5.compatibility',[
          ...supplementalRows('compatibility')
        ]),
        detailGroup('model_v5.lifecycle',supplementalRows('lifecycle'))

      )
  )
  const confirmation=pendingLeave?h(Modal,{title:tr('adaptive.unsaved_title'),focusTrap:true,
    onClose:()=>{if(!busy)setPendingLeave(null)},
    actions:h('div',{className:'ka-cap-confirm-actions'},
      h('button',{className:'ka-btn',disabled:busy,onClick:()=>setPendingLeave(null)},tr('adaptive.keep_editing')),
      h('button',{className:'ka-btn danger',disabled:busy,onClick:()=>{
        const action=pendingLeave;setPendingLeave(null);adoptDraft(model);changeMode('auto');setFeedback(null);action()
      }},tr('adaptive.discard_action')),
      h('button',{className:'ka-btn primary',disabled:busy,onClick:async()=>{
        const action=pendingLeave
        const saved=await save();setPendingLeave(null)
        if(saved)action()
      }},busy?tr('adaptive.saving'):tr('adaptive.save_all')))},tr('adaptive.unsaved_prompt')):null
  const wrapped=embedded?panel:h('div',{className:'ka-cap-overlay',
    onClick:event=>{if(event.target===event.currentTarget)close()}},panel)
  return h(Fragment,null,wrapped,confirmation)
}

function ModelsPage({providers,onReload,onThinkingSaved=()=>{},onCapabilitySaved,leaveGuard,focusProvider='all',focusModel=null,vocabulary=null,onOpenProvider=()=>{}}){
  const metadataSignature=JSON.stringify(providers.filter(p=>p.official_endpoint).map(p=>[p.id,p.base_url,p.connection_revision||'',(p.models||[]).map(m=>m.id)]))
  const [metadata,setMetadata]=useState(()=>warmReads.value('modelMetadata')||null)
  const [metadataState,setMetadataState]=useState('idle')
  useEffect(()=>{
    if(metadataSignature==='[]')return
    let live=true
    const cached=warmReads.value('modelMetadata')
    if(cached?.signature===metadataSignature&&warmReads.fresh('modelMetadata',1800000)){
      setMetadata(cached);setMetadataState(cached.catalogue_available?'ready':'unavailable');return
    }
    if(modelMetadataState.signature!==metadataSignature){modelMetadataState.signature=metadataSignature;warmReads.invalidate('modelMetadata',false)}
    setMetadataState('loading')
    warmReads.read('modelMetadata',async()=>({...await api('/providers?model_metadata=1'),signature:metadataSignature})).then(result=>{
      if(live){setMetadata(result);setMetadataState(result.catalogue_available?'ready':'unavailable')}
    }).catch(()=>{if(live)setMetadataState('unavailable')})
    return()=>{live=false}
  },[metadataSignature])
  const referenceIndex=useMemo(()=>new Map((metadata?.references||[]).map(r=>[JSON.stringify([r.provider_id,r.base_url,r.connection_revision,r.model_id]),r])),[metadata])
  const referenceFor=(provider,model)=>referenceIndex.get(JSON.stringify([provider.id,provider.base_url,provider.connection_revision||'',model.id]))||null
  const [providerId,setProviderId]=useState(focusProvider)
  const [editing,setEditing]=useState(()=>focusModel?{providerId:focusModel.providerId,modelId:focusModel.modelId}:null)
  const leaveDetail=action=>{if(leaveGuard?.current)leaveGuard.current(action);else action()}
  useEffect(()=>{
    if(!focusModel)return
    if(editing?.providerId===focusModel.providerId&&editing?.modelId===focusModel.modelId)return
    leaveDetail(()=>{setProviderId(focusModel.providerId);setEditing({providerId:focusModel.providerId,modelId:focusModel.modelId})})
  },[focusModel?.providerId,focusModel?.modelId])
  const [query,setQuery]=useState('')
  const [busyKey,setBusyKey]=useState('')
  const [thinkingOverrides,setThinkingOverrides]=useState({})
  const [thinkingPending,setThinkingPending]=useState({})
  const [thinkingError,setThinkingError]=useState('')
  const thinkingQueueRef=useRef(null)
  if(!thinkingQueueRef.current)thinkingQueueRef.current=createThinkingWriteQueue({
    write:async(key,mode)=>{
      const [providerId,modelId]=JSON.parse(key)
      const result=await api(`/providers/${encodeURIComponent(providerId)}/model-thinking`,
        {method:'PUT',body:JSON.stringify({model_id:modelId,mode})})
      confirmedThinkingPreference(result?.provider,providerId,modelId,mode)
      return result
    },
    preview:(key,mode)=>{
      setThinkingOverrides(previous=>({...previous,[key]:mode}))
      setThinkingPending(previous=>({...previous,[key]:true}))
      setThinkingError('')
    },
    confirmed:(key,mode,result)=>{
      const [providerId,modelId]=JSON.parse(key)
      // Patch exactly one server-confirmed field. A full /status refresh can be
      // slow on Windows and must not hold this three-way control hostage.
      onThinkingSaved(providerId,modelId,result.provider)
      notifyCrewModeChanged('models')
    },
    committed:key=>setThinkingOverrides(previous=>{
      const next={...previous};delete next[key];return next
    }),
    failed:(key,error)=>{
      setThinkingOverrides(previous=>{const next={...previous};delete next[key];return next})
      setThinkingError(error?.message||String(error))
    },
    settled:key=>setThinkingPending(previous=>{const next={...previous};delete next[key];return next})
  })
  const [renaming,setRenaming]=useState(null)
  // Local provider-scoped ordering is authoritative during asynchronous saves.
  // A periodic /status read cannot visually undo a pending optimistic drag.
  const [orderOverrides,setOrderOverrides]=useState({})
  const [orderError,setOrderError]=useState('')
  const orderQueue=useRef(null)
  if(!orderQueue.current)orderQueue.current=createModelOrderQueue(
    async(provider,ids,expected)=>{
      const result=await api(`/providers/${encodeURIComponent(provider)}/models-reorder`,
        {method:'PUT',body:JSON.stringify({model_ids:ids,expected_model_ids:expected})})
      // The Crew picker must only refresh after backend persistence, never on
      // an optimistic order that a separate host surface cannot read yet.
      notifyCrewModeChanged('models')
      return result
    },
    (provider,ids)=>setOrderOverrides(old=>({...old,[provider]:ids})),
    (_provider,cause)=>setOrderError(cause?.message||String(cause))
  )
  const shownProviders=useMemo(()=>(providers||[]).map(provider=>({
    ...provider,models:orderedProviderModels(provider,orderOverrides)
  })),[providers,orderOverrides])
  const [nameDraft,setNameDraft]=useState('')
  // Rebuild translated labels on every render, including locale hot switches.
  const jsonGroups=currentCapabilityJsonGroups(vocabulary)

  const rows=useMemo(()=>{
    const q=query.trim().toLowerCase(),out=[]
    for(const p of shownProviders){
      if(providerId!=='all'&&p.id!==providerId)continue
      for(const m of p.models||[]){
        // Match the capabilities displayed on model cards. User-declared
        // values remain unverified and never enter the runtime router.
        const cap=m.capabilities_preview||m.capabilities||{}
        if(m.hidden)continue // Supplier page owns restoring hidden models.
        if(q&&!`${modelDisplayName(m)} ${m.name||''} ${m.id||''}`.toLowerCase().includes(q))continue
        out.push({provider:p,model:m,key:modelSelectionKey(p.id,m.id)})
      }
    }
    return out
  },[shownProviders,providerId,query])


  const activeRow=rows.find(row=>row.provider.id===editing?.providerId&&row.model.id===editing?.modelId)||rows[0]
  // Keep the initial selection stable across model reordering and background refreshes.
  useEffect(()=>{
    if(activeRow&&(editing?.providerId!==activeRow.provider.id||editing?.modelId!==activeRow.model.id))
      setEditing({providerId:activeRow.provider.id,modelId:activeRow.model.id})
  },[activeRow?.provider.id,activeRow?.model.id,editing?.providerId,editing?.modelId])
  const changeQuery=value=>{
    const q=value.trim().toLowerCase(),m=activeRow?.model
    if(!m||!q||`${modelDisplayName(m)} ${m.name||''} ${m.id||''}`.toLowerCase().includes(q))setQuery(value)
    else leaveDetail(()=>setQuery(value))
  }
  const changeProvider=value=>{
    if(value==='all'||!activeRow||activeRow.provider.id===value)setProviderId(value)
    else leaveDetail(()=>setProviderId(value))
  }
  const groups=useMemo(()=>{
    const map=new Map()
    for(const row of rows){
      if(!map.has(row.provider.id))map.set(row.provider.id,{provider:row.provider,rows:[]})
      map.get(row.provider.id).rows.push(row)
    }
    return [...map.values()]
  },[rows])

  const setThinking=(row,mode)=>{
    if(!row||busyKey===row.key)return
    // A model-specific queue accepts rapid changes and isolates unrelated rows.
    // The durable server result, not this preview, is the execution authority.
    thinkingQueueRef.current.choose(JSON.stringify([row.provider.id,row.model.id]),mode)
  }

  // A user-set display name is written to the shared provider config, so the
  // Supplier page edits the same value both ways. Editing never touches the
  // model id or wire target. Empty clears it back to the provider name.
  const saveDisplayName=async(row,value)=>{
    if(!row)return
    setBusyKey(row.key)
    try{
      await api(`/providers/${encodeURIComponent(row.provider.id)}/model-display-name`,{method:'PUT',body:JSON.stringify({model_id:row.model.id,display_name:(value||'').trim()})})
      setRenaming(null);setNameDraft('')
      await onReload()
      notifyCrewModeChanged('models')
    }catch(e){alert(e.message)}finally{setBusyKey('')}
  }
  const [selectedKeys,setSelectedKeys]=useState([])
  const [importReview,setImportReview]=useState(null)
  const [researchExpanded,setResearchExpanded]=useState(null)
  const [importBusy,setImportBusy]=useState(false)
  const importDialogRef=useRef(null)
  const importBusyRef=useRef(false)
  importBusyRef.current=importBusy
  useEffect(()=>{
    if(!importReview)return
    const previous=document.activeElement
    const dialog=importDialogRef.current
    dialog?.querySelector('.ka-model-import-footer button')?.focus()
    const onKey=event=>{
      if(isTextComposing(event))return
      if(event.key==='Escape'){
        if(importBusyRef.current)return
        event.preventDefault();event.stopPropagation();setImportReview(null)
      }else if(event.key==='Tab')trapDialogTab(event,dialog)
    }
    document.addEventListener('keydown',onKey,true)
    return()=>{
      document.removeEventListener('keydown',onKey,true)
      if(previous?.isConnected)previous.focus?.()
    }
  },[Boolean(importReview)])

  const [draggingKey,setDraggingKey]=useState('')
  const [dropHint,setDropHint]=useState(null)
  // During a drag, move the affected neighbours into their preview positions.
  // The source follows the pointer separately, without rewriting backend order.
  const dragPreview=useMemo(()=>{
    const shifts=new Map()
    if(!draggingKey||!dropHint)return shifts
    const source=rows.find(row=>row.key===draggingKey)
    const target=rows.find(row=>row.key===dropHint.key)
    if(!source||!target||source.provider.id!==target.provider.id)return shifts
    // Preview only rows actually visible after the current filters. Hidden
    // models still retain their original IDs in the saved backend ordering.
    const original=rows.filter(row=>row.provider.id===source.provider.id).map(row=>row.model.id)
    const preview=reorderModelIds(original,source.model.id,target.model.id,dropHint.after)
    if(!preview)return shifts
    const previewPositions=new Map(preview.map((id,index)=>[id,index]))
    original.forEach((id,index)=>{
      if(id===source.model.id)return
      const offset=previewPositions.get(id)-index
      if(offset)shifts.set(modelSelectionKey(source.provider.id,id),offset)
    })
    return shifts
  },[rows,draggingKey,dropHint])
  const fileInput=useRef(null)
  const dragRef=useRef(null)
  const suppressClick=useRef('')
  // Selection is independent of the current search/provider/task filters. A
  // previously selected model must not silently disappear from a bulk export.
  // The key uses the exact (provider ID, model ID) pair, not display names.
  const selectedRows=useMemo(()=>resolveSelectedModelRows(providers,selectedKeys),[providers,selectedKeys])
  const toggleSelected=key=>setSelectedKeys(previous=>previous.includes(key)?
    previous.filter(item=>item!==key):[...previous,key])
  const placeModel=(source,target,after)=>{
    if(!source||!target||source.provider.id!==target.provider.id)return
    const provider=shownProviders.find(p=>p.id===source.provider.id)
    if(!provider)return
    const ids=(provider.models||[]).map(m=>m.id)
    const visible=rows.filter(row=>row.provider.id===provider.id).map(row=>row.model.id)
    const next=reorderVisibleModelIds(ids,visible,source.model.id,target.model.id,after)
    if(!next)return
    setOrderError('')
    orderQueue.current.enqueue(provider.id,ids,next)
    // No full provider reload; the queue publishes to Crew after saving.
  }
  const scrollTarget=node=>{
    for(let element=node?.parentElement;element;element=element.parentElement){
      const style=getComputedStyle(element)
      if(/auto|scroll/.test(style.overflowY)&&element.scrollHeight>element.clientHeight+2)return element
    }
    return document.scrollingElement||document.documentElement
  }
  const dragScrollTop=state=>state.scroll===document.scrollingElement||state.scroll===document.documentElement?
    (window.scrollY||state.scroll.scrollTop):state.scroll.scrollTop
  const dragViewport=state=>state.scroll===document.scrollingElement||state.scroll===document.documentElement?
    {top:0,bottom:window.innerHeight}:state.scroll.getBoundingClientRect()
  const stopDrag=()=>{
    const state=dragRef.current
    if(state?.timer)clearTimeout(state.timer)
    if(state?.frame)cancelAnimationFrame(state.frame)
    state?.surface?.classList.remove('ka-model-holding','ka-model-dragging')
    state?.surface?.style.removeProperty('--ka-drag-y')
    state?.surface?.style.removeProperty('--ka-drag-x')
    state?.table?.style.removeProperty('--ka-drag-row-height')
    dragRef.current=null;setDraggingKey('');setDropHint(null)
    return state
  }
  useEffect(()=>()=>{
    const state=dragRef.current
    if(state?.timer)clearTimeout(state.timer)
    if(state?.frame)cancelAnimationFrame(state.frame)
    state?.surface?.classList.remove('ka-model-holding','ka-model-dragging')
    state?.surface?.style.removeProperty('--ka-drag-y')
    state?.surface?.style.removeProperty('--ka-drag-x')
  },[])
  const updateDragFrame=state=>{
    if(dragRef.current!==state||!state.active)return
    const scroll=dragScrollTop(state)
    const scrollDiff=scroll-state.scrollStart
    const dx=Math.max(-9,Math.min(9,(state.cx-state.x)*.2))
    state.surface.style.setProperty('--ka-drag-y',`${state.cy-state.y+scrollDiff}px`)
    state.surface.style.setProperty('--ka-drag-x',`${dx}px`)
    // Cache row geometry at pickup; scroll offsets never rely on animated
    // getBoundingClientRect() values, so neighbour transitions cannot jitter.
    const offset=state.scrollStart-scroll
    const closest=state.layout.reduce((best,entry)=>{
      const mid=entry.top+offset+entry.height/2
      const distance=Math.abs(state.cy-mid)
      return !best||distance<best.distance?{entry,distance}:best
    },null)?.entry
    const target=state.providerRows.find(row=>row.key===closest?.key)
    if(!target||target.key===state.row.key){
      state.target=null
      if(state.hintKey){state.hintKey='';setDropHint(null)}
    }else{
      const after=state.cy>closest.top+offset+closest.height/2
      const hintKey=`${target.key}:${after}`
      state.target=target;state.after=after
      if(state.hintKey!==hintKey){state.hintKey=hintKey;setDropHint({key:target.key,after})}
    }
  }
  const animateDrag=state=>{
    state.frame=null
    if(dragRef.current!==state||!state.active)return
    const bounds=state.viewport
    const velocity=edgeScrollVelocity(state.cy,bounds.top,bounds.bottom)
    const now=performance.now()
    const dt=Math.min(40,Math.max(0,now-(state.lastFrame||now)))
    state.lastFrame=now
    const previous=dragScrollTop(state)
    if(velocity){
      state.scroll.scrollTop+=velocity*dt/1000
      // In WebView some root scrollers need the Window scroll API.
      if(state.scroll===document.documentElement&&dragScrollTop(state)===previous)
        window.scrollBy(0,velocity*dt/1000)
    }
    updateDragFrame(state)
    // Only keep ticking if scrolling is actually progressing. Ordinary pointer
    // movement schedules on demand, avoiding an idle 60-fps layout workload.
    if(velocity&&dragScrollTop(state)!==previous)
      state.frame=requestAnimationFrame(()=>animateDrag(state))
  }
  const startRowHold=(event,row)=>{
    if(event.button!==0||busyKey||importBusy||
      event.target.closest('input,select,textarea,.ka-rename-pencil,.ka-model-v4-thinking,.ka-rename-ok,.ka-icon-btn'))return
    stopDrag()
    const surface=event.currentTarget
    const table=surface.closest('.ka-model-v4-table')
    const state={row,pointerId:event.pointerId,x:event.clientX,y:event.clientY,
      cx:event.clientX,cy:event.clientY,active:false,target:null,after:false,timer:null,
      surface,table,layout:[],frame:null,providerRows:[]}
    dragRef.current=state
    surface.classList.add('ka-model-holding')
    state.timer=setTimeout(()=>{
      if(dragRef.current!==state)return
      state.active=true
      try{surface.setPointerCapture?.(state.pointerId)}catch(_){stopDrag();return}
      surface.classList.remove('ka-model-holding')
      surface.classList.add('ka-model-dragging')
      if(table){
        state.scroll=scrollTarget(table)
        state.scrollStart=dragScrollTop(state)
        state.viewport=dragViewport(state)
        state.providerRows=rows.filter(item=>item.provider.id===row.provider.id)
        const providerKeys=new Set(state.providerRows.map(item=>item.key))
        state.layout=Array.from(table.querySelectorAll('.ka-model-v4-row'))
          .filter(node=>providerKeys.has(node.dataset.modelKey))
          .map(node=>{
            const rect=node.getBoundingClientRect()
            return {key:node.dataset.modelKey,top:rect.top,height:rect.height}
          })
        table.style.setProperty('--ka-drag-row-height',`${surface.getBoundingClientRect().height}px`)
        state.lastFrame=performance.now()
        state.frame=requestAnimationFrame(()=>animateDrag(state))
      }
      setDraggingKey(row.key)
    },400)
  }
  const moveRowHold=event=>{
    const state=dragRef.current
    if(!state||state.pointerId!==event.pointerId)return
    if(!state.active){
      if(Math.hypot(event.clientX-state.x,event.clientY-state.y)>9){
        clearTimeout(state.timer);state.timer=null
        state.surface.classList.remove('ka-model-holding')
        dragRef.current=null
      }
      return
    }
    event.preventDefault()
    state.cx=event.clientX;state.cy=event.clientY
    if(!state.frame)state.frame=requestAnimationFrame(()=>animateDrag(state))
  }
  const finishRowHold=event=>{
    const state=dragRef.current
    if(!state||state.pointerId!==event.pointerId)return
    if(state.active){state.cx=event.clientX;state.cy=event.clientY;updateDragFrame(state)}
    stopDrag()
    if(state.active){
      event.preventDefault()
      suppressClick.current=state.row.key
      setTimeout(()=>{if(suppressClick.current===state.row.key)suppressClick.current=''},0)
      if(state.target)placeModel(state.row,state.target,state.after)
    }
  }
  const cancelRowHold=()=>{stopDrag()}
  const downloadJson=(data,filename)=>{
    const blob=new Blob([JSON.stringify(data,null,2)+'\n'],{type:'application/json;charset=utf-8'})
    const uri=URL.createObjectURL(blob),a=document.createElement('a')
    a.href=uri;a.download=filename;document.body.append(a);a.click();a.remove()
    setTimeout(()=>URL.revokeObjectURL(uri),1000)
  }
  const importFieldLabel=field=>{
    for(const [,rows] of jsonGroups){
      const definition=rows.find(([name])=>name===field)
      if(definition)return definition[2]==='profile'?
        tOptional('model_v5.field.'+field,field):tr('adaptive.field.'+field)
    }
    return field
  }
  const researchGuide=(chosenRows=null)=>{
    // AI-facing JSON is English regardless of the user's UI language.
    // User-configured model names/IDs and current values remain byte-for-byte unchanged.
    const labels={},optionLabels={}
    for(const [,fields] of jsonGroups){
      for(const [field,type,scope,options] of fields){
        const key=scope==='profile'?'model_v5.field.'+field:'adaptive.field.'+field
        labels[field]=EN_MESSAGES[key]||field
        for(const option of options||[])optionLabels[option]=EN_MESSAGES['adaptive.option.'+option]||option
      }
    }
    const availableModels=(chosenRows||providers.flatMap(provider=>(provider.models||[])
      .filter(model=>!model.hidden).map(model=>({provider,model})))).map(({provider,model})=>({
        provider_id:provider.id,model_id:model.id,provider_name:provider.name,
        model_name:modelDisplayName(model)}))
    return capabilityAiGuide(jsonGroups,{locale:'en',labels,optionLabels,availableModels})
  }
  const downloadTemplate=()=>{
    const exportRows=resolveExportModelRows(providers,[])
    if(exportRows.length>200){alert(tr('model_json.selection_limit'));return}
    downloadJson(capabilityResearchTemplate(jsonGroups,exportRows,researchGuide(exportRows)),
      'Kiro-BYO-model-capabilities-template.json')
  }
  const exportSelected=async()=>{
    if(!selectedRows.length)return
    if(selectedRows.length>200){alert(tr('model_json.selection_limit'));return}
    try{
      downloadJson(capabilityResearchTemplate(jsonGroups,selectedRows,researchGuide(selectedRows)),
        `Kiro-BYO-model-capabilities-${selectedRows.length}.json`)
    }catch(e){alert(e.message)}
  }
  const importFile=async event=>{
    const file=event.target.files?.[0]
    event.target.value=''
    if(!file)return
    if(!/\.json$/i.test(file.name)||file.size>2*1024*1024){alert(tr('model_json.invalid_file'));return}
    try{
      const text=await file.text()
      const parsed=JSON.parse(text.replace(/^\uFEFF/,''))
      const review=inspectCapabilityImport(parsed,jsonGroups,providers)
      setResearchExpanded(null)
      setImportReview({filename:file.name,review})
    }catch(e){
      const message=e instanceof CapabilityImportError?tr('model_json.validation.'+e.code,{v0:e.detail}):
        e instanceof SyntaxError?tr('model_json.invalid_json'):e.message
      alert(`${tr('model_json.invalid_file')} · ${message}`)
    }
  }
  const applyImport=async()=>{
    if(importBusy||!importReview)return
    const pending=importReview.review.filter(row=>row.differences.length)
    if(!pending.length){setImportReview(null);return}
    setImportBusy(true)
    let done=0,problem=''
    try{
      for(const row of pending){
        try{
          const path=`/providers/${encodeURIComponent(row.provider.id)}/model-capabilities`
          await api(path,{method:'PUT',body:JSON.stringify({model_id:row.model.id,
            changes:row.changes,profile_changes:row.profileChanges,
            ...(row.model.edit_revision?{expected_revision:row.model.edit_revision}:{})})})
          const result=await api('/providers')
          const persisted=result.providers?.find(p=>p.id===row.provider.id)?.models?.find(m=>m.id===row.model.id)
          if(!persisted||!changesPersisted(persisted,row.changes)||!supplementalPersisted(persisted,row.profileChanges))
            throw new Error(tr('adaptive.save_error'))
          done++
        }catch(e){problem=`${row.model.id}: ${e.message}`;break}
      }
      if(done){await onReload();notifyCrewModeChanged('models')}
      setImportReview(null)
      alert(problem?tr('model_json.partial',{v0:done,v1:problem}):tr('model_json.done',{v0:done}))
    }finally{setImportBusy(false)}
  }


  const modelRow=row=>{
    const tasks=(row.model.task_types_preview||row.model.task_types||[]).filter(x=>x!=='unknown')
    const cap=row.model.capabilities_preview||row.model.capabilities||{}
    const supportedTasks=tasks.map(x=>tOptional('adaptive.option.'+x,x)).join(' / ')
    const known=[tasks.length>0,Array.isArray(cap.input_modalities)&&cap.input_modalities.some(x=>x!=='unknown'),
      Array.isArray(cap.output_modalities)&&cap.output_modalities.some(x=>x!=='unknown'),
      typeof cap.tool_use==='boolean',Number(cap.context_window)>0,Number(cap.max_output_tokens)>0]
      .filter(Boolean).length
    const infoStatus=known===0?tr('model_v4.info.missing'):
      known===6?tr('model_v4.info.filled'):tr('model_v4.info.partial')
    const manual=row.model.manual_capabilities?.status||'none'
    const additionalCount=Object.values(row.model.profile_notes?.field_status||{}).filter(x=>x==='active').length
    const thinking=(row.model.capabilities_preview||row.model.capabilities)?.reasoning?.thinking||{}
    // Match the deployment-bound preview accepted by the backend; a manual
    // claim permits a request, but is not proof the upstream model obeys it.
    const thinkingSelectable=thinking.supported===true&&thinking.can_disable===true
    const thinkingDeclared=['reasoning_supported','reasoning_can_disable'].some(
      field=>row.model.manual_capabilities?.field_status?.[field]==='active')
    const open=()=>{
      if(activeRow?.key===row.key)return
      leaveDetail(()=>setEditing({providerId:row.provider.id,modelId:row.model.id}))
    }
    const keyMove=event=>{
      if(!event.altKey||!['ArrowUp','ArrowDown'].includes(event.key))return
      event.preventDefault()
      const visible=rows.filter(item=>item.provider.id===row.provider.id)
      const index=visible.findIndex(item=>item.key===row.key)
      const target=visible[index+(event.key==='ArrowUp'?-1:1)]
      if(target)placeModel(row,target,event.key==='ArrowDown')
    }
    const isRenaming=renaming===row.key
    const displayName=row.model.display_name||''
    const shownName=modelDisplayName(row.model)
    const providerName=row.model.provider_name||row.model.name||row.model.id
    const startRename=e=>{e.stopPropagation();setNameDraft(displayName);setRenaming(row.key)}
    const commitRename=()=>saveDisplayName(row,nameDraft)
    const nameCell=isRenaming?
      h('div',{className:'ka-model-rename'},
        h('input',{className:'ka-input ka-model-rename-input',autoFocus:true,value:nameDraft,maxLength:80,
          placeholder:providerName,disabled:busyKey===row.key,
          onChange:e=>setNameDraft(e.target.value),
          onKeyDown:e=>{if(isTextComposing(e))return;if(e.key==='Enter'){e.preventDefault();commitRename()}else if(e.key==='Escape'){setRenaming(null);setNameDraft('')}}}),
        h('button',{className:'ka-icon-btn ka-rename-ok',title:tr('ui.6ee4f1b5d4a0')||'OK',disabled:busyKey===row.key,onClick:commitRename},
          h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M20 6 9 17l-5-5'}))),
        displayName?h('button',{className:'ka-icon-btn',title:tr('model_rename.clear')||'恢复原名',disabled:busyKey===row.key,onClick:()=>saveDisplayName(row,'')},
          h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M3 12a9 9 0 1 0 9-9 9 9 0 0 0-6.7 3'}),h('path',{d:'M3 3v5h5'}))):null,
        h('button',{className:'ka-icon-btn',title:tr('ui.6c14bd7f6f9e')||'取消',disabled:busyKey===row.key,onClick:()=>{setRenaming(null);setNameDraft('')}},
          h('svg',{viewBox:'0 0 24 24',width:15,height:15,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M18 6 6 18'}),h('path',{d:'M6 6l12 12'})))
      ):
      h('div',{className:'ka-model-name-wrap'},
        h('button',{className:'ka-model-v4-link',title:tr('model_json.drag_hint'),onKeyDown:keyMove,onClick:()=>{if(suppressClick.current!==row.key)open()}},shownName,h('svg',{className:'ka-model-open-indicator',viewBox:'0 0 16 16',width:12,height:12,fill:'none',stroke:'currentColor',strokeWidth:1.4,'aria-hidden':true},h('path',{d:'m6 3 5 5-5 5'}))),
        h('button',{className:'ka-icon-btn ka-rename-pencil',title:tr('model_rename.edit')||'改名',onClick:startRename},
          h('svg',{viewBox:'0 0 24 24',width:14,height:14,fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M12 20h9'}),h('path',{d:'M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z'}))),
        displayName?h('span',{className:'ka-model-origin-name',title:providerName},providerName):null)
    const thinkingKey=JSON.stringify([row.provider.id,row.model.id])
    const currentThinking=thinkingOverrides[thinkingKey]??row.model.thinking_preference??'auto'
    const publicRef=referenceFor(row.provider,row.model)?.fields||{}
    const limitText=['context_window','max_output_tokens'].map(field=>{
      const value=cap[field];if(Number.isSafeInteger(value)&&value>0)return humanSize(value)
      const ref=publicRef[field];return Number.isSafeInteger(ref)&&ref>0?humanSize(ref)+' · '+tr('adaptive.metadata_short'):'—'
    }).join(' / ')
    return h('div',{className:['ka-model-v4-row',selectedKeys.includes(row.key)?'ka-model-selected':'',
      activeRow?.key===row.key?'ka-model-active':'',
      draggingKey===row.key?'ka-model-dragging':'',
      dragPreview.has(row.key)?'ka-model-drag-shift':'',
      dropHint?.key===row.key?(dropHint.after?'ka-model-drop-after':'ka-model-drop-before'):''].filter(Boolean).join(' '),
      key:row.key,'data-model-key':row.key,
      style:dragPreview.has(row.key)?{'--ka-drag-shift':String(dragPreview.get(row.key))}:undefined,
      onPointerDown:e=>startRowHold(e,row),onPointerMove:moveRowHold,
      onPointerUp:finishRowHold,onPointerCancel:cancelRowHold,onLostPointerCapture:cancelRowHold,
      onClick:event=>{if(!event.target.closest('button,input,select,textarea')&&suppressClick.current!==row.key)open()}},
      h('div',{className:'ka-model-v4-name'},
        h('input',{type:'checkbox',className:'ka-model-select',checked:selectedKeys.includes(row.key),
          'aria-label':`${tr('model_json.select')} ${shownName}`,onChange:()=>toggleSelected(row.key)}),
        h('span',{className:'ka-model-drag-grip','aria-hidden':true},
          h('svg',{viewBox:'0 0 10 16',width:10,height:16,fill:'currentColor'},
            ...[3,8,13].flatMap(y=>[3,8].map(x=>h('circle',{key:`${x}-${y}`,cx:x,cy:y,r:1.2}))))),
        nameCell),
      h('div',{className:'ka-model-v4-limits',title:tr('model_v4.context_output')},limitText),
      h('div',{className:`ka-model-v4-thinking ka-model-thinking-segment ${thinkingSelectable?'is-editable':'is-readonly'} ${thinkingPending[thinkingKey]?'is-saving':''}`,
        'aria-busy':!!thinkingPending[thinkingKey],
        title:thinkingSelectable?tr('model_v4.thinking'):tr('model_v4.thinking_unknown'),
        role:'group','aria-label':`${tr('model_v4.thinking')} ${shownName}`},
        ...['auto','on','off'].map(mode=>h('button',{key:mode,type:'button',
          className:`ka-thinking-choice ${currentThinking===mode?'on':''} ${(!thinkingSelectable&&(mode!=='auto'||currentThinking==='auto'))?'is-unavailable':''}`,
          'aria-pressed':currentThinking===mode,
          disabled:busyKey===row.key||(!thinkingSelectable&&(mode!=='auto'||currentThinking==='auto')),
          onClick:()=>setThinking(row,mode)},
          mode==='auto'?tr('ui.4afad877551a'):mode==='on'?tr('ui.b4217093bce3'):tr('ui.a3332f1c9467'))))
    )
  }
  return h('div',{className:'ka-page ka-models-v4 ka-models-quiet'},
    orderError?h('div',{className:'ka-note err',role:'alert'},tr('model_order.save_failed',{v1:orderError})):null,
    thinkingError?h('div',{className:'ka-note err',role:'alert'},thinkingError):null,
    h('div',{className:'ka-quiet-search-row ka-model-topbar'},
      h('div',{className:'ka-quiet-searchbox'},
        h('svg',{viewBox:'0 0 24 24',width:17,height:17,fill:'none',stroke:'currentColor',strokeWidth:1.8,strokeLinecap:'round','aria-hidden':true},
          h('circle',{cx:10.8,cy:10.8,r:6.4}),h('path',{d:'m16 16 4.5 4.5'})),
        h('input',{className:'ka-input ka-quiet-search',value:query,onChange:e=>changeQuery(e.target.value),
          placeholder:tr('ui.c05c7b20400b'),'aria-label':tr('ui.c05c7b20400b')})),
      h('input',{type:'file',ref:fileInput,accept:'.json,application/json',hidden:true,
        'aria-label':tr('model_json.import'),onChange:importFile}),
      h('div',{className:'ka-model-actions',role:'group','aria-label':tr('model_workspace.directory')},
        h('div',{className:'ka-quiet-inline-select ka-provider-filter-center'},h(KSelect,{value:providerId,onChange:changeProvider,
          ariaLabel:tr('ui.802b9b621676'),
          options:[{value:'all',label:tr('ui.802b9b621676')},...providers.map(p=>({value:p.id,label:p.name}))]})),
        h('div',{className:'ka-model-export-wrap ka-quiet-export-wrap'},
          h('button',{type:'button',className:'ka-btn ka-quiet-export',
            title:selectedRows.length?tr('model_json.export_selected',{v0:selectedRows.length}):tr('model_json.template'),
            'aria-label':selectedRows.length?tr('model_json.export_selected',{v0:selectedRows.length}):tr('model_json.template'),
            onClick:()=>selectedRows.length?exportSelected():downloadTemplate()},
            h('svg',{viewBox:'0 0 24 24',width:16,height:16,fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4'})),
            h('span',null,tr('model_json.export_menu')))),
        h('button',{type:'button',className:'ka-btn ka-quiet-import',disabled:importBusy,
          onClick:()=>fileInput.current?.click()},
          h('svg',{viewBox:'0 0 24 24',width:16,height:16,fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:'M12 16V4m-4 4 4-4 4 4M4 16v4h16v-4'})),
          h('span',null,tr('model_json.import'))))
    ),
    h('div',{className:'ka-model-workspace'},
      h('section',{className:'ka-model-directory'},
    h('h3',{className:'ka-model-pane-title'},tr('model_workspace.directory')),
    h('div',{className:'ka-model-catalog ka-model-v4-catalog'},
      rows.length?groups.map(group=>h('section',{className:'ka-model-provider-group',key:group.provider.id},
        h('div',{className:'ka-model-provider-head'},
          h('div',{className:'ka-model-provider-title'},
            h('button',{className:'ka-model-provider-nav',title:tr('model_filter.open_provider'),
              onClick:()=>onOpenProvider(group.provider.id)},`「${group.provider.name}」`),
            h('span',{className:'ka-model-provider-count'},tr('ui.46f98924944e',{v0:group.rows.length}))),
          h('span',{className:'ka-model-provider-colhead'},tr('model_v4.context_output')),
          h('span',{className:'ka-model-provider-colhead'},tr('model_v4.thinking'))),
        h('div',{className:'ka-model-v4-table'},
          ...group.rows.map(modelRow)
        )
      )):h('div',{className:'ka-empty'},tr('ui.eaa7a843e34f'))
    )), // model-directory
    h('section',{className:'ka-model-detail-column'},
      h('h3',{className:'ka-model-pane-title'},tr('model_workspace.capabilities')),
      activeRow? h(ModelCapabilityEditor,{key:modelSelectionKey(activeRow.provider.id,activeRow.model.id),
        embedded:true,leaveGuard,
        provider:activeRow.provider,model:activeRow.model,api,tr,vocabulary,reference:referenceFor(activeRow.provider,activeRow.model),referenceState:metadataState,
        onClose:()=>{},onSaved:committed=>onCapabilitySaved(activeRow.provider.id,committed)}):
        h('div',{className:'ka-model-detail-empty'},tr('ui.eaa7a843e34f')))
    ), // model-workspace
    importReview?h('div',{className:'ka-cap-overlay ka-model-import-overlay',onClick:e=>{if(e.target===e.currentTarget&&!importBusy)setImportReview(null)}},
      h('section',{className:'ka-model-import-dialog',role:'dialog','aria-modal':'true','aria-label':tr('model_json.preview'),ref:importDialogRef,tabIndex:-1},
        h('h3',null,tr('model_json.preview')),
        h('p',{className:'ka-cap-hint'},importReview.filename+' · '+
          tr('model_json.preview_count',{v0:importReview.review.length,
            v1:importReview.review.reduce((n,row)=>n+row.differences.length,0)})),
        h('p',{className:'ka-cap-hint'},tr('model_json.claim_notice')),
        importReview.review.some(row=>row.research)?h('p',{className:'ka-cap-hint'},
          tr('model_json.research_summary',{v0:importReview.review.reduce((n,row)=>n+(row.research?.reviewed||0),0),
            v1:importReview.review.reduce((n,row)=>n+(row.research?.total||0),0)})+' · '+tr('model_json.research_archive')):
          h('p',{className:'ka-cap-hint'},tr('model_json.research_legacy')),
        h('div',{className:'ka-model-import-changes'},...importReview.review.map(row=>
          h('div',{key:modelSelectionKey(row.provider.id,row.model.id),className:'ka-model-import-item'},
            h('strong',null,`${row.provider.name} / ${modelDisplayName(row.model)}`),
            h('small',{className:'ka-cap-hint'},`${tr('model_json.identity')}: ${row.provider.id} / ${row.model.id}`),
            h('span',null,tr('model_json.changes',{v0:row.differences.length})),
            row.research?h('div',{className:'ka-model-import-research'},
              h('button',{className:'ka-btn',type:'button','aria-expanded':researchExpanded===modelSelectionKey(row.provider.id,row.model.id),
                onClick:()=>setResearchExpanded(old=>old===modelSelectionKey(row.provider.id,row.model.id)?null:modelSelectionKey(row.provider.id,row.model.id))},
                tr('model_json.research_summary',{v0:row.research.reviewed,v1:row.research.total})),
              researchExpanded===modelSelectionKey(row.provider.id,row.model.id)?row.research.records.map(record=>
                h('div',{key:record.field,className:'ka-model-import-research'},
                  h('strong',null,importFieldLabel(record.field)+' · '+tr('model_json.research_status.'+record.status)),
                  record.value!==null?h('span',null,JSON.stringify(record.value)):null,
                  record.note?h('span',null,record.note):null,
                  ...record.sources.map(source=>h('a',{key:source.url,href:source.url,target:'_blank',rel:'noopener noreferrer'},source.url+' · '+source.checked_on+' · '+source.source_type)))):null):null,
            ...row.differences.map(diff=>h('div',{className:`ka-model-import-diff ${diff.conflict?'is-conflict':''}`,key:diff.field},
              h('span',null,`${importFieldLabel(diff.field)} (${diff.field})`+(diff.conflict?' ⚠':'')),
              h('span',null,JSON.stringify(diff.previous)+' → '+JSON.stringify(diff.value)),
              diff.researchSources?.length?h('div',{className:'ka-model-import-research'},
                h('span',null,tr('model_json.research_sources')),
                ...diff.researchSources.map((url,i)=>h('a',{key:url,href:url,target:'_blank',rel:'noopener noreferrer',title:url},
                  url+(diff.checkedOn?.[i]?' · '+diff.checkedOn[i]:'')+
                  (diff.sourceTypes?.[i]?' · '+diff.sourceTypes[i]:''))),
                diff.researchNote?h('span',null,diff.researchNote):null):null)))),
        ),
        h('div',{className:'ka-model-import-footer'},
          h('button',{className:'ka-btn',disabled:importBusy,onClick:()=>setImportReview(null)},tr('model_json.cancel')),
          h('button',{className:'ka-btn primary',disabled:importBusy||!importReview.review.some(row=>row.differences.length),
            onClick:applyImport},importBusy?tr('adaptive.saving'):tr('model_json.confirm')))
      )):null,

  )
}

// One read-only route explanation for both the Mode overview and saved Turns.
return {ModelsPage}
}

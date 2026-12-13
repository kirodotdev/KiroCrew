import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {capabilityAiGuide,capabilityResearchTemplate,inspectCapabilityImport,CAPABILITY_RESEARCH_VERSION} from '../ui/model_capability_json.mjs'

const ui=readAllUi()
const coreGroups=[['compatibility',[['video_protocol','video','profile',['openai_videos_async','openai_videos_async_json','cmr_videos_async']],
  ['speech_protocol','speech','profile',['openai_audio_speech','chat_assistant_audio']]]]]
const providers=[{id:'provider-a',name:'Provider A',models:[{id:'video-model',name:'Video model',edit_revision:'revision-a',hidden:false}]}]
const row={provider:providers[0],model:providers[0].models[0]}
const source={url:'https://docs.vendor.com/api/video',checked_on:'2026-11-18',source_type:'official_docs'}

test('video protocol appears once in the drawer and once in the JSON dictionary',()=>{
  assert.match(ui,/\['video_protocol','video','视频执行协议（需核实）'\]/)
  assert.match(ui,/\['compatibility',\['api_mode','speech_protocol','transcription_protocol','video_protocol','media_protocol','open_weights'\]\]/)
  assert.match(ui,/type==='speech'\|\|type==='video'/)
  assert.match(ui,/profile_values\?\.\[field\]/)
  assert.match(ui,/choices\.profile_values\[field\]/)
})

test('JSON export and import include scoped video protocol in full research format',()=>{
  const guide=capabilityAiGuide(coreGroups,{locale:'en'})
  assert.deepEqual(guide.fields.compatibility.video_protocol.allowed_values.map(item=>item.id),
    ['openai_videos_async','openai_videos_async_json','cmr_videos_async'])
  const result=capabilityResearchTemplate(coreGroups,[row],guide)
  assert.equal(result.schema_version,CAPABILITY_RESEARCH_VERSION)
  assert.equal(result.models[0].current.compatibility.video_protocol,null)
  result.models[0].research.video_protocol={status:'confirmed',value:'cmr_videos_async',apply:true,sources:[source],note:''}
  const preview=inspectCapabilityImport(result,coreGroups,providers)
  assert.equal(preview[0].profileChanges[0].field,'video_protocol')
  assert.equal(preview[0].profileChanges[0].value,'cmr_videos_async')
  assert.equal(preview[0].changes.length,0)
})

test('JSON refuses unsupported video protocols, missing references, and obsolete templates',()=>{
  const result=capabilityResearchTemplate(coreGroups,[row])
  result.models[0].research.video_protocol={status:'confirmed',value:'unverified_wire',apply:true,sources:[source],note:''}
  assert.throws(()=>inspectCapabilityImport(result,coreGroups,providers),/研究状态、值或应用标记/)
  result.models[0].research.video_protocol={status:'confirmed',value:'openai_videos_async',apply:true,sources:[],note:''}
  assert.throws(()=>inspectCapabilityImport(result,coreGroups,providers),/HTTPS/)
  result.schema_version='kiro-byo-model-capabilities/v1'
  assert.throws(()=>inspectCapabilityImport(result,coreGroups,providers),/JSON 模板格式不匹配/)
})

test('current format is accepted; obsolete snapshots are refused',()=>{
  const current=capabilityResearchTemplate(coreGroups,[row])
  assert.equal(inspectCapabilityImport(current,coreGroups,providers).length,1)
  for(const obsolete of [
    {...current,schema_version:'kiro-byo-model-capabilities/v1'},
    {...current,schema_version:'kiro-byo-model-capabilities'},
    Object.fromEntries(Object.entries(current).filter(([key])=>key!=='schema_version')),
  ]){
    assert.throws(()=>inspectCapabilityImport(obsolete,coreGroups,providers),/JSON 模板格式不匹配/)
  }
  const withOldGuide={...current,ai_fill_guide:{...current.ai_fill_guide,kind:'kiro-byo-ai-research-guide/v1'}}
  assert.throws(()=>inspectCapabilityImport(withOldGuide,coreGroups,providers),/AI 填写说明格式不正确/)
})

test('user-facing JSON guide does not call itself JSON v2',()=>{
  const guide=capabilityResearchTemplate(coreGroups,[row]).ai_fill_guide
  assert.ok(!/\bv2\b/i.test([guide.purpose,guide.null_rule,guide.read_only_sources,guide.steps.join(' ')].join(' ')))
  assert.equal(guide.kind,'kiro-byo-ai-research-guide/v3')
})

test('ASR binding export/import is explicit and constrained',()=>{
  const groups=[['compatibility',[['transcription_protocol','asr','profile',['openai_audio_transcriptions']]]]]
  const guide=capabilityAiGuide(groups,{locale:'en'})
  assert.equal(guide.fields.compatibility.transcription_protocol.allowed_values[0].id,'openai_audio_transcriptions')
  const result=capabilityResearchTemplate(groups,[row])
  result.models[0].research.transcription_protocol={status:'confirmed',value:'openai_audio_transcriptions',apply:true,sources:[source],note:''}
  assert.deepEqual(inspectCapabilityImport(result,groups,providers)[0].profileChanges,[{field:'transcription_protocol',mode:'manual',value:'openai_audio_transcriptions'}])
  result.models[0].research.transcription_protocol.value='vendor_guess'
  assert.throws(()=>inspectCapabilityImport(result,groups,providers))
})

test('shared media binding is a constrained deployment protocol, not a vendor guess',()=>{
  const groups=[['compatibility',[['media_protocol','media','profile',['byo_media_v1','media_json_v1','openai_images_edits']]]]]
  const guide=capabilityAiGuide(groups,{locale:'en'})
  assert.deepEqual(guide.fields.compatibility.media_protocol.allowed_values.map(item=>item.id),['byo_media_v1','media_json_v1','openai_images_edits'])
  const result=capabilityResearchTemplate(groups,[row],guide)
  result.models[0].research.media_protocol={status:'confirmed',value:'byo_media_v1',apply:true,sources:[source],note:''}
  assert.deepEqual(inspectCapabilityImport(result,groups,providers)[0].profileChanges,[{field:'media_protocol',mode:'manual',value:'byo_media_v1'}])
  result.models[0].research.media_protocol.value='media_json_v1'
  assert.deepEqual(inspectCapabilityImport(result,groups,providers)[0].profileChanges,[{field:'media_protocol',mode:'manual',value:'media_json_v1'}])
  result.models[0].research.media_protocol.value='arbitrary_vendor_endpoint'
  assert.throws(()=>inspectCapabilityImport(result,groups,providers))
})

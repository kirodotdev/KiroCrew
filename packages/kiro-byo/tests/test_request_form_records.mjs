import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {requestFormIdentity,requestFormFilterKey} from '../ui/records_sync.mjs'
import {readFileSync} from 'node:fs'
import {uiCopy} from '../ui/ux_locale_fallback.mjs'

test('form filter identity separates forms, direct and unknown and never guesses model names',()=>{
  for(const [pack,policies] of [['tiga',['sky','multi','power','glitter']],['dyna',['miracle','flash','strong']]]){
    for(const policy of policies){
      const turn={request_form:{kind:'form',pack,policy,basis:'turn_route'},served_model:'not-the-form'}
      assert.equal(requestFormIdentity(turn).key,`${pack}:${policy}`)
      assert.equal(requestFormFilterKey(turn),`${pack}:${policy}`)
    }
  }
  assert.equal(requestFormIdentity({request_form:{kind:'direct'}}).key,'direct')
  assert.equal(requestFormIdentity({served_model:'multi',selection_requested:'byo:tiga:multi'}).key,'unknown')
  assert.equal(requestFormIdentity({request_form:{kind:'form',pack:'tiga',policy:'x:y'}}).key,'unknown')
})
test('row, detail, search and independent form filter consume shared projection',()=>{
 const src=readAllUi()
 assert.ok(src.includes('formName(requestFormIdentity(t))'))
 assert.ok(src.includes('formLabel(selectedTurn)'))
 assert.ok(src.includes('formEvidence(selectedTurn)'))
 assert.ok(src.includes("requestForm==='all'||requestFormFilterKey(t)===requestForm"))
 assert.ok(src.includes('sourceLabel(t),formLabel(t),requestFormFilterKey(t)'))
 assert.ok(src.includes('options:formOptions'))
})
test('new labels have five matching locale fallbacks',()=>{
 for(const locale of ['en','zh-CN','zh-TW','ja','ko']){
  const dictionary=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
  for(const key of Object.keys(dictionary).filter(k=>k.startsWith('records.form.'))){
   assert.equal(uiCopy(key,locale,{},{}),dictionary[key])
  }
 }
})

test('no-form filter combines direct, unknown and invalid form records without changing evidence',()=>{
 const direct={request_form:{kind:'direct'}}, unknown={served_model:'multi'}, invalid={request_form:{kind:'form',pack:'tiga',policy:'x:y'}}
 for(const t of [direct,unknown,invalid,{}]) assert.equal(requestFormFilterKey(t),'none')
 assert.equal(requestFormIdentity(direct).kind,'direct')
 assert.equal(requestFormIdentity(unknown).kind,'unknown')
 const src=readAllUi()
 assert.ok(src.includes("const formName=f=>f.kind==='form'?catalogPolicyName(modeCatalog,f.pack,f.policy):'—'"))
 assert.ok(src.includes('key=requestFormFilterKey(t),prior=formGroups.get(key)'))
 assert.ok(src.includes("formName(f):tr('records.form.none')"))
 assert.ok(src.includes("requestForm==='none'?tr('records.form.none'):requestForm"))
})

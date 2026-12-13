import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {createLocaleCoordinator,canShowLocalizedPage} from '../ui/locale_gate.mjs'

const ui=readAllUi()
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no});return {promise,resolve,reject}}
const choice=preference=>preference==='auto'?'zh-CN':preference

test('cold preview waits for a dictionary; mounted pages stay visible while locale is pending',()=>{
  const preview={partial:true,ui_language:{value:'zh-CN'}}
  assert.equal(canShowLocalizedPage(preview,null,choice),false)
  assert.equal(canShowLocalizedPage(preview,'en',choice),true) // Keep last localized page mounted
  assert.equal(canShowLocalizedPage(preview,'zh-CN',choice),true)
  assert.equal(canShowLocalizedPage(null,'zh-CN',choice),false)
  assert.equal(canShowLocalizedPage({ui_language:{value:'auto'}},'zh-CN',choice),true)
  assert.ok(ui.includes('canShowLocalizedPage(status,readyLocale,resolveUiLocale)'))
  assert.ok(ui.includes("'data-ka-loading':status?'locale':'status'"))
})

test('slow preview locale cannot overwrite newer authoritative /status language',async()=>{
  const zh=deferred(),en=deferred()
  const events=[]
  const loader=locale=>locale==='zh-CN'?zh.promise:en.promise
  const gate=createLocaleCoordinator(loader,(locale,english,messages)=>events.push({locale,english,messages}))
  const earlier=gate.request('zh-CN')
  const latest=gate.request('en')
  en.resolve({'ui.title':'Overview'})
  assert.equal(await latest,true)
  zh.resolve({'ui.title':'系统总览'})
  assert.equal(await earlier,false)
  assert.deepEqual(events,[{locale:'en',english:{'ui.title':'Overview'},messages:{'ui.title':'Overview'}}])
})

test('late completion after unmount is ignored',async()=>{
  const pending=deferred(),events=[]
  const gate=createLocaleCoordinator(()=>pending.promise,locale=>events.push(locale))
  const request=gate.request('zh-CN')
  gate.cancel()
  pending.resolve({'ui.title':'系统总览'})
  assert.equal(await request,false)
  assert.deepEqual(events,[])
})

test('a failed locale is not marked ready and a subsequent request can recover',async()=>{
  let attempt=0
  const events=[]
  const loader=async locale=>{if(locale==='zh-CN'&&++attempt===1)throw new Error('locale offline');return {hello:locale}}
  const gate=createLocaleCoordinator(loader,(locale,en,messages)=>events.push({locale,en,messages}))
  await assert.rejects(gate.request('zh-CN'),/locale offline/)
  assert.deepEqual(events,[])
  assert.equal(await gate.request('zh-CN'),true)
  assert.equal(events[0].locale,'zh-CN')
})

test('initial bootstrap activates preview language and does not merely warm cached Promise',()=>{
  assert.ok(ui.includes("applyLocale(preview.ui_language?.value||'auto')"))
  assert.ok(ui.includes('applyLocale(s.ui_language?.value||\'auto\')'))
  assert.ok(ui.includes("applyLocale(initialStatus.ui_language?.value||'auto')"))
  assert.ok(ui.includes('setReadyLocale(locale)'))
  assert.ok(!ui.includes('Status chooses the authoritative preference; this only warms locale cache.'))
})


test('superseded locale failure cannot raise a false error over a newer success',async()=>{
  const stale=deferred(),events=[]
  const gate=createLocaleCoordinator(locale=>locale==='zh-CN'?stale.promise:Promise.resolve({ok:true}),
    locale=>events.push(locale))
  const old=gate.request('zh-CN')
  assert.equal(await gate.request('en'),true)
  stale.reject(new Error('obsolete request failure'))
  assert.equal(await old,false)
  assert.deepEqual(events,['en'])
})


test('delayed language switch keeps the existing page mounted through success and failure',async()=>{
  const delayed=deferred();let ready='en';const status={ui_language:{value:'ja'}};
  const gate=createLocaleCoordinator(locale=>locale==='ja'?delayed.promise:Promise.resolve({title:'Overview'}),locale=>{ready=locale});
  const pending=gate.request('ja');
  assert.equal(ready,'en');assert.equal(canShowLocalizedPage(status,ready,choice),true);
  delayed.resolve({title:'概要'});assert.equal(await pending,true);
  assert.equal(ready,'ja');assert.equal(canShowLocalizedPage(status,ready,choice),true);
  const failed=createLocaleCoordinator(()=>Promise.reject(new Error('offline')),locale=>{ready=locale});
  await assert.rejects(failed.request('ko'),/offline/);
  assert.equal(ready,'ja');assert.equal(canShowLocalizedPage({ui_language:{value:'ko'}},ready,choice),true);
});

import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {createModeSwitchQueue,optimisticMode,selectRecentModeRoute,enumerateModeChoices,visibleModeChoices,shouldCommitModeChoice} from '../ui/mode_switch.mjs'
const modesPage=readFileSync(new URL('../ui/modes_page.mjs',import.meta.url),'utf8')

const waitTick=()=>new Promise(resolve=>setImmediate(resolve))
const delay=()=>{
  let resolve,reject
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no})
  return {promise,resolve,reject}
}

test('selecting a pack renders immediately without waiting for HTTP',async()=>{
  const d=delay(),calls=[],display=[]
  const queue=createModeSwitchQueue({
    write:choice=>{calls.push(choice);return d.promise},
    preview:choice=>display.push(['preview',choice.pack]),
    committed:mode=>display.push(['committed',mode.pack]),
    failed:()=>assert.fail('unexpected failure')
  })
  queue.choose({pack:'dyna',policy:'flash'})
  assert.deepEqual(display,[['preview','dyna']]);assert.equal(queue.pending,true)
  d.resolve({mode:{pack:'dyna',policy:'flash'}})
  await waitTick()
  assert.deepEqual(display.at(-1),['committed','dyna'])
  assert.equal(queue.pending,false)
  assert.deepEqual(calls,[{pack:'dyna',policy:'flash'}])
})

test('fast switches serialize writes, coalesce obsolete choices, never replay older UI',async()=>{
  const a=delay(),b=delay(),writeCalls=[],paint=[],commits=[]
  const queue=createModeSwitchQueue({
    write:choice=>{writeCalls.push(choice);return writeCalls.length===1?a.promise:b.promise},
    preview:choice=>paint.push(choice.pack+':'+choice.policy),
    committed:mode=>commits.push(mode.pack+':'+mode.policy),
    failed:()=>assert.fail('unexpected failure')
  })
  queue.choose({pack:'tiga',policy:'sky'})
  queue.choose({pack:'dyna',policy:'flash'})
  queue.choose({pack:'dyna',policy:'strong'})
  assert.deepEqual(paint,['tiga:sky','dyna:flash','dyna:strong'])
  a.resolve({mode:{pack:'tiga',policy:'sky'}})
  await waitTick()
  assert.equal(commits.length,0)
  assert.deepEqual(writeCalls,[{pack:'tiga',policy:'sky'},{pack:'dyna',policy:'strong'}])
  b.resolve({mode:{pack:'dyna',policy:'strong'}})
  await waitTick()
  assert.deepEqual(commits,['dyna:strong'])
})

test('failed save rolls back and preserves last successfully saved choice',async()=>{
  const all=[],rolled=[]
  let count=0
  const queue=createModeSwitchQueue({
    write:async choice=>{count++;if(count===2)throw Error('disk busy');return {mode:choice}},
    preview:choice=>all.push(choice.policy),
    committed:mode=>all.push('saved:'+mode.policy),
    failed:(error,saved)=>rolled.push([error.message,saved.policy])
  })
  queue.choose({pack:'tiga',policy:'sky'})
  await waitTick()
  queue.choose({pack:'tiga',policy:'power'})
  await waitTick()
  assert.deepEqual(rolled,[['disk busy','sky']])
  assert.deepEqual(all,['sky','saved:sky','power'])
})

test('older error does not rollback a newer queued selection',async()=>{
  const a=delay(),commits=[],failures=[]
  let writes=0
  const queue=createModeSwitchQueue({
    write:choice=>++writes===1?a.promise:Promise.resolve({mode:choice}),
    preview:()=>{},committed:mode=>commits.push(mode.policy),failed:e=>failures.push(e.message)
  })
  queue.choose({pack:'tiga',policy:'sky'})
  queue.choose({pack:'tiga',policy:'glitter'})
  a.reject(Error('old failure'))
  await waitTick()
  assert.deepEqual(commits,['glitter'])
  assert.deepEqual(failures,[])
})

test('optimistic mode updates both policy and pack sidebar labels from existing catalog',()=>{
  const original={pack:'tiga',policy:'multi',catalog:{packs:[
    {id:'tiga',display_name:'Tiga',default_policy:'multi',policies:[{id:'multi',display_name:'Multi Type'}]},
    {id:'dyna',display_name:'Dyna',short_name:'Dyna',default_policy:'flash',policies:[{id:'flash',display_name:'Flash Type'}]}
  ]}}
  const result=optimisticMode(original,{pack:'dyna',policy:'flash'})
  assert.equal(result.pack,'dyna');assert.equal(result.policy,'flash')
  assert.equal(result.pack_short_name,'Dyna');assert.equal(result.policy_short_name,'Flash')
  assert.equal(original.pack,'tiga')
})

test('pack dropdown commits the declared default while form cards remain read-only',()=>{
  const ui=readAllUi()
  const mode=modesPage
  const browsePack=mode.slice(mode.indexOf('  const changePack='),mode.indexOf('  const changeType='))
  const browseType=mode.slice(mode.indexOf('  const changeType='),mode.indexOf('  const content='))
  assert.match(browsePack,/onSelectMode\(value,policy\)/)
  assert.match(browseType,/setViewingType\(value\)/)
  assert.doesNotMatch(browseType,/onSelectMode\(/)
  assert.doesNotMatch(mode,/setViewingPack/)
  // Exercise the actual component handler with an installed catalogue.
  const packs=new Map([['tiga',{default_policy:'multi',policies:[{id:'multi'}]}],['dyna',{default_policy:'flash',policies:[{id:'flash'}]}],['disabled',{enabled:false,default_policy:'off',policies:[{id:'off'}]}],['broken',{default_policy:'missing',policies:[]}]])
  const calls=[]
  const changePack=Function('packId','packMap','onSelectMode',`${browsePack};return changePack`)('tiga',packs,(...choice)=>calls.push(choice))
  for(const value of ['tiga','missing','disabled','broken','dyna'])changePack(value)
  assert.deepEqual(calls,[['dyna','flash']])
  assert.match(mode,/const packId=savedPackId/)
  assert.match(ui,/h\(ModesPage,\{router:mode,onSelectMode:selectMode/)
  assert.ok(ui.includes("write:choice=>api('/mode',{method:'PUT'"))
  assert.doesNotMatch(mode,/onClick:saveAsDefault|ka-mode-apply|mode\.apply_default|mode\.preview_only_note/)
  const assembly=readFileSync(new URL('../ui/index.mjs',import.meta.url),'utf8')
  assert.ok(!assembly.includes("['rsi','RSI']"))
})

test('latest task features use policy.last_route when no TurnTelemetry recent_routes exists',()=>{
  const policy={id:'multi',last_route:{pack:'tiga',policy:'multi',timestamp:100,
    signals:{complexity:0.82,breadth:0.6,risk:0.3},source:'runtime_trace'}}
  const routing={pack:'tiga',recent_routes:[]}
  assert.equal(selectRecentModeRoute(policy,routing,'tiga','multi'),policy.last_route)
  assert.equal(selectRecentModeRoute(policy,routing,'tiga','power'),null)
})

test('latest route prefers the newest attributable real feature evidence',()=>{
  const recorded={pack:'tiga',policy:'multi',timestamp:101,signals:{complexity:0.7}}
  const policy={id:'multi',last_route:{pack:'tiga',policy:'multi',timestamp:100,signals:{complexity:0.9}}}
  assert.equal(selectRecentModeRoute(policy,{pack:'tiga',recent_routes:[recorded]},'tiga','multi'),recorded)
  const empty={pack:'tiga',policy:'multi',timestamp:102,signals:{}}
  assert.equal(selectRecentModeRoute({...policy,last_route:empty},{pack:'tiga',recent_routes:[recorded]},'tiga','multi'),recorded)
})

test('Modes page renders normal model stats without terminal-run diagnostic banner',()=>{
  const ui=readAllUi()
  const mode=modesPage
  assert.match(mode,/selectRecentModeRoute\(policy,routing,packId,currentId\)/)
  assert.doesNotMatch(mode,/ka-mode-ledger-warning|mode\.durable_missing_telemetry/)
  assert.match(mode,/h\(UsageDistribution,\{key:/)
  assert.match(modesPage.slice(modesPage.indexOf('function UsageDistribution('),modesPage.indexOf('\nfunction ModesPage(')),/ka-usage-list/)
  assert.match(mode,/ka-recent-calls/)
  assert.match(mode,/ui\.8cb83534519e/)
})

test('all installed seven forms stay in one direct, data-driven switcher',()=>{
  const packs=[
    {id:'tiga',policies:['sky','multi','power','glitter'].map(id=>({id}))},
    {id:'dyna',policies:['miracle','flash','strong'].map(id=>({id}))},
    {id:'gaia',enabled:false,policies:[{id:'private'}]}
  ]
  const actual=enumerateModeChoices(packs).map(({pack,policy})=>`${pack.id}:${policy.id}`)
  assert.deepEqual(actual,['tiga:sky','tiga:multi','tiga:power','tiga:glitter',
                           'dyna:miracle','dyna:flash','dyna:strong'])
})

test('the active pack owns the default chooser; all seven is explicitly requested',()=>{
  const packs=[
    {id:'tiga',enabled:true,policies:['sky','multi','power','glitter'].map(id=>({id}))},
    {id:'dyna',enabled:true,policies:['miracle','flash','strong'].map(id=>({id}))},
    {id:'gaia',enabled:false,policies:[{id:'private'}]}
  ]
  const choices=(selected,all=false)=>visibleModeChoices(packs,selected,all)
    .map(({pack,policy})=>`${pack.id}:${policy.id}`)
  assert.deepEqual(choices('tiga'),['tiga:sky','tiga:multi','tiga:power','tiga:glitter'])
  assert.deepEqual(choices('dyna'),['dyna:miracle','dyna:flash','dyna:strong'])
  assert.equal(choices('tiga',true).length,7)
  assert.equal(choices('dyna',true).length,7)
  assert.deepEqual(choices('gaia'),[])
})

test('reversing a pending form change to the original Type still commits',()=>{
  assert.equal(shouldCommitModeChoice({selectedPack:'tiga',selectedPolicy:'multi',
    targetPack:'tiga',targetPolicy:'multi',pending:false}),false)
  assert.equal(shouldCommitModeChoice({selectedPack:'tiga',selectedPolicy:'multi',
    targetPack:'tiga',targetPolicy:'multi',pending:true}),true)
  assert.equal(shouldCommitModeChoice({selectedPack:'dyna',selectedPolicy:'flash',
    targetPack:'tiga',targetPolicy:'multi',pending:false}),true)
})

test('Modes UI shows only the selected pack and keeps accessible form selection',()=>{
  const ui=readAllUi()
  const mode=modesPage
  assert.match(mode,/visibleModeChoices\(orderedPacks,packId\)/)
  assert.match(mode,/visibleTypes\.map/)
  assert.match(mode,/onClick:\(\)=>changeType\(pol\.id\)/)
  assert.match(mode,/aria-pressed/)
  assert.doesNotMatch(mode,/mode\.active_pack_hint|mode\.show_all_forms|changeAnyType|setShowOtherPacks/)
  assert.doesNotMatch(mode,/mode\.route_free_detail|routing\.r43_latest|routing\.r43_tasks/)
  assert.doesNotMatch(mode,/perf\.refresh_routing|perf\.check_host_sync|api\('\/mode-sync'\)/)
  const css=readFileSync(fileURLToPath(new URL('../ui/styles.mjs',import.meta.url)),'utf8')
  assert.match(css,/\.ka-mode-usage-summary\{display:grid;grid-template-columns:repeat\(4,minmax\(0,1fr\)\)/)
  assert.doesNotMatch(mode,/if\(value!==defaultType\)onSelectMode/)
})

test('form preview stays read-only after removing the new-chat default control',()=>{
  const ui=readAllUi()
  const mode=modesPage
  assert.match(mode,/tr\('mode\.new_chat_default'/)
  assert.match(mode,/pol\.id===defaultType&&pack\.id===packId/)
  assert.doesNotMatch(mode,/onClick:\(\)=>onSelectMode\(packId,selected\)/)
  assert.doesNotMatch(mode,/tr\('mode\.set_new_chat_default'\)/)
  assert.doesNotMatch(mode,/tr\('mode\.default_scope_help'\)/)
  assert.match(mode,/const changeType=value=>\{\s*if\(policies.some\(p=>p.id===value\)\)setViewingType\(value\)/)
})

import {readFileSync} from 'node:fs'
import assert from 'node:assert/strict'
import test from 'node:test'
import {balanceComposition,windowsFor,resolveAccount,numeric,formatReset,accountView,quotaGroups,visibleAccounts} from '../ui/account_view.mjs'
test('wallet ring is a composition, never an invented quota',()=>{
  assert.deepEqual(balanceComposition({total:'100',components:[{label_id:'cash',value:80},{label_id:'granted',value:20}]}).map(v=>v.value),[80,20])
  for (const total of [0,null,-1,120]) assert.deepEqual(balanceComposition({total,components:[{label_id:'cash',value:80},{label_id:'granted',value:20}]}),[])
  assert.deepEqual(balanceComposition({total:100,components:[{label_id:'cash',value:100},{label_id:'granted',value:null}]}),[])
  assert.equal(numeric(null),null);assert.equal(numeric(''),null);assert.equal(numeric('0'),0)
})
test('quota windows preserve only returned windows',()=>{
  assert.equal(windowsFor({quotas:[{label_id:'cycle',remaining_percent:0}]}).length,1)
  assert.deepEqual(windowsFor({quota_models:[{model_name:'a',interval:null,weekly:{remaining_percent:42}}]})[0],{label_id:'weekly',model_name:'a',remaining_percent:42})
  assert.equal(windowsFor({}).length,0)
})
test('selection and rendering do not synthesize extra team quotas',()=>{
  const row={provider_id:'a',state:'unsupported',billing_type:'team_plan'}
  assert.equal(resolveAccount([row],'missing'),row)
  const render=(type,props,...children)=>({type,props,children})
  const tree=accountView({h:render,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account:row,accounts:[row],onSelect:()=>{}})
  assert.doesNotMatch(JSON.stringify(tree),/ka-account-ring/)
  assert.equal(formatReset('bad','en'),'bad')
})
test('accounts share a single workspace border with distinct internal panes',()=>{
  const row={provider_id:'a',state:'ok',billing_type:'team_plan',quotas:[{remaining_percent:42,total_count:100,remaining_count:42,label_id:'cycle'}]}
  const h=(type,props,...children)=>({type,props,children})
  const tree=accountView({h,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account:row,accounts:[row],onSelect:()=>{}})
  assert.equal(tree.props.className,'ka-account-workspace')
  assert.equal(tree.children[0].props.className,'ka-account-sidebar')
  assert.equal(tree.children[1].props.className,'ka-account-detail')
  assert.match(JSON.stringify(tree),/"children":\["42 \/ 100"\]/)
  assert.match(JSON.stringify(tree),/ka-account-fact/)
  for(const value of [null,' ','',false,[],{}])assert.equal(numeric(value),null)
})
test('refresh lives in the account sidebar even when no providers are configured',()=>{
  const h=(type,props,...children)=>({type,props,children})
  let calls=0
  const args={h,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account:null,accounts:[],onSelect:()=>{},onRefresh:()=>{calls++},emptyMessage:'empty'}
  const tree=accountView(args)
  const refresh=tree.children[0].children[0].children[1]
  assert.equal(refresh.type,'button');assert.equal(refresh.props.disabled,false);refresh.props.onClick();assert.equal(calls,1)
  assert.equal(accountView({...args,busy:true}).children[0].children[0].children[1].props.disabled,true)
  assert.match(JSON.stringify(tree),/empty/)
})
test('wallet and plan use the same fact row and omit the old local usage note',()=>{
  const h=(type,props,...children)=>({type,props,children})
  const base={provider_id:'a',state:'ok',local_usage:{completed_rounds:2}}
  for(const row of [{...base,balances:[{total:100,currency:'CNY',components:[{label_id:'cash',value:100}]}]},{...base,quotas:[{label_id:'cycle',remaining_percent:45}]}]){
    const tree=accountView({h,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account:row,accounts:[row],onSelect:()=>{}})
    const output=JSON.stringify(tree);assert.match(output,/ka-account-fact/);assert.match(output,/ka-account-local/);assert.doesNotMatch(output,/account.local_note/)
  }
})

test('all account kinds share the fact template and refresh lives in the sidebar even on failure',()=>{
  const h=(type,props,...children)=>({type,props,children})
  const props={h,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,accounts:[],onSelect:()=>{},onRefresh:()=>{},busy:false}
  const walk=(v)=>v&&typeof v==='object'?[v,...(v.children||[]).flatMap(walk)]:[]
  const rows=[{provider_id:'a',state:'ok',balances:[{currency:'CNY',total:4,components:[{label_id:'cash',value:4}]}]},{provider_id:'b',state:'ok',quotas:[{label_id:'cycle',remaining_percent:45,used_count:55,total_count:100}],local_usage:{input_tokens:2}},{provider_id:'c',state:'ok',quotas:[{label_id:'weekly',remaining_percent:42},{label_id:'daily',remaining_percent:80}]}]
  for(const account of rows){const tree=accountView({...props,account,accounts:[account]});const nodes=walk(tree);assert.ok(nodes.some(n=>n.props?.className==='ka-account-fact'));assert.ok(walk(tree.children[0]).some(n=>n.props?.className==='ka-btn ka-account-refresh'));assert.doesNotMatch(JSON.stringify(tree),/account.local_note/)}
  const empty=accountView({...props,account:null,error:'query failed'});assert.ok(walk(empty).some(n=>n.props?.role==='alert'));assert.ok(walk(empty.children[0]).some(n=>n.props?.className==='ka-btn ka-account-refresh'))
})

test('multiple quota windows use one responsive grid; balances and reports stay separate',()=>{
  const h=(type,props,...children)=>({type,props,children})
  const walk=v=>v&&typeof v==='object'?[v,...(v.children||[]).flatMap(walk)]:[]
  const render=account=>walk(accountView({h,tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account,accounts:[account],onSelect:()=>{}}))
  const base={provider_id:'a',state:'ok',billing_type:'team_plan'}
  for(const count of [1,2,3,5]){
    const quotas=Array.from({length:count},(_,i)=>({label_id:`period-${i}`,remaining_percent:i?40:0,used_count:60,total_count:100}))
    const nodes=render({...base,quotas})
    const grids=nodes.filter(n=>n.props?.className==='ka-account-quota-grid')
    assert.equal(grids.length,count>1?1:0)
    if(count>1)assert.equal(grids[0].children.length,count)
    assert.equal(nodes.filter(n=>n.props?.className==='ka-account-ring').length,count)
  }
  const nodes=render({...base,quotas:[{label_id:'unknown',remaining_percent:null},{label_id:'invalid',remaining_percent:101}],balances:[{currency:'USD',total:10,components:[]}],official_reports:[{metric:'reported_cost',scope:'organization',amounts:[{currency:'USD',amount:'2.50'}]}]})
  assert.equal(nodes.filter(n=>n.props?.className==='ka-account-ring').length,0)
  assert.equal(nodes.filter(n=>n.props?.className==='ka-account-report-money').length,1)
  assert.equal(nodes.filter(n=>n.props?.className==='ka-account-amount').length,3)
})


const fixtureCases=JSON.parse(readFileSync(new URL('./fixtures/account_gallery_110.json',import.meta.url),'utf8'))
const walkGallery=v=>v&&typeof v==='object'?[v,...(v.children||[]).flatMap(walkGallery)]:[]
const renderGallery=account=>walkGallery(accountView({h:(type,props,...children)=>({type,props,children}),tr:k=>k,tOptional:(k,f)=>f,nfmt:String,when:String,account,accounts:account?[account]:[],onSelect:()=>{},onRefresh:()=>{}}))
for(const [i,c] of fixtureCases.entries())test(`gallery ${i+1}: ${c.title}`,()=>{
  const nodes=renderGallery(c.row)
  const local=nodes.find(n=>n.props?.className==='ka-account-local ka-account-local-usage')
  assert.ok(local)
  assert.equal(local.children[1].children.length,6)
  assert.equal(local.children[1].children[0].children[1].children[0],String(c.row.local_usage?.completed_rounds??0))
  const expected=c.row.state==='ok'?(c.row.balances||[]).filter(b=>balanceComposition(b).length).length+windowsFor(c.row).filter(w=>numeric(w.remaining_percent)!=null&&numeric(w.remaining_percent)>=0&&numeric(w.remaining_percent)<=100).length:0
  assert.equal(nodes.filter(n=>n.props?.className==='ka-account-ring').length,expected)
  assert.ok(nodes.some(n=>n.props?.className==='ka-btn ka-account-refresh'))
})
test('gallery: empty provider list',()=>{
 const nodes=renderGallery(null);assert.ok(nodes.some(n=>n.props?.className==='ka-account-detail ka-account-empty'));assert.ok(nodes.some(n=>n.props?.className==='ka-btn ka-account-refresh'));assert.ok(!nodes.some(n=>n.props?.className==='ka-account-local ka-account-local-usage'))
})
test('team and configured key pools are distinct; unknown fields remain unknown',()=>{
 const row={billing_type:'team_plan',quotas:[...Array.from({length:3},()=>({scope:'team',remaining_percent:25})),...Array.from({length:2},()=>({scope:'configured_key',remaining_percent:50}))]}
 assert.deepEqual(quotaGroups(row).map(g=>[g.scope,g.windows.length]),[['team',3],['configured_key',2]])
 const nodes=renderGallery({provider_id:'p',state:'error',local_usage:{completed_rounds:0,recording_enabled:false}})
 const usage=nodes.find(n=>n.props?.className==='ka-account-local ka-account-local-usage')
 assert.deepEqual(usage.children[1].children.map(x=>x.children[1].children[0]),Array(6).fill('—'))
 assert.match(JSON.stringify(usage),/account.local_disabled/)
})

test('unsupported providers are omitted, not failed queries or zero balances',()=>{
 const supported={provider_id:'mimo',state:'ok',query_capability:'quota',quotas:[{remaining_percent:0}]};const failed={provider_id:'deepseek',state:'error',query_capability:'balance'};
 const visible=visibleAccounts([{provider_id:'qwen',state:'unsupported'},supported,failed,{provider_id:'other',query_capability:'unsupported'}]);
 assert.deepEqual(visible,[supported,failed]);assert.equal(resolveAccount(visible,'qwen'),supported);assert.equal(resolveAccount([], 'qwen'),null)
})

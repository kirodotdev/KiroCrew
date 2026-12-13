import {createElement as h, useCallback, useEffect, useState} from 'react'
import {accountView,resolveAccount,visibleAccounts} from './account_view.mjs'
import {mergeAccountLocalUsage} from './records_sync.mjs'
import {ACTIVE_UI_LOCALE,tr,tOptional,nfmt,when,Metrics,Panel,ColdPageSkeleton,appVisible} from './ui_common.mjs'

export function createAccountsPage({api,warmReads,readRevision,viewMemory}){
// App-local, memory-only warm snapshot; never runs during Crew startup.
function invalidateAccountPageCache(){warmReads.invalidate('accounts');warmReads.invalidate('accountLocal')}
function AccountsPage(){
  const [data,setData]=useState(()=>warmReads.value('accounts')||null)
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[selected,setSelected]=useState(()=>viewMemory.account)
  useEffect(()=>{viewMemory.account=selected},[selected])
  const [local,setLocal]=useState(()=>warmReads.value('accountLocal')||null)
  const load=useCallback(async()=>{
    setBusy(true);setError('')
    try{
      const revision=warmReads.epoch('accounts')
      const fresh=await warmReads.read('accounts',()=>api('/accounts'))
      if(revision===warmReads.epoch('accounts'))setData(fresh)
    }catch(e){setError(e.message)}finally{setBusy(false)}
  },[])
  useEffect(()=>{if(!warmReads.fresh('accounts',30000))load()},[load])
  useEffect(()=>{
    let live=true, pending=false, revision=warmReads.value('accountLocal')?.unstable?'':warmReads.value('accountLocal')?.revision||''
    const refreshLocal=async()=>{
      if(!live||pending||!appVisible())return
      pending=true
      try{
        const marker=await readRevision()
        if(!live||marker.revision===revision&&revision&&revision!=='unavailable')return
        const epoch=warmReads.epoch('accountLocal')
        const snapshot=await warmReads.read('accountLocal',()=>api('/accounts?local_only=1'))
        if(live&&epoch===warmReads.epoch('accountLocal')){setLocal(snapshot);revision=snapshot.unstable?'':snapshot.revision}
      }catch(_){/* Keep the last observed local counters on transient read failures. */}
      finally{pending=false}
    }
    refreshLocal()
    const timer=setInterval(refreshLocal,5000)
    return()=>{live=false;clearInterval(timer)}
  },[])
  const accounts=visibleAccounts(mergeAccountLocalUsage(data?.accounts||[],local)), summary=data?.summary||{}, hasSnapshot=!!data
  return h('div',{className:'ka-page ka-account-page'},
    h(Metrics,{items:[{k:tr("ui.ed84264f9a04"),v:hasSnapshot?String(summary.configured_providers??0):"—"},{k:tr("ui.785dcac7bb21"),v:hasSnapshot?String(summary.capable_providers??0):"—"},{k:tr("ui.eabbc2c9be7f"),v:hasSnapshot?String(summary.ok??0):"—",tone:'ka-ok'},{k:tr("ui.126a380f09b1"),v:hasSnapshot?String(summary.errors??0):"—",tone:'ka-err'}]}),
    h(Panel,{className:'fill ka-account-status'},
      error&&accounts.length?h('div',{className:'ka-err ka-account-error',role:'alert'},error):null,
      !hasSnapshot&&!error?h(ColdPageSkeleton,{page:'accounts',sectionOnly:true}):accountView({h,tr,tOptional,nfmt,when,locale:ACTIVE_UI_LOCALE,account:resolveAccount(accounts,selected),accounts,onSelect:setSelected,onRefresh:load,busy,error,emptyMessage:busy?tr("ui.30113e6c3cee"):error?error:summary.configured_providers>0?tr("account.no_supported_accounts"):tr("ui.fd5c3559d1fc")}))
  )
}


return {invalidateAccountPageCache,AccountsPage}
}

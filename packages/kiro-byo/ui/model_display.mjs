// Presentation only. Never use labels as routing, billing or cache identity.
export function modelDisplayName(model){
  return [model?.display_name,model?.name,model?.id].find(v=>typeof v==='string'&&v.trim())?.trim()||''
}
export function createModelDisplayResolver(providers=[]){
  const catalogs=new Map(providers.map(p=>[p.id,p.models||[]]))
  return (providerId,modelId,recordedName='')=>{
    const id=String(modelId||'').trim()
    if(!id)return String(recordedName||'').trim()||'—'
    const rows=catalogs.get(providerId)||[]
    const exact=rows.filter(m=>m.id===id)
    // A managed endpoint can report its wire target. Do not infer a name
    // when multiple deployments use the same target.
    const matches=exact.length?exact:rows.filter(m=>m.invocation_target===id)
    return (matches.length===1?modelDisplayName(matches[0]):'')||String(recordedName||'').trim()||id
  }
}
export function turnModelName(resolve,turn){
  return resolve(turn?.provider_id,turn?.served_model,turn?.served_model_name)
}

// Names are presentation metadata; never use them as connection identity.
export function createProviderDisplayResolver(providers=[]){
  const names=new Map(providers.map(p=>[p.id,p.name]))
  const clean=v=>typeof v==='string'?v.trim():''
  return (providerId,recordedName='')=>{
    if(!clean(providerId))return '—'
    return clean(recordedName)||clean(names.get(providerId))||clean(providerId)
  }
}

// Match provider management's visibility definition, including specialist models.
// A missing overview (or an older inventory-count payload) must not count hidden models.
export function enabledModelCount(providers=[]){
  return providers.filter(p=>p.enabled!==false).reduce((n,p)=>n+(p.models||[]).filter(m=>!m?.hidden).length,0)
}

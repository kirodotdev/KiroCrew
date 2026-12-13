/** Model-order UI primitives; only stable provider/model IDs are persisted. */
import {reorderModelIds} from './model_capability_json.mjs'

const identical=(a,b)=>a.length===b.length&&a.every((id,i)=>id===b[i])

/** Reorder visible slots only; hidden models keep their positions and metadata. */
export function reorderVisibleModelIds(allIds,visibleIds,sourceId,targetId,after=false){
  if(!Array.isArray(allIds)||!Array.isArray(visibleIds)||
     new Set(allIds).size!==allIds.length||new Set(visibleIds).size!==visibleIds.length)return null
  const validIds=new Set(allIds)
  if(visibleIds.some(id=>!validIds.has(id)))return null
  const moved=reorderModelIds(visibleIds,sourceId,targetId,after)
  if(!moved)return null
  const visible=new Set(visibleIds)
  let index=0
  const result=allIds.map(id=>visible.has(id)?moved[index++]:id)
  return identical(result,allIds)?null:result
}

/** Merge an optimistic provider-local order without ever dropping new model rows. */
export function orderedProviderModels(provider,overrides){
  const order=overrides?.[provider.id]
  if(!Array.isArray(order))return provider.models||[]
  const rows=provider.models||[]
  if(order.length!==rows.length||new Set(order).size!==rows.length)return rows
  const byId=new Map(rows.map(model=>[model.id,model]))
  if(byId.size!==rows.length||order.some(id=>!byId.has(id)))return rows
  return order.map(id=>byId.get(id))
}

/** Edge velocity is smooth and time-based. Container-local pixels/second. */
export function edgeScrollVelocity(y,top,bottom,margin=76,maxSpeed=840){
  if(bottom<=top)return 0
  const edge=Math.min(margin,(bottom-top)/2)
  if(y<top+edge){const t=Math.max(0,Math.min(1,(top+edge-y)/edge));return -maxSpeed*t*t}
  if(y>bottom-edge){const t=Math.max(0,Math.min(1,(y-(bottom-edge))/edge));return maxSpeed*t*t}
  return 0
}

/** One outstanding write per provider. Rapid drags coalesce to the latest order.
 * On failure the UI reverts to the last acknowledged backend order, and no
 * outdated request may subsequently overwrite a newer operation. */
export function createModelOrderQueue(save,render,error){
  const states=new Map()
  async function drain(providerId,state){
    if(state.running)return
    state.running=true
    try{
      while(!identical(state.saved,state.desired)){
        const order=[...state.desired]
        const expected=[...state.saved]
        try{await save(providerId,order,expected)}
        catch(cause){
          state.desired=[...state.saved]
          render(providerId,[...state.saved])
          error(providerId,cause)
          return
        }
        state.saved=order
      }
    }finally{state.running=false}
  }
  return {
    enqueue(providerId,baseline,order){
      if(identical(baseline,order))return false
      let state=states.get(providerId)
      if(!state){state={saved:[...baseline],desired:[...baseline],running:false};states.set(providerId,state)}
      // The parent may have reloaded after a model was added/removed or a
      // different client reordered this provider. An idle queue must adopt
      // that fresh baseline instead of repeatedly CAS-writing stale IDs.
      if(!state.running&&!identical(state.saved,baseline)){
        state.saved=[...baseline]
        state.desired=[...baseline]
      }
      state.desired=[...order]
      render(providerId,[...order])
      void drain(providerId,state)
      return true
    },
    displayed(providerId){return states.get(providerId)?.desired},
    pending(providerId){return Boolean(states.get(providerId)?.running)}
  }
}

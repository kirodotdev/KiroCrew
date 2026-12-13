// Single-flight latest-choice-wins queue. UI previews are synchronous; writes
// are serialized because mode is a single global setting in providers.json.
export function createModeSwitchQueue({write,preview,committed,failed}){
  let next=null,active=false,lastSaved=null
  async function drain(){
    if(active)return
    active=true
    try{
      while(next){
        const choice=next
        next=null
        try{
          const result=await write(choice)
          lastSaved=result?.mode||choice
          // A newer choice supersedes UI confirmation and notifications for
          // this write. Drain again, committing only the user's latest intent.
          if(!next)committed(lastSaved,result||{})
        }catch(error){
          if(!next)failed(error,lastSaved)
        }
      }
    }finally{active=false}
  }
  return {
    choose(choice){
      next={pack:String(choice.pack),policy:String(choice.policy)}
      preview(next)
      void drain()
    },
    get pending(){return active||!!next}
  }
}

export function optimisticMode(base,choice){
  const pack=(base?.catalog?.packs||[]).find(row=>row.id===choice.pack)
  const policy=pack?.policies?.find(row=>row.id===choice.policy)
  return {
    ...(base||{}),
    pack:choice.pack,
    policy:choice.policy,
    pack_label:pack?.display_name||choice.pack,
    pack_short_name:pack?.short_name||pack?.display_name||choice.pack,
    policy_label:policy?.display_name||choice.policy,
    policy_short_name:policy?.display_name?.replace(/ Type$/,'')||choice.policy
  }
}


// The backend emits both a per-policy last_route and a legacy recent_routes
// collection. The per-policy value also carries metadata-only Runtime Trace
// fallback when an optional TurnTelemetry projection is missing. Never infer
// task features from model calls or a terminal Run with no router signals.
export function selectRecentModeRoute(policy,routing,packId,policyId){
  const valid=row=>row&&row.pack===packId&&row.policy===policyId&&
    row.signals&&Object.values(row.signals).some(value=>typeof value==='number'&&Number.isFinite(value))
  const candidates=[]
  if(policy?.id===policyId&&valid(policy.last_route))candidates.push(policy.last_route)
  if(routing?.pack===packId&&Array.isArray(routing.recent_routes)){
    for(const row of routing.recent_routes)if(valid(row))candidates.push(row)
  }
  if(!candidates.length)return null
  // Stable tie: keep the policy-specific record, which is the canonical
  // per-Type projection and may include richer details.
  return candidates.reduce((latest,row)=>Number(row.timestamp||0)>Number(latest.timestamp||0)?row:latest)
}

// All enabled, installed packs participate in a single cross-pack Type chooser.
// Catalogue order, not a hard-coded list of seven product names, is canonical.
export function enumerateModeChoices(packs){
  const result=[]
  for(const pack of Array.isArray(packs)?packs:[]){
    if(!pack||pack.enabled===false)continue
    for(const policy of Array.isArray(pack.policies)?pack.policies:[]){
      if(!policy||!policy.id)continue
      result.push({pack,policy})
    }
  }
  return result
}

// A selected pack owns the default Type chooser. Cross-pack comparison must
// be an explicit opt-in; installed Dyna policies are not Tiga policies.
export function visibleModeChoices(packs,selectedPack,showAll=false){
  const choices=enumerateModeChoices(packs)
  return showAll?choices:choices.filter(row=>row.pack.id===selectedPack)
}

// The preview can be ahead of the persisted server setting. Never elide a
// reversal merely because the user clicked the old server/default Type while
// an earlier asynchronous write is still in flight.
export function shouldCommitModeChoice({selectedPack,selectedPolicy,targetPack,targetPolicy,pending=false}){
  return Boolean(pending||selectedPack!==targetPack||selectedPolicy!==targetPolicy)
}

// A ring is only useful for a small, complete distribution. Preserve reported
// shares, do not normalize incomplete or unknown evidence into a fabricated pie.
export function modelUsageSegments(rows){
  if(!Array.isArray(rows)||!rows.length||rows.length>8)return null
  const shares=rows.map(r=>typeof r?.share==='number'?r.share:NaN)
  if(shares.some(v=>!Number.isFinite(v)||v<0||v>1)||Math.abs(shares.reduce((a,b)=>a+b,0)-1)>.005)return null
  let start=0
  return shares.map((v,index)=>{const percent=v*100;const segment={percent,start,index};start+=percent;return segment}).filter(s=>s.percent>0)
}

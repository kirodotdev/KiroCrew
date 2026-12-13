// Presentation-only colors. A platform is the configured supplier, not a
// model author, product, credential, connection instance or routing identity.
export const PROVIDER_USAGE_PALETTE=Object.freeze({
  deepseek:'#4D82F3',moonshot:'#A7ACD1',xiaomi:'#FF6900',qwen:'#8965E8',
  zhipu:'#32B9D5',volcengine:'#E967A7',hunyuan:'#20A6A0',qianfan:'#5264C9',
  minimax:'#E85D68',stepfun:'#B6CE53',openai:'#45B989',anthropic:'#D49472',
  bedrock:'#F0B429',gemini:'#78B5F5',grok:'#D6DBE5',mistral:'#E64A28',
  cohere:'#C5A36B',groq:'#B64980',custom:'#84919F'
})
const aliases=Object.freeze({'xiaomi-tokenplan':'xiaomi','qwen-tokenplan':'qwen'})
function canonicalPlatform(id){
  const key=String(id||'').trim().toLowerCase()
  const platform=Object.hasOwn(aliases,key)?aliases[key]:key
  return Object.hasOwn(PROVIDER_USAGE_PALETTE,platform)?platform:null
}
const rgb=hex=>[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255)
const hex=values=>'#'+values.map(x=>Math.round(Math.max(0,Math.min(1,x))*255).toString(16).padStart(2,'0')).join('')
const mix=(a,b,t)=>a.map((v,i)=>v+(b[i]-v)*t)
const luminance=values=>values.reduce((sum,v,i)=>sum+[.2126,.7152,.0722][i]*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4),0)
const contrast=(a,b)=>{const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)}
function readable(color,background,dark){
  // Maintain graphical contrast on the two reference Crew surfaces, including
  // pale brands on light themes. Never set the label's text color to this tint.
  const target=dark?[1,1,1]:[0,0,0]
  for(let i=0;i<=100;i++){
    const candidate=hex(mix(color,target,i/100))
    if(contrast(rgb(candidate),background)>=3.2)return candidate
  }
  return hex(target)
}
function hash(value){let h=2166136261;for(const c of value){h^=c.codePointAt(0);h=Math.imul(h,16777619)}return h>>>0}
function themePair(base,model){
  const source=rgb(base),n=hash(String(model||''))
  // Bounded, deterministic shade/saturation variation. No assignment by rank,
  // active form, or currently visible models; labels remain the exact identity.
  const neutral=(source[0]+source[1]+source[2])/3
  const toned=mix(source,[neutral,neutral,neutral],((n>>>8)%9)*.025)
  const shift=(n%25-12)/60
  const tinted=mix(toned,shift<0?[0,0,0]:[1,1,1],Math.abs(shift))
  return {light:readable(tinted,rgb('#ffffff'),false),dark:readable(tinted,rgb('#303846'),true)}
}
export function createUsageColorResolver(providers=[]){
  const platforms=new Map(providers.map(p=>[p.id,canonicalPlatform(p.platform_id)||canonicalPlatform(p.preset_id)]))
  return row=>{
    const platform=platforms.get(row?.provider_id)||null
    return {...themePair(PROVIDER_USAGE_PALETTE[platform||'custom'],row?.model),platform}
  }
}
export const usageRowKey=row=>JSON.stringify([row?.provider_id||'',row?.model||''])
export const usageColorStyle=color=>({'--ka-usage-light':color.light,'--ka-usage-dark':color.dark})
export const OTHER_USAGE_COLOR=Object.freeze({light:'#66717f',dark:'#a0aab6'})
export const usageShare=row=>typeof row?.share==='number'&&Number.isFinite(row.share)&&row.share>=0&&row.share<=1?row.share:null
// The full list is authoritative. Only the display ring is aggregated. Never
// normalize unknown/incomplete shares or manufacture calls for the remainder.
export function usagePresentation(rows){
  const all=Array.isArray(rows)?rows:[]
  const sorted=[...all].sort((a,b)=>(usageShare(b)??-1)-(usageShare(a)??-1))
  const head=sorted.length>8?sorted.slice(0,7):sorted
  const tail=sorted.slice(head.length)
  const complete=all.length>0&&all.every(r=>usageShare(r)!==null)&&Math.abs(all.reduce((sum,r)=>sum+r.share,0)-1)<=.005
  const other=tail.length?{other:true,share:tail.every(r=>usageShare(r)!==null)?tail.reduce((sum,r)=>sum+r.share,0):null}:null
  return {head,tail,other,ringRows:complete?(other?[...head,other]:head):[]}
}

"""Real Chromium geometry checks for UI polish; no Crew or provider network calls."""
import json, os, subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
JS=r'''
import {readFileSync,readdirSync} from 'node:fs';
import {CSS} from './ui/styles.mjs';
import {WORKSPACE_CSS} from './ui/workspace.mjs';
import {accountView} from './ui/account_view.mjs';
import {enabledModelCount} from './ui/model_display.mjs';
function readAllUi(){const dir='./ui';return readdirSync(dir).filter(f=>f.endsWith('.mjs')).sort().map(f=>readFileSync(dir+'/'+f,'utf8')).join('');}
const src=readAllUi();
const dict=JSON.parse(readFileSync('./src/kiro_byo/locales/zh-CN.json','utf8'));
const tr=(k,v={})=>String(dict[k]??k).replace(/\{(v\d+)\}/g,(_,key)=>v[key]??'');
const Fragment=Symbol('Fragment');
function h(tag,props,...children){return typeof tag==='function'?tag({...props,children}):{tag,props,children}}
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function render(v){if(v==null||typeof v==='boolean')return '';if(Array.isArray(v))return v.map(render).join('');if(typeof v!=='object')return esc(v);if(v.tag===Fragment)return render(v.children);const attrs=Object.entries(v.props||{}).filter(([k,x])=>k!=='key'&&k!=='ref'&&!k.startsWith('on')&&x!=null&&x!==false).map(([k,x])=>` ${k==='className'?'class':k==='strokeWidth'?'stroke-width':k==='strokeDasharray'?'stroke-dasharray':k==='strokeDashoffset'?'stroke-dashoffset':k==='strokeLinecap'?'stroke-linecap':k}="${esc(k==='style'?Object.entries(x).map(([a,b])=>`${a}:${b}`).join(';'):x)}"`).join('');return `<${v.tag}${attrs}>${render(v.children)}</${v.tag}>`}
const Panel=({children,title,description,className=''})=>h('section',{className:'ka-panel '+className},h('div',{className:'ka-panel-head'},h('div',null,h('h2',null,title),h('p',null,description))),h('div',{className:'ka-panel-body'},children));
const Metrics=({items})=>h('div',{className:'ka-metrics',style:{'--cols':4}},...items.map(x=>h('div',{className:'ka-metric'},h('div',{className:'k'},x.k),h('div',{className:'v'},x.v))));
const LatencyTrend=()=>null;
const overview=src.slice(src.indexOf('function OverviewPage('),src.indexOf('\nfunction ProvidersPage('));
const O=new Function('h','Panel','Metrics','LatencyTrend','tr','tOptional','nfmt','pct','ms','modePackName','dot','enabledModelCount',overview+';return OverviewPage')(h,Panel,Metrics,LatencyTrend,tr,(k,f)=>dict[k]??f,String,String,String,()=> 'Tiga',()=>null,enabledModelCount);
const overviewMarkup=render(O({status:{providers:[{id:'xiaomi',name:'MiMo',models:[{id:'a'},{id:'b'}]}],overview:{provider_count:1,health:{state:'needs_integration'}},harness:{kiro_byo_selected:false},mode:{}},ops:{},onNavigate:()=>{}}));
const skeleton=src.slice(src.indexOf('function ColdPageSkeleton('),src.indexOf('\n}',src.indexOf('function ColdPageSkeleton('))+2);
const S=new Function('h','Fragment',skeleton+';return ColdPageSkeleton')(h,Fragment);
const rows=[{provider_id:'mimo',provider_name:'小米 MiMo / Xiaomi',state:'ok',billing_type:'personal_plan',quotas:[{label_id:'cycle',remaining_percent:13,used_count:3549016049,total_count:4100000000,unit:'Credits'}]},{provider_id:'qwen',provider_name:'阿里云百炼 / Qwen',preset_id:'qwen',product_id:'token-plan',state:'unsupported'}];
const A=(r)=>render(accountView({h,tr,tOptional:(k,f)=>dict[k]??f,nfmt:n=>Number(n).toLocaleString('zh-CN'),when:String,locale:'zh-CN',account:r,accounts:rows,onSelect:()=>{},onRefresh:()=>{}}));
const gallery=JSON.parse(readFileSync('./tests/fixtures/account_gallery_110.json','utf8'));
const accountGallery=[...gallery.map(c=>({title:c.title,markup:render(accountView({h,tr,tOptional:(k,f)=>dict[k]??f,nfmt:n=>Number(n).toLocaleString('zh-CN'),when:String,locale:'zh-CN',account:c.row,accounts:[c.row,...rows],onSelect:()=>{},onRefresh:()=>{}}))})),{title:'empty',markup:render(accountView({h,tr,tOptional:(k,f)=>dict[k]??f,nfmt:String,when:String,account:null,accounts:[],onSelect:()=>{},onRefresh:()=>{}}))}];
console.log(JSON.stringify({css:CSS+WORKSPACE_CSS,overview:overviewMarkup,accounts:rows.map(A),accountGallery,skeletons:Object.fromEntries(['overview','providers','models','modes','accounts','tasks','records','settings'].map(page=>[page,render(S({page}))]))}));
'''
fixture=json.loads(subprocess.check_output(['node','--input-type=module','-e',JS],cwd=ROOT,text=True))
count=0
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
 page=browser.new_page()
 for scheme in ('light','dark'):
  palette='--bg:#2d313d;--card:#323945;--panel:#2d323e;--text:#e0e5ed;--border:#485361;--accent:#9cc6d0;--ok:#a7c299;--input:#323945;--bg-hover:#3d4652' if scheme=='dark' else '--bg:#e9edf4;--card:#fff;--panel:#eef1f6;--text:#374151;--border:#c9ced7;--accent:#496e9b;--ok:#517a50;--input:#fff;--bg-hover:#e4e8ef'
  for width in (400,610,820,1040,1300):
   page.set_viewport_size({'width':width,'height':850})
   def show(markup,tab,loading=False):
    page.set_content(f'''<html lang="zh-CN"><style>html,body{{margin:0;height:100%;font-family:Arial,sans-serif}}#root{{height:100%;{palette}}}</style><div id="root" class="ka-root" data-ka-scheme="{scheme}" data-ka-page="{tab}" {'data-ka-loading="status"' if loading else ''}><div class="ka-app"><main class="ka-main"><div class="ka-shell"><div class="ka-content">{markup}</div></div></main></div></div></html>''')
    page.add_style_tag(content=fixture['css'])
   show(fixture['overview'],'overview')
   actual=page.evaluate('''()=>{const r=n=>n.getBoundingClientRect(),g=document.querySelector('.ka-setup-steps'),p=r(g.firstElementChild),a=[...g.querySelectorAll('.ka-setup-step')].map(r),b=r(g);return {full:Math.abs(p.width-b.width)<2,below:a.every(x=>x.top>=p.bottom-1),equal:a.every(x=>Math.abs(x.width-a[0].width)<2),inside:a.every(x=>x.left>=b.left-1&&x.right<=b.right+1),order:a[1].top>=a[0].top-1&&a[2].top>=a[1].top-1,colors:[...document.querySelectorAll('.ka-setup-step,.ka-setup-panel,.ka-metrics')].map(n=>getComputedStyle(n).borderTopColor)}}''')
   assert all(actual[k] for k in ['full','below','equal','inside','order']), (scheme,width,actual)
   assert len(set(actual['colors']))==1,(scheme,width,actual)
   count+=1
   if width==1040 and scheme=='light' and os.getenv('PREVIEW'): page.screenshot(path=os.getenv('PREVIEW'))
   for account in fixture['accounts']:
    show('<div class="ka-page ka-account-page"><section class="ka-panel fill ka-account-status"><div class="ka-panel-body">'+account+'</div></section></div>','accounts')
    actual=page.evaluate('''()=>{const w=document.querySelector('.ka-account-workspace'),d=document.querySelector('.ka-account-detail'),s=document.querySelector('.ka-account-sidebar'),ring=document.querySelector('.ka-account-ring');return {bounds:d.getBoundingClientRect().right<=w.getBoundingClientRect().right+1&&s.getBoundingClientRect().right<=w.getBoundingClientRect().right+1,visible:d.clientHeight>0,ring:ring?ring.getBoundingClientRect().width<=149:true,auth:!document.querySelector('.ka-account-auth-notice')||!ring}}''')
    assert all(actual.values()),(scheme,width,actual)
    count+=1
    if width==1300 and scheme=='light' and account==fixture['accounts'][0] and os.getenv('ACCOUNT_PREVIEW'): page.screenshot(path=os.getenv('ACCOUNT_PREVIEW'))
   for case in fixture['accountGallery']:
    show('<div class="ka-page ka-account-page"><section class="ka-panel fill ka-account-status"><div class="ka-panel-body">'+case['markup']+'</div></section></div>','accounts')
    actual=page.evaluate('''()=>{const w=document.querySelector('.ka-account-workspace'),d=document.querySelector('.ka-account-detail'),s=document.querySelector('.ka-account-sidebar'),c=document.querySelector('.ka-account-detail-content'),scroll=document.querySelector('.ka-account-detail-scroll'),u=document.querySelector('.ka-account-local-usage .ka-account-usage-grid'),r=n=>n.getBoundingClientRect();const cols=u?getComputedStyle(u).gridTemplateColumns.split(' ').length:0;return {bounds:r(d).right<=r(w).right+1&&r(s).right<=r(w).right+1,visible:d.clientHeight>0,inside:!c||r(c).width<=761&&r(c).left>=r(scroll).left-1&&r(c).right<=r(scroll).right+1,columns:!u||cols===(scroll.clientWidth<=225?1:scroll.clientWidth<=420?2:3)||cols===2&&scroll.clientWidth<=435,usage:!u||u.children.length===6,overflow:!scroll||scroll.scrollWidth<=scroll.clientWidth+2,contained:document.querySelector('.ka-content').scrollHeight<=document.querySelector('.ka-content').clientHeight+2&&r(w).bottom<=r(document.querySelector('.ka-content')).bottom+1,scrollPolicy:!scroll||['auto','scroll'].includes(getComputedStyle(scroll).overflowY),ring:[...d.querySelectorAll('.ka-account-ring')].every(n=>r(n).width<=149),borders:[...s.querySelectorAll('.ka-account-choice')].every(n=>getComputedStyle(n).borderTopColor===getComputedStyle(w).borderTopColor),reachable:!c||r(c).top>=r(scroll).top-1}}''')
    assert all(actual.values()),(case['title'],scheme,width,actual)
    count+=1
    if width==1300 and scheme=='light' and 'MiMo' in case['title'] and os.getenv('ACCOUNT_PREVIEW'): page.screenshot(path=os.getenv('ACCOUNT_PREVIEW'))
   for tab,skeleton in fixture['skeletons'].items():
    show('<div class="ka-shell-placeholder">'+skeleton+'</div>',tab,True)
    actual=page.evaluate('''()=>{const w=document.querySelector('.ka-cold-page');return {page:w.dataset.kaSkeletonPage,count:w.querySelectorAll('.ka-sk-bar').length,overflow:w.scrollWidth<=w.clientWidth+1,still:[...w.querySelectorAll('*')].every(n=>getComputedStyle(n).animationName==='none')}}''')
    assert actual['page']==tab and actual['count']>6 and actual['overflow'] and actual['still'],(scheme,width,tab,actual)
    count+=1
   # Scoped provider picker: the label's center must match the button's, not its left edge.
   show('<div class="ka-models-quiet"><div class="ka-model-actions"><div class="ka-quiet-inline-select ka-provider-filter-center"><div class="ka-select-wrap"><button class="ka-select-trigger"><span>所有供应商</span><span class="ka-select-arrow">▸</span></button></div></div><button class="ka-quiet-export">导出</button><button class="ka-quiet-import">导入</button></div></div>','models')
   assert page.evaluate('''()=>{let b=document.querySelector('.ka-select-trigger').getBoundingClientRect(),s=document.querySelector('.ka-select-trigger>span').getBoundingClientRect();return Math.abs(b.x+b.width/2-s.x-s.width/2)<1&&getComputedStyle(document.querySelector('.ka-select-trigger>span')).textAlign==='center'}'''),(scheme,width)
   count+=1
 browser.close()
print(f'PASS: {count} overview/account/provider-filter/cold-skeleton Chromium layout checks (offline render fixtures)')

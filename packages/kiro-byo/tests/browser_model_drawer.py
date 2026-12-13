"""Offline layout of actual model capability editor/toolbar, with deterministic hooks.
No Crew runtime or provider requests. Browser opens native disclosure elements.
"""
import json, os, subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
JS=r'''
import {readFileSync,readdirSync} from 'node:fs';
import {CSS} from './ui/styles.mjs';
import {WORKSPACE_CSS} from './ui/workspace.mjs';
import {workspaceCopy} from './ui/ux_locale_fallback.mjs';
function readAllUi(){const dir='./ui';return readdirSync(dir).filter(f=>f.endsWith('.mjs')).sort().map(f=>readFileSync(dir+'/'+f,'utf8')).join('');}
const src=readAllUi();
const section=src.slice(src.indexOf('const MODALITIES='),src.indexOf('function ModelsPage('));
const toolbar=src.slice(src.indexOf("h('div',{className:'ka-quiet-search-row ka-model-topbar'}"),src.indexOf("h('div',{className:'ka-model-workspace'}")).trim().replace(/,$/,'');
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const Fragment=Symbol(),h=(type,props,...children)=>({type,props:props||{},children});
const useState=initial=>[typeof initial==='function'?initial():initial,()=>{}],useRef=v=>({current:v}),useEffect=()=>{},useLayoutEffect=()=>{};
function render(v){if(v==null||typeof v==='boolean')return '';if(Array.isArray(v))return v.map(render).join('');if(typeof v!=='object')return esc(v);if(v.type===Fragment)return render(v.children);if(typeof v.type==='function')return render(v.type({...v.props,children:v.children}));const attrs=Object.entries(v.props).filter(([k,val])=>!['key','ref','style','children','tabIndex'].includes(k)&&!k.startsWith('on')&&val!=null&&val!==false&&typeof val!=='object'&&typeof val!=='function').map(([k,val])=>` ${k==='className'?'class':k==='strokeWidth'?'stroke-width':k==='strokeLinecap'?'stroke-linecap':k==='strokeLinejoin'?'stroke-linejoin':k}="${val===true?'':esc(val)}"`).join('');return `<${v.type}${attrs}>${render(v.children)}</${v.type}>`;}
const KSelect=({value,options})=>h('div',{className:'ka-select-wrap'},h('button',{className:'ka-select-trigger'},h('span',null,options.find(o=>o.value===value)?.label||value),h('span',{className:'ka-select-arrow'},'▸')));
const result={css:CSS+WORKSPACE_CSS,locales:{}};
for(const locale of ['zh-CN','zh-TW','en','ja','ko']){
 const dict=JSON.parse(readFileSync(`./src/kiro_byo/locales/${locale}.json`,'utf8'));
 const tr=(k,args={})=>String(workspaceCopy(k,locale)??dict[k]??k).replace(/\{(v\d+)\}/g,(_,key)=>args[key]??'');
 const model={id:'deepseek-v4-flash',name:'DeepSeek-V4.1-Flash',edit_revision:'rev1',task_types:['agent_chat'],capabilities:{context_window:1000000,max_output_tokens:393000,tool_use:true,input_modalities:['text','image'],output_modalities:['text'],reasoning:{thinking:{supported:true,can_disable:true},effort:{levels:['low','high','max']}}}};
 const editor=new Function('h','useState','useRef','useEffect','useLayoutEffect','KSelect','Modal','Fragment','tOptional','modelDisplayName','humanSize','labelModality','notifyCrewModeChanged',section+'\nreturn ModelCapabilityEditor')(h,useState,useRef,useEffect,useLayoutEffect,KSelect,()=>null,Fragment,(k,f)=>dict[k]||f,m=>m.name,n=>n===1000000?'1.0M':n===393000?'393K':String(n),String,()=>{});
 const bar=new Function('h','tr','KSelect','query','changeQuery','fileInput','importFile','providerId','changeProvider','providers','selectedRows','exportSelected','downloadTemplate','importBusy','return '+toolbar)(h,tr,KSelect,'',()=>{},{current:null},()=>{},'all',()=>{},[{id:'p',name:'DeepSeek'}],[],()=>{},()=>{},false);
 result.locales[locale]={toolbar:render(bar),drawer:render(editor({provider:{id:'p',name:'DeepSeek'},model,api:()=>{},tr,embedded:true,onClose:()=>{},onSaved:()=>{}})),directory:tr('model_workspace.directory'),capabilities:tr('model_workspace.capabilities')};
}
console.log(JSON.stringify(result));
'''
fixture=json.loads(subprocess.check_output(['node','--input-type=module','-e',JS],cwd=ROOT,text=True))
count=0
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
 page=browser.new_page()
 for locale,data in fixture['locales'].items():
  for theme in ('dark','light'):
   for w,h in ((1320,900),(1050,760),(980,660)):
    page.set_viewport_size({'width':w,'height':h})
    palette='--bg:#2d313d;--card:#323945;--panel:#2d323e;--text:#e0e5ed;--border:#485361;--accent:#9cc6d0;--ok:#a7c299;--input:#323945;--bg-hover:#3d4652' if theme=='dark' else '--bg:#e9edf4;--card:#fff;--panel:#eef1f6;--text:#374151;--border:#c9ced7;--accent:#496e9b;--ok:#517a50;--input:#fff;--bg-hover:#e4e8ef'
    # Real group/table/row nesting, including selected final rows and enough
    # suppliers to force independent catalogue scrolling.
    directory=''.join(f'<section class="ka-model-provider-group"><div class="ka-model-provider-head"><span>Provider {i}</span><span>1.0M / 393K</span><span>Thinking</span></div><div class="ka-model-v4-table"><div class="ka-model-v4-row">Model {i}-1</div><div class="ka-model-v4-row ka-model-active">Model {i}-2</div></div></section>' for i in range(12))
    html=f''' <html lang="{locale}"><style>html,body{{margin:0;height:100%;font-family:Arial,sans-serif}}#root{{height:100%;{palette}}}</style><div id="root" class="ka-root" data-ka-scheme="{theme}" data-ka-page="models"><div class="ka-app"><aside class="ka-side"></aside><main class="ka-main"><div class="ka-shell"><header class="ka-page-head"><div class="ka-page-copy"><h1>{data['directory']}</h1><p>Model configuration</p></div></header><div class="ka-content"><div class="ka-page ka-models-v4 ka-models-quiet">{data['toolbar']}<div class="ka-model-workspace"><section class="ka-model-directory"><h3 class="ka-model-pane-title">{data['directory']}</h3><div class="ka-model-catalog ka-model-v4-catalog">{directory}</div></section><section class="ka-model-detail-column"><h3 class="ka-model-pane-title">{data['capabilities']}</h3>{data['drawer']}</section></div></div></div></div></main></div></div></html>'''
    page.set_content(html);page.add_style_tag(content=fixture['css'])
    actual=page.evaluate('''()=>{const $=s=>document.querySelector(s),r=s=>$(s).getBoundingClientRect(),a=r('.ka-model-actions'),b=r('.ka-model-detail-column'),s=r('.ka-quiet-searchbox'),d=r('.ka-model-directory'),content=$('.ka-cap-drawer-content'),rect=content.getBoundingClientRect(),groups=[...content.querySelectorAll(':scope>.ka-cap-v4-section')];return {aligned:Math.abs(a.left-b.left)<1&&Math.abs(a.right-b.right)<1&&Math.abs(s.left-d.left)<1&&Math.abs(s.right-d.right)<1,scrollHeight:content.scrollHeight,clientHeight:content.clientHeight,groups:groups.length,allClosed:groups.every(g=>!g.open),allVisible:groups.every(g=>g.getBoundingClientRect().bottom<=rect.bottom+1),buttons:[...$('.ka-model-actions').querySelectorAll('button')].every(n=>n.scrollWidth<=n.clientWidth+1&&n.scrollHeight<=n.clientHeight+1),gutter:getComputedStyle(content).scrollbarGutter,filled:Math.abs(groups.at(-1).getBoundingClientRect().bottom-(rect.bottom-parseFloat(getComputedStyle(content).paddingBottom)))<2};}''')
    assert actual['aligned'] and actual['groups']==8 and actual['allClosed'] and actual['allVisible'] and actual['scrollHeight']<=actual['clientHeight']+1 and actual['buttons'] and actual['gutter']=='auto' and actual['filled'],(locale,theme,w,h,actual)
    if locale=='zh-CN' and theme=='dark' and w==1320 and os.getenv('PREVIEW'):page.screenshot(path=os.environ['PREVIEW'])
    # The directory title must not move even when its final row is reached.
    catalog=page.evaluate("""()=>{const n=document.querySelector('.ka-model-v4-catalog'),title=document.querySelector('.ka-model-directory>.ka-model-pane-title'),r=title.getBoundingClientRect().top,groups=[...n.querySelectorAll('.ka-model-provider-group')];const borders=groups.every(g=>{const row=g.querySelector('.ka-model-active'),c=getComputedStyle(row);return c.borderBottomWidth==='1px'&&c.borderBottomColor===c.borderTopColor});const separated=groups.slice(1).every((g,i)=>g.getBoundingClientRect().top>=groups[i].getBoundingClientRect().bottom+8);n.scrollTop=n.scrollHeight;return {borders,separated,scrolls:n.scrollTop>0,reachable:n.scrollTop+n.clientHeight>=n.scrollHeight-1,fixed:Math.abs(title.getBoundingClientRect().top-r)<1}}""")
    assert all(catalog.values()),(locale,theme,w,h,catalog)
    page.evaluate("document.querySelectorAll('.ka-cap-v4-section').forEach(e=>e.open=true)")
    expanded=page.evaluate("""()=>{const n=document.querySelector('.ka-cap-drawer-content'),fixed=[...document.querySelectorAll('.ka-model-detail-column>.ka-model-pane-title,.ka-cap-compact-head,.ka-cap-fixed-overview,.ka-cap-v4-heading')],before=fixed.map(e=>e.getBoundingClientRect().top);n.scrollTop=n.scrollHeight;return {overflow:n.scrollHeight>n.clientHeight,reachable:n.scrollTop+n.clientHeight>=n.scrollHeight-1,fixed:fixed.length===4&&fixed.every((e,i)=>Math.abs(e.getBoundingClientRect().top-before[i])<1)}}""")
    assert all(expanded.values()),(locale,theme,w,h,expanded)
    page.evaluate("document.querySelectorAll('.ka-cap-v4-section').forEach(e=>e.open=false)")
    collapsed=page.evaluate("()=>{const n=document.querySelector('.ka-cap-drawer-content');return n.scrollHeight<=n.clientHeight+1&&n.scrollTop===0}")
    assert collapsed,(locale,theme,w,h,'re-collapse')
    count+=1
 browser.close()
print(f'PASS: {count} model drawer layouts (collapsed fills, expanded scrolls, headers fixed, group borders intact, toolbar aligned)')

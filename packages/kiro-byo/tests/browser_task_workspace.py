"""Offline Chromium layout regression using TasksPage's actual render tree,
production CSS and locale dictionaries. Select controls use non-interactive DOM
fixtures; no Crew APIs, network calls or provider credentials are used.
"""
import json, os, subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
# Render the real task page and sidebar description with deterministic hook state.
JS=r'''
import {readFileSync,readdirSync} from 'node:fs';
import {createWarmReads} from './ui/perf_state.mjs';
import {CSS} from './ui/styles.mjs';
import {WORKSPACE_CSS} from './ui/workspace.mjs';
import {workspaceCopy} from './ui/ux_locale_fallback.mjs';
import {RECORD_SOURCE_GROUPS} from './ui/records_sync.mjs';
import {taskSourceCopy} from './ui/task_source_locale.mjs';
function readAllUi(){const dir='./ui';return readdirSync(dir).filter(f=>f.endsWith('.mjs')).sort().map(f=>readFileSync(dir+'/'+f,'utf8')).join('');}
const src=readAllUi();
const component=src.slice(src.indexOf('function TasksPage('),src.indexOf('\nfunction VideoJobRecords('));
const panel=src.slice(src.indexOf('function Panel('),src.indexOf('\nfunction Tabs('));
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function h(tag,props,...children){if(typeof tag==='function')return tag({...props,children});return {tag,props,children};}
function render(v){if(v==null||v===false||v===true)return '';if(Array.isArray(v))return v.map(render).join('');if(typeof v!=='object')return esc(v);return `<${v.tag}${Object.entries(v.props||{}).filter(([k,v])=>!['key','onClick','onChange'].includes(k)&&v!=null&&v!==false).map(([k,v])=>` ${k==='className'?'class':k}="${esc(v)}"`).join('')}>${v.children.map(render).join('')}</${v.tag}>`;}
const result={css:CSS+WORKSPACE_CSS,locales:{}};
for(const locale of ['zh-CN','zh-TW','en','ja','ko']){
 const dict=JSON.parse(readFileSync(`./src/kiro_byo/locales/${locale}.json`,'utf8'));
 const tr=(k,args={})=>String(workspaceCopy(k,locale)??(k==='records.group.chat'?taskSourceCopy(k,locale):dict[k]??k)).replace(/\{(v\d+)\}/g,(_,key)=>args[key]??'');
 const states=[{main_backend:'kiro-byo',tasks:[{id:'daily',name:locale==='zh-CN'?'每日时事新闻简报':'Daily briefing',enabled:true,last_history_cleared:true,model:'mimo-v2.6-flash',timezone:'Asia/Shanghai',approval_mode:'',hide_in_chat:false}],models:[{id:'mimo-v2.6-flash',name:'mimo-v2.6-flash',kind:'concrete'}],background:{model:'mimo-v2.6-flash'},form_decision:{mode:'ai',model:'mimo-v2.6-flash'}},'','','',true,false];
 const useState=()=>[states.shift(),()=>{}],useRef=v=>({current:v}),useCallback=f=>f,useEffect=()=>{};
 const KSelect=({value,options})=>h('div',{className:'ka-select-wrap'},h('button',{className:'ka-select-trigger'},h('span',null,options.find(o=>o.value===value)?.label||value),h('span',{className:'ka-select-arrow'},'▸')));
 const groups=RECORD_SOURCE_GROUPS;
 const TasksPage=new Function('h','tr','useState','useRef','useCallback','useEffect','KSelect','NavIcon','modelDisplayName','scheduleLabel','RECORD_SOURCE_GROUPS','warmReads',panel+component+'\nreturn TasksPage')(h,tr,useState,useRef,useCallback,useEffect,KSelect,()=>h('span',null,'✓'),m=>m.name,()=> '10:00',groups,createWarmReads(['tasks']));
 result.locales[locale]={task:render(TasksPage({})),sidebar:{title:workspaceCopy('sidebar.current_mode',locale),chip:workspaceCopy('sidebar.runtime',locale),nav:['overview','providers','models','modes','accounts','tasks','records','settings'].map(id=>workspaceCopy('sidebar.nav.'+id,locale)),health:tr('health.integration_required'),management:tr('ui.4989b5cf9483'),Tiga:workspaceCopy('mode.tiga.sidebar_description',locale),Dyna:workspaceCopy('mode.dyna.sidebar_description',locale),TigaMedium:workspaceCopy('mode.tiga.sidebar_description_medium',locale),DynaMedium:workspaceCopy('mode.dyna.sidebar_description_medium',locale),TigaCompact:workspaceCopy('mode.tiga.sidebar_description_compact',locale),DynaCompact:workspaceCopy('mode.dyna.sidebar_description_compact',locale)},title:tr('ui.3172b317f9fc'),subtitle:tr('ui.910413710270')};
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
    heights=[]
    for mode in ('Tiga','Dyna'):
     page.set_viewport_size({'width':w,'height':h})
     palette='--bg:#2d313d;--card:#323945;--panel:#2d323e;--text:#e0e5ed;--border:#485361;--accent:#9cc6d0;--ok:#a7c299;--input:#323945;--bg-hover:#3d4652' if theme=='dark' else '--bg:#e9edf4;--card:#fff;--panel:#eef1f6;--text:#374151;--border:#c9ced7;--accent:#496e9b;--ok:#517a50;--input:#fff;--bg-hover:#e4e8ef'
     side=data['sidebar']
     nav=''.join(f'<button class="ka-navbtn"><span class="ka-ic">◇</span><span class="ka-nav-label">{label}</span></button>' for label in side['nav'])
     html=f'''<html lang="{locale}"><style>html,body{{margin:0;height:100%;font-family:Arial,sans-serif}}#root{{height:100%;{palette}}}</style><div id="root" class="ka-root" data-ka-scheme="{theme}" data-ka-page="tasks"><div class="ka-app"><aside class="ka-side"><button class="ka-brand"><div class="ka-logo">◇</div><div class="ka-brand-copy"><b>Kiro BYO</b><small>ACP Harness · v0.11.0</small></div></button><div class="ka-side-status"><div class="ka-health-line"><div class="ka-row"><strong>{side['health']}</strong></div><span class="ka-muted">0.15.0-rc.6</span></div><div class="ka-quick"><span>2 Providers</span><span>5 Models</span><span>0 Requests</span><span>0 Errors</span></div></div><div class="ka-nav-title">{side['management']}</div><div class="ka-side-navwrap"><nav class="ka-nav">{nav}</nav></div><div class="ka-side-config"><div class="ka-side-config-title"><span class="ka-side-config-heading">{side['title']}</span><span class="ka-chip">{side['chip']}</span></div><div class="ka-side-config-mode">{mode}</div><div class="ka-side-config-desc"><span class="ka-side-copy-full">{side[mode]}</span><span class="ka-side-copy-medium">{side[mode+"Medium"]}</span><span class="ka-side-copy-compact">{side[mode+"Compact"]}</span></div></div></aside><main class="ka-main"><div class="ka-shell"><header class="ka-page-head"><div class="ka-page-copy"><h1>{data['title']}</h1><p>{data['subtitle']}</p></div></header><div class="ka-content">{data['task']}</div></div></main></div></div></html>'''
     page.set_content(html);page.add_style_tag(content=fixture['css'])
     actual=page.evaluate('''()=>{const $=s=>document.querySelector(s),r=s=>$(s).getBoundingClientRect(),delta=(a,b)=>Math.abs(a-b);const card=r('.ka-side-config'),desc=r('.ka-side-config-desc'),d=$('.ka-side-config-desc'),a=r('.ka-task-schedules'),b=r('.ka-task-models'),body=$('.ka-task-models>.ka-panel-body'),layout=$('.ka-task-dashboard-grid'),heads=[...layout.querySelectorAll(':scope>.ka-panel>.ka-panel-head')].map(n=>{let x=n.getBoundingClientRect(),p=n.parentElement.getBoundingClientRect();return [x.top-p.top,x.left-p.left]});return {height:card.height,navFits:[...document.querySelectorAll('.ka-navbtn')].every(n=>{let b=n.getBoundingClientRect(), l=n.lastElementChild.getBoundingClientRect(),wrap=r('.ka-side-navwrap');return b.bottom<=wrap.bottom+1&&b.top>=wrap.top-1&&b.height>=22&&l.right<=b.right+1&&l.bottom<=b.bottom+1}),noNavScroll:!['auto','scroll'].includes(getComputedStyle($('.ka-side-navwrap')).overflowY)&&!['auto','scroll'].includes(getComputedStyle($('.ka-nav')).overflowY),titleFits:r('.ka-side-config-title').right>=r('.ka-side-config-title .ka-chip').right-1,visible:desc.bottom<=card.bottom-3,scroll:d.scrollHeight<=d.clientHeight+1&&getComputedStyle(d).overflowY==='visible',headerAligned:heads.every(v=>delta(v[0],heads[0][0])<1&&delta(v[1],heads[0][1])<1),desktop:a.right<=b.left+1,aligned:delta(a.top,b.top)<1&&delta(a.bottom,b.bottom)<1,tiles:document.querySelectorAll('.ka-task-source-list').length,modelReachable:body.clientHeight>0&&body.scrollHeight>=body.clientHeight,labels:!layout.textContent.includes('task_workspace.models')};}''')
     assert actual['height']>0 and actual['visible'] and actual['scroll'] and actual['navFits'] and actual['noNavScroll'] and actual['titleFits'],(locale,theme,w,h,mode,actual)
     assert actual['headerAligned'] and actual['tiles']==0 and actual['modelReachable'] and actual['labels'],(locale,theme,w,h,mode,actual)
     if actual['desktop']: assert actual['aligned'],(locale,theme,w,h,mode,actual)
     heights.append(actual['height']);count+=1
     if locale=='en' and theme=='dark' and w==1050 and mode=='Dyna' and os.getenv('PREVIEW'):
      page.screenshot(path=os.environ['PREVIEW'])
    assert abs(heights[0]-heights[1])<1,(locale,theme,w,h,heights)
 browser.close()
print(f'PASS: {count} task/sidebar layout combinations (offline DOM fixtures)')

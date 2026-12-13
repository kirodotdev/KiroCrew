"""Render the actual plugin management component fragment with host-like CSS."""
import json, os, subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
JS=r'''
import {readFileSync,readdirSync} from 'node:fs';import {CSS} from './ui/styles.mjs';import {WORKSPACE_CSS} from './ui/workspace.mjs';
function readAllUi(){const dir='./ui';return readdirSync(dir).filter(f=>f.endsWith('.mjs')).sort().map(f=>readFileSync(dir+'/'+f,'utf8')).join('');}
const src=readAllUi();const section=src.slice(src.indexOf('  const modeCards='),src.indexOf('  // Source mode stays visible'));const picker=src.slice(src.indexOf('function PluginZipField('),src.indexOf('function SettingsPage('));
const h=(tag,props,...children)=>typeof tag==='function'?tag({...props,children}):({tag,props:props||{},children});
const render=new Function('h','tr','modePluginInfo','modePluginBusy','modePluginFiles','zipValidation','choosePluginZip','modePluginAction','modePluginMessage',picker+section+';return plugins');
const esc=x=>String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function html(v){if(v==null||typeof v==='boolean')return '';if(Array.isArray(v))return v.map(html).join('');if(typeof v!=='object')return esc(v);let attrs=Object.entries(v.props).filter(([k,x])=>k!=='key'&&!k.startsWith('on')&&x!=null&&x!==false).map(([k,x])=>` ${k==='className'?'class':k==='htmlFor'?'for':k}="${esc(k==='style'?Object.entries(x).map(([a,b])=>a.replace(/[A-Z]/g,m=>'-'+m.toLowerCase())+':'+b).join(';'):x)}"`).join('');return `<${v.tag}${attrs}>${v.children.map(html).join('')}</${v.tag}>`}
const cases={};for(const l of ['zh-CN','zh-TW','en','ja','ko']){const d=JSON.parse(readFileSync(`src/kiro_byo/locales/${l}.json`));const tr=(k,a={})=>d[k].replace(/\{(v\d+)\}/g,(_,v)=>a[v]??'');cases[l]=[true,false].map(all=>html(render(h,tr,{plugins:['gaia','dyna','tiga'].map(id=>({id,installed:all||id!=='gaia',enabled:all||id!=='gaia'}))},'',{},{},()=>{},()=>{},'')));}console.log(JSON.stringify({css:CSS+WORKSPACE_CSS,cases}));
'''
f=json.loads(subprocess.check_output(['node','--input-type=module','-e',JS],cwd=ROOT,text=True));count=0
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox']);page=browser.new_page()
 for l,cases in f['cases'].items():
  for theme in ('light','dark'):
   for width in (340,420,640,900):
    for markup in cases:
     page.set_viewport_size({'width':width+40,'height':800});page.set_content(f'<html lang="{l}"><style>html,body{{margin:0;font-family:Arial,sans-serif}}#root{{width:{width}px;--bg:#2d313d;--card:#323945;--text:#e0e5ed;--border:#485361;--accent:#9cc6d0}}{f["css"]}</style><div id="root" class="ka-root" data-ka-scheme="{theme}"><div class="ka-settings" style="display:block">{markup}</div></div></html>')
     result=page.evaluate('''()=>{const g=document.querySelector('.ka-plugin-grid'),a=[...g.children],r=n=>n.getBoundingClientRect(),cols=getComputedStyle(g).gridTemplateColumns.split(' ').length,inside=a.every(n=>r(n).left>=r(g).left-1&&r(n).right<=r(g).right+1&&n.scrollWidth<=n.clientWidth+2);return {cols,count:a.length,inside,equal:cols!==2||a.every(n=>Math.abs(r(n).height-r(a[0]).height)<1&&Math.abs(r(n).width-r(a[0]).width)<1),noScroll:g.scrollHeight<=g.clientHeight+1&&g.scrollWidth<=g.clientWidth+1,slot:!a[3].querySelector('button,input'),tworows:cols!==2||r(a[0]).top===r(a[1]).top&&r(a[2]).top===r(a[3]).top&&r(a[2]).top>r(a[0]).bottom}}''')
     assert result['count']==4 and all(result[k] for k in ('inside','equal','noScroll','slot','tworows')),(l,theme,width,result)
     if width>=640:assert result['cols']==2,(l,width,result)
     count+=1
     if l=='zh-CN' and theme=='dark' and width==900 and markup==cases[0] and os.getenv('PREVIEW'):page.locator('.ka-plugin-management').screenshot(path=os.environ['PREVIEW'])
 browser.close()
print(f'PASS: {count} plugin grid layout combinations (actual UI fragment; five languages)')

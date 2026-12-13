"""Optional Chromium regression: actual popup hooks and production CSS in a DOM fixture.
Run with Python Playwright and Chromium installed; no Crew or provider credentials.
"""
from pathlib import Path
from tests._ui_sources import read_all_ui
from playwright.sync_api import sync_playwright
import os
ROOT=Path(__file__).resolve().parents[1]
source=read_all_ui()
component=source[source.index('function taskSelectPlacement('):source.index('\nfunction ProviderForm(')]
css=(ROOT/'ui/styles.mjs').read_text().split('export const CSS=`',1)[1].rsplit('`',1)[0]
fixture='''<style>:root{--bg:#e9edf4;--card:#fff;--panel:#e9edf4;--text:#222;--border:#ccc;--accent:#357abf}html,body{margin:0;height:100%}#app{width:100%;height:100%}</style><div id="app" class="ka-root" data-ka-scheme="light"><div class="ka-task-dashboard"><section class="ka-panel fill ka-task-schedules" style="position:absolute;left:20px;top:80px;width:510px;height:300px"><div class="ka-panel-head"><h2>计划日程</h2></div><div class="ka-panel-body" id="panel"><div class="ka-task-card ka-task-console-job"><div style="height:65px">任务</div><div class="ka-task-console-model-row"><span>执行模型</span><div class="ka-select-wrap ka-select-floating" id="wrap"><button class="ka-select-trigger" id="trigger" aria-expanded="true">mimo-v2.6-flash <span class="ka-select-arrow"><svg width="14" height="14"><path d="M7 5 L14 10 L7 15 Z"/></svg></span></button><div class="ka-select-menu" id="menu" popover="manual" role="listbox" style="visibility:hidden"></div></div></div><p>高级执行设置</p></div></div></section></div></div>'''
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
    page=browser.new_page(viewport={'width':1050,'height':780})
    for theme,side,count in [('light','bottom',8),('dark','bottom',60),('dark','top',60)]:
        page.set_content(fixture);page.add_style_tag(content=css)
        result=page.evaluate('''({component,theme,side,count})=>{
          const panel=document.querySelector('#panel'),wrap=document.querySelector('#wrap'),menu=document.querySelector('#menu'),trigger=document.querySelector('#trigger'),app=document.querySelector('#app');app.dataset.kaScheme=theme; if(side==='top'){wrap.classList.add('ka-select-up');document.querySelector('.ka-task-schedules').style.top='340px'}
          const options=Array.from({length:count},(_,i)=>({value:String(i),label:'Model '+i}));options.forEach((o,i)=>{const b=document.createElement('button');b.className='ka-select-option';b.textContent=o.label;menu.appendChild(b)})
          let initial=[panel.scrollTop,panel.scrollHeight,panel.clientHeight,trigger.getBoundingClientRect().top];const effects=[],refs=[wrap,menu,trigger,true],states=[true,count-1];let closed=false;
          const useState=()=>[states.shift(),v=>{if(v===false)closed=true}],useRef=()=>({current:refs.shift()}),useEffect=()=>{},useLayoutEffect=fn=>effects.push(fn),h=(type,props,...children)=>({type,props,children});const tr=k=>k;
          const KSelect=new Function('useState','useRef','useEffect','useLayoutEffect','h','tr',component+'\\nreturn KSelect')(useState,useRef,useEffect,useLayoutEffect,h,tr);
          const tree=KSelect({value:String(count-1),options,floating:true,side,ariaLabel:'model'});const cleanup=effects[0]();effects[1]();
          const r=menu.getBoundingClientRect(),a=trigger.getBoundingClientRect(),last=menu.lastElementChild.getBoundingClientRect();const center=document.elementFromPoint(r.left+r.width/2,r.top+Math.min(r.height/2,30));const selectedVisible=last.top>=r.top-1&&last.bottom<=r.bottom+1;
          const out={initial,after:[panel.scrollTop,panel.scrollHeight,panel.clientHeight,a.top],placement:wrap.dataset.placement,native:menu.matches(':popover-open'),visible:menu.contains(center),selectedVisible,menuScroll:menu.scrollTop,menuTop:r.top,menuBottom:r.bottom,anchorTop:a.top,anchorBottom:a.bottom,scrollable:menu.scrollHeight>menu.clientHeight,closed};
          cleanup();return out;
        }''',{'component':component,'theme':theme,'side':side,'count':count})
        assert result['initial']==result['after'],result
        assert result['native'] and result['visible'] and result['selectedVisible'] and not result['closed'],result
        assert result['placement']==side,result
        if side=='top': assert result['menuBottom']<=result['anchorTop'],result
        else: assert result['menuTop']>=result['anchorBottom'],result
        if count==60: assert result['scrollable'] and result['menuScroll']>0,result
        print(theme,side,count,'PASS',result)
    browser.close()

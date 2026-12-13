"""Offline sidebar width regression, including host intrinsic-size defaults."""
import json, subprocess, os
from pathlib import Path
from html import escape
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
fixture=json.loads(subprocess.check_output(['node','--input-type=module','-e',"import {CSS} from './ui/styles.mjs';import {WORKSPACE_CSS} from './ui/workspace.mjs';import {WORKSPACE_COPY} from './ui/ux_locale_fallback.mjs';console.log(JSON.stringify({css:CSS+WORKSPACE_CSS,copy:WORKSPACE_COPY}));"],cwd=ROOT,text=True))
count=0
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
 page=browser.new_page()
 for loc,copy in fixture['copy'].items():
  for theme in ('light','dark'):
   for w,h in ((1400,850),(1200,820),(1100,720),(920,650),(950,620)):
    for mode in ('tiga','dyna','gaia'):
     page.set_viewport_size({'width':w,'height':h})
     buttons=''.join(f'<button class="ka-navbtn"><span class="ka-ic"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="6"/></svg></span><span class="ka-nav-label">{escape(copy["sidebar.nav."+key])}</span></button>' for key in ('overview','providers','models','modes','accounts','tasks','records','settings'))
     copies=''.join(f'<span class="ka-side-copy-{name}">{escape(copy["mode."+mode+".sidebar_description"+suffix])}</span>' for name,suffix in (("full",""),("medium","_medium"),("compact","_compact")))
     card=f'<div class="ka-side-config"><div class="ka-side-config-title"><span class="ka-side-config-heading">{copy["sidebar.current_mode"]}</span><span class="ka-chip">{copy["sidebar.runtime"]}</span></div><div class="ka-side-config-mode">{mode.title()}</div><div class="ka-side-config-desc">{copies}</div></div>'
     # Exercise host-like non-stretch defaults rather than only a clean page.
     page.set_content(f'''<style>html,body{{height:100%;margin:0;font-family:Arial,sans-serif}}nav{{justify-items:start;align-items:start}}button{{width:fit-content;max-width:max-content}}#root{{height:100%;--bg:#30343d;--text:#ddd;--card:#363b46;--panel:#343945;--border:#777;--accent:#8bcbd0}}</style><div id="root" class="ka-root" data-ka-scheme="{theme}" lang="{loc}"><div class="ka-app"><aside class="ka-side"><button class="ka-brand"><span class="ka-logo"></span><div class="ka-brand-copy"><b>Kiro BYO</b><small>ACP Harness · v0.11.0</small></div></button><div class="ka-side-status"><div class="ka-health-line"><div class="ka-row"><strong>Ready</strong></div><span class="ka-muted">0.15.0-rc.6</span></div><div class="ka-quick"><span>2</span><span>5</span><span>0</span><span>0</span></div></div><div class="ka-nav-title">Management</div><div class="ka-side-navwrap"><nav class="ka-nav">{buttons}</nav></div>{card}</aside><main class="ka-main"></main></div></div>''')
     page.add_style_tag(content=fixture['css'])
     result=page.evaluate('''()=>{let n=document.querySelector('.ka-nav'),w=document.querySelector('.ka-side-navwrap'),c=document.querySelector('.ka-side-config'),a=[...n.querySelectorAll('button')],r=e=>e.getBoundingClientRect();return {fit:a.every(b=>Math.abs(r(b).left-r(w).left)<1&&Math.abs(r(b).right-r(w).right)<1),aligned:Math.abs(r(c).left-r(w).left)<1&&Math.abs(r(c).right-r(w).right)<1,visible:r(a.at(-1)).bottom<=r(c).top+1,overflow:w.scrollHeight>w.clientHeight+1,descOverflow:document.querySelector('.ka-side-config-desc').scrollHeight>document.querySelector('.ka-side-config-desc').clientHeight+1,descFits:r(document.querySelector('.ka-side-config-desc')).bottom<=r(c).bottom-parseFloat(getComputedStyle(c).paddingBottom)+1,spare:Math.round(r(c).bottom-parseFloat(getComputedStyle(c).paddingBottom)-r(document.querySelector('.ka-side-config-desc')).bottom),lines:Math.round(r(document.querySelector('.ka-side-config-desc')).height/parseFloat(getComputedStyle(document.querySelector('.ka-side-config-desc')).lineHeight))}}''')
     assert result['fit'] and result['aligned'] and result['visible'] and not result['overflow'] and not result['descOverflow'] and result['descFits'],(loc,theme,w,h,mode,result)
     if theme=="dark": print(loc,w,h,mode,result["lines"],result["spare"])
     for i in range(8):
      page.evaluate('i=>{document.querySelectorAll(".ka-navbtn").forEach((b,j)=>b.classList.toggle("on",i===j))}',i)
      assert page.evaluate('()=>{const b=document.querySelector(".ka-navbtn.on").getBoundingClientRect(),n=document.querySelector(".ka-side-navwrap").getBoundingClientRect();return Math.abs(b.left-n.left)<1&&Math.abs(b.right-n.right)<1}')
     count+=1
 browser.close()
print(f'PASS: {count} sidebar layouts, {count*8} selected navigation states')

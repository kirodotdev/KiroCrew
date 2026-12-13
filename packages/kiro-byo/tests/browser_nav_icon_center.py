"""Check actual NavIcon geometry at multiple device scales in offline Chromium."""
import io, json, os, subprocess
from PIL import Image
from pathlib import Path
from html import escape
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
JS=r'''
import {readFileSync,readdirSync} from 'node:fs';
import {CSS} from './ui/styles.mjs';
import {WORKSPACE_CSS} from './ui/workspace.mjs';
import {WORKSPACE_COPY} from './ui/ux_locale_fallback.mjs';
function readAllUi(){const dir='./ui';return readdirSync(dir).filter(f=>f.endsWith('.mjs')).sort().map(f=>readFileSync(dir+'/'+f,'utf8')).join('');}
const src=readAllUi();
const code=src.slice(src.indexOf('const NAV_ICON_PATHS='),src.indexOf('function sidebarModeDetails'));
const h=(tag,props,...children)=>`<${tag}${Object.entries(props||{}).filter(([k])=>k!=='key').map(([k,v])=>` ${k==='className'?'class':k==='strokeWidth'?'stroke-width':k==='strokeLinecap'?'stroke-linecap':k==='strokeLinejoin'?'stroke-linejoin':k}="${v}"`).join('')}>${children.join('')}</${tag}>`;
const {NavIcon,keys}=new Function('h',code+';return {NavIcon,keys:Object.keys(NAV_ICON_PATHS)}')(h);
console.log(JSON.stringify({css:CSS+WORKSPACE_CSS,copy:WORKSPACE_COPY,icons:Object.fromEntries(keys.map(name=>[name,NavIcon({name,framed:true})]))}));
'''
f=json.loads(subprocess.check_output(['node','--input-type=module','-e',JS],cwd=ROOT,text=True))
count=0
raster=0
max_error=0.0
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
 for dpr in (1,1.25,1.5,2):
  page=b.new_page(device_scale_factor=dpr)
  for loc,copy in f['copy'].items():
   for theme in ('light','dark'):
    page.set_viewport_size({'width':1200,'height':820})
    buttons=''.join(f'<button class="ka-navbtn on"><span class="ka-ic">{icon}</span><span class="ka-nav-label">{escape(copy["sidebar.nav."+key])}</span></button>' for key,icon in f['icons'].items())
    page.set_content(f'''<style>html,body{{height:100%;margin:0;font-family:Arial,sans-serif}}svg{{vertical-align:baseline;margin:2px;transform:translateY(1px)}}#root{{height:100%;--bg:#30343d;--text:#ddd;--card:#363b46;--panel:#343945;--border:#777;--accent:#8bcbd0}}</style><div id="root" class="ka-root" data-ka-scheme="{theme}"><div class="ka-app"><aside class="ka-side"><div class="ka-side-navwrap"><nav class="ka-nav">{buttons}</nav></div></aside><main class="ka-main"></main></div></div>''')
    page.add_style_tag(content=f['css'])
    ms=page.evaluate('''()=>[...document.querySelectorAll('.ka-nav-pictogram')].map(svg=>{const ring=svg.querySelector('.ka-nav-ring'),g=svg.querySelector('.ka-nav-glyph'),bb=g.getBBox(),p=new DOMPoint(bb.x+bb.width/2,bb.y+bb.height/2).matrixTransform(g.getScreenCTM()),c=new DOMPoint(11,11).matrixTransform(ring.getScreenCTM()),r=svg.parentElement.getBoundingClientRect();return {dx:p.x-c.x,dy:p.y-c.y,wrapX:c.x-r.left-r.width/2,wrapY:c.y-r.top-r.height/2,w:r.width,h:r.height,visible:getComputedStyle(ring).visibility,border:getComputedStyle(svg.parentElement).borderLeftWidth}})''')
    assert len(ms)==8,ms
    for m in ms:
     assert max(abs(m[k]) for k in ('dx','dy','wrapX','wrapY'))<0.05,m
     assert m['w']==22 and m['h']==22 and m['visible']=='visible' and m['border']=='0px',m
    if loc=='zh-CN' and theme=='dark' and dpr==2 and os.getenv('PREVIEW'):page.locator('.ka-nav').screenshot(path=os.environ['PREVIEW'])
    if loc=='zh-CN' and theme=='dark':
     # Distinguish the two painted contours without altering geometry.
     page.add_style_tag(content='.ka-nav-pictogram{background:black!important;color:#00ffff!important}.ka-nav-ring{stroke:#ff0000!important;stroke-opacity:1!important;fill:none!important}.ka-nav-glyph{stroke:#00ffff!important}')
     for svg in page.locator('.ka-nav-pictogram').all():
      im=Image.open(io.BytesIO(svg.screenshot())).convert('RGB')
      def center(red):
       points=[]
       for y in range(im.height):
        for x in range(im.width):
         r,g,b=im.getpixel((x,y))
         if (r>70 and r>1.6*g and r>1.6*b) if red else (g>70 and b>70 and g>1.6*r and b>1.6*r): points.append((x,y))
       assert points
       return [(min(v[i] for v in points)+max(v[i] for v in points))/2 for i in (0,1)]
      a,c=center(True),center(False)
      err=max(abs(x-y) for x,y in zip(a,c));max_error=max(err,max_error)
      assert err<=1.0,(dpr,a,c)
      raster+=1
    page.evaluate('''()=>document.querySelectorAll('.ka-navbtn').forEach(b=>b.classList.remove('on'))''')
    assert page.evaluate('''()=>[...document.querySelectorAll('.ka-nav-ring')].every(r=>getComputedStyle(r).visibility==='hidden')''')
    count+=1
  page.close()
 b.close()
print(f'PASS: {count} layouts, {count*8} real glyph center checks; {raster} painted-stroke checks, max error {max_error} device px')

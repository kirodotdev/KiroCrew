"""Actual usage component + supplied Crew vendor React/CSS; no gateway/API.
Set CREW_ASSETS to the Crew static/dist/assets directory.
"""
import json
import os
from pathlib import Path
from tests._ui_sources import read_all_ui
import subprocess
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(os.environ['CREW_ASSETS']).resolve()
VENDOR = next(ASSETS.glob('vendor-react-*.js')).name
source = read_all_ui()
fragment = source[source.index('function UsageRing('):source.index('// One header slot')]
css = subprocess.check_output(['node', '--input-type=module', '-e',
    "import {CSS} from './ui/styles.mjs';import {WORKSPACE_CSS} from './ui/workspace.mjs';process.stdout.write(CSS+WORKSPACE_CSS)"], cwd=ROOT, text=True)
locales = {lang: json.loads((ROOT / f'src/kiro_byo/locales/{lang}.json').read_text()) for lang in ('zh-CN','zh-TW','en','ja','ko')}
script = f'''import * as vendor from '/assets/{VENDOR}';
import {{modelUsageSegments}} from '/ui/mode_switch.mjs';
import {{createUsageColorResolver,usageRowKey,usageColorStyle,usageShare,usagePresentation,OTHER_USAGE_COLOR,PROVIDER_USAGE_PALETTE}} from '/ui/provider_usage_colors.mjs';
const React=vendor._t();
const DOM=Object.values(vendor).find(x=>typeof x?.createRoot==='function')||vendor.__testReactDOM();
if(!React||!DOM)throw Error('Crew vendor React exports unavailable');
const {{createElement:h,useMemo,useState}}=React;
const locales={json.dumps(locales,ensure_ascii=False)};
let locale='zh-CN';const tr=(k,args={{}})=>locales[locale][k].replace(/\\{{(v\\d+)\\}}/g,(_,v)=>args[v]??'');
{fragment}
const root=DOM.createRoot(document.querySelector('#chart'));
window.renderChart=(language,theme,size,width)=>{{
 locale=language;const host=document.querySelector('.ka-root');host.dataset.kaScheme=theme;host.style.width=width+'px';host.style.height='650px';host.scrollTop=0;
 host.style.setProperty('--bg',theme==='dark'?'#303846':'#ffffff');host.style.setProperty('--card',theme==='dark'?'#303846':'#ffffff');host.style.setProperty('--text',theme==='dark'?'#e5ebf3':'#172131');host.style.setProperty('--border',theme==='dark'?'#566273':'#d6dde6');host.style.setProperty('--accent',theme==='dark'?'#9cc6d0':'#285e9a');
 const providers=Object.keys(PROVIDER_USAGE_PALETTE).map(id=>({{id,platform_id:id}}));
 const rows=Array.from({{length:size}},(_,i)=>({{provider_id:i===0?'qwen':i===1?'xiaomi':providers[i%providers.length].id,model:i===0?'qwen3.7-plus':i===1?'mimo-v2.6-pro':'model-'+i,calls:i===0?4:1,share:(i===0?4:1)/(size+3)}}));
 root.render(h(UsageDistribution,{{key:language+theme+size+width,rows,providers,usageLabel:r=>r.model}}));
}};'''
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox'])
    page = browser.new_page(viewport={'width':1100,'height':950})
    # Use in-document module URLs so the test never opens a network address.
    page.set_content(f'<html><style>body{{font-family:Arial,sans-serif;margin:24px}}{css}</style><div class="ka-root" style="padding:16px;height:650px;overflow:auto"><div class="ka-card-title">Model usage / 模型使用占比</div><div id="chart"></div></div></html>')
    vendor_source = (ASSETS / VENDOR).read_text()
    # Export the internal React DOM factory only in this isolated fixture.
    import re
    factory = re.search(r'([A-Za-z_$][\w$]*)=\w+\(\(e=>\{var t=\w+\(\);e\.createRoot=t\.createRoot,e\.hydrateRoot=t\.hydrateRoot\}\)\)', vendor_source).group(1)
    vendor_source += f'\nexport {{ {factory} as __testReactDOM }};' 
    import re
    dependency = re.search(r'from"\./(rolldown-runtime-[^"]+\.js)"', vendor_source).group(1)
    page.evaluate("""async ({fixture,vendor,vendorName,runtime,runtimeName,mode,colors})=>{
      const url=source=>URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
      const vendorUrl=url(vendor.replace('./'+runtimeName,url(runtime)));
      const code=fixture.replace('/assets/'+vendorName,vendorUrl).replace('/ui/mode_switch.mjs',url(mode)).replace('/ui/provider_usage_colors.mjs',url(colors));
      await import(url(code));
    }""", {'fixture':script,'vendor':vendor_source,'vendorName':VENDOR,'runtime':(ASSETS/dependency).read_text(),'runtimeName':dependency,'mode':(ROOT/'ui/mode_switch.mjs').read_text(),'colors':(ROOT/'ui/provider_usage_colors.mjs').read_text()})
    page.wait_for_function('typeof window.renderChart === "function"')
    count=0
    for language in locales:
        for theme in ('light','dark'):
            for width in (380,820):
                for size in (2,8,50):
                    page.mouse.move(1,1)
                    page.evaluate('args=>window.renderChart(...args)',[language,theme,size,width])
                    expected=min(size,7) if size>8 else size
                    page.wait_for_function('n=>document.querySelectorAll(".ka-usage-row").length===n',arg=expected)
                    result=page.evaluate('''()=>{const rows=[...document.querySelectorAll('.ka-usage-row')],segments=[...document.querySelectorAll('.ka-usage-segment')];return {colors:rows.map(r=>[getComputedStyle(r.querySelector('.ka-usage-swatch')).backgroundColor,getComputedStyle(r.querySelector('.ka-bar i')).backgroundColor]),strokes:segments.map(r=>getComputedStyle(r).stroke),fits:rows.every(r=>r.scrollWidth<=r.clientWidth+2),center:document.querySelector('.ka-usage-ring text')?.textContent}}''')
                    assert result['fits'] and result['center']==str(size),(language,theme,width,size,result)
                    assert all(a==b==c for (a,b),c in zip(result['colors'],result['strokes'])),result
                    assert result['colors'][0]!=result['colors'][1],result
                    page.locator('.ka-usage-row').first.hover()
                    page.wait_for_function('n=>document.querySelectorAll(".ka-usage-segment.is-dim").length===n',arg=len(result['strokes'])-1)
                    if size==50:
                        page.locator('.ka-usage-other').click();page.wait_for_function('document.querySelectorAll(".ka-usage-row").length===50')
                        page.locator('.ka-usage-other').click();page.wait_for_function('document.querySelectorAll(".ka-usage-row").length===7')
                    if language=='zh-CN' and theme=='dark' and width==820 and size==50 and os.environ.get('PREVIEW'):
                        page.mouse.move(1,1);page.evaluate("const root=document.querySelector('.ka-root');root.scrollTop=0;window.scrollTo(0,0);root.style.height=(document.querySelector('#chart').getBoundingClientRect().height+66)+'px'");page.locator('.ka-root').screenshot(path=os.environ['PREVIEW'])
                    count+=1
    browser.close()
print(f'PASS: {count} actual React usage component combinations; real Crew vendor React; 5 locales, 2 themes, 2 widths, 2/8/50 models, matching colors and expand/collapse/hover')

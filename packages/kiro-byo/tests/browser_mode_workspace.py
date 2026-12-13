"""Offline layout regression: production CSS, five locale dictionaries and representative form telemetry."""
import json, os, html
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
css=''.join((ROOT/'ui'/n).read_text().split('`',1)[1].rsplit('`',1)[0] for n in ['styles.mjs','workspace.mjs'])
forms={'tiga':['sky','multi','power','glitter'],'dyna':['miracle','flash','strong'],'gaia':['v1','v2','sv','ssv']}
count=0
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox']);page=browser.new_page()
 for locale in ['zh-CN','zh-TW','en','ja','ko']:
  d=json.loads((ROOT/'src/kiro_byo/locales'/f'{locale}.json').read_text())
  def t(k,**kw):
   v=d[k]
   for a,b in kw.items():v=v.replace('{'+a+'}',str(b))
   return html.escape(v)
  for pack,ids in forms.items():
   for form in ids:
    desc=t(f'mode.{pack}.{form}.short'); strategy=t(f'mode.{pack}.{form}.model_strategy')
    rows=[('ui.24575c56a20e',strategy),('ui.a9fab3668d6a',t('ui.74b0d1125be7')),('ui.9656348a5dfa',t('ui.4e3d02888833',v0=4)),('ui.7d3c79af948e',t('ui.03b9f476bce9')),('ui.bd31109c9bbc',t('mode.review_substantive')),('ui.2cb9f466c85d',t('ui.d78cde076b67'))]
    kv=''.join(f'<dt>{t(k)}</dt><dd>{v}</dd>' for k,v in rows)
    bars=''.join(f'<div class="ka-bar-row"><span>{t(k)}</span><div class="ka-bar"><i style="width:{v}%"></i></div><span>{v}%</span></div>' for k,v in zip(['ui.8a53ded169c6','ui.cc9c5d304794','ui.969642d75a78','ui.96a9697379e2','ui.689364eeecb4','ui.f4dcf66d6ca9'],[18,8,6,13,0,12]))
    stats=''.join(f'<div class="ka-mode-usage-stat"><span>{t(k)}</span><b>{v}</b></div>' for k,v in zip(['mode.actual_calls','ui.51991a5d111a','ui.3e3c8068bb0e','ui.4cbcfa332d26'],['1','1','0','6.79 s']))
    for populated in [True,False]:
     detail=f'<div class="ka-profile-bars">{bars}</div>' if populated else f'<div class="ka-mode-empty compact">{t("ui.e1cabbe0a0fd")}</div>'
     for theme in ['light','dark']:
      for w,h in [(1320,900),(1100,760),(980,660)]:
       page.set_viewport_size({'width':w,'height':h})
       palette='--bg:#2d313d;--card:#323945;--text:#e0e5ed;--border:#485361;--accent:#9cc6d0' if theme=='dark' else '--bg:#e9edf4;--card:#fff;--text:#374151;--border:#c9ced7;--accent:#496e9b'
       cards=''.join(f'<button class="ka-type-card"><div class="ka-type-name">{i.title()} Type</div><div class="ka-type-desc">{t(f"mode.{pack}.{i}.short")}</div><div class="ka-type-meta"><span class="ka-chip">{t(f"mode.{pack}.{i}.model_strategy")}</span></div></button>' for i in ids)
       page.set_content(f'''<html lang="{locale}"><style>html,body{{margin:0;height:100%;font-family:Arial,sans-serif}}#root{{height:100%;{palette}}}{css}</style><div id="root" class="ka-root" data-ka-scheme="{theme}" data-ka-page="modes"><div class="ka-app"><aside class="ka-side"></aside><main class="ka-main"><div class="ka-shell"><header class="ka-page-head"><div class="ka-page-copy"><h1>{pack.title()}</h1><p>{desc}</p></div></header><div class="ka-content"><div class="ka-page ka-mode-page"><div class="ka-mode-toolbar"><div>{pack.title()}</div></div><div class="ka-type-grid ka-type-grid-all" style="--ka-type-count:{len(ids)}">{cards}</div><div class="ka-mode-body"><section class="ka-panel fill ka-mode-detail"><div class="ka-panel-head"><div><h2>{t('mode.details_title')}</h2><p>{desc}</p></div></div><div class="ka-panel-body"><div class="ka-mode-detail-content"><dl class="ka-kv ka-mode-kv">{kv}</dl><div class="ka-sep"></div><div class="ka-card-title">{t('ui.8cb83534519e')}</div>{detail}</div></div></section><section class="ka-panel fill ka-mode-usage"><div class="ka-panel-head"><div><h2>{t('ui.d2e30f5367bc')}</h2><p>{t('ui.38d1cb640c3f',v0=form.title()+' Type')}</p></div></div><div class="ka-panel-body"><div class="ka-mode-usage-summary">{stats}</div><div class="ka-scroll ka-mode-usage-scroll"><div class="ka-sep"></div><div class="ka-card-title">{t('routing.r43_usage')}</div><div class="ka-r43-note">{t('mode.trace_sample',v0=1,v1=1)}</div><div class="ka-sep"></div><div class="ka-card-title">{t('ui.2e6e3c2d2418')}</div><div class="ka-usage-visual"><svg class="ka-usage-ring" viewBox="0 0 100 100"><circle cx="50" cy="50" r="39" fill="none" stroke="var(--ka-accent)" stroke-width="9"/><text x="50" y="54" text-anchor="middle" fill="currentColor">1</text></svg><div class="ka-usage-list"><div class="ka-usage-row"><div class="ka-usage-name">mimo-v2.6-flash</div><div class="ka-bar"><i style="width:100%"></i></div><span>100%</span><span>1</span></div></div></div><div class="ka-sep"></div><div class="ka-card-title">{t('ui.2cea0cbc55fa')}</div><div class="ka-recent-calls"><div class="ka-recent-call"><span>21:49:37</span><span>mimo-v2.6-flash</span><span>{t('ui.51991a5d111a')}</span><span>6.79 s</span></div></div></div></div></section></div></div></div></div></main></div></div></html>''')
       actual=page.evaluate('''()=>{const $=s=>document.querySelector(s),r=s=>$(s).getBoundingClientRect(),d=$('.ka-mode-detail'),b=$('.ka-mode-detail-content'),p=$('.ka-mode-detail>.ka-panel-body'),end=b.lastElementChild.getBoundingClientRect();return {headGap:r('.ka-mode-kv').top-r('.ka-mode-detail>.ka-panel-head').bottom,usageGap:r('.ka-mode-usage-summary').top-r('.ka-mode-usage>.ka-panel-head').bottom,room:d.getBoundingClientRect().bottom-parseFloat(getComputedStyle(d).paddingBottom)-end.bottom,scroll:p.scrollHeight>p.clientHeight+1,overflow:getComputedStyle(p).overflowY,body:p.clientHeight}}''')
       assert 0<=actual['headGap']<=13 and 0<=actual['usageGap']<=13,(locale,form,theme,w,h,actual)
       assert -2<=actual['room']<=3 and not actual['scroll'] and actual['overflow']=='visible',(locale,form,theme,w,h,populated,actual)
       count+=1
       if (locale,form,theme,w,h,populated)==('zh-CN','flash','light',1320,900,True) and os.getenv('PREVIEW'):page.locator('.ka-mode-body').screenshot(path=os.environ['PREVIEW'])
 browser.close()
print(f'PASS: {count} mode layout combinations (offline DOM fixtures)')

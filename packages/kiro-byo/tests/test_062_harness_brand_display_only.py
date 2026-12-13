"""Visible brand must not alter the stable Crew ACP/App identities."""
from __future__ import annotations
import json
import shutil
import subprocess
from pathlib import Path
from tests._ui_sources import read_all_ui
import pytest
from kiro_byo.host import model_labels as crew11_model_labels

ROOT=Path(__file__).resolve().parents[1]

def test_brand_metadata_and_wire_identity_are_separate():
    app=json.loads((ROOT/'app.json').read_text(encoding='utf-8'))
    assert app['displayName']=='Kiro BYO'
    assert app['name']=='kiro-byo'
    assert app['ui']['pages'][0]['label']=='Kiro BYO'
    assert app['ui']['pages'][0]['route']=='/kiro-byo'
    assert '/api/apps/kiro-byo/*' in app['permissions']['api']
    index=read_all_ui()
    assert "id==='kiro-byo'?'Kiro BYO'" in index
    assert "const APP='kiro-byo'" in index

def test_harness_brand_bridge_is_display_only():
    script=crew11_model_labels.block()
    assert 'function harnessBrandName()' in script
    assert "node.nodeValue.replace('kiro-byo', 'Kiro BYO')" in script
    assert 'harnessBrandName();' in script
    assert "'input[type=\"radio\"][value=\"kiro-byo\"]" in script
    assert "backend === 'kiro-byo' ? 'byo:core' : 'official'" in script

@pytest.mark.skipif(shutil.which('node') is None, reason='Node unavailable')
def test_embedded_host_patch_js_syntax(tmp_path):
    block=crew11_model_labels.block()
    content=block.split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    file=tmp_path/'bridge.js';file.write_text(content,encoding='utf-8')
    result=subprocess.run(['node','--check',str(file)],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0, result.stderr

@pytest.mark.browser
def test_crew_agent_harness_label_with_live_dom():
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    from kiro_byo.host.model_labels import _script
    source=_script({})
    js=source.split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=chromium,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            page.set_content('''<!doctype html><meta charset="utf-8"><div id="settings">
              <label id="byo-option"><input type="radio" name="backend" value="kiro-byo" checked><span>kiro-byo</span></label>
              <label><input type="radio" name="backend" value="kas"><span>Kiro Agent</span></label>
              </div><article class="msg"><span id="chat">kiro-byo</span></article>''')
            page.evaluate('(source) => { eval(source); }',js)
            page.wait_for_timeout(200)
            assert page.locator('#byo-option span').inner_text()=='Kiro BYO'
            assert page.locator('#byo-option input').get_attribute('value')=='kiro-byo'
            assert page.locator('#chat').inner_text()=='kiro-byo'
            # React can remount the row after the bridge booted.
            page.evaluate('''() => {document.getElementById('byo-option').outerHTML =
              '<label id="byo-option"><input type="radio" name="backend" value="kiro-byo"><span>kiro-byo</span></label>';}''')
            page.wait_for_timeout(200)
            assert page.locator('#byo-option span').inner_text()=='Kiro BYO'
            assert page.locator('#byo-option input').get_attribute('value')=='kiro-byo'
        finally:
            browser.close()

@pytest.mark.browser
def test_harness_third_visual_order_and_radio_semantics():
    """Third in the flex list, no DOM/radio/value mutation or unrelated edits."""
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    source=crew11_model_labels._script({})
    js=source.split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=chromium,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            page.set_content('''<!doctype html><meta charset="utf-8">
              <main><h1>代理运行框架</h1><section id="harnesses" style="display:flex;flex-direction:column;gap:8px">
              <label id="agent"><input type="radio" name="backend" value="kas"><span>Kiro Agent</span></label>
              <label id="cli"><input type="radio" name="backend" value="kiro"><span>Kiro CLI</span></label>
              <label id="strands"><input type="radio" name="backend" value="strands"><span>Strands</span></label>
              <label id="claude"><input type="radio" name="backend" value="claude"><span>Claude Code</span></label>
              <label id="byo"><input type="radio" name="backend" value="kiro-byo" checked><span>kiro-byo</span></label>
              <label id="goose"><input type="radio" name="backend" value="goose"><span>goose</span></label>
              </section><section id="other" style="display:flex;flex-direction:column">
              <label><input type="radio" name="subagent" value="kiro-byo"><span>kiro-byo</span></label>
              </section><article class="msg"><span id="chat">kiro-byo</span></article></main>''')
            page.evaluate('(source) => { eval(source); }', js)
            page.wait_for_function('''() => document.querySelector('#byo span').textContent === 'Kiro BYO'
               && document.querySelector('#byo').style.order === '-1' ''')
            assert page.locator('#harnesses > label').evaluate_all('''rows => rows.slice().sort((a,b) =>
                a.getBoundingClientRect().top - b.getBoundingClientRect().top).map(row => row.id)''') == [
                'agent','cli','byo','strands','claude','goose']
            assert page.locator('#harnesses > label').evaluate_all('rows => rows.map(r=>r.id)') == [
                'agent','cli','strands','claude','byo','goose']  # DOM untouched
            assert page.locator('#byo input').get_attribute('value') == 'kiro-byo'
            assert page.locator('#byo input').is_checked()
            page.locator('#strands input').check()
            assert page.locator('#strands input').is_checked()
            assert not page.locator('#byo input').is_checked()
            assert page.locator('#chat').inner_text() == 'kiro-byo'
            assert page.locator('#other label').evaluate('el => el.style.order') == ''
            # React-style remount with already-branded text must reapply ordering.
            page.evaluate('''() => { document.getElementById('byo').outerHTML =
              '<label id="byo"><input type="radio" name="backend" value="kiro-byo"><span>Kiro BYO</span></label>';}''')
            page.wait_for_function("() => document.getElementById('byo').style.order === '-1'")
        finally:
            browser.close()

@pytest.mark.browser
def test_harness_sort_block_layout_as_used_by_crew_settings():
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    js=crew11_model_labels._script({}).split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=chromium,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            page.set_content('''<div id="list" style="display:block">
              <label id="a"><input type="radio" value="kas"><span>Kiro Agent</span></label>
              <label id="b"><input type="radio" value="kiro"><span>Kiro CLI</span></label>
              <label id="c"><input type="radio" value="kiro-byo"><span>kiro-byo</span></label>
              </div>''')
            page.evaluate('(source) => { eval(source); }',js)
            page.wait_for_timeout(100)
            assert page.locator('#c').evaluate('el=>el.style.order') == '-1'
            assert page.locator('#list').evaluate('el=>getComputedStyle(el).display') == 'flex'
            assert page.locator('#c span').inner_text() == 'Kiro BYO'
        finally:
            browser.close()

@pytest.mark.browser
def test_harness_sort_crew_block_list_of_ten_cards_and_expanded_byo():
    """Realistic Crew card layout: a block stack with a details panel."""
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    js=crew11_model_labels._script({}).split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True, executable_path=chromium,
                                  args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            names=[('kas','Kiro Agent'),('kiro','Kiro CLI'),('strands','Strands'),
                   ('claude','Claude Code'),('codex','OpenAI Codex'),('copilot','GitHub Copilot CLI'),
                   ('deepseek','DeepSeek Harness'),('goose','goose'),('kiro-byo','kiro-byo'),('mimo','MiMo Code')]
            html='<!doctype html><meta charset="utf-8"><main><h1>代理运行框架</h1><div id="list" style="display:block">'
            for wire, name in names:
                extra='<div class="info">已安装，7 项功能</div>' if wire=='kiro-byo' else ''
                checked='checked' if wire=='kiro-byo' else ''
                html += f'<div class="card" id="item-{wire}"><label><input type="radio" name="backend" value="{wire}" {checked}>{name}</label>{extra}</div>'
            html+='</div><section id="other"><input type="radio" name="member" value="kiro-byo">kiro-byo</section><div class="msg">kiro-byo</div></main>'
            page.set_content(html)
            page.evaluate('(source) => eval(source)', js)
            page.wait_for_function("() => document.querySelector('#item-kiro-byo').style.order === '-1'")
            def visible():
                return page.locator('#list > .card').evaluate_all('''rows => rows.slice().sort((a,b) =>
                    a.getBoundingClientRect().top - b.getBoundingClientRect().top).map(row => row.id)''')
            assert visible()[:4] == ['item-kas','item-kiro','item-kiro-byo','item-strands']
            assert page.locator('#item-kiro-byo input').is_checked()
            assert page.locator('#item-kiro-byo input').get_attribute('value') == 'kiro-byo'
            assert page.locator('.msg').inner_text() == 'kiro-byo'
            page.evaluate('''() => { document.querySelector('#item-kiro-byo').outerHTML =
                '<div class="card" id="item-kiro-byo"><label><input type="radio" name="backend" value="kiro-byo">kiro-byo</label></div>'; }''')
            page.wait_for_function("() => document.querySelector('#item-kiro-byo').style.order === '-1'")
            assert visible()[2] == 'item-kiro-byo'
        finally:
            browser.close()

@pytest.mark.browser
def test_harness_sort_refuses_compound_form_with_non_harness_fields():
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    js=crew11_model_labels._script({}).split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True, executable_path=chromium,
                                  args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            page.set_content('''<div id="other" style="display:block">
              <label><input type="radio" value="kas">Kiro Agent</label>
              <label><input type="radio" value="kiro">Kiro CLI</label>
              <label><input type="radio" value="kiro-byo">Kiro BYO</label>
              <div id="extraneous">Additional unrelated page configuration</div>
            </div>''')
            page.evaluate('(source) => eval(source)', js)
            page.wait_for_timeout(120)
            assert page.locator('#other').evaluate('el=>getComputedStyle(el).display') == 'block'
            assert page.locator('#other > label').evaluate_all('rows => rows.every(row => !row.style.order)')
        finally:
            browser.close()

@pytest.mark.browser
def test_harness_sort_custom_button_cards_without_radio_value():
    """Crew can expose a full-card custom button rather than a native radio."""
    playwright=pytest.importorskip('playwright.sync_api')
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium: pytest.skip('Chromium unavailable')
    js=crew11_model_labels._script({}).split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=chromium,
                                  args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            names=['Kiro Agent','Kiro CLI','Strands','Claude Code','OpenAI Codex',
                   'GitHub Copilot CLI','DeepSeek Harness','goose','Kiro BYO','MiMo Code']
            rows=''.join(f'<div class="choice" id="c{i}"><button type="button">{name}</button></div>'
                         for i,name in enumerate(names))
            page.set_content(f'<h1>代理运行框架</h1><section id="list">{rows}</section>')
            page.evaluate('(source)=>eval(source)',js)
            page.wait_for_function('''() => document.querySelector('#list').getAttribute('data-kiro-byo-harness-sorted') === '1' ''')
            visible=page.locator('#list > .choice').evaluate_all('''rows => rows.slice().sort((a,b) =>
                    a.getBoundingClientRect().top-b.getBoundingClientRect().top).map(r=>r.id)''')
            assert visible[:4] == ['c0','c1','c8','c2']
            assert page.locator('#c8 button').inner_text() == 'Kiro BYO'
            assert page.locator('#list > .choice').evaluate_all('''rows=>rows.map(r=>r.id)''') == [f'c{i}' for i in range(10)]
        finally:
            browser.close()

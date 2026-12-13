"""Core Chat picker must retain BYO provider grouping without a Mode Type.

Tests keep Crew's authored model IDs and option-click handlers unchanged.
The browser smoke is optional on build agents without Chromium/Playwright.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_byo.host import model_labels as crew11_model_labels
from kiro_byo.paths import use_app_home


@pytest.mark.skipif(shutil.which("node") is None, reason="Node unavailable")
def test_core_picker_bridge_has_valid_js_and_explicit_backend_guard(tmp_path: Path):
    # The picker heading is locale-resolved; pin zh-CN so the Chinese
    # assertion does not depend on the machine's ambient UI preference.
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "providers.json").write_text(
        json.dumps({"preferences": {"ui_language": "zh-CN"}}), encoding="utf-8"
    )
    with use_app_home(tmp_path):
        block = crew11_model_labels.block()
    start = block.index('<script id="kiro-byo-crew11-model-labels">')
    start = block.index('>', start) + 1
    end = block.index('</script>', start)
    script = block[start:end]
    source = tmp_path / 'core_picker_bridge.js'
    source.write_text(script, encoding='utf-8')
    result = subprocess.run(['node', '--check', str(source)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "backend === 'kiro-byo' ? 'byo:core' : 'official'" in script
    assert "activeCatalogueKey === 'byo:core'" in script
    assert "data-kiro-byo-crew11-auto" in script
    assert '具体模型·按提供方选择' in block
    assert 'kiro_byo_provider_group' in script


def test_core_picker_browser_seams_when_available():
    playwright = pytest.importorskip('playwright.sync_api')
    browser_exe = shutil.which('chromium') or shutil.which('chromium-browser')
    if not browser_exe:
        pytest.skip('Local Chromium not installed')
    from kiro_byo.host.model_labels import _script

    # Run the app's script after the DOM exists; a real Crew deployment embeds
    # the identical block in its index.html and supplies native option buttons.
    source = _script({})
    js_start = source.index('<script id="kiro-byo-crew11-model-labels">')
    js_start = source.index('>', js_start) + 1
    js_end = source.index('</script>', js_start)
    js = source[js_start:js_end]
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=browser_exe, args=['--no-sandbox','--disable-dev-shm-usage'])
            try:
                for backend, with_type in [('kiro-byo', False), ('kiro-byo', True), ('kiro', False)]:
                    page = browser.new_page()
                    models = [{'model_name':'mimo-v2.6-flash', 'kiro_byo_provider_group':'小米 MiMo / Xiaomi'},
                              {'model_name':'mimo-v2.6-pro', 'kiro_byo_provider_group':'小米 MiMo / Xiaomi'}]
                    if with_type:
                        models.insert(0, {'model_name':'kiro-byo-type:tiga:multi'})
                    page.set_content('''<!doctype html><meta charset="utf-8">
                    <div data-testid="composer-model-chip" data-model-id="mimo-v2.6-flash"><span class="truncate">mimo-v2.6-flash</span></div>
                    <div role="dialog"><input type="text" placeholder="Filter"><div role="listbox"><div class="flex flex-col">
                    <button role="option"><span data-model-id="auto">auto</span><span>默认</span></button>
                    ''' + ('''<button role="option"><span data-model-id="kiro-byo-type:tiga:multi">Multi</span></button>''' if with_type else '') + '''
                    <button role="option"><span data-model-id="mimo-v2.6-flash">mimo-v2.6-flash</span></button>
                    <button role="option"><span data-model-id="mimo-v2.6-pro">mimo-v2.6-pro</span></button>
                    </div></div></div>''')
                    page.evaluate('''([backend, models]) => { window.fetch = async url => {
                        if (String(url).startsWith('/api/models')) return {ok:true,json:async()=>models};
                        if (String(url).startsWith('/api/config/kirocrew')) return {ok:true,json:async()=>({agent:{acp_backend:backend}})};
                        return {ok:false,status:404,json:async()=>[]};
                    }; }''', [backend, models])
                    page.evaluate('(source) => { eval(source); }', js)
                    page.wait_for_timeout(400)
                    result = page.evaluate('''() => {
                        const auto = document.querySelector('[data-model-id="auto"]').closest('button');
                        return {hidden:auto.hasAttribute('data-kiro-byo-crew11-auto'),
                                inert:auto.hasAttribute('inert'),
                                groups:[...document.querySelectorAll('[data-kiro-byo-provider-group]')].map(x=>x.getAttribute('data-kiro-byo-provider-group')),
                                models:[...document.querySelectorAll('button[role="option"] [data-model-id]')].map(x=>x.getAttribute('data-model-id'))};
                    }''')
                    if backend == 'kiro-byo':
                        assert result['hidden'] and result['inert'], result
                        assert result['groups'] == ['小米 MiMo / Xiaomi'], result
                        assert {'mimo-v2.6-flash','mimo-v2.6-pro'} <= set(result['models']), result
                    else:
                        assert not result['hidden'] and not result['inert'] and not result['groups'], result
                    page.close()
            finally:
                browser.close()
    except (FileNotFoundError, OSError) as error:
        pytest.skip(f'Chromium unavailable: {error}')

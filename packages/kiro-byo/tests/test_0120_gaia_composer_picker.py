"""Gaia picker uses Crew RC1's authored rows; no changes to wire IDs or selection."""
import shutil
import pytest
from kiro_byo.host.model_labels import _script, gaia_picker_descriptions

FORMS=('v1','v2','sv','ssv')

def test_gaia_picker_locale_complete():
    data=gaia_picker_descriptions()
    assert set(data)=={'zh-CN','zh-TW','en','ja','ko'}
    for descriptions in data.values():
        assert tuple(descriptions)==FORMS
        assert all(v.count(' | ')==1 for v in descriptions.values())

@pytest.mark.parametrize('installed_labels',[False,True])
def test_gaia_picker_native_row_and_live_locale( installed_labels):
    playwright=pytest.importorskip('playwright.sync_api')
    exe=shutil.which('chromium') or shutil.which('chromium-browser')
    if not exe: pytest.skip('Local Chromium unavailable')
    labels={f'kiro-byo-type:gaia:{f}':{'short':f.title()+' Type','full':'Gaia · '+f.title()} for f in FORMS} if installed_labels else {}
    script=_script(labels).split('>',1)[1].rsplit('</script>',1)[0]
    # Match the direct-child description span in Crew 0.16 RC1's bundled ModelDropdownList.
    rows=''.join(f'<button role="option" data-choice="{f}"><div class="flex items-center gap-2"><span class="flex"><span data-model-id="kiro-byo-type:gaia:{f}">{f.title()} Type</span><span data-model-id-hint="true">kiro-byo-type:gaia:{f}</span><span class="check">✓</span></span></div><span class="text-[12px] text-muted leading-tight break-words">原短描述</span></button>' for f in FORMS)
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=exe,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page()
            page.set_content('<html lang="zh-CN"><body><button data-testid="composer-model-chip" data-model-id="kiro-byo-type:gaia:v1"><span class="truncate">kiro-byo-type:gaia:v1</span></button><div role="dialog"><input type="text"><div role="listbox"><div>'+rows+'<button role="option"><span data-model-id="ordinary">ordinary</span><span class="leading-tight break-words">unchanged</span></button></div></div></div></body></html>')
            page.evaluate('''() => { window.fetch=async()=>({ok:false}); window.chosen=[];document.querySelectorAll('[data-choice]').forEach(b=>b.addEventListener('click',()=>window.chosen.push(b.dataset.choice))); }''')
            page.evaluate('(s)=>eval(s)',script)
            for loc, descriptions in gaia_picker_descriptions().items():
                page.evaluate('(loc)=>document.documentElement.lang=loc',loc)
                for form in FORMS:
                    row=page.locator(f'[data-choice="{form}"]')
                    playwright.expect(row.locator('[data-model-id]')).to_have_text(form.upper()+' Type')
                    playwright.expect(row.locator(':scope > span.leading-tight')).to_have_text(descriptions[form])
                    playwright.expect(row.locator('.check')).to_have_text('✓')
                    assert row.locator('[data-model-id]').get_attribute('data-model-id')==f'kiro-byo-type:gaia:{form}'
            page.locator('[data-choice="ssv"]').click()
            assert page.evaluate('window.chosen')==['ssv']
            assert page.locator('[data-model-id="ordinary"]').locator('..').locator(':scope > span.leading-tight').inner_text()=='unchanged'
        finally:
            browser.close()

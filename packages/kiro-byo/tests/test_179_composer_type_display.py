"""Regression: hide redundant type ID captions and use Type name on chat chip."""
import shutil
import pytest
from kiro_byo.host.model_labels import block


@pytest.mark.parametrize('caption', ['kiro-byo-type:tiga:multi', 'byo:tiga:multi', 'Tiga · Multi'])
def test_composer_type_display(caption):
    pw = pytest.importorskip('playwright.sync_api')
    exe = shutil.which('chromium') or shutil.which('chromium-browser')
    if not exe:
        pytest.skip('Chromium unavailable')
    wire = 'kiro-byo-type:tiga:multi'
    labels = {wire: {'short':'Multi Type', 'full':'Tiga · Multi', 'group':'Type'}}
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True, args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page = browser.new_page()
            page.set_content('''<button data-testid="composer-model-chip" title="Tiga · Multi" aria-label="kiro-byo-type:tiga:multi"><span class="truncate">Tiga · Multi</span></button>
              <div role="dialog"><input type="text"><div role="listbox"><div>
              <button role="option" id="type" aria-selected="true"><span data-model-id="kiro-byo-type:tiga:multi">Multi Type</span><span id="caption">''' + caption + '''</span><svg id="check" width="12" height="12"></svg><span id="desc">Intelligent routing</span></button>
              <button role="option" id="concrete"><span data-model-id="qwen4-max">Qwen</span><span id="concrete-caption">qwen4-max</span></button>
              </div></div></div><div class="prose">kiro-byo-type:tiga:multi</div>''')
            page.evaluate('''() => {window.fetch = async () => ({ok:false,status:404,json:async()=>[]});}''')
            rendered = block(labels)
            script = rendered.split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
            css = rendered.split('<style id="kiro-byo-crew11-picker-groups">',1)[1].split('</style>',1)[0]
            page.add_style_tag(content=css)
            page.evaluate('(s)=>eval(s)', script)
            chip = page.locator('[data-testid="composer-model-chip"]')
            pw.expect(chip).to_have_text('Multi Type')
            pw.expect(chip).to_have_attribute('title','Multi Type')
            pw.expect(chip).to_have_attribute('aria-label','Multi Type')
            pw.expect(page.locator('#caption')).to_be_hidden()
            pw.expect(page.locator('#check')).to_be_visible()
            pw.expect(page.locator('#desc')).to_be_visible()
            pw.expect(page.locator('#concrete-caption')).to_be_visible()
            pw.expect(page.locator('#type [data-model-id]')).to_have_attribute('data-model-id',wire)
            pw.expect(page.locator('.prose')).to_have_text(wire)
            # React may recycle the same caption element for a description.
            page.locator('#caption').evaluate('(el)=>{el.textContent="New description"}')
            pw.expect(page.locator('#caption')).to_be_visible()
            # Re-render with a raw wire ID, then a concrete model name.
            chip.locator('span').evaluate('(el)=>{el.textContent="byo:tiga:multi"}')
            pw.expect(chip).to_have_text('Multi Type')
            chip.locator('span').evaluate('(el)=>{el.textContent="qwen4-max"}')
            pw.expect(chip).to_have_text('qwen4-max')
        finally:
            browser.close()

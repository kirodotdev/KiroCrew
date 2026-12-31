/** Real-browser evidence: closing a file tab over inline comments that a full
 *  localStorage refused to store asks first; once they are stored it closes.
 *
 * Drives website/capture/comment-save-refused-close.html (the REAL MarkdownPanel
 * over a fetch stub). Asserted per theme:
 *  1-full: ?storage=full. Add a comment, close the tab: the discard question
 *          shows and the tab stays open.
 *  2-ok:   ?storage=ok. Add a comment, close the tab: it closes unasked.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6826 --strictPort    # in another shell (website/)
 *   node scripts/capture-comment-save-refused-close.mjs http://127.0.0.1:6826 ../temp-screenshots/comment-save-refused
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6826'
const OUT = process.argv[3] || '../temp-screenshots/comment-save-refused'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`)
  if (!ok) failures++
}

async function addComment(page, word, text) {
  const para = page.getByText(/The rollout starts/)
  await para.waitFor({ state: 'visible', timeout: 15000 })
  await para.evaluate((el, w) => {
    const node = el.firstChild
    const start = node.data.indexOf(w)
    const range = document.createRange()
    range.setStart(node, start)
    range.setEnd(node, start + w.length)
    const sel = window.getSelection()
    sel.removeAllRanges()
    sel.addRange(range)
    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
  }, word)
  const box = page.getByLabel('Comment on the selected text')
  await box.fill(text)
  await page.getByLabel('Add comment').click()
  await page.getByText(text).first().waitFor({ state: 'visible' })
}

/** The host's close, as the side panel's tab x calls it (`requestClose`). */
async function closeTab(page) {
  await page.getByTestId('close-tab').click()
  await page.getByText('Discard your unsaved comment?').or(page.getByTestId('tab-closed')).first()
    .waitFor({ state: 'visible', timeout: 8000 }).catch(() => {})
}

for (const theme of ['dark', 'light']) {
  for (const storage of ['full', 'ok']) {
    const page = await browser.newPage({ viewport: { width: 760, height: 560 } })
    page.on('pageerror', e => { console.error(`[${theme}/${storage}] pageerror:`, e.message); failures++ })
    await page.goto(`${BASE}/capture/comment-save-refused-close.html?theme=${theme}&storage=${storage}`, { waitUntil: 'networkidle' })
    await addComment(page, 'two pilot teams', 'Name the two teams.')
    const storedTexts = await page.evaluate(() => Object.values(JSON.parse(localStorage.getItem('mc-comment-drafts') ?? '{}')).flat().map(c => c.text))
    check(`[${theme}/${storage}] stored ${JSON.stringify(storedTexts)}`, storage === 'full' ? storedTexts.length === 0 : storedTexts[0] === 'Name the two teams.')
    await closeTab(page)
    if (storage === 'full') {
      const ask = page.getByText('Discard your unsaved comment?')
      await ask.waitFor({ state: 'visible', timeout: 5000 }).catch(() => {})
      const asked = await ask.isVisible()
      if (!asked) console.log(`[${theme}/full] tab-closed visible: ${await page.getByTestId('tab-closed').isVisible()}`)
      check(`[${theme}/full] asks before closing`, asked)
      await page.waitForTimeout(300)
      await page.screenshot({ path: `${OUT}/1-full-asks-${theme}.png` })
    } else {
      const closed = page.getByTestId('tab-closed')
      await closed.waitFor({ state: 'visible', timeout: 5000 }).catch(() => {})
      check(`[${theme}/ok] closes unasked`, await closed.isVisible())
    }
    await page.close()
  }
}
await browser.close()
console.log(failures ? `${failures} failure(s)` : 'all checks passed')
process.exit(failures ? 1 : 0)

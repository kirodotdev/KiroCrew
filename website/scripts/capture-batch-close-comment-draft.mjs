/** Real-browser evidence: the side panel's Close all tabs asks before it drops
 *  a file tab's open comment draft, and Cancel keeps every tab.
 *
 * Drives website/capture/batch-close-comment-draft.html (the REAL SidePanel
 * with two real file tabs over a fetch stub). Per theme: type a comment on a
 * phrase in rollout.md without adding it, pick Close all tabs from the
 * notes.md tab's menu, and screenshot what follows.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6827 --strictPort    # in another shell (website/)
 *   node scripts/capture-batch-close-comment-draft.mjs http://127.0.0.1:6827 ../temp-screenshots/batch-close-comment-draft
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6827'
const OUT = process.argv[3] || '../temp-screenshots/batch-close-comment-draft'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`)
  if (!ok) failures++
}

for (const theme of ['dark', 'light']) {
  const page = await browser.newPage({ viewport: { width: 760, height: 560 } })
  page.on('pageerror', e => { console.error(`[${theme}] pageerror:`, e.message); failures++ })
  await page.goto(`${BASE}/capture/batch-close-comment-draft.html?theme=${theme}`, { waitUntil: 'networkidle' })
  const para = page.getByText(/The rollout starts/)
  await para.waitFor({ state: 'visible', timeout: 15000 })
  await para.evaluate(el => {
    const node = el.firstChild
    const start = node.data.indexOf('two pilot teams')
    const range = document.createRange()
    range.setStart(node, start)
    range.setEnd(node, start + 'two pilot teams'.length)
    const sel = window.getSelection()
    sel.removeAllRanges()
    sel.addRange(range)
    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
  })
  await page.getByLabel('Comment on the selected text').fill('Name the two teams.')
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/0-comment-draft-${theme}.png` })
  await page.getByRole('tab', { name: /notes\.md/ }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Close all tabs' }).click()
  const ask = page.getByRole('dialog')
  await ask.waitFor({ state: 'visible', timeout: 5000 }).catch(() => {})
  const asked = await ask.isVisible()
  const tabsAfterMenu = await page.evaluate(() => window.__fileTabs())
  check(`[${theme}] asks before closing (tabs: ${JSON.stringify(tabsAfterMenu)})`, asked)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/1-close-all-${asked ? 'asks' : 'closed-unasked'}-${theme}.png` })
  if (asked) {
    check(`[${theme}] names rollout.md`, (await ask.textContent()).includes('rollout.md'))
    await page.getByRole('button', { name: 'Cancel' }).click()
    await ask.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => {})
    check(`[${theme}] Cancel keeps both tabs`, (await page.evaluate(() => window.__fileTabs())).length === 2)
  }
  await page.close()
}
await browser.close()
console.log(failures ? `${failures} failure(s)` : 'all checks passed')
process.exit(failures ? 1 : 0)

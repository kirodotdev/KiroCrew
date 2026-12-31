/** Real-browser evidence for #57182: a job wake's approval card says why the chat's
 *  Trust did not answer it, and the conductor card's Trust hint no longer promises
 *  that the worker stops asking.
 *
 * Drives website/capture/crew-approval-wake-hold.html (the REAL CrewApprovalCards,
 * full and compact, and the worker's ChatInput card over fixtures). Asserted per
 * hold and theme: three cards name the hold, and the full card's Trust row and the
 * compact card's Trust tooltip carry the held-wake hint.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6857 --strictPort    # in another shell (website/)
 *   node scripts/capture-57182-wake-hold.mjs http://127.0.0.1:6857 ../temp-screenshots/57182
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6857'
const OUT = process.argv[3] || '../temp-screenshots/57182'
mkdirSync(OUT, { recursive: true })

const HOLDS = {
  wake_shared_crew: 'while the Shared Crew preview is on, and someone else may have written in this chat',
  wake_outside_turn: 'the job may have come from outside your own messages',
}
const HINT = 'Steps a finished background job starts can still ask'

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`)
  if (!ok) failures++
}

for (const [reason, text] of Object.entries(HOLDS)) {
  for (const theme of ['dark', 'light']) {
    const page = await browser.newPage({ viewport: { width: 800, height: 900 } })
    page.on('pageerror', e => { console.error(`[${reason} ${theme}] pageerror:`, e.message); failures++ })
    await page.goto(`${BASE}/capture/crew-approval-wake-hold.html?reason=${reason}&theme=${theme}`, { waitUntil: 'networkidle' })
    const notes = page.getByTestId('mode-set-aside')
    await notes.first().waitFor({ state: 'visible', timeout: 15000 })
    const shown = await notes.allTextContents()
    check(`[${reason} ${theme}] three cards name the hold`, shown.length === 3 && shown.every(t => t.includes(text)))
    check(`[${reason} ${theme}] full card's Trust row`, (await page.getByTestId('crew-approval-trust-row').textContent())?.includes(HINT))
    const compactTitle = await page.getByRole('button', { name: 'Trust', exact: true }).first().getAttribute('title')
    check(`[${reason} ${theme}] compact card's Trust tooltip`, !!compactTitle?.includes(HINT))
    await page.waitForTimeout(150)
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${reason}-${theme}.png` })
    await page.close()
  }
}
await browser.close()
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}

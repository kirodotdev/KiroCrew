/**
 * Screenshots of the `theme.install` change card from the isolated capture entry
 * website/capture/theme-install-card.html: an L2 pack that replaces an installed
 * one (code_exec risk, file diff, Level 2 contents), a new L0 pack, the same card
 * with Select it after install ticked, the applied result line, and that selected
 * card after a press whose catalog refresh failed (Refresh and select), each light
 * and dark.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6817 --strictPort   # in another shell
 *   node scripts/capture-theme-install-card.mjs http://127.0.0.1:6817 ../temp-screenshots/theme-install-card
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6817'
const OUT = process.argv[3] || '../temp-screenshots/theme-install-card'
mkdirSync(OUT, { recursive: true })

const SCENES = ['replace', 'new', 'selected', 'applied', 'retry']
const THEMES = ['dark', 'light']
// Whether the select checkbox is ticked in each scene (null: no checkbox drawn).
const SELECT_BOX = { replace: false, new: false, selected: true, applied: null, retry: true }

// mise's node injects LD_LIBRARY_PATH at its own bundled libstdc++, which is
// older than the system Mesa needs; children inherit it, so scrub it here.
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
for (const scene of SCENES) {
  for (const theme of THEMES) {
    const page = await browser.newPage({ viewport: { width: 760, height: 900 }, deviceScaleFactor: 2 })
    page.on('pageerror', e => { console.error(`  pageerror: ${e.message}`); failures++ })
    await page.goto(`${BASE}/capture/theme-install-card.html?scene=${scene}&theme=${theme}`, { waitUntil: 'networkidle' })
    await page.locator('[data-testid="change-card"]').waitFor()
    await page.waitForTimeout(400)
    const box = page.locator('[data-testid="change-card-theme-install-select"]')
    const want = SELECT_BOX[scene]
    if (want === null) {
      if (await box.count()) { console.error(`FAIL: scene=${scene} theme=${theme} still draws the select box`); failures++ }
    } else if ((await box.isChecked()) !== want) {
      console.error(`FAIL: scene=${scene} theme=${theme} select box checked=${!want}, want ${want}`); failures++
    }
    if (scene === 'retry') {
      await page.locator('[data-testid="change-card-apply"]').click()
      await page.locator('[data-testid="change-card-theme-select-retry"]').waitFor()
      await page.waitForTimeout(400)
    }
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${scene}-${theme}.png` })
    console.log(scene, theme, 'ok')
    await page.close()
  }
}
await browser.close()
console.log(`wrote ${OUT}`)
process.exit(failures ? 1 : 0)

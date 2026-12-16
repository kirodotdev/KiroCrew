/**
 * Screenshots of a Connect card and its provider's OAuth app from the isolated
 * capture entry website/capture/connection-app-setup-card.html: a Gmail card
 * with no app (the form, Connect held) and with the app entered (Connect),
 * each wide (720px) and narrow (360px), light and dark.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6817 --strictPort   # in another shell
 *   node scripts/capture-connection-app-setup-card.mjs http://127.0.0.1:6817 ../temp-screenshots/connection-app-setup-card
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6817'
const OUT = process.argv[3] || '../temp-screenshots/connection-app-setup-card'
mkdirSync(OUT, { recursive: true })

const SCENES = ['needs-app', 'ready']
const THEMES = ['dark', 'light']
const WIDTHS = [720, 360]

// mise's node injects LD_LIBRARY_PATH at its own bundled libstdc++, which is
// older than the system Mesa needs; children inherit it, so scrub it here.
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
for (const scene of SCENES) {
  for (const width of WIDTHS) {
    for (const theme of THEMES) {
      const page = await browser.newPage({ viewport: { width: width + 40, height: 1400 }, deviceScaleFactor: 2 })
      page.on('pageerror', e => { console.error(`  pageerror: ${e.message}`); failures++ })
      await page.goto(`${BASE}/capture/connection-app-setup-card.html?scene=${scene}&theme=${theme}&width=${width}`, { waitUntil: 'load', timeout: 180_000 })
      await page.locator('[data-testid="change-card"]').waitFor({ timeout: 180_000 })
      const form = page.locator('[data-testid="change-card-app-setup"]')
      const apply = page.locator('[data-testid="change-card-apply"]')
      if (scene === 'needs-app') {
        await form.waitFor({ timeout: 180_000 })
        if (!(await apply.isDisabled())) { console.error('  Connect is pressable with no app'); failures++ }
      } else {
        await apply.waitFor()
        if (await form.count()) { console.error('  the form shows with the app entered'); failures++ }
        if (await apply.isDisabled()) { console.error('  Connect is held with the app entered'); failures++ }
      }
      const root = page.locator('[data-capture-root]')
      await root.screenshot({ path: `${OUT}/${scene}-${width}-${theme}.png` })
      console.log(scene, width, theme, JSON.stringify((await root.textContent())?.slice(0, 200)))
      await page.close()
    }
  }
}
await browser.close()
console.log(`wrote ${OUT}`)
process.exit(failures ? 1 : 0)

/**
 * Screenshot harness for the conductor chat's ask deck above the message box.
 *
 * Serves the isolated capture entry (capture/conductor-ask-deck.tsx) with a
 * programmatic Vite dev server on loopback and photographs the REAL
 * ConductorAskDeck under stand-in replies: open in both themes, after pressing an
 * answer (which fills the stand-in message box), folded, and at phone width. The
 * reads are stubbed inside the entry, so no gateway / kiro-cli / token is involved.
 *
 * Usage (from website/): node capture/shoot-conductor-ask-deck.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/conductor-ask-deck')
mkdirSync(OUT, { recursive: true })

const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5199, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`

const browser = await chromium.launch({
  executablePath: chromiumExecutable(),
  env: { ...process.env, LD_LIBRARY_PATH: '' },
})
const page = await browser.newPage({ viewport: { width: 920, height: 1100 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

async function shoot(query, name, before) {
  await page.goto(`${base}/capture/conductor-ask-deck.html?${query}`)
  await page.locator('[data-testid="conductor-ask-deck"]').waitFor({ timeout: 30000 })
  await page.waitForTimeout(500)
  if (before) await before()
  await page.locator('[data-testid="capture-frame"]').screenshot({ path: `${OUT}/${name}.png` })
  console.log('wrote', `${OUT}/${name}.png`)
}

await shoot('theme=dark', 'open-dark')
await shoot('theme=light', 'open-light')
await shoot('theme=dark', 'answer-drafted', async () => {
  await page.locator('[data-testid="conductor-mode-person-ask-option"]').nth(4).click()
  await page.waitForTimeout(300)
})
await shoot('theme=dark&folded=1', 'folded-dark')
await page.setViewportSize({ width: 390, height: 900 })
await page.addStyleTag({ content: '[data-testid="capture-frame"]{width:390px!important}' })
await shoot('theme=dark', 'phone-dark', async () => {
  await page.addStyleTag({ content: '[data-testid="capture-frame"]{width:390px!important}' })
  await page.waitForTimeout(200)
})

await browser.close()
await server.close()

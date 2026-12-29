/**
 * Screenshot harness for the owner action surfaces of the hosts, pods and attach work:
 * the owner.action card (an attach, and a switch of pods to the saved key), the install card's owner action list, the app page's standing
 * grants box (rows, and a lookup that failed), the owner.grant and owner.revoke cards,
 * the trust dialog of an app with the hosts grant, and the update's re-consent line. Serves the isolated capture entry
 * (capture/owner-actions-hosts.tsx) with a programmatic Vite dev server on loopback.
 * Both themes. No gateway, no token.
 *
 * Usage (from website/): node capture/shoot-owner-actions-hosts.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/owner-actions-hosts')
mkdirSync(OUT, { recursive: true })

const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5198, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`

const browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })
const page = await browser.newPage({ viewport: { width: 760, height: 560 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

const WAIT = {
  card: '[data-testid="owner-action-notice"]',
  'key-card': '[data-testid="owner-action-pod-hint"]',
  list: '[data-testid^="owner-actions-"]',
  grants: '[data-testid="owner-action-grants"]',
  'grants-error': '[data-testid="owner-action-grants"]',
  'grant-card': '[data-testid="capture-root"] button',
  'revoke-card': '[data-testid="capture-root"] button',
  trust: '[data-testid="trust-hosts"]',
  reconsent: '[data-testid="hosts-staged"]',
}
// The trust dialog is a modal over the page: shoot the whole viewport, taller.
const FULL = { trust: { width: 760, height: 1100 } }
for (const theme of ['light', 'dark']) {
  for (const [part, selector] of Object.entries(WAIT)) {
    await page.setViewportSize(FULL[part] || { width: 760, height: 560 })
    await page.goto(`${base}/capture/owner-actions-hosts.html?part=${part}&theme=${theme}`)
    await page.waitForSelector(selector, { timeout: 20000 })
    await page.waitForTimeout(400)
    const path = `${OUT}/${part}-${theme}.png`
    if (FULL[part]) await page.screenshot({ path, fullPage: false })
    else await page.getByTestId('capture-root').screenshot({ path })
    console.log('wrote', path)
  }
}
await browser.close()
await server.close()

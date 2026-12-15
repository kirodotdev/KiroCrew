/**
 * Screenshot harness: where conductor.md goes.
 *
 * 1. The worker guidance popover (capture/conductor-worker-guidance.tsx), scrolled
 *    to its Conductor rules section.
 * 2. Settings > Developer > Feature previews (capture/conductor-md-places.tsx):
 *    the worker guidance row with its info tip open.
 * Dark and light. Reads are stubbed in the entries: no gateway or token.
 *
 * Usage (from website/): SHOT_PREFIX=before|after node capture/shoot-conductor-md-places.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/conductor-md-places')
mkdirSync(OUT, { recursive: true })
const PREFIX = process.env.SHOT_PREFIX || 'shot'

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 5198, strictPort: false }, logLevel: 'warn' })
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })
const page = await browser.newPage({ viewport: { width: 420, height: 900 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const theme of ['dark', 'light']) {
  await page.setViewportSize({ width: 420, height: 900 })
  await page.goto(`${base}/capture/conductor-worker-guidance.html?theme=${theme}`)
  const chip = page.getByTestId('worker-guidance-chip')
  await chip.waitFor({ state: 'visible', timeout: 30000 })
  await chip.click()
  const pop = page.getByTestId('worker-guidance-popover')
  await pop.waitFor({ state: 'visible' })
  await page.waitForTimeout(700)
  await page.mouse.move(0, 0)
  await pop.screenshot({ path: `${OUT}/${PREFIX}-${theme}-popover.png` })

  await page.setViewportSize({ width: 760, height: 900 })
  await page.goto(`${base}/capture/conductor-md-places.html?theme=${theme}`)
  const row = page.locator('[data-setting-label="Worker guidance for conductor chats"]')
  await row.waitFor({ state: 'visible', timeout: 30000 })
  await row.scrollIntoViewIfNeeded()
  await row.locator('[data-settings-hint] button').click()
  await page.waitForTimeout(500)
  const box = await row.boundingBox()
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-settings.png`, clip: { x: 0, y: Math.max(0, box.y - 260), width: 760, height: box.height + 300 } })
  console.log(`[${theme}] link:`, await row.locator('a').count())
}
await browser.close()
await server.close()

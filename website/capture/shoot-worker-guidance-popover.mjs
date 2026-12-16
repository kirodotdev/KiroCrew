/**
 * Screenshot harness: the whole worker guidance popover, dark and light.
 *
 * Opens the chip on capture/conductor-worker-guidance.html (`?ticked=1`, so a
 * build that still has tick boxes shows one ticked) and photographs the open
 * popover at its full height; on a build that folds its long text, opens the
 * picking note and one file and photographs it again. Reads are stubbed in the entry: no gateway or token.
 *
 * Usage (from website/): SHOT_PREFIX=before|after node capture/shoot-worker-guidance-popover.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/worker-guidance-popover')
mkdirSync(OUT, { recursive: true })
const PREFIX = process.env.SHOT_PREFIX || 'shot'

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 5197, strictPort: false }, logLevel: 'warn' })
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })
// Tall enough that the popover never scrolls inside itself.
const page = await browser.newPage({ viewport: { width: 420, height: 1400 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const theme of ['dark', 'light']) {
  await page.goto(`${base}/capture/conductor-worker-guidance.html?theme=${theme}&ticked=1`)
  const chip = page.getByTestId('worker-guidance-chip')
  await chip.waitFor({ state: 'visible', timeout: 30000 })
  await chip.click()
  const pop = page.getByTestId('worker-guidance-popover')
  await pop.waitFor({ state: 'visible' })
  await page.waitForTimeout(700)
  await page.mouse.move(0, 0)
  console.log(`[${theme}] chip: ${await chip.textContent()} · checkboxes: ${await pop.locator('input[type="checkbox"]').count()}`)
  await pop.screenshot({ path: `${OUT}/${PREFIX}-${theme}-popover.png` })
  // A build that folds its long text: open the picking note and one file, then shoot again.
  const how = pop.getByTestId('worker-guidance-how-toggle')
  if (await how.count()) {
    await how.click()
    await pop.getByTestId('worker-guidance-file-toggle-test-writer').click()
    await page.waitForTimeout(300)
    await page.mouse.move(0, 0)
    await pop.screenshot({ path: `${OUT}/${PREFIX}-${theme}-popover-open.png` })
  }
}
await browser.close()
await server.close()

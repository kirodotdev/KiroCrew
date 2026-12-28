/**
 * Screenshot harness for the worker guidance popover and where its
 * "See steering in this chat" link lands.
 *
 * Serves capture/conductor-worker-guidance.tsx (`?scene=steering`) with a programmatic Vite dev
 * server on loopback and photographs, per theme: the open popover, then the
 * Context breakdown tab right after the link (the ring on), and again once the
 * ring has gone. It prints whether the steering heading is inside the tab's
 * visible area. The reads are stubbed inside the entry: no gateway or token.
 *
 * Usage (from website/): node capture/shoot-worker-guidance-steering.mjs [outDir]
 * SHOT_PREFIX names the files (e.g. `before` on main, `after` on the branch).
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/worker-guidance-steering')
mkdirSync(OUT, { recursive: true })
const PREFIX = process.env.SHOT_PREFIX || 'shot'

const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5198, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`

const browser = await chromium.launch({
  executablePath: chromiumExecutable(),
  env: { ...process.env, LD_LIBRARY_PATH: '' },
})
const page = await browser.newPage({ viewport: { width: 420, height: 760 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const theme of ['dark', 'light']) {
  await page.goto(`${base}/capture/conductor-worker-guidance.html?scene=steering&theme=${theme}`)
  const chip = page.getByTestId('worker-guidance-chip')
  await chip.waitFor({ state: 'visible', timeout: 30000 })
  await page.waitForTimeout(400)
  await chip.click()
  await page.getByTestId('worker-guidance-popover').waitFor({ state: 'visible' })
  await page.waitForTimeout(700)
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-popover.png`, fullPage: false })
  await page.getByTestId('worker-guidance-open-steering').click()
  await page.getByRole('heading', { name: 'Steering in this chat' }).waitFor({ state: 'attached', timeout: 15000 })
  await page.waitForTimeout(700)
  const probe = await page.evaluate(() => {
    const frame = document.querySelector('[data-testid="capture-frame"]').getBoundingClientRect()
    const h = [...document.querySelectorAll('h3')].find(e => e.textContent === 'Steering in this chat')
    const r = h.getBoundingClientRect()
    return {
      headingInView: r.top >= frame.top && r.bottom <= frame.bottom,
      headingTop: Math.round(r.top - frame.top),
      frameHeight: Math.round(frame.height),
      ringed: document.querySelector('[data-testid="chat-steering-reveal"]')?.getAttribute('data-revealed') ?? null,
    }
  })
  console.log(`[${theme}] landing:`, JSON.stringify(probe))
  const frame = await page.getByTestId('capture-frame').boundingBox()
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-landing.png`, clip: frame })
  await page.waitForTimeout(2600)
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-landing-settled.png`, clip: frame })
}

await browser.close()
await server.close()

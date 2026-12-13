/**
 * Screenshot harness for the conductor mode Board's worker guidance chip.
 *
 * Serves the isolated capture entry (capture/conductor-worker-guidance.tsx) with a
 * programmatic Vite dev server on loopback and photographs the REAL
 * ConductorModeCrewPanel at side-panel width: the Status column, the popover the
 * moment one click opens it (the pointer still on the chip, as a person leaves
 * it), and the popover after one file is ticked. It prints whether a tooltip is
 * showing once the popover is open and which element holds focus. The reads are
 * stubbed inside the entry, so no gateway / kiro-cli / token is involved.
 *
 * Usage (from website/): node capture/shoot-conductor-worker-guidance.mjs [outDir]
 * SHOT_PREFIX names the files (e.g. `before` on main, `after` on the branch).
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/conductor-worker-guidance')
mkdirSync(OUT, { recursive: true })
const PREFIX = process.env.SHOT_PREFIX || 'shot'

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
const page = await browser.newPage({ viewport: { width: 420, height: 760 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const theme of ['dark', 'light']) {
  await page.goto(`${base}/capture/conductor-worker-guidance.html?theme=${theme}`)
  const chip = page.getByTestId('worker-guidance-chip')
  await chip.waitFor({ state: 'visible', timeout: 30000 })
  await page.waitForTimeout(400)
  const frame = await page.getByTestId('capture-frame').boundingBox()
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-status.png`, clip: { x: frame.x, y: frame.y, width: frame.width, height: 240 } })
  // One real click; the pointer stays on the chip, as a person's would.
  await chip.click()
  await page.getByTestId('worker-guidance-popover').waitFor({ state: 'visible' })
  await page.waitForTimeout(700)
  const probe = await page.evaluate(() => {
    const tip = document.querySelector('[role="tooltip"]')
    const pop = document.querySelector('[data-testid="worker-guidance-popover"]')
    const box = pop?.querySelector('input[type="checkbox"]')
    let covered = false
    if (box) {
      const r = box.getBoundingClientRect()
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
      covered = top !== box && !box.closest('label')?.contains(top)
    }
    const a = document.activeElement
    return {
      tooltip: tip ? (tip.textContent || '').slice(0, 60) : null,
      firstOptionCovered: covered,
      focus: a ? `${a.tagName.toLowerCase()} ${a.getAttribute('aria-label') || ''}` : null,
      chipTitle: document.querySelector('[data-testid="worker-guidance-chip"]')?.getAttribute('title'),
    }
  })
  console.log(`[${theme}] open:`, JSON.stringify(probe))
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-open.png`, fullPage: false })
  // The person's second click: tick the first file.
  // On a build where a tooltip covers it, that click lands on the tooltip:
  // say so, then press Escape (the extra step a person had to take) and tick.
  const box = page.getByRole('checkbox', { name: 'test-writer' })
  try {
    await box.click({ timeout: 3000 })
    console.log(`[${theme}] first option: ticked on the first try`)
  } catch {
    console.log(`[${theme}] first option: click intercepted, needed Escape first`)
    await page.keyboard.press('Escape')
    await box.click()
  }
  await page.waitForTimeout(500)
  await page.mouse.move(5, 750)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}-ticked.png`, fullPage: false })
}

await browser.close()
await server.close()

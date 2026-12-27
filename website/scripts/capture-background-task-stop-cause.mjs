/**
 * Screenshots: the chat's Background tasks panel naming why Kiro Crew stopped each
 * ended job (the 2-hour limit, a run's limit, and the retired count limit). Asserts
 * each cause line before it shoots.
 *
 * Usage (two shells, from website/):
 *   npx vite --host 127.0.0.1 --port 6836 --strictPort
 *   node scripts/capture-background-task-stop-cause.mjs http://127.0.0.1:6836 ../temp-screenshots/stop-cause
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const [BASE = 'http://127.0.0.1:6836', OUT = '../temp-screenshots/stop-cause'] = process.argv.slice(2)
mkdirSync(OUT, { recursive: true })

const EXPECTED = [
  'Stopped because it ran for 2 hours, the longest a background job runs',
  'Stopped by the run that started it',
  'Stopped by the old limit on running jobs',
]

let failed = false
const browser = await chromium.launch()
for (const theme of ['kiro-light', 'kiro-dark']) {
  const page = await browser.newPage({ viewport: { width: 560, height: 800 }, deviceScaleFactor: 2 })
  await page.goto(`${BASE}/capture/background-task-stop-cause.html?theme=${theme}`)
  await page.getByTestId('background-tasks-ended').waitFor({ timeout: 20_000 })
  await page.waitForTimeout(500)
  const causes = await page.getByTestId('background-task-cause').allTextContents()
  for (const text of EXPECTED) {
    const ok = causes.some(c => c.includes(text))
    console.log(`${theme} "${text}": ${ok ? 'OK' : 'MISSING'}`)
    if (!ok) failed = true
  }
  await page.screenshot({ path: `${OUT}/stop-cause-${theme}.png`, fullPage: true })
  await page.close()
}
await browser.close()
if (failed) { console.error('CAPTURE FAILED'); process.exit(1) }
console.log('all frames verified')

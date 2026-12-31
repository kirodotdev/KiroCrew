/** Real-browser evidence on capture/background-task-command.html: background
 * tasks whose names the gateway cut to 200 characters, in the side panel's
 * Background tasks view and in the Background tasks bar above the composer.
 *
 * Serves the dev build itself (vite in-process, loopback, ephemeral port).
 *
 * Frames per theme (dark, light), element-scoped: panel-<expect>-<theme>.png.
 * The bar's rows change only in their native hover title, which no screenshot
 * holds, so it is read instead. `--expect=before` asserts what main draws: no
 * command box, and the env-var row's title the cut name alone. `--expect=after`
 * asserts each card's command box holds that task's whole command, and the
 * env-var row's title the name, then that command.
 *
 * Usage (in website/):
 *   node scripts/capture-background-task-command.mjs ../temp-screenshots/task-command --expect=after
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const positional = process.argv.slice(2).filter(a => !a.startsWith('--'))
const OUT = resolve(positional[0] || '../temp-screenshots/task-command')
const EXPECT = (process.argv.find(a => a.startsWith('--expect=')) || '--expect=after').slice('--expect='.length)
// The real job at the end of each command, past the 200 characters of its name.
const ENV_JOB = 'gh pr checks 1234 --watch --interval 60'
const LOOP_JOB = 'npx playwright test --grep @smoke --retries 0'
mkdirSync(OUT, { recursive: true })
// Playwright's bundled Chromium must not load the host's mise library path.
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
const vite = await createServer({ configFile: './vite.config.ts', logLevel: 'warn', server: { host: '127.0.0.1', port: 0 } })
await vite.listen()
const origin = vite.resolvedUrls.local[0].replace(/\/$/, '')
const failed = []
function expect(label, ok) {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${label}`)
  if (!ok) failed.push(label)
}

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 1000 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${origin}/capture/background-task-command.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-testid="background-task-card"]', { timeout: 60000 })
  await page.waitForTimeout(500)
  const boxes = (await page.getByTestId('background-task-command').allInnerTexts()).map(b => b.trim())
  const title = await page.getByTestId('background-task-row-name').filter({ hasText: 'export PATH=' }).getAttribute('title') || ''
  if (EXPECT === 'before') {
    expect(`[${theme}] no card shows a command box`, boxes.length === 0)
    expect(`[${theme}] the bar row's title is the cut name alone`, /^export PATH=/.test(title) && !title.includes(ENV_JOB))
  } else {
    expect(`[${theme}] the card shows the env-var command's job`, boxes.some(b => b.includes(ENV_JOB)))
    expect(`[${theme}] the card shows the loop's job`, boxes.some(b => b.includes(LOOP_JOB)))
    expect(`[${theme}] the short command's card shows it`, boxes.includes('npm run build'))
    expect(`[${theme}] the bar row's title has the command under the name`, /^export PATH=[^\n]*\nexport PATH=/.test(title) && title.endsWith(ENV_JOB))
  }
  await page.locator('[data-scene="panel"]').screenshot({ path: resolve(OUT, `panel-${EXPECT}-${theme}.png`) })
  expect(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))
  await ctx.close()
}
await browser.close()
await vite.close()
if (failed.length) {
  console.error(`${failed.length} check(s) failed`)
  process.exit(1)
}
console.log(`wrote ${OUT}`)

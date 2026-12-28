/**
 * Screenshots for ChatEmbed's uploading line (#48531).
 *
 * Drives website/capture/chat-embed-upload-cancel.html: the REAL ChatEmbed
 * under the REAL AppApiProvider, whose upload never answers until aborted.
 * Frames per theme:
 *
 *  - uploading: a file picked, a draft typed: the uploading line with its
 *               Cancel, Attach and Send held.
 *  - cancelled: after Cancel: the line is gone and Send and Attach are free.
 *
 * Asserted, not assumed: one Cancel on the line, and Send enabled after it.
 * Run against the base, the first frame shows the line with no Cancel and the
 * script reports it.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6812 --strictPort   # in another shell
 *   node scripts/capture-chat-embed-upload-cancel.mjs http://127.0.0.1:6812 ../temp-screenshots/chat-embed-upload-cancel
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6812'
const OUT = process.argv[3] || '../temp-screenshots/chat-embed-upload-cancel'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 600, height: 470 } })
let failures = 0

const settle = () => page.evaluate(() => Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished)))

for (const theme of ['dark', 'light']) {
  await page.goto(`${BASE}/capture/chat-embed-upload-cancel.html?theme=${theme}`, { waitUntil: 'networkidle' })
  const input = page.getByLabel('Chat message', { exact: true })
  await input.waitFor()
  await page.getByTestId('chat-embed-file-input').setInputFiles({ name: 'interview-recording.m4a', mimeType: 'audio/mp4', buffer: Buffer.from('x') })
  await page.getByTestId('chat-embed-uploading').waitFor()
  await input.fill('Never mind the file, summarise from the notes.')
  await settle()
  await page.screenshot({ path: `${OUT}/uploading-${theme}.png` })
  const cancel = page.getByRole('button', { name: /^Cancel uploading/ })
  if (await cancel.count() !== 1) {
    console.error(`FAIL: ${theme}/uploading expected one Cancel on the uploading line (found ${await cancel.count()})`)
    failures++
    continue
  }
  await cancel.click()
  await page.getByTestId('chat-embed-uploading').waitFor({ state: 'detached' })
  if (!(await page.getByLabel('Send message', { exact: true }).isEnabled())) { console.error(`FAIL: ${theme}/cancelled Send is still disabled`); failures++ }
  await settle()
  await page.screenshot({ path: `${OUT}/cancelled-${theme}.png` })
  console.log(`${theme}: ok`)
}

await browser.close()
if (failures) process.exit(1)

/** Real-browser evidence for the theme Markdown styles RFC, phase 1: GFM alert
 *  callouts render in the file preview and a chat reply, only the preview root
 *  carries `mc-markdown`, and authored scope classes are removed.
 *
 * Drives website/capture/markdown-callouts.html. Per theme it asserts the DOM
 * and records one frame.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6841 --strictPort    # in another shell (website/)
 *   node scripts/capture-markdown-callouts.mjs http://127.0.0.1:6841 ../temp-screenshots/md-callouts
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6841'
const OUT = process.argv[3] || '../temp-screenshots/md-callouts'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`)
  if (!ok) failures++
}

for (const theme of ['dark', 'light']) {
  const context = await browser.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  page.on('pageerror', e => { console.error(`[${theme}] pageerror:`, e.message); failures++ })
  await page.goto(`${BASE}/capture/markdown-callouts.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(400)
  const facts = await page.evaluate(() => {
    const count = (root, sel) => document.querySelector(root).querySelectorAll(sel).length
    const chrome = document.querySelector('[data-testid="preview"] blockquote .mc-md-chrome')
    return {
      previewCallouts: count('[data-testid="preview"]', '.mc-callout'),
      chatCallouts: count('[data-testid="chat"]', '.mc-callout'),
      previewRoots: count('[data-testid="preview"]', '.mc-markdown'),
      chatRoots: count('[data-testid="chat"]', '.mc-markdown'),
      authoredScoped: [...document.querySelectorAll('div')].filter(d => d.textContent === 'Authored scope classes are removed.' && (d.classList.contains('mc-markdown') || d.classList.contains('mc-md-chrome'))).length,
      chromePosition: chrome ? getComputedStyle(chrome).position : null,
      quotes: document.querySelectorAll('blockquote').length,
      noteBorder: getComputedStyle(document.querySelector('.mc-callout-note')).borderInlineStartWidth,
    }
  })
  console.log(theme, JSON.stringify(facts))
  check(`[${theme}] five callouts in the preview`, facts.previewCallouts === 5)
  check(`[${theme}] five callouts in the chat reply`, facts.chatCallouts === 5)
  check(`[${theme}] one mc-markdown root, in the preview`, facts.previewRoots === 1 && facts.chatRoots === 0)
  check(`[${theme}] authored scope classes removed`, facts.authoredScoped === 0)
  // A quote's copy button is chrome and already `absolute`: the base rule must not make it relative.
  check(`[${theme}] an absolute chrome root stays absolute`, facts.chromePosition === 'absolute')
  check(`[${theme}] [!FOO] stays a quote in both`, facts.quotes === 2)
  check(`[${theme}] default callout styles applied`, facts.noteBorder === '3px')
  await page.screenshot({ path: `${OUT}/after-${theme}.png`, fullPage: true })
  await context.close()
}
await browser.close()
process.exit(failures ? 1 : 0)

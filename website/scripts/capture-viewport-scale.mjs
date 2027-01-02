/**
 * Evidence for "Zoom Level on a touch browser scales the page, and the shell still
 * fits the screen" (utils/viewportScale.ts, capture/viewport-scale.html).
 *
 * At each scale the run asserts, in a mobile-emulated Chromium at 390x844:
 *   - the engine's own visualViewport.scale is the factor;
 *   - the 100dvh shell, the composer and an innerHeight-sized panel end at the
 *     bottom of the layout viewport, and the document does not grow past it;
 *   - a two-finger spread still does not zoom the page (pinch stays off).
 * The CONTROL (`?mode=css-zoom`) scales with CSS zoom on #root and must overflow;
 * if it does not, the harness cannot see the failure this design avoids.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6843 --strictPort   # in another shell
 *   node scripts/capture-viewport-scale.mjs http://127.0.0.1:6843 ../temp-screenshots/viewport-scale
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6843'
const OUT = process.argv[3] || '../temp-screenshots/viewport-scale'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()

async function open(query) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })
  const page = await ctx.newPage()
  await page.goto(`${BASE}/capture/viewport-scale.html${query}`)
  await page.waitForFunction(() => typeof window.__scale === 'function', { timeout: 20000 })
  return { ctx, page, cdp: await ctx.newCDPSession(page) }
}

async function spread(page, cdp) {
  const at = (gap) => [{ x: 100, y: 300 - gap / 2, id: 1 }, { x: 100, y: 300 + gap / 2, id: 2 }]
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: at(60) })
  for (let g = 60; g <= 400; g += 20) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: at(g) })
    await page.waitForTimeout(16)
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
  await page.waitForTimeout(400)
}

const fails = []
for (const theme of ['light', 'dark']) {
  const { ctx, page, cdp } = await open(`?theme=${theme}`)
  for (const pct of [100, 150, 200, 100]) {
    const s = await page.evaluate(p => window.__scale(p), pct)
    console.log(`viewport/${theme} ${pct}%`, JSON.stringify(s))
    const f = pct / 100
    if (Math.abs(s.scale - f) > 0.01) fails.push(`${theme} ${pct}%: visualViewport.scale ${s.scale}`)
    for (const k of ['shellBottom', 'composerBottom', 'panelBottom']) {
      if (Math.abs(s[k] - s.innerHeight) > 1) fails.push(`${theme} ${pct}%: ${k} ${s[k]} != innerHeight ${s.innerHeight}`)
    }
    if (s.scrollHeight > s.innerHeight + 1) fails.push(`${theme} ${pct}%: document ${s.scrollHeight}px taller than ${s.innerHeight}px`)
    if (s.scrollWidth > s.innerWidth + 1) fails.push(`${theme} ${pct}%: document ${s.scrollWidth}px wider than ${s.innerWidth}px`)
    if (Math.abs(s.innerHeight * f - 844) > 2) fails.push(`${theme} ${pct}%: layout viewport ${s.innerHeight}px is not 844/${f}`)
    await page.screenshot({ path: `${OUT}/${theme}-${pct}.png` })
    if (pct === 150) {
      await spread(page, cdp)
      const after = await page.evaluate(() => window.visualViewport.scale)
      console.log(`viewport/${theme} 150% after a spread: scale ${after}`)
      if (Math.abs(after - 1.5) > 0.01) fails.push(`${theme}: a spread moved the scale to ${after}`)
    }
  }
  await ctx.close()
}

{
  const { ctx, page } = await open('?mode=css-zoom')
  const s = await page.evaluate(() => window.__scale(150))
  console.log('control/css-zoom 150%', JSON.stringify(s))
  await page.screenshot({ path: `${OUT}/control-css-zoom-150.png` })
  if (s.composerBottom <= s.innerHeight + 1) fails.push('control: CSS zoom did not push the composer off screen, so this harness proves nothing')
  await ctx.close()
}
{
  const { ctx, page } = await open('?mode=keep-width')
  const s = await page.evaluate(() => window.__scale(150))
  console.log('control/keep-width 150%', JSON.stringify(s))
  await page.screenshot({ path: `${OUT}/control-keep-width-150.png` })
  if (s.composerBottom <= s.visualHeight + 1) fails.push('control: keeping width=device-width did not push the composer below the visible screen')
  await ctx.close()
}

// ── stills: the real Zoom Level stepper, phone (touch) and desktop (mouse) ──
for (const theme of ['light', 'dark']) {
  {
    const { ctx, page } = await open(`?settings=1&theme=${theme}`)
    await page.waitForSelector('[data-zoom-row] input', { timeout: 20000 })
    await page.screenshot({ path: `${OUT}/still-phone-${theme}-100.png` })
    const inc = page.locator('[data-zoom-row]').getByLabel('Increase')
    for (let i = 0; i < 3; i++) { await inc.tap(); await page.waitForTimeout(250) }
    const v = await page.locator('[data-zoom-row] input').inputValue()
    const scale = await page.evaluate(() => window.visualViewport.scale)
    const fit = await page.evaluate(() => ({ composer: Math.round(document.getElementById('composer').getBoundingClientRect().bottom), h: window.innerHeight }))
    console.log(`still/phone ${theme}: stepper ${v}% · scale ${scale} · composer bottom ${fit.composer} of ${fit.h}`)
    if (v !== '150' || Math.abs(scale - 1.5) > 0.01) fails.push(`still/phone ${theme}: three taps gave ${v}% at scale ${scale}`)
    if (Math.abs(fit.composer - fit.h) > 1) fails.push(`still/phone ${theme}: composer ends at ${fit.composer}, screen ${fit.h}`)
    await page.screenshot({ path: `${OUT}/still-phone-${theme}-150.png` })
    await ctx.close()
  }
  {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 })
    const page = await ctx.newPage()
    await page.goto(`${BASE}/capture/viewport-scale.html?settings=1&theme=${theme}`)
    await page.waitForSelector('#zoom-status', { timeout: 20000 })
    const status = await page.locator('#zoom-status').innerText()
    const stepper = await page.locator('[data-zoom-row] input').count()
    console.log(`still/desktop ${theme}: ${status} · steppers ${stepper}`)
    if (!status.includes('pageZoom=false') || stepper !== 0) fails.push(`still/desktop ${theme}: page scale is on with a mouse (${status})`)
    await page.screenshot({ path: `${OUT}/still-desktop-${theme}.png` })
    await ctx.close()
  }
}

await browser.close()
if (fails.length) {
  console.error('FAIL\n' + fails.join('\n'))
  process.exit(1)
}
console.log('PASS')

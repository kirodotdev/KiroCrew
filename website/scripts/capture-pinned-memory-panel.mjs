/**
 * Frames of the side panel's Pinned memory item, off the isolated entry
 * (capture/pinned-memory-panel.html: the REAL ChatPage on a fixture transcript).
 *
 *   01-line       the chat line a pin wrote, a button
 *   02-open-one   the line pressed: the panel open at the item, one pin
 *   03-closed     the item in the strip while another tab is in front
 *   04-open-many  more long pins than fit, the oldest line pressed: the list scrolls to it
 *   05-after-mark the same list once the mark has faded
 *   06-read-failed the item when its read fails: a notice the person can close
 *   (x2 themes, x2 widths: desktop 1280, phone 390)
 *
 * Every frame asserts its state before it is written.
 *
 * Usage (from website/): node scripts/capture-pinned-memory-panel.mjs <outDir>
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { pinnedMemoryCaptureMessages, pinnedMemoryCapturePins } from '../capture/pinned-memory-panel.fixture.mjs'

const out = process.argv[2]
if (!out) throw new Error('Pass the screenshot output directory')
mkdirSync(out, { recursive: true })

const VIEWPORTS = { desktop: { width: 1280, height: 820, deviceScaleFactor: 1 }, phone: { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true } }

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 0 }, logLevel: 'warn' })
let browser
let failed = false
const check = (name, ok, detail = '') => { console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`); if (!ok) failed = true }
try {
  await server.listen()
  const base = server.resolvedUrls.local[0]
  browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })

  async function open(theme, width, scene, failRead = false) {
    const { width: w, height, deviceScaleFactor, isMobile, hasTouch } = VIEWPORTS[width]
    const context = await browser.newContext({ viewport: { width: w, height }, deviceScaleFactor, isMobile, hasTouch })
    const page = await context.newPage()
    page.on('pageerror', error => console.error('PAGE ERROR:', error.message))
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      if (url.origin !== new URL(base).origin) return route.abort()
      const path = url.pathname
      if (!path.startsWith('/api/')) return route.continue()
      if (path === '/api/chat/slots/slot-a/pinned-memory') return failRead
        ? route.fulfill({ status: 503, json: { error: 'pinned memory could not be read; try again', code: 'read_failed' } })
        : route.fulfill({ json: { enabled: true, pins: pinnedMemoryCapturePins(scene) } })
      if (path === '/api/chat/slots/slot-a') {
        const messages = pinnedMemoryCaptureMessages(scene)
        return route.fulfill({ json: { key: 'slot-a', title: 'Release checklist', running: false, has_more: false, total: messages.length, messages } })
      }
      if (/\/api\/chat\/(tags|pins|folders|tag-columns)$/.test(path)) return route.fulfill({ json: [] })
      const isList = /commands|skills|agents$|sessions|files|history|models|artifacts|folders|slots$/.test(path)
      return route.fulfill({ json: isList ? [] : {} })
    })
    await page.goto(`${base}capture/pinned-memory-panel.html?theme=${theme}&scene=${scene}`)
    await page.waitForSelector('[data-capture-root]')
    if (!failRead) await page.getByTestId('pinned-memory-open').first().waitFor()
    else await page.getByTestId('pinned-memory-row').first().waitFor()
    await page.evaluate(() => document.fonts.ready)
    const applied = await page.evaluate(() => document.documentElement.getAttribute('data-theme'))
    check(`theme ${theme}/${width}`, applied === theme || !!applied?.endsWith(`-${theme}`), `data-theme=${applied}`)
    return { page, context }
  }

  const shot = async (page, name) => {
    // The dock grows to its width over a few frames; let it land, and take the
    // pointer off the line so its hover is not in the frame.
    await page.mouse.move(1, 1)
    await page.waitForTimeout(700)
    const path = `${out}/${name}.png`
    await page.screenshot({ path, animations: 'disabled' })
    console.log(path)
  }

  for (const theme of ['dark', 'light']) {
    for (const width of ['desktop', 'phone']) {
      const tag = `${width}-${theme}`
      let { page, context } = await open(theme, width, 'one')
      const line = page.getByTestId('pinned-memory-open').first()
      check(`line is a button ${tag}`, (await line.evaluate(el => el.tagName)) === 'BUTTON')
      await shot(page, `01-line-${tag}`)
      await line.click()
      const entry = page.getByTestId('pinned-memory-entry').first()
      await entry.waitFor({ state: 'visible' })
      const whole = pinnedMemoryCapturePins('one')[0].text
      check(`whole text ${tag}`, (await entry.textContent()) === whole)
      check(`pin focused ${tag}`, await entry.evaluate(el => document.activeElement === el))
      await shot(page, `02-open-one-${tag}`)
      // Another tab in front: the item stays in the strip.
      await page.getByRole('tab', { name: /Changes/ }).first().click()
      await page.getByTestId('pinned-memory-tab').waitFor({ state: 'detached' })
      check(`item in strip ${tag}`, (await page.getByRole('tab', { name: /Pinned memory/ }).count()) === 1)
      await shot(page, `03-closed-${tag}`)
      // The + menu, where the item's row sits next to Pins.
      await page.getByRole('button', { name: 'Open side panel tab' }).first().click()
      const menu = page.getByRole('menu')
      await menu.waitFor({ state: 'visible' })
      const rows = await menu.getByRole('menuitem').allTextContents()
      check(`menu has Pins and Pinned memory ${tag}`, rows.some(r => r.trim() === 'Pins') && rows.some(r => r.trim() === 'Pinned memory'), JSON.stringify(rows))
      await page.waitForTimeout(300)
      const menuPath = `${out}/07-add-menu-${tag}.png`
      await page.screenshot({ path: menuPath, animations: 'disabled' })
      console.log(menuPath)
      await page.keyboard.press('Escape')
      await context.close()

      ;({ page, context } = await open(theme, width, 'many'))
      // The oldest pin's line is the first row; its pin is last in the list.
      await page.getByTestId('pinned-memory-open').first().click()
      const revealed = page.locator('[data-testid="pinned-memory-entry"][data-revealed="true"]')
      await revealed.waitFor({ state: 'visible' })
      const list = page.locator('[data-testid="pinned-memory-tab"] ol')
      const scrolled = await list.evaluate(el => new Promise(done => {
        // The scroll is smooth unless reduced motion is on: wait for it to come to rest.
        const t0 = performance.now()
        let last = -1
        let still = 0
        const look = () => {
          still = el.scrollTop === last ? still + 1 : 0
          last = el.scrollTop
          if ((el.scrollTop > 0 && still >= 10) || performance.now() - t0 > 3000) done({ over: el.scrollHeight > el.clientHeight, top: el.scrollTop })
          else requestAnimationFrame(look)
        }
        look()
      }))
      check(`list overflows and scrolled to the pin ${tag}`, scrolled.over && scrolled.top > 0, JSON.stringify(scrolled))
      const entries = await page.getByTestId('pinned-memory-entry').allTextContents()
      check(`newest first ${tag}`, JSON.stringify(entries) === JSON.stringify(pinnedMemoryCapturePins('many').map(p => p.text)))
      const inView = await revealed.evaluate(el => {
        const r = el.getBoundingClientRect(); const list = el.closest('ol').getBoundingClientRect()
        return r.top >= list.top - 1 && r.bottom <= list.bottom + 1
      })
      check(`revealed pin in view ${tag}`, inView)
      const fits = await page.locator('[data-testid="pinned-memory-tab"] ol').evaluate(el => ({ scroll: el.scrollHeight, client: el.clientHeight, wide: el.scrollWidth <= el.clientWidth }))
      check(`wraps, no sideways scroll ${tag}`, fits.wide, JSON.stringify(fits))
      await shot(page, `04-open-many-${tag}`)
      // The lasting look, once the mark has faded.
      await page.waitForTimeout(2200)
      check(`mark faded ${tag}`, (await page.locator('[data-testid="pinned-memory-entry"][data-revealed="true"]').count()) === 0)
      await shot(page, `05-after-mark-${tag}`)
      await context.close()

      ;({ page, context } = await open(theme, width, 'one', true))
      // A failed read: the item says so in a notice the person can close.
      await page.evaluate(() => window.__openPinnedMemory())
      const notice = page.getByTestId('pinned-memory-error')
      await notice.waitFor({ state: 'visible' })
      check(`failed read has a close control ${tag}`, (await notice.getByRole('button', { name: /dismiss/i }).count()) === 1)
      await shot(page, `06-read-failed-${tag}`)
      await context.close()
    }
  }
} finally {
  await browser?.close()
  await server.close()
}
if (failed) process.exit(1)

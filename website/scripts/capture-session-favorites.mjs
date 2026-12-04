/** Real-browser evidence for "New chat with favorite" (#46135).
 *
 * Drives website/capture/session-favorites.html — the real ChatSidebar and the
 * real Settings ▸ Chat panel over fixture data. Every /api request is answered
 * by the page's own stubs or refused here, so nothing reaches a gateway.
 *
 *   create-menu-favorites    the caret menu with "New chat with favorite" open
 *   create-menu-empty        the same flyout with nothing saved: "Add a favorite…"
 *   favorites-dialog-add     "Add a favorite…" opens the editor in a window
 *   session-menu-save        a session's ⋮ menu with "Save as favorite"
 *   settings-favorites       Settings ▸ Chat ▸ Favorite sessions
 *
 * Usage (website/ is the vite root; KIROCREW_PORT points the dev proxy at nothing):
 *   KIROCREW_PORT=9 npx vite --host 127.0.0.1 --port 6876 --strictPort
 *   node scripts/capture-session-favorites.mjs http://127.0.0.1:6876 ../temp-screenshots/session-favorites
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const BASE = process.argv[2] || 'http://127.0.0.1:6876'
const OUT = resolve(process.argv[3] || '../temp-screenshots/session-favorites')
const THEME = process.argv[4] || 'dark'
mkdirSync(OUT, { recursive: true })
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv, ...(process.env.CAPTURE_CHROMIUM ? { executablePath: process.env.CAPTURE_CHROMIUM } : {}) })
let failures = 0
const check = (l, ok) => { console.log(`${l} => ${ok ? 'OK' : 'FAIL'}`); if (!ok) failures++ }

async function open(query, size) {
  const ctx = await browser.newContext({ viewport: size, deviceScaleFactor: 2 })
  ctx.setDefaultTimeout(60000)
  const page = await ctx.newPage()
  await page.route(u => new URL(u).pathname.startsWith('/api/'), route => route.fulfill({ status: 404, contentType: 'application/json', body: '{}' }))
  const errors = []; page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${BASE}/capture/session-favorites.html?theme=${THEME}&${query}`, { waitUntil: 'networkidle', timeout: 180000 })
  await page.waitForSelector('[data-capture-ready]')
  return { ctx, page, errors }
}
const shot = (page, name, clip = { x: 0, y: 0, width: 760, height: 640 }) => page.screenshot({ path: resolve(OUT, `${name}${THEME === 'light' ? '-light' : ''}.png`), clip })
const openCreateMenu = async page => {
  await page.getByLabel('More create options').click()
  await page.getByTestId('new-chat-with-favorite').waitFor()
}

{
  const { ctx, page, errors } = await open('scene=sidebar', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  await page.getByTestId('new-chat-with-favorite-2').waitFor()
  const rows = await page.locator('[data-testid^="new-chat-with-favorite-"]').allInnerTexts()
  console.log(rows)
  check('three favorites listed', rows.filter(Boolean).length >= 3)
  await shot(page, 'create-menu-favorites')
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
  // A session row's ⋮ menu.
  const row = page.getByText('Release notes draft').first()
  await row.click({ button: 'right' })
  await page.getByRole('menuitem', { name: /Save as favorite/ }).waitFor()
  await page.waitForTimeout(500) // let the menu's open animation settle
  await shot(page, 'session-menu-save', { x: 0, y: 0, width: 620, height: 400 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=sidebar&favs=0', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  await page.getByTestId('add-session-favorite').waitFor()
  await shot(page, 'create-menu-empty')
  await page.getByTestId('add-session-favorite').click()
  await page.getByTestId('session-favorite-form').waitFor()
  await shot(page, 'favorites-dialog-add', { x: 0, y: 0, width: 1024, height: 640 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=settings', { width: 1100, height: 640 })
  await page.getByTestId('session-favorite-2').waitFor()
  await shot(page, 'settings-favorites', { x: 0, y: 0, width: 1100, height: 640 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
await browser.close()
process.exit(failures)

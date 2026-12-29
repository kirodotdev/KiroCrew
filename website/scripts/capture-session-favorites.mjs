/** Real-browser evidence for "New chat with favorite" (#46135).
 *
 * Drives website/capture/session-favorites.html — the real ChatSidebar and the
 * real Settings ▸ Chat panel over fixture data. Every /api request uses a
 * fixture or gets a 404, so nothing reaches a gateway.
 *
 *   create-menu-favorites    the caret menu with "New chat with favorite" open
 *   create-menu-load-failed  the flyout when the favorites read fails: the notice and Retry
 *   create-menu-empty        the caret menu with nothing saved: no "New chat with favorite" row
 *   create-menu-phone        phone width: the favorites listed inline under a caption
 *   settings-favorites-empty Settings ▸ Chat ▸ Favorite sessions with nothing saved
 *   session-menu-save        a session's ⋮ menu with "Save as favorite"
 *   settings-favorites       Settings ▸ Chat ▸ Favorite sessions
 *   settings-row-menu        a favorite row's ⋯ menu: move up, move down, remove
 *   settings-favorites-filled the form Save as favorite opens, filled from a session
 *   settings-favorites-agent-picker the form's Agent or Bot picker open: templates and Bots tagged
 *   settings-favorites-model-picker the form's Model picker open: Default model apart from Auto
 *   settings-favorites-full  the list at its limit: Add disabled under the limit hint
 *   settings-favorites-full-from-session Save as favorite on a full list: no form, the limit hint
 *   settings-favorites-save-failed a save the server refuses: the editor's notice under the form
 *   settings-favorites-lists-failed the form when the agent and model lists fail: each picker's Retry
 *   create-menu-overflow     the desktop flyout on a full list: the bottom fade, Manage below it
 *   create-menu-phone-overflow phone width on a full list: the same fade
 *   settings-favorites-no-effort a level saved on a model that takes none: the hint, Save disabled
 *   create-menu-project      a favorite on a project's own agent template names that project's folder
 *   create-menu-project-clash two projects of one folder name: each row names its whole path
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
  await page.route('**/api/config/default-agent', route => route.request().method() === 'GET'
    ? route.fulfill({ json: { default_agent: 'kirocrew', default_template: 'kirocrew-agent', default_template_stamp: 'kirocrew-agent', overridden: false } })
    : route.fallback())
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
  check('five favorites listed', rows.filter(Boolean).length >= 5)
  check('every favorite is enabled', await page.getByTestId('new-chat-with-favorite-4').getAttribute('data-disabled') === null)
  const [first, second] = await Promise.all([0, 1].map(i => page.getByTestId(`new-chat-with-favorite-${i}`).innerText()))
  check('two favorites apart only in effort and mode read differently', first !== second)
  check('no row is truncated', await page.locator('[data-testid^="new-chat-with-favorite-"] .truncate').count() === 0)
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
  await page.getByLabel('More create options').click()
  await page.getByTestId('new-temporary-chat').waitFor()
  await page.waitForTimeout(500) // let the menu's open animation settle
  check('no favorites row with nothing saved', await page.getByTestId('new-chat-with-favorite').count() === 0)
  await shot(page, 'create-menu-empty')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // Phone width: no flyout, the favorites are listed inline under a caption.
  const { ctx, page, errors } = await open('scene=sidebar', { width: 390, height: 780 })
  await page.getByLabel('More create options').click()
  await page.getByTestId('new-chat-with-favorite-caption').waitFor()
  check('phone width lists favorites inline', await page.getByTestId('new-chat-with-favorite-0').isVisible())
  await page.waitForTimeout(500) // let the menu's open animation settle
  await shot(page, 'create-menu-phone', { x: 0, y: 0, width: 390, height: 780 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=settings&favs=0', { width: 1100, height: 640 })
  await page.getByTestId('session-favorite-add').waitFor()
  await shot(page, 'settings-favorites-empty', { x: 0, y: 0, width: 1100, height: 640 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // The page's own stub answers the read with a 503, so the expected errors
  // are console noise, not page errors.
  const { ctx, page, errors } = await open('scene=sidebar&favs=0&fail=1', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  await page.getByTestId('retry-session-favorites').waitFor()
  check('load failure shows its notice', await page.getByTestId('new-chat-with-favorite-load-error').isVisible())
  check('no Manage row while the read fails', await page.getByTestId('manage-session-favorites').count() === 0)
  await shot(page, 'create-menu-load-failed')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=settings', { width: 1100, height: 640 })
  await page.getByTestId('session-favorite-3').waitFor()
  await shot(page, 'settings-favorites', { x: 0, y: 0, width: 1100, height: 640 })
  await page.getByLabel(/^More actions for /).first().press('Enter')
  await page.getByRole('menuitem', { name: 'Remove favorite' }).waitFor()
  await page.waitForTimeout(500) // let the menu's open animation settle
  await shot(page, 'settings-row-menu', { x: 0, y: 0, width: 1100, height: 640 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
const SETTINGS = { width: 1100, height: 760 }
const settingsShot = (page, name) => shot(page, name, { x: 0, y: 0, ...SETTINGS })
const picker = (page, name) => page.getByRole('button', { name, exact: true })
{
  // Save as favorite's link: the form opens filled from session k-2.
  const { ctx, page, errors } = await open('scene=settings&from=k-2', SETTINGS)
  const form = page.getByTestId('session-favorite-form')
  await form.waitFor()
  const text = await form.innerText()
  check('the form carries the session\'s agent', text.includes('research-agent'))
  check('the form carries the session\'s model', text.includes('claude-opus-5.5'))
  await settingsShot(page, 'settings-favorites-filled')
  await picker(page, 'Agent or Bot').click()
  await page.getByRole('option', { name: /kirocrew-bot/ }).waitFor()
  check('a Bot is tagged as one', (await page.getByRole('option', { name: /kirocrew-bot/ }).innerText()).includes('Bot'))
  await page.waitForTimeout(500) // let the popup's open animation settle
  await settingsShot(page, 'settings-favorites-agent-picker')
  await page.keyboard.press('Escape')
  await picker(page, 'Model').click()
  await page.getByRole('option', { name: 'Default model' }).waitFor()
  check('Auto is listed apart from Default model', await page.getByRole('option', { name: /^auto$/i }).count() > 0)
  await page.waitForTimeout(500)
  await settingsShot(page, 'settings-favorites-model-picker')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=settings&favs=max', SETTINGS)
  const add = page.getByTestId('session-favorite-add')
  await add.waitFor()
  check('Add is disabled at the limit', await add.isDisabled())
  check('the limit hint shows', await page.getByText('At most 20 favorites. Remove one to add another.').isVisible())
  await add.scrollIntoViewIfNeeded()
  await page.screenshot({ path: resolve(OUT, `settings-favorites-full${THEME === 'light' ? '-light' : ''}.png`) })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // Save as favorite's link on a full list: no form, the limit hint instead.
  const { ctx, page, errors } = await open('scene=settings&favs=max&from=k-2', SETTINGS)
  const add = page.getByTestId('session-favorite-add')
  await add.waitFor()
  await page.waitForTimeout(500) // the link is read and dropped after the first render
  check('no form opens on a full list', await page.getByTestId('session-favorite-form').count() === 0)
  check('the limit hint shows there too', await page.getByText('At most 20 favorites. Remove one to add another.').isVisible())
  await add.scrollIntoViewIfNeeded()
  await page.screenshot({ path: resolve(OUT, `settings-favorites-full-from-session${THEME === 'light' ? '-light' : ''}.png`) })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=settings&from=k-2&savefail=1', SETTINGS)
  await page.getByTestId('session-favorite-form').waitFor()
  await page.getByTestId('session-favorite-save').click()
  await page.getByText('The favorites could not be saved.').waitFor()
  check('the form stays open after a failed save', await page.getByTestId('session-favorite-form').isVisible())
  await settingsShot(page, 'settings-favorites-save-failed')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // The page's own stubs answer both lists with a 503, so the expected errors
  // are console noise, not page errors.
  const { ctx, page, errors } = await open('scene=settings&favs=0&listfail=1', SETTINGS)
  await page.getByTestId('session-favorite-add').click()
  await page.getByTestId('session-favorite-form').waitFor()
  await page.getByTestId('session-favorite-models-error').waitFor()
  await page.getByText("Couldn't load the agent list.").waitFor()
  check('each list offers Retry', await page.getByTestId('session-favorite-form').getByRole('button', { name: 'Retry' }).count() === 2)
  await settingsShot(page, 'settings-favorites-lists-failed')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
// A list longer than its box: the bottom fade, with Manage outside it.
const FADE = '[mask-image:linear-gradient(to_bottom'
const fades = list => list.evaluate((el, cls) => el.className.includes(cls), FADE)
{
  const { ctx, page, errors } = await open('scene=sidebar&favs=max', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  await page.getByTestId('new-chat-with-favorite-2').waitFor()
  await page.waitForTimeout(500) // let the flyout's open animation settle
  const list = page.getByTestId('new-chat-with-favorite-list')
  check('the desktop flyout list fades at the bottom', await fades(list))
  check('Manage sits outside the faded list', await list.getByTestId('manage-session-favorites').count() === 0)
  await shot(page, 'create-menu-overflow')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  const { ctx, page, errors } = await open('scene=sidebar&favs=max', { width: 390, height: 780 })
  await page.getByLabel('More create options').click()
  await page.getByTestId('new-chat-with-favorite-caption').waitFor()
  await page.waitForTimeout(500)
  const list = page.getByTestId('new-chat-with-favorite-list')
  check('the phone list fades at the bottom', await fades(list))
  check('Manage sits outside the faded list on phone', await list.getByTestId('manage-session-favorites').count() === 0)
  await shot(page, 'create-menu-phone-overflow', { x: 0, y: 0, width: 390, height: 780 })
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // A favorite saved with a level on a model that takes none: the hint, and Save disabled.
  const { ctx, page, errors } = await open('scene=settings&noeffort=1', SETTINGS)
  await page.getByTestId('session-favorite-0').waitFor()
  await page.getByLabel('Edit favorite').first().click()
  const form = page.getByTestId('session-favorite-form')
  await form.waitFor()
  check('the hint says effort does not apply', await form.getByText("Reasoning effort doesn't apply to this model.").isVisible())
  check('Save is disabled until the level is cleared', await page.getByTestId('session-favorite-save').isDisabled())
  await settingsShot(page, 'settings-favorites-no-effort')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // A favorite on an agent template only its project declares names the folder it starts in.
  const { ctx, page, errors } = await open('scene=sidebar&project=1', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  const row = page.getByTestId('new-chat-with-favorite-0')
  await row.waitFor()
  await page.waitForTimeout(500) // let the flyout's open animation settle
  check('the row names the project folder', (await row.textContent()).includes('repo-reviewer · payments-service · claude-sonnet-5.5'))
  await shot(page, 'create-menu-project')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
{
  // Two favorites whose projects share a folder name: each row names its whole path.
  const { ctx, page, errors } = await open('scene=sidebar&clash=1', { width: 1024, height: 640 })
  await openCreateMenu(page)
  await page.getByTestId('new-chat-with-favorite').hover()
  await page.getByTestId('new-chat-with-favorite-1').waitFor()
  await page.waitForTimeout(500) // let the flyout's open animation settle
  check('the first row names its whole path', (await page.getByTestId('new-chat-with-favorite-0').textContent()).includes('/home/dev/client-a/service'))
  check('the second row names its whole path', (await page.getByTestId('new-chat-with-favorite-1').textContent()).includes('/home/dev/client-b/service'))
  await shot(page, 'create-menu-project-clash')
  check('no page errors', errors.length === 0); if (errors.length) console.log(errors)
  await ctx.close()
}
await browser.close()
process.exit(failures)

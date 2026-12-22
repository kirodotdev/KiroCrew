/**
 * Screenshots for the approval-mode menu redesign, light and dark:
 *   menu           the chat's approval-mode menu, opened from its real trigger
 *   how            Settings > Security > How approvals work
 *   sessions       Settings > Chat > Sessions, around Default Memory Mode
 *   highlight      the same page opened by the menu's "Change default mode" link
 *   dropdown       (after only) the Default Approval Mode list open
 *   changed        (after only) Reads picked: the note and "Use in open chats too"
 *   use-open-tip   (after only) the tip a mouse resting on that button opens,
 *                  end-aligned to the button, at 1280px and 390px wide
 *   info-tip       (after only) the row's info mark, opened by keyboard focus
 *   menu-yolo      (after only) the menu with YOLO offered per chat
 *   applied / not-saved / apply-failed / apply-changed / overlay  (after only)
 *                  the note after a press: done, done but not confirmed saved,
 *                  refused, changed in another window, held by config.local.json
 *   gateway-yolo   (after only) YOLO holds the whole gateway: no press
 *   afm            (after only) the note after picking Approve for me
 *   policy         (after only) Trust stored while the policy disables it, at rest and list open
 *
 * Gateway-free: every /api call is answered here. Run against a Vite dev server
 * of the tree to shoot (the same script shoots main for the "before" set):
 *   npx vite --host 127.0.0.1 --port 6831 --strictPort
 *   node scripts/capture-approval-menu-redesign.mjs http://127.0.0.1:6831 <outDir> before|after
 *
 * The "before" set runs against a checkout of main, which lacks the menu's
 * capture page: copy website/capture/approval-menu-redesign.{html,tsx} and this
 * script into that checkout first.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { json, stubDashboardApi, logPageProblems } from './lib/stub-dashboard-api.mjs'
import { SECURITY_RAIL_FIXTURES } from './lib/security-fixtures.mjs'

const BASE = process.argv[2] || 'http://127.0.0.1:6831'
const OUT = process.argv[3] || '../temp-screenshots/approval-menu-redesign'
const PHASE = process.argv[4] || 'after'
mkdirSync(OUT, { recursive: true })
let failed = false

function check(name, ok, detail = '') {
  console.log(`${PHASE} ${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
  return ok
}

const browser = await chromium.launch()

async function newPage(theme, width = 1400, height = 900, { mode = 'off', status = {}, allChats = null } = {}) {
  const config = { default_memory_mode: 'persistent', default_approval_mode: mode }
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 2, colorScheme: theme })
  await stubDashboardApi(page, {
    theme,
    localStorageEntries: { 'mc-import-onboarded': '1', 'mc-privacy-acked': '1' },
    extra: async (path, route) => {
      const req = route.request()
      if (path === '/api/auth/me') { await json(route, { user: 'owner', app: '', owner_ok: true }); return true }
      if (path === '/api/dashboard/config') {
        if (req.method() !== 'GET') Object.assign(config, req.postDataJSON() || {})
        await json(route, config); return true
      }
      if (path === '/api/chat/all-chats-mode') {
        if (allChats === 'fail') { await json(route, { error: 'down' }, 500); return true }
        if (allChats === 'changed') { await json(route, { ok: false, code: 'all_chats_changed', mode: 'normal' }, 409); return true }
        if (allChats === 'overlay') { await json(route, { ok: false, code: 'all_chats_overlay_owned', error: 'dashboard.default_approval_mode is set in config.local.json, which overrides All chats. Change or remove it there.' }, 409); return true }
        await json(route, { ok: true, mode: req.postDataJSON()?.mode, applied: 3, ...(allChats === 'not_saved' ? { saved: false } : {}) }); return true
      }
      if (path === '/api/status') { await json(route, { sessions: 0, crons: 0, lessons: 0, uptime: 120, version: '0.5.0', ...status }); return true }
      // Not part of these shots; an error keeps its row in its load-failed state.
      if (path === '/api/chat/title-prompt') { await json(route, {}, 503); return true }
      if (path in SECURITY_RAIL_FIXTURES) { await json(route, SECURITY_RAIL_FIXTURES[path]); return true }
      return false
    },
  })
  // Vite serves source modules under /src/api/: those go to the dev server, not the stub.
  await page.route(u => new URL(u).pathname.startsWith('/src/'), route => route.continue())
  logPageProblems(page)
  return page
}

const shotEl = (page, loc, name, pad = 16) => loc.boundingBox().then(b => page.screenshot({
  path: `${OUT}/${name}.png`,
  clip: { x: Math.max(0, b.x - pad), y: Math.max(0, b.y - pad), width: b.width + pad * 2, height: b.height + pad * 2 },
}))

// The Sessions card around Default Memory Mode: the rows before and after it.
async function shotSessions(page, name, extraBelow = 0, toRightEdge = false, vw = 1400, vh = 900) {
  const card = page.locator('[data-settings-card]').filter({ has: page.locator('[data-setting-key="dashboard.default_memory_mode"]') }).first()
  const mem = page.locator('[data-setting-key="dashboard.default_memory_mode"]')
  await mem.evaluate(el => el.scrollIntoView({ block: 'center' }))
  await page.waitForTimeout(150)
  const c = await card.boundingBox()
  const m = await mem.boundingBox()
  const y = Math.max(0, m.y - 170)
  await page.screenshot({ path: `${OUT}/${name}.png`, clip: { x: Math.max(0, c.x - 16), y, width: Math.min(vw, toRightEdge ? vw - (c.x - 16) : c.width + 32), height: Math.min(vh - y, 470 + extraBelow) } })
}

for (const theme of ['light', 'dark']) {
  // ---- menu
  let page = await newPage(theme, 720, 640)
  await page.goto(`${BASE}/capture/approval-menu-redesign.html?theme=${theme}`)
  await page.getByLabel('Approval mode: Normal').click()
  await page.getByRole('menuitem').first().waitFor()
  await page.waitForTimeout(500)
  const menu = page.getByRole('menu')
  const items = await page.getByRole('menuitem').count()
  if (check(`menu-${theme}`, items >= 4, `items=${items}`)) await shotEl(page, menu, `${PHASE}-menu-${theme}`)
  await page.close()

  // ---- How approvals work
  page = await newPage(theme, 1400, 1100)
  await page.goto(`${BASE}/settings/security/approvalFlow${PHASE === 'after' ? '#approval-modes' : ''}`)
  await page.getByText('Two engines decide every tool call', { exact: false }).first().waitFor({ timeout: 30000 })
  await page.waitForTimeout(1200)
  const modes = await page.locator('#approval-modes').count()
  if (check(`how-${theme}`, PHASE === 'before' || modes === 1, `modes=${modes}`)) {
    await page.screenshot({ path: `${OUT}/${PHASE}-how-approvals-work-${theme}.png` })
  }
  await page.close()

  // ---- Sessions
  page = await newPage(theme, 1400, 900)
  await page.goto(`${BASE}/settings/chat/sessions`)
  const memRow = page.locator('[data-setting-key="dashboard.default_memory_mode"]')
  await memRow.waitFor({ timeout: 30000 })
  await memRow.scrollIntoViewIfNeeded()
  await page.evaluate(() => window.scrollBy(0, 0))
  await page.waitForTimeout(800)
  const apRow = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
  const hasRow = await apRow.count()
  if (check(`sessions-${theme}`, PHASE === 'before' ? hasRow === 0 : hasRow === 1, `row=${hasRow}`)) {
    await shotSessions(page, `${PHASE}-sessions-${theme}`)
  }

  if (PHASE === 'after') {
    // ---- dropdown open
    await apRow.getByRole('combobox').click()
    await page.getByRole('option', { name: 'Reads' }).waitFor()
    await page.waitForTimeout(300)
    await shotSessions(page, `after-sessions-dropdown-${theme}`, 120)
    // ---- Reads picked
    await page.getByRole('option', { name: 'Reads' }).click()
    const note = page.getByTestId('default-approval-mode-changed')
    await note.waitFor()
    await page.waitForTimeout(400)
    const text = await note.innerText()
    const picked = await apRow.getByRole('combobox').innerText()
    if (check(`changed-${theme}`, picked.includes('Reads') && text.includes('Your open chats keep their mode.'), JSON.stringify({ picked, text }))) {
      await shotSessions(page, `after-sessions-changed-${theme}`, 60)
    }
    // ---- the info mark's popover, on keyboard focus
    await apRow.getByRole('button', { name: 'More information' }).focus()
    const info = page.getByRole('tooltip').filter({ hasText: 'Applies to new chats only' })
    await info.waitFor()
    await page.waitForTimeout(200)
    if (check(`info-tip-${theme}`, await info.isVisible())) {
      await shotSessions(page, `after-sessions-info-tip-${theme}`, 60)
    }
  }
  await page.close()

  // ---- the button's tip, on hover, at a desktop and a phone width
  if (PHASE === 'after') {
    for (const width of [1280, 390]) {
      page = await newPage(theme, width, 900)
      await page.goto(`${BASE}/settings/chat/sessions`)
      const row = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
      await row.waitFor({ timeout: 30000 })
      await row.scrollIntoViewIfNeeded()
      await row.getByRole('combobox').click()
      await page.getByRole('option', { name: 'Reads' }).click()
      const useOpen = page.getByTestId('default-approval-mode-use-open')
      await useOpen.scrollIntoViewIfNeeded()
      await useOpen.hover()
      const tip = page.getByRole('tooltip').filter({ hasText: 'including chats with their own pick' })
      await tip.waitFor()
      await page.waitForTimeout(250)
      const card = page.locator('[data-settings-card]').filter({ has: row }).first()
      const t = await tip.boundingBox()
      const c = await card.boundingBox()
      // Inside the card, and no wider than its own 20rem (320px) cap: the card bound must not lift it.
      const inside = t.x >= c.x && t.x + t.width <= c.x + c.width && t.width <= 321
      if (check(`use-open-tip-${width}-${theme}`, inside, `tip ${Math.round(t.x)}..${Math.round(t.x + t.width)} card ${Math.round(c.x)}..${Math.round(c.x + c.width)}`)) {
        const b = await useOpen.boundingBox()
        const y = Math.max(0, t.y - 120)
        await page.screenshot({ path: `${OUT}/after-sessions-use-open-tip-${width}-${theme}.png`, clip: { x: Math.max(0, c.x - 16), y, width: Math.min(width - Math.max(0, c.x - 16), c.width + 32), height: Math.min(900 - y, b.y + b.height + 120 - y) } })
      }
      await page.close()
    }
  }

  if (PHASE === 'after') {
    // ---- the menu with YOLO offered per chat
    page = await newPage(theme, 720, 700)
    await page.goto(`${BASE}/capture/approval-menu-redesign.html?theme=${theme}&yolo=1`)
    await page.getByLabel('Approval mode: Normal').click()
    await page.getByTestId('approval-mode-row-yolo').waitFor()
    await page.waitForTimeout(400)
    if (check(`menu-yolo-${theme}`, true)) await shotEl(page, page.getByRole('menu'), `after-menu-yolo-${theme}`)
    await page.close()

    // ---- the note after a press: done, not confirmed saved, refused
    for (const [scene, allChats, text] of [
      ['applied', null, 'Done. Applied to 3 open chats.'],
      ['not-saved', 'not_saved', 'could not save the default'],
      ['apply-failed', 'fail', 'Could not change the open chats'],
      ['apply-changed', 'changed', 'Another window changed the default'],
      ['overlay', 'overlay', 'is set in config.local.json'],
    ]) {
      page = await newPage(theme, 1400, 900, { mode: 'trust', allChats })
      await page.goto(`${BASE}/settings/chat/sessions`)
      const row = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
      await row.waitFor({ timeout: 30000 })
      await page.getByTestId('default-approval-mode-use-open').click()
      const shown = page.getByText(text, { exact: false }).first()
      await shown.waitFor({ timeout: 15000 })
      await page.mouse.move(5, 5)
      await page.waitForTimeout(400)
      if (check(`${scene}-${theme}`, await shown.isVisible())) await shotSessions(page, `after-sessions-${scene}-${theme}`, 60)
      await page.close()
    }

    // ---- YOLO holds the whole gateway: the press is off and the row says why
    page = await newPage(theme, 1400, 900, { mode: 'trust', status: { yolo_scope: 'gateway', yolo: true } })
    await page.goto(`${BASE}/settings/chat/sessions`)
    await page.locator('[data-setting-key="dashboard.default_approval_mode"]').waitFor({ timeout: 30000 })
    const yoloLine = page.getByText('YOLO is on for the whole gateway', { exact: false })
    await yoloLine.waitFor({ timeout: 15000 })
    await page.waitForTimeout(300)
    if (check(`gateway-yolo-${theme}`, await page.getByTestId('default-approval-mode-use-open').isDisabled())) await shotSessions(page, `after-sessions-gateway-yolo-${theme}`, 60)
    await page.close()

    // ---- the note after picking Approve for me
    page = await newPage(theme, 1400, 900)
    await page.goto(`${BASE}/settings/chat/sessions`)
    const arow = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
    await arow.waitFor({ timeout: 30000 })
    await arow.getByRole('combobox').click()
    await page.getByRole('option', { name: 'Approve for me' }).click()
    const afm = page.getByText('New chats that can use Approve for me start on it', { exact: false })
    await afm.waitFor({ timeout: 15000 })
    await page.waitForTimeout(300)
    if (check(`afm-${theme}`, await afm.isVisible())) await shotSessions(page, `after-sessions-afm-${theme}`, 60)
    await page.close()

    // ---- Trust stored while the policy disables it, list open
    page = await newPage(theme, 1400, 900, { mode: 'trust', status: { disabled_approval_modes: ['trust'] } })
    await page.goto(`${BASE}/settings/chat/sessions`)
    const prow = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
    await prow.waitFor({ timeout: 30000 })
    await page.getByText('policy blocks Trust', { exact: false }).waitFor({ timeout: 15000 })
    // At rest first: the list would cover the way out, "Start new chats on Normal".
    const reset = page.getByTestId('default-approval-mode-reset')
    await reset.waitFor()
    await page.waitForTimeout(300)
    if (check(`policy-rest-${theme}`, await reset.isVisible() && (await reset.innerText()).includes('Start new chats on Normal'))) {
      await shotSessions(page, `after-sessions-policy-rest-${theme}`, 60)
    }
    await prow.getByRole('combobox').click()
    await page.getByRole('option', { name: 'Approve for me' }).waitFor()
    await page.waitForTimeout(300)
    const noButton = await page.getByTestId('default-approval-mode-use-open').count() === 0
      && await page.getByRole('option', { name: 'Trust' }).count() === 0
    if (check(`policy-${theme}`, noButton)) await shotSessions(page, `after-sessions-policy-${theme}`, 120)
    await page.close()
  }

  // ---- highlight (the "Change default mode" link's target)
  if (PHASE === 'after') {
    page = await newPage(theme, 1400, 900)
    await page.goto(`${BASE}/settings/chat/sessions?highlight=key:dashboard.default_approval_mode`)
    const row = page.locator('[data-setting-key="dashboard.default_approval_mode"]')
    await row.waitFor({ timeout: 30000 })
    await page.waitForTimeout(400)
    await shotSessions(page, `after-sessions-highlight-${theme}`)
    check(`highlight-${theme}`, true, 'shot taken inside the 2s flash')
    await page.close()
  }
}

await browser.close()
if (failed) process.exit(1)

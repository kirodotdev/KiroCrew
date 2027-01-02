import { test, expect, type APIRequestContext, type BrowserContext, type Page } from '@playwright/test'
import { phoneTopBarSettled } from './helpers/phoneTopBar'

/**
 * On a title-only card ("Title-Only Session Cards" on) the marks after the
 * title share the title line with the row's hover and focus actions, which are
 * absolutely placed over the row's top right (SessionRow, IconButtonGroup). The
 * line ends before the actions while they show, the title keeps at least half
 * the line, and the marks are clipped at its end; where the row's content box
 * is under 192px a pointer card shows More options alone (its menu lists Fork
 * and Close), so the line keeps one button clear instead of three
 * (compactTitleMarks.tsx, CompactTitleRow). While a guide step forces the open
 * row's actions on, at rest too, the line keeps them clear; under 192px they
 * are More options and the button the step points at.
 *
 * The widest title lines are a collapsed code channel conductor whose worker
 * waits on an approval (approval glyph, channel badge, the "Show 1 worker
 * session" fold, the worker's want) and a Paused Conductor mode root with a
 * crew ask (bolt, Pause, Hand). At the 180px minimum sidebar the fold sat
 * under More options, so a click on it opened the row menu. A Conductor mode
 * root whose crew read failed adds a second line, the full card's crew line
 * with its notice, and that line's "Ask the agent" button must keep clear of
 * the actions too: the actions' box (the group's padding and border, not only
 * its buttons) reaches 8px under the title line, so the line starts 8px down.
 * A running root whose crew member waits on an approval says "Needs you"
 * before that notice, and where both do not fit the notice wraps under it.
 *
 * jsdom and happy-dom compute no layout, so only a real browser can see this.
 * The measured claims, at 180, 260 (the default) and 400px, with the mouse over
 * the title's start and with the row reached by keyboard focus (mouse parked
 * outside the sidebar), for both rows:
 *   1. More options shows (opacity above 0, a real box), so every action stays
 *      reachable;
 *   2. no mark on the title line, and no pressable mark under it, overlaps a
 *      shown action button or the actions' box by more than TOLERANCE;
 *   3. at the centre of each pressable mark (the badge link, the fold, the
 *      notice's "Ask the agent") `elementFromPoint` lies inside that mark, so
 *      a click lands on it;
 *   4. the title keeps at least half the line's content box and shows at
 *      least one character of its text, so the row stays named.
 * A mark is measured by its VISIBLE part, its box cut to every clip up to
 * the marks span's. Where the marks do not fit beside the title's floor the
 * last ones are cut: the conductor's worker want at 180 and 260px, and its
 * fold too while the guide forces the strip at 180px, the only place a
 * pressable mark is cut away whole (WHOLLY_CLIPPED). On every row measured
 * here the attention mark stays whole: a Conductor mode root's bolt and
 * Paused are cut before its crew ask, which the guide case on the open
 * Paused root checks.
 *
 * The conductor's channel, the worker's parent link and approval wait, the
 * crew roots' flags, running state and members' approval waits are not seeded
 * through the API (they need a Slack channel and a running crew): the `slots`
 * frames on /api/ws are rewritten, and the root's crew-workers read is answered
 * as a Paused crew whose one worker waits on an approval; the failed roots'
 * reads are answered with HTTP 500.
 *
 * A session that is popped out, incognito, released, muted and pinned keeps
 * those markers on its title line, last, so on a short line they are cut
 * first; the conductor is pinned too, so its pin follows the fold and want.
 *
 * Those markers give up their width before the runs-elsewhere chip does: a
 * remote row that also carries them keeps the chip exactly as wide as an
 * otherwise identical remote row without them, at rest and on hover.
 *
 * A row that draws no absolute action strip (a phone-width window, whose ⋮
 * is in flow; a peer or opens-elsewhere row, which has no actions) keeps its
 * title line on hover: the title's width and every mark's x stay put.
 *
 * SERIAL-RUN DEPENDENCY: the gate runs workers: 1; this spec seeds its own
 * sessions and deletes them in afterEach.
 */

test.use({ timezoneId: 'UTC', locale: 'en-US' })

const TOLERANCE = 0.5
const WIDTHS = [180, 260, 400] as const
const COND_TITLE = 'Code channel conductor for the billing pipeline migration and its rollout plan'
const ROOT_TITLE = 'Crew: audit the payment retries and alerts'
const FAILED_TITLE = 'Crew: migrate the search index to the new cluster'
const WAITING_TITLE = 'Crew: rotate the API keys across all services'
const STATE_TITLE = 'Incognito review of the quarterly billing exports'
/** The session-state markers' English labels, in title-line order (muted, then compactTitleMarks.tsx's). */
const STATE_LABELS = ['Muted: no chime, toast or badge', 'Popped out to a separate window', 'Incognito — no memory writes', 'Asleep: wakes on the next message', 'Pinned']
const REMOTE_TITLE = 'Build the release artifacts on the build box'
/** The runs-elsewhere chip's width on a row, at rest (mouse parked outside the sidebar) and with the mouse over its title. */
async function chipWidths(page: Page, key: string) {
  const chip = page.locator(`[data-slot-key="${key}"] [data-session-row] [data-testid="remote-crew-chip"]`).first()
  await page.mouse.move(1240, 880)
  await settle(page)
  const rest = (await chip.boundingBox())!.width
  await hoverTitle(page, key)
  const hover = (await chip.boundingBox())!.width
  return { rest, hover }
}
/** A popped-out session's ExternalLink: a second tab on the popout route announces it, as the real window does. */
async function popOut(context: BrowserContext, key: string) {
  const popout = await context.newPage()
  await popout.goto(`/popout/chat?sid=${encodeURIComponent(key)}`)
  return popout
}
/** The failed-read root's pressable notice action, by its English label. */
const FAILED_PRESSABLE = ['Ask the agent']
const CHANNEL = { channel_name: 'fix-billing-pipeline', status: 'active', web_url: 'https://slack.com/app_redirect?channel=C0CODE1&team=T0TEAM1' }
/** The conductor's pressable marks, by their English labels (the spec pins en-US). */
const COND_PRESSABLE = ['Open #fix-billing-pipeline in Slack', 'Show 1 worker session']
const ACTION_LOCATIONS = ['sessions.row-menu', 'sessions.row-duplicate', 'sessions.row-close']

const seeded: string[] = []

test.afterEach(async ({ page, request }) => {
  // Drop the handlers so a slots read still inside route.fetch at close cannot fail the test.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  for (const key of seeded.splice(0)) await request.delete(`/api/chat/slots/${key}`)
})

async function seedSlot(request: APIRequestContext, title: string): Promise<string> {
  const res = await request.post('/api/chat/slots', { data: { agent: 'default' } })
  expect(res.ok(), 'POST /api/chat/slots should succeed').toBe(true)
  const { key } = await res.json() as { key: string }
  seeded.push(key)
  const titled = await request.patch(`/api/chat/slots/${key}/title`, { data: { title } })
  expect(titled.ok(), `title for slot ${key} should succeed`).toBe(true)
  return key
}

type Rewrite = Record<string, Record<string, unknown>>

/** Rewrite the rows named in `rows` wherever the session list reaches the page:
 *  the `GET /api/chat/slots` answer and the `slots` / `slots_diff` frames on /api/ws. */
async function rewriteSlots(page: Page, rows: Rewrite) {
  const patch = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(patch)
    if (!value || typeof value !== 'object') return value
    const obj = value as Record<string, unknown>
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(obj)) out[k] = patch(v)
    const extra = typeof obj.key === 'string' ? rows[obj.key] : undefined
    return extra ? { ...out, ...extra } : out
  }
  await page.route(url => url.pathname === '/api/chat/slots', async route => {
    if (route.request().method() !== 'GET') { await route.fallback(); return }
    const response = await route.fetch()
    await route.fulfill({ response, json: patch(await response.json()) })
  })
  await page.routeWebSocket(/\/api\/ws(?:\?|$)/, socket => {
    const server = socket.connectToServer()
    server.onMessage(message => {
      if (typeof message !== 'string') { socket.send(message); return }
      let frame: { type?: string }
      try { frame = JSON.parse(message) } catch { socket.send(message); return }
      socket.send(frame.type === 'slots' || frame.type === 'slots_diff' ? JSON.stringify(patch(frame)) : message)
    })
  })
}

/** Answer the root's worker list as a Paused crew whose one worker waits on an approval. */
async function pausedCrew(page: Page, root: string, member: string) {
  await page.route(url => url.pathname === `/api/chat/slots/${encodeURIComponent(root)}/crew-workers`, route => route.fulfill({
    status: 200,
    json: {
      paused: true,
      workers: [{ key: member, title: 'Member', agent: 'kirocrew-worker', status: 'needs_approval', group: 'approval', last_activity: '', ledger_item: '', created_by: root }],
    },
  }))
}

/** Answer the root's worker list with a server error, so its crew read fails. */
async function failedCrew(page: Page, root: string) {
  await page.route(url => url.pathname === `/api/chat/slots/${encodeURIComponent(root)}/crew-workers`, route => route.fulfill({
    status: 500,
    json: { error: 'crew read failed' },
  }))
}

/** Seed localStorage once per tab (first load), so a later reload keeps what
 *  `setWidth` wrote in between. */
async function seedStorage(context: BrowserContext, width: number) {
  await context.addInitScript(({ width }) => {
    if (sessionStorage.getItem('spec-title-only-hover-seeded')) return
    sessionStorage.setItem('spec-title-only-hover-seeded', '1')
    localStorage.setItem('mc-onboarded', '1')
    let cfg: Record<string, unknown> = {}
    try { cfg = JSON.parse(localStorage.getItem('mc-chat-config') || '{}') || {} } catch { cfg = {} }
    localStorage.setItem('mc-chat-config', JSON.stringify({ ...cfg, compactSessionCards: true }))
    localStorage.setItem('mc-sidebar-width', String(width))
  }, { width })
}

async function setWidth(page: Page, width: number) {
  await page.evaluate(width => localStorage.setItem('mc-sidebar-width', String(width)), width)
  await page.reload()
}

/** Wait until every finite animation and transition (the actions' fade) has finished. */
async function settle(page: Page) {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter(a => Number.isFinite(a.effect?.getComputedTiming().endTime ?? Infinity))
    await Promise.all(finite.map(a => a.finished.catch(() => undefined)))
  })
}

type Box = { left: number; right: number; top: number; bottom: number }
type Mark = { label: string; testid: string | null; box: Box; visible: Box | null; pressable: boolean; hitInside: boolean; hit: string }
type Title = { width: number; line: number; chars: number; text: string }
type Measure = { focusVisible: boolean; hovered: boolean; title: Title; marks: Mark[]; actions: { id: string; box: Box }[] }
/** The actions' box: the IconButtonGroup that holds More options, its padding and border included. */
const ACTION_BOX = 'action box'

async function measure(page: Page, key: string, locations: string[]): Promise<Measure> {
  return page.evaluate(({ key, locations, boxId }) => {
    const box = (el: Element) => {
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }
    }
    const opacity = (el: Element | null) => {
      let o = 1
      for (let e = el; e && e !== document.documentElement; e = e.parentElement) o *= parseFloat(getComputedStyle(e).opacity)
      return o
    }
    const row = document.querySelector(`[data-slot-key="${window.CSS.escape(key)}"] [data-session-row]`)!
    const marksEl = row.querySelector('[data-testid="session-compact-marks"]')!
    // A failed crew read's notice line under the title: its hand-off is a pressable mark too.
    const notice = [...row.querySelectorAll('[data-testid="crew-root-summary"] button')]
    const pressables = [...marksEl.querySelectorAll('button, a, [role="button"]'), ...notice]
    const glyphs = [...marksEl.querySelectorAll('[aria-label]'), ...notice].filter(el => !pressables.some(p => p !== el && p.contains(el)))
    // A mark's visible part: its box cut to every clipping span between it and the marks span, that one included (a notice line's button is in none).
    const marks = glyphs.map(el => {
      const b = box(el)
      const cut = { ...b }
      for (let e = el.parentElement; e && marksEl.contains(e); e = e.parentElement) {
        if (getComputedStyle(e).overflowX === 'visible') continue
        const c = box(e)
        cut.left = Math.max(cut.left, c.left)
        cut.right = Math.min(cut.right, c.right)
      }
      const visible = cut.right - cut.left > 0 ? cut : null
      const hit = visible && document.elementFromPoint((visible.left + visible.right) / 2, (visible.top + visible.bottom) / 2)
      return {
        label: el.getAttribute('aria-label') ?? el.textContent?.trim() ?? '', testid: el.getAttribute('data-testid'), box: b, visible, pressable: pressables.includes(el),
        hitInside: !!hit && el.contains(hit), hit: hit?.closest('[aria-label]')?.getAttribute('aria-label') ?? hit?.tagName ?? '',
      }
    })
    // The title: its width, the line's content box, and how many characters show before the ellipsis.
    const titleEl = row.querySelector('[data-session-title]')!
    const line = marksEl.parentElement!
    const lineStyle = getComputedStyle(line)
    const lineWidth = line.getBoundingClientRect().width - parseFloat(lineStyle.paddingLeft) - parseFloat(lineStyle.paddingRight)
    const titleStyle = getComputedStyle(titleEl)
    const end = titleEl.getBoundingClientRect().right - parseFloat(titleStyle.paddingRight)
    const canvas = document.createElement('canvas').getContext('2d')!
    canvas.font = `${titleStyle.fontWeight} ${titleStyle.fontSize} ${titleStyle.fontFamily}`
    const room = end - (titleEl.scrollWidth > titleEl.clientWidth ? canvas.measureText('…').width : 0)
    const walker = document.createTreeWalker(titleEl, NodeFilter.SHOW_TEXT)
    let chars = 0
    let text = ''
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      for (let i = 0; i < n.textContent!.length; i++) {
        const range = document.createRange()
        range.setStart(n, i)
        range.setEnd(n, i + 1)
        const r = range.getBoundingClientRect()
        if (r.width > 0 && r.right <= room + 0.5) { chars += 1; text += n.textContent![i] }
      }
    }
    const title = { width: titleEl.getBoundingClientRect().width, line: lineWidth, chars: text.trim() ? chars : 0, text }
    const group = row.querySelector(`[data-ui-location="${locations[0]}"]`)?.parentElement ?? null
    const actions = [...locations.map(id => ({ id, el: row.querySelector(`[data-ui-location="${id}"]`) })), { id: boxId, el: group }]
      .filter(a => a.el && opacity(a.el) > 0 && a.el.getBoundingClientRect().width > 0)
      .map(a => ({ id: a.id, box: box(a.el!) }))
    return { focusVisible: row.matches(':focus-visible'), hovered: row.matches(':hover'), title, marks, actions }
  }, { key, locations, boxId: ACTION_BOX })
}

function overlap(a: Box, b: Box) {
  const w = Math.min(a.right, b.right) - Math.max(a.left, b.left)
  const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
  return w > 0 && h > 0 ? w : 0
}

async function hoverTitle(page: Page, key: string) {
  const title = page.locator(`[data-slot-key="${key}"] [data-session-row] [data-session-title]`).first()
  const b = (await title.boundingBox())!
  await page.mouse.move(b.x + 4, b.y + b.height / 2)
  await settle(page)
}

async function focusByKeyboard(page: Page, key: string) {
  const viewport = page.viewportSize()!
  await page.mouse.move(viewport.width - 40, viewport.height - 20)
  await page.keyboard.press('Shift')
  await page.locator(`[data-slot-key="${key}"] [data-session-row]`).first().focus()
  await settle(page)
}

/** The pressable marks the title's floor leaves no room for, per width and state: only the conductor's fold, at 180px while the guide forces the strip. */
const WHOLLY_CLIPPED: Record<string, string[]> = { '180 forced': ['Show 1 worker session'] }

function assertClear(m: Measure, where: string, expectPressable: string[], clippedKey = '') {
  const shown = m.actions.map(a => a.id)
  expect.soft(shown, `${where}: More options shows`).toContain('sessions.row-menu')
  expect.soft(shown, `${where}: the actions' box is measured`).toContain(ACTION_BOX)
  for (const label of expectPressable) {
    expect.soft(m.marks.some(x => x.pressable && x.label === label), `${where}: the pressable mark "${label}" is on the card`).toBe(true)
  }
  expect.soft(m.title.width, `${where}: the title keeps at least half the line`).toBeGreaterThanOrEqual(m.title.line / 2 - TOLERANCE)
  expect.soft(m.title.chars, `${where}: the title shows at least one character`).toBeGreaterThanOrEqual(1)
  const clipped = m.marks.filter(x => x.pressable && !x.visible).map(x => x.label)
  expect.soft(clipped, `${where}: only the marks the title's floor needs the room of are cut away whole`).toEqual(WHOLLY_CLIPPED[clippedKey] ?? [])
  for (const mark of m.marks) {
    if (mark.testid === 'session-compact-attention') {
      expect.soft(mark.visible?.right, `${where}: the attention mark "${mark.label}" stays whole`).toBe(mark.box.right)
    }
    if (!mark.visible) continue
    for (const a of m.actions) {
      expect.soft(overlap(mark.visible, a.box), `${where}: "${mark.label}" does not sit under ${a.id}`).toBeLessThanOrEqual(TOLERANCE)
    }
    if (mark.pressable) expect.soft(mark.hitInside, `${where}: a click at the centre of the visible part of "${mark.label}" lands on it, not on "${mark.hit}"`).toBe(true)
  }
}

/** Where everything fits (400px), no mark is cut at all. */
function assertWhole(m: Measure, where: string) {
  for (const mark of m.marks) expect.soft(mark.visible, `${where}: "${mark.label}" shows whole`).toEqual(mark.box)
}

/** A guide this tab takes over, served by routing /api/guide/*: a `ui.find` on
 *  the open row's Close session, held at the step the test names (a report
 *  answers the guide unchanged, so the step stays on screen). */
async function guideOnClose(page: Page, slot: string) {
  let guide: Record<string, unknown> | null = null
  await page.route(url => url.pathname.startsWith('/api/guide/'), async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/guide/pending') { await route.fulfill({ json: { guides: guide ? [guide] : [] } }); return }
    if (path === '/api/guide/claim' && guide) {
      const { tab_id } = route.request().postDataJSON() as { tab_id: string }
      guide = { ...guide, owner_tab: tab_id, revision: (guide.revision as number) + 1 }
    }
    await route.fulfill(guide ? { json: { guide } } : { status: 404, json: { error: 'no guide' } })
  })
  return (stepIndex: number) => {
    guide = {
      guide_id: `spec-guide-${stepIndex}`, slot_key: slot, status: 'active', revision: 1, owner_tab: 'another-tab', action_index: 0, step_index: stepIndex,
      actions: [{ id: 'ui.find', params: { route: '/chat', label: 'Close session', role: 'button', location_id: 'sessions.row-close' } }],
      reason: null, expires_at: null, lease_expires_at: null,
    }
  }
}

test.describe('Title-only session cards with their actions showing', () => {
  test('no title-line mark sits under the hover or focus actions at any sidebar width', async ({ page, context, request }) => {
    // Three widths, each a reload and several 15s waits, one of them soft: the default 30s cannot hold a soft wait that expires.
    test.slow()
    await page.setViewportSize({ width: 1280, height: 900 })
    const cond = await seedSlot(request, COND_TITLE)
    const worker = await seedSlot(request, 'Worker: fix the ledger rounding')
    const root = await seedSlot(request, ROOT_TITLE)
    const member = await seedSlot(request, 'Member: review the retry policy')
    const failed = await seedSlot(request, FAILED_TITLE)
    const waiting = await seedSlot(request, WAITING_TITLE)
    const waitingMember = await seedSlot(request, 'Member: update the vault policies')
    const state = await seedSlot(request, STATE_TITLE)
    const remotePlain = await seedSlot(request, REMOTE_TITLE)
    const remoteState = await seedSlot(request, REMOTE_TITLE)
    await seedStorage(context, WIDTHS[0])
    await pausedCrew(page, root, member)
    await failedCrew(page, failed)
    await failedCrew(page, waiting)
    await rewriteSlots(page, {
      [cond]: { code_channel: CHANNEL, agent: 'kirocrew-conductor', pinned: true },
      [worker]: { agent: 'kirocrew-worker', parent: { slot: cond, key: cond }, pending_approval: true },
      [root]: { crew_mode_root: true, agent: 'kirocrew-conductor' },
      [member]: { agent: 'kirocrew-worker', crew_root: root, created_by: root, pending_approval: true },
      [failed]: { crew_mode_root: true, agent: 'kirocrew-conductor' },
      [waiting]: { crew_mode_root: true, agent: 'kirocrew-conductor', running: true },
      [waitingMember]: { agent: 'kirocrew-worker', crew_root: waiting, created_by: waiting, pending_approval: true },
      [state]: { muted: true, memory_mode: 'incognito', process: 'released', pinned: true },
      [remotePlain]: { executor: 'remote', instance_id: 'build-box' },
      [remoteState]: { executor: 'remote', instance_id: 'build-box', memory_mode: 'incognito', process: 'released', pinned: true },
    })
    await page.goto('/chat')
    await popOut(context, state)
    await page.bringToFront()

    const seen: string[] = []
    for (const width of WIDTHS) {
      if (width !== WIDTHS[0]) await setWidth(page, width)
      const condRow = page.locator(`[data-slot-key="${cond}"] [data-session-row]`).first()
      const rootRow = page.locator(`[data-slot-key="${root}"] [data-session-row]`).first()
      await expect(condRow.getByTestId('code-channel-crew-toggle')).toHaveAttribute('aria-expanded', 'false', { timeout: 15000 })
      await expect(condRow.getByTestId('session-compact-marks')).toBeVisible()
      await expect(rootRow.getByTestId('session-compact-crew-paused')).toBeVisible({ timeout: 15000 })
      await expect(rootRow.getByTestId('session-compact-attention')).toHaveAttribute('data-state', 'crew_needs_you')
      // Soft, so the other rows are still measured where the notice line is missing.
      const failedRow = page.locator(`[data-slot-key="${failed}"] [data-session-row]`).first()
      await expect.soft(failedRow.getByTestId('crew-root-summary').getByRole('button', { name: 'Ask the agent' }), `${width}px: the failed crew read's notice shows its hand-off at rest`).toBeVisible({ timeout: 15000 })
      const waitingRow = page.locator(`[data-slot-key="${waiting}"] [data-session-row]`).first()
      await expect.soft(waitingRow.getByTestId('crew-root-summary').getByRole('button', { name: 'Ask the agent' }), `${width}px: the approval-waiting root's notice shows its hand-off at rest`).toBeVisible({ timeout: 15000 })
      const stateMarks = page.locator(`[data-slot-key="${state}"] [data-session-row] [data-testid="session-compact-marks"] [role="img"]`)
      await expect(stateMarks, `${width}px: every session-state marker is on the title line`).toHaveCount(STATE_LABELS.length, { timeout: 15000 })
      expect(await stateMarks.evaluateAll(els => els.map(el => el.getAttribute('aria-label'))), `${width}px: the session-state markers show, last, with the full card's labels`).toEqual(STATE_LABELS)
      await expect.soft(page.locator(`[data-slot-key="${cond}"] [data-session-row] [data-testid="session-compact-marks"] > [data-testid="session-compact-state-marks"]:last-child [data-testid="session-row-pinned"]`), `${width}px: the conductor's pin is its last mark`).toHaveCount(1)
      await expect(page.locator(`[data-slot-key="${remoteState}"] [data-session-row] [data-testid="session-row-pinned"]`)).toHaveCount(1, { timeout: 15000 })
      const plainChip = await chipWidths(page, remotePlain)
      const stateChip = await chipWidths(page, remoteState)
      const chipWhere = `${width}px runs-elsewhere chip, without and with the state markers: ${JSON.stringify({ plainChip, stateChip })}`
      expect.soft(Math.abs(stateChip.rest - plainChip.rest), `${chipWhere}: the state markers give way before the chip at rest`).toBeLessThanOrEqual(TOLERANCE)
      expect.soft(Math.abs(stateChip.hover - plainChip.hover), `${chipWhere}: the state markers give way before the chip on hover`).toBeLessThanOrEqual(TOLERANCE)
      seen.push(chipWhere)
      await settle(page)
      const rows = [['code channel conductor', cond, COND_PRESSABLE], ['Paused crew root', root, []], ['failed-read crew root', failed, FAILED_PRESSABLE], ['approval-waiting failed-read crew root', waiting, FAILED_PRESSABLE], ['popped-out incognito released muted pinned session', state, []]] as const
      for (const [name, key, pressable] of rows) {
        await hoverTitle(page, key)
        const hover = await measure(page, key, ACTION_LOCATIONS)
        const hoverWhere = `${width}px ${name} on hover: ${JSON.stringify(hover)}`
        expect(hover.hovered, `${hoverWhere}: the row is hovered`).toBe(true)
        assertClear(hover, hoverWhere, [...pressable])
        await focusByKeyboard(page, key)
        const focus = await measure(page, key, ACTION_LOCATIONS)
        const focusWhere = `${width}px ${name} on keyboard focus: ${JSON.stringify(focus)}`
        expect(focus.focusVisible && !focus.hovered, `${focusWhere}: the row has keyboard focus and no hover`).toBe(true)
        assertClear(focus, focusWhere, [...pressable])
        if (width === 400) { assertWhole(hover, hoverWhere); assertWhole(focus, focusWhere) }
        seen.push(hoverWhere, focusWhere)
      }
    }
    test.info().annotations.push({ type: 'measurements', description: seen.join('\n') })
  })

  test('no title-line mark sits under the open row\'s actions while a guide step forces them on', async ({ page, context, request }) => {
    // Three widths x two steps, each a reload and a take-over.
    test.slow()
    await page.setViewportSize({ width: 1280, height: 900 })
    const cond = await seedSlot(request, COND_TITLE)
    const worker = await seedSlot(request, 'Worker: fix the ledger rounding')
    await seedSlot(request, 'Plan the quarterly roadmap review')
    await seedStorage(context, WIDTHS[0])
    await rewriteSlots(page, {
      [cond]: { code_channel: CHANNEL, agent: 'kirocrew-conductor' },
      [worker]: { agent: 'kirocrew-worker', parent: { slot: cond, key: cond }, pending_approval: true },
    })
    const serve = await guideOnClose(page, cond)
    const condRow = page.locator(`[data-slot-key="${cond}"] [data-session-row]`).first()
    const menu = condRow.locator('[data-ui-location="sessions.row-menu"]')
    const seen: string[] = []
    serve(0)
    await page.goto(`/chat?slot=${encodeURIComponent(cond)}`)
    for (const width of WIDTHS) {
      // A ui.find's two steps: open (the container search) and show (Close itself).
      for (const [stepIndex, stepName] of [[0, 'open'], [1, 'show']] as const) {
        if (width !== WIDTHS[0] || stepIndex !== 0) { serve(stepIndex); await setWidth(page, width) }
        await expect(condRow).toHaveAttribute('aria-current', 'true', { timeout: 15000 })
        await expect(condRow.getByTestId('code-channel-crew-toggle')).toHaveAttribute('aria-expanded', 'false', { timeout: 15000 })
        // The guide was another tab's: take it over, as a person would.
        await page.getByTestId('guide-take-over').click()
        await page.mouse.move(1240, 880)
        // Owned here, the step forces the open row's strip on at rest.
        await expect(menu.locator('..')).toHaveClass(/(^|\s)!opacity-100(\s|$)/, { timeout: 15000 })
        await expect(condRow.locator('[data-ui-location="sessions.row-close"]')).toBeVisible()
        await settle(page)
        const rest = await measure(page, cond, ACTION_LOCATIONS)
        const restWhere = `${width}px ${stepName} step at rest: ${JSON.stringify(rest)}`
        expect(rest.hovered || rest.focusVisible, `${restWhere}: the row is neither hovered nor focused`).toBe(false)
        // At the 180px minimum the row's content box is under 192px: More options and the step's Close only.
        const shown = width === 180 ? ['sessions.row-menu', 'sessions.row-close', ACTION_BOX] : [...ACTION_LOCATIONS, ACTION_BOX]
        expect.soft(rest.actions.map(a => a.id), `${restWhere}: the forced actions show`).toEqual(shown)
        assertClear(rest, restWhere, COND_PRESSABLE, `${width} forced`)
        await hoverTitle(page, cond)
        const hover = await measure(page, cond, ACTION_LOCATIONS)
        const hoverWhere = `${width}px ${stepName} step on hover: ${JSON.stringify(hover)}`
        expect(hover.hovered, `${hoverWhere}: the row is hovered`).toBe(true)
        assertClear(hover, hoverWhere, COND_PRESSABLE, `${width} forced`)
        await focusByKeyboard(page, cond)
        const focus = await measure(page, cond, ACTION_LOCATIONS)
        const focusWhere = `${width}px ${stepName} step on keyboard focus: ${JSON.stringify(focus)}`
        expect(focus.focusVisible && !focus.hovered, `${focusWhere}: the row has keyboard focus and no hover`).toBe(true)
        assertClear(focus, focusWhere, COND_PRESSABLE, `${width} forced`)
        if (width === 400) for (const [m, w] of [[rest, restWhere], [hover, hoverWhere], [focus, focusWhere]] as const) assertWhole(m, w)
        seen.push(restWhere, hoverWhere, focusWhere)
      }
    }
    test.info().annotations.push({ type: 'measurements', description: seen.join('\n') })
  })

  test('a Paused Conductor mode root keeps its crew ask whole while a guide step forces its actions on', async ({ page, context, request }) => {
    // Two widths x two steps, each a reload and a take-over.
    test.slow()
    await page.setViewportSize({ width: 1280, height: 900 })
    const root = await seedSlot(request, ROOT_TITLE)
    const member = await seedSlot(request, 'Member: review the retry policy')
    await seedStorage(context, WIDTHS[0])
    await pausedCrew(page, root, member)
    await rewriteSlots(page, {
      [root]: { crew_mode_root: true, agent: 'kirocrew-conductor' },
      [member]: { agent: 'kirocrew-worker', crew_root: root, created_by: root, pending_approval: true },
    })
    const serve = await guideOnClose(page, root)
    const rootRow = page.locator(`[data-slot-key="${root}"] [data-session-row]`).first()
    const menu = rootRow.locator('[data-ui-location="sessions.row-menu"]')
    const seen: string[] = []
    serve(0)
    await page.goto(`/chat?slot=${encodeURIComponent(root)}`)
    for (const width of [180, 260]) {
      for (const [stepIndex, stepName] of [[0, 'open'], [1, 'show']] as const) {
        if (width !== WIDTHS[0] || stepIndex !== 0) { serve(stepIndex); await setWidth(page, width) }
        await expect(rootRow).toHaveAttribute('aria-current', 'true', { timeout: 15000 })
        await expect(rootRow.getByTestId('session-compact-crew-paused')).toBeVisible({ timeout: 15000 })
        await expect(rootRow.getByTestId('session-compact-attention')).toHaveAttribute('data-state', 'crew_needs_you')
        await page.getByTestId('guide-take-over').click()
        await page.mouse.move(1240, 880)
        await expect(menu.locator('..')).toHaveClass(/(^|\s)!opacity-100(\s|$)/, { timeout: 15000 })
        await expect(rootRow.locator('[data-ui-location="sessions.row-close"]')).toBeVisible()
        await settle(page)
        const rest = await measure(page, root, ACTION_LOCATIONS)
        const restWhere = `${width}px Paused crew root ${stepName} step at rest: ${JSON.stringify(rest)}`
        expect(rest.hovered || rest.focusVisible, `${restWhere}: the row is neither hovered nor focused`).toBe(false)
        await hoverTitle(page, root)
        const hover = await measure(page, root, ACTION_LOCATIONS)
        const hoverWhere = `${width}px Paused crew root ${stepName} step on hover: ${JSON.stringify(hover)}`
        expect(hover.hovered, `${hoverWhere}: the row is hovered`).toBe(true)
        await focusByKeyboard(page, root)
        const focus = await measure(page, root, ACTION_LOCATIONS)
        const focusWhere = `${width}px Paused crew root ${stepName} step on keyboard focus: ${JSON.stringify(focus)}`
        expect(focus.focusVisible && !focus.hovered, `${focusWhere}: the row has keyboard focus and no hover`).toBe(true)
        for (const [m, w] of [[rest, restWhere], [hover, hoverWhere], [focus, focusWhere]] as const) {
          expect.soft(m.marks.some(x => x.testid === 'session-compact-attention'), `${w}: the crew ask is on the card`).toBe(true)
          assertClear(m, w, [])
        }
        seen.push(restWhere, hoverWhere, focusWhere)
      }
    }
    test.info().annotations.push({ type: 'measurements', description: seen.join('\n') })
  })

  test('a phone-width row, whose ⋮ is in flow, keeps its title and marks in place on hover', async ({ page, context, request }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const approval = await seedSlot(request, 'Deploy the staging stack with the new database settings')
    const remote = await seedSlot(request, 'Build the release artifacts on the build box')
    const long = await seedSlot(request, 'A very long session title about migrating the billing service to the new event pipeline without downtime')
    const state = await seedSlot(request, STATE_TITLE)
    await seedStorage(context, 260)
    await rewriteSlots(page, {
      [approval]: { pending_approval: true },
      [remote]: { executor: 'remote', instance_id: 'build-box' },
      [state]: { muted: true, memory_mode: 'incognito', process: 'released', pinned: true },
    })
    // The crew switcher can mount beside the toggle after the load and move it.
    await Promise.all([phoneTopBarSettled(page), page.goto('/chat')])
    // The phone session list is a drawer: open it from the top bar, as a person would.
    const toggle = page.getByTestId('mobile-topbar-sessions-toggle')
    await expect(toggle).toBeVisible({ timeout: 15000 })
    if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click()
    const rowOf = (key: string) => page.locator(`[data-slot-key="${key}"] [data-session-row]`).first()
    await expect(rowOf(approval).getByTestId('session-compact-attention')).toHaveAttribute('data-state', 'pending_approval', { timeout: 15000 })
    await expect(rowOf(remote).getByTestId('session-compact-marks')).not.toBeEmpty()
    await expect(rowOf(long)).toBeVisible()
    await expect(rowOf(state).getByTestId('session-row-pinned')).toBeVisible()
    const read = (key: string) => rowOf(key).evaluate(row => ({
      hovered: row.matches(':hover'),
      strip: !!row.querySelector('[data-ui-location="sessions.row-menu"]'),
      title: row.querySelector('[data-session-title]')!.getBoundingClientRect().width,
      marks: [...row.querySelector('[data-testid="session-compact-marks"]')!.children].map(el => el.getBoundingClientRect().left),
    }))
    for (const [name, key] of [['approval', approval], ['runs elsewhere', remote], ['long title', long], ['session-state markers', state]] as const) {
      await page.mouse.move(2, 842)
      await settle(page)
      const rest = await read(key)
      await hoverTitle(page, key)
      const hover = await read(key)
      const where = `390px ${name}: rest ${JSON.stringify(rest)}, hover ${JSON.stringify(hover)}`
      expect(!rest.hovered && hover.hovered, `${where}: hovered only after the move`).toBe(true)
      expect(hover.strip, `${where}: the phone row draws no absolute action strip`).toBe(false)
      expect(Math.abs(hover.title - rest.title), `${where}: the title keeps its width`).toBeLessThanOrEqual(TOLERANCE)
      expect(hover.marks.length, `${where}: the same marks`).toBe(rest.marks.length)
      hover.marks.forEach((x, i) => expect(Math.abs(x - rest.marks[i]), `${where}: mark ${i} keeps its x`).toBeLessThanOrEqual(TOLERANCE))
    }
  })
})

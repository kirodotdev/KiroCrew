import { test, expect, type Locator, type Page } from '@playwright/test'

/**
 * The Bots page's one Bot list in its two modes (`useRosterFloat`,
 * `RosterPart`): compact when it floats out of the header chip, full when it is
 * pinned. What a real browser alone can show: where things are while the list
 * moves, what a pointer that does not move lands on, and that the add rows stay
 * in view under many Bots. jsdom lays nothing out;
 * `MembersPage.rosterFloat.test.tsx` covers the rest.
 */

/** The real roster plus `n` made-up Bots, so nothing is written to the shared gateway. */
async function openBots(page: Page, n = 3) {
  await page.addInitScript(() => localStorage.setItem('mc-onboarded', '1'))
  await page.route(url => url.pathname === '/v1/crew/owner/bots' || url.pathname === '/api/members', async route => {
    if (route.request().method() !== 'GET') { await route.fallback(); return }
    const response = await route.fetch()
    const body = await response.json()
    const extra = Array.from({ length: n }, (_, i) => ({
      ...body.members[0], name: `list-bot-${i}`, slug: `list-bot-${i}`, display_name: `List bot ${i}`,
      slot_key: `member-list-bot-${i}`, bound: false, running: false, starred: false, has_dm_message: true, last_active_ts: 1000 - i,
    }))
    await route.fulfill({ response, json: { ...body, members: [...body.members, ...extra] } })
  })
  await page.goto('/members')
  await page.getByTestId('crewmate-switcher').waitFor({ timeout: 15000 })
  await expect(page.locator(`[data-member-row="list-bot-${n - 1}"]`)).toBeAttached({ timeout: 15000 })
}

const list = (page: Page) => page.getByTestId('member-roster')
const box = async (at: Locator) => { const b = await at.boundingBox(); expect(b).not.toBeNull(); return b! }

async function chipCentre(page: Page) {
  const b = await box(page.getByTestId('crewmate-switcher'))
  return [b.x + b.width / 2, b.y + b.height / 2] as const
}

test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: 'ignoreErrors' }) })

test.describe('The Bot list, compact on hover and full when pinned', () => {
  test.beforeEach(async ({ page }) => { await page.setViewportSize({ width: 1280, height: 800 }) })

  test('a pin moves search and rows one way only, and the sidebar button not at all', async ({ page }) => {
    await openBots(page)
    const [x, y] = await chipCentre(page)
    await page.mouse.move(x, y, { steps: 4 })
    await expect(list(page)).toHaveAttribute('data-mode', 'floating')
    await expect(page.getByTestId('member-compact-new')).toBeVisible()
    await expect(page.getByTestId('member-add')).not.toBeInViewport()
    const button = page.getByTestId('member-roster-hide')
    const before = await box(button)
    // Every painted frame of the move: the search's and the first row's top.
    const tops = await page.evaluate(() => new Promise<number[][]>(resolve => {
      const at = (s: string) => document.querySelector(`[data-testid="member-roster"] ${s}`)!.getBoundingClientRect()
      const seen: number[][] = []
      let quiet = 0
      const frame = () => {
        const now = [at('[data-testid="member-roster-hide"]').x, at('[data-testid="search-field-glass"]').y, at('[data-member-row]').y]
        quiet = seen.length > 1 && now.every((v, i) => v === seen[seen.length - 1][i]) ? quiet + 1 : 0
        seen.push(now)
        if (quiet > 20 && seen.length > 30) resolve(seen)
        else requestAnimationFrame(frame)
      }
      document.querySelector<HTMLElement>('[data-testid="member-roster-hide"]')!.click()
      requestAnimationFrame(frame)
    }))
    await expect(list(page)).toHaveAttribute('data-mode', 'pinned')
    await expect(page.getByTestId('member-add')).toBeInViewport()
    await expect(page.getByTestId('member-compact-new')).not.toBeInViewport()
    expect(new Set(tops.map(t => t[0])).size, 'the button stays put').toBe(1)
    expect(await box(button)).toEqual(before)
    for (const k of [1, 2]) {
      const steps = tops.slice(1).map((t, i) => t[k] - tops[i][k])
      expect(Math.min(...steps), 'nothing turns back').toBeGreaterThanOrEqual(-0.5)
      expect(tops[tops.length - 1][k], 'it ends lower, under the header').toBeGreaterThan(tops[0][k])
    }
  })

  test('a quick click on the chip pins, and after a hide the resting pointer brings nothing back', async ({ page }) => {
    await page.clock.install({ time: '2027-01-02T12:00:00Z' })
    await openBots(page)
    // One second on: a longer jump trips the chat's own load timeout.
    await page.clock.pauseAt(await page.evaluate(() => performance.timeOrigin + performance.now()) + 1000)
    const hover = 161 // Just past FLOAT_OPEN_MS, inside the chip press window.
    const [x, y] = await chipCentre(page)
    await page.mouse.move(x, y)
    await page.clock.runFor(hover)
    await expect(list(page)).toHaveAttribute('data-mode', 'floating')
    const hits = (el: Locator, x: number, y: number) => el.evaluate((node, point) =>
      node.contains(document.elementFromPoint(point.x, point.y)), { x, y })
    // CSS can still be moving while the press clock is paused.
    await expect.poll(() => hits(list(page), x, y)).toBe(true)
    await page.mouse.click(x, y)
    await expect(list(page)).toHaveAttribute('data-mode', 'pinned')
    const b = await box(page.getByTestId('member-roster-hide'))
    const restX = b.x + b.width / 2, restY = b.y + b.height / 2
    await page.mouse.click(restX, restY)
    await expect(list(page)).toHaveAttribute('data-mode', 'hidden')
    await expect.poll(() => hits(page.getByTestId('crewmate-switcher'), restX, restY)).toBe(true)
    await page.mouse.move(restX, restY)
    await page.clock.runFor(hover)
    await expect(list(page)).toHaveAttribute('data-mode', 'hidden')
    await page.mouse.move(800, 600)
    await page.mouse.move(x, y)
    await page.clock.runFor(hover)
    await expect(list(page)).toHaveAttribute('data-mode', 'floating')
  })

  test('with many Bots the rows scroll and New bot and Import stay in view', async ({ page }) => {
    await openBots(page, 50)
    const [x, y] = await chipCentre(page)
    await page.mouse.move(x, y, { steps: 4 })
    await expect(list(page)).toHaveAttribute('data-mode', 'floating')
    for (const id of ['member-compact-new', 'member-compact-import']) await expect(page.getByTestId(id)).toBeInViewport({ ratio: 1 })
    const rows = list(page).locator('ul')
    expect(await rows.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true)
    await rows.evaluate(el => { el.scrollTop = el.scrollHeight })
    await expect(list(page).locator('[data-member-row="list-bot-49"]')).toBeInViewport()
    for (const id of ['member-compact-new', 'member-compact-import']) {
      const hit = await page.getByTestId(id).evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)) })
      expect(hit, `${id} takes its own click`).toBe(true)
    }
  })
})

test('on a phone the drawer holds the full list, with no sidebar button', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 })
  await page.addInitScript(() => localStorage.setItem('mc-onboarded', '1'))
  await page.goto('/members')
  await page.getByTestId('member-back').click({ timeout: 15000 })
  const drawer = page.getByTestId('roster-drawer')
  await expect(drawer.getByTestId('member-add')).toBeInViewport()
  await expect(drawer.getByTestId('member-filter-menu')).toBeVisible()
  await expect(drawer.getByTestId('member-compact-new')).not.toBeInViewport()
  await expect(page.getByTestId('member-roster-hide')).toBeHidden()
})

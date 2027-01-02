import { randomUUID } from 'node:crypto'
import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { turnOnDecisionCards } from './helpers/decisionCards'

/**
 * The Bots page's phone bar: the Bot's identity stack (face and name chip,
 * centred on the viewport) must stay clear of the controls either side of it,
 * touch targets included. B035: with a remote crew, the crew switcher's chip
 * pushed the drawer toggle under the name chip, and a long name reached the
 * trail's search opener even without one. jsdom lays nothing out, so only a
 * real browser can check the boxes; `MembersPage.narrow.test.tsx` pins the
 * measured cap with Chromium's numbers and `InstanceTabBar.phone.test.tsx`
 * the icon-only crew chip.
 */

const TOUCH_TARGET_PX = 44
const CREW = {
  id: 'phone-bar-crew',
  name: 'devdesk',
  ssh_host: 'phone-bar-crew-alias',
  remote_port: 7777,
  local_port: 7801,
  ttl: '20h',
  remote_bin: '',
  connection_method: 'ssh',
  ssm_target: '',
  ssm_run_as: '',
  aws_profile: '',
  aws_region: '',
  // Not sticky: a live `status` alone lists the crew, and a sticky intent would
  // make the dashboard auto-connect a tunnel nothing here serves.
  was_connected: false,
  status: { instance_id: 'phone-bar-crew', state: 'connected', local_port: 7801, remote_port: 7777 },
}

// These writes must never target an operator gateway.
test.beforeEach(() => {
  expect(process.env.KIROCREW_E2E_EPHEMERAL, 'Use the isolated gateway E2E harness').toBe('1')
})

test.afterEach(async ({ page }) => {
  // A config read still inside turnOnDecisionCards' route.fetch when the test ends
  // throws once the page closes; drop the handlers so it cannot fail the test.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function bot(request: APIRequestContext, name: string) {
  const response = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
  expect(response.ok(), await response.text()).toBeTruthy()
  return name
}

/** Remote crew `n` of a pinned set, on its own forwarded port. */
function pinnedCrew(n: number) {
  const id = `phone-bar-pin-${n}`
  const port = 7802 + n
  return {
    ...CREW,
    id,
    name: ['staging', 'sandbox', 'gpu-rig'][n] ?? `crew-${n}`,
    ssh_host: `${id}-alias`,
    local_port: port,
    status: { instance_id: id, state: 'connected', local_port: port, remote_port: 7777 },
  }
}

/** The remote crews the real gateway has no tunnel to report, stubbed. */
async function stubInstances(page: Page, crews: (typeof CREW)[]) {
  // The switcher's pins and its order are durable prefs the dashboard backs up to
  // the gateway every test here shares, so each test keeps its own.
  await page.route(url => url.pathname === '/api/ui-prefs', route =>
    route.fulfill({ json: route.request().method() === 'GET' ? { prefs: {} } : { ok: true } }))
  await page.route(/127\.0\.0\.1:78\d\d/, route => route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>pane</title>' }))
  await page.route(url => url.pathname.startsWith('/api/instances'), async route => {
    const path = new URL(route.request().url()).pathname
    const connect = /^\/api\/instances\/([^/]+)\/(connect|refresh-token)$/.exec(path)
    if (path === '/api/instances') {
      const sso = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }
      await route.fulfill({ json: { active: true, instances: crews, warm_set_cap: 5, sso } })
    } else if (connect) {
      const crew = crews.find(c => c.id === connect[1]) ?? CREW
      await route.fulfill({ json: { ...crew.status, token: 'stub' } })
    } else {
      await route.fulfill({ json: { ok: true } })
    }
  })
}

/** The gateway's status, saying a newer release is on offer: the shell shows the
 *  update pill. Both carriers: the `/api/status` read and the socket's
 *  `dashboard` frames, which replace the status every few seconds. `extra`
 *  adds a later step of the update (installing, ready). */
async function offerUpdate(page: Page, extra: Record<string, unknown> = {}) {
  await patchStatus(page, { update_available: true, update_latest_version: '999.0.0', ...extra })
}

/** The gateway's status with no update of any kind, whatever release the test gateway itself sees. */
async function withholdUpdate(page: Page) {
  await patchStatus(page, { update_available: false, update_restart_ready: false, update_armed_version: null, update_required: false, update_progress: null })
}

/** `patch` laid over both status carriers: the `/api/status` read and the socket's `dashboard` frames. */
async function patchStatus(page: Page, patch: Record<string, unknown>) {
  const offer = (status: Record<string, unknown>) => ({ ...status, ...patch })
  await page.route(url => url.pathname === '/api/status', async route => {
    const response = await route.fetch()
    await route.fulfill({ response, json: offer(await response.json()) })
  })
  await page.routeWebSocket(/\/api\/ws(?:\?|$)/, socket => {
    const server = socket.connectToServer()
    server.onMessage(message => {
      if (typeof message !== 'string') { socket.send(message); return }
      let frame: { type?: string; data?: Record<string, unknown> }
      try { frame = JSON.parse(message) } catch { socket.send(message); return }
      socket.send(frame.type === 'dashboard' && frame.data ? JSON.stringify({ ...frame, data: offer(frame.data) }) : message)
    })
  })
}

interface Box { left: number; right: number; top: number; bottom: number }

/** The bar's boxes: the name chip, and each visible control's touch target and drawn box. */
async function barBoxes(page: Page) {
  return page.evaluate((hit) => {
    const box = (el: Element) => {
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }
    }
    const target = (el: Element) => {
      const r = el.getBoundingClientRect()
      const w = Math.max(r.width, hit) / 2
      const h = Math.max(r.height, hit) / 2
      const x = r.left + r.width / 2
      const y = r.top + r.height / 2
      return { left: x - w, right: x + w, top: y - h, bottom: y + h }
    }
    const chip = document.querySelector('[data-testid="member-pill-name"]')!.closest('.glass-shadow')!
    // `topbar-lead` is the shell's cell before the page's own: the crew switcher.
    // `.tb-trail` is the shell's cell after the page's own: the bell. The update
    // line hangs under the stack while it is in the bar.
    const cells = ['[data-testid="topbar-lead"]', '[data-testid="member-thread-header-lead"]', '[data-testid="member-thread-header-trail"]', '.topbar-single .tb-trail', '[data-testid="member-update-line"]']
    const controls = cells.flatMap(cell => [...document.querySelectorAll(`${cell} button`)])
      // A pinned chip the row had no room for is clipped out of sight, not removed.
      .filter(el => {
        const row = el.closest('[data-testid="crew-chip-row"]')
        return !row || el.getBoundingClientRect().left < row.getBoundingClientRect().right
      })
      .filter(el => el.getBoundingClientRect().width > 0)
      .map(el => {
        const drawn = box(el)
        // Its own tap: the middle of what it draws reaches it, not a neighbour.
        const hitAt = document.elementFromPoint((drawn.left + drawn.right) / 2, (drawn.top + drawn.bottom) / 2)
        const own = !!hitAt && (hitAt === el || el.contains(hitAt))
        const onScreen = drawn.left >= 0 && drawn.right <= innerWidth && drawn.top >= 0
        return { id: el.getAttribute('data-testid') || el.getAttribute('aria-label') || el.tagName, box: target(el), drawn, own, onScreen }
      })
    return { chip: box(chip), controls }
  }, TOUCH_TARGET_PX)
}

const overlap = (a: Box, b: Box) =>
  Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top))

for (const viewport of [{ width: 390, height: 844 }, { width: 360, height: 740 }]) {
  test.describe(`phone bar at ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, isMobile: true, hasTouch: true })

    // `pinned`: the crew is a pinned chip beside Local, so the switcher shows two chips.
    // `update`: the gateway offers a newer release, so the bar shows the update
    // pill too (#63366). The test gateway sees no update of its own, so the
    // status is stubbed; a build whose gateway does see one runs the same bar.
    for (const update of [false, true]) for (const crews of ['none', 'one', 'pinned'] as const) {
      const remote = crews !== 'none'
      const label = { none: 'no remote crew', one: 'one remote crew', pinned: 'two crew chips' }[crews] + (update ? ', update offered' : '')
      for (const length of ['short', 'long'] as const) {
        test(`the identity stack clears the side controls, ${length} Bot name, ${label}`, async ({ page, request }) => {
          const suffix = randomUUID().slice(0, 6)
          const name = await bot(request, length === 'short' ? `Ivy${suffix}` : `phone-bar-long-bot-name-${suffix}`)
          await stubInstances(page, remote ? [CREW] : [])
          if (update) await offerUpdate(page)
          if (crews === 'pinned') {
            await page.addInitScript(id => localStorage.setItem('mc-crew-switcher-pinned', JSON.stringify([id])), CREW.id)
          }
          await page.goto(`/members?member=${encodeURIComponent(name)}`)
          const pill = page.getByTestId('member-identity-pill')
          // The roster read and the page's lazy chunk come first.
          await expect(pill).toBeVisible({ timeout: 20_000 })
          await expect(page.getByTestId('member-pill-name')).toHaveText(name)
          // Every control either side must be on screen before the boxes mean
          // anything: the search opener mounts with the Bot's chat, after the bar.
          await expect(page.getByTestId('member-back')).toBeVisible()
          await expect(page.getByTestId('member-header-search')).toBeVisible()
          await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
          if (remote) await expect(page.locator('.tb-crew-active-chip')).toBeVisible()
          if (update) {
            // A line of its own under the stack, with its whole label; the bar row keeps only the bell.
            await expect(page.getByTestId('member-update-line').getByTestId('update-pill')).toContainText('Update available')
            await expect(page.locator('.tb-trail').getByTestId('update-pill')).toHaveCount(0)
          }
          // The pinned chip is in the row even when it has no room on screen.
          if (crews === 'pinned') await expect(page.getByTestId('crew-chip-row').locator('button')).toHaveCount(1)
          // Polled: the cap is measured once the bar has laid out. With the pinned
          // chip, the row stops short of the floor, so the drawer toggle clears it too.
          await expect.poll(async () => {
            const { chip, controls } = await barBoxes(page)
            expect(controls.map(c => c.id)).toContain('member-back')
            if (update) expect(controls.map(c => c.id)).toContain('update-pill')
            return [
              ...controls.filter(c => overlap(chip, c.box) > 0).map(c => `${c.id} overlaps the name chip by ${overlap(chip, c.box).toFixed(0)}px²`),
              ...controls.filter(c => !c.onScreen).map(c => `${c.id} is off screen`),
              ...controls.filter(c => !c.own).map(c => `${c.id} does not take its own tap`),
              // The update line draws over no other control in the bar.
              ...controls.filter(c => c.id === 'update-pill').flatMap(p => controls
                .filter(c => c !== p && overlap(p.drawn, c.drawn) > 0)
                .map(c => `update-pill overlaps ${c.id}`)),
            ]
          }).toEqual([])
          if (remote) {
            // Icon-only on the Bots page bar: the crew's name is in its accessible name.
            const crewChip = page.locator('.tb-crew-active-chip')
            await expect(crewChip).toHaveText('')
            await expect(crewChip).toHaveAttribute('aria-label', /Local/)
          }
          if (crews === 'pinned') await expect(page.getByTestId('crew-chip-row')).not.toContainText(CREW.name)
        })
      }
    }

    // B039: pinned crews widen the switcher, which pushed the drawer toggle into
    // the name chip. The chip row now stops short of it, and on a phone it holds
    // whole chips only: a chip with no room is dropped from sight and its menu
    // row says so.
    for (const count of [2, 3]) {
      test(`the identity stack clears the side controls with ${count} pinned crews`, async ({ page, request }) => {
        await pinnedCrewsClearTheStack(page, request, count, 0)
      })
    }
  })
}

// #63366: while the Bot's identity stack is in the phone bar, the update status
// is a line of its own under it, with its whole label in every step of the
// update. The transcript's inset grows by the line, so it covers no message,
// and it steps out with the stack while a sheet is open under the bar.
const UPDATE_STEPS = [
  { step: 'available', label: 'Update available', status: {} },
  // The desktop app's updater reports the download; a browser has no
  // `window.updateAPI`, so the test gives it one that reports 42%.
  { step: 'downloading', label: 'Downloading 42%', status: {}, desktop: { state: 'downloading', percent: 42 } },
  { step: 'installing', label: 'Installing update…', status: { update_progress: { step: 'install', detail: '' } } },
  { step: 'ready', label: 'Update ready', status: { update_restart_ready: true } },
] as const

for (const width of [320, 390]) {
  test.describe(`update line in the phone bar at ${width}px`, () => {
    test.use({ viewport: { width, height: 740 }, isMobile: true, hasTouch: true })
    for (const s of UPDATE_STEPS) {
      test(`shows "${s.label}" whole under the stack and clears every control`, async ({ page, request }) => {
        const name = await bot(request, `phone-bar-long-bot-name-${randomUUID().slice(0, 6)}`)
        await stubInstances(page, [])
        await offerUpdate(page, s.status)
        if ('desktop' in s) {
          await page.addInitScript(state => {
            (window as unknown as { updateAPI: unknown }).updateAPI = {
              onState: (cb: (x: unknown) => void) => { setTimeout(() => cb(state), 0); return () => {} },
              getInfo: async () => null,
            }
          }, s.desktop)
        }
        await page.goto(`/members?member=${encodeURIComponent(name)}`)
        await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
        await expect(page.getByTestId('member-header-search')).toBeVisible()
        await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
        const line = page.getByTestId('member-update-line')
        const pill = line.getByTestId('update-pill')
        await expect(pill).toContainText(s.label)
        // The line says where the tap goes, so a ready or installing step does not read as a restart.
        await expect(pill.getByTestId('update-line-destination')).toHaveText('Open update settings')
        await expect(page.getByTestId('update-pill')).toHaveCount(1)
        // A tap opens a page: the trailing chevron says so, the name says where,
        // and the description says which step the update is at.
        await expect(pill.getByTestId('update-line-chevron')).toBeVisible()
        await expect(pill).toHaveAccessibleName('Open update settings')
        await expect(pill).toHaveAccessibleDescription(s.label)
        // Whole: no text inside the line is cut.
        expect(await pill.evaluate(el => [el, ...el.querySelectorAll('*')].filter(n => n.scrollWidth > n.clientWidth + 1).length)).toBe(0)
        await expect.poll(async () => {
          const { chip, controls } = await barBoxes(page)
          const own = controls.find(c => c.id === 'update-pill')
          if (!own) return ['update-pill not measured']
          // Below 330px the chip's 7rem floor already reaches the search opener's
          // touch target with no update (see the 320px case above), so the chip
          // is checked against the bar's own controls only where it clears them.
          const sides = width < 330 ? [own] : controls
          return [
            ...sides.filter(c => overlap(chip, c.box) > 0).map(c => `${c.id} overlaps the name chip`),
            ...controls.filter(c => !c.onScreen).map(c => `${c.id} is off screen`),
            ...controls.filter(c => !c.own).map(c => `${c.id} does not take its own tap`),
            ...controls.filter(c => c !== own && overlap(own.drawn, c.drawn) > 0).map(c => `update-pill overlaps ${c.id}`),
          ]
        }).toEqual([])
        // The transcript starts below the line: the inset the page publishes
        // (`--bar-hang`, below the bar) reaches its bottom edge.
        await expect.poll(() => page.evaluate(() => {
          const bar = document.querySelector('header.topbar')!.getBoundingClientRect().bottom
          const hang = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--bar-hang')) || 0
          const lineBottom = document.querySelector('[data-testid="member-update-line"]')!.getBoundingClientRect().bottom
          return bar + hang >= lineBottom
        })).toBe(true)
        // A sheet opens under the bar: the line steps out with the stack, then comes back.
        await page.getByTestId('member-panel-toggle').click()
        await expect(line).toHaveCSS('visibility', 'hidden')
        await page.getByTestId('member-panel-toggle').click()
        await expect(line).toHaveCSS('visibility', 'visible')
        // The same destination as the pill: Settings › About.
        await pill.click()
        await expect(page).toHaveURL(/\/settings\/about/)
      })
    }
  })
}

// With no update on offer, the bar has no update line and the transcript no extra inset.
test.describe('no update in the phone bar', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })
  test('shows no update line', async ({ page, request }) => {
    const name = await bot(request, `Ivy${randomUUID().slice(0, 6)}`)
    await stubInstances(page, [])
    await withholdUpdate(page)
    await page.goto(`/members?member=${encodeURIComponent(name)}`)
    await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('member-header-search')).toBeVisible()
    await expect(page.getByTestId('update-pill')).toHaveCount(0)
    await expect(page.getByTestId('member-update-line')).toBeHidden()
  })
})

// "Keep tab order fixed" puts the crew on screen (Local, the crew the local Bots
// page runs under) first in the row. Below 330px the row has no room even for its
// 30px chip, so the crew on screen leads instead and the bar still names it. The
// row is empty there, and the name chip's 7rem floor reaches the drawer toggle's
// touch target in either order, so this case checks what the bar names, not the gap.
test.describe('phone bar at 320x740, stable order', () => {
  test.use({ viewport: { width: 320, height: 740 }, isMobile: true, hasTouch: true })
  test('keeps the crew on screen in the bar when the row has no room for it', async ({ page, request }) => {
    const name = await bot(request, `Ivy${randomUUID().slice(0, 6)}`)
    const crews = [pinnedCrew(0), pinnedCrew(1)]
    await stubInstances(page, crews)
    await page.addInitScript(ids => {
      localStorage.setItem('mc-crew-switcher-pinned', JSON.stringify(ids))
      localStorage.setItem('mc-crew-switcher-stable-order', '1')
    }, crews.map(c => c.id))
    await page.goto(`/members?member=${encodeURIComponent(name)}`)
    await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('member-back')).toBeVisible()
    await expect(page.getByTestId('member-header-search')).toBeVisible()
    await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
    // Local, then the pins, all in the row and all past its edge.
    await expect(page.locator('[data-testid="topbar-lead"] [data-testid="crew-chip-row"] button')).toHaveCount(3)
    const lead = page.locator('[data-testid="topbar-lead"] .tb-crew-active-chip')
    await expect(lead).toBeVisible()
    await expect(lead).toHaveAttribute('aria-label', /Local/)
    // On screen, so its menu row is not marked as cut; a cut pin still is.
    await page.getByRole('button', { name: /^Switch crew/ }).click()
    await expect(page.getByRole('menuitemradio', { name: /^Local\b/ }).getByTestId('crew-row-no-room')).toHaveCount(0)
    await expect(page.getByRole('menuitemradio', { name: /^staging\b/ }).getByTestId('crew-row-no-room')).toBeVisible()
  })
})

// The minimized decision tray's pill hangs under the Bot's name at every width, over the page.
for (const width of [320, 390, 430, 668]) {
  test.describe(`decision icon in the phone bar at ${width}px`, () => {
    test.use({ viewport: { width, height: 740 }, isMobile: true, hasTouch: true })
    for (const length of ['short', 'long'] as const) {
      test(`a tap on the Bot, ${length} name, never reaches the decision icon`, async ({ page, request }) => {
        // The same name on every run, so every run measures the same bar; a second run finds the Bot there.
        const name = length === 'short' ? `Ivy-at-${width}` : `phone-bar-long-bot-name-${width}`
        const made = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
        expect([200, 201, 409], await made.text()).toContain(made.status())
        await stubInstances(page, [])
        await page.route(url => url.pathname === '/api/decision-cards', route => route.fulfill({ json: { epoch: 1, seq: 1, cards: [{
          card_id: 'a'.repeat(32), open_id: 'open-1', slot: `member-${name}`, owner_kind: 'bot', owner_name: name, kind: 'choose', title: 'Merge now?', subtitle: 'All checks pass.',
          answers: [{ id: 'a', label: 'Merge', send: 'yes' }, { id: 'b', label: 'Wait', send: 'no' }],
        }] } }))
        await turnOnDecisionCards(page)
        await page.goto(`/members?member=${encodeURIComponent(name)}`)
        await expect(page.getByTestId('member-pill-name')).toHaveText(name, { timeout: 20_000 })
        await expect(page.getByTestId('member-header-search')).toBeVisible()
        await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
        const icon = page.getByTestId('decision-bar-icon')
        await expect(icon).toBeVisible()
        // Every pixel of the bar: whose tap it is, and the face and the chip keep all of theirs.
        await expect.poll(() => page.evaluate(() => {
          const box = (el: Element) => el.getBoundingClientRect()
          const face = box(document.querySelector('[data-testid="member-pill-face"]')!)
          const chip = box(document.querySelector('[data-testid="member-pill-name"]')!.closest('.glass-shadow')!)
          const pill = box(document.querySelector('[data-testid="decision-bar-icon"]')!)
          const opener = box(document.querySelector('[data-testid="member-header-search"]')!)
          let taps = 0, stolen = 0, intoOpener = 0
          // Down to the pill's foot: a notice at the top of the page puts it lower.
          for (let y = 0.5; y < Math.max(80, pill.bottom + 10); y++) for (let x = 0.5; x < innerWidth; x++) {
            if (!document.elementFromPoint(x, y)?.closest('[data-testid="decision-bar-icon"]')) continue
            taps++
            const inside = (b: DOMRect) => x > b.left && x < b.right && y > b.top && y < b.bottom
            if (inside(face) || inside(chip)) stolen++
            if (y < opener.bottom && x > opener.left + opener.width / 2 - 22) intoOpener++
          }
          const over = (b: DOMRect) => pill.left < b.right && pill.right > b.left && pill.top < b.bottom && pill.bottom > b.top
          const middle = (b: DOMRect) => b.left + b.width / 2
          return { stolen, intoOpener, drawnOver: over(face) || over(chip), big: taps >= 36 * 36, under: pill.top >= chip.bottom && Math.abs(middle(pill) - middle(chip)) < 1 }
        })).toEqual({ stolen: 0, intoOpener: 0, drawnOver: false, big: true, under: true })
      })
    }
  })
}

// Wider phones, where whole pinned chips fit beside the caret and the toggle.
for (const [width, shown] of [[414, 1], [500, 2]] as const) {
  test.describe(`phone bar at ${width}x896`, () => {
    test.use({ viewport: { width, height: 896 }, isMobile: true, hasTouch: true })
    test(`keeps ${shown} whole pinned chip(s) of 3 and lists the rest as no room`, async ({ page, request }) => {
      await pinnedCrewsClearTheStack(page, request, 3, shown)
    })
  })
}

/** `count` pinned crews on the Bots page: the stack clears every control, the
 *  row keeps `expectShown` whole chips, and each crew's menu row says whether it
 *  has room. */
async function pinnedCrewsClearTheStack(page: Page, request: APIRequestContext, count: number, expectShown: number) {
  const name = await bot(request, `Ivy${randomUUID().slice(0, 6)}`)
  const crews = Array.from({ length: count }, (_, n) => pinnedCrew(n))
  await stubInstances(page, crews)
  await page.addInitScript(ids => localStorage.setItem('mc-crew-switcher-pinned', JSON.stringify(ids)), crews.map(c => c.id))
  await page.goto(`/members?member=${encodeURIComponent(name)}`)
  await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('member-back')).toBeVisible()
  await expect(page.getByTestId('member-header-search')).toBeVisible()
  await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
  const row = page.locator('[data-testid="topbar-lead"] [data-testid="crew-chip-row"]')
  await expect(row.locator('button')).toHaveCount(count)
  await expect.poll(async () => {
    const { chip, controls } = await barBoxes(page)
    return controls.filter(c => overlap(chip, c.box) > 0).map(c => `${c.id} overlaps the name chip by ${overlap(chip, c.box).toFixed(0)}px²`)
  }).toEqual([])
  // Whole chips only: each one is inside the row or entirely past its edge.
  const readFit = () => row.evaluate(el => {
    const edge = el.getBoundingClientRect().right
    return [...el.querySelectorAll('button')].map(b => {
      const r = b.getBoundingClientRect()
      return { label: b.getAttribute('aria-label') ?? '', shown: r.right <= edge + 1, cut: r.left < edge - 1 && r.right > edge + 1 }
    })
  })
  await expect.poll(async () => (await readFit()).filter(c => c.shown).length).toBe(expectShown)
  const fit = await readFit()
  expect(fit.filter(c => c.cut).map(c => c.label)).toEqual([])
  // A pinned crew with no chip on screen reads "no room" in the menu.
  await page.getByRole('button', { name: /^Switch crew/ }).click()
  for (const crew of crews) {
    const pin = page.getByTestId(`crew-pin-${crew.id}`)
    const shown = fit.find(c => c.label.startsWith(crew.name))?.shown
    // A phone has no hover, so the row shows it too.
    const line = page.getByRole('menuitemradio', { name: new RegExp(`^${crew.name}\\b`) }).getByTestId('crew-row-no-room')
    if (shown) {
      await expect(pin).not.toHaveAttribute('aria-label', /no room/)
      await expect(line).toHaveCount(0)
    } else {
      await expect(pin).toHaveAttribute('aria-label', /no room/)
      await expect(line).toBeVisible()
    }
  }
}

// A waiting decision's pill hangs under the stack too: it stands below the update line, never over it.
test.describe('update line and decision pill in the phone bar', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })
  test('the decision pill hangs below the update line', async ({ page, request }) => {
    const name = await bot(request, `Ivy${randomUUID().slice(0, 6)}`)
    await stubInstances(page, [])
    await offerUpdate(page)
    await page.route(url => url.pathname === '/api/decision-cards', route => route.fulfill({ json: { epoch: 1, seq: 1, cards: [{
      card_id: 'b'.repeat(32), open_id: 'open-1', slot: `member-${name}`, owner_kind: 'bot', owner_name: name, kind: 'choose', title: 'Merge now?', subtitle: 'All checks pass.',
      answers: [{ id: 'a', label: 'Merge', send: 'yes' }, { id: 'b', label: 'Wait', send: 'no' }],
    }] } }))
    await turnOnDecisionCards(page)
    await page.goto(`/members?member=${encodeURIComponent(name)}`)
    await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('member-update-line').getByTestId('update-pill')).toContainText('Update available')
    await expect(page.getByTestId('decision-bar-icon')).toBeVisible()
    await expect.poll(() => page.evaluate(() => {
      const line = document.querySelector('[data-testid="member-update-line"]')!.getBoundingClientRect()
      const pill = document.querySelector('[data-testid="decision-bar-icon"]')!.getBoundingClientRect()
      const over = pill.left < line.right && pill.right > line.left && pill.top < line.bottom && pill.bottom > line.top
      // A tap on the line's middle reaches the line, not the decision pill.
      const at = document.elementFromPoint((line.left + line.right) / 2, (line.top + line.bottom) / 2)
      const hit = at?.closest('[data-testid="update-pill"], [data-testid="decision-bar-icon"]')?.getAttribute('data-testid')
      return { over, below: pill.top >= line.bottom, hit }
    })).toEqual({ over: false, below: true, hit: 'update-pill' })
  })
})

import { randomUUID } from 'node:crypto'
import { test, expect, type APIRequestContext, type Page } from '@playwright/test'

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

interface Box { left: number; right: number; top: number; bottom: number }

/** The bar's boxes: the name chip, and each visible control's touch target and drawn box. */
/** The trail's opener that mounts with the Bot's chat: the search opener, or,
 *  while bot messaging (on by default) shows the Bot's home channel, the switch to
 *  its working transcript. */
const trailOpener = (page: Page) =>
  page.getByTestId('member-header-search').or(page.getByTestId('bot-home-transcript-toggle'))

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
    const cells = ['topbar-lead', 'member-thread-header-lead', 'member-thread-header-trail']
    const controls = cells.flatMap(id => [...document.querySelectorAll(`[data-testid="${id}"] button`)])
      // A pinned chip the row had no room for is clipped out of sight, not removed.
      .filter(el => {
        const row = el.closest('[data-testid="crew-chip-row"]')
        return !row || el.getBoundingClientRect().left < row.getBoundingClientRect().right
      })
      .filter(el => el.getBoundingClientRect().width > 0)
      .map(el => ({ id: el.getAttribute('data-testid') || el.getAttribute('aria-label') || el.tagName, box: target(el), drawn: box(el) }))
    return { chip: box(chip), controls }
  }, TOUCH_TARGET_PX)
}

const overlap = (a: Box, b: Box) =>
  Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top))

for (const viewport of [{ width: 390, height: 844 }, { width: 360, height: 740 }]) {
  test.describe(`phone bar at ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, isMobile: true, hasTouch: true })

    // `pinned`: the crew is a pinned chip beside Local, so the switcher shows two chips.
    for (const crews of ['none', 'one', 'pinned'] as const) {
      const remote = crews !== 'none'
      const label = { none: 'no remote crew', one: 'one remote crew', pinned: 'two crew chips' }[crews]
      for (const length of ['short', 'long'] as const) {
        test(`the identity stack clears the side controls, ${length} Bot name, ${label}`, async ({ page, request }) => {
          const suffix = randomUUID().slice(0, 6)
          const name = await bot(request, length === 'short' ? `Ivy${suffix}` : `phone-bar-long-bot-name-${suffix}`)
          await stubInstances(page, remote ? [CREW] : [])
          if (crews === 'pinned') {
            await page.addInitScript(id => localStorage.setItem('mc-crew-switcher-pinned', JSON.stringify([id])), CREW.id)
          }
          await page.goto(`/members?member=${encodeURIComponent(name)}`)
          const pill = page.getByTestId('member-identity-pill')
          // The roster read and the page's lazy chunk come first.
          await expect(pill).toBeVisible({ timeout: 20_000 })
          await expect(page.getByTestId('member-pill-name')).toHaveText(name)
          // Every control either side must be on screen before the boxes mean
          // anything: the trail's opener mounts with the Bot's chat, after the bar.
          await expect(page.getByTestId('member-back')).toBeVisible()
          await expect(trailOpener(page)).toBeVisible()
          await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
          if (remote) await expect(page.locator('.tb-crew-active-chip')).toBeVisible()
          // The pinned chip is in the row even when it has no room on screen.
          if (crews === 'pinned') await expect(page.getByTestId('crew-chip-row').locator('button')).toHaveCount(1)
          // Polled: the cap is measured once the bar has laid out. With the pinned
          // chip, the row stops short of the floor, so the drawer toggle clears it too.
          await expect.poll(async () => {
            const { chip, controls } = await barBoxes(page)
            expect(controls.map(c => c.id)).toContain('member-back')
            return controls.filter(c => overlap(chip, c.box) > 0).map(c => `${c.id} overlaps the name chip by ${overlap(chip, c.box).toFixed(0)}px²`)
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
    await expect(trailOpener(page)).toBeVisible()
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

// The minimized decision tray's icon stands between the Bot's face and Search. Below
// about 340px there is no room for it there, and the tray stays where it is instead.
for (const [width, fits] of [[320, false], [360, true], [390, true], [430, true]] as const) {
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
          answers: [{ id: 'a', label: 'Merge', send: 'yes' }, { id: 'b', label: 'Wait', send: 'no' }], has_later: false,
        }] } }))
        await page.addInitScript(() => {
          localStorage.setItem('mc-preview-decision-cards', '1')
          localStorage.setItem('kirocrew.decisionTray.minimized', '1')
        })
        await page.goto(`/members?member=${encodeURIComponent(name)}`)
        await expect(page.getByTestId('member-pill-name')).toHaveText(name, { timeout: 20_000 })
        await expect(trailOpener(page)).toBeVisible()
        await expect(page.getByTestId('member-panel-toggle')).toBeVisible()
        const icon = page.getByTestId('decision-bar-icon')
        await expect(fits ? icon : page.getByTestId('decision-tray-pill')).toBeVisible()
        await expect(icon).toHaveCount(fits ? 1 : 0)
        // Every pixel of the bar: whose tap it is, and the face and the chip keep all of theirs.
        await expect.poll(() => page.evaluate(() => {
          const box = (el: Element) => el.getBoundingClientRect()
          const face = box(document.querySelector('[data-testid="member-pill-face"]')!)
          const chip = box(document.querySelector('[data-testid="member-pill-name"]')!.closest('.glass-shadow')!)
          const drawn = document.querySelector('[data-testid="decision-bar-icon"]')
          let taps = 0, stolen = 0, right = 0
          for (let y = 0.5; y < 80; y++) for (let x = 0.5; x < innerWidth; x++) {
            if (!document.elementFromPoint(x, y)?.closest('[data-testid="decision-bar-icon"]')) continue
            taps++
            right = Math.max(right, x)
            const inside = (b: DOMRect) => x > b.left && x < b.right && y > b.top && y < b.bottom
            if (inside(face) || inside(chip)) stolen++
          }
          const opener = box(document.querySelector('[data-testid="member-header-search"], [data-testid="bot-home-transcript-toggle"]')!)
          const openerTap = opener.left + opener.width / 2 - 22
          return { stolen, intoOpener: right > openerTap, drawnOverFace: !!drawn && box(drawn).left < face.right, big: taps >= 36 * 36 }
        })).toEqual({ stolen: 0, intoOpener: false, drawnOverFace: false, big: fits })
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
  await expect(trailOpener(page)).toBeVisible()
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

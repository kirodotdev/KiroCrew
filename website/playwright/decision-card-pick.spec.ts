import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { turnOnDecisionCards } from './helpers/decisionCards'

/**
 * Picking an answer on an open decision card moves nothing of the card: its frame, its
 * title and its row of buttons stay on the same pixel on every frame. A card with two
 * answers sends at one press, and only once it stands. No button cuts its words. jsdom
 * lays nothing out, so only a real browser can check the boxes.
 */

// These writes must never target an operator gateway.
test.beforeEach(() => {
  expect(process.env.KIROCREW_E2E_EPHEMERAL, 'Use the isolated gateway E2E harness').toBe('1')
})

test.afterEach(async ({ page }) => {
  // A config read still inside turnOnDecisionCards' route.fetch when the test ends
  // throws once the page closes; drop the handlers so it cannot fail the test.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

/** Frames read after each pick: well past any motion a pick could start (about half a second). */
const FRAMES = 30

/** Picks every answer in turn, twice, and gives how far each part of the card strayed, in px, on any frame. */
const strayed = (page: Page) => page.evaluate(async frames => {
  const frame = () => new Promise(requestAnimationFrame)
  const card = document.querySelector('article[data-stage="open"]')!
  const parts = { card, title: card.querySelector('[data-title-slot]')!, buttons: card.querySelector('[data-decision-actions]')!, send: card.querySelector('[data-decision-send]')! }
  const read = () => Object.entries(parts).map(([name, el]) => {
    const r = el.getBoundingClientRect()
    return [name, [r.left, r.top, r.right, r.bottom]] as const
  })
  // It stands still before the first pick.
  for (let still = 0, was = ''; still < 20;) {
    await frame()
    const now = JSON.stringify(read())
    still = now === was ? still + 1 : 0
    was = now
  }
  const from = Object.fromEntries(read()), most: Record<string, number> = { card: 0, title: 0, buttons: 0, send: 0 }
  const answers = [...card.querySelectorAll<HTMLElement>('[data-card-answers] [role="radio"]')]
  let picks = 0
  for (const answer of [...answers, ...answers]) {
    answer.click()
    for (let i = 0; i < frames; i++) {
      await frame()
      for (const [name, box] of read()) most[name] = Math.max(most[name], ...box.map((v, k) => Math.abs(v - from[name][k])))
    }
    if (answer.getAttribute('aria-checked') === 'true') picks++
  }
  return { picks, most }
}, FRAMES)

// The words `send` holds differ from the button's on some answers and not on others: a card once
// drew a line for those that did, and grew and shrank by it at every pick. One name takes two
// lines on Send, which keeps that room whichever is picked.
const ANSWERS = [
  { id: 'a', label: 'A few people first', send: 'Show it to a few people first', recommended: true },
  { id: 'b', label: 'Everyone today, with a note on the front page that says what is new and whom to ask about it', send: 'Everyone today' },
  { id: 'c', label: 'Wait', send: 'Wait until next week, then ask me again' },
]

type Answer = (typeof ANSWERS)[number] & { effect?: string }

/** Opens the one card there is, from the pill, with *answers*. */
async function openCard(page: Page, request: APIRequestContext, name: string, answers: Answer[]) {
  const made = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
  expect([200, 201, 409], await made.text()).toContain(made.status())
  await page.route(url => url.pathname === '/api/decision-cards', route => route.fulfill({ json: { epoch: 1, seq: 1, cards: [{
    card_id: 'a'.repeat(32), open_id: 'open-1', slot: `member-${name}`, owner_kind: 'bot', owner_name: name, kind: 'choose', title: 'Who sees the new home page first?', subtitle: 'All its checks pass.',
    answers,
  }] } }))
  await turnOnDecisionCards(page)
  await page.goto(`/members?member=${encodeURIComponent(name)}`)
  await page.getByTestId('decision-bar-icon').click({ timeout: 20_000 })
}

/** The words of each button that sends which it does not show whole: none may be cut. */
const cut = (page: Page) => page.locator('article[data-stage="open"] [data-decision-answers] button').evaluateAll(all => all.filter(b => {
  const card = b.closest('article')!.getBoundingClientRect(), r = b.getBoundingClientRect()
  return b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1 || r.left < card.left || r.right > card.right
}).map(b => b.textContent))

for (const [width, height] of [[390, 844], [669, 951]] as const) {
  test.describe(`a decision card at ${width}px`, () => {
    test.use({ viewport: { width, height }, isMobile: true, hasTouch: true, deviceScaleFactor: 3 })
    for (const kind of ['rows', 'chips'] as const) {
      test(`stays where it is on every frame as its answers (${kind}) are picked`, async ({ page, request }) => {
        await openCard(page, request, `card-pick-${width}`, ANSWERS.map(a => kind === 'rows' ? { ...a, effect: 'A fault reaches only the people who see it.' } : a))
        const radios = page.locator('article[data-stage="open"] [data-card-answers] [role="radio"]')
        await expect(radios).toHaveCount(3)
        expect(await strayed(page)).toEqual({ picks: 6, most: { card: 0, title: 0, buttons: 0, send: 0 } })
        await radios.nth(1).click()
        expect(await cut(page)).toEqual([])
      })
    }

    test('with two answers sends at one press once it stands, never while it opens, and says all of both', async ({ page, request }) => {
      // A press on every frame of the card's way up, from the first it is there.
      await page.addInitScript(() => {
        const seen = { early: 0, sent: false }
        Object.assign(window, { seen })
        const watch = () => {
          const b = document.querySelector<HTMLElement>('article[data-stage="open"] [data-decision-answer="b"]')
          if (b && document.querySelector('[data-testid="decision-icon-flight"]')) {
            b.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, isPrimary: true, pointerType: 'touch' }))
            b.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1 }))
            seen.early++
          }
          if (document.querySelector('article[data-stage="done"]')) seen.sent = true
          requestAnimationFrame(watch)
        }
        requestAnimationFrame(watch)
      })
      await openCard(page, request, `card-press-${width}`, ANSWERS.slice(0, 2))
      const card = page.locator('article[data-stage="open"]')
      await expect(card.locator('[data-decision-answers] button')).toHaveText([ANSWERS[0].label, ANSWERS[1].label])
      await expect(page.getByTestId('decision-icon-flight')).toHaveCount(0)
      const seen = () => page.evaluate(() => (window as unknown as { seen: { early: number; sent: boolean } }).seen)
      const before = await seen()
      expect(before.early).toBeGreaterThan(0)
      expect(before.sent).toBe(false)
      expect(await cut(page)).toEqual([])
      await expect(async () => {
        if (!(await seen()).sent) await card.locator('[data-decision-answer="b"]').tap({ timeout: 1000 })
        expect((await seen()).sent).toBe(true)
      }).toPass({ timeout: 5000 })
    })
  })
}

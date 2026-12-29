import { test, expect, type Page } from '@playwright/test'

/**
 * The Knowledge list on a 390 px phone. A card whose title is longer than
 * the screen used to grow to the title's one-line width, so its type badge
 * and Copy button sat past the right edge of the source row, cut off. An
 * item stored with no tags showed a tag icon and the text "[]", and the
 * aggregate artifacts source printed its bare `artifact://` handle.
 *
 * Every /api/knowledge read is answered here, so no item is seeded and the
 * gateway's own library is never touched.
 */

const LONG_TITLE = 'Recipe Shadow Parity Checks, Comparison Rules, and Replay Reports'
const SOURCE = {
  id: 'phone-src', name: 'Artifacts', source_type: 'artifact', uri: 'artifact://',
  sync_status: 'idle', summary_topic: 'Mixed project notes',
}
const ITEMS = [
  {
    id: 'phone-long', title: LONG_TITLE, item_type: 'design_doc', status: 'active',
    summary: 'This chunk defines how Recipe Shadow decides an envelope matches.',
    tags: '["design"]', source_id: SOURCE.id, _file_path: 'Recipe parity notes',
    created_at: '2026-09-02T00:00:00Z', updated_at: '2026-09-02T00:00:00Z',
  },
  {
    id: 'phone-untagged', title: 'Recipe Parity Offline Check', item_type: 'code_doc', status: 'active',
    summary: 'This chunk explains the recipe-parity offline check.',
    tags: '[]', source_id: SOURCE.id, _file_path: 'Recipe parity notes',
    created_at: '2026-09-02T00:00:00Z', updated_at: '2026-09-02T00:00:00Z',
  },
]

async function stubKnowledge(page: Page) {
  await page.route(url => url.pathname.startsWith('/api/knowledge/'), async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/knowledge'.length)
    if (route.request().method() !== 'GET') return route.fulfill({ status: 405, json: { error: 'read-only stub' } })
    switch (path) {
      case '/sources': return route.fulfill({ json: [SOURCE] })
      case '/source-counts': return route.fulfill({ json: { counts: { [SOURCE.id]: ITEMS.length }, total: ITEMS.length } })
      case '/items': return route.fulfill({ json: { items: ITEMS, total: ITEMS.length } })
      case '/stats': return route.fulfill({ json: { items: ITEMS.length, entities: 0, relations: 0, sources: 1 } })
      case '/namespaces': return route.fulfill({ json: [] })
      case '/config': return route.fulfill({ json: { enabled: true, supported_formats: ['.md'] } })
      default: return route.fulfill({ json: {} })
    }
  })
}

test.describe('Knowledge list on a 390 px phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })

  test.beforeEach(async ({ page }) => {
    await stubKnowledge(page)
    await page.goto('/capabilities?tab=knowledge', { waitUntil: 'domcontentloaded' })
    await expect(page.getByText(LONG_TITLE)).toBeVisible({ timeout: 15000 })
  })

  test('a long title wraps and keeps the badge and Copy button inside the row', async ({ page }) => {
    // The source row clips what runs past it (overflow hidden), so a part
    // outside its box is a part the person cannot see.
    const boxes = await page.evaluate(title => {
      const titleEl = [...document.querySelectorAll('div')].find(el => el.textContent === title && el.children.length === 0)!
      const card = titleEl.closest('[role="button"]')!
      const row = card.closest('.overflow-hidden')!
      const copy = [...card.querySelectorAll('button')].find(b => /Copy/.test(b.textContent || ''))!
      const badge = [...card.querySelectorAll('*')].find(el => el.textContent === 'design doc' && el.children.length === 0)!
      const right = (el: Element) => el.getBoundingClientRect().right
      return {
        row: right(row), card: right(card), copy: right(copy), badge: right(badge),
        viewport: window.innerWidth, titleLines: Math.round(titleEl.getBoundingClientRect().height / parseFloat(getComputedStyle(titleEl).lineHeight)),
      }
    }, LONG_TITLE)
    expect(boxes.row).toBeLessThanOrEqual(boxes.viewport)
    expect(boxes.card).toBeLessThanOrEqual(boxes.row)
    expect(boxes.badge).toBeLessThanOrEqual(boxes.card)
    expect(boxes.copy).toBeLessThanOrEqual(boxes.card)
    expect(boxes.titleLines).toBeGreaterThan(1)
  })

  test('an item stored with no tags shows no tag line, and the source shows no internal handle', async ({ page }) => {
    await expect(page.getByText('[]', { exact: true })).toHaveCount(0)
    await expect(page.getByTestId('knowledge-item-tags')).toHaveCount(1)
    await expect(page.getByTestId('knowledge-item-tags')).toHaveText('design')
    // Scoped to the source header (the only button carrying the topic line), so
    // a nav or tab label reading "Artifacts" cannot make the match ambiguous.
    const header = page.getByRole('button', { name: new RegExp(SOURCE.summary_topic) })
    await expect(header.getByText(SOURCE.name, { exact: true })).toBeVisible()
    await expect(page.getByText('artifact://', { exact: true })).toHaveCount(0)
  })
})

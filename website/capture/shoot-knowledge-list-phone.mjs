// Shoots the Knowledge List View (capture/knowledge-list-phone.tsx) on a
// 390 px phone and a desktop window, dark and light, and prints whether the
// long card's badge and Copy button stay inside its source row, whether any
// "[]" tag text or bare `artifact://` handle shows. Exits 1 when one does.
//
//   node capture/shoot-knowledge-list-phone.mjs <output dir>
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const out = process.argv[2]
if (!out) throw new Error('Pass the screenshot output directory')
mkdirSync(out, { recursive: true })

const LONG_TITLE = 'Recipe Shadow Parity Checks, Comparison Rules, and Replay Reports'
const SOURCE = {
  id: 'cap-src', name: 'Artifacts', source_type: 'artifact', uri: 'artifact://',
  sync_status: 'idle', summary_topic: 'Mixed project notes: Recipe Parity offline replay',
}
const day = '2026-09-02T00:00:00Z'
const ITEMS = [
  { id: 'a', title: 'Recipe Parity Offline Check: Corpus, Replay, and Trend Stages', item_type: 'code_doc', status: 'active',
    summary: 'This chunk explains the recipe-parity offline check that verifies a Java handler and a Fusion recipe produce the same answer on real traffic.',
    tags: '[]', _file_path: 'Recipe parity — how the offline check works', created_at: day, updated_at: day },
  { id: 'b', title: LONG_TITLE, item_type: 'design_doc', status: 'active',
    summary: 'This chunk defines how Recipe Shadow decides an envelope matches: all four checks (view models agree field-by-field, fetch decisions agree, no new errors).',
    tags: '["design"]', _file_path: 'Recipe parity — how the offline check works', created_at: day, updated_at: day },
]

function answer(path) {
  switch (path) {
    case '/api/knowledge/sources': return [SOURCE]
    case '/api/knowledge/source-counts': return { counts: { [SOURCE.id]: ITEMS.length }, total: ITEMS.length }
    case '/api/knowledge/items': return { items: ITEMS, total: ITEMS.length }
    case '/api/knowledge/stats': return { items: 23860, entities: 0, relations: 0, sources: 1 }
    case '/api/knowledge/namespaces': return []
    case '/api/knowledge/config': return { enabled: true, supported_formats: ['.md'] }
    case '/api/knowledge/items/b': return process.env.KBL_MD === '1'
      ? { ...ITEMS[1], tags: '["design","content_type:markdown"]', content: '## Envelope match\n\nAll four checks must agree:\n\n- **view models** agree field-by-field\n- fetch decisions agree\n- no new errors\n\nSee [the replay report](https://example.com/replay).' }
      : { ...ITEMS[1], content: ITEMS[1].summary }
    case '/api/knowledge/items/b/related': return []
    default: return {}
  }
}

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 0 }, logLevel: 'warn' })
let browser
let failed = false
try {
  await server.listen()
  const base = server.resolvedUrls.local[0]
  browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })
  for (const [name, viewport, mobile] of [['phone', { width: 390, height: 844 }, true], ['desktop', { width: 1280, height: 800 }, false]]) {
    for (const theme of ['dark', 'light']) {
      const page = await browser.newPage({ viewport, deviceScaleFactor: 2, isMobile: mobile, hasTouch: mobile })
      await page.route('**/*', async route => {
        const url = new URL(route.request().url())
        if (url.origin !== new URL(base).origin) return route.abort()
        if (url.pathname.startsWith('/api/')) return route.fulfill({ json: answer(url.pathname) })
        return route.continue()
      })
      page.on('pageerror', error => console.error('PAGE ERROR:', error.message))
      await page.goto(`${base}capture/knowledge-list-phone.html?theme=${theme}`)
      await page.getByText(LONG_TITLE).waitFor({ state: 'visible', timeout: 20000 })
      await page.evaluate(() => document.fonts.ready)
      const facts = await page.evaluate(title => {
        const titleEl = [...document.querySelectorAll('div')].find(el => el.textContent === title && el.children.length === 0)
        const card = titleEl.closest('[role="button"]')
        const row = card.closest('.overflow-hidden')
        const copy = [...card.querySelectorAll('button')].find(b => /Copy/.test(b.textContent || ''))
        const badge = [...card.querySelectorAll('*')].find(el => el.textContent === 'design doc' && el.children.length === 0)
        const r = el => el.getBoundingClientRect()
        const text = document.body.innerText
        return {
          rowRight: r(row).right, cardRight: r(card).right, badgeRight: r(badge).right, copyRight: r(copy).right,
          bracketTags: [...document.querySelectorAll('span')].some(s => s.textContent === '[]'),
          artifactUri: text.split('\n').some(line => line.trim() === 'artifact://'),
          rowTop: r(row).top, cardBottom: r(card).bottom,
        }
      }, LONG_TITLE)
      const clipped = facts.badgeRight > facts.rowRight + 0.5 || facts.copyRight > facts.rowRight + 0.5 || facts.cardRight > facts.rowRight + 0.5
      const bad = clipped || facts.bracketTags || facts.artifactUri
      failed ||= bad
      console.log(JSON.stringify({ shot: `${name}-${theme}`, clipped, bracketTags: facts.bracketTags, artifactUri: facts.artifactUri,
        rowRight: Math.round(facts.rowRight), badgeRight: Math.round(facts.badgeRight), copyRight: Math.round(facts.copyRight) }))
      await page.screenshot({ path: `${out}/${name}-${theme}.png`, animations: 'disabled' })
      // The owner's spot: the long card and the row edge it ran under.
      await page.screenshot({
        path: `${out}/${name}-${theme}-spot.png`, animations: 'disabled',
        clip: { x: 0, y: Math.max(0, facts.rowTop - 8), width: viewport.width, height: Math.min(viewport.height, facts.cardBottom + 16) - Math.max(0, facts.rowTop - 8) },
      })
      // The long item's detail view: its tag line reads the same stored tags.
      await page.getByText(LONG_TITLE).click()
      await page.getByRole('button', { name: 'edit', exact: true }).waitFor({ state: 'visible', timeout: 20000 })
      await page.screenshot({ path: `${out}/${name}-${theme}-detail.png`, animations: 'disabled' })
      await page.close()
    }
  }
} finally {
  await browser?.close()
  await server.close()
}
process.exit(failed ? 1 : 0)

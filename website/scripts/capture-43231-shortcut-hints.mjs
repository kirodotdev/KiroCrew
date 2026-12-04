/** Real-SPA capture: text-style shortcut hints on the canvas toolbar and right-click menu.
 * node scripts/capture-43231-shortcut-hints.mjs <output-directory>
 *
 * Native `title` tooltips are not drawn in headless Chromium, so each toolbar shot
 * paints a labelled stand-in beside the hovered button, filled from the button's
 * LIVE title attribute. The menu shots are the real right-click menu.
 */
import assert from 'node:assert/strict'
import { mkdirSync } from 'node:fs'
import { chromium } from 'playwright'
import { serveDist } from './lib/serve-dist.mjs'
import { stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const output = process.argv[2]
const platforms = { ctrl: 'Linux x86_64', mac: 'MacIntel' }
assert(output, 'Pass an output directory')
mkdirSync(output, { recursive: true })
const stamp = '2026-12-03T07:00:00Z'
const board = JSON.stringify({ nodes: [
  { id: 'a', type: 'text', text: 'Quarterly plan', x: 0, y: 0, width: 240, height: 120, color: '5', shape: 'rect', swatch: 'blue' },
  { id: 'b', type: 'text', text: 'Open questions', x: 320, y: 0, width: 240, height: 120, color: '5', shape: 'rect', swatch: 'blue' },
  { id: 'c', type: 'group', label: 'Roadmap', x: 0, y: 260, width: 560, height: 220 },
], edges: [] })
const art = { slug: 'board', name: 'Board', kind: 'canvas', source: 'chat', description: '', tags: [], version: 1, pinned: false, created_at: stamp, updated_at: stamp, content: board, content_token: 'tok1' }
const extra = async (path, route) => {
  if (path === '/api/artifacts/board') return json(route, art), true
  if (path === '/api/artifacts') return json(route, { artifacts: [art] }), true
  return false
}
const { srv, base } = await serveDist()
const browser = await chromium.launch()
try {
  for (const [form, platform] of Object.entries(platforms)) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    await page.addInitScript(p => Object.defineProperty(Navigator.prototype, 'platform', { get: () => p }), platform)
    await stubDashboardApi(page, { extra, theme: 'light' })
    await page.goto(`${base}/artifacts/board`)
    await page.getByTestId('canvas-editor').waitFor()
    const first = page.getByText('Quarterly plan', { exact: true })
    await first.waitFor()
    const fb = await first.boundingBox()
    await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2)
    for (const name of ['Bold', 'Strikethrough']) {
      const btn = page.getByLabel(name)
      await btn.waitFor()
      await btn.hover()
      const title = await btn.getAttribute('title')
      console.log(form, name, 'title =', title)
      const bb = await btn.boundingBox()
      await page.evaluate(({ title, bb }) => {
        document.getElementById('sim-tip')?.remove()
        const tip = document.createElement('div')
        tip.id = 'sim-tip'
        tip.style.cssText = `position:fixed;z-index:99999;left:${bb.x + bb.width / 2}px;top:${bb.y + bb.height + 14}px;font:12px system-ui,sans-serif;pointer-events:none`
        tip.innerHTML = `<div style="background:#f6f6c8;color:#000;border:1px solid #767676;padding:2px 6px;white-space:nowrap"></div><div style="margin-top:4px;color:#b00020;font-weight:600;white-space:nowrap">SIMULATED tooltip: text is the button's live title attribute</div>`
        tip.firstChild.textContent = title
        document.body.appendChild(tip)
      }, { title, bb })
      await page.screenshot({ path: `${output}/toolbar-${form}-${name.toLowerCase()}.png`, clip: { x: Math.max(0, bb.x - 330), y: Math.max(0, bb.y - 50), width: 700, height: 150 } })
    }
    await page.evaluate(() => document.getElementById('sim-tip')?.remove())
    await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2, { button: 'right' })
    const menu = page.getByTestId('canvas-context-menu')
    await menu.waitFor()
    console.log(form, 'menu rows =', JSON.stringify((await menu.getByRole('menuitem').allInnerTexts()).map(r => r.replace(/\n/g, ' '))))
    await page.screenshot({ path: `${output}/menu-${form}.png` })
    // A section title has no text to style: its four style rows must read as disabled.
    await page.keyboard.press('Escape')
    const title = page.getByText('Roadmap', { exact: true })
    const tb = await title.boundingBox()
    await page.mouse.click(tb.x + tb.width / 2, tb.y + tb.height / 2, { button: 'right' })
    await menu.waitFor()
    for (const n of ['Bold', 'Italic', 'Underline', 'Strikethrough']) {
      console.log(form, 'section title row', n, 'disabled =', await menu.getByRole('menuitem', { name: new RegExp(`^${n}`) }).isDisabled())
    }
    await page.screenshot({ path: `${output}/menu-section-title-${form}.png` })
    await context.close()
  }
} finally {
  await browser.close()
  srv.close()
}

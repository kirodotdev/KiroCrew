/**
 * Screenshot runner for capture/mcp-start-reason-62458.html.
 *
 * From website/:
 *   npx vite --host 127.0.0.1 --port 6862 --strictPort
 *   node scripts/capture-mcp-start-reason-62458.mjs http://127.0.0.1:6862 <outdir>
 *
 * The page mounts the panel inside the open chat-header dropdown's "MCP servers"
 * submenu with `menuItem={DropdownMenuItem}`. Asserts six failed rows, each with the
 * reason after the panel's own "Failed to start in this session: " label, and five
 * "Ask the agent" menu items (the launch-file-unreadable row has none). Then moves
 * keyboard focus to the first "Ask the agent" item with ArrowDown and saves one
 * frame per theme.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6862'
const OUT = process.argv[3] || '../temp-screenshots/mcp-start-reason-62458'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
let failed = 0
for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({
    viewport: { width: 680, height: 1800 },
    deviceScaleFactor: 2,
    colorScheme: theme,
  })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  try {
    await page.goto(`${BASE}/capture/mcp-start-reason-62458.html?theme=${theme}`, { waitUntil: 'networkidle' })
    await page.addStyleTag({
      content: '*, *::before, *::after { animation-duration: 0s !important;'
        + ' transition-duration: 0s !important; }',
    })
    await page.waitForSelector('[data-capture-root]')
    const sub = page.locator('[role="menu"][data-state="open"]').filter({ hasText: 'Failed to start in this session: ' })
    await sub.waitFor()
    const rows = await sub.getByText(/^Failed to start in this session: /).count()
    const items = sub.getByRole('menuitem', { name: /Ask the agent/ })
    const itemCount = await items.count()
    const buttons = await sub.getByRole('button', { name: 'Ask the agent', exact: true }).count()
    if (rows !== 6 || itemCount !== 5 || buttons !== 0) {
      throw new Error(`expected 6 rows, 5 menu items, 0 buttons; got ${rows}, ${itemCount}, ${buttons}`)
    }
    // Keyboard only: focus the submenu, then ArrowDown until the first item has focus.
    await sub.focus()
    const first = items.first()
    let focused = false
    for (let i = 0; i < 10 && !focused; i++) {
      await page.keyboard.press('ArrowDown')
      focused = await first.evaluate(el => document.activeElement === el)
    }
    if (!focused) throw new Error('ArrowDown did not focus the first "Ask the agent" item')
    if (errors.length) throw new Error(`page errors: ${errors.join(' | ')}`)
    // The frame is the trigger, the open menu and its open submenu, with a margin.
    const boxes = await page.locator('[data-capture-root] button, [role="menu"][data-state="open"]').evaluateAll(
      els => els.map(el => el.getBoundingClientRect().toJSON()),
    )
    const x = Math.max(0, Math.min(...boxes.map(b => b.left)) - 16)
    const y = Math.max(0, Math.min(...boxes.map(b => b.top)) - 16)
    const clip = {
      x, y,
      width: Math.max(...boxes.map(b => b.right)) + 16 - x,
      height: Math.max(...boxes.map(b => b.bottom)) + 16 - y,
    }
    await page.screenshot({ path: `${OUT}/after-${theme}.png`, clip })
    console.log(`${theme}: ${rows} rows, ${itemCount} menu items, first item focused — OK`)
  } catch (e) {
    console.error(`${theme}: FAILED — ${e}`)
    failed++
  }
  await ctx.close()
}
await browser.close()
process.exit(failed ? 1 : 0)

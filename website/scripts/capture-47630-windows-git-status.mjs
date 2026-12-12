/**
 * Real-browser evidence for #47630: the Files rail on a Windows gateway, whose
 * tree root is native (`C:\...`) while git's repository root uses `/`.
 *
 * Drives website/capture/windows-git-status.html (the REAL `FileBrowserRail`,
 * endpoints stubbed with a Windows gateway's payloads).
 *
 * Frames (pass a label, e.g. `before` on main and `after` on the fix):
 *   <label>-1-all       All mode: the git status lanes on the rows
 *   <label>-2-changed   Changed mode: the changed files, or "Working tree clean"
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6843 --strictPort   # in another shell (website/)
 *   node scripts/capture-47630-windows-git-status.mjs http://127.0.0.1:6843 <out-dir> <label>
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const BASE = process.argv[2] || 'http://127.0.0.1:6843'
const OUT = process.argv[3] || '../temp-screenshots/windows-git-status'
const LABEL = process.argv[4] || 'shot'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
const page = await browser.newPage({ viewport: { width: 460, height: 520 } })
let failures = 0
page.on('pageerror', e => { console.error('pageerror:', e.message); failures++ })

const BADGE = '[data-testid="file-browser-rail-changed-count"]'
const TREE = 'file-tree-container'

await page.goto(`${BASE}/capture/windows-git-status.html?theme=dark`, { waitUntil: 'networkidle' })
// The badge counts status.files, so it is up once the status query resolved.
await page.locator(BADGE).waitFor({ timeout: 20000 })
await page.locator(TREE).waitFor({ timeout: 20000 })
await page.waitForFunction(sel => (document.querySelector(sel)?.clientHeight ?? 0) > 100, TREE, { timeout: 20000 })

const clean = () => page.getByText('Working tree clean').count()
console.log(LABEL, 'all', JSON.stringify({ badge: (await page.locator(BADGE).innerText()).trim() }))
await page.screenshot({ path: join(OUT, `${LABEL}-1-all.png`) })

await page.locator(`button:has(${BADGE})`).click()
await page.waitForFunction(
  () => document.body.innerText.includes('Working tree clean')
    || (document.querySelector('file-tree-container')?.clientHeight ?? 0) > 50,
  undefined,
  { timeout: 20000 },
)
console.log(LABEL, 'changed', JSON.stringify({ workingTreeClean: (await clean()) > 0 }))
await page.screenshot({ path: join(OUT, `${LABEL}-2-changed.png`) })

await browser.close()
if (failures > 0) {
  console.error(`FAILED: ${failures} page error(s)`)
  process.exit(1)
}
console.log('DONE', OUT)

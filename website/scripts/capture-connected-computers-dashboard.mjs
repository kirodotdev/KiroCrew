/**
 * Screenshots of the connected-computers dashboard surfaces (issue 29949), via
 * the capture/connected-computers-dashboard harness. Each scene asserts what it
 * shows before shooting; the narrow scenes also assert the shelf stays inside
 * its pane.
 *
 * Usage: node scripts/capture-connected-computers-dashboard.mjs <viteBase> <outDir>
 */
import { chromium } from 'playwright'

const base = process.argv[2] || 'http://localhost:5199'
const out = process.argv[3] || '../temp-screenshots/connected-computers-dashboard'

const scenes = ['chip-gone', 'chip-offline', 'chip-wide', 'picker', 'settings', 'local-off']
const b = await chromium.launch()
for (const theme of ['dark', 'light']) {
  for (const scene of scenes) {
    const ctx = await b.newContext({ viewport: { width: 1000, height: 900 }, deviceScaleFactor: 2 })
    const p = await ctx.newPage()
    await p.goto(`${base}/capture/connected-computers-dashboard.html?scene=${scene}&theme=${theme}`, { waitUntil: 'networkidle' })
    await p.locator('[data-capture-root]').waitFor({ timeout: 20_000 })
    if (scene.startsWith('chip-')) {
      await p.locator('[role="status"]').first().waitFor({ timeout: 20_000 })
      // Nothing in the shelf may reach past the pane's right edge.
      const overflow = await p.evaluate(() => {
        const shelf = document.querySelector('[data-testid="composer-context-shelf"]')
        if (!shelf) return 'no shelf'
        const pane = shelf.parentElement.getBoundingClientRect()
        const worst = Math.max(...[...shelf.querySelectorAll('*')].map(e => e.getBoundingClientRect().right))
        return worst > pane.right + 0.5 ? `overflow ${worst - pane.right}px` : ''
      })
      if (overflow) throw new Error(`${scene}/${theme}: ${overflow}`)
    } else if (scene === 'picker') {
      await p.getByTestId('composer-environment-chip').click()
      await p.getByRole('menuitemradio', { name: /ID laptop-2/ }).waitFor({ timeout: 20_000 })
      // The id must be fully inside the menu, not cut by the folder's ellipsis.
      const cut = await p.evaluate(() => {
        const menu = document.querySelector('[role="menu"]')
        const id = [...menu.querySelectorAll('span')].find(e => e.textContent === '· ID laptop-2')
        return !id || id.getBoundingClientRect().right > menu.getBoundingClientRect().right
      })
      if (cut) throw new Error(`${scene}/${theme}: the id is cut off`)
      const file = `${out}/cc-${scene}-${theme}.png`
      await p.screenshot({ path: file, clip: { x: 0, y: 0, width: 640, height: 420 } })
      console.log(`captured ${file}`)
      await ctx.close()
      continue
    } else if (scene === 'local-off') {
      await p.getByRole('link', { name: 'Turn it on in Feature Previews' }).waitFor({ timeout: 20_000 })
    } else {
      await p.getByText('Home desktop').waitFor({ timeout: 20_000 })
      await p.getByRole('button', { name: 'Share a folder with CI box' }).waitFor({ timeout: 20_000 })
    }
    const file = `${out}/cc-${scene}-${theme}.png`
    await p.locator('[data-capture-root]').screenshot({ path: file })
    console.log(`captured ${file}`)
    await ctx.close()
  }
}
await b.close()

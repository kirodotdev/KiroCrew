import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const out = process.argv[2]
if (!out) throw new Error('Pass the screenshot output directory')
mkdirSync(out, { recursive: true })
const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 0 }, logLevel: 'warn' })
let browser
try {
  await server.listen()
  const base = server.resolvedUrls.local[0]
  browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })
  for (const width of [720, 360]) {
    const page = await browser.newPage({ viewport: { width: width + 40, height: 1100 }, deviceScaleFactor: 2 })
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      if (url.origin !== new URL(base).origin) return route.abort()
      if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} })
      return route.continue()
    })
    page.on('pageerror', error => console.error('PAGE ERROR:', error.message))
    for (const scene of ['bot', 'chat', 'all', 'long']) {
      for (const theme of ['light', 'dark']) {
        await page.goto(`${base}capture/hook-card.html?scene=${scene}&theme=${theme}&width=${width}`)
        await page.getByTestId('change-card-hook-scope').waitFor({ state: 'visible' })
        await page.evaluate(() => document.fonts.ready)
        const path = `${out}/card-${scene}-${width === 360 ? 'phone' : 'desktop'}-${theme}.png`
        await page.locator('[data-capture-root]').screenshot({ path, animations: 'disabled' })
        console.log(path)
      }
    }
    await page.close()
  }
} finally {
  await browser?.close()
  await server.close()
}

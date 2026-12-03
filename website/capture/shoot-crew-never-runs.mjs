// Screenshots for a never-running cron (`0 0 31 2 *`) on the Bot profile's
// Schedules list and the crew editor's wake section, dark and light.
//   node capture/shoot-crew-never-runs.mjs [outDir] [port]
import { createServer } from 'vite'
import { chromium } from 'playwright-core'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const OUT = process.argv[2] || '/tmp/crew-never-runs-shots'
const PORT = Number(process.argv[3] || 5181)
const CHROMIUM_PATH = process.env.CHROMIUM_PATH
mkdirSync(OUT, { recursive: true })

const server = await createServer({
  configFile: 'vite.config.ts',
  server: { port: PORT, strictPort: true, host: '127.0.0.1' },
})
await server.listen()
const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, args: ['--no-sandbox'] })

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 640, height: 900 }, deviceScaleFactor: 2, reducedMotion: 'reduce' })
  const page = await ctx.newPage()
  await page.goto(`http://127.0.0.1:${PORT}/capture/crew-never-runs.html?theme=${theme}`)
  await page.waitForSelector('[data-testid="wake-never-runs-badge"]', { timeout: 20000 })
  await page.waitForSelector('[data-testid="crew-schedule-never-runs-note"]', { timeout: 20000 })
  await page.locator('[data-capture-root]').screenshot({ path: join(OUT, `crew-never-runs-${theme}.png`) })
  console.log('shot', theme)
  await ctx.close()
}

await browser.close()
await server.close()

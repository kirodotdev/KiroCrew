/**
 * Screenshot harness for what a Stop says when its job left a process running.
 *
 * Serves capture/background-job-stop-left.tsx with a programmatic Vite dev server on
 * loopback, presses each Stop the entry stubs an answer for, and photographs every
 * scene in English and German, in both themes. No gateway, kiro-cli or token.
 *
 * Usage (from website/): node capture/shoot-background-job-stop-left.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/background-job-stop-left')
mkdirSync(OUT, { recursive: true })

const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5199, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const base = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`

const browser = await chromium.launch({
  executablePath: chromiumExecutable(),
  env: { ...process.env, LD_LIBRARY_PATH: '' },
})
const page = await browser.newPage({ viewport: { width: 720, height: 3000 }, deviceScaleFactor: 2 })
page.on('console', m => { if (m.type() === 'error') console.log('PAGE ERROR:', m.text()) })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const theme of ['dark', 'light']) {
  for (const lang of ['en', 'de']) {
    await page.goto(`${base}/capture/background-job-stop-left.html?theme=${theme}&lang=${lang}`)
    const run = page.locator('[data-scene="run-panel"]')
    await run.locator('[data-testid="background-task-stop"]').first().waitFor({ timeout: 20000 })
    for (let i = 0; i < 3; i++) {
      await run.locator('[data-testid="background-task-stop"]').first().click()
      await page.waitForTimeout(300)
    }
    await run.locator('[data-testid="run-background-jobs-stop-left"]').nth(2).waitFor({ timeout: 10000 })
    const dock = page.locator('[data-scene="dock"]')
    await dock.locator('[data-testid="background-task-stop"]').first().click()
    await dock.locator('[data-testid="background-tasks-stop-left"]').waitFor({ timeout: 10000 })
    // The run panel reads its list every 4 s: the next read shows the stopped jobs.
    await page.waitForTimeout(4600)
    for (const scene of ['run-panel', 'chat-rows', 'close', 'dock']) {
      const path = `${OUT}/${scene}-${lang}-${theme}.png`
      await page.locator(`[data-scene="${scene}"]`).screenshot({ path })
      console.log('wrote', path)
    }
  }
}

await browser.close()
await server.close()

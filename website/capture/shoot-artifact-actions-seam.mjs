/**
 * Screenshot harness for the artifact action seam with an edition contribution
 * registered (capture/artifact-actions-seam.tsx). For each surface (Home row,
 * Home card, All artifacts table row, gallery card, viewer) it opens the first
 * entry's "More actions" menu, once with the example contribution and once with
 * a contribution that throws as well.
 *
 * Usage (from website/): node capture/shoot-artifact-actions-seam.mjs [outDir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromiumExecutable } from '../scripts/lib/chromium-executable.mjs'

const OUT = process.argv[2] || resolve(dirname(fileURLToPath(import.meta.url)), '../../temp-screenshots/artifact-actions-seam')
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
const page = await browser.newPage({ viewport: { width: 1280, height: 760 }, deviceScaleFactor: 2 })
page.on('pageerror', e => console.log('PAGE EXCEPTION:', e.message))

for (const scene of ['home-row', 'home-card', 'table', 'gallery', 'viewer']) {
  for (const broken of ['0', '1']) {
    await page.goto(`${base}/capture/artifact-actions-seam.html?scene=${scene}&broken=${broken}`)
    await page.getByText('Copied to Example Store').first().waitFor({ timeout: 20000 })
    await page.getByRole('button', { name: 'More actions' }).first().click()
    await page.getByRole('menuitem', { name: 'Copy to Example Store' }).waitFor({ timeout: 5000 })
    await page.waitForTimeout(300)
    const path = `${OUT}/${scene}${broken === '1' ? '-broken' : ''}.png`
    await page.screenshot({ path, animations: 'disabled' })
    console.log('wrote', path)
  }
}

await browser.close()
await server.close()

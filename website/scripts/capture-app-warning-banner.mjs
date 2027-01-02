/**
 * Screenshot harness for the warning banner an app action leaves on the app's
 * page when the action landed but a step reported a warning.
 *
 * Runs the REAL built SPA behind `serveDist` and answers every /api/** call from
 * fixtures through `stubDashboardApi`. No gateway, no dashboard auth, no kiro-cli.
 *
 * One installed, disabled app. Pressing Enable answers `ok` with the warning the
 * gateway really sends for a manifest key it does not read, which carries the
 * manifest reference address. Shot at a wide and a phone width, light and dark.
 *
 * Usage: node scripts/capture-app-warning-banner.mjs [outDir] [--prefix=before] [--dist=path]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

import { json } from './lib/boot-api.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2)
const flag = (name, fallback) => {
  const hit = args.find(a => a.startsWith(`--${name}=`))
  return hit ? hit.slice(name.length + 3) : fallback
}
const OUT = args.find(a => !a.startsWith('--')) || '../temp-screenshots/app-warning-banner'
const PREFIX = flag('prefix', 'after')
const DIST = flag('dist', DEFAULT_DIST)
mkdirSync(OUT, { recursive: true })

const APP = 'dev-fleet'
const URL = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md#permissions'
const WARNING = `ignored unknown manifest keys, which grant nothing (the known keys: ${URL}): 'permissions.terminal'`

function installedApp() {
  return {
    name: APP, displayName: 'Dev Fleet', version: '1.1.12', enabled: false,
    installedAt: '2026-07-20T10:00:00Z', origin: 'registry',
    resources: 'gateway', lifecycle: 'gateway',
    manifest: {
      name: APP, version: '1.1.12', displayName: 'Dev Fleet',
      description: 'Pods for worktrees.', author: 'octocat', tags: ['dev'],
      ui: { pages: [{ route: `/${APP}`, label: 'Dev Fleet', iconUrl: 'icon.svg' }] },
    },
  }
}

function fail(msg) { throw new Error(`ASSERTION FAILED: ${msg}`) }

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch({ executablePath: chromiumExecutable() })

for (const [width, height] of [[1500, 700], [390, 900]]) {
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({
      viewport: { width, height }, deviceScaleFactor: 2, serviceWorkers: 'block',
    })
    const page = await context.newPage()
    const app = installedApp()
    const extra = async (path, route) => {
      if (path === '/api/apps/registry') {
        await json(route, { apps: [], serverPlatform: { os: 'linux', arch: 'x86_64' } })
        return true
      }
      if (path === `/api/apps/${APP}`) { await json(route, app); return true }
      if (path === `/api/apps/${APP}/enable`) {
        app.enabled = true
        await json(route, { ok: true, name: APP, warnings: [WARNING] })
        return true
      }
      if (path === '/api/apps') { await json(route, [app]); return true }
      if (path === '/api/source/contributors') { await json(route, { contributors: [] }); return true }
      return false
    }
    await stubDashboardApi(page, { extra, theme })
    page.on('pageerror', err => console.log('PAGEERROR:', (err.stack || String(err)).slice(0, 600)))

    await page.goto(`${base}/apps/detail/${APP}`, { waitUntil: 'domcontentloaded' })
    await page.getByRole('button', { name: /^Enable$/ }).first().click()
    const notice = page.getByRole('alert').filter({ hasText: 'not every step finished' }).first()
    await notice.waitFor({ timeout: 15000 }).catch(() => fail(`${width}/${theme}: no warning banner`))
    await page.waitForTimeout(500)

    const link = await notice.getByRole('link', { name: /manifest-reference/ }).count()
    console.log(`${PREFIX} ${width}px ${theme}: manifest-reference link count = ${link}`)
    const path = `${OUT}/${PREFIX}-${width}-${theme}.png`
    await notice.scrollIntoViewIfNeeded()
    await notice.screenshot({ path })
    console.log('wrote', path)
    await context.close()
  }
}

await browser.close()
srv.close()

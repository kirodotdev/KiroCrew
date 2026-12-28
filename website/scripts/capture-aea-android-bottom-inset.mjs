/**
 * Screenshot harness for the bottom safe-area band in AEA on Android.
 *
 * Serves a REAL built SPA (website/dist by default, or the folder given as the
 * second argument) on 127.0.0.1 against the shared fixture router, so no
 * gateway or credential is involved. Chromium is told, through the DevTools
 * protocol, to report the insets the AEA Android WebView reports (top 66px,
 * bottom 37px), so env(safe-area-inset-*) resolves as it does on that phone.
 *
 * Scenes, each a 412x915 phone viewport on the chat page:
 * - `aea-android`: the AEA Android user agent. On main the shell keeps a 37px
 *   blank band below the composer; with the fix the band is gone.
 * - `ios-safari`: an iOS Safari user agent with the same insets. The shell
 *   keeps the 37px bottom inset (the home indicator), before and after.
 *
 * Each scene prints the shell's computed bottom padding and whether the root
 * carries data-false-safe-area, and draws a red outline on the band.
 *
 * Usage, from website/ after `npm run build`:
 *   node scripts/capture-aea-android-bottom-inset.mjs [outDir] [distDir] [label]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/aea-android-bottom-inset'
const DIST = process.argv[3] ? resolve(process.argv[3]) + '/' : undefined
const LABEL = process.argv[4] || 'head'
const VIEWPORT = { width: 412, height: 915 }
const INSETS = { top: 66, bottom: 37, left: 0, right: 0 }
const UAS = {
  'aea-android': 'Mozilla/5.0 (Linux; Android 17; Pixel 11 Pro Build/AP4A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/151.0.0.0 Mobile Safari/537.36 AEAMobile/3.451.3.5598',
  'ios-safari': 'Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.0 Mobile/15E148 Safari/604.1',
}

delete process.env.LD_LIBRARY_PATH
mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)
const slots = [
  { key: 'chat-release-notes', title: 'Draft the release notes', running: false, messages: 2, agent: 'kirocrew', modified: now, last_ts: new Date().toISOString(), folder_id: '', last_message: 'Noted.', source_links: [], source_links_total: 0 },
]

async function scene(browser, base, name) {
  const context = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 2, isMobile: true, hasTouch: true, userAgent: UAS[name] })
  const page = await context.newPage()
  logPageProblems(page)
  const cdp = await context.newCDPSession(page)
  await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: INSETS })
  await stubDashboardApi(page, {
    slots, theme: 'dark',
    localStorageEntries: { 'mc-active-slot': 'chat-release-notes', 'mc-privacy-notice-v1': '1', 'mc-onboarded': '1' },
  })
  await page.goto(`${base}/chat`, { waitUntil: 'domcontentloaded' })
  await page.locator('textarea').first().waitFor({ state: 'visible', timeout: 20_000 })
  await page.waitForTimeout(1500)
  const probe = await page.evaluate(() => {
    const shell = document.querySelector('.p-safe-shell')
    const cs = shell ? getComputedStyle(shell) : null
    return {
      marked: document.documentElement.hasAttribute('data-false-safe-area'),
      token: getComputedStyle(document.documentElement).getPropertyValue('--safe-area-bottom').trim(),
      shellPaddingBottom: cs ? cs.paddingBottom : null,
    }
  })
  console.log(`${LABEL} ${name}: ${JSON.stringify(probe)}`)
  const band = parseFloat(probe.shellPaddingBottom || '0')
  if (band > 0) {
    await page.evaluate(h => {
      const mark = document.createElement('div')
      mark.style.cssText = `position:fixed;left:0;right:0;bottom:0;height:${h}px;outline:3px solid #ff3b30;outline-offset:-3px;pointer-events:none;z-index:2147483647`
      document.body.appendChild(mark)
    }, band)
  }
  await page.screenshot({ path: `${OUT}/${LABEL}-${name}.png` })
  console.log(`wrote ${OUT}/${LABEL}-${name}.png`)
  await context.close()
}

const served = await serveDist(DIST)
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
try {
  for (const name of Object.keys(UAS)) await scene(browser, served.base, name)
} finally {
  await browser.close()
  served.srv.close()
}

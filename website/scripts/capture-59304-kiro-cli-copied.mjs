/**
 * Screenshot harness for #59304: the banner after Kiro Crew copied the Kiro CLI
 * sign-in, and the chat's sign-in strip.
 *
 * Runs the REAL built SPA behind `serveDist`, every /api/** call answered from
 * fixtures by `stubDashboardApi`. No gateway, no kiro-cli, no credential.
 *
 * Each frame ASSERTS what it documents before it writes the PNG:
 *   banner-<theme>-<size>             signed in by the copy: the banner names the company host, with Switch account, and no strip
 *   banner-builder-id-light-phone     the same banner for an AWS Builder ID
 *   switch-account-dark-phone         Switch account opens the sign-in dialog
 *   strip-<theme>-<size>              signed out on a KAS chat: "Sign in to Kiro Crew to chat"
 *   other-harness-dark-desktop        signed out, KAS main harness, the chat runs on another harness: no strip
 *   collapsed-dark-desktop            the banner with the sessions panel collapsed
 *   schedule-<theme>-desktop          the banner on a page that is not a chat
 *   stacked-<theme>-<size>            the banner under the YOLO migration notice
 *
 * Every banner frame also measures the edges: on desktop the banner starts
 * where <main> (and the sessions panel) starts and ends 6px from the window's
 * right edge, as the chat header does; on phone it has the composer's edges.
 *
 * Usage: node scripts/capture-59304-kiro-cli-copied.mjs [outDir] [--dist <dir>]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { KIROCREW_CONFIG_FIXTURE, logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

// The node toolchain injects its own libstdc++ on LD_LIBRARY_PATH, which the
// bundled Chromium then loads in preference to the system one and fails on.
delete process.env.LD_LIBRARY_PATH

const args = process.argv.slice(2)
const distAt = args.indexOf('--dist')
const DIST = distAt >= 0 ? args[distAt + 1] : DEFAULT_DIST
const OUT = args.find((a, i) => !a.startsWith('--') && args[i - 1] !== '--dist') || '../temp-screenshots/59304-kiro-cli-copied'
mkdirSync(OUT, { recursive: true })

const KAS_CONFIG = { ...KIROCREW_CONFIG_FIXTURE, agent: { ...KIROCREW_CONFIG_FIXTURE.agent, acp_backend: 'kas' } }
const SIGNED_OUT = {
  authenticated: false, provider: '', identity: '', transport: 'device',
  expires_at: null, expired: false, has_refresh_token: false, refresh_rejected: false, usable: false,
}
const SIGNED_IN = {
  authenticated: true, provider: 'Enterprise', identity: 'identity_center', transport: 'device',
  expires_at: '2099-01-01T00:00:00Z', expired: false, has_refresh_token: true, refresh_rejected: false, usable: true,
}
const NOW_ISO = new Date(Date.now() - 60_000).toISOString()
const SLOT = { key: 'chat-1', title: 'Release notes draft', messages: 1, running: false, agent: '', mode: '', tags: [], last_ts: NOW_ISO, last_turn_ts: NOW_ISO }
const WIDTHS = { desktop: { width: 1280, height: 860 }, phone: { width: 390, height: 844 } }
const BANNER_COMPANY = 'Signed in with your Kiro CLI account (company.awsapps.com).'
const BANNER_BUILDER_ID = 'Signed in with your Kiro CLI account (AWS Builder ID).'

let failed = false
const check = (ok, what) => { console.log(`${ok ? 'OK' : 'MISMATCH'} ${what}`); if (!ok) failed = true }

async function main() {
  const { srv, base } = await serveDist(DIST)
  const browser = await chromium.launch()

  async function open({ theme, viewport, signedIn, company = 'company.awsapps.com', chatBackend = 'kas', yolo = false, path = '/' }) {
    const context = await browser.newContext({ viewport, deviceScaleFactor: 2 })
    const page = await context.newPage()
    logPageProblems(page)
    const extra = async (path, route) => {
      if (path === '/api/config/kirocrew') { await json(route, KAS_CONFIG); return true }
      if (path === '/api/status' && yolo) {
        await json(route, { sessions: 1, crons: 0, lessons: 0, uptime: 120, version: '0.5.0', yolo_migration_notice: true })
        return true
      }
      if (path === '/api/auth/me' && yolo) { await json(route, { user: 'owner', app: '', owner_ok: true }); return true }
      if (path === '/api/kas-login') { await json(route, signedIn ? SIGNED_IN : SIGNED_OUT); return true }
      if (path === '/api/kas-bundle') {
        await json(route, {
          chat_needs_sign_in: !signedIn,
          kas_needs_sign_in: !signedIn,
          kiro_cli_sign_in_copied: signedIn,
          kiro_cli_sign_in_copied_company: company,
          sign_in_moves_to_engine: false,
          api_key_ignored: false,
        })
        return true
      }
      if (path === '/api/agents' || path === '/api/chat/agents' || path === '/api/agents/catalog') {
        await json(route, { agents: [{ name: 'kirocrew', source: 'builtin' }], default_agent: 'kirocrew' })
        return true
      }
      if (path.startsWith('/api/chat/slots/') && path.endsWith('/selection-capabilities')) {
        await json(route, { known: true, backend: chatBackend })
        return true
      }
      if (path.startsWith('/api/chat/slots/')) {
        await json(route, { running: false, has_more: false, total: 1, queue: [], messages: [{ role: 'user', ts: Date.now() / 1000 - 300, content: 'hello' }] })
        return true
      }
      return false
    }
    await stubDashboardApi(page, { slots: [SLOT], theme, extra, localStorageEntries: { 'mc-active-slot': SLOT.key } })
    await page.goto(base + path, { waitUntil: 'domcontentloaded' })
    await page.locator('header').first().waitFor()
    return { page, context }
  }

  // Left and right edges, in CSS pixels, of what the banner lines up with.
  async function edges(page, tag, { size, sessionsPanel = true }) {
    const e = await page.evaluate(() => {
      const box = sel => { const el = document.querySelector(sel); if (!el) return null; const b = el.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right)] }
      return {
        win: window.innerWidth,
        banner: box('[data-testid="kiro-cli-copied-notice"]'),
        yolo: box('[data-testid="yolo-migration-notice"]'),
        main: box('#main-content'),
        sessions: box('.sidebar'),
        composer: box('[data-testid="input-wrapper"]'),
      }
    })
    console.log(`EDGES ${tag} ${JSON.stringify(e)}`)
    if (size === 'phone') {
      if (e.composer) check(e.banner[0] === e.composer[0] && e.banner[1] === e.composer[1], `${tag} banner has the composer's edges`)
    } else {
      check(e.banner[0] === e.main[0] && e.banner[1] === e.win - 6, `${tag} banner spans <main> to 6px from the right`)
      if (sessionsPanel && e.sessions) check(e.banner[0] === e.sessions[0], `${tag} banner starts where the sessions panel does`)
    }
    if (e.yolo) check(e.yolo[0] === e.banner[0] && e.yolo[1] === e.banner[1], `${tag} stacked notices line up`)
  }

  for (const theme of ['dark', 'light']) {
    for (const [size, viewport] of Object.entries(WIDTHS)) {
      const tag = `${theme}-${size}`
      {
        const { page, context } = await open({ theme, viewport, signedIn: true })
        const banner = page.getByTestId('kiro-cli-copied-notice')
        await banner.waitFor()
        check((await banner.innerText()).includes(BANNER_COMPANY), `${tag} banner names the company host`)
        check(await page.getByTestId('kiro-cli-copied-switch-account').isVisible(), `${tag} Switch account`)
        check(await page.getByTestId('kiro-sign-in-prompt').count() === 0, `${tag} signed in: no strip`)
        await page.locator('[data-testid="input-wrapper"]').first().waitFor()
        await edges(page, `banner-${tag}`, { size })
        await page.screenshot({ path: `${OUT}/banner-${tag}.png` })
        await context.close()
      }
      {
        const { page, context } = await open({ theme, viewport, signedIn: true, yolo: true })
        await page.getByTestId('kiro-cli-copied-notice').waitFor()
        await page.getByTestId('yolo-migration-notice').waitFor()
        await page.locator('[data-testid="input-wrapper"]').first().waitFor()
        await edges(page, `stacked-${tag}`, { size })
        await page.screenshot({ path: `${OUT}/stacked-${tag}.png` })
        await context.close()
      }
      {
        const { page, context } = await open({ theme, viewport, signedIn: false })
        const strip = page.getByTestId('kiro-sign-in-prompt')
        await strip.waitFor()
        check((await strip.innerText()).includes('Sign in to Kiro Crew to chat'), `${tag} strip title`)
        check(await page.getByTestId('kiro-cli-copied-notice').count() === 0, `${tag} signed out: no banner`)
        await page.screenshot({ path: `${OUT}/strip-${tag}.png` })
        await context.close()
      }
    }
  }

  {
    const { page, context } = await open({ theme: 'dark', viewport: WIDTHS.desktop, signedIn: true })
    await page.getByTestId('kiro-cli-copied-notice').waitFor()
    await page.locator('[data-ui-location="chat.sessions-sidebar-toggle"]').click()
    await page.waitForFunction(() => (document.querySelector('.chat-container')?.getBoundingClientRect().left ?? 999) < 200)
    // The collapse animates; shoot the settled frame.
    await page.waitForFunction(() => document.getAnimations().every(a => a.playState !== 'running' || a.effect?.getComputedTiming().endTime === Infinity))
    await edges(page, 'collapsed-dark-desktop', { size: 'desktop', sessionsPanel: false })
    await page.screenshot({ path: `${OUT}/collapsed-dark-desktop.png` })
    await context.close()
  }

  for (const theme of ['dark', 'light']) {
    const { page, context } = await open({ theme, viewport: WIDTHS.desktop, signedIn: true, path: '/schedule' })
    await page.getByTestId('kiro-cli-copied-notice').waitFor()
    check(await page.locator('.sidebar').count() === 0, `schedule-${theme}-desktop is not a chat page`)
    await edges(page, `schedule-${theme}-desktop`, { size: 'desktop', sessionsPanel: false })
    await page.screenshot({ path: `${OUT}/schedule-${theme}-desktop.png` })
    await context.close()
  }

  {
    const { page, context } = await open({ theme: 'light', viewport: WIDTHS.phone, signedIn: true, company: '' })
    const banner = page.getByTestId('kiro-cli-copied-notice')
    await banner.waitFor()
    check((await banner.innerText()).includes(BANNER_BUILDER_ID), 'builder-id-light-phone banner')
    await page.screenshot({ path: `${OUT}/banner-builder-id-light-phone.png` })
    await context.close()
  }

  {
    const { page, context } = await open({ theme: 'dark', viewport: WIDTHS.phone, signedIn: true })
    await page.getByTestId('kiro-cli-copied-switch-account').click()
    const dialog = page.getByTestId('kiro-sign-in-dialog')
    await dialog.waitFor()
    check(await dialog.isVisible(), 'switch-account-dark-phone dialog opens')
    await page.screenshot({ path: `${OUT}/switch-account-dark-phone.png` })
    await context.close()
  }

  {
    const { page, context } = await open({ theme: 'dark', viewport: WIDTHS.desktop, signedIn: false, chatBackend: 'claude' })
    // The chat's harness answered: the composer is there, and the strip is not.
    await page.waitForResponse(r => r.url().endsWith('/selection-capabilities'))
    await page.locator('textarea').first().waitFor()
    check(await page.getByTestId('kiro-sign-in-prompt').count() === 0, 'other-harness: no strip')
    await page.screenshot({ path: `${OUT}/other-harness-dark-desktop.png` })
    await context.close()
  }

  await browser.close()
  srv.close()
  if (failed) process.exit(1)
}

main().catch(err => { console.error(err); process.exit(1) })

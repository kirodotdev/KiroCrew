/**
 * Screenshot harness for the chat strip's "Use my Kiro CLI sign-in" (#59304).
 *
 * Runs the REAL built SPA behind `serveDist`, every /api/** call answered from
 * fixtures by `stubDashboardApi`. No gateway, no kiro-cli, no credential. KAS is
 * the agent backend and Kiro Crew is signed out, so the "Sign in to Kiro Crew
 * once" strip shows above the composer.
 *
 * Each frame ASSERTS what it documents before it writes the PNG:
 *   offered-<theme>-<width>  the strip holds Sign in AND Use my Kiro CLI sign-in, with its line (a company sign-in)
 *   offered-builder-id-light-phone  the same line for an AWS Builder ID
 *   failed-light-phone       a refused copy says to use Sign in instead
 *   signed-in-dark-desktop   after the press, the status reads signed in: no strip
 *   not-offered-dark-desktop kiro-cli keeps nothing to copy: only Sign in (today's strip)
 *
 * Usage: node scripts/capture-59304-kiro-cli-sign-in.mjs [outDir] [--dist <dir>]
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
const OUT = args.find((a, i) => !a.startsWith('--') && args[i - 1] !== '--dist') || '../temp-screenshots/59304-kiro-cli-sign-in'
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

let failed = false
const check = (ok, what) => { console.log(`${ok ? 'OK' : 'MISMATCH'} ${what}`); if (!ok) failed = true }

async function main() {
  const { srv, base } = await serveDist(DIST)
  const browser = await chromium.launch()

  async function open({ theme, viewport, offered = true, copy = 'ok', company = 'company.awsapps.com' }) {
    const context = await browser.newContext({ viewport, deviceScaleFactor: 2 })
    const page = await context.newPage()
    logPageProblems(page)
    let signedIn = false
    const extra = async (path, route) => {
      if (path === '/api/config/kirocrew') { await json(route, KAS_CONFIG); return true }
      if (path === '/api/kas-login') { await json(route, signedIn ? SIGNED_IN : SIGNED_OUT); return true }
      if (path === '/api/kas-bundle') {
        await json(route, { chat_needs_sign_in: !signedIn, kiro_cli_sign_in_offered: offered && !signedIn, kiro_cli_sign_in_company: company, kiro_cli_sign_in_offer: 'offer-key', sign_in_moves_to_engine: false, api_key_ignored: false })
        return true
      }
      if (path === '/api/kas-login/kiro-cli') {
        if (copy === 'ok') { signedIn = true; await json(route, { status: 'authorized' }) }
        else await json(route, { error: 'Kiro CLI keeps no sign-in Kiro Crew can use. Press Sign in instead.', code: 'not_offered' }, 409)
        return true
      }
      if (path === '/api/agents' || path === '/api/chat/agents' || path === '/api/agents/catalog') {
        await json(route, { agents: [{ name: 'kirocrew', source: 'builtin' }], default_agent: 'kirocrew' })
        return true
      }
      if (path.startsWith('/api/chat/slots/')) {
        await json(route, { running: false, has_more: false, total: 1, queue: [], messages: [{ role: 'user', ts: Date.now() / 1000 - 300, content: 'hello' }] })
        return true
      }
      return false
    }
    await stubDashboardApi(page, { slots: [SLOT], theme, extra, localStorageEntries: { 'mc-active-slot': SLOT.key } })
    await page.goto(base + '/', { waitUntil: 'domcontentloaded' })
    await page.locator('header').first().waitFor()
    return { page, context }
  }

  for (const theme of ['dark', 'light']) {
    for (const [size, viewport] of Object.entries(WIDTHS)) {
      const tag = `${theme}-${size}`
      const { page, context } = await open({ theme, viewport })
      const strip = page.getByTestId('kiro-sign-in-prompt')
      await strip.waitFor()
      await page.getByTestId('kiro-cli-sign-in-use').waitFor()
      const text = await strip.innerText()
      check(text.includes('Sign in to Kiro Crew once'), `${tag} strip title`)
      check(await page.getByTestId('kiro-sign-in-open').isVisible(), `${tag} Sign in stays`)
      check(text.includes('Use my Kiro CLI sign-in'), `${tag} Kiro CLI button`)
      check(text.includes('Uses your company sign-in, company.awsapps.com, from Kiro CLI (Kiro’s command-line tool) on this computer.'), `${tag} its line`)
      await page.screenshot({ path: `${OUT}/offered-${tag}.png` })
      if (tag === 'dark-desktop') {
        await page.getByTestId('kiro-cli-sign-in-use').click()
        await strip.waitFor({ state: 'detached', timeout: 15_000 })
        check(await strip.count() === 0, `${tag} the press signs in: the strip goes`)
        await page.screenshot({ path: `${OUT}/signed-in-${tag}.png` })
      }
      await context.close()
    }
  }

  {
    const { page, context } = await open({ theme: 'light', viewport: WIDTHS.phone, company: '' })
    await page.getByTestId('kiro-cli-sign-in-use').waitFor()
    check((await page.getByTestId('kiro-cli-sign-in').innerText()).includes('Uses your AWS Builder ID from Kiro CLI (Kiro’s command-line tool) on this computer.'), 'builder-id-light-phone line')
    await page.screenshot({ path: `${OUT}/offered-builder-id-light-phone.png` })
    await context.close()
  }

  {
    const { page, context } = await open({ theme: 'light', viewport: WIDTHS.phone, copy: 'refused' })
    await page.getByTestId('kiro-cli-sign-in-use').click()
    const err = page.getByTestId('kiro-cli-sign-in-failed')
    await err.waitFor()
    check((await err.innerText()).includes('Couldn’t use the Kiro CLI sign-in. Use Sign in instead.'), 'failed-light-phone line')
    await page.screenshot({ path: `${OUT}/failed-light-phone.png` })
    await context.close()
  }

  {
    const { page, context } = await open({ theme: 'dark', viewport: WIDTHS.desktop, offered: false })
    await page.getByTestId('kiro-sign-in-prompt').waitFor()
    check(await page.getByTestId('kiro-cli-sign-in').count() === 0, 'not-offered: only Sign in')
    await page.screenshot({ path: `${OUT}/not-offered-dark-desktop.png` })
    await context.close()
  }

  await browser.close()
  srv.close()
  if (failed) process.exit(1)
}

main().catch(err => { console.error(err); process.exit(1) })

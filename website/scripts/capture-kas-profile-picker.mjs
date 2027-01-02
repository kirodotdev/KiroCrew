/**
 * Capture a company sign-in's Kiro profile steps: the External IdP sign-in asking
 * which profile to use, the sign-in problem screen for no profile, and the
 * Settings card's profile change with one, two or no profiles listed.
 *
 * Usage: node scripts/capture-kas-profile-picker.mjs [base-url] [out-dir] [shot-name]
 * Needs a Vite dev server serving website/ on a loopback address (the
 * organization sign-in is offered only there), e.g.
 * `npx vite --host 127.0.0.1 --port 5199`. Every /api/ call is answered from
 * the fixtures below; no gateway is involved.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const base = process.argv[2] || 'http://127.0.0.1:5199'
const out = process.argv[3] || '../temp-screenshots/kas-profile-picker'
mkdirSync(out, { recursive: true })

const json = (route, body, code = 200) => route.fulfill({
  status: code, contentType: 'application/json', body: JSON.stringify(body),
})

const signedOut = {
  authenticated: false, provider: '', identity: '', transport: 'loopback',
  expires_at: null, expired: false, has_refresh_token: false, refresh_rejected: false, usable: false,
}
const US = 'arn:aws:codewhisperer:us-east-1:111122223333:profile/USUSUSUSUSUS'
const FRA = 'arn:aws:codewhisperer:eu-central-1:111122223333:profile/FRAFRAFRAFRA'
const company = {
  authenticated: true, provider: 'ExternalIdp', identity: 'external_idp', transport: 'loopback',
  expires_at: '2099-01-01T00:00:00Z', expired: false, has_refresh_token: true, refresh_rejected: false,
  usable: true, profile: { region: 'us-east-1', account: '111122223333' }, can_change_profile: true,
}

const flows = [
  { name: 'org-choose-profile', chrome: 'card', flow: 'org', poll: {
    status: 'choose_profile',
    profiles: [
      { arn: US, name: 'Acme US', region: 'us-east-1' },
      { arn: FRA, name: 'Acme Frankfurt', region: 'eu-central-1' },
    ],
    selected: US,
  }, ready: 'Choose a Kiro profile' },
  { name: 'sso-no-profile', chrome: 'card', flow: 'sso', poll: { status: 'error', code: 'no_kiro_profile' }, ready: 'Sign-in failed' },
  { name: 'settings-one-profile', chrome: 'settings', flow: 'change', listing: 'one' },
  { name: 'settings-no-profile', chrome: 'settings', flow: 'change', listing: 'none' },
  { name: 'settings-choose-profile', chrome: 'settings', flow: 'change', listing: 'two' },
]
const shots = flows.flatMap(f => ['light', 'dark'].map(theme => ({ ...f, theme, shot: `${f.name}-${theme}` })))

const browser = await chromium.launch()
try {
  for (const s of shots) {
    if (process.argv[4] && process.argv[4] !== s.shot) continue
    const page = await browser.newPage({ viewport: { width: 1100, height: 820 }, deviceScaleFactor: 1.4 })
    await page.addInitScript(() => {
      window.open = () => null
    })
    const errors = []
    page.on('pageerror', error => errors.push(String(error)))
    await page.route(url => new URL(url).pathname.startsWith('/api/'), route => {
      const p = new URL(route.request().url()).pathname
      if (p === '/api/kas-login') return json(route, s.flow === 'change' ? company : signedOut)
      if (p === '/api/kas-login/loopback' || p === '/api/kas-login/device') {
        return json(route, {
          login_id: 'l-1', user_code: s.flow === 'sso' ? 'ABCD-EFGH' : '', expires_at: '2099-01-01T00:00:00Z',
          verification_uri_complete: 'https://acme.awsapps.com/start/#/device?user_code=ABCD-EFGH',
          auth_url: 'https://app.kiro.dev/signin?state=s1', port: 3128,
        })
      }
      if (p === '/api/kas-login/poll') return json(route, s.poll || { status: 'pending' })
      if (p === '/api/kas-login/profiles') {
        // BEFORE=1 answers as a gateway before this change: one profile was a 409.
        if (process.env.BEFORE && s.listing === 'one') {
          return json(route, { code: 'no_other_profile', error: 'This sign-in has no other Kiro profile to change to.' }, 409)
        }
        if (s.listing === 'none') {
          return json(route, { code: 'no_kiro_profile', error: 'Ask your administrator to give this sign-in a Kiro profile.' }, 409)
        }
        const listed = [{ arn: US, name: 'Acme US', region: 'us-east-1' }]
        if (s.listing === 'two') listed.push({ arn: FRA, name: 'Acme Frankfurt', region: 'eu-central-1' })
        return json(route, { login_id: 'c-1', status: 'choose_profile', profiles: listed, selected: US, current: US })
      }
      if (p === '/api/config') return json(route, { agent: { acp_backend: 'kas' } })
      if (p === '/api/kas-login/sources') {
        return json(route, { active: 'kiro_crew', kiro_crew: { stored: true }, kiro_cli: { stored: false }, name_pending: false, name_unreadable: false })
      }
      if (p === '/api/sessions/usage') return json(route, { usage: { available: false, reason: 'account_unproven' } })
      return json(route, {})
    })
    await page.goto(`${base}/capture/kas-profile-picker.html?theme=${s.theme}&chrome=${s.chrome}`, { timeout: 240000, waitUntil: 'domcontentloaded' })
    try {
      if (s.flow === 'change') {
        await page.getByTestId('kiro-profile-change').click({ timeout: 20000 })
        await page.getByTestId('kiro-profile-change-dialog').waitFor()
        if (s.listing === 'one') {
          await page.getByText(process.env.BEFORE ? 'nothing to change' : 'In use').first().waitFor()
        } else if (s.listing === 'none') {
          await page.getByTestId('kiro-profile-change-error').waitFor()
        } else {
          await page.getByRole('radio', { name: 'Acme Frankfurt' }).click()
        }
      } else {
        await page.getByRole('button', { name: 'Continue with Google' }).waitFor({ timeout: 120000 })
        if (s.flow === 'org') {
          await page.getByRole('button', { name: 'Work account — sign in with my work email' }).click()
          await page.getByTestId('kas-login-org-form').getByRole('button', { name: 'Continue' }).click()
        } else {
          await page.getByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }).click()
          await page.getByTestId('kas-login-sso-form').waitFor()
          await page.getByTestId('kas-login-sso-form').getByRole('textbox').first().fill('https://acme.awsapps.com/start')
          await page.getByTestId('kas-login-sso-form').getByRole('button', { name: 'Continue' }).click()
        }
        await page.getByText(s.ready, { exact: false }).first().waitFor({ timeout: 30000 })
      }
    } catch (e) {
      await page.screenshot({ path: `${out}/debug-${s.shot}.png` })
      console.log('page errors:', errors.join(' | '))
      throw e
    }
    await page.waitForTimeout(800)
    await page.screenshot({ path: `${out}/${s.shot}.png`, animations: 'disabled' })
    console.log(`${s.shot}: captured${errors.length ? ` (page errors: ${errors.join(' | ')})` : ''}`)
    await page.close()
  }
} finally {
  await browser.close()
}

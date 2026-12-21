/**
 * Screenshot harness for #56529: an MCP server row whose Crew-held sign-in the
 * provider refused, on Capabilities > Connections > MCP Servers, and the MCP
 * sign-in preview's hint on Settings > Developer > Feature Previews.
 *
 * Serves the REAL built SPA (website/dist) and answers /api/** from the shared
 * stub map, with `agent.acp_backend` set to `kas` and the MCP list answering
 * the scene:
 *   needs-auth  a refused Crew-held row (Sign-in required) next to a working one
 *   online      a refused Crew-held row that answers an anonymous handshake, a
 *               row whose anonymous tools/list answered HTTP 401, and an Online
 *               row; the refused row's tip is opened
 *   settings    the MCP sign-in preview row with its hint opened
 *
 * Usage: node scripts/capture-56529-mcp-refused-row.mjs [outDir] [prefix]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { KIROCREW_CONFIG_FIXTURE, json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/56529-mcp-refused-row'
const PREFIX = process.argv[3] || 'after'

const CONFIG = {
  ...KIROCREW_CONFIG_FIXTURE,
  agent: { ...KIROCREW_CONFIG_FIXTURE.agent, acp_backend: 'kas' },
}

const remote = (name, overrides) => ({
  name,
  command: '',
  url: `https://${name}.example.com/mcp`,
  source: 'mcp.json',
  enabled: true,
  tools: [],
  ownerSignIn: true,
  ...overrides,
})

const SCENES = {
  'needs-auth': [
    remote('acme-mcp', {
      status: 'needs_auth', authChallenge: true, authGrantPresent: true, authCrewHeld: true, authGrantRefused: true,
    }),
    remote('docs-mcp', { status: 'needs_auth', authChallenge: true, authGrantPresent: true, authCrewHeld: true }),
  ],
  online: [
    remote('acme-mcp', { status: 'ok', tools: ['search', 'fetch'], authCrewHeld: true, authGrantRefused: true }),
    remote('tickets-mcp', {
      status: 'error', error: 'tools/list: HTTP 401', authCrewHeld: true, authGrantRefused: true,
    }),
    remote('wiki-mcp', { status: 'ok', tools: ['search_pages', 'read_page'] }),
  ],
}

mkdirSync(OUT, { recursive: true })

async function main() {
  if (!process.env.SKIP_BUILD) {
    console.log('building dist (SKIP_BUILD=1 to reuse)…')
    execFileSync('npm', ['run', 'build'], { stdio: 'inherit', shell: process.platform === 'win32' })
  }

  const { srv, base } = await serveDist()
  const browser = await chromium.launch({ executablePath: chromiumExecutable() })
  let failed = 0

  for (const scene of ['needs-auth', 'online', 'settings']) {
    for (const theme of ['dark', 'light']) {
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 })
      const page = await context.newPage()
      logPageProblems(page)
      await stubDashboardApi(page, {
        slots: [],
        theme,
        localStorageEntries: { 'mc-onboarded': '1', 'mc-lang': 'en', 'mc-dev-mode': '1' },
        // `return json(...), true` -- the comma marks the request handled.
        extra: async (path, route) => {
          if (path === '/api/theme/boot') return json(route, { mode: theme, theme: '' }), true
          if (path === '/api/config/kirocrew') return json(route, CONFIG), true
          if (path === '/api/mcp' || path === '/api/mcp/probe') return json(route, SCENES[scene] || []), true
          if (path === '/api/acp-backends') return json(route, { backends: [] }), true
          if (path.startsWith('/api/chat/slots/')) {
            return json(route, { running: false, has_more: false, total: 0, queue: [], messages: [] }), true
          }
          return false
        },
      })
      const out = `${OUT}/${PREFIX}-${scene}-${theme}.png`
      try {
        if (scene === 'settings') {
          await page.goto(`${base}/settings/developer/feature-previews`, { waitUntil: 'domcontentloaded' })
          const label = page.getByText('MCP sign-in by Kiro Crew', { exact: true })
          await label.waitFor({ state: 'visible', timeout: 15000 })
          await label.scrollIntoViewIfNeeded()
          const row = label.locator('xpath=ancestor::*[.//*[@data-settings-hint]][1]')
          await row.getByRole('button', { name: 'More information' }).click()
          await page.getByText(/can use MCP servers that Kiro Crew signs in to/).last().waitFor({ timeout: 10000 })
        } else {
          await page.goto(`${base}/capabilities?tab=mcp&view=mcp-servers`, { waitUntil: 'domcontentloaded' })
          await page.getByText('acme-mcp').first().waitFor({ state: 'visible', timeout: 15000 })
          const rowFor = name => page.getByRole('row').filter({ hasText: name })
          await rowFor('acme-mcp').scrollIntoViewIfNeeded()
          await page.mouse.wheel(0, 500)
          const again = await page.getByRole('button', { name: 'Sign in again', exact: true }).count()
          const want = scene === 'online' ? 2 : 1
          if (again !== want) {
            failed++
            console.error(`FAIL ${out}: expected ${want} Sign in again, got ${again}`)
          }
          if (scene === 'online') {
            await rowFor('acme-mcp').getByRole('button', { name: 'More information' }).first().click()
            await page.getByText(/this row will then read Online/).last().waitFor({ timeout: 10000 })
          }
        }
        await page.waitForTimeout(300)
        await page.screenshot({ path: out })
        console.log('wrote', out)
      } catch (e) {
        failed++
        console.error(`FAIL ${out}: ${e}`)
      }
      await context.close()
    }
  }

  await browser.close()
  srv.close()
  process.exit(failed ? 1 : 0)
}

main().catch(err => { console.error(err); process.exit(1) })

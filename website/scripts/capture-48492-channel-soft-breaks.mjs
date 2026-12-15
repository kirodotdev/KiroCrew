/**
 * Screenshot harness for #48492: a Channels message written one item per line
 * keeps its lines in the channel timeline and the thread panel.
 *
 * Serves the REAL built SPA (website/dist) and answers /api/** from the shared
 * fixture router, with one channel whose messages are written one item per
 * line: one by the person, one by an agent with a thread reply.
 *
 * Builds the SPA first unless SKIP_BUILD=1: serve-dist serves whatever is on
 * disk, so a stale dist yields an "after" image identical to before.
 *
 * Usage: node scripts/capture-48492-channel-soft-breaks.mjs [outDir] [prefix]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { installApiFixtures, logPageFailures } from './lib/api-fixtures.mjs'

const OUT = process.argv[2] || '../temp-screenshots/48492-channel-soft-breaks'
const PREFIX = process.argv[3] || 'after'

mkdirSync(OUT, { recursive: true })

const T0 = 1_800_000_000
const channel = {
  id: 'ch1',
  topic: 'Investigate gamma deployment failure',
  members: {
    a1: { id: 'a1', role: 'Logs', agent_name: 'kirocrew-worker', state: 'listening', listen_mode: 'all', approval_policy: 'writes' },
  },
  messages: [
    { id: 'm1', from_id: 'human', from_role: 'You', msg_type: 'broadcast', timestamp: T0, content: 'Please do these in order:\nCheck the deploy logs\nFind the first error\nPost the failing line here' },
    { id: 'm2', from_id: 'a1', from_role: 'Logs', msg_type: 'progress', timestamp: T0 + 60, reply_count: 1, content: 'Done. What I found:\nThe deploy started at 09:12\nThe health check failed at 09:14\nThe service rolled back at 09:15' },
    { id: 'm3', from_id: 'a1', from_role: 'Logs', msg_type: 'progress', timestamp: T0 + 90, thread_id: 'm2', reply_to: 'm2', content: 'Failing line:\nGET /health 503\nupstream timed out after 30s' },
  ],
}

async function main() {
  if (!process.env.SKIP_BUILD) {
    console.log('building dist (SKIP_BUILD=1 to reuse)…')
    execFileSync('npm', ['run', 'build'], { stdio: 'inherit', shell: process.platform === 'win32' })
  }
  const { srv, base } = await serveDist()
  const browser = await chromium.launch({ executablePath: chromiumExecutable() })
  const context = await browser.newContext({ viewport: { width: 1300, height: 800 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await installApiFixtures(page, {
    '/api/channels': { channels: [channel] },
    '/api/channels/presets': { presets: [] },
    '/api/channels/ch1': channel,
  })
  // The rail's starred Bots read this path, which the /api fixture router does not answer.
  await page.route('**/v1/crew/owner/bots', route => route.fulfill({ json: { members: [] } }))
  logPageFailures(page)
  await page.addInitScript(() => {
    localStorage.setItem('mc-theme', 'dark')
    localStorage.setItem('mc-onboarded', '1')
    localStorage.setItem('mc-lang', 'en')
  })
  await page.goto(`${base}/channels`, { waitUntil: 'domcontentloaded' })
  await page.getByText('Check the deploy logs', { exact: false }).first().waitFor({ state: 'visible', timeout: 15000 })
  await page.screenshot({ path: `${OUT}/${PREFIX}-timeline.png` })
  console.log('wrote', `${OUT}/${PREFIX}-timeline.png`)
  await page.getByRole('button', { name: /1 repl/i }).first().click()
  await page.getByText('upstream timed out', { exact: false }).last().waitFor({ state: 'visible', timeout: 15000 })
  await page.screenshot({ path: `${OUT}/${PREFIX}-thread.png` })
  console.log('wrote', `${OUT}/${PREFIX}-thread.png`)
  await context.close()
  await browser.close()
  srv.close()
}

main().catch(err => { console.error(err); process.exit(1) })

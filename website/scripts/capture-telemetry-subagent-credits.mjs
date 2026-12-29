/**
 * Screenshot evidence for the sub-agent part of the Telemetry page's Spend tab.
 *
 * Each session's row gains a Sub-agents column beside its Credits, and the
 * window's figures gain a Sub-agents tile beside its credit total. A part
 * nothing measured reads "Not reported", never 0.
 *
 * Runs the REAL built SPA (website/dist) behind the shared `serveDist` server,
 * with `stubDashboardApi` answering the app shell and one route override
 * carrying the telemetry payload. The payload is a FIXTURE, not measured data.
 * The "before" frames send it without `credits_subagents`, which is what the
 * gateway sends today; the "after" frames add the field.
 *
 * Frames:
 *   01-before-spend      Spend tab without the field: no tile, no column
 *   02-after-spend       Spend tab with the field: the Sub-agents tile
 *   03-after-table       the session table opened: the Sub-agents column, one
 *                        row "Not reported"
 *
 * Usage: node scripts/capture-telemetry-subagent-credits.mjs
 *        OUT=<dir> overrides the output directory.
 */
import { mkdirSync } from 'node:fs'

import { chromium } from 'playwright'

import { serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.env.OUT || '/tmp/shots/telemetry-subagent-credits'
mkdirSync(OUT, { recursive: true })

const row = (name, credits, turns, share_pct) => ({
  name,
  credits,
  turns,
  per_turn: Math.round((credits / turns) * 10) / 10,
  share_pct,
})

const session = (over) => ({
  category: 'dashboard',
  channel: 'dashboard',
  peak_pct: 48,
  span_days: 2,
  first_ts: 1785445181,
  growth_pct_per_turn: null,
  turns_to_compaction: null,
  ...over,
})

const payload = (withParts) => {
  const part = (v) => (withParts ? { credits_subagents: v } : {})
  return {
    enabled: true,
    window_days: 7,
    shard_count: 4,
    metrics_dir: '/var/lib/kirocrew/metrics',
    startup: null,
    turn: null,
    other: [],
    context: null,
    cost: {
      window_days: 7,
      credits: 640,
      ...part(1820),
      turns: 96,
      per_turn: 6.7,
      prior_credits: 510,
      prior_turns: 80,
      prior_per_turn: 6.4,
      delta_pct: 25,
      priciest: { credits: 42, slot: 'chat-41-1785445181', ts: '2026-12-02T09:14:02Z' },
      by_model: [row('claude-opus-5', 640, 96, 100)],
      by_channel: [row('dashboard', 640, 96, 100)],
      by_category: [row('dashboard', 640, 96, 100)],
      context_bands: [],
      conversations: [
        session({ slot: 'chat-41-1785445181', title: 'Fix the flaky test batch', credits: 410, turns: 52, ...part(1820) }),
        session({ slot: 'chat-42-1785446181', title: 'Release notes draft', credits: 230, turns: 44, ...part(null) }),
      ],
      conversation_count: 2,
      navigable_category: 'dashboard',
    },
  }
}

async function main() {
  const { srv, base } = await serveDist()
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1560, height: 1100 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  logPageProblems(page)
  await page.routeWebSocket(/\/api\/ws/, () => {})
  await stubDashboardApi(page)
  let withParts = false
  await page.route('**/api/telemetry/startup', route => json(route, payload(withParts)))

  const shot = async name => {
    await page.screenshot({ path: `${OUT}/${name}.png` })
    process.stdout.write(`wrote ${OUT}/${name}.png\n`)
  }
  const open = async () => {
    await page.goto(base + '/developer?tab=telemetry', { waitUntil: 'domcontentloaded' })
    await page.getByText('Release notes draft').first().waitFor()
  }

  await open()
  await shot('01-before-spend')

  withParts = true
  await open()
  await page.getByText('credits over whole sessions, not in the total').waitFor()
  await shot('02-after-spend')

  await page.getByRole('button', { name: /full table/i }).first().click()
  await page.getByRole('columnheader', { name: /Sub-agents/ }).waitFor()
  await page.getByRole('columnheader', { name: /Sub-agents/ }).scrollIntoViewIfNeeded()
  await shot('03-after-table')

  await browser.close()
  srv.close()
}

main().catch(err => {
  process.stderr.write(`${err}\n`)
  process.exit(1)
})

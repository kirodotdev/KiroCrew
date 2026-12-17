/**
 * Screenshot harness for the roles, names and permission lines on Settings →
 * Messaging Channels → Slack → Share Slack access.
 *
 * Runs the REAL built SPA behind `serveDist` and answers every /api/** call from
 * fixtures through `stubDashboardApi`. No gateway, no Slack. Every person is made up.
 *
 * `SHOT=after` (the default) takes five shots of this tree's build: the list with a
 * member and a guest and their lines, the confirm that making someone a member
 * opens, a refused name, a list that does not load whole, and the read-only remote
 * view. `SHOT=before` takes the list as a build without roles draws it: the same
 * people, answered as that gateway answers (no role, name or lines). Point
 * `SHARED_ROLES_DIST` at that build's `dist`.
 *
 * Usage: [SHOT=before SHARED_ROLES_DIST=<dist>] node scripts/capture-slack-shared-roles.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

import { json } from './lib/boot-api.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '/tmp/slack-shared-roles-shots'
const BEFORE = process.env.SHOT === 'before'
mkdirSync(OUT, { recursive: true })

const slackConfig = {
  connected: true, connect_error: '', configured: true, read_only: false,
  bot_token_set: true, app_token_set: true, bot_token_preview: 'xoxb-••••', app_token_preview: 'xapp-••••',
  owner_id: 'U0OWNER001', command: 'kirocrew', allowed_enterprise_ids: [],
  reactions_enabled: true, show_thinking: true, session_folder: '', auto_link_sessions: false,
  agent_sessions: false, code_channels: false,
  code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null },
}

const listed = [
  { user_id: 'U0ANA00001', name: '', confirmed: true, reason: 'listed' },
  { user_id: 'U0SAM00002', name: '', confirmed: true, reason: 'listed' },
  { user_id: 'U0LEE00003', name: '', confirmed: true, reason: 'listed' },
]
const limits = { name: 80, person_lines: 5, person_chars: 500, everyone_lines: 5, everyone_chars: 400 }
const withRoles = [
  { ...listed[0], role: 'member', stored_name: 'Ana', lines: [], lines_ok: true },
  {
    ...listed[1], role: 'guest', stored_name: 'Sam (docs)', lines_ok: true,
    lines: ['may ask for PRs in the docs repo', 'may ask to rerun a failed docs build'],
  },
  { ...listed[2], role: 'guest', stored_name: '', lines: [], lines_ok: true },
]
const everyone = { lines: ['may ask questions about the code'], ok: true }

const { srv, base } = await serveDist(process.env.SHARED_ROLES_DIST || undefined)
const browser = await chromium.launch()

// `opts.put`: the answer to a role or name change, as [status, body].
async function loadPanel(shared, opts = {}) {
  const context = await browser.newContext({ viewport: { width: 1400, height: 1000 }, deviceScaleFactor: 2, serviceWorkers: 'block' })
  const page = await context.newPage()
  const extra = async (path, route) => {
    if (path === '/api/slack/config') { await json(route, slackConfig); return true }
    if (path.startsWith('/api/slack/shared-access/users/') && opts.put) {
      await json(route, opts.put[1], opts.put[0]); return true
    }
    if (path === '/api/slack/shared-access') { await json(route, shared); return true }
    if (path === '/api/slack/manifest/status') { await json(route, {}); return true }
    if (path === '/api/governance/channels') {
      await json(route, { slack: true, discord: true, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true })
      return true
    }
    return false
  }
  await stubDashboardApi(page, { extra })
  await page.goto(`${base}/settings?tab=channels&channel=slack`, { waitUntil: 'domcontentloaded' })
  const section = page.getByTestId('slack-shared-access')
  await section.waitFor({ timeout: 15000 })
  await section.scrollIntoViewIfNeeded()
  await page.waitForTimeout(800)
  return { page, section }
}

async function shotOf(locator, name) {
  await locator.screenshot({ path: `${OUT}/${name}.png` })
  console.log('wrote', `${OUT}/${name}.png`)
}

try {
  if (BEFORE) {
    const before = await loadPanel({ enabled: true, verify_with_slack: false, users: listed, read_only: false })
    await shotOf(before.section, 'before-people-list')
  } else {
    const after = { enabled: true, verify_with_slack: false, users: withRoles, read_only: false, everyone, limits }
    const list = await loadPanel(after)
    await shotOf(list.section, 'after-1-people-list')

    await list.page.getByRole('combobox', { name: 'Role for Sam (docs)' }).selectOption('member')
    const dialog = list.page.getByRole('dialog')
    await dialog.waitFor({ timeout: 5000 })
    await list.page.waitForTimeout(500)
    await shotOf(dialog, 'after-2-member-confirm')

    const refused = await loadPanel(after, { put: [400, { error: 'that name cannot be stored', code: 'invalid_name' }] })
    const name = refused.page.getByRole('textbox', { name: 'Name for U0LEE00003' })
    await name.fill('everyone')
    await name.press('Enter')
    const notice = refused.page.getByText(/^Use one line of up to/)
    await notice.waitFor({ timeout: 5000 })
    await notice.scrollIntoViewIfNeeded()
    // The notice fades in.
    await refused.page.waitForTimeout(800)
    await shotOf(refused.section, 'after-3-name-refused')

    const over = await loadPanel({
      ...after,
      users: [withRoles[0], { ...withRoles[1], lines: [], lines_ok: false }, withRoles[2]],
    })
    await shotOf(over.section, 'after-4-list-over-its-limit')

    const remote = await loadPanel({ ...after, read_only: true })
    await shotOf(remote.section, 'after-5-read-only-remote')
  }
} finally {
  await browser.close()
  srv.close()
}

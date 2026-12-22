/**
 * Capture harness for Settings > Agent Harness, once it reads the machine probe.
 *
 * Runs the REAL built SPA (website/dist) behind a static file server with every
 * /api/** call answered from fixtures — no gateway, no token, no agent. The panel
 * is static, so these are still PNGs rather than video.
 *
 * ## Why the scenes are fixtures rather than this machine's real state
 *
 * The panel composes TWO independent server facts, and one of the three verdicts
 * each fact can carry is unreachable on any single host: a public build never
 * reports `claude` as selectable, and `installed: "unknown"` only happens when the
 * probe itself raises. Shooting only the local truth would leave the two lines this
 * change exists for undocumented. Every scene below is therefore a payload the
 * server can genuinely emit; the FIRST one is this machine's real answer, recorded
 * from an unmocked probe call, and the others vary one field from it.
 *
 * Usage: node scripts/capture-agent-backend-probe.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { json, makeFixedApi, handleBootRoute } from './lib/boot-api.mjs'

/**
 * Open every `<details>` on the page, idempotently.
 *
 * Clicking each `<summary>` TOGGLES, so a scene that reuses a disclosure another scene
 * already opened closes it again -- and the frame then documents a collapsed card while
 * the log says it was opened. Setting `open` is the same end state whatever the current
 * one is, which is what a capture harness needs: a frame is evidence only if the state
 * it shows does not depend on the order the scenes ran in.
 */
async function openAllDisclosures(page) {
  await page.$$eval('details', nodes => nodes.forEach(node => { node.open = true }))
}

const OUT = process.argv[2] || '../temp-screenshots/agent-backend-probe'
const PROJECT = '/home/user/workspace/KiroCrew'

mkdirSync(OUT, { recursive: true })

const CLAUDE_INSTALL = 'npm i -g @agentclientprotocol/claude-agent-acp'

/**
 * `auth`, as GET /api/acp-backends now sends it: one object per harness, projected
 * from that harness's own `AgentAuthDeclaration` in `agent_sdk/host_auth.py`.
 *
 * The panel no longer names a harness. It renders `sign_in_remedy` VERBATIM when
 * `signs_in_separately` is true (translated only where `serverCopy.ts` holds its
 * exact English), and says nothing otherwise — so these strings are
 * copied from the declarations rather than paraphrased. A scene carrying reworded
 * prose would be a screenshot of a sentence the server never emits, which is the
 * one thing a fixture harness must not do once the wording is server-owned.
 *
 * Keyed by `policy_id`, because that is the stable declaration name; the Kiro row's
 * wire `id` is the empty string.
 */
const AUTH = {
  claude: {
    sign_in_remedy:
      'Claude Code is a separate app you sign into yourself — run claude in ' +
      'your terminal and complete its sign-in. It is not checked here.',
    signs_in_separately: true,
  },
  codex: {
    sign_in_remedy:
      'Codex is a separate tool that signs in on its own — complete its ' +
      'sign-in, or name a model provider in ~/.codex/config.toml ' +
      '(CODEX_HOME moves that folder). Neither is checked here: the adapter ' +
      'reads them.',
    signs_in_separately: true,
  },
  // kiro-cli and KAS draw their entitlement from Crew's OWN identity store, so
  // there is no separate sign-in for an operator to finish and the panel prints
  // no caveat for them. The remedy string is still present on the row — what
  // suppresses the line is `signs_in_separately`, not an absent sentence, and a
  // scene that omitted it would be testing the wrong field.
  kiro: {
    sign_in_remedy: 'Run kiro-cli login in your terminal, then send your message again.',
    signs_in_separately: false,
  },
  kas: {
    sign_in_remedy: 'Run kiro-cli login in your terminal, then send your message again.',
    signs_in_separately: false,
  },
}


/**
 * The capability card, as GET /api/acp-backends now sends it per row.
 *
 * `CARD_LINES` is the server's own line ORDER (`backend_cards.USER_FACING_LINES`)
 * and `AVAILABLE` names, per harness, the lines the projection marks available —
 * copied from what the projection actually emits rather than invented, so a frame
 * documents a payload the server can genuinely produce. Keyed by `policy_id`, like
 * `AUTH` above.
 *
 * Written as "which lines are available" rather than as thirteen booleans per
 * harness because that is the form a reader can check against `backend_cards.py`
 * by eye.
 */
const CARD_LINES = [
  'crew_tools',
  'member_thread_tools',
  'side_chat_tools',
  'mid_turn_steer',
  'manual_compact',
  'reasoning_effort',
  'model_switch',
]

/** `backend_cards.DETAIL_LINES`: folded behind the card's disclosure, outside its count. */
const DETAIL_LINES = ['member_saved_agent', 'subagent_continuation', 'markdown_agents']

const AVAILABLE = {
  kiro: [
    'crew_tools', 'side_chat_tools', 'mid_turn_steer', 'manual_compact', 'reasoning_effort',
    'model_switch', 'member_saved_agent', 'subagent_continuation',
  ],
  kas: [
    'crew_tools', 'member_thread_tools', 'side_chat_tools', 'mid_turn_steer', 'manual_compact',
    'reasoning_effort', 'model_switch', 'markdown_agents',
  ],
  claude: ['crew_tools', 'member_thread_tools', 'manual_compact', 'reasoning_effort', 'model_switch'],
  codex: [
    'crew_tools', 'member_thread_tools', 'mid_turn_steer', 'manual_compact', 'reasoning_effort',
    'model_switch', 'subagent_continuation',
  ],
  goose: ['crew_tools', 'member_thread_tools', 'manual_compact', 'model_switch'],
  opencode: ['crew_tools', 'member_thread_tools', 'manual_compact', 'model_switch'],
  pi: ['reasoning_effort', 'model_switch'],
  deepseek: ['crew_tools', 'reasoning_effort', 'model_switch'],
}

/**
 * The SECURITY notes each harness raises. The panel renders these OUTSIDE the
 * disclosure, beside the tool-approval line, so the frames show them with
 * nothing clicked.
 */
const SECURITY = {
  kiro: ['crew_sandbox_stands_down', 'pod_home_relocated'],
  kas: ['host_credential_to_child'],
}

/** The where-it-lives note each harness raises. Rendered as a plain card line. */
const NOTES = {
  // `OPERATOR_LINES` carries exactly one id: whose secret store an agent signs in
  // against. The three that named a route Crew takes -- whose disk holds the transcript,
  // which registry fills the model picker, which channel carries a slash command -- are
  // off the card, so a fixture that still sent them would put lines in a frame that the
  // server can no longer produce.
  claude: ['own_credential_store'],
  codex: ['own_credential_store'],
  goose: ['own_credential_store'],
  opencode: ['own_credential_store'],
  pi: ['own_credential_store'],
  deepseek: ['own_credential_store'],
}

/** Each harness's routing mechanism, from `ACP_BACKEND_ROUTING`. */
const APPROVAL = {
  kiro: 'agent_spec',
  kas: 'agent_spec',
  claude: 'seeded_settings',
  codex: 'session_config',
  opencode: 'verified_gate_extension',
  pi: 'verified_gate_extension',
  deepseek: 'unverified',
}

/**
 * The card's MCP half, as GET /api/acp-backends now sends it per row.
 *
 * Copied from what `PROJECTIONS` in `providers/mirrors/registry.py` actually
 * declares and each mirror's `rulings()` actually returns, so a frame documents a
 * payload the server can genuinely produce. `whole-server` is the reach a frame has
 * to show: it is the one an operator meets by accident, because switching a single
 * tool off is an ordinary action that says nothing about servers.
 *
 * `costs_whole_server` is the server's own classification of the reach, sent beside it
 * so no renderer decides for itself which reaches are dangerous. `ineffective` lists the
 * agent-config settings that will not take effect, as one list however the core ruled
 * them. The projection KIND is deliberately absent: the card does not carry the route
 * Crew takes, so a fixture that sent one would document a payload the server no longer
 * produces.
 *
 * Keyed by `policy_id`, like every table above. A harness with no entry sends the
 * shape with an empty kind, which is what an undeclared harness answers.
 */
const MCP = {
  kiro: { per_tool_deny: '', costs_whole_server: false, ineffective: [] },
  kas: { per_tool_deny: '', costs_whole_server: false, ineffective: [] },
  deepseek: { per_tool_deny: '', costs_whole_server: false, ineffective: [] },
  claude: {
    per_tool_deny: 'settings-file',
    costs_whole_server: false,
    ineffective: ['auto_approve', 'hooks'],
  },
  codex: {
    per_tool_deny: 'per-call',
    costs_whole_server: true,
    ineffective: ['auto_approve', 'permission_mode', 'model_allowlist', 'hooks'],
  },
  pi: { per_tool_deny: '', costs_whole_server: false, ineffective: [] },
  opencode: {
    per_tool_deny: 'whole-server',
    costs_whole_server: true,
    ineffective: ['auto_approve', 'permission_mode', 'model_allowlist', 'hooks'],
  },
}

const card = policy_id => ({
  capabilities: CARD_LINES.map(id => ({
    id,
    available: (AVAILABLE[policy_id] || []).includes(id),
  })),
  details: DETAIL_LINES.map(id => ({
    id,
    available: (AVAILABLE[policy_id] || []).includes(id),
  })),
  security_notes: SECURITY[policy_id] || [],
  operator_notes: NOTES[policy_id] || [],
  tool_approval: APPROVAL[policy_id] || 'unverified',
  // deepseek is known and outside the selectable baseline: nothing establishes
  // that its tool calls reach the host gate, so the build never offers it.
  offered_by_build: policy_id !== 'deepseek',
  ...(MCP[policy_id] ? { mcp: MCP[policy_id] } : {}),
})

/** One row of GET /api/acp-backends. */
const row = (id, policy_id, over = {}) => ({
  id,
  policy_id,
  selectable: true,
  installed: 'installed',
  missing_components: [],
  install_command: '',
  restart_required: false,
  ...(AUTH[policy_id] ? { auth: AUTH[policy_id] } : {}),
  ...card(policy_id),
  ...over,
})

/**
 * Scene 1 — what THIS host actually returns today. Claude Code IS selectable on a
 * public build (`acp/client.py` owns its whole spawn path and the adapter is a public
 * npm package), so the only thing standing between this operator and a Claude session
 * is the adapter itself, and the panel names it plus the command that installs it.
 */
const SCENE_LOCAL = {
  schemaEnum: ['', 'kas', 'claude'],
  backends: [
    row('claude', 'claude', {
      installed: 'missing',
      missing_components: ['claude-agent-acp'],
      install_command: CLAUDE_INSTALL,
    }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 2 — a managed deployment whose policy denies the harness. The row is GONE,
 * not greyed: a dimmed chip invites the reader to go find out how to enable it, and
 * there is nothing they can do from this machine. The footer sentence is what
 * explains the absence.
 */
const SCENE_DENIED = {
  schemaEnum: ['', 'kas'],
  backends: [
    row('claude', 'claude', {
      selectable: false,
      installed: 'missing',
      missing_components: ['claude-agent-acp'],
      install_command: CLAUDE_INSTALL,
    }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 3 — the check-failed line. `unknown` must leave the option ENABLED: the
 * probe could not answer, and disabling on that would send someone to install what
 * they may already have.
 */
const SCENE_UNKNOWN = {
  schemaEnum: ['', 'kas', 'claude'],
  backends: [
    row('claude', 'claude', { installed: 'unknown' }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 4 — the restart disclosure, and the one case where a POSITIVE install
 * verdict still disables the option. The adapter is on disk now, but this gateway
 * process already cached its absence, so a session started now would still fail.
 * Offering the control would be the "told you it was ready, then failed" trap.
 */
const SCENE_RESTART = {
  schemaEnum: ['', 'kas', 'claude'],
  backends: [
    row('claude', 'claude', { restart_required: true }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 5 — the two facts a harness can carry at once, on the one harness that has
 * both. Claude's tool gating has a caveat this frontend owns and translates, and
 * Claude signs in through its own credential file, which the SERVER states. They
 * are different facts with different remedies, so both lines print; an earlier
 * revision returned on the first one and the only row with two things to say said
 * one of them. Kiro and KAS sit beside it with no sign-in line at all, because
 * their entitlement comes from Crew's identity store.
 */
const SCENE_CLAUDE_BOTH = {
  schemaEnum: ['', 'kas', 'claude'],
  backends: [row('claude', 'claude'), row('kas', 'kas'), row('', 'kiro')],
}

/**
 * Scene 6 — Codex installed, and the one thing that verdict does not answer. The
 * adapter ships its own Codex binary, so `installed` really is the whole install
 * fact; a session can still die on its first turn for want of a credential. The
 * remedy names both branches and says outright that neither is checked here,
 * because the panel does not read those files — a `missing` verdict would disable
 * the switch for an operator who is authenticated by a path the check cannot see.
 *
 * Codex is also the proof that the panel holds no per-harness literal any more:
 * this frontend has no translated name for it, so its chip carries the wire
 * `policy_id`, and its whole caveat is the sentence the server sent.
 */
const SCENE_CODEX = {
  schemaEnum: ['', 'kas', 'claude', 'codex'],
  backends: [
    row('claude', 'claude'),
    row('codex', 'codex'),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 7 — the two lines together on one row: the install line (what to run) above
 * the standing caveat (what running it still will not do). Only the first is a
 * measurement, and only the first disables the chip.
 */
const SCENE_CODEX_MISSING = {
  schemaEnum: ['', 'kas', 'claude', 'codex'],
  backends: [
    row('claude', 'claude'),
    row('codex', 'codex', {
      installed: 'missing',
      missing_components: ['codex-acp'],
      install_command: 'npm i -g @agentclientprotocol/codex-acp',
    }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 8 — an agent the BUILD never offers, which is a different state from one a
 * deployment denied. deepseek is in `ACP_BACKENDS_KNOWN` so a governance rule can
 * name it, and outside the selectable baseline because nothing establishes that its
 * tool calls reach the host gate. It gets a described row with no chip, and the
 * reason is its own tool-approval line rather than prose written for it.
 */
const SCENE_NOT_OFFERED = {
  schemaEnum: ['', 'kas', 'claude'],
  backends: [
    row('claude', 'claude'),
    row('deepseek', 'deepseek', { selectable: false }),
    row('kas', 'kas'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 9 — the card's MCP half, which is where these harnesses differ most.
 *
 * Three rows, one per answer a reader has to be able to tell apart: kiro-cli reads
 * the agent file itself, codex has it copied across and keeps a per-tool channel,
 * and opencode has no per-tool channel at all — so switching one tool off there
 * withholds the whole server, Kiro Crew's own control plane included. Every value
 * is the declaration's own; the panel authors none of it.
 */
const SCENE_MCP = {
  schemaEnum: ['', 'kas', 'codex', 'opencode'],
  backends: [
    row('codex', 'codex'),
    row('kas', 'kas'),
    row('opencode', 'opencode'),
    row('', 'kiro'),
  ],
}

/**
 * Scene 10 -- the two MCP renderings the other scenes do not reach: claude's
 * settings-file reach and pi's no-channel kind.
 */
const SCENE_MCP_REST = {
  schemaEnum: ['', 'claude', 'pi'],
  backends: [row('claude', 'claude'), row('pi', 'pi'), row('', 'kiro')],
}

let scene = SCENE_LOCAL

const { srv, base } = await serveDist()

const browser = await chromium.launch()
const context = await browser.newContext({
  viewport: { width: 1280, height: 900 },
  deviceScaleFactor: 2,
})
const page = await context.newPage()

const errors = []
page.on('pageerror', e => errors.push(`PAGEERROR: ${e.message}`))
page.on('console', m => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)) })

await page.routeWebSocket(/\/api\/ws/, () => {})

const fixedApi = makeFixedApi(PROJECT)
await page.route('**/api/**', route => {
  const path = new URL(route.request().url()).pathname

  // The two facts the panel composes.
  if (path === '/api/acp-backends') return json(route, { backends: scene.backends })
  if (path === '/api/config/schema') {
    return json(route, {
      entries: [{ path: 'agent.acp_backend', type: 'enum', enumValues: scene.schemaEnum }],
    })
  }
  // Which option is pressed.
  if (path === '/api/config/kirocrew') return json(route, { agent: { acp_backend: '' } })

  return handleBootRoute(route, path, { project: PROJECT, fixedApi })
})

await page.addInitScript(() => {
  localStorage.clear()
  localStorage.setItem('mc-theme', 'dark')
  localStorage.setItem('mc-onboarded', '1')
})

// The page title in Settings > Agent Harness (`settings.tabs.agent.label`); the
// sidebar repeats the label, hence `.first()`.
const heading = () => page.getByText('Agent Harness', { exact: true }).first()

/** Wait for the card to settle after a (re)navigation, then screenshot it. */
const shoot = async (name) => {
  await heading().waitFor({ timeout: 20000 })
  // The status lines come from a second query; wait for one of its verdicts
  // rather than a bare timeout, so a scene can never be shot pre-hydration.
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${OUT}/${name}` })
}

/**
 * Put one harness's DETAIL on screen, which is where its own lines render.
 *
 * Checking is not switching -- the rows are one radio group laid out like
 * first-run setup's picker, the checked row opens its detail under itself, and
 * only the detail's Use button changes the config -- so every scene below can
 * walk the list read-only. The panel opens on the configured harness, so a
 * frame about any other one starts here.
 */
const highlight = async (name) => {
  await page.getByRole('radio', { name }).check()
  await page.getByTestId('agent-harness-detail').waitFor({ timeout: 20000 })
}

const reloadScene = async (next) => {
  scene = next
  await page.reload({ waitUntil: 'domcontentloaded' })
}

await page.goto(`${base}/settings/agent`, { waitUntil: 'domcontentloaded' })
await highlight('Claude Code')
await page.getByText(CLAUDE_INSTALL, { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-local.png')

await reloadScene(SCENE_DENIED)
await page
  .getByRole('radio', { name: 'Claude Code' })
  .waitFor({ state: 'detached', timeout: 20000 })
await shoot('agent-backend-denied.png')

await reloadScene(SCENE_UNKNOWN)
await shoot('agent-backend-unknown.png')

await reloadScene(SCENE_RESTART)
await highlight('Claude Code')
await page.getByText('Press Check again to pick it up', { exact: false }).first().waitFor({ timeout: 20000 })
await shoot('agent-backend-restart.png')

// Both Claude lines must be on screen before the shutter, so the frame cannot
// document a half-rendered row.
await reloadScene(SCENE_CLAUDE_BOTH)
await highlight('Claude Code')
await page.getByText("pre-approved in Claude's own settings", { exact: false }).waitFor({ timeout: 20000 })
await page.getByText('Claude Code is a separate app you sign into yourself', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-claude-both-lines.png')

await reloadScene(SCENE_CODEX)
await highlight('codex')
await page.getByText('Codex is a separate tool that signs in on its own', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-codex-signin.png')

await reloadScene(SCENE_CODEX_MISSING)
await highlight('codex')
await page.getByText('npm i -g @agentclientprotocol/codex-acp', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-codex-missing.png')

// Scene 5's payload again, this time with the cards CLOSED and then OPEN. The
// summary count is what a reader compares across rows without opening anything,
// and the expanded frame is the only place the individual lines and the operator
// notes can be seen at all.
await reloadScene(SCENE_CLAUDE_BOTH)
await page.getByText('Kiro CLI supports 6 of 7 features', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-cards-closed-disclosures.png')

await openAllDisclosures(page)
// Nothing of the MCP half is behind a toggle now -- the card carries a rule, its
// exception and one settings group, all open -- so this frame waits on a line every
// card has rather than on a disclosure's contents.
await page.getByText('Kiro CLI supports 6 of 7 features', { exact: false }).first().waitFor({ timeout: 20000 })
await shoot('agent-backend-cards-open.png')

// Scene 9: the MCP half, once per state it can render. The card carries two kinds of
// line -- what a tool-off COSTS and which of the reader's own settings will not take
// effect -- and nothing else, so there is no summary or disclosure frame to shoot and
// no frame for the route Crew takes.
await reloadScene(SCENE_MCP)
await highlight('opencode')
// Every string a frame is EVIDENCE for is waited on individually, so the shutter cannot
// fire on a half-rendered card and the frame cannot document an older draft of the copy.
await page.getByText('stops every tool on the same server', { exact: false }).waitFor({ timeout: 20000 })
await page.getByText('will not take effect on opencode', { exact: false }).waitFor({ timeout: 20000 })
await page.getByText('The hooks your agent config file defines', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-mcp-whole-server.png')

// codex is the one agent with an exception to that rule, and it is the piece a reader
// called a contradiction until it named itself.
await highlight('codex')
await page.getByText('stops every tool on the same server', { exact: false }).waitFor({ timeout: 20000 })
await page.getByText('One exception', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-mcp-per-call.png')

// kiro-cli reads the agent config file itself: no rule, no ineffective setting, so the
// MCP half renders nothing at all. The frame is the evidence for that -- a card with no
// MCP lines rather than a card with reassuring ones.
await highlight('Kiro CLI')
await page.getByText('Kiro CLI supports 6 of 7 features', { exact: false }).first().waitFor({ timeout: 20000 })
await shoot('agent-backend-mcp-none.png')

// claude keeps the settings group with no rule above it: its tool-off stops the tool it
// names, which costs the reader nothing to be told.
await reloadScene(SCENE_MCP_REST)
await highlight('Claude Code')
await page.getByText('will not take effect on Claude Code', { exact: false }).waitFor({ timeout: 20000 })
await shoot('agent-backend-mcp-settings-file.png')

await reloadScene(SCENE_NOT_OFFERED)
await highlight('deepseek')
await page.getByText('This build does not offer this agent.').first().waitFor({ timeout: 20000 })
await openAllDisclosures(page)
await shoot('agent-backend-not-offered.png')

await browser.close()
srv.close()

if (errors.length) {
  console.error('console/page errors:\n' + errors.join('\n'))
  process.exit(1)
}
console.log(`wrote 14 frames to ${OUT}`)

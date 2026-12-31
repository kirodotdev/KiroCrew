/**
 * Shared /api/** fixture stub for the screenshot harnesses in this folder.
 *
 * Every harness runs the REAL built SPA gateway-free, which means every harness
 * needs the same ~25 endpoint stubs just to get the dashboard to boot: the
 * prerequisite gate, theme/branding, auth, status, notifications. Only the
 * folders and slots differ per harness, so keeping the boot fixtures here means
 * one copy instead of one per capture script (jscpd flags the duplication, and
 * more importantly a new endpoint added to the boot path had to be patched into
 * every script by hand).
 *
 * `extra` lets a harness override or add a route without forking the whole map:
 * it is consulted FIRST, and returning a truthy value from a handler marks the
 * request handled.
 */

import { sendSlotList, shortList } from './short-list.mjs'

/** Fulfil a Playwright route with a JSON body. */
export const json = (route, body, status = 200) => route.fulfill({
  status, contentType: 'application/json', body: JSON.stringify(body),
})

/**
 * The `/api/config/kirocrew` body, matching `KiroCrewCfg` in
 * `website/src/pages/overview/KiroCrewCfgTab.tsx`.
 *
 * Named ahead of the catch-all because that tab does
 * `Object.entries(cfg.agents)` on mount. Under the catch-all's `{}`,
 * `cfg.agents` is `undefined`, `Object.entries(undefined)` throws, the app-shell
 * error boundary catches it, and the WHOLE PAGE renders blank — while the
 * harness still exits 0 and still writes a PNG. That failure mode fails toward
 * a false pass: a PR can cite a screenshot of an error boundary as evidence.
 *
 * Exported so a harness that needs a variation can spread it rather than
 * hand-rolling the shape again. Eighteen harnesses had already done exactly
 * that, and they had drifted — several spelled a workspace's directory `path`
 * where the component reads `dir`, so those rows rendered blank in the
 * screenshots that were supposed to prove them.
 */
export const KIROCREW_CONFIG_FIXTURE = {
  agents: {
    kirocrew: { kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default' },
  },
  default_agent: 'kirocrew',
  workspaces: { default: { dir: '~/.kiro/crew/workspace' } },
  default_workspace: 'default',
  memory_stores: {
    default: { description: 'Default store', embedding_provider: '' },
  },
  default_memory_store: 'default',
  agent: {
    default_agent: 'kirocrew', provider: 'acp', model: 'auto',
    approval_mode: 'interactive', sandbox: 'auto',
    max_subagents: 3, subagent_auto_max: 16,
    tool_search: true,
    max_channels: 8, max_channel_agents: 4,
  },
  session: { timeout_secs: 1800, pool_size: 2, pool_agent: 'kirocrew', pool_ttl_secs: 600 },
  memory: { embedding_provider: 'local' },
  auto_update: true,
}

/**
 * The same config with `agent.acp_backend` set to `kiro`, for a harness that
 * photographs the Kiro credit surface (the top-bar credit pill and the Kiro
 * Account modal). Unset, the backend resolves to the default harness, which is
 * not kiro, and there a failed or empty usage read hides the pill and closes
 * the modal, so those frames never render.
 */
export const KIRO_BACKEND_CONFIG_FIXTURE = {
  ...KIROCREW_CONFIG_FIXTURE,
  agent: { ...KIROCREW_CONFIG_FIXTURE.agent, acp_backend: 'kiro' },
}

/**
 * The `GET /api/kas-bundle` body, matching `KasBundleStatus` in
 * `website/src/api/client/onboarding.ts`: the route off and nothing installed.
 *
 * Named ahead of the catch-all because the KAS engine card on Settings >
 * Developer > Feature Previews reads `status.progress.total` on render. Under
 * the guessed `{}` that throws, and the section's error boundary drops the card,
 * so a capture of that tab would show a page without it.
 */
export const KAS_BUNDLE_STATUS_FIXTURE = {
  enabled: false,
  pinned_version: '0.66.33',
  runs_version: '0.66.33',
  installed: null,
  installing: false,
  progress: { done: 0, total: 0 },
  error: '',
}

/** The `/api/agent/config` body — the per-agent MCP view. */
export const AGENT_CONFIG_FIXTURE = { name: 'kirocrew', mcpServers: {} }

/**
 * The `/api/knowledge/stats` body, matching `get_stats` in
 * `src/kiro_crew/dashboard/handlers/knowledge.py`.
 *
 * Named ahead of the catch-all for the same reason as KIROCREW_CONFIG_FIXTURE,
 * but with a failure mode that is intermittent rather than fatal. `stats` does
 * not match `objectish`, so the guess is `[]` — and `[]` is TRUTHY, so the
 * knowledge page's `{stats && (…)}` stats bar renders, with every
 * `{stats.items}` resolving to `undefined`. React prints nothing for those, so
 * the bar appears carrying only its labels.
 *
 * That makes the surface's rendered text depend on whether the query has
 * resolved when a scanner reads the DOM: before it resolves `stats` is
 * `undefined` and the bar is absent; after, it is present with several spans.
 * The i18n render gate compares a surface against the same surface on the base
 * branch, so a surface that renders two different ways reports a difference
 * that neither branch's diff contains — a red gate on a PR that never touched
 * the page.
 *
 * Widening `objectish` to match `stats` would NOT fix it: `{}` is truthy too,
 * so the bar would still render with `undefined` counts. The shape has to be
 * real, which is what makes this a fixture rather than a regex change.
 *
 * The counts are zeros because the rest of this stub serves an empty world —
 * `/api/knowledge/sources` and `/namespaces` both fall through to `[]`. A
 * fixture claiming items here would contradict the sources list on the same
 * page. `embeddings.enabled` is false for the same reason: the backend sets
 * that whenever `knowledge_embedder` is absent, and gateway-free is exactly
 * that case.
 */
export const KNOWLEDGE_STATS_FIXTURE = {
  items: 0,
  entities: 0,
  relations: 0,
  sources: 0,
  embeddings: { enabled: false },
}

/** A new chat's row in the shape the gateway lists and creates slots in. */
function newSlotRow(body, counter) {
  const now = Math.floor(Date.now() / 1000)
  return {
    key: body.name || `chat-${counter}-${now}`,
    title: body.title || '',
    running: false,
    last_message: '',
    messages: 0,
    agent: body.agent || 'kirocrew',
    memory_mode: body.memory_mode || 'persistent',
    project: body.project || '',
    modified: now,
    source_links: [],
    source_links_total: 0,
  }
}

/** Whether an unmapped path should be guessed as an object rather than a list. */
const objectish = path =>
  /(config|tips|voice|autonudge|branding|status|usage-summary)/.test(path)

/**
 * Install the gateway-free API stub on a page.
 *
 * @param {import('playwright').Page} page
 * @param {{
 *   folders?: unknown[],
 *   slots?: unknown[],
 *   theme?: string,
 *   botName?: string,
 *   preserveStorage?: boolean,
 *   localStorageEntries?: Record<string, string>,
 *   extra?: (path: string, route: import('playwright').Route) => unknown,
 *   onWebSocket?: (ws: import('playwright').WebSocketRoute) => unknown,
 *   announced?: Set<string>,
 * }} opts
 */
export async function stubDashboardApi(page, opts = {}) {
  const {
    folders = [],
    slots = [],
    theme = 'dark',
    preserveStorage = false,
    // Extra localStorage seeds applied INSIDE this stub's own init script,
    // after its clear. Playwright does not define the evaluation order of
    // separately registered init scripts, so a harness that seeds storage via
    // its own addInitScript races the clear below — pass the entries here
    // instead.
    localStorageEntries = null,
    // The backend's own default (`api_branding`: `cfg.dashboard.bot_name or
    // "Kiro Crew"`). It must stay TWO WORDS: the nav brand row accents the last
    // word only, and the composer placeholder interpolates the whole name — so
    // a single-word "Kiro" here silently produced screenshots with no "CREW"
    // and a "Message Kiro…" composer, in every harness in this folder.
    botName = 'Kiro Crew',
    extra = null,
    // Receives the dashboard's mocked websocket, so a harness can push frames
    // to the page. The socket never reaches a server either way.
    onWebSocket = () => {},
    // The unmapped paths already reported. Per install by default, so a long
    // harness reports each one once rather than once per poll of the same
    // endpoint; a harness that installs on many pages passes one set to all.
    announced = new Set(),
  } = opts

  // Chats the page created, so each create gets its own key.
  let createdSlots = 0

  // Swallow the dashboard's websocket so it does not retry-storm with no gateway.
  await page.routeWebSocket(/\/api\/ws/, ws => {
    sendSlotList(ws, slots, folders)
    return onWebSocket(ws)
  })

  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname

    if (extra && (await extra(path, route))) return

    if (path === '/api/kiro-prerequisite') {
      return json(route, {
        platform: 'darwin', installed: true, authenticated: true, ready: true,
        initial_setup_complete: true, can_auto_install: false, can_login: false,
        repair_required: false, docs_url: '', setup_allowed: false,
        operation: { kind: '', status: 'idle', message: '', detail: '', url: '', error: '' },
      })
    }
    if (path === '/api/chat/folders') return json(route, folders)
    // The gateway answers a create with the new chat's own row, key included
    // (`api_chat_slot_create`), never with the list: closing a page's last chat
    // opens a new one, and a keyless answer crashes the sidebar.
    if (path === '/api/chat/slots' && route.request().method() === 'POST') {
      createdSlots += 1
      return json(route, newSlotRow(route.request().postDataJSON() ?? {}, createdSlots))
    }
    if (path === '/api/chat/slots') return json(route, slots)
    if (path === '/api/chat/short-list') return json(route, shortList(slots, folders))
    // The gateway answers `{ pins: [...] }`. The catch-all's `[]` left
    // `res.pins` undefined, so the pins query never held data and every
    // transcript row re-rendered on each page render, which no real install does.
    if (path === '/api/chat/pins') return json(route, { pins: [] })
    if (path.startsWith('/api/instances')) return json(route, { instances: [], active: '' })
    if (path === '/api/status') {
      return json(route, { sessions: slots.length, crons: 0, lessons: 0, uptime: 120, version: '0.5.0' })
    }
    if (path === '/api/notifications') return json(route, { notifications: [], unread: 0 })
    if (path === '/api/auth/me') return json(route, { user: 'owner', app: '' })
    if (path === '/api/themes') return json(route, { themes: [], installed: [] })
    if (path === '/api/theme/boot') return json(route, { mode: theme, theme: '' })
    // Mirrors `api_branding` exactly, avatar included. Returning '' let the
    // frontend fall back to its own '/logo.png' default, which is the same URL —
    // but being explicit keeps the fixture readable as "what the server sends".
    if (path === '/api/dashboard/branding') return json(route, { bot_name: botName, avatar: '/logo.png' })
    if (path === '/api/recent-projects') return json(route, { dirs: [] })
    if (path === '/api/dashboard/config') {
      return json(route, {
        restore_sessions: false, restore_window_minutes: 30,
        merge_queued_messages: false, widget_density: 'more',
        // The gateway's default answer for `capabilities.social_share`; a
        // capture that wants the pinned-off state overrides this route.
        social_share_enabled: true,
      })
    }
    if (path === '/api/agents' || path === '/api/chat/agents') {
      // Object, not a bare array: every reader (useAgents, KiroCrewAgentsPage,
      // AgentTemplateDetail) takes the roster off `d.agents` and the default off
      // `d.default_agent`. An array left both undefined, so the roster was empty
      // and every configured default rendered as an orphan "(not installed)".
      // `workspace` / `memory_store` carry the record defaults the handler
      // serializes (`KiroCrewAgentConfig`), not blanks: the agents page counts
      // them to decide which crews SHARE a workspace or store, and an absent key
      // renders the row's Workspace and Memory cells empty.
      const row = { kiro_agent: '', workspace: 'default', memory_store: 'default' }
      return json(route, {
        agents: [{ name: 'kirocrew', source: 'builtin', ...row }, { name: 'oncall', source: 'aim', ...row }],
        default_agent: 'kirocrew',
      })
    }
    // The crewmates roster, as an owner with no crewmates gets it. The
    // catch-all's `[]` carries no `members` list, so the roster read would fail
    // in every stubbed page, and a failed roster read re-reads every 30s
    // (`refetchWhileFailed`): the render bench would measure a gateway that is
    // down in every idle window. A capture that needs crewmates, or a failing
    // read, answers this path in its own `extra`.
    if (path === '/api/members') return json(route, { members: [] })
    // Named BEFORE the catch-all: both paths match its `config` test, and the
    // `{}` it would return blanks the whole Developer > Config surface (see
    // KIROCREW_CONFIG_FIXTURE for why).
    if (path === '/api/config/kirocrew') return json(route, KIROCREW_CONFIG_FIXTURE)
    if (path === '/api/agent/config') return json(route, AGENT_CONFIG_FIXTURE)
    if (path === '/api/kas-bundle') return json(route, KAS_BUNDLE_STATUS_FIXTURE)
    if (path === '/api/knowledge/stats') return json(route, KNOWLEDGE_STATS_FIXTURE)
    // An empty store's memory graph, in the shapes the server answers: a guessed `[]`
    // reaches the graph's page reader as a list with no `nodes` and shows a raw error.
    if (path === '/api/memory/graph/overview') return json(route, { status: 'ready', layout: '0.0', clusters: [], totals: {}, revision: '0' })
    if (path === '/api/memory/graph/nodes') return json(route, { status: 'ready', layout: '0.0', nodes: [], cursor: null })
    // Endpoints not worth naming individually: anything object-shaped gets {},
    // everything else gets []. Guessing wrong only costs an empty panel — in
    // the cases where it does not, the endpoint belongs above this line.
    //
    // Announced once per path per run. The fixture gap this catch-all produced
    // for /api/config/kirocrew was silent AND fatal, and a harness author with
    // no reason to suspect the stub had nothing to go on: the page just came
    // back blank. A guess is a reasonable default, but it should say so, so the
    // NEXT unmapped endpoint is discoverable rather than mysterious.
    if (!announced.has(path)) {
      announced.add(path)
      console.log(`STUB: no fixture for ${path} — guessing ${objectish(path) ? '{}' : '[]'}`)
    }
    return json(route, objectish(path) ? {} : [])
  })

  // The Crew API (`/v1/...`). The roster reads the Owner route
  // `/v1/crew/owner/bots` first, so it gets the `/api/members` body. Left
  // unrouted, a path here reaches the static server's index.html fallback: the
  // read fails to parse and retries, the failed read the note above describes.
  // A `/v1/` path with no fixture is therefore answered 404, which the browser
  // logs as a console error, so a harness that fails on those names the gap.
  await page.route('**/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (!path.startsWith('/v1/')) return route.fallback()
    if (extra && (await extra(path, route))) return
    if (path === '/v1/crew/owner/bots') {
      // A harness with its own roster answers `/api/members` in `extra`; the
      // Owner route serves the same body, so that answer is this route's too.
      if (extra && (await extra('/api/members', route))) return
      return json(route, { members: [] })
    }
    console.log(`STUB: no fixture for ${path} — answering 404`)
    return json(route, { error: { type: 'not_found_error', code: 'not_found', message: `no stub fixture for ${path}` } }, 404)
  })

  await page.addInitScript(([themeMode, keepStorage, entries]) => {
    if (!keepStorage) localStorage.clear()
    localStorage.setItem('mc-theme', themeMode)
    localStorage.setItem('mc-onboarded', '1')
    // The year-in-review banner floats over the top of every page until it is
    // seen (pages/wrapped/WrappedBanner.tsx; year in wrappedData.ts).
    localStorage.setItem('kirocrew.wrapped.seen', '2026')
    for (const [k, v] of Object.entries(entries || {})) localStorage.setItem(k, v)
  }, [theme, preserveStorage, localStorageEntries])
}

/** Surface page errors + console errors on stdout so a broken capture is obvious. */
export function logPageProblems(page) {
  page.on('pageerror', err => console.log('PAGEERROR:', String(err).slice(0, 300)))
  page.on('console', msg => {
    if (msg.type() === 'error') console.log('CONSOLE:', msg.text().slice(0, 300))
  })
}

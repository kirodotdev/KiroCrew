import type { QueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { parsePlanLimits } from '../../api/planLimits'
import modelTokensRaw from '../../model_tokens.json'
import { markModelsDegraded, markModelsAuthRequired, markModelsCold, modelHealthKey } from '../modelListHealth'
import { isPricedMultiplier } from '../modelList'
import { i18nT } from '../../i18n/t'
import type {
  ProviderAdapter,
  ProviderCapabilities,
  ProviderLabels,
  AgentBinding,
  NormalizedUsage,
  NormalizedProviderHook,
  NormalizedUnsentHook,
  RejectedHooksDir,
  NormalizedPlugin,
  ModelInfo,
  PermissionMode,
} from '../types'
import type { ChatSlot } from '../../types'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

const MODEL_TOKENS: Record<string, number> = Object.fromEntries(
  Object.entries(modelTokensRaw).filter(([k]) => !k.startsWith('_')) as [string, number][]
)

// Windows learned from GET /api/models, whose rows carry the backend's
// centrally-resolved `context_window` (kiro `--list-models` cache > static
// registry > supplementary map > [1m] heuristic) wherever a source knows it.
// That resolver knows every model kiro actually serves; the bundled static map
// above is a 21-entry snapshot that does NOT (claude-opus-5, gpt-5.6-sol, glm-5,
// kimi-k3, grok-4.3, …). This is the window the composer's context meter shows
// between a model switch and the first live usage_update. Keyed by the same
// model id the picker sends and slot.model stores.
const LIVE_WINDOWS: Record<string, number> = {}

/** Record an authoritative per-model window so the window lookup no longer
 *  depends on the bundled snapshot. Non-positive values are ignored: a row that
 *  reports no window must not overwrite a previously-learned good one, and it
 *  must not record the caller's own default as if the backend had said it. */
function learnWindow(name: string, window: number): void {
  if (name && Number.isFinite(window) && window > 0) LIVE_WINDOWS[name] = window
}

/** Narrow view of GET /api/config/kirocrew — only the fields the composer needs
 *  to resolve what a new session will actually run on. */
interface KirocrewAgentConfig {
  agent?: { model?: string; reasoning_effort?: string; acp_backend?: string; kas_bundle?: boolean }
}

// Persist the last SUCCESSFUL live /api/models list so a transient backend
// failure (a creds/token hiccup, or a cold `--list-models` spawn exceeding the
// gateway's timeout → 503) degrades to the real, last-known-good list instead
// of collapsing to auto-only. The cached ids came from the backend, so they are
// valid ACP model ids — unlike the canonical registry keys (fable-5-1m, …)
// which the ACP CLI rejects (-32603). A TTL bounds staleness: entitlements /
// available models can change while the backend is unreachable, so a very old
// cache could still offer a model the CLI no longer accepts (a residual, now
// time-boxed, -32603 window). Versioned key so a shape change invalidates.
const MODELS_CACHE_KEY = 'kc.acp.models.v1'
const MODELS_CACHE_TTL_MS = 24 * 60 * 60 * 1000 // 24h — bound stale-model exposure

interface CachedModels {
  ts: number
  models: ModelInfo[]
  /** The signed-in account the list was fetched for (`noteKiroAccount`), when known. */
  account?: string
  /** The harness route the list was fetched under (`modelsRoute`), when known. */
  route?: string
}

/** The route the configured list answers for: the harness (`agent.acp_backend`)
 *  and the engine (`agent.kas_bundle`) as the config says, raw, so any change
 *  to either is a different route. Null when the config was not read. */
function modelsRoute(config: unknown): string | null {
  if (!config || typeof config !== 'object') return null
  const agent = (config as KirocrewAgentConfig).agent
  return `${agent?.acp_backend ?? ''}|${agent?.kas_bundle ?? ''}`
}

/** The route this page's config names; null until the config is read. */
let pageRoute: string | null = null
/** The route this browser's config last named, so a reload can show that
 *  route's saved list before its own config read answers. */
const ROUTE_KEY = 'kc.acp.route.v1'

function seenRoute(): string | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage.getItem(ROUTE_KEY)
  } catch {
    return null
  }
}
/** Whether this page saved a list before it knew its route: the list is then
 *  stamped with the first route the config names. */
let savedBeforeRoute = false
/** Whether the route changed on this page after it was first learned. */
let routeMoved = false

// The opaque tag of the signed-in Kiro account, as `/api/sessions/usage` last
// reported it. A `kiro-cli login` to another account happens outside the
// dashboard, so this is the only way the browser learns of it; the last-good list
// above is served only for the account it was fetched for.
const ACCOUNT_KEY = 'kc.acp.account.v1'
/** The tag this page last saw, kept apart from the one storage shares across tabs. */
let pageAccount: string | null = null
/** Whether this page fetched the configured list before its first tag arrived: that
 *  answer may be for an account the first tag already replaced. */
let fetchedBeforeTag = false
/** Test seam: a page that has learned no route and no account yet, as at load. */
function __resetPageRouteAndAccountForTests(): void {
  pageRoute = null
  savedBeforeRoute = false
  routeMoved = false
  pageAccount = null
  fetchedBeforeTag = false
}
registerModuleStateReset(__resetPageRouteAndAccountForTests)

function seenAccount(): string | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage.getItem(ACCOUNT_KEY)
  } catch {
    return null
  }
}

function readCacheEntry(): CachedModels | null {
  try {
    if (typeof localStorage === 'undefined') return null
    const raw = localStorage.getItem(MODELS_CACHE_KEY)
    return raw ? (JSON.parse(raw) as CachedModels) : null
  } catch {
    return null
  }
}

/** Read the last-good live model list from localStorage, or null if absent,
 *  expired (older than the TTL), or unusable. Fully guarded: SSR (no
 *  localStorage), disabled storage, quota, and corrupt JSON all degrade to null
 *  so the caller falls through to auto-only. */
function readCachedModels(route: string | null = pageRoute): ModelInfo[] | null {
  try {
    const parsed = readCacheEntry()
    if (!parsed || typeof parsed.ts !== 'number' || !Array.isArray(parsed.models)) return null
    // Another account's list is never this account's fallback.
    if ((parsed.account ?? null) !== seenAccount()) return null
    // Nor is another harness's or engine's, once the page knows its own. A list
    // saved before lists carried a route stays the failure fallback it was.
    if (route !== null && parsed.route !== undefined && parsed.route !== route) return null
    const age = Date.now() - parsed.ts
    // Reject a stale cache AND a future timestamp: a cache written while the
    // clock was ahead yields a negative age after the clock is corrected, which
    // would otherwise slip past a `> TTL` check and be served indefinitely.
    if (age < 0 || age > MODELS_CACHE_TTL_MS) return null
    const clean = parsed.models.filter(
      (m): m is ModelInfo =>
        !!m && typeof m.name === 'string' && m.name.length > 0
    )
    return clean.length > 0 ? clean : null
  } catch {
    return null
  }
}

/** Seed `LIVE_WINDOWS` from the persisted list at module load so a cold start
 *  (first paint, before /api/models resolves) already resolves the real window
 *  for the slot's current model. The cached rows carry whatever
 *  `fetchAvailableModels` stored: the reported window, else the bundled
 *  snapshot's, else none. A seeded window lasts until the first live answer
 *  names its id: a list an earlier build saved can carry a guessed window. */
const SEEDED_WINDOWS = new Set<string>()
const savedAtLoad = readCachedModels()
for (const m of savedAtLoad ?? []) {
  learnWindow(m.name, m.contextWindow ?? 0)
  SEEDED_WINDOWS.add(m.name)
}
// The pickers show the saved list until the first answer (`savedAvailableModels`).
// It is not this load's answer, so it cannot say a pin is gone: it reads as
// unconfirmed, as a cold answer does, until the adapter's first live success
// clears the flag.
if (savedAtLoad) markModelsCold(modelHealthKey('acp'), true)

/** Drop the last-good list. Called when `agent.acp_backend` changes: until the
 *  page has read its config (`noteModelsConfig`) the failure path cannot tell
 *  one route's list from another's, so after a switch it still holds the
 *  PREVIOUS backend's ids. If the new backend's first `/api/models` then fails (a cold
 *  `--list-models` spawn past the gateway timeout is the common case), the
 *  degraded path would serve that list and the picker would offer ids the new
 *  backend rejects. Dropping it makes the degraded answer auto-only, which every
 *  backend accepts, until the first live success rewrites the cache. */
export function clearCachedModels(): void {
  try {
    if (typeof localStorage === 'undefined') return
    localStorage.removeItem(MODELS_CACHE_KEY)
  } catch {
    /* storage disabled — nothing to drop */
  }
}

/** Persist a live model list with a timestamp. Best-effort — storage errors
 *  (quota, disabled, SSR) are swallowed so caching never breaks the picker. */
function writeCachedModels(models: ModelInfo[], account: string | null, route: string | null): void {
  try {
    if (typeof localStorage === 'undefined') return
    // The account moved while this list was in flight: it may be the old one's.
    if (account !== seenAccount()) return
    // So did the route (a harness or engine switch): the list is the old route's.
    if (route !== null && route !== pageRoute) return
    // Sent before the page knew its route, and the route has moved since: the
    // list may be either route's, so it is not saved.
    if (route === null && routeMoved) return
    // Otherwise it answered for the route the page has learned since, if any.
    const stamp = route ?? pageRoute
    const payload: CachedModels = {
      ts: Date.now(),
      models,
      ...(account ? { account } : {}),
      ...(stamp !== null ? { route: stamp } : {}),
    }
    localStorage.setItem(MODELS_CACHE_KEY, JSON.stringify(payload))
    savedBeforeRoute = stamp === null
  } catch {
    /* quota exceeded / storage disabled — non-fatal */
  }
}

/** Record the route the page's config names (see `modelsRoute`). A list this
 *  page saved before it knew any route answered for the first route it learns,
 *  so it is stamped with that one; an unstamped list from an earlier page is
 *  never shown up front, since nothing says which route it came from.
 *  shortcut: a switch made in another tab or the CLI between this page's first
 *  model read and its first config read is not seen, so that one list can be
 *  stamped with the new route; the next live answer replaces it. */
function noteModelsConfig(config: unknown): void {
  const route = modelsRoute(config)
  if (route === null) return
  const first = pageRoute === null
  if (!first && route !== pageRoute) routeMoved = true
  pageRoute = route
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(ROUTE_KEY, route)
  } catch {
    /* storage disabled — the next load waits for its config read */
  }
  if (!first || !savedBeforeRoute) return
  savedBeforeRoute = false
  try {
    const entry = readCacheEntry()
    if (entry && entry.route === undefined) {
      localStorage.setItem(MODELS_CACHE_KEY, JSON.stringify({ ...entry, route }))
    }
  } catch {
    /* storage disabled — nothing to stamp */
  }
}

/** After a saved harness or engine switch: re-read the config, record its route
 *  at once (so the next load shows the new route's saved list, not the old
 *  one's, even when no picker is mounted here), then re-read the model list. */
export async function rereadModelsAfterSwitch(qc: QueryClient): Promise<void> {
  // The old route's list leaves the screen at once, the query and the saved
  // copy both: nothing may offer it while the config is re-read. The answer
  // this reset fetches, and any read already in flight, is not saved: the
  // route reads as unknown and moved until the config names the new one. The
  // reset below fetches the one that is.
  clearCachedModels()
  pageRoute = null
  routeMoved = true
  void qc.resetQueries({ queryKey: ['available-models'] })
  await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
  try {
    noteModelsConfig(await qc.fetchQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() }))
  } catch {
    /* config unread: the next load waits for its own config read */
  }
  await qc.resetQueries({ queryKey: ['available-models'] })
}

/** Record the signed-in account tag `/api/sessions/usage` reports. Returns true
 *  when the model list on screen may be another account's (the tag changed, or
 *  the last-good list was fetched for another account); the last-good list is
 *  then already dropped, and the caller refetches. An absent tag (an older
 *  gateway, an unreadable store) changes nothing. */
export function noteKiroAccount(account: unknown): boolean {
  if (typeof account !== 'string' || account === '') return false
  // Compared with what THIS page last saw: another tab may already have written
  // the new tag to storage and dropped the list, and this page must still learn
  // that its own in-memory list is the old account's. Storage stands in only
  // before this page has seen any tag (a reload after a switch).
  const firstOnPage = pageAccount === null
  const seen = pageAccount ?? seenAccount()
  pageAccount = account
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(ACCOUNT_KEY, account)
  } catch {
    /* storage disabled — the check below still runs */
  }
  const cached = readCacheEntry()
  const foreignCache = cached !== null && cached.account !== account
  if (foreignCache) clearCachedModels()
  // The first tag this page sees cannot say whether a list it fetched before is this
  // account's (another tab may have handled a switch meanwhile), so that list is re-read.
  const unknownBefore = firstOnPage && fetchedBeforeTag
  fetchedBeforeTag = false
  return (seen !== null && seen !== account) || foreignCache || unknownBefore
}

/** Raw daily-usage entry from /api/usage/kiro. */
interface RawDailyHistory {
  date: string
  sessions: number
  messages: number
  tool_calls: number
  credits?: number
  cost_usd?: number
}

/** Raw provider-hook entry from /api/kiro-hooks. */
interface RawHookEntry {
  command: string
  matcher?: string
  source?: string
}

/** Raw `unsent` entry from /api/kiro-hooks: a validated `agent.kiro_hooks`
 *  document left out of the kiro-cli spec. */
interface RawUnsentHook {
  name?: string
  trigger?: string
  matcher?: string
  action_type?: string
  command?: string
  reason?: string
}

/** Raw plugin (agent/skill/mcp) entry from /api/capability/*. */
interface RawPlugin {
  name: string
  package?: string
  server_id?: string
  version?: string
}

/** Raw model entry from /api/models. */
interface RawModel {
  model_name: string
  /** The backend's own human label for the model (advertised by the harness for
   *  an advertised-selection backend). Optional: a gateway predating the field
   *  omits it, and the render site falls back to `model_name`. */
  display_name?: string
  description?: string
  /** Backend-resolved context window. Two spellings because the endpoint has two
   *  branches: the kiro path returns `kiro-cli --list-models` rows verbatim
   *  (`context_window_tokens`), the claude_code path enriches its merged rows via
   *  the central resolver (`context_window`). Both are authoritative and cover
   *  models the bundled static map has never heard of. Optional so a gateway
   *  predating either field still works (we fall back to the map). */
  context_window?: number
  context_window_tokens?: number
  /** Relative credit cost of a turn on this model, Auto = 1.0. Optional: a
   *  gateway/kiro-cli predating the field simply omits it, and we render no
   *  badge rather than inventing a price (see ModelInfo.rateMultiplier). */
  rate_multiplier?: number
  /** Set on the one `auto` row of a cold answer: no session has recorded this
   *  account's list yet (`models_kas_bundle._cold_response`). */
  cold?: boolean
  /** The account hid this model from its Kiro model picker; the row stays listed
   *  (`models_kas_bundle._picker_row`). */
  hidden_by_account?: boolean
  /** `false` on an id the wake judge's model pin refuses at save
   *  (`core_config_schema.judge_pin_takes`); absent on every other row. */
  judge_pinnable?: boolean
}

/** The window a /api/models row reports, or 0 when it reports none. */
function rowWindow(m: RawModel): number {
  for (const v of [m.context_window, m.context_window_tokens]) {
    if (typeof v === 'number' && Number.isFinite(v) && v > 0) return v
  }
  return 0
}

/** The credit multiplier a /api/models row reports, or undefined when it
 *  reports none (or reports something that is not a price — see
 *  isPricedMultiplier). */
function rowMultiplier(m: RawModel): number | undefined {
  return isPricedMultiplier(m.rate_multiplier) ? m.rate_multiplier : undefined
}

export class AcpAdapter implements ProviderAdapter {
  readonly id = 'acp' as const
  readonly displayName = 'ACP'

  readonly capabilities: ProviderCapabilities = {
    hooks: true,
    pluginRegistry: true,
    agentTemplates: true,
    usageBilling: true,
    warmPool: true,
    modelResolution: true,
    toolExecution: true,
    subagents: true,
    sandbox: true,
    contextWindow: true,
    modelSwitching: true,
    permissionModes: true,
    sessionResume: true,
    compaction: true,
    // The ACP CLI supports a reasoning-effort control (low|medium|high) on
    // effort-capable models. The per-model capability gate lives in the
    // dashboard (the dropdown only shows when the active session's model is
    // effort-capable).
    reasoningEffort: true,
  }

  readonly labels: ProviderLabels = {
    // Getters, not literals: these are shown inside translated copy, and the
    // adapter is built once, so they must read the language at use time.
    get sessionProcess() { return i18nT('providers.adapters.acp.session_process') },
    processCountLabel: 'acp_cli',
    configFile: 'kirocrew.json',
    get pluginRegistryName() { return i18nT('providers.adapters.acp.plugin_registry_name') },
    get hooksSection() { return i18nT('providers.adapters.acp.hooks_section') },
  }

  resolveAgentTemplate(agent: AgentBinding): string {
    return agent.kiro_agent || agent.name
  }

  async resolveModel(agentName: string, app?: string, kind?: ChatSlot['agent_kind']): Promise<string> {
    // Ask the backend which model a new session on this agent would run on, so
    // the composer shows the real value before a session exists to report one.
    //
    // This deliberately does NOT re-derive the precedence client-side. The
    // chain is four tiers deep (the KiroCrew agent's own model, the bound kiro
    // agent's pin, the global agent.model default, the installed agent file)
    // and a second copy of it here would drift from the backend's: a fresh slot
    // would display the kiro agent file's model while the turn actually ran on
    // the configured default, and the mismatch would only self-correct once the
    // first turn backfilled slot.model from the live session.
    //
    // `agentName` is a KiroCrew agent name (a "crew"), not a kiro agent
    // template — the per-agent default is stored per crew, and several crews can
    // share one template. `app` names the app that owns the session, so the
    // answer includes that app's own model setting as the session start does.
    // `kind` is the namespace the slot was stamped in, which its turn resolves
    // the name in too. An empty `app` or `kind` adds nothing to the request.
    try {
      const d = await api.agentResolvedModel(agentName, app, kind)
      return d?.model || ''
    } catch {
      return ''
    }
  }

  /** KiroCrew's configured default model (Settings → Chat → Default Model).
   *  '' when unset or "auto" — both mean "no explicit default", so callers fall
   *  through to the agent-file model exactly as the backend does. */
  async resolveDefaultModel(): Promise<string> {
    try {
      const c = (await api.kirocrewConfig()) as KirocrewAgentConfig
      const m = c?.agent?.model || ''
      return m === 'auto' ? '' : m
    } catch {
      return ''
    }
  }

  async fetchUsage(): Promise<NormalizedUsage> {
    const data = await api.kiroUsage()
    const s = data?.sessions
    // A 2xx whose body is not the route's contract at all: no `sessions` half
    // (a proxy or a stub answering `[]`, a gateway that never had the route).
    // Reading `s.total_sessions` off that rejects with the engine's own
    // "Cannot read properties of undefined", and the Overview card and the
    // Usage tab render whatever this rejects with verbatim -- an English JS
    // TypeError in place of a message, in every locale. Say what happened
    // instead, in the catalog's words.
    if (!s || typeof s !== 'object' || Array.isArray(s)) {
      throw new Error(i18nT('api.client.unexpected_server_response'))
    }
    // The route answers 200 even when the transcript directory could not be
    // read, because billing is a separate half of the payload. `error` is the
    // server's own message for that failure, and the statistics beside it are
    // a zero SHAPE rather than a measurement -- so reporting the reason is the
    // only honest reading. Raising here puts it on the same channel a non-2xx
    // takes, which the Usage tab already renders verbatim.
    if (s?.error) throw new Error(String(s.error))
    const b = data.billing || {}
    return {
      refreshing: data.refreshing === true,
      sessions: {
        total: s.total_sessions,
        today: { sessions: s.today.sessions, messages: s.today.messages, toolCalls: s.today.tool_calls },
        thisWeek: { sessions: s.this_week.sessions, messages: s.this_week.messages, toolCalls: s.this_week.tool_calls },
        thisMonth: { sessions: s.this_month.sessions, messages: s.this_month.messages, toolCalls: s.this_month.tool_calls },
        avgMsgsPerSession: s.avg_msgs_per_session,
        refusedTranscripts: s.refused_transcripts ?? 0,
        unreadableSessionDirs: s.unreadable_session_dirs ?? 0,
        dailyHistory: (s.daily_history || []).map((d: RawDailyHistory) => ({
          date: d.date,
          sessions: d.sessions,
          messages: d.messages,
          toolCalls: d.tool_calls,
          credits: typeof d.credits === 'number' && Number.isFinite(d.credits) ? d.credits : undefined,
          costUsd: typeof d.cost_usd === 'number' && Number.isFinite(d.cost_usd) ? d.cost_usd : undefined,
        })),
      },
      billing: b.plan ? {
        plan: b.plan,
        used: b.credits_used,
        limit: b.credits_plan,
        unit: 'credits',
        resets: b.resets,
        // The exact share: the badge colours compare it against their 70% and
        // 90% lines, and each display rounds it for itself. Rounding here would
        // show a plan at 99.6% as "100%" in the danger colour with credits left.
        percentUsed: b.credits_plan ? (b.credits_used ?? 0) / b.credits_plan * 100 : undefined,
      } : null,
      ...tokenUsage(data.tokens),
      localDay: typeof data.local_day === 'string' ? data.local_day : undefined,
      planLimits: parsePlanLimits(data),
    }
  }

  async fetchProviderHooks(): Promise<Record<string, NormalizedProviderHook[]>> {
    const data = await api.kiroHooks()
    const hooks = data.hooks || {}
    const result: Record<string, NormalizedProviderHook[]> = {}
    for (const [event, entries] of Object.entries(hooks)) {
      result[event] = (entries as RawHookEntry[]).map(e => ({
        event,
        command: e.command,
        matcher: e.matcher,
        source: e.source,
      }))
    }
    return result
  }

  async fetchUnsentProviderHooks(): Promise<NormalizedUnsentHook[]> {
    const data = await api.kiroHooks()
    // An older gateway sends no `unsent`; that reads as nothing left out.
    const unsent: RawUnsentHook[] = Array.isArray(data.unsent) ? data.unsent : []
    return unsent.map(u => ({
      name: u.name || '',
      trigger: u.trigger || '',
      matcher: u.matcher || '',
      actionType: u.action_type || '',
      command: u.command || '',
      reason: u.reason || '',
    }))
  }

  async fetchRejectedHooksDir(): Promise<RejectedHooksDir | null> {
    const data = await api.kiroHooks()
    // Absent when the folder is used, and from an older gateway.
    const dir = data.rejected_dir as { path?: string; code?: string; reason?: string; read_from?: string } | undefined
    return dir ? { path: dir.path || '', code: dir.code || '', reason: dir.reason || '', readFrom: dir.read_from || '' } : null
  }

  async rescanProviderHooks(): Promise<boolean> {
    const data = await api.rescanKiroHooks()
    return data.agent_spec_rewritten !== false
  }

  async listPlugins(): Promise<NormalizedPlugin[]> {
    const [agents, skills, mcp] = await Promise.all([
      api.capabilityAgentsList().catch(() => []),
      api.capabilitySkillsList().catch(() => []),
      api.capabilityMcpList().catch(() => []),
    ])
    const plugins: NormalizedPlugin[] = []
    for (const a of agents as RawPlugin[]) {
      plugins.push({ id: a.package || a.name, name: a.name, type: 'agent', source: 'package', version: a.version })
    }
    for (const s of skills as RawPlugin[]) {
      plugins.push({ id: s.package || s.name, name: s.name, type: 'skill', source: 'package', version: s.version })
    }
    for (const m of mcp as RawPlugin[]) {
      plugins.push({ id: m.server_id || m.name, name: m.name, type: 'mcp', source: 'package', version: m.version })
    }
    return plugins
  }

  async installPlugin(pkg: string, type: 'agent' | 'skill' | 'mcp') {
    // The edition capability manager owns any version/source resolution — no
    // version_set is sent. Agent packages are installable via install_agent/
    // uninstall_agent; on an edition without a capability manager the backend
    // answers 503 and this surfaces as a normal error.
    if (type === 'skill') return api.capabilitySkillsInstall(pkg)
    if (type === 'mcp') return api.capabilityMcpInstall(pkg)
    return api.capabilityAgentsInstall(pkg)
  }

  async uninstallPlugin(pkg: string, type: 'agent' | 'skill' | 'mcp') {
    if (type === 'skill') return api.capabilitySkillsUninstall(pkg)
    if (type === 'mcp') return api.capabilityMcpUninstall(pkg)
    return api.capabilityAgentsUninstall(pkg)
  }

  async updatePlugins(_type: 'agent' | 'skill' | 'mcp') {
    // No bulk-update route exists.
    return { ok: false as const, error: 'plugin update is not supported' }
  }

  savedAvailableModels(config?: unknown): ModelInfo[] | null {
    // Shown before any answer, so only for one route: the config's once it is
    // read, else the one this browser's config last named. A list saved under
    // another harness or engine never stands in for this one's, and the config
    // answer replaces a guess that turns out wrong.
    const route = config === undefined ? seenRoute() : modelsRoute(config)
    return route !== null && readCacheEntry()?.route === route ? readCachedModels(route) : null
  }

  noteModelsConfig(config: unknown): void {
    noteModelsConfig(config)
  }

  async fetchAvailableModels(backend?: string): Promise<ModelInfo[]> {
    // The last-good cache holds the configured backend's list: another backend's
    // list neither reads it (wrong ids) nor writes it (every other picker reads it).
    const configured = backend === undefined
    const health = modelHealthKey(this.id, backend)
    const account = seenAccount()
    const route = pageRoute
    if (configured && pageAccount === null) fetchedBeforeTag = true
    try {
      const models = await api.models(backend)
      if (!Array.isArray(models) || models.length === 0) {
        // Empty/non-array success: NOT a live list — keep polling, serve the
        // last-good live list if we have one, else auto-only.
        markModelsDegraded(health, true)
        return (configured ? readCachedModels() : null) ?? this._defaultModels()
      }
      const result = models.map((m: RawModel) => {
        // Prefer the backend's resolved window over the bundled snapshot: the
        // gateway reads kiro's own --list-models output, so it is right for
        // models this bundle does not list. Learn only the reported value, so a
        // row with no window cannot clobber one an earlier response reported.
        const reported = rowWindow(m)
        // Only the configured list speaks for a window the saved list seeded.
        if (reported) SEEDED_WINDOWS.delete(m.model_name)
        else if (configured && SEEDED_WINDOWS.delete(m.model_name)) delete LIVE_WINDOWS[m.model_name]
        learnWindow(m.model_name, reported)
        return {
          name: m.model_name,
          // The backend's native label, kept only when it is a REAL name (not
          // the id-fallback the gateway fills in when a harness advertised no
          // name). The auto row keeps its catalog label. The render site falls
          // back to `name` when this is absent.
          displayName:
            m.model_name !== 'auto' && m.display_name && m.display_name !== m.model_name
              ? m.display_name
              : undefined,
          description: m.description || '',
          // No default: this row is persisted and seeds the window lookup above,
          // so a made-up figure would come back as the model's real window.
          contextWindow: reported || MODEL_TOKENS[m.model_name] || undefined,
          rateMultiplier: rowMultiplier(m),
          ...(m.hidden_by_account === true ? { hiddenByAccount: true } : {}),
          ...(m.judge_pinnable === false ? { judgePinnable: false } : {}),
        }
      })
      // The account moved while this was in flight: the list (and its health) may be the
      // old account's, and the request that replaced it owns both.
      if (configured && account !== seenAccount()) return result
      // A cold answer is shown, but it is not this account's list: never the
      // last-good one, and the page keeps reading, with no failure notice.
      const cold = models.some((m: RawModel) => m.cold === true)
      if (configured && !cold) writeCachedModels(result, account, route) // remember this good live list for next hiccup
      markModelsDegraded(health, false)
      markModelsCold(health, cold)
      return result
    } catch (err) {
      // Transient backend failure (503 / network): NOT live — keep polling.
      // Serve the last-good live list if we have one, else auto-only. Never
      // surface canonical registry keys — the ACP CLI rejects them (-32603).
      // Read the refusal code HERE, where the error is formed, so an expired /
      // signed-out kiro-cli login (503 `kiro_prerequisite_required`) can raise
      // the one actionable sign-in banner instead of the generic config-load
      // failure. Any other cause clears the auth flag — only this code means a
      // sign-in wall. Another backend's list does not speak for the configured
      // backend's sign-in, so only the configured list sets the flag.
      markModelsDegraded(health, true, err instanceof Error ? err.message : '')
      if (configured) markModelsAuthRequired(this.id, apiErrorCode(err) === 'kiro_prerequisite_required')
      return (configured ? readCachedModels() : null) ?? this._defaultModels()
    }
  }

  /** Fallback when the backend model list is unavailable (gateway restart /
   *  kiro-cli cold-start timeout / auth race on /api/models). Exposes ONLY the
   *  "auto" sentinel — never the canonical registry keys (opus-4.8-1m,
   *  fable-5-1m, …). Those keys are DISPLAY identifiers the ACP CLI rejects as
   *  model ids: selecting one during the cold-start window writes it verbatim
   *  into slot.model and kiro-cli fails the turn with -32603 "model not
   *  available". "auto" always resolves server-side, so it is the only safe
   *  offering until the real list loads. */
  private _defaultModels(): ModelInfo[] {
    return [{
      name: 'auto',
      description: 'Models chosen by task for optimal usage and consistent quality',
      contextWindow: this.getContextWindow('auto') || undefined,
    }]
  }

  getContextWindow(model: string): number {
    // Learned-from-backend first, bundled snapshot second. 0 when neither knows
    // the model: the composer's meter shows that as an unknown window until the
    // turn's live usage_update reports the served one, never a guessed figure.
    return LIVE_WINDOWS[model] ?? MODEL_TOKENS[model] ?? 0
  }

  getDefaultModel(): string {
    return 'auto'
  }

  getPermissionModes(): PermissionMode[] {
    return [
      { id: 'normal', label: 'Normal', description: 'Ask before each tool execution' },
      { id: 'trust_reads', label: 'Trust Reads', description: 'Auto-approve read operations, ask for writes' },
      { id: 'trust', label: 'Trust All', description: 'Auto-approve all tool calls' },
      { id: 'yolo', label: 'YOLO', description: 'Skip all approval prompts (dangerous)' },
    ]
  }
}

/** One token bucket from `/api/usage/kiro`'s `tokens` (snake_case on the wire). */
interface RawTokenBucket {
  input?: number
  output?: number
  cache_create?: number
  cache_read?: number
  cost_usd?: number
}

/** The `tokens` half of `/api/usage/kiro`: the usage shards' 30-day token history. */
interface RawTokenHistory {
  total_input?: number
  total_output?: number
  cache_creation?: number
  cache_read?: number
  total?: number
  cost_usd?: number
  daily_history?: (RawTokenBucket & {
    date: string
    models?: Record<string, RawTokenBucket>
    providers?: Record<string, RawTokenBucket>
    provider_models?: Record<string, Record<string, RawTokenBucket>>
  })[]
  providers?: string[]
  models?: string[]
  provider_models?: Record<string, string[]>
}

/** One normalized token bucket, the shape the daily token chart reads. */
type TokenBucket = { input: number; output: number; cacheCreate: number; cacheRead: number; costUsd: number }

function tokenBucket(v: RawTokenBucket): TokenBucket {
  return {
    input: v.input ?? 0,
    output: v.output ?? 0,
    cacheCreate: v.cache_create ?? 0,
    cacheRead: v.cache_read ?? 0,
    costUsd: v.cost_usd ?? 0,
  }
}

function bucketMap(raw: Record<string, RawTokenBucket> | undefined): Record<string, TokenBucket> | undefined {
  return raw ? Object.fromEntries(Object.entries(raw).map(([k, v]) => [k, tokenBucket(v)])) : undefined
}

/**
 * The token card and the daily token chart's fields, from the usage shards'
 * token history. Nothing when the gateway sent none (an older gateway, or no
 * shard in the window), so the page shows neither card.
 */
function tokenUsage(raw: RawTokenHistory | undefined): Pick<
  NormalizedUsage, 'tokens' | 'costUsd' | 'tokenDailyHistory' | 'tokenProviders' | 'tokenModels' | 'tokenProviderModels'
> {
  if (!raw || typeof raw !== 'object' || !Array.isArray(raw.daily_history)) return {}
  return {
    tokens: {
      input: raw.total_input ?? 0,
      output: raw.total_output ?? 0,
      cacheCreation: raw.cache_creation ?? 0,
      cacheRead: raw.cache_read ?? 0,
      total: raw.total ?? 0,
    },
    costUsd: raw.cost_usd,
    tokenDailyHistory: raw.daily_history.map(d => ({
      ...tokenBucket(d),
      date: d.date,
      models: bucketMap(d.models),
      providers: bucketMap(d.providers),
      providerModels: d.provider_models
        ? Object.fromEntries(Object.entries(d.provider_models).map(([p, m]) => [p, bucketMap(m) ?? {}]))
        : undefined,
    })),
    tokenProviders: raw.providers ?? [],
    tokenModels: raw.models ?? [],
    tokenProviderModels: raw.provider_models ?? {},
  }
}

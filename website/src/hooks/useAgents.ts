import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import type { KiroCrewAgent } from '../components/AgentSelector'
import { withMarkdownBlocks } from '../lib/markdownAgents'
import { jsonEqual } from '../utils/structuralEqual'
import { setCrewModeCatalog, withoutConductors } from '../lib/crewMode'
import { useCrewMode } from './usePreviewFlag'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Reads the execution-choice catalog (`GET /api/agents/catalog`): configured
 * members AND installed shared templates, each row tagged `selection_kind`.
 *
 * It is a READ. The hook used to POST `/api/agents/sync` once per mount before
 * listing, and that write enrolled every discovered template as a crew member
 * (config row + member memory) just so the picker could offer it. Opening a chat,
 * the schedule form or the channel page therefore grew the Crew Members roster
 * as a side effect. The catalog lists a template without making it a member, so
 * a picker no longer has to mutate the registry to show what can run.
 *
 * @param sessionKey Chat-slot key whose project scope should apply. Omit on
 *   surfaces with no slot context; project-scoped agents are then excluded.
 * @param projectDir The slot's current project directory. The server resolves
 *   project-scoped agents from it, so it is part of this fetch's identity, not
 *   just an input to it: pointing the SAME slot at a different project changes
 *   the roster without changing `sessionKey`. Omit on surfaces with no slot
 *   context (the roster is then global-only and cannot go stale this way).
 *
 * @returns `choices` — the catalog rows a namespace-aware picker (the chat agent
 *   pop-up) renders, keyed by (selection_kind, name). Unless the gateway's
 *   `dashboard.crewmates_in_agent_picker` config is `true` (read from the shared
 *   `['kirocrewConfig']` query, like `useCrewmateThreadsFlag`), a member row is
 *   withheld when a listed template reaches the same binding (see
 *   `withoutCoveredCrewmates`: the member has no memory of its own, runs a
 *   listed template and has no workspace, pin, label, triggers or description
 *   of its own, and the server reports no other setup of its own); a crewmate
 *   no template covers stays pickable. Being the
 *   default agent earns a member no exemption: a covered default member is
 *   withheld like any other. Conductor templates (the catalog's
 *   `conductor_agents`) are always left out: a chat reaches a conductor
 *   through Crew Mode.
 *   With the key on, every member is listed, a member and a template of one name
 *   are two rows here, and picking one sends its kind.
 * @returns `agents` — the same catalog folded to ONE row per name for the
 *   name-only consumers (the schedule form's `agent_id`, the channel and project
 *   pages, the keyboard cycle). A member wins the fold because the backend's
 *   name-first resolution answers a bare name with the alias, so the template
 *   the fold hides is exactly the one a bare name could not reach anyway.
 * @returns `displayAgents` — `agents` as of the last successful load, NOT
 *   emptied on a scope switch. Display-only (the chat sidebar's agent tint and
 *   inherited row colour); never a source for a selection.
 * @returns `displayChoices` — `choices` as of the last successful load, kept
 *   across a scope switch like `displayAgents`. Display-only: the session list
 *   reads it to mark a session whose agent has a same-name crewmate/custom-agent
 *   pair with the memory it runs on.
 * @returns `templateScopes` — every template row the catalog listed, name to the
 *   scope it resolves from (`project` or `global`; a project template shadows a
 *   global one of its name), read before any fold or filter: a member of the
 *   same name does not hide one (as it does in `agents`), and neither does being
 *   a conductor (as it does in `choices`). For callers that ask where a template
 *   of a name comes from in this scope, not what a picker offers.
 * @returns `sessionSource` — the chat's agent, agent kind and project as the
 *   server held them when it listed these very rows (the owner's read of a chat
 *   only; null otherwise or before a read). Set and cleared together with the
 *   rows, so the two always come from one answer: a caller that pairs a
 *   template's scope with an agent and a directory reads them here, not from a
 *   slot row that may be older or newer than the catalog.
 * @returns `error` — the catalog fetch FAILED, as distinct from an install that
 *   genuinely has one agent. The two used to be the same observation: the fetch
 *   swallowed its rejection and left `agents` empty, so every caller rendered a
 *   failed load as a legitimately short list (#5990). Callers that cannot
 *   otherwise recover must surface it and offer `reload`.
 * @returns `reload` — re-run the fetch. `refreshTrigger` cannot serve as the
 *   retry on a surface that passes a constant (the schedule form passes `0`),
 *   because the effect then never runs again for the life of the mount.
 * @returns `reloading` — a `reload` fetch is in flight. Without it a retry that
 *   fails AGAIN is invisible: `setError(true)` over an already-true value bails
 *   out of re-rendering, so the surface is pixel-identical after the click and
 *   the one recovery affordance looks broken during the very outage it exists
 *   for. Callers use it to make the attempt visibly complete.
 */
/** The roster before any load, and after a scope switch empties it. One shared
 *  array, so emptying an already empty roster is not a state change. */
const NO_CHOICES: KiroCrewAgent[] = []

/** The workspace a template pick runs on until the config names another. */
const DEFAULT_WORKSPACE = 'default'

/** The catalog reads started in this task, by session key. Every pane's picker and the
 *  page's own roster read the catalog on one refresh, each from its own effect, and
 *  effects of one commit run in one task: a second reader of the same chat in that
 *  task takes the first one's answer instead of sending the same request again. A read
 *  started in a later task is a new read, so no change is ever answered from before it. */
const readsThisTask = new Map<string, ReturnType<typeof api.agentCatalog>>()

/** Test seam: forget the reads of the task a test ran in. */
export function __resetCatalogReadsForTests(): void {
  readsThisTask.clear()
}
registerModuleStateReset(__resetCatalogReadsForTests)

function readCatalog(sessionKey?: string): ReturnType<typeof api.agentCatalog> {
  const key = sessionKey ?? ''
  let read = readsThisTask.get(key)
  if (!read) {
    read = api.agentCatalog(sessionKey)
    readsThisTask.set(key, read)
    setTimeout(() => readsThisTask.delete(key), 0)
  }
  return read
}

/** `next` unless it is structurally equal to `prev`, in which case `prev`. */
function keepIfEqual(prev: KiroCrewAgent[], next: KiroCrewAgent[]): KiroCrewAgent[] {
  return jsonEqual(prev, next) ? prev : next
}

/** A chat's binding as the catalog listed it: its agent, agent kind and project. */
export interface SessionSource {
  agent: string
  /** '' for a kind the client does not know, as a slot row with none has. */
  agent_kind: '' | 'member' | 'template'
  project: string
}

/** The catalog's `session_source`, each field a string ('' when absent); null when
 *  the answer carries none (no chat named, or a reader who sees masked values). */
function readSource(raw: unknown): SessionSource | null {
  if (!raw || typeof raw !== 'object') return null
  const text = (v: unknown) => (typeof v === 'string' ? v : '')
  const r = raw as Record<string, unknown>
  const kind = r.agent_kind === 'member' || r.agent_kind === 'template' ? r.agent_kind : ''
  return { agent: text(r.agent), agent_kind: kind, project: text(r.project) }
}

/** `prev` when it holds the same binding as `next`, so a re-read changes no identity. */
function sameSource(prev: SessionSource | null, next: SessionSource | null): SessionSource | null {
  return jsonEqual(prev, next) ? prev : next
}

/** The catalog's Crew Mode fields as one comparable string: which agent is the
 *  conductor and which templates count as conductors. A gateway without Crew Mode
 *  sends neither, which is its own value. */
function crewCatalogIdentity(agent: string | undefined, conductorAgents: readonly string[] | undefined): string {
  if (agent === undefined && conductorAgents === undefined) return ''
  return `${agent ?? ''}|${(conductorAgents ?? []).join(',')}`
}

export function useAgents(refreshTrigger: number, sessionKey?: string, projectDir?: string) {
  const [choices, setChoices] = useState<KiroCrewAgent[]>(NO_CHOICES)
  // The last roster that actually LOADED, kept across a scope switch. `choices`
  // is emptied on a switch so the picker cannot offer the old scope's agents,
  // but surfaces that only DESCRIBE agents (the sidebar's agent-label tint, the
  // row's inherited session colour) must not go blank for that window: every row
  // briefly lost its agent colour on each session switch and flashed back once
  // the new fetch resolved. Never use this to pick or send an agent.
  const [displayChoices, setDisplayChoices] = useState<KiroCrewAgent[]>(NO_CHOICES)
  const [defaultAgent, setDefaultAgent] = useState('')
  // Closed until the config says otherwise: a missing or failed read keeps
  // the templates-only pop-up the gateway ships with.
  const memberChoicesQuery = useQuery<{ dashboard?: { crewmates_in_agent_picker?: boolean } }, Error, boolean>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: (c) => c?.dashboard?.crewmates_in_agent_picker === true,
  })
  const memberChoices = memberChoicesQuery.data === true
  // The workspace a template pick runs on, from the same shared query: a
  // crewmate bound anywhere else is a different binding, so no template covers it.
  const defaultWorkspaceQuery = useQuery<{ default_workspace?: unknown }, Error, string>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: (c) => (typeof c?.default_workspace === 'string' && c.default_workspace) || DEFAULT_WORKSPACE,
  })
  const defaultWorkspace = defaultWorkspaceQuery.data ?? DEFAULT_WORKSPACE
  const [error, setError] = useState(false)
  const [reloading, setReloading] = useState(false)
  const [reloadTick, setReloadTick] = useState(0)
  // The catalog's Crew Mode facts as a string, so the picker memos below re-run
  // when only the conductor changed: `lib/crewMode` keeps the conductor set in a
  // module variable, and `keepIfEqual` keeps the agent arrays when the roster is
  // unchanged, so without this a new `agent.crew_mode_agent` left the picker
  // hiding the old conductor and offering the new one.
  const [crewCatalogKey, setCrewCatalogKey] = useState('')
  // Whether this build offers conductor mode decides whether a conductor is hidden from the picker.
  const crewMode = useCrewMode()
  const reload = useCallback(() => {
    setReloading(true)
    setReloadTick(t => t + 1)
  }, [])
  // The scope this roster belongs to, held as two refs rather than one joined
  // key: comparing the parts needs no delimiter, so no directory name can forge
  // a scope boundary.
  const lastKey = useRef<string | undefined>(undefined)
  const lastProject = useRef<string | undefined>(undefined)
  // What the last effect run read on, so a run caused by the refresh counter alone can
  // be told from a scope switch or a `reload`, and whether any read has landed yet.
  const lastTrigger = useRef(refreshTrigger)
  const lastReloadTick = useRef(reloadTick)
  const loadedOnce = useRef(false)
  const [sessionSource, setSessionSource] = useState<SessionSource | null>(null)

  useEffect(() => {
    let cancelled = false
    // A scope switch must not leave the PREVIOUS scope's roster selectable while
    // the new scope's fetch is in flight: a stale project agent picked in that
    // window would be stored against the new slot and reset its project.
    // Cleared only on scope change — a same-scope refresh keeps the current list
    // to avoid flicker. The scope is (slot, project) because re-pointing one
    // slot at another project makes the old project's agents just as stale as a
    // slot switch does.
    const scopeChanged = lastKey.current !== sessionKey || lastProject.current !== projectDir
    // A refresh frame re-reads the catalog; nobody sees the answer while the tab is
    // hidden, so the read waits for the tab to be shown (below). A scope switch, a
    // `reload` and the first read of this tab never wait.
    const counterOnly = !scopeChanged && refreshTrigger !== lastTrigger.current && reloadTick === lastReloadTick.current
    lastTrigger.current = refreshTrigger
    lastReloadTick.current = reloadTick
    if (scopeChanged) {
      lastKey.current = sessionKey
      lastProject.current = projectDir
      setChoices(NO_CHOICES)
      setSessionSource(null)
      // The previous scope's verdict says nothing about this one.
      setError(false)
    }
    const load = () => readCatalog(sessionKey).then(d => {
      if (cancelled) return
      loadedOnce.current = true
      // Stamped here, once, so every picker that renders these rows shows the
      // same "Kiro Agent only" pill: the catalog was asked for THIS chat, so its
      // `session_backend` is the harness this chat runs.
      const rows = withMarkdownBlocks(d.agents || [], d)
      // Recorded before the state update below re-renders, so every reader of
      // lib/crewMode (the Crew Mode switch, the picker filter) sees this catalog's
      // conductor on the same render as its rows.
      setCrewModeCatalog(d.crew_mode_agent, d.conductor_agents, d.default_agent)
      setCrewCatalogKey(crewCatalogIdentity(d.crew_mode_agent, d.conductor_agents))
      // Every `refresh` frame and every session switch refetches the catalog,
      // and the reply is almost always the roster already held. Keeping the
      // held array then keeps every memo downstream of it, including the
      // sidebar's per-row shell, so an unchanged roster re-renders no row.
      setChoices(prev => keepIfEqual(prev, rows))
      // In the same batch as the rows: the binding they were listed for.
      setSessionSource(prev => sameSource(prev, readSource(d.session_source)))
      setDisplayChoices(prev => keepIfEqual(prev, rows))
      setDefaultAgent(d.default_agent || '')
      setError(false)
      setReloading(false)
    }).catch(() => {
      // Still swallowed as far as throwing goes — a rejected catalog fetch must
      // not break the surface that asked for it — but no longer silent: the
      // list is left as-is (a failed REFRESH keeps the roster it already had)
      // and the failure becomes readable state.
      if (cancelled) return
      setError(true)
      // Cleared on the failing path too, so a retry that fails again still
      // resolves visibly instead of leaving the caller pinned in "trying".
      setReloading(false)
    })
    if (counterOnly && loadedOnce.current && typeof document !== 'undefined' && document.hidden) {
      const onShown = () => {
        if (document.hidden) return
        document.removeEventListener('visibilitychange', onShown)
        void load()
      }
      document.addEventListener('visibilitychange', onShown)
      return () => { cancelled = true; document.removeEventListener('visibilitychange', onShown) }
    }
    void load()
    return () => { cancelled = true }
  }, [refreshTrigger, sessionKey, projectDir, reloadTick])

  const agents = useMemo(() => foldByName(choices), [choices])
  const templateScopes = useMemo<ReadonlyMap<string, string>>(
    () => new Map(choices.filter(c => c.selection_kind === 'template').map(c => [c.name, c.scope ?? ''] as const)),
    [choices],
  )
  const displayAgents = useMemo(() => foldByName(displayChoices), [displayChoices])
  // Filtered AFTER the fold, so hiding a member from the pop-up never changes
  // which row a bare name resolves to for the name-only consumers.
  // Conductor templates never reach a chat's picker: Crew Mode is the way in.
  const pickerChoices = useMemo(
    () => withoutConductors(memberChoices ? choices : withoutCoveredCrewmates(choices, defaultWorkspace)),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- crewCatalogKey stands for the conductor set withoutConductors reads from lib/crewMode
    [choices, memberChoices, defaultWorkspace, crewCatalogKey, crewMode],
  )
  // The picker's rows as of the last successful load, for display-only labels
  // that must agree with the picker on when a same-name pair exists (#19472).
  const displayPickerChoices = useMemo(
    () => withoutConductors(memberChoices ? displayChoices : withoutCoveredCrewmates(displayChoices, defaultWorkspace)),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- same conductor-set dependency as pickerChoices
    [displayChoices, memberChoices, defaultWorkspace, crewCatalogKey, crewMode],
  )

  return { agents, displayAgents, choices: pickerChoices, displayChoices: displayPickerChoices, templateScopes, sessionSource, defaultAgent, error, reload, reloading }
}

/**
 * The pop-up's rows while `dashboard.crewmates_in_agent_picker` is off (the
 * default). A crewmate is withheld only when a listed template already reaches
 * the same thing: it has no memory of its own (`memory_store === 'default'`),
 * runs a listed template, and has nothing else of its own (see
 * `hasOwnSetup`), so picking that template is the identical binding (the
 * built-in `default` crew is this case).
 *
 * A shared name is not enough. A template pick binds the shared `default` store,
 * so a crewmate with its own memory is a different binding even when a template
 * of its name is listed; withholding it left the template as the only row and
 * seated every pick on the shared memory. Every crewmate with its own memory
 * stays, as does one whose agent is its own private copy (the catalog never
 * lists a private copy as a template).
 *
 * Shared memory on a listed template is not enough either. A template pick runs
 * on `defaultWorkspace` with no crewmate identity or permanent rules, so a
 * crewmate set up for its own work on that store (its own workspace, its own
 * description, its own rules or briefing) is not reached by the template row,
 * and withholding one leaves it unreachable from any chat.
 *
 * No crewmate is exempt for being "the default": a session created without a
 * crewmate runs the default TEMPLATE, which the catalog lists as its own row and
 * the badge marks, so the way back from any switch is that template row. The
 * stock `default` crewmate (shared memory, the `kirocrew` template, nothing else)
 * is therefore withheld like any covered crewmate; the search reaches a crewmate
 * only on the Crewmates page.
 */
export function withoutCoveredCrewmates(choices: KiroCrewAgent[], defaultWorkspace = DEFAULT_WORKSPACE): KiroCrewAgent[] {
  const templates = new Map(
    choices.filter(c => c.selection_kind === 'template').map(c => [c.name, c] as const),
  )
  const covered = (c: KiroCrewAgent) => {
    const template = templates.get(c.kiro_agent)
    return c.memory_store === 'default' && template !== undefined && !hasOwnSetup(c, template, defaultWorkspace)
  }
  return choices.filter(c => c.selection_kind !== 'member' || !covered(c))
}

/** A row's text field, trimmed; a missing or non-string value reads as empty. */
function trimmedText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

/**
 * Whether a crewmate row carries setup a pick of `template` does not bring: a
 * workspace other than the one a template pick runs on (an empty one resolves
 * to it on the backend), a model pin (`auto` pins nothing, as the backend reads
 * it), a reasoning-effort pin, a label, triggers, or a description of its own.
 * A description equal to the template's is the template's, which is what a
 * template enrolled as a member through `POST /api/agents/sync` carries, so it
 * does not count. Setup the row does not carry (permanent rules, goals, a
 * briefing, a harness, worker, approval or dynamic-capabilities choice) is the
 * server's `own_setup` verdict.
 */
function hasOwnSetup(member: KiroCrewAgent, template: KiroCrewAgent, defaultWorkspace: string): boolean {
  const model = trimmedText(member.model)
  const description = trimmedText(member.description)
  return member.own_setup === true
    || (trimmedText(member.workspace) || defaultWorkspace) !== defaultWorkspace
    || (model !== '' && model !== 'auto')
    || trimmedText(member.reasoning_effort) !== ''
    || trimmedText(member.display_name) !== ''
    || trimmedText(member.triggers) !== ''
    || (description !== '' && description !== trimmedText(template.description))
}

/** One row per name, member first — see `agents` in the hook's docs. */
export function foldByName(choices: KiroCrewAgent[]): KiroCrewAgent[] {
  const byName = new Map<string, KiroCrewAgent>()
  for (const row of choices) {
    const held = byName.get(row.name)
    if (!held || (held.selection_kind === 'template' && row.selection_kind === 'member')) {
      byName.set(row.name, row)
    }
  }
  return [...byName.values()]
}

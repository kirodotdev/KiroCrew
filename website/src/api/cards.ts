/**
 * Change-card API client (`/api/cards/*`).
 *
 * Mate PROPOSES a change; the gateway holds it as a card with a computed
 * diff, risk and request plan. Nothing here can confirm a card by itself: apply
 * and undo replay the card's own `plan` steps against the EXISTING routes the
 * settings pages use, each request tagged with the card headers so the gateway
 * hook can match it to the step it previewed. The final status always comes
 * back from the gateway (`card_update` or a re-read), never from this tab.
 */
import type { QueryClient } from '@tanstack/react-query'
import { apiTransport } from './apiTransport'
import { MEMORY_QUERY_PREFIXES } from './memoryQueryKeys'
import { MEMBER_GOALS_QUERY_PREFIX } from './membersQuery'
import { asWorkInFlight, type WorkInFlight } from '../utils/workInFlight'

export type CardStatus = 'pending' | 'applying' | 'applied' | 'partial' | 'failed' | 'cancelled' | 'expired' | 'undone'
export type CardRisk = 'normal' | 'tighten' | 'widen' | 'code_exec'

/** Every kind the gateway can propose. The registry must cover each one. */
export const CARD_KINDS = [
  'setting.change',
  'schedule.create',
  'schedule.update',
  'crewmate.create',
  'crewmate.import',
  'crewmate.update',
  'crewmate.capabilities',
  'crewmate.goal',
  'crewmate.key_results',
  'crewmate.check_ins',
  'crewmate.dashboard_page',
  'crewmate.memory',
  'memory.send',
  'template.update',
  'template.mcp_server',
  'mcp.install',
  'mcp.add_custom',
  'mcp.toggle',
  'mcp.server',
  'mcp.project_server',
  'owner.action',
  'owner.grant',
  'owner.revoke',
  'connection.connect',
  'secret.save',
  'trust.app',
  'denied_command',
  'folder.steering',
  'workflow.save',
  'workflow.update',
  'hook.create',
  'theme.install',
  'restart.gateway',
  'app.install',
  'app.update',
  'app.uninstall',
  'app.enable',
  'app.disable',
  'skill.install',
  'skill.remove',
  'plugin.import',
] as const
export type CardKind = typeof CARD_KINDS[number]

/** Statuses after which the card no longer accepts an apply. */
export const CARD_FINISHED_STATUSES: ReadonlySet<CardStatus> = new Set<CardStatus>(['applied', 'partial', 'failed', 'cancelled', 'expired', 'undone'])

export interface CardChange {
  /** The card param this row shows, when it maps to one (e.g. `cron_expr`). */
  field?: string
  label: string
  before?: unknown
  after?: unknown
  add?: unknown[]
  remove?: unknown[]
  /** A `goal` row: which goal, by the number the Goals tab shows. */
  number?: number
  /** A capabilities card's plain line for one addition, worded by the dashboard. */
  addition?: CardAddition
  /** A raw row a card with plain lines keeps behind its Details. */
  detail?: boolean
  /** A restart card's Restart row where the gateway cannot restart in place: why, in its words. */
  refusal?: string
  /** A restart card's setting row: the chat that asked for it. */
  asked_in?: string
  /** A goal card's Heartbeat checkbox row (`heartbeat_offer`): the minutes it runs every. */
  interval?: number
  /** The same row: the most runs a day at that interval. */
  per_day?: number
  /** A memory card's row: its place in the bot's list, what it does, and whether it is ticked.
   *  A `theme.install` card's `action` row says `install` or `update` the same way. */
  index?: number
  memory_kind?: 'fact' | 'episode' | 'directive'
  action?: 'delete' | 'edit' | 'send' | 'install' | 'update'
  included?: boolean
  /** A `theme.install` card's `theme` row: the pack's name, for the dashboard's own title. */
  name?: string
  /** A `theme.install` card's `source` row: the folder path, shown as is in the reader's words. */
  path?: string
  /** A `restarts_part` / `restart_interrupts` row: the backend's name of the part a
   *  setting's change restarts (`config/component_parts.py::PARTS`). */
  part?: string
}

/** One thing a capabilities card gives a crewmate's worker. */
export type CardAddition =
  | {
    kind: 'server'
    name: string
    /** `gateway`: already running here; `registry`: installed from an MCP source; `card`: set up by the card. */
    origin: 'gateway' | 'registry' | 'card'
    registry_id?: string
    /** The source it was found in; absent on a card made before sources had names. */
    registry_name?: string
    /** Tools that run without asking, after the governance ceiling. */
    auto_approve: string[]
    /** The draft grants the whole server: every tool runs without asking. */
    auto_approve_all?: boolean
  }
  | { kind: 'skill'; name: string }

/** A value the gateway cannot know at proposal time. `user` is typed by the
 *  person (a secret's value); `step` is a field an earlier step's real response
 *  returned. The step's body carries a `{{...}}` placeholder there, or, for a
 *  `step` fill with `in: 'path'`, its path does (one segment). */
export type CardFill =
  | { field: string; source: 'user' }
  | { field: string; source: 'step'; step: number; key: string; in?: 'path' }

export interface CardPlanStep {
  method: string
  /** May carry a query string (a repeat poll). */
  path: string
  body?: unknown
  fill?: CardFill[]
  /** A read the browser resends until the gateway stops waiting on it. */
  repeat?: boolean
}

export type CardUndoLabel = 'undo' | 'delete_secret' | 'uninstall_app' | 'reinstall_app' | 'turn_off_app' | 'turn_on_app' | 'remove_skill'

export interface Card {
  id: string
  slot_key: string
  kind: string
  revision: number
  status: CardStatus
  risk: CardRisk
  /** Carried alongside `risk`: the change grants something the member runs
   *  without asking. A capabilities card that both launches code and expands
   *  auto-approval reads `risk: 'code_exec'` yet sets this, so the widen
   *  acknowledgement is still required. `risk === 'widen'` always implies it. */
  widen?: boolean
  title: string
  changes: CardChange[]
  /** `only_this_member`: the gateway's mark that the one member IS the card's own subject. */
  scope?: { members: string[]; count: number; only_this_member?: boolean }
  reason?: string
  editable: string[]
  params: Record<string, unknown>
  plan: { apply: CardPlanStep[]; undo: CardPlanStep[] | null }
  undo_unavailable_reason?: string | null
  /** Set on an applied card whose write the gateway serves only after a restart (a Bot's new gateway-routed MCP server). */
  gateway_restart_required?: boolean
  undo_label?: CardUndoLabel
  progress?: { op: CardOp; done: number; total: number; waiting?: boolean } | null
  /** Present while `applying`: where an interrupted apply continues, and what earlier steps returned. */
  resume?: { step: number; responses: unknown[] }
  /** Present (true) while the gateway runs one of the card's steps: no view offers a press until it reports back. */
  step_running?: boolean
  /** Present when an Undo stopped between two of its steps: where it continues. */
  undo_resume?: { step: number; responses: unknown[] }
  result?: {
    summary?: string
    details?: string
    /** How a `memory.send` card's copy or undo ended short (`CardStore.settle_send_end`). */
    copy_outcome?: { failed?: number; undo_left?: number; reason?: string | null }
    /** A restart card's restart, set by the next boot (each joined setting read back), or,
     *  when no restart followed the press, `restarted: false` and why. */
    restart?: {
      restarted?: boolean
      reason?: string
      checks?: { label: string; ok: boolean }[]
      /** `restarted_later`: the card's restart did not report back; a later start read the settings. */
      code?: string
    }
  } | null
  error?: { code: string; message: string; step?: number; op?: CardOp } | null
  created_at: string | number
  expires_at: string | number
  next_run_at?: string | number
  timezone?: string
  /** A schedule that runs once, at `params.at`, rather than on a cron. */
  once?: boolean
}

export type CardOp = 'apply' | 'undo'

/** The queries every slot's cards live under, for a reconnect re-read. */
export const CHANGE_CARDS_QUERY_PREFIX = ['change-cards'] as const
export const cardsQueryKey = (slot: string | null) => [...CHANGE_CARDS_QUERY_PREFIX, slot ?? ''] as const

/** The gateway's one pending restart card (`change_card_restart`). */
export const RESTART_CARD_KIND = 'restart.gateway'

/** The chats whose card list holds *card*: its own, and for a restart card each
 *  chat that asked (`change_card_restart.shown_in`). */
export function cardSlots(card: Pick<Card, 'kind' | 'slot_key' | 'params'>): string[] {
  const asking = card.kind === RESTART_CARD_KIND ? card.params.asking : null
  const more = asking && typeof asking === 'object' ? Object.keys(asking) : []
  return [card.slot_key, ...more.filter(k => k !== card.slot_key)]
}

const unwrap = (r: unknown): Card | null => {
  if (!r || typeof r !== 'object') return null
  const o = r as { card?: unknown }
  if (o.card && isCard(o.card)) return o.card
  return isCard(r) ? r : null
}

const cardPath = (id: string, verb: string) => `/api/cards/${encodeURIComponent(id)}/${verb}`

export const cardsApi = {
  pending: async (slot: string): Promise<Card[]> => {
    const { get, j } = apiTransport
    const r = await get(`/api/cards/pending?slot=${encodeURIComponent(slot)}`).then(j) as { cards?: unknown }
    return Array.isArray(r?.cards) ? r.cards.filter(isCard) : []
  },
  preview: (card: Pick<Card, 'id' | 'revision'>, params: Record<string, unknown>): Promise<Card | null> => {
    const { post, j } = apiTransport
    return post(cardPath(card.id, 'preview'), { params, revision: card.revision }).then(j).then(unwrap)
  },
  /** Decline *card*. On a restart card several chats asked for, *slot* names the chat
   *  it is declined in, and only that chat's lines leave it. */
  cancel: (card: Pick<Card, 'id' | 'revision'>, slot?: string): Promise<Card | null> => {
    const { post, j } = apiTransport
    return post(cardPath(card.id, 'cancel'), slot ? { revision: card.revision, slot } : { revision: card.revision }).then(j).then(unwrap)
  },
  dismiss: (card: Pick<Card, 'id'>): Promise<Card | null> => {
    const { post, j } = apiTransport
    return post(cardPath(card.id, 'dismiss')).then(j).then(unwrap)
  },
  /** Hand the gateway one `.crewmate` file; it answers with the ONE pending
   *  `crewmate.import` card it raised, or refuses the file and raises none.
   *  The bytes go unchanged as `application/zip`, which is not a CORS-simple
   *  type, so no other page can post here unasked. */
  importCrewmate: async (file: Blob): Promise<Card | null> => {
    const r = await fetch('/api/members/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip', 'X-Session-Key': 'dashboard:ui' },
      body: file,
    })
    return apiTransport.j(r).then(unwrap)
  },
  /** What a restart now would cut (`GET /api/restart`): its first holders by name, or
   *  `null` when nothing runs or the read failed. Restarts nothing. */
  /** What a restart now would cut, or `null` when nothing runs. A read that fails throws:
   *  "could not check" is not "nothing running". */
  restartCensus: async (): Promise<WorkInFlight | null> => {
    const { get, j } = apiTransport
    return asWorkInFlight(await get('/api/restart').then(j))
  },
  /** Every file a live import card's `.crewmate` file brings, as text (the picture as a data URL). */
  importFiles: async (sha256: string): Promise<CrewmateImportFiles> => {
    const { get, j } = apiTransport
    return await get(`/api/members/import/${encodeURIComponent(sha256)}/files`).then(j) as CrewmateImportFiles
  },
}

/** The reserved card slot of the crewmate dropdown's Import from file. */
export const CREWMATE_IMPORT_SLOT = 'owner:crewmate-import'

/** `GET /api/members/import/{sha256}/files`: skill files by skill then path, scripts by file. */
export interface CrewmateImportFiles {
  skills: Record<string, Record<string, string>>
  scripts: Record<string, string>
  avatar?: string
}

/** The headers that tie ONE real request to the plan step it executes.
 *  Attached per request, never to the shared transport. */
export function cardStepHeaders(card: Pick<Card, 'id' | 'revision'>, op: CardOp, step: number): Record<string, string> {
  return {
    'X-Card-Id': card.id,
    'X-Card-Revision': String(card.revision),
    'X-Card-Op': op,
    'X-Card-Step': String(step),
  }
}

/** Send one plan step to the existing route it names, exactly as planned.
 *  `body` is the step's body after its declared fills. Resolves to the route's
 *  parsed JSON response. */
export async function sendCardStep(
  card: Pick<Card, 'id' | 'revision'>,
  op: CardOp,
  index: number,
  step: CardPlanStep,
  body: unknown = step.body,
): Promise<unknown> {
  const method = step.method.toUpperCase()
  const hasBody = body !== undefined && body !== null && method !== 'GET'
  const r = await fetch(step.path, {
    method,
    headers: {
      ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
      // Same placeholder session key the shared helpers send, so the server's
      // session gate runs for this request too.
      'X-Session-Key': 'dashboard:ui',
      ...cardStepHeaders(card, op, index),
    },
    body: hasBody ? JSON.stringify(body) : undefined,
  })
  return apiTransport.jNullable(r)
}

/** A repeated apply of a finished card: the gateway answers with the card
 *  instead of running the route again. */
export function replayedCard(response: unknown): Card | null {
  if (!response || typeof response !== 'object') return null
  const r = response as { card_replay?: unknown; card?: unknown }
  return r.card_replay === true && isCard(r.card) ? r.card : null
}

/** The gateway's refusal code carried by a failed request, when it sent one. */
export function errorCode(e: unknown): string | null {
  const body = (e as { body?: unknown } | null)?.body
  if (typeof body !== 'string' || !body) return null
  try {
    const code = (JSON.parse(body) as { code?: unknown }).code
    return typeof code === 'string' ? code : null
  } catch {
    return null
  }
}

export function isCard(v: unknown): v is Card {
  if (!v || typeof v !== 'object') return false
  const c = v as Partial<Card>
  return typeof c.id === 'string' && typeof c.slot_key === 'string' && typeof c.kind === 'string'
    && typeof c.status === 'string' && typeof c.revision === 'number' && Array.isArray(c.changes)
}

/** Fold one card into a list: the higher revision wins; an equal one replaces. */
export function mergeCard(list: readonly Card[] | undefined, c: Card): Card[] {
  const out = [...(list ?? [])]
  const i = out.findIndex(x => x.id === c.id)
  if (i === -1) out.push(c)
  else if (c.revision >= out[i].revision) out[i] = c
  return out
}

/** Fold one owner `card_update` frame into that slot's cards cache. */
/** The Workflows tab's library query, which a workflow card's save changes. */
export const WORKFLOW_DEFINITIONS_QUERY_KEY = ['workflow-definitions'] as const

/** Whether *card* is a workflow-library card that has written to the library. */
export function wroteWorkflowLibrary(card: Pick<Card, 'kind' | 'status'>): boolean {
  return card.kind.startsWith('workflow.') && (card.status === 'applied' || card.status === 'partial')
}

/** The Hooks tab's list query (`pages/HooksPage`), which a hook card's create changes. */
export const HOOKS_QUERY_KEY = ['hooks'] as const

/** Whether *card* is a hook card whose create has changed the hook list. */
export function changedHooks(card: Pick<Card, 'kind' | 'status'>): boolean {
  return card.kind === 'hook.create' && (card.status === 'applied' || card.status === 'partial')
}

/** The cards that rewrite a Bot's goal record (goals, milestones, check-ins). */
const GOALS_CARD_KINDS = new Set(['crewmate.goal', 'crewmate.key_results', 'crewmate.check_ins'])

/** Whether *card* changed a Bot's goal record: applied, partly applied or undone. */
export function changedGoals(card: Pick<Card, 'kind' | 'status'>): boolean {
  return GOALS_CARD_KINDS.has(card.kind) && (card.status === 'applied' || card.status === 'partial' || card.status === 'undone')
}

/** A joined restart card as the chat whose own lines were just declined holds it: those
 *  lines, declined. The card goes on in the other chats; this one's row reads declined. */
function declinedIn(held: Card, slot: string, revision: number): Card {
  const askedBy = Array.isArray(held.params.asked_by) ? held.params.asked_by as unknown[] : []
  const changes = Array.isArray(held.params.changes) ? held.params.changes as unknown[] : []
  return {
    ...held,
    revision,
    status: 'cancelled',
    params: { ...held.params, changes: changes.filter((_c, i) => askedBy[i] === slot), asked_by: askedBy.filter(by => by === slot) },
    changes: held.changes.filter(c => !c.asked_in || c.asked_in === slot),
  }
}

/** Fold *card* into each of its chats' cached lists. A chat a restart card no longer
 *  lists among its asking chats declined its own lines: its copy reads declined. */
export function storeCard(queryClient: QueryClient, card: Card): void {
  const slots = cardSlots(card)
  for (const slot of slots) queryClient.setQueryData<Card[]>(cardsQueryKey(slot), prev => mergeCard(prev, card))
  if (card.kind !== RESTART_CARD_KIND) return
  for (const [key, list] of queryClient.getQueriesData<Card[]>({ queryKey: CHANGE_CARDS_QUERY_PREFIX })) {
    const slot = key[CHANGE_CARDS_QUERY_PREFIX.length]
    const held = list?.find(c => c.id === card.id)
    if (typeof slot !== 'string' || slots.includes(slot) || !held || CARD_FINISHED_STATUSES.has(held.status)) continue
    queryClient.setQueryData<Card[]>(key, list?.map(c => (c === held ? declinedIn(held, slot, card.revision) : c)))
  }
}

export function applyCardUpdate(queryClient: QueryClient, card: unknown): void {
  if (!isCard(card)) return
  storeCard(queryClient, card)
  // The library list is cached without expiry; a save another tab pressed must
  // show there without a reload.
  if (wroteWorkflowLibrary(card)) void queryClient.invalidateQueries({ queryKey: WORKFLOW_DEFINITIONS_QUERY_KEY })
  // The Hooks list is cached without expiry too: a hook another tab created or undid must show there.
  if (changedHooks(card)) void queryClient.invalidateQueries({ queryKey: HOOKS_QUERY_KEY })
  // A goal card the gateway applied for its Bot, or another tab pressed, rewrote the
  // record an open Goals tab is showing: that tab re-reads it.
  if (changedGoals(card)) void queryClient.invalidateQueries({ queryKey: MEMBER_GOALS_QUERY_PREFIX })
  if (card.kind === 'crewmate.memory' && (card.status === 'applied' || card.status === 'partial') && typeof card.params?.store === 'string') {
    void queryClient.invalidateQueries({ queryKey: ['memory-records', card.params.store] })
    void queryClient.invalidateQueries({ queryKey: ['member-memory', card.params.store] })
    for (const prefix of MEMORY_QUERY_PREFIXES) void queryClient.invalidateQueries({ queryKey: prefix })
  }
  // A Send started a copy into another bot's memory: that bot's lists and copy rows.
  if (card.kind === 'memory.send' && card.status !== 'pending') {
    for (const prefix of MEMORY_QUERY_PREFIXES) void queryClient.invalidateQueries({ queryKey: prefix })
  }
}

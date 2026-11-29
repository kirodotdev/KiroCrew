/**
 * Agent memory under /api/memory: memory files and settings, stores, retired
 * rows and backups, carve/recall and record editing, member memory pages and
 * seeding, vector semantic and episodic memory with embeddings, the graph and
 * consolidation, learned lessons, and knowledge search for context.
 *
 * `deleteLesson` is defined in `api/client.ts`, which learn-cron-dashboard.md
 * names as its home.
 */

import type { MemoryCarveEntry, MemoryStoreSummary, RetiredMemory, MemoryBackup } from '../../types'
import type { MemoryRecordQuery, MemoryRecord, MemoryRecordSelection, MemoryEditOperation, MemoryEditPreview, MemoryRecordRef, MemoryRecordRevision, MemoryRecordFacets, MemoryRecordFacetGroup, MemoryRecordSort, MemoryAuditQuery, MemoryAuditPage, MemoryStoreDecay } from '../../types/memoryEditing'
import type { ClientTransport } from './transport'
import type { SharedCrewPreviewSetting } from '../sharedCrew'

/** One provider's `connect` answer, as `GET /api/memory/provider` reports it. */
export interface MemoryProviderCapabilities {
  api_version: number
  provider: { name: string; version: string }
  egress: 'local' | 'remote'
  read_only: boolean
  ops: string[]
  kinds: string[]
  search: { lexical: boolean; semantic: boolean; filters: string[] }
  writes: {
    verbatim: boolean
    preserves_timestamps: boolean
    keeps_origin: boolean
    idempotent: boolean
    dry_run_put: boolean
    max_batch: number
    max_text: number
  }
  history: { revisions: boolean; retired: boolean; changes: boolean }
  ingest: 'none' | 'raw' | 'items'
  isolation: { multi_store: boolean; principal_auth: boolean }
  documents: 'none' | 'read' | 'readwrite'
  steering: 'none'
  max_page: number
}

/** One installed provider an app declares. */
export interface MemoryProviderRow {
  id: string
  app: string
  app_version: string
  display_name: string
  description: string
  settings_page: string
  enabled: boolean
  capabilities?: MemoryProviderCapabilities
  replace_gaps?: string[]
  /** What each mode lacks, by mode (`op:delete`, `kind:finding`, `writes.verbatim`, ...). */
  mode_gaps?: { augment: string[]; replace: string[] }
  egress_consented?: boolean
  /** The provider did not answer `connect`: a failed call, not an eligibility refusal. */
  connect_failed?: boolean
  blocked_reason?: string
  latency?: { calls: number; ops: Record<string, { p50_ms: number; p95_ms: number; count: number }> }
}

export interface MemoryProviderOverview {
  mode: 'builtin' | 'replace' | 'augment'
  id: string
  switched_at: number
  stop_learning_ack: boolean
  builtin: { id: string; display_name: string }
  providers: MemoryProviderRow[]
  shared_crew: boolean
  policy_allows: boolean
  active: { mode: string; id: string; unavailable: string; health?: { ok: boolean; detail: string } }
}

export interface MemoryProviderSwitch {
  mode: 'builtin' | 'replace' | 'augment'
  id?: string
  egress_consent?: boolean
  stop_learning_ack?: boolean
  pin_member_stores_builtin?: boolean
}

/** One planned sample of a move: never more than the first 300 characters. */
export interface MemoryMoveSample {
  id: string
  kind: string
  text: string
  planned: string
  created_at?: number | null
}

/** A move job (`/api/memory/provider/migrations/{id}`): a plan, a run, or a rollback. */
export interface MemoryMove {
  id: string
  from: string
  to: string
  store: string
  dry_run: boolean
  state:
    | 'planning'
    | 'planned'
    | 'running'
    | 'paused'
    | 'verifying'
    | 'done'
    | 'failed'
    | 'cancelled'
    | 'rolling_back'
    | 'rolled_back'
    /** An undo that failed or was interrupted: it continues only as an undo. */
    | 'rollback_failed'
  checkpoint: { cursor: string | null; listed: number; source_done?: boolean }
  by_kind: Record<string, number>
  outcomes: Record<string, number>
  skipped_kinds: Record<string, number>
  notes: string[]
  verify: { checked?: number; matched?: number; mismatched?: number; unread?: number }
  rolled_back: number
  error: string
  samples?: Record<string, MemoryMoveSample[]>
}

/** What `POST /api/memory/provider/bench/runs` takes (and `requestMemoryBench` asks for). */
export interface MemoryBenchRequest {
  /** A suite id (`longmemeval`, `precisionmem`, ...) or `own:<eval set id>`. */
  suite: string
  variant?: string
  /** `builtin`, `baseline:none`, `baseline:recency` or `app:<app id>/<provider id>`. */
  providers: string[]
  mode?: 'retrieval' | 'answer' | 'both'
  k?: number[]
  budget_chars?: number
  limit_instances?: number | null
  max_llm_calls?: number
  egress_ack?: Record<string, { app_version: string; items: number }>
  dry_run?: boolean
}

/** One provider's row in a benchmark plan. */
export interface MemoryBenchPlanRow {
  id: string
  name: string
  egress: 'local' | 'remote'
  /** The provider's own handshake version. */
  version: string
  /** The installed app's version: what an egress acknowledgement names. */
  app_version: string
  cleanup: 'reset' | 'delete'
  ingest_mode: string
  ingest_why: string
  writes: number
  turns: number
  /** Dimension -> why it is not measured (or measured with a caveat). */
  na: Record<string, string>
}

export interface MemoryBenchPlan {
  suite: { id: string; name: string; license: string; license_note: string; restricted: boolean }
  units: number
  queries: number
  items: number
  llm_calls_estimate: number
  max_llm_calls: number
  providers: MemoryBenchPlanRow[]
  egress_refusal?: string
}

export interface MemoryBenchRun {
  id: string
  state: 'planned' | 'running' | 'paused' | 'done' | 'failed' | 'cancelled' | 'budget_exhausted'
  plan: MemoryBenchPlan
  progress: Record<string, { done: number; total: number }>
  warnings: string[]
  error: string
}

/** What `POST /api/memory/provider/migrations` takes. */
export interface MemoryMoveRequest {
  from: string
  to: string
  store?: string
  kinds?: string[]
  include_retired?: boolean
  preserve_timestamps?: boolean
  dry_run?: boolean
  /** The owner's consent to send memory to a remote target, recorded before the move. */
  egress_consent?: boolean
}

/** The states in which a move is still working. */
export const MEMORY_MOVE_ACTIVE_STATES: ReadonlySet<MemoryMove['state']> = new Set([
  'planning',
  'running',
  'verifying',
  'rolling_back',
])

/** How the memory page orders a record list and whether it asks for facet counts. */
export type MemoryRecordView = { sort?: MemoryRecordSort; order?: 'asc' | 'desc'; facets?: boolean
  /** Rank by meaning instead of matching words; `weak` also lists rows under the cut-off. */
  meaning?: boolean; weak?: boolean }

// Every facet group the route reads, as a record so a group added to the type
// without a parameter here fails to compile instead of being dropped silently.
const FACET_PARAM: Record<MemoryRecordFacetGroup, true> = { category: true, applies: true, scope: true, source: true, surface: true, crew: true, tag: true, strength: true }
const RECORD_FACET_GROUPS = Object.keys(FACET_PARAM) as MemoryRecordFacetGroup[]

/** `GET /api/memory/records`'s query string: each facet value is a repeated parameter. */
export function memoryRecordParams(store: string, query: MemoryRecordQuery, offset: number, limit: number, view: MemoryRecordView = {}): URLSearchParams {
  const params = new URLSearchParams({ store: store || 'default', q: query.q, kind: query.kind, offset: String(offset), limit: String(limit) })
  if (view.sort) params.set('sort', view.sort)
  if (view.sort && view.order) params.set('order', view.order)
  if (view.facets) params.set('facets', '1')
  if (view.meaning) params.set('mode', 'meaning')
  if (view.meaning && view.weak) params.set('weak', '1')
  const filters = query.filters || {}
  for (const group of RECORD_FACET_GROUPS) for (const value of filters[group] || []) params.append(group, value)
  for (const ref of filters.ref || []) params.append('ref', ref)
  if (filters.conf_min !== undefined) params.set('conf_min', String(filters.conf_min))
  if (filters.conf_max !== undefined) params.set('conf_max', String(filters.conf_max))
  if (filters.since) params.set('since', filters.since)
  if (filters.until) params.set('until', filters.until)
  if ((filters.since || filters.until) && filters.date_field === 'created') params.set('date_field', 'created')
  return params
}

/** The Audit tab's query string. The global store sends no `store=` (see memoryStoreQuery). */
export function memoryAuditParams(store: string, query?: Partial<MemoryAuditQuery>, offset = 0, limit = 50): URLSearchParams {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit), order: query?.order === 'asc' ? 'asc' : 'desc' })
  if (store && store !== 'default') params.set('store', store)
  if (!query) return params
  if (query.q) params.set('q', query.q)
  for (const group of ['event', 'kind', 'source'] as const) for (const value of query.filters?.[group] || []) params.append(group, value)
  if (query.since) params.set('since', query.since)
  if (query.until) params.set('until', query.until)
  return params
}

/**
 * The optional `store=` parameter on memory content routes.
 * Embedding configuration is installation-wide; legacy Markdown migration
 * accepts only Global V1, and automatic episode promotion refuses private V2.
 *
 * Returns the EMPTY string when the caller named no store, and that absence is
 * load-bearing: the gateway reads a missing parameter as "the global
 * store" and applies the owner gate plus the unknown-name 404 only to
 * a parameter that is actually present. Sending `store=` for an unnamed store
 * would therefore turn a request that works for anyone into an owner-only one.
 *
 * `sep` is `'&'` for a URL that already carries a query string.
 *
 * The two separators are spelled out rather than interpolated from `sep` so that
 * each literal reaching the i18n linter carries its own leading `?`/`&`. That is
 * what `eslint.i18n.config.js` matches URL-query fragments on
 * (`^[?&][a-z_]+=$`); interpolating the separator leaves the linter a bare
 * `store=`, which reads as a user-facing string it should be asking about.
 * Written here rather than by widening that pattern, since a pattern that admits
 * a leading-separator-less fragment stops catching real strings elsewhere.
 */
const memoryStoreQuery = (store?: string, sep: '?' | '&' = '?'): string => {
  if (!store) return ''
  const value = encodeURIComponent(store)
  return sep === '?' ? `?store=${value}` : `&store=${value}`
}

/** What one `GET /api/sel/recurring-failures` row carries
 *  (`failure_recurrence.Recurrence`): never a session key or command text. */
export interface RecurringFailure {
  signature: string
  tool_kind: string
  /** The MCP tool name, or the class error (`turn_limit`); `''` when neither applies. */
  tool: string
  rule_id: string
  /** The surface that logged most of the rows (`dashboard`, `agent`, ...). Read
   *  only to hint at a row with no tool name; older gateways leave it out. */
  source?: string
  /** The error with paths, ids and numbers collapsed. */
  error: string
  hits: number
  sessions: number
  days: number
  previous_hits: number
  trend: 'new' | 'growing' | 'steady'
}

/** What one `GET /api/memory/carve` read asks for. */
export interface MemoryCarveQuery {
  store?: string
  /** A `memory_schema.GROUPABLE_COLUMNS` axis. Set it to ask for counts instead
   *  of rows; the response then carries `counts` rather than `entries`. */
  countBy?: string
  /** One `memory_schema.ALL_KINDS` row type, or `''` for every kind. */
  kind?: string
  /** Facet name -> exact value, ANDed together. A value of `''` is MEANINGFUL —
   *  it selects the rows no writer attributed on that axis — so the mapping is
   *  transmitted key by key rather than filtered on truthiness. */
  facets?: Record<string, string>
  limit?: number
  offset?: number
}

/** Either shape `GET /api/memory/carve` answers with, discriminated by which
 *  field is present: `counts` when the read named a `count_by` axis, `entries`
 *  otherwise. */
export interface MemoryCarveResult {
  /** The store the gateway resolved, `''` for the global one. */
  store?: string
  entries?: MemoryCarveEntry[]
  counts?: Record<string, number>
}

/**
 * Query string for a `/api/memory/*` route, from the parameters a caller set.
 *
 * `facets` is handled apart from the scalars because an EMPTY facet value is
 * meaningful: `?crew=` selects the rows no writer attributed on that axis, which
 * is a different question from omitting `crew` altogether. So facets reach the
 * wire verbatim while an unset scalar is dropped.
 */
const memoryQuery = (q: MemoryCarveQuery): string => {
  const p = new URLSearchParams()
  if (q.store) p.set('store', q.store)
  if (q.countBy) p.set('count_by', q.countBy)
  if (q.kind) p.set('kind', q.kind)
  for (const [name, value] of Object.entries(q.facets ?? {})) p.set(name, value)
  if (q.limit !== undefined) p.set('limit', String(q.limit))
  if (q.offset !== undefined) p.set('offset', String(q.offset))
  const s = p.toString()
  return s ? `?${s}` : ''
}

export function createMemoryEndpoints({ get, post, put, del, j, jfetch: fetch, jSharedCrewPreview }: ClientTransport) {
  const memoryAndVectors = {
    // Memory
    //
    // `store` is optional on every route here and threads through to
    // `?store=<name>`. Omitted, the gateway serves the caller's own binding, which
    // is what these calls did before the parameter existed; named, the request is
    // owner-gated and an undeclared name answers 404 `unknown_memory_store`. See
    // `memoryStoreQuery`. `/api/memory/settings` is deliberately NOT in the set:
    // the consolidation cadence is one install-wide setting, not a per-store one.
    memoryPreferences: (store?: string) => fetch('/api/memory/preferences' + memoryStoreQuery(store)).then(j) as Promise<{ content?: string; content_redacted?: boolean }>,
    // Every save below parses with `.then(j)`: a refused write (403, 400, a 409
    // changed baseline) rejects instead of resolving to a Response its Save
    // button would read as success.
    saveMemoryPreferences: (content: string, store?: string) => put('/api/memory/preferences' + memoryStoreQuery(store), { content }).then(j) as Promise<{ ok: boolean }>,
    memoryProjects: (store?: string) => fetch('/api/memory/projects' + memoryStoreQuery(store)).then(j) as Promise<{ content?: string; content_redacted?: boolean }>,
    saveMemoryProjects: (content: string, store?: string) => put('/api/memory/projects' + memoryStoreQuery(store), { content }).then(j) as Promise<{ ok: boolean }>,
    memoryHistory: (store?: string) => fetch('/api/memory/history' + memoryStoreQuery(store)).then(j) as Promise<{ content?: string; content_redacted?: boolean }>,
    saveMemoryHistory: (content: string, store?: string) => put('/api/memory/history' + memoryStoreQuery(store), { content }).then(j) as Promise<{ ok: boolean }>,
    memorySettings: () => fetch('/api/memory/settings').then(j),
    saveMemorySettings: (s: {history_idle_hours?: number; history_max_days?: number}) => put('/api/memory/settings', s).then(j) as Promise<{ ok: boolean }>,
    /** Every declared store with its lineage, row counts and backup state.
     *
     *  Owner-gated unconditionally — it enumerates every silo — and takes no
     *  `store` of its own. Order is the gateway's (`default` first, then sorted);
     *  do not re-sort it in a caller. */
    /** Every declared store, plus `active`: the one this caller already reads with
     *  no `store=` on the wire. The picker needs `active` to leave the parameter off
     *  for that store, since sending it would take the owner gate for a read that
     *  needs none. */
    memoryStores: () =>
      fetch('/api/memory/stores').then(j) as Promise<{
        stores: MemoryStoreSummary[]
        active: string
      }>,
    /** Kept member stores no crewmate owns (a deleted crewmate's memory), which a
     *  new crewmate can start from: `POST /api/agents` with `adopt_memory_store`.
     *  Owner-gated. `former_owner` is a display name only. */
    memoryOwnerlessStores: () =>
      fetch('/api/memory/ownerless-stores').then(j) as Promise<{
        stores: { name: string; former_owner: string }[]
      }>,
    memoryRetired: (store?: string, limit?: number, offset = 0) =>
      fetch('/api/memory/retired' + memoryQuery({ store, limit, ...(offset ? { offset } : {}) })).then(j) as Promise<{ retired: RetiredMemory[] }>,
    memoryRestoreRetired: (id: string, store?: string) =>
      post('/api/memory/retired/restore', { id, ...(store ? { store } : {}) }).then(j) as Promise<{ ok: boolean }>,
    memoryBackups: (store?: string) =>
      fetch('/api/memory/backups' + memoryStoreQuery(store)).then(j) as Promise<{
        backups: MemoryBackup[]; pending?: boolean; restart_required?: boolean
        pending_restore?: { backup_name: string; staged_at: string } | null
        activation_failed?: boolean
        restore_error?: string
        recovery?: { journal: string; staged_copies: string[]; previous_copies: string[]; instruction: string }
      }>,
    memoryBackupNow: (store?: string) =>
      post('/api/memory/backup', store ? { store } : {}).then(j) as Promise<{
        backed_up: number; skipped: number; pruned: number; failed: number
      }>,
    /** Put one backup back in place. `name` is the handle `memoryBackups` returned,
     *  never a path — the gateway resolves it inside the store's own backup
     *  directory. `superseded` names the file the restore moved aside. */
    memoryRestoreBackup: (name: string, store?: string) =>
      post('/api/memory/restore', { name, ...(store ? { store } : {}) }).then(j) as Promise<{
        ok: boolean; superseded?: string; pending?: boolean; restart_required?: boolean
      }>,
    cancelMemberMemoryRestore: (store: string) =>
      post('/api/memory/restore/cancel', { store }).then(j) as Promise<{
        ok: boolean; cancelled: boolean; pending: false; restart_required: boolean; pending_restore: null
        activation_failed?: boolean; restore_error?: string
      }>,
    /** One carve read: `counts` when `countBy` is set, `entries` otherwise. Answers
     *  409 `facets_unsupported` on the v1 lineage, whose rows have no facet
     *  columns — a refusal a caller must render as such, never as no rows. */
    memoryCarve: (q: MemoryCarveQuery = {}) =>
      fetch('/api/memory/carve' + memoryQuery(q)).then(j) as Promise<MemoryCarveResult>,
    memoryRecall: (query: string, store: string) =>
      fetch('/api/memory/recall?q=' + encodeURIComponent(query) + memoryStoreQuery(store, '&')).then(j),
    memoryRecords: (store: string, query: MemoryRecordQuery, offset = 0, limit = 50, view: MemoryRecordView = {}) =>
      fetch('/api/memory/records?' + memoryRecordParams(store, query, offset, limit, view)).then(j) as Promise<{ entries: MemoryRecord[]; total: number; has_more: boolean; facets?: MemoryRecordFacets; hidden?: number; decay?: MemoryStoreDecay }>,
    memoryEditPreview: (store: string, selection: MemoryRecordSelection, operation: MemoryEditOperation) =>
      post('/api/memory/bulk/preview', { store: store || 'default', selection, operation }).then(j) as Promise<MemoryEditPreview>,
    memoryEditPreviewPage: (store: string, previewId: string, offset: number) =>
      post('/api/memory/bulk/preview', { store: store || 'default', preview_id: previewId, offset }).then(j) as Promise<MemoryEditPreview>,
    memoryRecordsRefresh: (store: string, items: MemoryRecordRef[]) =>
      post('/api/memory/records/refresh', { store: store || 'default', items }).then(j) as Promise<{ entries: MemoryRecord[]; missing: MemoryRecordRef[] }>,
    memoryQuerySelectionRefresh: (store: string, selection: Extract<MemoryRecordSelection, { query: MemoryRecordQuery }>) =>
      post('/api/memory/records/refresh', { store: store || 'default', selection }).then(j) as Promise<{ matched_count: number }>,
    memoryRecordHistory: (store: string, record: MemoryRecordRef, limit = 25, offset = 0) =>
      fetch('/api/memory/records/history?' + new URLSearchParams({ store: store || 'default', kind: record.kind, id: record.id, limit: String(limit), ...(offset ? { offset: String(offset) } : {}) })).then(j) as Promise<{ entries: MemoryRecordRevision[]; has_more: boolean; current_revision: number }>,
    memoryEditApply: (store: string, previewId: string) =>
      post('/api/memory/bulk/apply', { store: store || 'default', preview_id: previewId }).then(j) as Promise<{ ok: true; changed_count: number }>,
    memberMemoryPage: (store: string, kind: 'semantic' | 'episodic', offset: number, query = '') =>
      fetch('/api/memory/' + kind + '?store=' + encodeURIComponent(store) + '&limit=100&offset=' + offset + (query ? '&q=' + encodeURIComponent(query) : '')).then(j),
    memorySeed: (sourceStore: string, store: string, items: { kind: 'fact' | 'directive' | 'episode'; id: string }[]) =>
      post('/api/memory/seed', { source_store: sourceStore, store, items }).then(j) as Promise<{
        partial?: boolean
        results: { outcome: 'imported' | 'existing' | 'rejected' | 'unconfirmed' | 'not_attempted'; id?: string; reason?: string }[]
      }>,
    // Vector memory
    vectorSemantic: (store?: string) => fetch('/api/memory/semantic' + memoryStoreQuery(store)).then(j),
    /** The rows whose key or value contains `q`, at most `limit` of them. */
    vectorSemanticSearch: (q: string, limit = 20) => fetch('/api/memory/semantic?' + new URLSearchParams({ q, limit: String(limit) })).then(j) as Promise<{ entries: { key: string; value_json?: unknown; confidence: number; source?: string }[] }>,
    vectorSemanticWrite: (key: string, value: unknown, store?: string) => put('/api/memory/semantic' + memoryStoreQuery(store), { key, value, source: 'user_explicit' }).then(j),
    vectorSemanticDelete: (key: string, store?: string) => del('/api/memory/semantic/' + encodeURIComponent(key) + memoryStoreQuery(store)),
    vectorEpisodic: (limit = 50, offset = 0, tags?: string, store?: string) => fetch('/api/memory/episodic?limit=' + limit + '&offset=' + offset + (tags ? '&tags=' + encodeURIComponent(tags) : '') + memoryStoreQuery(store, '&')).then(j),
    vectorEpisodicSearch: (q: string, tags?: string, store?: string) => fetch('/api/memory/episodic/search?q=' + encodeURIComponent(q) + (tags ? '&tags=' + encodeURIComponent(tags) : '') + memoryStoreQuery(store, '&')).then(j),
    vectorEpisodicDelete: (id: string, store?: string) => del('/api/memory/episodic/' + encodeURIComponent(id) + memoryStoreQuery(store)),
    vectorStats: (store?: string) => fetch('/api/memory/stats' + memoryStoreQuery(store)).then(j),
    /** One page of the store's write log, with exact counts per value (`memory_audit.list_events`). */
    memoryEvents: (store = '', query?: MemoryAuditQuery, offset = 0, limit = 50) =>
      fetch('/api/memory/events?' + memoryAuditParams(store, query, offset, limit)).then(j) as Promise<MemoryAuditPage>,
    vectorEmbeddingStatus: () => fetch('/api/memory/embedding-status').then(j),
    vectorEnableEmbeddings: () => post('/api/memory/enable-embeddings').then(j),
    vectorValidateEmbedModel: (path: string) =>
      post('/api/memory/embedding-model', { path, validate_only: true }).then(j),
    vectorApplyEmbedModel: (path: string) =>
      post('/api/memory/embedding-model', { path }).then(j),
    vectorDisableEmbeddings: () => post('/api/memory/disable-embeddings').then(j),
    vectorImport: (data: object) => post('/api/memory/import', data).then(j),
    /** What a session start admits from this store (`session_start`), with `query` as its first message. */
    vectorContextPreview: (query?: string, store?: string) => fetch('/api/memory/context-preview' + (query ? '?q=' + encodeURIComponent(query) + memoryStoreQuery(store, '&') : memoryStoreQuery(store))).then(j),
    memoryGraph: (store?: string) => fetch('/api/memory/graph' + memoryStoreQuery(store)).then(j),
    consolidateMemory: (key: string, includeHistory: boolean) => post('/api/memory/consolidate', { key, include_history: includeHistory }).then(j),
    /** Which memory answers, every installed provider, and the active one's health. */
    memoryProvider: (probe = false) =>
      fetch('/api/memory/provider' + (probe ? '?probe=1' : '')).then(j) as Promise<MemoryProviderOverview>,
    /** Switch. The owner's own dashboard session only; refusals carry a `code`. */
    switchMemoryProvider: (body: MemoryProviderSwitch) =>
      put('/api/memory/provider', body).then(j) as Promise<{ ok: boolean; mode: string; id?: string }>,
    /** Plan (`dry_run`) or start a move between two providers; answers the job. */
    startMemoryMove: (body: MemoryMoveRequest) =>
      post('/api/memory/provider/migrations', body).then(j) as Promise<MemoryMove>,
    memoryMove: (id: string) =>
      fetch('/api/memory/provider/migrations/' + encodeURIComponent(id)).then(j) as Promise<MemoryMove>,
    /** Every move and plan the caller may see, newest last; the owner sees all. */
    memoryMoves: () =>
      fetch('/api/memory/provider/migrations').then(j) as Promise<{ migrations: MemoryMove[] }>,
    /** Plan (`dry_run`, the default) or start a benchmark run. Only the owner starts one. */
    startMemoryBench: (body: MemoryBenchRequest) =>
      post('/api/memory/provider/bench/runs', body).then(j) as Promise<{ run_id: string; state: string; plan: MemoryBenchPlan }>,
    memoryBenchRun: (id: string) =>
      fetch('/api/memory/provider/bench/runs/' + encodeURIComponent(id)).then(j) as Promise<MemoryBenchRun>,
    /** Continue a paused or failed move from its checkpoint. The owner only. */
    resumeMemoryMove: (id: string) =>
      post('/api/memory/provider/migrations/' + encodeURIComponent(id) + '/resume').then(j) as Promise<MemoryMove>,
    /** Delete from the target what this move inserted, and nothing else. The owner only. */
    rollbackMemoryMove: (id: string) =>
      post('/api/memory/provider/migrations/' + encodeURIComponent(id) + '/rollback').then(j) as Promise<MemoryMove>,
    /** The owner's memory provider preview switch, shaped like the Shared Crew one.
     *  A 404 (an older gateway) reads as "not available"; a non-owner's 403
     *  `owner_only` throws but is not journaled. */
    memoryProviderPreview: async (): Promise<SharedCrewPreviewSetting | null> => {
      const r = await get('/api/memory/provider-preview')
      if (r.status === 404) return null
      return await jSharedCrewPreview(r) as SharedCrewPreviewSetting
    },
    memoryProviderSetPreview: async (enabled: boolean): Promise<SharedCrewPreviewSetting> =>
      await j(await put('/api/memory/provider-preview', { enabled })) as SharedCrewPreviewSetting,
  }

  const lessons = {
    // Lessons
    lessons: () => fetch('/api/lessons').then(j),
    // `row` is set by an edit: the rewritten rule goes back with the edited
    // row's file (`scope` / `workspace`) and `repo_scope`; the server keeps the
    // row's stored tier and NOT-clause, so only its text changes.
    createLesson: (
      rule: string,
      category: string,
      // `replaces` names the edited row; the server rewrites it in place and
      // answers `replaced`, or refuses and changes nothing.
      row?: {
        scope?: 'global' | 'workspace'; workspace?: string; repo_scope?: string
        replaces?: { rule: string; repo_scope: string }
      },
    ) =>
      post('/api/lessons', { rule, category, ...row }).then(j) as Promise<{
        ok: boolean
        outcome: 'inserted' | 'enriched' | 'unchanged' | 'deduped' | 'refused' | 'replaced'
        reason: string
        // Present only on `deduped`: the stored lesson the write lost to.
        winner?: string
        winner_repo_scope?: string | null
      }>,
    // Owner only, and under /api/sel/ rather than /api/lessons: the rows come
    // from the security event log (sel.md).
    recurringFailures: () =>
      fetch('/api/sel/recurring-failures').then(j) as Promise<{ failures: RecurringFailure[]; window_days: number }>,
  }

  const knowledge = {
    // Knowledge
    knowledgeSearch: (q: string) => get(`/api/knowledge/search-for-context?q=${encodeURIComponent(q)}`).then(j),
    /** Fill the missing knowledge vectors (the route's default, non-rebuild path). */
    knowledgeEmbeddingGenerate: () =>
      post('/api/knowledge/embedding/generate', {}).then(j) as Promise<{ embedded: number; total: number; remaining: number }>,
  }

  return { memoryAndVectors, lessons, knowledge }
}

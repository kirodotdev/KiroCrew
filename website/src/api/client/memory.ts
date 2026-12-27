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
import type { MemoryRecordQuery, MemoryRecord, MemoryRecordSelection, MemoryEditOperation, MemoryEditPreview, MemoryRecordRef, MemoryRecordRevision, MemoryRecordFacets, MemoryRecordFacetGroup, MemoryRecordSort, MemoryAuditQuery, MemoryAuditPage, MemoryStoreDecay, MemoryCopyJob, MemoryCopyJobReply } from '../../types/memoryEditing'
import type { ClientTransport } from './transport'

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
  // The box itself is a list of disc boxes, too long for a URL: `memoryRecords` sends it in a body.
  if (filters.box && filters.box_layout) params.set('box_layout', filters.box_layout)
  for (const kind of filters.box ? filters.box_kinds || [] : []) params.append('box_kinds', kind)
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

/** One earlier Crew instance of the account. `name` is `''` when its label is not safe to show. */
export type MemoryCloudRestoreInstance = { id: string; name: string; synced_at: number | null }
export type MemoryCloudRestoreList = { instances: MemoryCloudRestoreInstance[]; reason: string }
/** The held batch of this Crew, read from its sync state: `removals` memories the
 *  account confirmed deleted that are kept on this machine, which is what the
 *  apply deletes; `unconfirmed` more that an erase intends to delete and the
 *  account has not confirmed, which the apply never deletes; `batch` its id,
 *  which the apply sends back so a batch that changed since is not deleted, and
 *  `source` what held it. `deletions` is what the last pass kept in the account.
 *  Counts only. */
export type MemoryCloudSyncHeld = { removals: number; unconfirmed: number; deletions: number; batch: string; source: '' | 'listing' | 'erase' }

/** A box in layout units: `[x0, y0, x1, y1]`. */
export type GraphBbox = [number, number, number, number]
/** One disc's box in the build's frame, `[disc, x0, y0, x1, y1]`: what a box select sends. */
export type GraphDiscBox = [number, number, number, number, number]

/** `GET /api/memory/records`'s parameters as `POST /api/memory/records` takes them:
 *  a repeated parameter as a list, the box as its list of disc boxes. */
function recordBody(params: URLSearchParams, box: GraphDiscBox[]): Record<string, unknown> {
  const body: Record<string, unknown> = { box }
  for (const key of new Set(params.keys())) {
    const all = params.getAll(key)
    body[key] = all.length === 1 ? all[0] : all
  }
  return body
}
export type GraphKind = 'episode' | 'fact' | 'lesson'
export type GraphCluster = { id: number; x: number; y: number; r: number; count: number; label: string | null }
/** `layout` names the full build a reply was read from; a rebuild changes it and moves positions. */
/** A memory a graph search or recall lit: its place, its cluster and how well it matched. */
export type GraphMatch = { id: string; x: number; y: number; cluster: number; score: number }
export type GraphOverview = { status: 'ready' | 'building' | 'failed'; clusters?: GraphCluster[]; totals?: Partial<Record<GraphKind, number>>; bounds?: GraphBbox; layout?: string
  /** Moves whenever a node page could differ; an older gateway sends none. */
  revision?: string
  /** The token a later overview names its removals from (`gone_since`). */
  gone_at?: string
  /** Asked with `gone_since`: the ids of the memories that left the layout since
   *  that token, or null when the server cannot tell (reload the whole picture). */
  gone?: string[] | null
  /** While `building`: how far the layout build is, from 0 to below 1
   *  (memory_graph_progress.share). Absent before its first status write and
   *  from an older gateway. */
  progress?: number
  /** Beside `progress`, what the build's status file says: its phase, the
   *  store's row count, and `done`/`total` in a counted phase. */
  phase?: GraphBuildPhase; rows?: number; done?: number; total?: number
  /** While `ready`: the server's background catch-up of the layout, rows placed
   *  of rows to place (`total` null until counted), or `failed` once it failed.
   *  Absent when none runs, and from an older gateway. */
  catchup?: GraphCatchUp
  /** Passes of the catch-up, numbered per store: the last one that ended, and
   *  (on a `reconcile` read) the one that covers this read. */
  pass_done?: number; pass_asked?: number }
export type GraphCatchUp = { done?: number; total?: number | null; failed?: boolean }
/** A phase of a layout build (memory_graph_progress.PHASES). */
export type GraphBuildPhase = 'load' | 'read' | 'group' | 'name' | 'link' | 'save' | 'titles'
/** One dot of a dots page (`fields=dots`): what drawing it needs, no memory text. */
export type GraphDotRow = { id: string; kind: GraphKind; x: number; y: number; cluster: number; weight: number }
/** One node of a box page: `ref` and `record` open it in the Memories list. */
/** Characters a graph node's `label` is cut to by the server (`memory_graph_files.LABEL_CHARS`):
 *  a label this long was cut there. */
export const GRAPH_LABEL_CHARS = 80
export type GraphNodeRow = { id: string; kind: GraphKind; x: number; y: number; cluster: number; weight: number; label: string; ref: string; record: { kind: 'episode' | 'fact' | 'directive'; id: string }
  /** Related memories by embedding cosine, `[other id, cosine]`, both ways. */
  links?: [string, number][] }

function graphParams(store: string, extra: Record<string, string | string[] | undefined>): URLSearchParams {
  // `store` only when one is named, as `memoryStoreQuery` sends it: an explicit
  // store makes the request owner-only.
  const params = new URLSearchParams(store ? { store } : {})
  for (const [key, value] of Object.entries(extra)) {
    if (Array.isArray(value)) for (const v of value) params.append(key, v)
    else if (value !== undefined) params.set(key, value)
  }
  return params
}

/** A selection as the server takes it: `box_count` only labels the list's chip. */
function sentSelection<T extends MemoryRecordSelection>(selection: T): T {
  if (typeof selection !== 'object' || !selection || !('query' in selection) || !selection.query.filters?.box_count) return selection
  const { box_count: _count, ...filters } = selection.query.filters
  return { ...selection, query: { ...selection.query, filters } }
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

export function createMemoryEndpoints({ get, post, put, del, j, jfetch: fetch }: ClientTransport) {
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
    //
    // `base` is the text the editor loaded. The gateway writes only while the
    // document still holds it (else 409 `memory_document_changed`); with none it
    // compares against its own read, which the document always matches.
    saveMemoryPreferences: (content: string, store?: string, base?: string) => put('/api/memory/preferences' + memoryStoreQuery(store), { content, base }).then(j) as Promise<{ ok: boolean }>,
    memoryProjects: (store?: string) => fetch('/api/memory/projects' + memoryStoreQuery(store)).then(j) as Promise<{ content?: string; content_redacted?: boolean }>,
    saveMemoryProjects: (content: string, store?: string, base?: string) => put('/api/memory/projects' + memoryStoreQuery(store), { content, base }).then(j) as Promise<{ ok: boolean }>,
    memoryHistory: (store?: string) => fetch('/api/memory/history' + memoryStoreQuery(store)).then(j) as Promise<{ content?: string; content_redacted?: boolean }>,
    saveMemoryHistory: (content: string, store?: string, base?: string) => put('/api/memory/history' + memoryStoreQuery(store), { content, base }).then(j) as Promise<{ ok: boolean }>,
    memorySettings: () => fetch('/api/memory/settings').then(j),
    saveMemorySettings: (s: {history_idle_hours?: number; history_max_days?: number; pinned_memory?: 'off' | 'enforce'}) => put('/api/memory/settings', s).then(j) as Promise<{ ok: boolean }>,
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
    /** List the signed-in owner's sources for a new Crew. Never alters the parent. */
    memoryCloudRestoreInstances: () =>
      fetch('/api/memory/cloud-restore/instances?for_launch=1').then(j) as Promise<MemoryCloudRestoreList>,
    memoryCloudSyncHeld: () =>
      fetch('/api/memory/cloud-sync/held').then(j) as Promise<MemoryCloudSyncHeld>,
    /** The owner's answer to held removals: delete those memories on this machine. */
    applyMemoryCloudSyncHeld: (batch: string) =>
      post('/api/memory/cloud-sync/held/apply', { batch }).then(j) as Promise<MemoryCloudSyncHeld & { applied: number }>,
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
    /** A graph box select (`filters.box`) goes as a POST: its disc boxes outgrow a URL. */
    memoryRecords: (store: string, query: MemoryRecordQuery, offset = 0, limit = 50, view: MemoryRecordView = {}) => {
      const params = memoryRecordParams(store, query, offset, limit, view)
      const box = query.filters?.box
      return (box ? post('/api/memory/records', recordBody(params, box)) : fetch('/api/memory/records?' + params)).then(j) as Promise<{ entries: MemoryRecord[]; total: number; has_more: boolean; removed?: number; facets?: MemoryRecordFacets; hidden?: number; decay?: MemoryStoreDecay }>
    },
    memoryEditPreview: (store: string, selection: MemoryRecordSelection, operation: MemoryEditOperation) =>
      post('/api/memory/bulk/preview', { store: store || 'default', selection: sentSelection(selection), operation }).then(j) as Promise<MemoryEditPreview>,
    memoryEditPreviewPage: (store: string, previewId: string, offset: number) =>
      post('/api/memory/bulk/preview', { store: store || 'default', preview_id: previewId, offset }).then(j) as Promise<MemoryEditPreview>,
    memoryRecordsRefresh: (store: string, items: MemoryRecordRef[]) =>
      post('/api/memory/records/refresh', { store: store || 'default', items }).then(j) as Promise<{ entries: MemoryRecord[]; missing: MemoryRecordRef[] }>,
    memoryQuerySelectionRefresh: (store: string, selection: Extract<MemoryRecordSelection, { query: MemoryRecordQuery }>) =>
      post('/api/memory/records/refresh', { store: store || 'default', selection: sentSelection(selection) }).then(j) as Promise<{ matched_count: number }>,
    memoryRecordHistory: (store: string, record: MemoryRecordRef, limit = 25, offset = 0) =>
      fetch('/api/memory/records/history?' + new URLSearchParams({ store: store || 'default', kind: record.kind, id: record.id, limit: String(limit), ...(offset ? { offset: String(offset) } : {}) })).then(j) as Promise<{ entries: MemoryRecordRevision[]; has_more: boolean; current_revision: number }>,
    memoryEditApply: (store: string, previewId: string) =>
      post('/api/memory/bulk/apply', { store: store || 'default', preview_id: previewId }).then(j) as Promise<{ ok: true; changed_count: number }>,
    memberMemoryPage: (store: string, kind: 'semantic' | 'episodic', offset: number, query = '') =>
      fetch('/api/memory/' + kind + '?store=' + encodeURIComponent(store) + '&limit=100&offset=' + offset + (query ? '&q=' + encodeURIComponent(query) : '')).then(j),
    /** Copy explicit items (at most 50) into a bot's memory, without overwrite. */
    memorySeed: (sourceStore: string, store: string, items: { kind: 'fact' | 'directive' | 'episode'; id: string }[]) =>
      post('/api/memory/seed', { source_store: sourceStore, store, items }).then(j) as Promise<{
        partial?: boolean
        results: { outcome: 'imported' | 'existing' | 'rejected' | 'unconfirmed' | 'not_attempted' | 'unavailable'; id?: string; reason?: string; code?: string }[]
        imported?: number
        existing?: number
        failed?: { kind: MemoryRecordRef['kind']; id: string; reason: string }[]
      }>,
    /** The copy jobs a bot's memory keeps (`memory_copy_job`), newest first. */
    memoryCopyJobs: (store: string) =>
      fetch('/api/memory/copy-jobs?' + new URLSearchParams({ store })).then(j) as Promise<{ jobs: MemoryCopyJob[]; epoch: string }>,
    /** One press of Copy: the server records the selection and the source's cutoff in one write.
     *  The same `actionId` sent again returns the same job, so a retry is safe.
     *  `epoch` is the target's copy epoch the page read (`''` before its first copy). */
    memoryCopyJobStart: (sourceStore: string, store: string, actionId: string, epoch: string, what: { items: { kind: 'fact' | 'directive' | 'episode'; id: string }[] } | { selection: Extract<MemoryRecordSelection, { query: MemoryRecordQuery }> }) =>
      post('/api/memory/copy-jobs/start', {
        source_store: sourceStore, store, action_id: actionId, epoch,
        ...('items' in what ? { items: what.items } : { selection: sentSelection(what.selection) }),
      }).then(j) as Promise<MemoryCopyJobReply>,
    /** Every copy a memory sent, in every bot's memory that holds one, finished ones too.
     *  The server answers a page of stores at a time; this reads each page in turn by its
     *  `cursor`, so the caller gets every target in one list. */
    memoryCopyJobsOutgoing: async (store: string) => {
      type Page = { store: string; targets: { store: string; jobs: MemoryCopyJob[]; error?: string; name?: string; epoch?: string }[]; cursor?: string | null }
      const read = (cursor?: string) => fetch('/api/memory/copy-jobs/outgoing?' + new URLSearchParams({ store, ...(cursor ? { cursor } : {}) })).then(j) as Promise<Page>
      const first = await read()
      if (!first.cursor) return first
      const targets = [...first.targets]
      for (let cursor: string | null | undefined = first.cursor; cursor;) {
        const page = await read(cursor)
        targets.push(...page.targets)
        cursor = page.cursor && page.cursor > cursor ? page.cursor : null
      }
      return { store: first.store, targets }
    },
    /** Undo the job's unchanged copies, stopping it first while it copies; named by the run the
     *  page showed, so `stale` means an Undo already began. */
    memoryCopyJobUndo: (job: MemoryCopyJob) =>
      post('/api/memory/copy-jobs/undo', { store: job.target_store, job_id: job.job_id, run: job.run, epoch: job.store_epoch }).then(j) as Promise<MemoryCopyJobReply>,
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
    /** The server-built layout of every memory in a store (`memory_graph_layout_api`). */
    /** `reconcile` asks the server to reconcile the layout whatever the store's stamps say (the graph tab's Refresh). */
    /** `poll`: the progress poll while the server catches up, which asks the server for no catch-up of its own. `goneSince`: an earlier `gone_at`, so the answer names what left since (`gone`). */
    memoryGraphOverview: (store: string, opts: { reconcile?: boolean; poll?: boolean; goneSince?: string } = {}) =>
      fetch('/api/memory/graph/overview?' + graphParams(store, { reconcile: opts.reconcile ? '1' : undefined, poll: opts.poll ? '1' : undefined, gone_since: opts.goneSince })).then(j) as Promise<GraphOverview>,
    memoryGraphNodes: (store: string, bbox: GraphBbox, opts: { kinds?: string[]; cursor?: string | null; limit?: number; poll?: boolean } = {}) =>
      fetch('/api/memory/graph/nodes?' + graphParams(store, { bbox: String(bbox), kind: opts.kinds, cursor: opts.cursor || undefined, limit: opts.limit ? String(opts.limit) : undefined, poll: opts.poll ? '1' : undefined })).then(j) as Promise<{ status: string; nodes: GraphNodeRow[]; cursor: string | null; layout?: string }>,
    /** The dots in a box: id, kind, place, topic and weight only (`fields=dots`), what the
     *  graph's stored picture is read from. A view's titles, links and records come from `memoryGraphNodes`. */
    memoryGraphDots: (store: string, bbox: GraphBbox, opts: { cursor?: string | null; signal?: AbortSignal; poll?: boolean } = {}) =>
      fetch('/api/memory/graph/nodes?' + graphParams(store, { bbox: String(bbox), fields: 'dots', cursor: opts.cursor || undefined, poll: opts.poll ? '1' : undefined }), { signal: opts.signal }).then(j) as Promise<{ status: string; nodes: GraphDotRow[]; cursor: string | null; layout?: string }>,
    /** What the list lists for `q` in `mode`: a word match scores 1, a meaning match its `match`. */
    memoryGraphSearch: (store: string, q: string, opts: { kinds?: string[]; mode?: 'words' | 'meaning' } = {}) =>
      fetch('/api/memory/graph/search?' + graphParams(store, { q, kind: opts.kinds, mode: opts.mode === 'meaning' ? 'meaning' : undefined })).then(j) as Promise<{ status: string; matches: GraphMatch[]; total: number; meaning?: boolean; layout?: string }>,
    /** How many memories each disc holds inside its own box (in the build's frame). */
    memoryGraphSelect: (store: string, boxes: GraphDiscBox[], kinds?: string[], q?: string, mode?: 'words' | 'meaning') =>
      post('/api/memory/graph/select?' + graphParams(store, {}), { boxes, ...(kinds ? { kinds } : {}), ...(q ? { q } : {}), ...(q && mode === 'meaning' ? { mode: 'meaning' } : {}) }).then(j) as Promise<{ status: string; count: number; layout?: string }>,
    consolidateMemory: (key: string, includeHistory: boolean) => post('/api/memory/consolidate', { key, include_history: includeHistory }).then(j),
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
    /**
     * `slot`: the chat the result goes into (`null` for a chat not opened yet);
     * the search then reads only what its agent may. Omitted only for a search
     * that goes into no chat.
     */
    knowledgeSearch: (q: string, slot?: string | null) =>
      get(`/api/knowledge/search-for-context?q=${encodeURIComponent(q)}${slot === undefined ? '' : `&slot=${encodeURIComponent(slot ?? '')}`}`).then(j),
    /** Fill the missing knowledge vectors (the route's default, non-rebuild path). */
    knowledgeEmbeddingGenerate: () =>
      post('/api/knowledge/embedding/generate', {}).then(j) as Promise<{ embedded: number; total: number; remaining: number }>,
  }

  return { memoryAndVectors, lessons, knowledge }
}

export type MemoryRecordKind = 'fact' | 'directive' | 'episode'
/** The facet groups `GET /api/memory/records` filters on (`memory_record_facets.FACET_GROUPS`). */
export type MemoryRecordFacetGroup = 'category' | 'applies' | 'scope' | 'source' | 'surface' | 'crew' | 'tag' | 'strength'
/** Facet filters plus the confidence range; part of the query, so "select all
 *  matching" reaches exactly the filtered rows. */
export type MemoryRecordFilters = Partial<Record<MemoryRecordFacetGroup, string[]>> & { conf_min?: number; conf_max?: number
  /** Exactly these records (`memory_record_facets.record_ref`): a graph selection. */
  ref?: string[]
  /** A date range on the sort's time, as UTC ISO: `since` is inclusive, `until` exclusive. */
  since?: string; until?: string; date_field?: 'updated' | 'created'
  /** Every record the memory graph places in these boxes (one per disc, `[disc, x0, y0, x1, y1]`
   *  in the layout's build frame), of `box_kinds` when set. */
  box?: [number, number, number, number, number][]; box_layout?: string; box_kinds?: string[]
  /** How many records the box held when it was picked: the chip's count, never sent. */
  box_count?: number }
export type MemoryRecordQuery = {
  q: string; kind: MemoryRecordKind | 'all'; filters?: MemoryRecordFilters
  /** A graph box over a search by meaning: the box is the ids the graph lights by meaning (a copy only). */
  meaning?: true
}
export type MemoryRecordSort = 'updated' | 'created' | 'confidence' | 'importance' | 'strength' | 'key' | 'match'
/** Per group, how many rows each value would list (`kind` counts ignore the kind). */
export type MemoryRecordFacets = Record<'kind' | MemoryRecordFacetGroup, Record<string, number>>
export type MemoryRecord = {
  kind: MemoryRecordKind; id: string; key?: string; value_json?: unknown; text: string
  source?: string; updated_at?: string; created_at?: string; derived_from?: string
  /** A fact's or lesson's confidence, or an experience's importance (one stored column). */
  importance?: number | null
  /** An experience's tags, as stored (a JSON list). */
  tags?: string
  /** The word match score, on a `sort=match` page. */
  match?: number
  /** A V1 experience's strength in recall today (`memory_decay.record_decay`). */
  decay?: MemoryRecordDecay
  revision: string
  /** Forgotten, and listed only for the proposal pending on it (`memory_edit._rows` reviewable). */
  removed?: boolean
  metadata?: { revision?: number; category?: string; subject?: string; predicate?: string; status?: string; source_ref?: string; email_addresses?: string[]; pending_conflicts?: number }
}
export type MemoryStrengthState = 'strong' | 'fading' | 'faded'
/** Recall's score for the row at an exact match, and what sets it. */
export type MemoryRecordDecay = {
  strength: number
  /** The strength on the day it was written: 0.7 + 0.3 × importance. */
  start: number
  /** Per day; from `memory.decay_rates` for `rate_tag`, else the default. */
  rate: number; rate_tag: string | null
  days_old: number
  /** Days until it is under the fade line: 0 once it is, null when it never will be. */
  days_to_line: number | null
  state: MemoryStrengthState
}
/** The store's fade rates and line (`memory_decay.store_decay`); V1 stores only. */
export type MemoryStoreDecay = {
  fade_line: number
  /** The importance the per-rate lines are about, and its strength on the day it is written. */
  importance: number; start: number
  /** Each rate, and the age at which that row is first under the line (null: never). */
  rates: { tag: string | null; rate: number; days_to_line: number | null }[]
}
export type MemoryRecordRef = { kind: MemoryRecordKind; id: string }
export type MemoryRecordSelection = { items: (MemoryRecordRef & { revision: string })[] }
  | { query: MemoryRecordQuery; exclude: MemoryRecordRef[] }
export type MemoryEditOperation = { type: 'replace_text'; find: string; replacement: string; match_case?: boolean }
  | { type: 'set'; value?: unknown; text?: string } | { type: 'forget' } | { type: 'restore'; revision_id: number }
export type MemoryEditPreview = {
  preview_id: string; expires_at: string; matched_count: number; changed_count: number; unchanged_count: number
  entries: { before: MemoryRecord; after: MemoryRecord | null; operation?: 'resolve' | 'correct' | 'forget' | 'restore' }[]
  preview_offset: number; preview_limit: number; preview_has_more: boolean; warnings: string[]
}
export type MemoryRecordRevision = { id: number; revision: number; base_revision: number; status: string; operation: string; source: string; before_json: string | null; after_json: string | null; metadata_json: string; created_at: string }

/** A row of the store's write log (`memory_events`), as `memory_audit.list_events` returns it. */
export type MemoryAuditEvent = {
  id: number; event_type: string; memory_type: string; memory_key: string | null
  old_value: string | null; new_value: string | null; source: string | null; created_at: string
  kind: MemoryRecordKind
}
export type MemoryAuditGroup = 'event' | 'kind' | 'source'
export type MemoryAuditQuery = { q: string; order: 'asc' | 'desc'; filters: Partial<Record<MemoryAuditGroup, string[]>>; since?: string; until?: string }
export type MemoryAuditPage = { events: MemoryAuditEvent[]; total: number; has_more: boolean; facets: Record<MemoryAuditGroup, Record<string, number>> }
/** A copy job's phase, as its target store keeps it (`memory_copy_job`). */
export type MemoryCopyPhase = 'running' | 'done' | 'undoing' | 'undone' | 'ended' | 'undo_ended'
/** Why a copy or an undo ended before its end, or why Undo cannot run now. */
export type MemoryCopyReason = 'source_gone' | 'source_unavailable' | 'source_restored' | 'target_unavailable' | 'provider_active' | 'bot_deleted' | 'restored' | 'disk_full' | 'repeated_error'
/** One copy job (`GET /api/memory/copy-jobs`). Every count is kept on the job's
 *  row by the step that settled it, never added up by a page. The gateway copies
 *  and undoes it to the end; a page only sends Start and Undo (naming `run` and
 *  the target's `store_epoch` it read). */
export type MemoryCopyJob = {
  /** The target's copy epoch now; a restore or a bot delete changes it. Undo sends it back. */
  store_epoch: string
  /** Why Undo is missing now from a finished job that still holds copies (a provider, a memory no bot uses, a deleted bot). */
  blocked: MemoryCopyReason | null
  /** Another copy of the same pair is running, so this one cannot undo now. */
  pair_busy: boolean
  /** How far the copy got through what it reads (its source's rowids up to the cutoff,
   *  or a named list's entries), of `span`: progress, not a count of memories. */
  checked: number
  span: number
  /** `checked` as a whole percent of `span`; 100 once the copy read everything. */
  percent: number
  /** A "select all matching" copy: memories added to the source after it started are not copied. */
  cutoff: boolean
  job_id: string
  /** The client-made id of the press that started it. */
  action_id: string
  source_store: string
  target_store: string
  phase: MemoryCopyPhase
  version: number
  /** The start of an undo begins a new run. */
  run: number
  /** Its number among the copies from this source to this target. */
  seq: number
  /** Bumped by every write, so a page keeps the newest of two reads. */
  revision: number
  /** Why it ended before its end (`state` is `ended`); null otherwise. */
  reason: MemoryCopyReason | null
  /** Once an undo starts: why the copy itself ended before its total, else null. */
  copy_reason?: MemoryCopyReason | null
  copied: number
  /** The target already held the same memory (same key and value, or the same text). */
  existing: number
  /** The target holds the key with another value, or forgot it: it keeps its own. */
  kept_own: number
  /** Selected rows the source forgot after the copy started, before it reached them. */
  deleted: number
  failed: number
  /** Why the job's row reads as it does, from the server (`memory_copy_job._state`). */
  state: 'copying' | 'undoing' | 'done' | 'undone' | 'ended'
  /** The buttons that would succeed now, from the server (`view_actions`): Undo or none. */
  actions: 'undo'[]
  /** When the copy started: also its cutoff. */
  started_at?: string
  /** The undo's outcome per copy; `left` is copies it has not reached yet. */
  undo: { forgot: number; kept: number; absent: number; unchecked: number; left: number }
  /** ISO-8601 UTC of the job's last write. */
  updated_at?: string
}
/** Every copy-job route's reply: the job as committed, and whether the request named an old run. */
export type MemoryCopyJobReply = { store: string; job: MemoryCopyJob; stale: boolean; epoch: string }

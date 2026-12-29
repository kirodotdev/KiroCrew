export interface KnowledgeItem {
  id: string
  title: string
  summary?: string
  item_type: string
  status: string
  tags?: string
  content?: string
  created_at: string
  updated_at: string
  namespace?: string
  source_id?: string
  entities?: Entity[]
  relations?: Relation[]
  source_locations?: SourceLocation[]
  _score?: number
  _match_type?: string
  _file_path?: string
}

export interface Entity {
  id: string
  name: string
  entity_type: string
  description?: string
}

export interface Relation {
  id: string
  source_id: string
  target_id: string
  relation_type: string
  weight?: number
  source_name?: string
  target_name?: string
}

export interface SourceLocation {
  item_id: string
  source_id: string
  section_title?: string
  chunk_range?: string
  /** The source's display name. */
  source_name?: string | null
  /** The cited file within a folder or vault source. */
  file_path?: string
  /** The cited artifact's display name, shown as is: it may hold a slash. */
  artifact_name?: string
}

/**
 * Per-source indexing progress and the Kiro requests still owed for it.
 *
 * Indexing draws billed Kiro requests sweep after sweep while files remain, so
 * these counters are what make that ongoing cost visible before it lands on a
 * bill. One model call is one billed request, which is why the UI denominates
 * the figure in requests: `estimated_llm_calls_remaining` keeps the engine-side
 * name, but it is the same quantity the bill counts. It is an order-of-magnitude
 * estimate, not a bound the sweep enforces.
 *
 * The four file counters are a strict partition of `files_total` — every file is
 * in exactly one of done / failed / skipped / pending. Deliberately kept that way
 * rather than pre-combining them: "how far along is this" is a presentation
 * question with more than one defensible answer, and a caller that wants a
 * different split (say, treating skipped as unresolved) can compute it. The
 * sources list adds `files_done + files_skipped` for its fraction and shows
 * `files_failed` separately.
 */
export interface SourceSpend {
  files_total: number
  files_done: number
  files_failed: number
  files_skipped: number
  files_pending: number
  chunks_embedded: number
  /** `null` when the size stats could not run: the source's folder sits on a
   * mount whose probes are stuck, so the list answers without an estimate. */
  estimated_llm_calls_remaining: number | null
}

export interface Source {
  id: string
  name: string
  source_type: string
  uri?: string
  sync_status: string
  last_synced?: string
  item_count?: number
  properties?: string | Record<string, unknown>
  /** bedrock_kb rows only: whether a search would query this row now. False
   *  when its registration was made under an account the current grant no
   *  longer confirms; absent on every other type. */
  searchable?: boolean
  /** bedrock_kb rows only, when `searchable` is false: `other_account` when the
   *  gateway's own registration of this row names another AWS account than
   *  the current grant (remove and add again fixes it); `unknown` otherwise. */
  searchable_reason?: 'other_account' | 'unknown'
  /** bedrock_kb rows only, while `searchable`: the outcome of the last search
   *  that reached this row since the gateway started. `refused` means the
   *  consent check turned it away before any request (an account it could
   *  not confirm, as with expired credentials); `error` means a request or
   *  the client setup failed. */
  last_search?: { outcome: 'ok' | 'refused' | 'error'; at: string }
  summary_topic?: string
  summary_themes?: string
  spend?: SourceSpend
  /** Set when it holds documents whose end did not fit in the library. The line
   *  figures come only for a source of one document. */
  partial?: { documents: number } & PartialLines | null
  /** False when the gateway refuses Sync (409 source_not_syncable), e.g. the Auto-added source. */
  syncable?: boolean
  /** True while a folder scan of this source runs. sync_status reads 'synced'
   *  once the scan's first file lands, so this is what says the counts still move. */
  scanning?: boolean
  /** Who reads it: null or absent is Global (every bot); else the one bot's member id. */
  audience?: string | null
  /** The name of the bot in `audience`, or null when it is Global or that bot is gone. */
  audience_bot?: string | null
}

/** How far a partly indexed document is stored. `indexed_lines` is 0 when the cut
 *  falls inside its first line. */
export interface PartialLines {
  indexed_lines?: number
  document_lines?: number
}

export interface SourceFileInfo extends PartialLines {
  file_path: string
  status: 'pending' | 'scanning' | 'done' | 'deduped' | 'failed' | 'skipped'
  error_message?: string | null
  mtime: number
  item_count: number
}

export interface SourceFilesResponse {
  files: SourceFileInfo[]
  total: number
  done: number
  failed: number
  skipped: number
}

export interface GraphData {
  nodes: { id: string; name: string; type: string }[]
  edges: { source: string; target: string; type: string; weight?: number }[]
}

export interface NamespaceInfo {
  name: string
  count: number
}

export interface IngestionJob {
  name: string
  status: 'uploading' | 'done' | 'error'
  /** Audience to restore for a retry; undefined means Global. */
  bot?: string
  /** The failure message, when the upload failed with one. */
  error?: string
}

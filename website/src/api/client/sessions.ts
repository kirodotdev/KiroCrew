/**
 * Agent sessions under /api/sessions: restarting every session runtime, the
 * per-session memory and CPU readout, and stored transcript history (list,
 * search, detail, delete, clear).
 */

import type { ClientTransport } from './transport'
import { CONFIRM_IRREVERSIBLE_HEADER } from '../sharedCrewInvites'
import type { CrewBoardAction, CrewBoardActionResult, WorkBoardResponse, WorkerGuidanceState } from '../crewBoard'

export const SEARCH_MIN_CHARS = 2  // backend session search threshold (must match kiro_crew.history.SEARCH_MIN_CHARS)

/** One file in the consolidated session archive, as `/api/session/archive` lists it. */
export interface ArchiveEntry {
  name: string
  key: string
  stamp: string
  size: number
  mtime: number
}

/** The filters `GET /api/sessions/search/messages` reads. */
export interface MessageSearchParams {
  q: string
  agent?: string
  role?: '' | 'user' | 'assistant'
  /** Epoch seconds: keep chats last modified at or after this. */
  since?: number
}

/** One matching message; `ts` and `mid` are what the chat's deep-link jump resolves. */
export interface MessageSearchHit {
  index: number
  role: 'user' | 'assistant'
  ts?: string
  mid?: string
  snippet: string
  /** `[start, end]` spans of `snippet` the query matched, in UTF-16 units. Absent from an older gateway. */
  marks?: Array<[number, number]>
}

export interface MessageSearchResult {
  key: string
  title?: string
  agent?: string
  modified?: number
  open?: boolean
  hits: MessageSearchHit[]
  hit_count: number
}

export interface MessageSearchResponse {
  results: MessageSearchResult[]
  /** Bots of every chat the ranking matched, before the filters cut the list. */
  agents?: string[]
  /** Present when the scan window left older chats out. */
  scan?: { searched: number; total: number }
}

/** `GET /api/sessions/{key}/preview`: the newest rows of a stored session, display-rendered. */
export interface SessionPreview {
  key: string
  title: string
  /** At most the newest page of the transcript; `has_more` says whether older rows exist. */
  messages: { role: string; content: string; meta?: Record<string, unknown> }[]
  has_more: boolean
}

export function createSessionsEndpoints({ get, post, del, j, jfetch: fetch, sendResponseAuthRecovery, jCrewBoard }: ClientTransport) {
  const runtimes = {
    restartSessions: () =>
      post('/api/sessions/restart').then(j) as Promise<{
        ok: boolean
        sessions_reset: number
        mcp_synced: number
        /** false when the MCP reconcile FAILED before the restart: sessions did
         *  restart, but against a config that may not match the sources. */
        mcp_sync_ok: boolean
        /** null when no shared MCP server is served (or no broker can run
         *  here), or for a caller other than the owner's dashboard; false when
         *  the broker did not come back or failed to start, so the shared
         *  servers' restart cannot be confirmed. */
        mcp_broker_restarted?: boolean | null
        /** The shared servers whose restart cannot be confirmed. */
        mcp_not_restarted?: string[]
      }>,
    sessionsMemory: () => fetch('/api/sessions/memory').then(j) as Promise<{
      sessions: {
        key: string; title: string; slot_key: string; untitled: boolean
        agent: string; pid: number | null; owns_runtime: boolean; prompts: number
        channel: string
        /**
         * Live sessions sharing this row's runtime; 1 when exclusive. Optional
         * because an older gateway does not send it — absent reads as exclusive,
         * which is the pre-sharing shape rather than a guess in either direction.
         */
        sharers?: number
        rss_mb: number | null; procs: number | null; mcp: number | null
        /**
         * MCP servers the runtime's harness starts from its own config beside the
         * ones Kiro Crew mounts (Codex's `config.toml`), by name. Optional because
         * an older gateway does not send it.
         */
        config_mcp?: string[]
        /** How many more such servers the runtime starts than `config_mcp` names. */
        config_mcp_more?: number
        cpu_cores: number | null; uptime_s: number | null
        credits: number | null; turns: number | null
        /**
         * The session that opened this one through session_create, as the child's
         * own crew log records it; null for a session nobody created. `key` is the
         * creator's live session key when it is running (the edge the table nests
         * on) and null when it is not, so the citation outlives the creator.
         *
         * `ancestor` is true when `key` is the nearest OPEN ancestor instead of the
         * creator in `slot`, which happens once the creator itself closes: the row
         * nests under the session that owns the run and the citation still names the
         * creator that is gone.
         */
        parent: { slot: string; key: string | null; ancestor?: boolean; title?: string } | null
      }[]
      tasks: {
        id: string; task: string; agent: string; parent: string
        /** The key a nested task names as its `parent`. Absent from an older gateway. */
        session_key?: string
        rss_mb: number; peak_rss_mb: number; cpu_cores: number
        procs: number | null; mcp: number | null
        /** Credits the live run has burned so far; null while none. Absent from an older gateway. */
        credits?: number | null
        started_at: number; shared: boolean; pid: number | null; sampled: boolean
      }[]
      totals: {
        rss_mb: number; runtimes: number; host_mb: number | null
        host_pct: number | null; rss_is_upper_bound: boolean
        /**
         * Whether the store held more session logs than the lineage scan admits
         * (`lineage_cap`), on this sample; false within the cap or with the crew
         * log off (cap 0 then). The live sessions' logs are read first, so what
         * went unread is closed sessions' logs: no row on this page is affected.
         * A fact, not a count: counting would mean walking the whole store.
         */
        lineage_over_cap: boolean
        lineage_cap: number
        /**
         * Everything the product runs on this host, by part, so the page's total
         * is comparable with the OS's own figure for the app. `rss_mb` above
         * stays the sessions' own total. Null when the breakdown could not be
         * taken; absent from an older gateway.
         */
        breakdown?: {
          total_mb: number
          host_pct: number | null
          /** True when some part could not be measured, so the total leaves it out. */
          partial: boolean
          categories: {
            /** `sessions`, `warm_pool`, `other_agents`, `mcp_gateway`, `gateway`, `gateway_helpers`, `desktop`. */
            id: string
            /** null when this part cannot be measured on this host. */
            mb: number | null
            /** null when processes cannot be counted on this host. */
            procs: number | null
            /** The largest executables in this part, by base name. */
            top: { name: string; procs: number; mb: number }[]
          }[]
        } | null
      }
      history: { t: number; mb: number }[]
    }>,
  }

  const history = {
    // Sessions (history)
    // `excludeOpen` drops sessions already open as a tab — for the sidebar's
    // Older-sessions pane, which is the complement of the tab list above it.
    // `userOnly` drops machine namespaces (`subagent_`, `wf_`, …), whose transcripts
    // have no title and so render their own storage key as one. NOT `taskrunner_`: that
    // namespace also holds real conversations, so the server keeps it listed.
    // Both off by default: every other caller wants the full inventory.
    // `folderId` keeps the sessions filed in exactly that folder, newest close
    // first, for a folder menu's Recently closed submenu.
    sessions: (limit = 30, offset = 0, preview = false, excludeOpen = false, userOnly = false, folderId?: string) => fetch('/api/sessions?limit=' + limit + '&offset=' + offset + (preview ? '&preview=1' : '') + (excludeOpen ? '&exclude_open=1' : '') + (userOnly ? '&user_only=1' : '') + (folderId ? '&folder_id=' + encodeURIComponent(folderId) : '')).then(j),
    // `folderId` scopes the search to that folder and every folder nested under it.
    /** `window` N > 0 scores the N-th scan window past the newest sessions. */
    sessionsSearch: (q: string, limit = 50, folderId?: string, window = 0) => fetch('/api/sessions/search?q=' + encodeURIComponent(q) + '&limit=' + limit + (folderId != null ? '&folder_id=' + encodeURIComponent(folderId) : '') + (window > 0 ? '&window=' + window : '')).then(j),
    // Search all chats: every matching message, grouped by chat, with optional
    // bot, speaker and date filters (`GET /api/sessions/search/messages`).
    sessionsSearchMessages: (params: MessageSearchParams, signal?: AbortSignal) => {
      const qs = new URLSearchParams({ q: params.q })
      if (params.agent) qs.set('agent', params.agent)
      if (params.role) qs.set('role', params.role)
      if (params.since !== undefined) qs.set('since', String(params.since))
      return fetch('/api/sessions/search/messages?' + qs, signal ? { signal } : undefined)
        .then(j) as Promise<MessageSearchResponse>
    },
    // Every transcript, open or closed, minted under one short name (`chat-7`),
    // oldest first. A slot number is reused across gateway generations, so one
    // name can match several.
    sessionsNamed: (name: string) => fetch('/api/sessions?limit=200&name=' + encodeURIComponent(name))
      .then(j) as Promise<{ sessions: Array<{ key: string; title?: string }> }>,
    // The consolidated session archive (redacted before it is served). The list
    // is JSON; `j` parses it and runs auth recovery like every other read here.
    sessionArchiveList: () =>
      fetch('/api/session/archive').then(j) as Promise<{ archives: ArchiveEntry[] }>,
    // One archive file, returned as JSONL TEXT — so this reads the raw `Response`
    // itself (`j` is JSON-only and would throw on it) and runs the same auth
    // recovery a `j` call gets via `sendResponseAuthRecovery`, exactly as the
    // chat-core send does for its own raw receipt. `jfetch` (the `fetch` alias
    // here) journals a transport rejection with this route + method, so a network
    // drop carries its endpoint into the Ask-agent hand-off (#18723). A non-2xx
    // is handed back raw for the caller to read, matching the page's own `!r.ok`
    // handling; the abort signal rides through for the superseded-open case.
    sessionArchiveRead: (name: string, signal?: AbortSignal) =>
      fetch('/api/session/archive/' + encodeURIComponent(name), signal ? { signal } : undefined)
        .then(sendResponseAuthRecovery),
  }

  const historyDetail = {
    sessionDetail: (key: string) => fetch('/api/sessions/' + encodeURIComponent(key)).then(j),
    // One session's key and title, or null when no transcript exists (the
    // route's 404). A cheap per-key probe: it reads no transcript body. `key` is
    // the transcript stem, which is what a resume takes.
    sessionMeta: (key: string) => fetch('/api/sessions/' + encodeURIComponent(key) + '/meta')
      .then(r => (r.status === 404 ? null : j(r))) as Promise<{ key: string; title?: string } | null>,
    // The newest page of a stored session, read WITHOUT reopening it: no `closed`
    // flag cleared, no slot created. The Older Sessions preview reads this;
    // reopening stays `resumeChatSlot`.
    sessionPreview: (key: string, signal?: AbortSignal) => fetch('/api/sessions/' + encodeURIComponent(key) + '/preview', signal ? { signal } : undefined)
      .then(j) as Promise<SessionPreview>,
    deleteSession: (key: string) => del('/api/sessions/' + encodeURIComponent(key)).then(j),
    // The person's delete of a chat an app's page asked for: the gateway holds it to the
    // app's `permissions.chatLaunch`. A chat that is already gone is no failure.
    deleteAppChat: (key: string, app: string) =>
      del('/api/sessions/' + encodeURIComponent(key) + '?app_launch=' + encodeURIComponent(app))
        .then(r => (r.status === 404 ? null : j(r))),
    // Deleting every session cannot be undone; the caller's own dialog confirmed it.
    clearSessions: (userOnly = false) =>
      del('/api/sessions' + (userOnly ? '?user_only=1' : ''), undefined, undefined, CONFIRM_IRREVERSIBLE_HEADER).then(j),
  }

  const crewBoard = {
    /**
     * The Crew page's work-item board for ONE conductor.
     *
     * A MASKED projection over the work ledger, deliberately not the conductor's
     * own `/api/work-ledger` route: that path is in the gateway's strict-internal
     * list (MCP callers only) and its rows carry `worker_session_key`, which may
     * not reach a browser. Spelled `/api/crew-board` rather than under
     * `/api/work-ledger/` because that list matches by PREFIX, so a sub-path would
     * silently inherit MCP-only auth and 403 every call from here.
     */
    crewBoard: (conductor: string, signal?: AbortSignal) =>
      get(`/api/crew-board?conductor=${encodeURIComponent(conductor)}`, undefined, signal).then(jCrewBoard) as Promise<WorkBoardResponse>,
    /**
     * Act on one ORPHANED item. The worker session key is never sent and never
     * returned: the server resolves it from the store, which is what lets this call
     * stop a session the masked read deliberately does not name. A non-orphaned
     * item answers 409, so a click made from a stale poll is refused rather than
     * quietly doing nothing. A `dismiss` names the report it sets aside
     * (`reportId`), so a newer ask filed since the last poll is refused, not hidden.
     */
    crewBoardAction: (conductor: string, itemId: string, action: CrewBoardAction, reportId?: string) =>
      post('/api/crew-board/action', { conductor, item_id: itemId, action, ...(reportId ? { report_id: reportId } : {}) })
        .then(j) as Promise<CrewBoardActionResult>,
    /** The worker guidance files one conductor chat is offered, read-only
     *  (`worker_guidance.py`; 404 `guidance_off_in_lts` in the LTS edition). */
    workerGuidance: (conductor: string, signal?: AbortSignal) =>
      get(`/api/crew-board/guidance?conductor=${encodeURIComponent(conductor)}`, undefined, signal).then(j) as Promise<WorkerGuidanceState>,
  }

  return { runtimes, history, historyDetail, crewBoard }
}

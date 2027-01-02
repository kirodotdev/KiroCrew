/**
 * The live chat-slot wire under /api/chat: slot list, detail, create and
 * delete, turn control and the message queue, side conversations,
 * fork/variant/regenerate/rewind, intent summaries, Slack and channel-mirror
 * links, the send wire, and the composer autocomplete read.
 */

import type { ChatMessage, ChatSlot, ChatSlotDetailResponse, CrewPause, CrewTimeline, CrewWorker, CrewWorkerRecap, SideSnapshot } from '../../types'
import type { SessionSummary } from '../../types/sessionSummary'
import type { DynamicDashboardCard } from '../../types/dynamicDashboard'
import { getStoredConsent } from '../../utils/themeConsent'
import { chatSlotDetailPath } from '../chatSlotPaths'
import { isLookPreviewFrame } from '../../utils/lookPreview'
import { lookPreviewSlotDetail, lookPreviewSlots } from '../../utils/lookPreviewFixtures'
import { resolveDefaultMemoryMode } from '../queryClient'
import { TAB_ID } from '../tabId'
import { takeSessionFolderNotice } from '../../lib/sessionFolderNotice'
import { takeDefaultModeRefused } from '../../lib/defaultModeNotice'
import { clearCrewSteerNotice, noteCrewSteerReceipt } from '../../lib/crewSteerNotice'
import { activeLocale } from '../../i18n/format'
import { ApiError } from '../apiError'
import { isEmbedCursor, mergeEmbedRead } from '../../app-sdk/embedIncrementalRead'
import { nextPromptAboveRead, notePromptAbove } from '../promptAbove'
import { asFirstScreenRead, asFrontRead, inBackgroundRead, keepReadLine } from '../readGate'
import { readAfterRenewal } from '../readAfterRenewal'
import { earlyNeedsRenewal, takeEarlyChat } from '../earlyChat'
import { noteFirstChatSettled } from '../../lib/firstScreen'
import type { ClientTransport } from './transport'
import type { PromptHistoryItem } from '../../components/composerPromptHistory'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** `GET /api/chat/slots/{slot}/pinned-memory`: one memory the chat pins now. */
export interface ChatPinnedMemoryEntry {
  kind: string
  id: string
  /** Epoch seconds. */
  pinned_at: number
  /** The memory as it reads now: redacted, a fact by its value. */
  text: string
}

export interface ChatPinnedMemory {
  enabled: boolean
  pins: ChatPinnedMemoryEntry[]
}

/** `GET /api/chat/slots/{slot}/history/search`: `files` keeps messages with an
 *  attached file, `images` those showing an image, `links` those with a web link. */
export type ChatHistoryKind = '' | 'files' | 'images' | 'links' | 'videos' | 'pdfs' | 'html' | 'widgets' | 'pinned'

/** `GET /api/chat/title-prompt`: the built-in instructions that
 *  `dashboard.title_instructions` replaces, that setting's length cap, and the
 *  first-title and refresh prompts, each split around its instructions slot. */
export interface TitlePrompt {
  default_instructions: string
  max_chars: number
  prompts: { before: string; after: string }[]
}

/** The one key of the `/api/chat/title-prompt` read. Its answer is worded in the
 *  configured `dashboard.language`. */
export const TITLE_PROMPT_QUERY_KEY = ['title-prompt'] as const

export interface ChatHistorySearchParams {
  q?: string
  kind?: ChatHistoryKind
  /** Epoch seconds; `until` is exclusive. */
  since?: number
  until?: number
  /** Resume below this row index: a previous reply's `next_before`. */
  before?: number
}

export interface ChatHistoryHit {
  /** The row's place in the transcript, which `chatHistoryAround` reads by. */
  index: number
  /** `file`: a sent file's card (`file_send`), found in a session chat only. */
  role: 'user' | 'assistant' | 'file'
  ts?: string
  mid?: string
  /** A user row's sender stamps (`author`, `turnActor`, `appLabel`), so the hit
   *  names an app or a teammate the way the transcript does. */
  meta?: Record<string, unknown>
  snippet: string
  /** `[start, end]` spans of `snippet` the query matched, in UTF-16 units. Absent from an older gateway. */
  marks?: Array<[number, number]>
  /** Attached files that are not pictures. */
  file_count?: number
  link_count?: number
  /** Pictures: attached image files and images the message shows. */
  image_count?: number
  /** Local paths of the first few pictures, for thumbnails. */
  images?: string[]
  /** Videos, PDFs and HTML files, each with the first few file names. */
  video_count?: number
  video_names?: string[]
  pdf_count?: number
  pdf_names?: string[]
  html_count?: number
  html_names?: string[]
  /** Widgets in a reply, with the first few titles. */
  widget_count?: number
  widget_titles?: string[]
}

export interface ChatHistorySearchResponse {
  hits: ChatHistoryHit[]
  /** Where the next step resumes; null when nothing older is left. */
  next_before: number | null
  total: number
  /** Per `kind` (`''` for all): the rows this step scanned that match the
   *  query and day with that kind. Absent on a reply that scanned nothing. */
  counts?: Partial<Record<ChatHistoryKind, number>>
  /** Opaque name of the row layout `index` and `next_before` address; another value means the rows moved.
   *  Absent on the early empty reply, which reads no rows. */
  row_layout?: string
}

/** `history/counts`: every tab's count over the chat's whole history. */
export interface ChatHistoryCountsResponse {
  counts: Partial<Record<ChatHistoryKind, number>>
  total: number
  /** False when the server stopped at its row budget before the first row. */
  complete: boolean
  /** True while the chat's search cache is being built: these counts came
   *  from a row walk, and a read once the build is done can differ. */
  indexing?: boolean
}

export interface ChatHistoryAroundResponse {
  messages: ChatMessage[]
  start: number
  end: number
  total: number
  /** False at the first row or at the chat's display floor. */
  has_earlier: boolean
  /** Opaque name of the row layout `start` and `end` address; another value means the rows moved. */
  row_layout: string
}

/** `history/prompts`: the chat's last sent prompts, oldest first, each with the
 *  id `promptHistoryFromMessages` gives its row, whether or not that row is loaded. */
export interface ChatHistoryPromptsResponse {
  prompts: PromptHistoryItem[]
}

/** First-submit-wins fields of one send: Shared Crew's (see `api/sendRace.ts`), and
 *  `answers`, the wait a card outside the chat answers (a reply's `options_ts` or a
 *  question card's `card_id`). The gateway refuses it with `wait_over` once that wait ended. */
export interface SendRaceFields {
  answers?: string
  baseRevision?: number
  sendNow?: boolean
  idempotencyKey?: string
}

/** The one `launch_origin` a send can carry: its text was written by software, not
 *  typed by the person, so the gateway sends it as context and a picture it names
 *  stays a path. A send the person typed carries none. */
export type LaunchOrigin = 'software'

/**
 * Resolve the theme-consent token to transmit for an installed pack's chat.
 *
 * Two-tier consent, wire side: the client does not compute a trust boolean —
 * it just transmits the RAW stored grant (the sha256 the user granted for the
 * persona content they saw). The backend does the content-binding check: it
 * injects the persona only if this token equals sha256 of the persona.md it
 * reads, so a re-install that swaps persona.md (new sha) does not match the
 * stale grant and the never-consented persona is never injected.
 *
 * Installed/custom packs are keyed `custom-<slug>` in colorTheme (useTheme), so
 * slice(7) drops the `custom-` prefix to recover the slug. Returns null (field
 * omitted from the body) when there's nothing transmittable: no colorTheme, a
 * built-in theme, no stored grant, or a legacy `'1'`/`''` token (which must
 * re-prompt, never activate).
 */
function themeConsentSha(colorTheme?: string): string | null {
  if (!colorTheme || !colorTheme.startsWith('custom-')) return null
  const stored = getStoredConsent(colorTheme.slice('custom-'.length))
  if (stored === null || stored === '' || stored === '1') return null
  return stored
}

/** `closed_omitted`: the root's closed workers the answer left out, older than every
 *  closed one it lists (it lists the newest `closed_limit`, 200 unless asked). */
type CrewWorkersAnswer = { root: string; workers: CrewWorker[]; root_closed?: boolean; root_title?: string; root_kind?: 'mate'; paused?: CrewPause; closed_omitted?: number; wakes_omitted?: number }
/** The last answer and ETag of each root's worker list, for If-None-Match. */
const crewWorkersEtags = new Map<string, { etag: string; data: CrewWorkersAnswer }>()

/** The newest slot-detail page last read per slot, the limit it was read with,
 *  the cursor the server issued for it, and that response's ETag. The next read
 *  of that slot echoes the cursor and gets back only the rows from `since` on
 *  while the rows before it still render the same, and a 304 when even those are
 *  unchanged, so a turn-end or reconnect refresh that missed nothing costs no
 *  body instead of a whole page. Capped so the pages held stay a few MB. */
const HELD_PAGES_MAX = 6
const heldPages = new Map<string, { page: ChatSlotDetailResponse; limit: number; etag: string | null }>()

/** Test seam: forget every held worker list and slot page, as a reload would. */
function __resetChatReadCachesForTests(): void {
  crewWorkersEtags.clear()
  heldPages.clear()
}
registerModuleStateReset(__resetChatReadCachesForTests)

type SlotDetailRead = (query: Record<string, string>, etag: string | null) => Promise<{ page: ChatSlotDetailResponse | null; etag: string | null }>

/** Read the newest page of `slot`, echoing the held cursor when there is one.
 *
 *  Every read asks for the caller's own `limit`, so a held cursor never changes
 *  how many rows come back. The server owns every decision about whether the
 *  held rows are still current (see `slot_detail_delta`): an edit, rewind,
 *  rotation, redaction change, a different slot behind the same key, or a window
 *  reaching older than the held span is answered with a whole page, which
 *  replaces what is held. This side only drops the cursor and reads whole when
 *  the server refuses it (400) or a delta does not fit the held rows
 *  (`mergeEmbedRead` returns null), so a rejected cursor never shows a partial
 *  page. The page returned is always a whole one, so no caller sees a delta.
 *
 *  A read narrower than the held one (a one-row probe, a hover preview) is a
 *  plain read and leaves the held page alone, so it cannot turn the next
 *  refresh into a whole read. */
async function readNewestPage(slot: string, limit: number, read: SlotDetailRead): Promise<ChatSlotDetailResponse> {
  const held = heldPages.get(slot)
  const sent = held && isEmbedCursor(held.page.cursor) ? held.page.cursor : null
  if (held && sent && limit < held.limit) {
    const plain = await read({ limit: String(limit) }, null)
    return plain.page as ChatSlotDetailResponse
  }
  let page: ChatSlotDetailResponse | null = null
  let etag: string | null = null
  if (held && sent) {
    try {
      const res = await read({ limit: String(limit), from: String(sent.from), since: String(sent.since), digest: sent.digest }, limit === held.limit ? held.etag : null)
      // A 304 answers the same query with the same body as last time: the held page.
      page = res.page === null ? held.page : mergeEmbedRead(held.page, sent, res.page)
      etag = res.etag
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 400) throw e
    }
  }
  heldPages.delete(slot)
  if (page === null) {
    const res = await read({ limit: String(limit), cursor: '1' }, null)
    page = res.page as ChatSlotDetailResponse
    etag = res.etag
  }
  if (page.delta !== undefined) page = { ...page, delta: undefined }
  if (isEmbedCursor(page.cursor)) {
    heldPages.set(slot, { page, limit, etag })
    if (heldPages.size > HELD_PAGES_MAX) heldPages.delete(heldPages.keys().next().value as string)
  }
  return page
}

/** Whether two newest pages of one chat say the same, in whatever order they name it. */
function sameAnswer(a: ChatSlotDetailResponse, b: ChatSlotDetailResponse): boolean {
  if (a === b) return true
  const [one, other] = [a, b] as unknown as Record<string, unknown>[]
  return Object.keys({ ...one, ...other }).every(field => JSON.stringify(one[field]) === JSON.stringify(other[field]))
}

export function createChatEndpoints({ post, put, del, patch, j, jAccepted, jfetch: fetch, sessionKeyHeader: _sk, sendResponseAuthRecovery }: ClientTransport) {
  // A bounded page also asks for the newest prompt above it (`prompt_above=1`)
  // and records the answer for the pinned-prompt banner (api/promptAbove). The
  // whole-history read has nothing above it, so it does not ask.
  const readSlotPage = async (slot: string, p: URLSearchParams, signal?: AbortSignal): Promise<ChatSlotDetailResponse> => {
    const seq = nextPromptAboveRead()
    const page: ChatSlotDetailResponse = await fetch(chatSlotDetailPath(slot) + '?' + p, { signal }).then(j)
    notePromptAbove(slot, page, seq)
    return page
  }
  const plainSlotDetail = (slot: string, limit?: number, before?: number, signal?: AbortSignal, identity?: string): Promise<ChatSlotDetailResponse> => {
    const p = new URLSearchParams()
    if (limit) p.set('limit', String(limit))
    if (before !== undefined) p.set('before', String(before))
    if (limit) p.set('prompt_above', '1')
    if (identity) p.set('identity', identity)
    return readSlotPage(slot, p, signal)
  }
  const newestSlotDetail = async (slot: string, limit: number, signal?: AbortSignal, identity?: string): Promise<ChatSlotDetailResponse> => {
    const seq = nextPromptAboveRead()
    const opening = !inBackgroundRead()
    const page = await readNewestPage(slot, limit, async (query, etag) => {
      // `page_bytes=1`: a cursor page is cut by the server's byte budget like a
      // plain one. Safe here because this store pages older with
      // `before=next_before`; the app-sdk embed does not, so it never sends it.
      const q = new URLSearchParams(query)
      // The page reads also ask for the prompt above them; a narrower probe
      // (a hover preview, a one-row check) is not a page the banner reads.
      if (q.has('cursor') || q.has('digest')) {
        q.set('page_bytes', '1')
        q.set('prompt_above', '1')
      }
      if (identity) q.set('identity', identity)
      const request = () => fetch(chatSlotDetailPath(slot) + '?' + q, {
        signal, ...(etag ? { headers: { 'If-None-Match': etag } } : {}),
      })
      const ask = opening ? () => asFirstScreenRead(request) : request
      const early = opening ? takeEarlyChat(slot, q.toString()) : null
      const again = keepReadLine(ask)
      const read = async (asked: Promise<Response>): ReturnType<SlotDetailRead> => {
        const r = await asked
        if (r.status === 304 && etag) return { page: null, etag }
        return { page: await j(r), etag: r.headers?.get('etag') ?? null }
      }
      // With no early answer the request starts before this call returns, which is what
      // puts it in the caller's line (`asFrontRead`).
      if (!early) return read(ask())
      // One that failed is asked again here, in this read's own line. One refused because
      // the sign-in had run out is asked again once that is renewed: nothing else opens
      // this chat again soon. One this read gave up on (*signal*) is stopped, body
      // included, and asked nothing more.
      const stopEarly = () => early.stop?.()
      if (signal?.aborted) stopEarly()
      else signal?.addEventListener('abort', stopEarly)
      const retry = (e?: unknown) => (signal?.aborted ? Promise.reject(signal.reason ?? e) : again())
      let first: Promise<Response> | null = early.answer.then(answer => (answer.ok || earlyNeedsRenewal(answer) ? answer : retry()), retry)
      try {
        return await readAfterRenewal(() => {
          const asked = first ?? again()
          first = null
          return read(asked)
        })
      } finally {
        signal?.removeEventListener('abort', stopEarly)
      }
    })
    notePromptAbove(slot, page, seq)
    return page
  }
  const summaries = {
    /** Intent summary for the chat summary panel.
     *
     *  Read-only: it never triggers generation. Summaries are produced at turn end
     *  by a background pass, so opening the panel cannot spend tokens and repeated
     *  opening cannot become a refresh loop. Returns `enabled: false` (not an
     *  error) when the feature is off, so the panel can explain itself. */
    sessionSummary: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/summary', signal ? { signal } : undefined).then(j) as Promise<SessionSummary>,
    dashboardCard: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/dashboard-card', signal ? { signal } : undefined).then(j) as Promise<DynamicDashboardCard>,
    /** The memories this chat pins now, whole, newest first (the side panel's
     *  Pinned memory item). `enabled: false` while the preview is off. */
    chatPinnedMemory: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/pinned-memory', signal ? { signal } : undefined).then(j) as Promise<ChatPinnedMemory>,
    /** Summarize this session NOW, on the person's explicit request.
     *
     *  Same path as the GET, different verb: reading a summary must stay free of
     *  side effects, so spending tokens is a separate verb rather than a flag on
     *  the read. Rejects with the body's `code` (`summary_in_flight`,
     *  `too_few_turns`, `summary_unavailable`, `summary_disabled`) so the panel can
     *  say which rather than showing one generic failure. */
    generateSessionSummary: (slot: string) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/summary', {
        method: 'POST',
      }).then(j) as Promise<SessionSummary>,
    /** One step of the chat's history search window: hits newest first from
     *  `before` down. Never touches the chat's loaded window. */
    chatHistorySearch: (slot: string, params: ChatHistorySearchParams, signal?: AbortSignal) => {
      const qs = new URLSearchParams()
      if (params.q) qs.set('q', params.q)
      if (params.kind) qs.set('kind', params.kind)
      if (params.since !== undefined) qs.set('since', String(params.since))
      if (params.until !== undefined) qs.set('until', String(params.until))
      if (params.before !== undefined) qs.set('before', String(params.before))
      return fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/history/search?' + qs, signal ? { signal } : undefined)
        .then(j) as Promise<ChatHistorySearchResponse>
    },
    /** Every tab's count for a query and day, over the whole chat: one read
     *  shared by every tab, so a tab switch never changes a count. */
    chatHistoryCounts: (slot: string, params: Pick<ChatHistorySearchParams, 'q' | 'since' | 'until'>, signal?: AbortSignal) => {
      const qs = new URLSearchParams()
      if (params.q) qs.set('q', params.q)
      if (params.since !== undefined) qs.set('since', String(params.since))
      if (params.until !== undefined) qs.set('until', String(params.until))
      return fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/history/counts?' + qs, signal ? { signal } : undefined)
        .then(j) as Promise<ChatHistoryCountsResponse>
    },
    /** Rows `[start, end)`, or a range centred on `mid` at its current position. */
    chatHistoryAround: (slot: string, start: number, end: number, signal?: AbortSignal, mid?: string) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/history/around?start=' + start + '&end=' + end + (mid ? '&mid=' + encodeURIComponent(mid) : ''), signal ? { signal } : undefined)
        .then(j) as Promise<ChatHistoryAroundResponse>,
    /** The chat's last `limit` sent prompts (the server's default when omitted). */
    chatHistoryPrompts: (slot: string, limit?: number, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/history/prompts' + (limit !== undefined ? '?limit=' + limit : ''), signal ? { signal } : undefined)
        .then(j) as Promise<ChatHistoryPromptsResponse>,
  }

  const slotList = {
    // The look-preview frame (utils/lookPreview.ts) shows one demo session in
    // place of the user's own: fixtures answer both reads below.
    // `crew=all` keeps a Crew Mode root's workers in the answer: these reads look a
    // session up by key (a worker opened from the side panel included), and the
    // person's own list leaves workers out on the client (`crewModeView`).
    /** Every session as a short row, for a page whose own early request (`index.html`)
     *  went out before the gateway listened. `store/shortList` reads the response. */
    chatShortList: () => asFrontRead(() => asFirstScreenRead(() => fetch('/api/chat/short-list'))),
    // `partial=1`: after a restart, the chats that are back so far, at once. The page keeps
    // the rows it has and the socket brings the others; any other reader waits for them all.
    chatSlots: () => isLookPreviewFrame() ? Promise.resolve(lookPreviewSlots()) : fetch('/api/chat/slots?crew=all&partial=1').then(j),
    /** One Crew Mode root's workers: every session it dispatched, directly or
     *  through another worker (`GET /api/chat/slots/{root}/crew-workers`). */
    /** A closed root (its tab gone) still answers, from saved data:
     *  `root_closed: true` and its saved `root_title`. */
    crewWorkers: async (root: string, closedLimit?: number, signal?: AbortSignal): Promise<CrewWorkersAnswer> => {
      // Revalidate with the last ETag (sent as received, weak `W/` prefix included:
      // If-None-Match compares weakly). A 304 means unchanged: keep the cached list.
      // The tag is a digest of the body, so another `closed_limit` matches only an identical list.
      const hit = crewWorkersEtags.get(root)
      const query = closedLimit === undefined ? '' : '?closed_limit=' + closedLimit
      const r = await fetch('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers' + query,
        hit || signal ? { ...(hit ? { headers: { 'If-None-Match': hit.etag } } : {}), ...(signal ? { signal } : {}) } : undefined)
      if (r.status === 304 && hit) return hit.data
      const data: CrewWorkersAnswer = await j(r)
      const etag = r.headers?.get('etag')
      if (etag) crewWorkersEtags.set(root, { etag, data })
      else crewWorkersEtags.delete(root)
      return data
    },
    /** One session's recap under its root, from the ledger and its crew log only
     *  (`GET .../crew-workers/{worker}/recap`). No model call. */
    crewWorkerRecap: (root: string, worker: string, signal?: AbortSignal): Promise<CrewWorkerRecap> =>
      fetch('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers/' + encodeURIComponent(worker) + '/recap', signal ? { signal } : undefined).then(j),
    /** Pause all: stop the root's turn and every running crew member's, hold the
     *  crew until Resume all (`POST .../crew-workers/pause`). */
    crewPause: (root: string): Promise<{ ok: boolean; paused: boolean; stopped: string[]; not_stopped: string[] }> =>
      post('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers/pause').then(j),
    /** Resume all: continue exactly what the pause stopped (`POST .../crew-workers/resume`). */
    crewResume: (root: string): Promise<{ ok: boolean; paused: boolean; resumed: Record<string, string>; failed?: string[] }> =>
      post('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers/resume').then(j),
    /** Write a note chip's label into *slot* as the person's note, starting no turn
     *  (`POST .../note` with `optionAction: "note"`, which marks the row as a chip pick). */
    postOptionNote: (slot: string, label: string): Promise<{ ok: boolean; appended: boolean; visibleDeferred: boolean }> =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/note', { content: label, source: 'follow-up chip', optionAction: 'note' }).then(j),
    /** One Crew Mode root's timeline: a lane per session, bars from recorded
     *  transcript rows only (`GET /api/chat/slots/{root}/crew-timeline`). */
    crewTimeline: (root: string): Promise<CrewTimeline> =>
      fetch('/api/chat/slots/' + encodeURIComponent(root) + '/crew-timeline').then(j),
    /** Type into one of a root's workers as the person: cuts into its running
     *  turn, or queues for its next one (`POST .../crew-workers/{worker}/steer`). */
    crewWorkerSteer: (root: string, worker: string, message: string): Promise<{ ok: boolean; steered: boolean; queued: boolean; started: boolean; ledger_event?: string | null; ledger_error?: string | null }> => {
      // The old note goes on submit, so this send's own failure frame stays.
      clearCrewSteerNotice(worker)
      return fetch('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers/' + encodeURIComponent(worker) + '/steer', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message }),
      }).then(j).then(receipt => { noteCrewSteerReceipt(worker, receipt); return receipt })
    },
    /** Decide one of a root's workers' pending tool approvals from the root's
     *  approval card: Approve or Reject once, Trust this worker, or a deny-rule override
     *  card's own allows (`POST .../crew-workers/{worker}/approve`, the per-slot approve
     *  route on the worker's own slot). `scope` as on `decideApproval`. */
    crewWorkerApprove: (root: string, worker: string, action: 'approve' | 'reject' | 'trust' | 'deny_override_once' | 'deny_override_session', requestId: string, requestMid: string, requestInstance = '', scope?: 'session'): Promise<{ ok?: boolean }> =>
      post('/api/chat/slots/' + encodeURIComponent(root) + '/crew-workers/' + encodeURIComponent(worker) + '/approve', { action, request_id: requestId, request_mid: requestMid, request_instance: requestInstance, ...(scope ? { scope } : {}) }).then(j),
    /** How many tabs this gateway's startup restore listed but could not show.
     *
     *  `reported: false` means the restore has not answered yet, which is not the
     *  same as nothing having been dropped — a caller must not render it as zero.
     *  `unknowable: true` is the third answer: the restore finished and could not
     *  read the registry at all, so tabs may be missing and `count` is not a
     *  measurement. It is reported, so the caller stops asking and says so. */
    chatSlotsUnrestored: (): Promise<{ reported: boolean; count: number; unknowable?: boolean }> =>
      fetch('/api/chat/slots/unrestored').then(j),
  }

  /** Close requests are ordered before a later send for the same slot until each
   *  request settles. A set covers overlapping callers; resolved and rejected
   *  closes both release their fence. */
  const sideCloses = new Map<string, Set<Promise<void>>>()

  const waitForSideClose = async (slot: string): Promise<void> => {
    const pending = sideCloses.get(slot)
    if (!pending?.size) return
    await Promise.all([...pending])
  }

  const closeSide = (slot: string): Promise<{ ok: boolean; was_open: boolean }> => {
    const close = post('/api/chat/slots/' + encodeURIComponent(slot) + '/side/close', { client: TAB_ID }).then(j) as Promise<{ ok: boolean; was_open: boolean }>
    const pending = sideCloses.get(slot) ?? new Set<Promise<void>>()
    const fence = close.then(() => undefined, () => undefined).then(() => {
      pending.delete(fence)
      if (pending.size === 0 && sideCloses.get(slot) === pending) sideCloses.delete(slot)
    })
    pending.add(fence)
    sideCloses.set(slot, pending)
    return close
  }

  const slots = {
    /** Every pull request / issue link a session carries — the unbudgeted read
     *  behind the sidebar's expandable "+N" overflow chip. The slots payload caps
     *  chips per kind, so the links behind that chip are not on the client until
     *  this is called. */
    chatSlotSourceLinks: (slot: string, signal?: AbortSignal): Promise<{ links: NonNullable<ChatSlot['source_links']>; total: number }> =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/source-links', signal ? { signal } : undefined).then(j),
    /** Unlink one PR/issue/Jira chip from a session. The chip is derived by
     *  scanning the transcript, so this records the link's serialized `identity`
     *  in a per-slot dismissed set the derivation filters against — a local UI
     *  action that never touches the remote provider. `identity` is the opaque key
     *  the slots payload sends on each chip; it is passed straight back.
     *  `expect` is the session identity the chip was rendered under
     *  (`<row_identity>|<created_at>|<linked_session_key>`, the transcript binding
     *  being the part a rebind changes); it is REQUIRED — the backend rejects an
     *  absent one (400) and a mismatched one (409, a same-key recreation stands in
     *  its place), so the dismissal can never land on the wrong session. */
    unlinkSourceLink: (slot: string, identity: string, expect: string): Promise<{ ok?: boolean; dismissed?: boolean; source_links_total?: number; error?: string; code?: string }> =>
      del('/api/chat/slots/' + encodeURIComponent(slot) + '/source-links/' + encodeURIComponent(identity)
        + '?expect=' + encodeURIComponent(expect)).then(j),
    /** One page of a chat. A chat the gateway is still rebuilding after a start is
     *  asked for again until it is back (`api/sessionLoading`), so every reader keeps
     *  its row and its skeleton instead of reporting a chat that exists as gone.
     *  With *identity*, only a page of that very conversation: a 404 when the
     *  slot's key holds another one now. */
    chatSlotDetail: async (slot: string, limit?: number, before?: number, signal?: AbortSignal, identity?: string): Promise<ChatSlotDetailResponse> => {
      if (isLookPreviewFrame()) return { key: slot, ...lookPreviewSlotDetail() }
      // Only the newest bounded page is incremental: an older page (`before`) or
      // the whole-history read has no cursor to echo.
      const opening = !inBackgroundRead()
      const page = before !== undefined || !limit
        ? plainSlotDetail(slot, limit, before, signal, identity)
        : newestSlotDetail(slot, limit, signal, identity)
      // The first screen of a load does not wait for a chat that cannot be read.
      page.catch(() => { if (opening && !signal?.aborted) noteFirstChatSettled() })
      return page
    },
    /** The rows around one message: a page like `chatSlotDetail`'s with that row in the
     *  middle and its position in the chat as `around_index`. `mid` names the row; `ts`
     *  names a row written before rows had ids. A chat without the row answers 404
     *  `message_not_found`. A gateway that does not know `around` answers the newest page,
     *  without `around_index`. */
    chatSlotAround: async (slot: string, row: { mid?: string; ts?: string }, limit: number, signal?: AbortSignal): Promise<ChatSlotDetailResponse> => {
      if (isLookPreviewFrame()) return { key: slot, ...lookPreviewSlotDetail() }
      return readSlotPage(slot, new URLSearchParams({ around: row.mid ?? '', around_ts: row.ts ?? '', limit: String(limit), prompt_above: '1' }), signal)
    },
    /** Whether the newest page of *slot* says anything else by now than the one this page
     *  holds of it. A page it holds nothing of counts as another. */
    chatSlotMoved: async (slot: string): Promise<boolean> => {
      const held = heldPages.get(slot)
      if (!held) return true
      return !sameAnswer(await newestSlotDetail(slot, held.limit), held.page)
    },
    /** A slot-detail page read past the held newest page, so a one-off scan cannot
     *  change how the transcript's own refreshes read. */
    chatSlotPage: (slot: string, limit: number, before?: number, identity?: string): Promise<ChatSlotDetailResponse> => plainSlotDetail(slot, limit, before, undefined, identity),
    /** Create a chat slot on this machine. A session on a connected crew is
     *  created on that crew and opened through its window, never here. */
    createChatSlot: async (name?: string, agent?: string, model?: string, mode?: string, memory_mode?: string, title?: string, artifact?: string, folder_id?: string, agent_kind?: 'member' | 'template', no_session_folder?: boolean, app_agent_owner?: string, default_folder?: boolean, project_from_slot?: string, start_mode_default?: boolean, project?: string, previous_slot?: string, session_create_item?: { app: string; id: string }, reasoning_effort?: string) => {
      const resolvedMemoryMode = memory_mode ?? await resolveDefaultMemoryMode(
        () => fetch('/api/dashboard/config').then(j),
      )
      return post('/api/chat/slots', {
        ...(name ? { name } : {}),
        ...(agent ? { agent } : {}),
        // Only beside an agent: a namespace without a name selects nothing.
        ...(agent && agent_kind ? { agent_kind } : {}),
        // The app whose OWN agent a palette command named. The backend refuses
        // every turn on which that bare name would resolve to any other spec.
        ...(agent && agent_kind === 'template' && app_agent_owner ? { app_agent_owner } : {}),
        ...(model ? { model } : {}),
        ...(mode ? { mode } : {}),
        ...(resolvedMemoryMode ? { memory_mode: resolvedMemoryMode } : {}),
        ...(title ? { title } : {}),
        ...(artifact ? { artifact } : {}),
        ...(folder_id ? { folder_id } : {}),
        // No fresh session folder: the caller sets the project right after the
        // create, or opens a purpose-built chat that keeps the default project.
        ...(no_session_folder ? { no_session_folder: true } : {}),
        // File into the person's default sidebar folder when they named none.
        // The server decides whether one is set and still exists; an explicit
        // folder_id always wins there.
        ...(default_folder && !folder_id ? { default_folder: true } : {}),
        // The chat this one replaces: the server resolves the agent in that
        // chat's project, where a project-folder agent lives.
        ...(project_from_slot ? { project_from_slot } : {}),
        // The person's own New chat: the server starts it on their stored
        // approval mode (`dashboard.default_approval_mode`). Never sent for an
        // app page's or a hand-off's create, which keep how they start.
        ...(start_mode_default ? { start_mode_default: true } : {}),
        // The new chat's project, judged and applied by the server before the chat
        // is first published; a refused directory makes no chat at all.
        ...(project ? { project } : {}),
        // The chat the person had open: with `dashboard.new_chat_previous_project` on,
        // the server opens this one in that chat's working directory.
        ...(previous_slot ? { previous_slot } : {}),
        // The Sessions New row the person picked: the server may record it so the
        // app hears the session's first automatic title (`on_session_title_ready`).
        ...(session_create_item ? { session_create_item } : {}),
        // The level the first turn runs at (a favorite's effort); the server
        // refuses one that is not a canonical level before creating anything.
        ...(reasoning_effort ? { reasoning_effort } : {}),
      }).then(j).then(takeDefaultModeRefused).then(takeSessionFolderNotice) as Promise<ChatSlot>
    },
    /** Create, or reopen, the person's chat a built-in app's page launches inside
     *  its manifest's `permissions.chatLaunch` (the gateway refuses anything else).
     *  The same create as `createChatSlot` with `app_launch` naming the app. */
    createAppChatSlot: (app: string, name: string, agent: string, memory_mode: string, title?: string, folder_id?: string) =>
      post('/api/chat/slots', {
        name,
        agent,
        memory_mode,
        ...(title ? { title } : {}),
        ...(folder_id ? { folder_id } : {}),
        app_launch: app,
      }).then(j).then(takeSessionFolderNotice) as Promise<ChatSlot>,
    /** Inject silent background context into a slot — consumed on the next user
     * message. Used by the artifact companion chat to name the bound artifact so
     * the user's first message needs no slug boilerplate. */
    chatSlotContext: (slot: string, content: string, opts?: { source?: string; ephemeral?: boolean; maxAge?: number }) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/context', { content, ...(opts?.source ? { source: opts.source } : {}), ...(opts?.ephemeral !== undefined ? { ephemeral: opts.ephemeral } : {}), ...(opts?.maxAge !== undefined ? { maxAge: opts.maxAge } : {}) }).then(j),
    /** How many open sessions closing `slot` would close with it now, and their
     *  keys: the server's own selection, read before the close prompt asks.
     *  An older gateway answers no `worker_keys`. */
    chatSlotClosePreview: (slot: string) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/close-preview').then(j) as Promise<{ workers: number; worker_keys?: string[]; workers_busy?: boolean }>,
    /** Close a slot. `incarnation` NAMES the instance the caller meant: a key is
     * reusable, so a key-only close cannot tell the row the user dismissed from a
     * replacement that took the key before the request arrived. Optional on the
     * wire — the server revalidates whichever naming it is given, and answers 409
     * `target_replaced` when the named instance no longer holds the key. */
    deleteChatSlot: (slot: string, incarnation?: string) => del('/api/chat/slots/' + encodeURIComponent(slot) + (incarnation ? '?incarnation=' + encodeURIComponent(incarnation) : '')).then(j),
    /** Close a session nothing was written in and delete its history row; 409 when it is not empty. */
    discardChatSlot: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/discard').then(j),
    cleanupSessions: (maxInactiveDays: number, activeSlot?: string, dryRun?: boolean) => post('/api/chat/slots/cleanup', { max_inactive_days: maxInactiveDays, active_slot: activeSlot || '', dry_run: !!dryRun }).then(j) as Promise<{ ok: boolean; archived: number; keys: string[]; failed: string[]; dry_run?: boolean; count?: number; active_is_stale?: boolean }>,
    stopChatSlot: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/stop').then(j),
    stopChatSlotForce: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/stop?force=true').then(j),
    cancelQueuedMessage: (slot: string, queueId: string) => del('/api/chat/slots/' + encodeURIComponent(slot) + '/queue/' + encodeURIComponent(queueId)).then(j),
    /** `holder`: the editor saving, whose hold the save releases (and only its). */
    editQueuedMessage: (slot: string, queueId: string, content: string, holder: string) => patch('/api/chat/slots/' + encodeURIComponent(slot) + '/queue/' + encodeURIComponent(queueId), { content, holder }).then(j),
    /** Hold a queued message while its card's editor is open (`editing: true`), or
     *  release it unsaved (`false`), so the drain never sends the words being edited.
     *  `holder` names the editor: the entry stays held while any holder's editor is open. */
    holdQueuedMessageEdit: (slot: string, queueId: string, editing: boolean, holder: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/queue/' + encodeURIComponent(queueId) + '/editing', { editing, holder }).then(j),
    reorderQueuedMessages: (slot: string, order: string[]) => put('/api/chat/slots/' + encodeURIComponent(slot) + '/queue/order', { order }).then(j),
    /** Take back a steer the running turn has not read yet (the row's `meta.mid`).
     *  Resolves once the take-back is armed; what became of the steer lands on its
     *  own row (`steerState`), which is where the caller reads the outcome. */
    retractSteer: (slot: string, mid: string, action: 'unsend' | 'edit' | 'queue') => post('/api/chat/slots/' + encodeURIComponent(slot) + '/steers/' + encodeURIComponent(mid) + '/retract', { action }).then(j),
    interruptSlot: (slot: string, queueId?: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/interrupt', queueId ? { queue_id: queueId } : {}).then(j),
    /** Ask the sleeping `wait` tool to return early. Cooperative, not a stop:
     *  the turn continues with a normal tool result. `waitId` must name the sleep
     *  currently in flight — the backend answers 409 for a stale one, which is how
     *  a click on a leftover countdown is rejected rather than ending a later wait. */
    endWait: (slot: string, waitId: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/end-wait', { wait_id: waitId }).then(j),
    approveChatSlot: (slot: string, action: string, extra?: Record<string, string | number>) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/approve', { action, ...extra }).then(j),
    /** `key` is the transcript to load, `slot` the tab to open it as when that is not the same name.
     *  With `slot`, an empty `title` is sent as it is: a chat with no saved title stays untitled. */
    resumeChatSlot: (key: string, title?: string, slot?: string) => post('/api/chat/slots/' + encodeURIComponent(slot ?? key) + '/resume', { name: slot ?? key, key, title: slot === undefined ? title || key : title }).then(j),
    /** `worktree` opens the new chat in its own git worktree of this chat's project. */
    forkChatSlot: (slot: string, atIndex?: number, prompt?: string, mode?: string, direction?: string, messageId?: string, memoryMode?: string, worktree?: boolean) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/fork', { ...(atIndex !== undefined ? { at_message_index: atIndex } : {}), ...(messageId ? { at_message_id: messageId } : {}), ...(prompt ? { prompt } : {}), ...(mode ? { mode } : {}), ...(direction ? { direction } : {}), ...(memoryMode ? { memory_mode: memoryMode } : {}), ...(worktree ? { worktree: true } : {}) }).then(j).then(takeDefaultModeRefused),
    sideTools: () => fetch('/api/chat/side/tools').then(j) as Promise<{ read_only_tools: boolean; claude_adapter_outdated: boolean; claude_adapter_min_version: string; claude_adapter_update_command: string; config_unavailable: boolean }>,
    sideState: (slot: string) => fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/side').then(j) as Promise<SideSnapshot>,
    // No body: promotion always copies the WHOLE transcript with no prompt/mode
    // override (see chat_fork.api_chat_slot_promote), so there is nothing to narrow.
    promoteChatSlot: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/promote', {}).then(j).then(takeDefaultModeRefused),
    sideOpen: async (slot: string) => {
      await waitForSideClose(slot)
      return post('/api/chat/slots/' + encodeURIComponent(slot) + '/side/open', {}).then(j) as Promise<{ ok: boolean; open: boolean; messages: number; last_run_id: string; created_at: string }>
    },
    sideTurn: (slot: string, question: string, opts?: { steer?: boolean }) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/side/turn', { question, ...(opts?.steer ? { steer: true } : {}) }).then(jAccepted) as Promise<{ ok: boolean; run_id?: string; messages?: number; steered?: boolean; pending?: boolean; queued?: boolean; demoted?: boolean; queue_id?: string; still_queued?: boolean; depth?: number; steer_id?: string }>,
    sideQueueCancel: (slot: string, queueId: string) => del('/api/chat/slots/' + encodeURIComponent(slot) + '/side/queue/' + encodeURIComponent(queueId), { client: TAB_ID }).then(j) as Promise<{ ok: boolean; content: string; depth: number }>,
    sideQueueEdit: (slot: string, queueId: string, content: string) => patch('/api/chat/slots/' + encodeURIComponent(slot) + '/side/queue/' + encodeURIComponent(queueId), { content }).then(j) as Promise<{ ok: boolean; depth: number }>,
    sideClose: closeSide,
    sideStop: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/side/stop', {}).then(j) as Promise<{ ok: boolean }>,
    chatMode: (mode: string, slot?: string) => post('/api/chat/mode', { mode, slot: slot || '' }).then(j),
    /** Owner only. Settings' "Apply to open chats" switch (Default Approval Mode), when turned on: `mode` becomes the new-chat default and goes to every open chat the owner drives, own picks included; `off` turns All chats off (new chats open on Normal, no chat changes). `slot` is where it was pressed (empty from Settings); `shown` is the All chats mode the row displayed, and 409 `all_chats_changed` answers a press whose `shown` is no longer the mode. 409 `gateway_yolo_on` while YOLO is on for the whole gateway. */
    chatAllChatsMode: (mode: 'off' | 'normal' | 'trust_reads' | 'approve_for_me' | 'trust', slot: string, shown?: string) => post('/api/chat/all-chats-mode', shown === undefined ? { mode, slot } : { mode, slot, shown }).then(j) as Promise<{ ok: boolean; mode: string; applied: number; /** Chats the start has not brought back yet: they take the mode when they are. */ later?: number; /** False when the mode took effect but the disk did not keep it; absent means saved. */ saved?: boolean }>,
    /** Owner only. Where YOLO applies: off, the whole gateway, or each chat's own pick. */
    chatYoloScope: (scope: 'off' | 'gateway' | 'chat') => post('/api/chat/yolo-scope', { scope }).then(j) as Promise<{ ok: boolean; scope: string }>,
    /** Owner only. Close the one-time banner about the old YOLO becoming Trust on all chats. */
    dismissYoloMigrationNotice: () => post('/api/chat/yolo-migration-notice/dismiss').then(j) as Promise<{ ok: boolean }>,
    /** Owner only. */
    titlePrompt: () => fetch('/api/chat/title-prompt').then(j) as Promise<TitlePrompt>,
    generateTitle: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/generate-title').then(j),
    resolveNavLinks: (links: { url: string; context: string }[]) => post('/api/chat/nav/resolve-links', { links }).then(j) as Promise<{ summaries: string[] }>,
    renameSlot: (slot: string, title: string) => patch('/api/chat/slots/' + encodeURIComponent(slot) + '/title', { title }).then(j),
    /** Tick or untick one row of the agent's checklist pill. Writes the dashboard's copy; the agent learns of it on its next turn (a sync block on a warm turn, the recovery prompt on a fresh native session). */
    setTodoTask: (slot: string, id: string, text: string, completed: boolean) => patch('/api/chat/slots/' + encodeURIComponent(slot) + '/todo', { id, text, completed }).then(j),
    regenerateSlot: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/regenerate').then(j),
    /** Pick an interrupted turn back up. NOT `/resume` — that path opens a history session into a tab. */
    continueSlot: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/continue').then(j),
    /** Continue this chat once, just after the usage limit it stopped on resets (`resetAt`: the ISO instant on the limit row). The gateway holds the wait and answers `continue_at`, the instant it will resume; `ok: false` carries a `warning` and means nothing was armed. */
    armLimitContinue: (slot: string, resetAt: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/limit-continue', { reset_at: resetAt }).then(j) as Promise<{ ok: boolean; warning?: string; continue_at?: string }>,
    /** Cancel the wait `armLimitContinue` armed for this chat. `started: true` means the continue was already queued, so nothing was cancelled. */
    cancelLimitContinue: (slot: string) => del('/api/chat/slots/' + encodeURIComponent(slot) + '/limit-continue').then(j) as Promise<{ ok: boolean; cancelled: boolean; started?: boolean }>,
    /** The bulk form of `continueSlot`: Resume every idle session whose last turn ended without a reply (only those among `slots` when given). Owner-only. Starts a background run and answers at once (409 `resume_all_running` with that run's id and total while one is in flight); the outcome arrives as a `resume_all_done` frame. */
    /** `crewMode`: this build offers conductor mode, so its count left out the workers of listed roots and the run leaves them out too. */
    chatSlotsResumeAll: (crewMode = false, slots?: string[]) => post('/api/chat/slots/resume-all', {
      ...(crewMode ? { crew_mode: true } : {}), ...(slots ? { slots } : {}),
    }).then(j) as Promise<{ ok: boolean; total: number; run_id: string }>,
    /** Drop the slot's native conversation; the next turn starts a fresh one seeded from a text replay of the transcript (`replay: true`). The transcript stays. */
    resetConversation: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/reset-conversation', { replay: true }).then(j) as Promise<{ slot: string; reset: boolean; replay: boolean }>,
    /** Downscale the oversized images in the slot's transcript in place, then re-issue the interrupted turn (recovery from the provider's many-image 2000px cap). No turns are lost, unlike `resetConversation`. */
    repairImages: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/repair-images', undefined).then(j) as Promise<{ slot: string; repaired: boolean; resumed: boolean }>,
    switchVariant: (slot: string, index: number) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/switch-variant', { index }).then(j),
    editResend: (slot: string, ts: string, content: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/edit-resend', { ts, content }).then(j),
    /** `messageId` is the row's `meta.mid`: the only way a chat with archived rows can place it. Left out while the row has none. */
    rewind: (slot: string, ts: string, content: string, messageId?: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/rewind', { ts, content, ...(messageId ? { at_message_id: messageId } : {}) }).then(j),
    /** `msgTs` is the Slack message that sent the user here; when it is a reply inside `threadTs`, the server reads the thread's first message for the session's first turn. */
    slackLink: (slot: string, channel?: string, threadTs?: string, msgTs?: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/slack-link', (channel || threadTs) ? { ...(channel ? { channel } : {}), ...(threadTs ? { thread_ts: threadTs } : {}), ...(threadTs && msgTs ? { msg_ts: msgTs } : {}) } : undefined).then(j),
    unlinkSlack: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/slack-unlink').then(j),
    // Sets whether turns reach the linked Slack thread. One call for both
    // directions: a session born in its thread has no binding to re-establish, so
    // reconnecting cannot go through slack-link.
    pauseSlack: (slot: string, paused: boolean) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/slack-pause', { paused }).then(j),
    /** `origin` names WHICH non-Slack delivery to act on: the conversation the
     *  session was born in, or its explicit mirror binding. A session can hold
     *  both, and they mute independently, so the row has to say which it is. */
    pauseMirror: (slot: string, paused: boolean, origin = false) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/mirror-pause', { paused, origin }).then(j),
    channelTargets: () => fetch('/api/chat/channel-targets').then(j),
    /** The private Telegram topics the bot already has a conversation in. */
    channelTopics: () => fetch('/api/chat/channel-topics').then(j),
    linkMirror: (slot: string, channelType: string, targetId: string) => post(
      '/api/chat/slots/' + encodeURIComponent(slot) + '/mirror-link',
      { channel_type: channelType, target_id: targetId },
    ).then(j),
    remindMirror: (slot: string) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/mirror-link').then(j),
    // Severs the binding a link row names — the session's mirror OR its Slack
    // thread: `expected` is the row's `{channel_type, binding}` and the server
    // routes a `slack` binding to the Slack teardown itself, so the menu carries
    // no channel-to-endpoint assumption. Without `expected`, an unconditional
    // clear of the mirror for callers that hold no row.
    unlinkMirror: (slot: string, expected?: { channel_type: string; binding: string }) => post('/api/chat/slots/' + encodeURIComponent(slot) + '/mirror-unlink', expected).then(j),
    slackChannels: () => fetch('/api/slack/channels').then(j),
  }

  const send = {
    sendChat: (message: string, slot?: string, colorTheme?: string, signal?: AbortSignal, meta?: Record<string, unknown>, steer?: boolean | 'auto', responsive?: boolean, race?: SendRaceFields, origin?: 'dashboard_card', launchOrigin?: LaunchOrigin, typed?: string) => {
      // `origin: 'dashboard_card'` is sent only by a Dashboard-tab button's one-click reply
      // (`pages/members/sendCardReply`); the gateway re-checks it and refuses what a card may not do.
      // `launch_origin` (see `LaunchOrigin`) can only make the text context, never the person's.
      // `typed` is the person's own text of it, sent when it may name a local address (`sendTurn`).
      // theme_consent_sha is the WIRE TOKEN (two-tier consent). The client just
      // TRANSMITS the raw stored grant (see themeConsentSha) — the server verifies
      // content-binding, injecting the persona only when this token equals sha256
      // of the persona.md it reads. Omitted for a built-in theme, no grant, or a
      // legacy '1'/'' token (must re-prompt). The legacy `theme_consent` boolean
      // is intentionally NOT sent: gating is content-bound server-side.
      //
      // Browse mode is no longer sent per message: it is default-on server-side
      // whenever Browser Mode is enabled in Settings (a durable capability),
      // gated there rather than per turn.
      //
      // `steer` carries the user's "act on this now" intent. Mid-turn it injects
      // into the RUNNING turn instead of queueing (the backend falls back to the
      // queue if steer is unavailable, so the text is never dropped, and answers
      // `{ok, steered}`); on an idle slot there is no running turn to inject into
      // and the flag's only effect server-side is to skip the hold that parks a
      // user message behind still-running sub-agents. One wire for both: this is
      // the fetch seam under the chat-core `sendTurn`, which every steer now
      // rides (there is no separate steer helper).
      //
      // `'auto'` is the composer's third busy mode: the same intent to act NOW,
      // with the choice between injecting and queueing handed to the gateway for
      // this one message (`decisions/points/message_steer.py`). Sent as the literal
      // string beside the boolean the two manual modes send, so a gateway that does
      // not know the word reads a truthy flag and steers — which is exactly the
      // fallback the decision itself has.
      //
      // The response is handed back RAW (the chat-core transport reads the
      // receipt itself; a 4xx/5xx must resolve, not throw like `j`), but it still
      // runs the same auth recovery every `j`-parsed call has -- see
      // `sendResponseAuthRecovery` -- instead of surfacing an expired or
      // stale-owner session as a bare "refused" send. The steer helper this
      // replaced went through `j` and had both; the transport must not lose them.
      const themeConsent = themeConsentSha(colorTheme)
      // `X-Guide-Tab` names this tab as the one talking in *slot*, so a live
      // guide observation before Start asks this tab and no other. `X-UI-Lang`
      // is the language this tab renders, so the agent quotes dashboard labels
      // as this screen spells them (the gateway keeps only a shipped tag).
      // `race` (Shared Crew first submit wins): the session revision this tab
      // last saw, whether this is a deliberate Send now after a lost race (the
      // gateway never steers it), and the per-send Idempotency-Key a retry
      // reuses so the host answers it once.
      const raceHeaders: Record<string, string> = race?.idempotencyKey ? { 'Idempotency-Key': race.idempotencyKey } : {}
      return fetch('/api/chat?ws=1', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Guide-Tab': TAB_ID, 'X-UI-Lang': activeLocale(), ..._sk, ...raceHeaders }, body: JSON.stringify({ message, slot, ...(colorTheme ? { color_theme: colorTheme } : {}), ...(themeConsent ? { theme_consent_sha: themeConsent } : {}), ...(meta ? { meta } : {}), ...(steer && !race?.sendNow ? { steer: steer === 'auto' ? 'auto' : true } : {}), ...(responsive ? { responsive: true } : {}), ...(race?.baseRevision !== undefined ? { base_revision: race.baseRevision } : {}), ...(race?.sendNow ? { send_now: true } : {}), ...(race?.answers ? { answers: race.answers } : {}), ...(origin ? { origin } : {}), ...(launchOrigin ? { launch_origin: launchOrigin } : {}), ...(typed ? { typed } : {}) }), signal }).then(sendResponseAuthRecovery)
    },
  }

  const composerAutocomplete = {
    // Autocomplete
    autocomplete: (q: string): Promise<{suggestions: string[]}> => fetch('/api/autocomplete?q=' + encodeURIComponent(q)).then(j),
  }

  return { summaries, slotList, slots, send, composerAutocomplete }
}

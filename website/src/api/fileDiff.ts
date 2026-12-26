/**
 * Typed client for the gateway's `/api/file-diff/*` routes: the summary of one
 * file's diff, its hunks page by page, the lines of either side, and the raw
 * bytes of a media side. Wire types are `./fileDiffTypes`.
 *
 * Its own module, as `fileGrep.ts` is: the diff viewer (`components/largeDiff`)
 * and the pair renderer's gateway engine are the only callers, and their
 * response shapes have no use elsewhere. Requests go through the blessed
 * transport, so they carry `X-Session-Key` and run the session-expiry pipeline,
 * and `j` raises an `ApiError` a caller branches on by `status`.
 *
 * The summary answers `status: 'computing'` while the gateway's job is still
 * running (it waits up to 3 s before it says so); `pollFileDiffSummary` asks
 * the same URL again until the job settles. The gateway deduplicates jobs by
 * cache key, so a re-poll never starts a second diff.
 */
import { apiErrorCode } from './apiError'
import { apiTransport } from './apiTransport'
import { withUnifiedPatchHeaders } from '../components/unifiedPatchHeaders'
import type { FileDiffBase, FileDiffHunksPage, FileDiffLinesPage, FileDiffSummary, FileDiffView } from './fileDiffTypes'

/** Most hunks one page request may ask for (the route's own ceiling). */
export const FILE_DIFF_HUNKS_PAGE_MAX = 200
/** Most lines one lines request may ask for (the route's own ceiling). */
export const FILE_DIFF_LINES_PAGE_MAX = 2000
/** Pause between two summary polls while the gateway is still computing. The
 *  gateway itself holds each request up to 3 s, so this only spaces requests
 *  that it answers at once. */
export const FILE_DIFF_POLL_MS = 500

/**
 * True for the gateway's 404 `diff_expired`: the cache entry a `diff_id` named
 * is gone (evicted, or dropped when redaction changed). Asking for the same
 * page again cannot succeed; a fresh summary recomputes the entry, and its
 * `diff_id` may be the same one, since ids are content-addressed.
 */
export const isFileDiffExpired = (e: unknown): boolean => apiErrorCode(e) === 'diff_expired'

export interface FileDiffSummaryParams {
  /** Absolute path of the file on the gateway host. */
  path: string
  base?: FileDiffBase
  /** The chat whose transcript records the `snapshot` base. */
  slot?: string | null
  view?: FileDiffView | null
  /** The recorded chat edit this view shows (its change time and blob ids),
   *  for the `snapshot` base. It is in the summary's query key and is sent, so
   *  the gateway resolves that exact edit: a later edit of the same file never
   *  replaces it, and one no longer on record answers `snapshot_expired`. */
  change?: string
}

export function fileDiffSummaryUrl({ path, base = 'head', slot, view, change }: FileDiffSummaryParams): string {
  const q = new URLSearchParams({ path, base })
  if (slot) q.set('slot', slot)
  if (view) q.set('view', view)
  if (base === 'snapshot' && change) q.set('change', change)
  return `/api/file-diff/summary?${q.toString()}`
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = signal ? await apiTransport.getWithSignal(url, signal) : await apiTransport.get(url)
  return (await apiTransport.j(response)) as T
}

/** One summary request; may answer `status: 'computing'`. */
export function fetchFileDiffSummary(params: FileDiffSummaryParams, signal?: AbortSignal): Promise<FileDiffSummary> {
  return getJson<FileDiffSummary>(fileDiffSummaryUrl(params), signal)
}

function abortError(): DOMException {
  return new DOMException('The diff request was cancelled.', 'AbortError')
}

/** Waits `ms`, rejecting with an `AbortError` as soon as `signal` aborts. */
function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(abortError()); return }
    const timer = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve() }, ms)
    function onAbort() { clearTimeout(timer); reject(abortError()) }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

export interface PollOptions {
  signal?: AbortSignal
  /** Called with each `computing` answer, so a view can say the job runs. */
  onComputing?: (summary: FileDiffSummary) => void
  /** Pause between polls; injectable so a test needs no clock. */
  wait?: (ms: number, signal?: AbortSignal) => Promise<void>
  /** Whether the view is on screen now. While it is not, the loop waits without
   *  asking, so the gateway lets a hidden view's waiting job give way to the
   *  visible one (it keeps the job asked for most recently). */
  visible?: () => boolean
}

/**
 * The settled summary: asks again while the answer is `computing`, until the
 * job finishes or `signal` aborts. The gateway's own deadline (at most 600 s)
 * ends every job with a settled answer (`reason: 'timeout'`), so the loop has
 * an end without a client-side cap.
 */
export async function pollFileDiffSummary(params: FileDiffSummaryParams, options: PollOptions = {}): Promise<FileDiffSummary> {
  const { signal, onComputing, wait = pause, visible } = options
  for (;;) {
    while (visible && !visible()) await wait(FILE_DIFF_POLL_MS, signal)
    const summary = await fetchFileDiffSummary(params, signal)
    if (summary.status !== 'computing') return summary
    onComputing?.(summary)
    await wait(FILE_DIFF_POLL_MS, signal)
  }
}

export function fileDiffHunksUrl(diffId: string, start: number, count: number): string {
  const q = new URLSearchParams({ diff_id: diffId, start: String(start), count: String(Math.min(count, FILE_DIFF_HUNKS_PAGE_MAX)) })
  return `/api/file-diff/hunks?${q.toString()}`
}

/** Hunks `start .. start + count - 1` (0-based), at most 200. */
export function fetchFileDiffHunks(diffId: string, start: number, count: number, signal?: AbortSignal): Promise<FileDiffHunksPage> {
  return getJson<FileDiffHunksPage>(fileDiffHunksUrl(diffId, start, count), signal)
}

export function fileDiffLinesUrl(diffId: string, side: 'old' | 'new', start: number, count: number): string {
  const q = new URLSearchParams({ diff_id: diffId, side, start: String(start), count: String(Math.min(count, FILE_DIFF_LINES_PAGE_MAX)) })
  return `/api/file-diff/lines?${q.toString()}`
}

/** Lines `start .. start + count - 1` (1-based) of one side, at most 2000. */
export function fetchFileDiffLines(diffId: string, side: 'old' | 'new', start: number, count: number, signal?: AbortSignal): Promise<FileDiffLinesPage> {
  return getJson<FileDiffLinesPage>(fileDiffLinesUrl(diffId, side, start, count), signal)
}

/** One part (at most 4 MiB) of line `line` of one side from byte `offset` of it:
 *  the rest of a line the gateway cut. `next_offset` names where the part after
 *  it starts, null at the line's end. */
export function fetchFileDiffLinePart(diffId: string, side: 'old' | 'new', line: number, offset: number, signal?: AbortSignal): Promise<FileDiffLinesPage> {
  const q = new URLSearchParams({ diff_id: diffId, side, start: String(line), count: '1', offset: String(offset) })
  return getJson<FileDiffLinesPage>(`/api/file-diff/lines?${q.toString()}`, signal)
}

/** The raw bytes of one side of a media diff, for an `<img>`, `<video>`,
 *  `<audio>` or `<iframe>` source. The route supports HTTP Range. */
export function fileDiffBlobUrl(diffId: string, side: 'old' | 'new'): string {
  const q = new URLSearchParams({ diff_id: diffId, side })
  return `/api/file-diff/blob?${q.toString()}`
}

/**
 * Every hunk of a diff joined into one unified patch for `path`, fetched page
 * by page. Used by the pair renderer's gateway engine, which already holds
 * both texts and only needs the patch computed off the browser.
 */
export async function fetchWholePatch(diffId: string, name: string, signal?: AbortSignal): Promise<string> {
  // Pages count hunk SEGMENTS, not the summary's hunks, and a page may hold
  // fewer than asked (the gateway caps its bytes), so step by what arrived
  // until the page's own `total`.
  const parts: string[] = []
  let start = 0
  for (;;) {
    const page = await fetchFileDiffHunks(diffId, start, FILE_DIFF_HUNKS_PAGE_MAX, signal)
    for (const hunk of page.hunks) parts.push(hunk.patch.replace(/\n$/, ''))
    start += page.hunks.length
    if (page.hunks.length === 0 || start >= page.total) break
  }
  return withUnifiedPatchHeaders(name, parts.join('\n') + '\n')
}

/**
 * The read behind a file link's hover peek: which lines to ask for around a
 * `path:line` reference, the one `/api/file-read` request that fetches them
 * (the line window from #40480), and the deadline that frees a read which
 * never answers.
 *
 * Nothing here touches the DOM; `filePeek.tsx` owns the panel.
 */
import { withDeadline } from '../../lib/withDeadline'
import { fileReadUrl } from '../../utils/fileReadUrl'
import { FILE_READ_STALE_MS } from '../../utils/fileReadQuery'

/** How many lines the usual peek window asks for. The referenced line sits a
 *  third of the way down, so a reader sees what leads to it and what follows;
 *  a cited range that does not fit instead asks for exactly that range. */
export const FILE_PEEK_LINES = 12

/** Lines kept above the referenced line, when the file has them. */
const LINES_BEFORE = Math.floor(FILE_PEEK_LINES / 3)

/** The longest one peek read may take, headers and body, before it is given
 *  up. A request that never answers (a dead mount, a stalled connection) would
 *  otherwise leave its link blank and hold a connection until reload. The
 *  gateway's work for a window is one read of at most its 512,000-character
 *  file cap and the credential pass over it, answered in at most 4,096
 *  characters: milliseconds on a local disk. 10 s is far past any healthy
 *  answer and is what the folder listing gives one read of the same kind
 *  (`BROWSE_FILES_TIMEOUT_MS`); no network mount was sampled. Past it the read
 *  rejects with the `TimeoutError` of `lib/withDeadline`, and a link still
 *  under the pointer shows the peek's own failed-to-load notice, never the
 *  rejection's message; the next hover asks again. That notice does not name
 *  a timeout apart from any other failed read, which `lib/withDeadline` asks
 *  of a bound a reader waits on. */
export const FILE_PEEK_TIMEOUT_MS = 10_000

/** How long a window stays fresh: the viewer's own bound. It may end sooner
 *  when the file panel drops this path's `['file-read', path]` entry and resets
 *  the path's peek windows. */
export const FILE_PEEK_STALE_MS = FILE_READ_STALE_MS

/** The 1-based, inclusive line range a peek asks for. */
export interface FilePeekWindow { start: number; end: number }

/** What the peek shows for one window. `ok` false means the window holds
 *  nothing to show: a refused read, a binary file, a gateway that answered the
 *  whole file because it does not know the window parameters yet, or an empty
 *  window the gateway cut because its first line alone was over the window cap.
 *  Only that last one also carries `truncated`, so a link whose citation lies
 *  below that line can read again from its own line. Failed reads reject
 *  instead, so the renderer can surface them without caching a result. */
export interface FilePeekRead {
  ok: boolean
  /** The lines the body holds, one entry per line, without their newlines. */
  lines: string[]
  /** The line number of `lines[0]`, from the gateway's `X-Line-Start`. */
  start: number
  /** The window or the body it was cut from ended before the file did. */
  truncated?: boolean
}

const NO_PEEK: FilePeekRead = { ok: false, lines: [], start: 0 }
const EMPTY_CUT: FilePeekRead = { ...NO_PEEK, truncated: true }

/** The 1-based, inclusive range a peek asks for. The usual window keeps
 *  `line` a third of the way down and is pulled up to start at 1 near the top
 *  of a file. A cited range that does not fit in that window asks for exactly
 *  its cited lines instead. The gateway clamps the end to the file, so a short
 *  file simply answers fewer lines. */
export function filePeekWindow(line: number, endLine?: number): FilePeekWindow {
  const first = Math.max(1, Math.floor(line))
  const last = Math.max(first, Math.floor(endLine ?? first))
  const start = Math.max(1, first - LINES_BEFORE)
  const end = start + FILE_PEEK_LINES - 1
  return last <= end ? { start, end } : { start: first, end: last }
}

/** The window a link reads when the gateway cut its shared window above the
 *  citation: from the first cited line, as many lines as the usual window or
 *  the whole cited range when that is longer. Starting there leaves the window
 *  cap to the cited lines and what follows them, so a citation that fits the
 *  cap is held whatever the lines above it hold. */
export function filePeekFallbackWindow(line: number, endLine?: number): FilePeekWindow {
  const first = Math.max(1, Math.floor(line))
  const last = Math.max(first, Math.floor(endLine ?? first))
  return { start: first, end: Math.max(last, first + FILE_PEEK_LINES - 1) }
}

/** The react-query prefix for every cached window of one file. */
export function filePeekPathKey(path: string): readonly ['file-peek', string] {
  return ['file-peek', path] as const
}

/** The react-query key of one window of one file, read for one chat. The slot is
 *  part of the key so a chat the gateway refuses (one on a remote environment)
 *  never shows a window another chat's hover put in the cache. The `'file-peek'`
 *  prefix is one of the document-body caches
 *  `purgeDocumentBodiesForRedactionChange` resets. */
export function filePeekQueryKey(path: string, range: FilePeekWindow, slot?: string | null): readonly [string, string, number, number, string] {
  return [...filePeekPathKey(path), range.start, range.end, slot ?? ''] as const
}

/**
 * Read `range` of `path` through `GET /api/file-read?path=…&start=…&end=…`.
 * The gateway applies its owner gate, path validation, sensitive-path refusal,
 * read cap and credential pass exactly as for a full read, then cuts the
 * window from that body and names its first line in `X-Line-Start`.
 * `ok: false` means a 4xx answer other than 429, binary body, missing or empty window
 * headers, or one cut from a redacted body (`X-Redacted`); an empty window the
 * gateway flags `X-Window-Truncated` keeps `truncated: true`. A 5xx or 429 answer, a
 * transport failure and a read past `FILE_PEEK_TIMEOUT_MS` reject, so
 * react-query does not cache any of them as a fresh result. The result
 * describes only the window; each link checks its own citation against that
 * window before rendering. `slot` names the chat the read is for, so the
 * gateway can refuse a chat that runs on a remote environment, as it does the
 * side panel's read. The read is not aborted when the pointer leaves mid-read,
 * so its answer lands in the cache and the next hover of the link costs
 * nothing. A response body this read does not consume is cancelled because a
 * gateway that answers with the whole file would otherwise keep sending it. A
 * reset of the path's windows (the file panel dropped that path's
 * `['file-read', path]` entry) cancels an in-flight read and clears a completed
 * answer; with the pointer gone, the next hover reads again.
 */
export async function fetchFilePeek(path: string, range: FilePeekWindow, signal?: AbortSignal, slot?: string | null): Promise<FilePeekRead> {
  const url = `${fileReadUrl(path, slot)}&start=${range.start}&end=${range.end}`
  // The body is read under the same deadline as the headers: a response
  // that starts and then stalls is given up after the same interval.
  return await withDeadline(FILE_PEEK_TIMEOUT_MS, signal, async (bounded) => {
    const res = await fetch(url, { signal: bounded })
    let bodyConsumed = false
    try {
      // A 5xx or a 429 says nothing about the file: the gateway failed, or
      // something in front of it is throttling. Rejecting keeps either out of
      // the cache, where a refusal sits for the whole stale time.
      if (res.status >= 500 || res.status === 429) throw new Error(`file peek: HTTP ${res.status}`)
      if (!res.ok || res.headers.get('X-File-Binary') === 'true') return NO_PEEK
      // A gateway without the window (an older build), or an empty window
      // produced by an over-long first line, has no valid `X-Line-Start`.
      // Showing the whole body would peek at the whole file; an empty window
      // holds no citation, so both show nothing. Only the empty window says
      // `X-Window-Truncated`, which tells a link below that line to read
      // again from its own line; an older build sends neither header.
      const start = Number(res.headers.get('X-Line-Start'))
      if (!Number.isInteger(start) || start < 1) {
        return res.headers.get('X-Window-Truncated') === 'true' ? EMPTY_CUT : NO_PEEK
      }
      // The window is cut from the body AFTER the credential pass, so a
      // multi-line secret above the referenced line, collapsed to one tag, moves
      // every later line up: the lines under the reference's number would be
      // other lines of the file. The gateway says so with `X-Redacted`; the card
      // shows nothing rather than tint the wrong line.
      if (res.headers.get('X-Redacted') === 'true') return NO_PEEK
      bodyConsumed = true
      const text = await res.text()
      const lines = text.split('\n')
      if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()
      const truncated = res.headers.get('X-Window-Truncated') === 'true'
        || res.headers.get('X-Truncated') === 'true'
      return { ok: true, lines, start, ...(truncated ? { truncated: true } : {}) }
    } finally {
      if (!bodyConsumed) void res.body?.cancel().catch(() => {})
    }
  })
}

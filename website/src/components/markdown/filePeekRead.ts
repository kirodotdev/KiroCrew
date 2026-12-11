/**
 * The read behind a file link's hover peek: which lines to ask for around a
 * `path:line` reference, the one `/api/file-read` request that fetches them
 * (the line window from #40480), the bound on how many such reads may be in
 * flight at once, and the deadline that frees a read which never answers.
 *
 * Nothing here touches the DOM; `filePeek.tsx` owns the panel.
 */
import { withDeadline } from '../../lib/withDeadline'
import { fileReadUrl } from '../../utils/fileReadUrl'
import { FILE_READ_STALE_MS } from '../../utils/fileReadQuery'

/** How many lines the peek shows. The referenced line sits a third of the way
 *  down, so a reader sees what leads to it and what follows. */
export const FILE_PEEK_LINES = 12

/** Lines kept above the referenced line, when the file has them. */
const LINES_BEFORE = Math.floor(FILE_PEEK_LINES / 3)

/** How many peek reads may be in flight at once. A pointer rests on one link at
 *  a time, so one read is the ordinary case; the second is for a pointer that
 *  moves on before the first answers. Past the bound a read is refused here,
 *  before any request, so a message full of links cannot fan out into reads. */
export const FILE_PEEK_MAX_IN_FLIGHT = 2

/** The longest one peek read may take, headers and body, before it is given
 *  up. The bound above is why it exists: a request that never answers (a dead
 *  mount, a stalled connection) would otherwise hold its place for good, and
 *  two of them would leave every later peek refused as busy, which shows
 *  nothing. The gateway's work for a window is one read of at most its
 *  512,000-character file cap and the credential pass over it, answered in at
 *  most 4,096 characters: milliseconds on a local disk. 10 s is far past any
 *  healthy answer and is what the folder listing gives one read of the same
 *  kind (`BROWSE_FILES_TIMEOUT_MS`); no network mount was sampled. Past it the
 *  read rejects with the `TimeoutError` of `lib/withDeadline`, its place
 *  frees, and a link still under the pointer shows the peek's own
 *  failed-to-load notice, never the rejection's message; the next hover asks
 *  again. That notice does not name a timeout apart from any other failed
 *  read, which `lib/withDeadline` asks of a bound a reader waits on. This
 *  bound is for the place, not the reader's wait, so one notice is meant. */
export const FILE_PEEK_TIMEOUT_MS = 10_000

/** How long a window stays fresh: the same bound the viewer's own read of the
 *  file uses, so a hover and the click that follows it see the same bytes. */
export const FILE_PEEK_STALE_MS = FILE_READ_STALE_MS

/** The 1-based, inclusive line range a peek asks for. */
export interface FilePeekWindow { start: number; end: number }

/** What the peek shows for one window. `ok` false means the link intentionally
 *  gets no panel: a refused read, a binary file, or a gateway that answered the
 *  whole file because it does not know the window parameters yet. Failed reads
 *  reject instead, so the renderer can surface them without caching a result. */
export interface FilePeekRead {
  ok: boolean
  /** The lines the body holds, one entry per line, without their newlines. */
  lines: string[]
  /** The line number of `lines[0]`, from the gateway's `X-Line-Start`. */
  start: number
}

const NO_PEEK: FilePeekRead = { ok: false, lines: [], start: 0 }

/** The window around `line`: `FILE_PEEK_LINES` lines with `line` a third of
 *  the way down, pulled up to start at 1 near the top of a file. The gateway
 *  clamps the end to the file, so a short file simply answers fewer lines. */
export function filePeekWindow(line: number): FilePeekWindow {
  const start = Math.max(1, Math.floor(line) - LINES_BEFORE)
  return { start, end: start + FILE_PEEK_LINES - 1 }
}

/** The react-query key of one window of one file, read for one chat. The slot is
 *  part of the key so a chat the gateway refuses (one on a remote environment)
 *  never shows a window another chat's hover put in the cache. The `'file-peek'`
 *  prefix is one of the document-body caches
 *  `purgeDocumentBodiesForRedactionChange` resets. */
export function filePeekQueryKey(path: string, range: FilePeekWindow, slot?: string | null): readonly [string, string, number, number, string] {
  return ['file-peek', path, range.start, range.end, slot ?? '']
}

let inFlight = 0

/** Thrown, not returned, when the in-flight bound refuses a read: react-query
 *  keeps an error as stale, so the next hover asks again once the bound frees,
 *  where a returned `ok: false` would sit in the cache for `FILE_PEEK_STALE_MS`. */
export class FilePeekBusy extends Error {
  constructor() { super('file peek: too many reads in flight') }
}

/**
 * Read `range` of `path` through `GET /api/file-read?path=…&start=…&end=…`.
 * The gateway applies its owner gate, path validation, sensitive-path refusal,
 * read cap and credential pass exactly as for a full read, then cuts the
 * window from that body and names what came back in `X-Line-Start` /
 * `X-Line-End`. `ok: false` means a 4xx answer, binary body, missing window
 * headers, a window the gateway's own cap cut short (`X-Window-Truncated`), or
 * one cut from a redacted body (`X-Redacted`). A 5xx answer, a transport
 * failure and a read past `FILE_PEEK_TIMEOUT_MS` reject, so react-query does
 * not cache any of them as a fresh result. The
 * result describes only the window; each link checks its own citation against
 * that window before rendering. `slot` names the chat the read is for, so the
 * gateway can refuse a chat that runs on a remote environment, as it does the
 * side panel's read. The read is not aborted when the pointer leaves mid-read;
 * its answer lands in the cache, so the next hover of the link costs nothing
 * either way.
 */
export async function fetchFilePeek(path: string, range: FilePeekWindow, signal?: AbortSignal, slot?: string | null): Promise<FilePeekRead> {
  if (inFlight >= FILE_PEEK_MAX_IN_FLIGHT) throw new FilePeekBusy()
  inFlight += 1
  try {
    const url = `${fileReadUrl(path, slot)}&start=${range.start}&end=${range.end}`
    // The body is read under the same deadline as the headers: a response
    // that starts and then stalls holds its place just as long.
    return await withDeadline(FILE_PEEK_TIMEOUT_MS, signal, async (bounded) => {
      const res = await fetch(url, { signal: bounded })
      if (res.status >= 500) throw new Error(`file peek: HTTP ${res.status}`)
      if (!res.ok || res.headers.get('X-File-Binary') === 'true') return NO_PEEK
      // A gateway without the window (an older build) answers the whole capped
      // file and no `X-Line-Start`. Showing that body would peek at the whole
      // file after all, so it shows nothing.
      const start = Number(res.headers.get('X-Line-Start'))
      if (!Number.isInteger(start) || start < 1) return NO_PEEK
      // The window cap (40 lines / 4,096 characters) can cut a single long
      // line. That is not a complete source window, so no citation may
      // render it.
      if (res.headers.get('X-Window-Truncated') === 'true') return NO_PEEK
      // The window is cut from the body AFTER the credential pass, so a
      // multi-line secret above the referenced line, collapsed to one tag, moves
      // every later line up: the lines under the reference's number would be
      // other lines of the file. The gateway says so with `X-Redacted`; the card
      // shows nothing rather than tint the wrong line.
      if (res.headers.get('X-Redacted') === 'true') return NO_PEEK
      const text = await res.text()
      const lines = text.split('\n')
      if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()
      return { ok: true, lines, start }
    })
  } finally {
    inFlight -= 1
  }
}

/** For tests: how many peek reads are in flight right now. */
export function __filePeekInFlight(): number {
  return inFlight
}

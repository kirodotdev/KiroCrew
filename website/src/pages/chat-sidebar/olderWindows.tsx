/** Searching older sessions past the scan window, one window at a time.
 *
 *  A session search reads the newest `session.search_scan_window` sessions. When
 *  that cuts it short, the Older Sessions pane shows a button under its note; each press asks
 *  the gateway for the next older window (`window=N`) and appends that window's
 *  matches below a divider naming the range the reply says it read. A new query
 *  or scope starts over.
 *
 *  Windows are positional, so a walk is only valid against the newest reply it
 *  started from. Any later newest reply, with or without a scan note, discards the
 *  walk, and so does an older reply with a lower total or a start that shows the
 *  scan window was resized; the walk then starts again from the newest window.
 *
 *  The sidebar's top search lane lists open sessions only, so it offers no older
 *  window: an older window's matches are almost always closed sessions. */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, SEARCH_MIN_CHARS } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { errMessage } from '../../utils/thunkError'
import { historyRowIdentity } from './rowIdentity'
import { sessionSearchRange, type SessionSearchAnswered, type SessionSearchScan } from './search'

/** One older window's matches, and the range of sessions it read (1-based, newest first). */
export interface OlderSearchWindow<R> {
  from: number
  to: number
  /** Matches the gateway returned before duplicates from earlier windows were removed. */
  matched: number
  rows: R[]
}

export interface OlderSearchWindows<R> {
  windows: OlderSearchWindow<R>[]
  /** How much the search read with every appended window counted, or null once it read everything. */
  scan: SessionSearchScan | null
  /** How many sessions the next window reads, or null when none is left. */
  nextCount: number | null
  /** The range the newest window read, while the search can page past it. */
  newestRange: { from: number; to: number } | null
  /** Whether the windows cover only sessions stored on this machine. */
  local: boolean
  /** Set once the reader searched every older window. */
  exhausted: boolean
  loading: boolean
  failed: boolean
  /** The rejected request, or null when the gateway returned an invalid window. */
  error: unknown | null
  /** Changes when the newest window must be searched again before the walk continues. */
  refreshNewest: number
  loadNext: () => void
  /** Discard every appended window and pending reply. */
  reset: () => void
  /** Remove one appended row after its local session is deleted. */
  drop: (identity: string) => void
}

/** The search's older windows, for the query and folder scope the newest window answered.
 *  The caller drops a row its newest window already lists. */
export function useOlderSearchWindows<R extends { key: string; instance_id?: string }>({ query, folderId, scan, answered }: {
  query: string
  folderId: string | null
  /** The newest window's scan note, or null when it read every session. */
  scan: SessionSearchScan | null
  /** The query and scope the newest window's result answered: the button waits until they are the current ones. */
  answered: SessionSearchAnswered | null
}): OlderSearchWindows<R> {
  const q = query.trim()
  const [state, setState] = useState<{ windows: OlderSearchWindow<R>[]; scan: SessionSearchScan | null; done: boolean }>(
    { windows: [], scan: null, done: false },
  )
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [error, setError] = useState<unknown | null>(null)
  const [refreshNewest, setRefreshNewest] = useState(0)
  // Bumped on every reset, so an answer for an earlier query or scope is dropped.
  const token = useRef(0)
  // Set from the press until its request settles, even past a reset: the button
  // stays busy, so a second pass never runs beside one the server is still folding.
  const inFlight = useRef(false)
  // The newest reply the walk was cut against and the highest total seen since,
  // or null when no walk is under way.
  const walk = useRef<{ newest: SessionSearchScan; total: number } | null>(null)
  const reset = useCallback(() => {
    token.current += 1
    walk.current = null
    setState({ windows: [], scan: null, done: false })
    setFailed(false)
    setError(null)
  }, [])
  useEffect(() => reset(), [q, folderId, reset])
  const fresh = answered != null && answered.query === q && answered.folderId === folderId
  // The scan window's size, read off the newest window, which the gateway cut short at it.
  const newest = fresh && scan && (scan.start ?? 0) === 0 ? scan : null
  useEffect(() => {
    if (fresh && walk.current && newest !== walk.current.newest) reset()
  }, [fresh, newest, reset])
  const size = newest ? newest.searched : 0
  const current = state.done ? null : (state.scan ?? newest)
  const nextCount = current && size > 0 && q.length >= SEARCH_MIN_CHARS
    ? Math.min(size, current.total - current.searched)
    : null
  const loadNext = useCallback(() => {
    if (!current || !newest || nextCount == null || inFlight.current) return
    inFlight.current = true
    if (walk.current == null) walk.current = { newest, total: current.total }
    const mine = token.current
    const index = state.windows.length + 1
    setLoading(true)
    setFailed(false)
    setError(null)
    api.sessionsSearch(q, undefined, folderId ?? undefined, index).then((d: { sessions?: R[] }) => {
      inFlight.current = false
      setLoading(false)
      if (mine !== token.current) return
      const got = sessionSearchRange(d)
      if (got != null && walk.current != null) {
        if (got.total < walk.current.total) {
          reset()
          setRefreshNewest(n => n + 1)
          return
        }
        if (got.total > walk.current.total) walk.current.total = got.total
      }
      // A positive start for another window means the scan window was resized: the
      // walk starts again at the new size. A start of 0 or none is a gateway that
      // ignores `window`, so the reply is not appended and the walk does not restart.
      if (got?.start && got.start !== index * size) {
        reset()
        setRefreshNewest(n => n + 1)
        return
      }
      if (!got || got.start !== index * size) {
        setFailed(true)
        return
      }
      const seen = new Set<string>(state.windows.flatMap(w => w.rows.map(historyRowIdentity)))
      const matches = d.sessions ?? []
      const rows = matches.filter(r => !seen.has(historyRowIdentity(r)))
      const left = got.searched < got.total
      setState(s => ({
        windows: [...s.windows, { from: got.start! + 1, to: got.searched, matched: matches.length, rows }],
        scan: left ? { ...got, local: current.local } : null,
        done: !left,
      }))
    }, (error: unknown) => {
      inFlight.current = false
      setLoading(false)
      if (mine !== token.current) return
      setError(error)
      setFailed(true)
    })
  }, [current, newest, nextCount, size, state.windows, q, folderId, reset])
  const drop = useCallback((identity: string) => {
    setState(s => ({
      ...s,
      windows: s.windows.map(window => ({
        ...window,
        rows: window.rows.filter(row => historyRowIdentity(row) !== identity),
      })),
    }))
  }, [])
  return {
    windows: state.windows,
    // The note keeps showing the newest result while a new query is pending, as before.
    scan: state.done ? null : (state.scan ?? scan),
    nextCount,
    newestRange: size > 0 ? { from: 1, to: size } : null,
    local: newest?.local ?? false,
    exhausted: state.done,
    loading,
    failed,
    error,
    refreshNewest,
    loadNext,
    reset,
    drop,
  }
}

/** The divider above one older window's matches: "Sessions 2,001 to 4,000". */
export function OlderWindowDivider({ from, to }: { from: number; to: number }) {
  return (
    <div className="px-2 pt-3 pb-1 text-[11px] font-semibold text-muted select-none" data-testid="search-older-window-divider">
      {i18nT('pages.chatSidebar.search_older_window_range', { from: fmtNumber(from), to: fmtNumber(to) })}
    </div>
  )
}

/** The button that searches the next older window, its pending line and its failure,
 *  and the line that takes its place once every window was searched. The button stays
 *  focusable while it is busy, so a keyboard reader keeps their place. */
export function SearchOlderButton({ older, className = '' }: {
  older: Pick<OlderSearchWindows<unknown>, 'nextCount' | 'loading' | 'failed' | 'error' | 'loadNext' | 'exhausted' | 'local'>
  className?: string
}) {
  const pressed = useRef(false)
  const doneLine = useRef<HTMLDivElement>(null)
  const failureTitle = i18nT('pages.chatSidebar.search_older_window_failed')
  const failureMessage = older.error != null ? (errMessage(older.error) || failureTitle) : failureTitle
  useEffect(() => {
    if (!older.exhausted || !pressed.current) return
    pressed.current = false
    // The pressed button is gone. When it still held focus, focus fell to the page,
    // and lands on the line that replaced it; focus the reader moved elsewhere stays.
    const active = document.activeElement
    if (active == null || active === document.body) doneLine.current?.focus()
  }, [older.exhausted])
  if (older.exhausted) {
    return (
      <div ref={doneLine} tabIndex={-1} className={`${className} text-muted outline-none`} data-testid="search-older-all-searched">
        {i18nT(older.local
          ? 'pages.chatSidebar.search_older_window_all_searched_local'
          : 'pages.chatSidebar.search_older_window_all_searched')}
      </div>
    )
  }
  if (older.nextCount == null) return null
  return (
    <div className={className}>
      {older.failed && (
        <ErrorNotice
          askAgent
          actionPlacement="below"
          className="mb-1 text-left"
          title={older.error != null ? failureTitle : undefined}
          message={failureMessage}
          report={older.error != null ? reportForError(older.error) : undefined}
          testId="search-older-failed"
        />
      )}
      <Btn
        type="button"
        className="text-accent hover:underline bg-transparent border-none p-0 hover:bg-transparent text-[11px] aria-disabled:cursor-default aria-disabled:opacity-60"
        busy={older.loading}
        onClick={() => {
          pressed.current = true
          older.loadNext()
        }}
        data-testid="search-older-button"
      >
        {older.loading
          ? i18nT('components.commandPalette.searching')
          : i18nT('pages.chatSidebar.search_older_window', { count: older.nextCount, number: fmtNumber(older.nextCount) })}
      </Btn>
    </div>
  )
}

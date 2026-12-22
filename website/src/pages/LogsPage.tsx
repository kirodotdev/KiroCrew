import { useState, useEffect, useRef, useCallback, useContext, useMemo, useId, type ReactNode } from 'react'
import { Virtuoso, type VirtuosoHandle } from 'react-virtuoso'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { WsContext } from '../App'
import { PageHeader } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { LAYOUT } from '../components/layout'

import { i18nT } from '../i18n/t'
const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR'] as const
// The chip text, by level. Literal keys so the catalog gates see each one; the
// level value sent to the backend stays the constant.
const LEVEL_LABEL: Record<(typeof LEVELS)[number], () => string> = {
  DEBUG: () => i18nT('pages.logsPage.level_debug'),
  INFO: () => i18nT('pages.logsPage.level_info'),
  WARNING: () => i18nT('pages.logsPage.level_warning'),
  ERROR: () => i18nT('pages.logsPage.level_error'),
}

/** The thrown value's own sentence — the api client rejects with an `ApiError`,
 *  so this is the backend's message; anything else is stringified rather than
 *  swallowed. */
const errMsg = (e: unknown): string => (e instanceof Error && e.message ? e.message : String(e))
/** A line's place in `LEVELS` for the level filter. A level the chips do not
 *  list (Python's `CRITICAL`, or any custom level) ranks above `ERROR`, so it
 *  shows at every filter: `indexOf` gave it -1, which hid it at all four. */
const lineRank = (lvl: string) => {
  const i = LEVELS.indexOf(lvl as (typeof LEVELS)[number])
  return i === -1 ? LEVELS.length : i
}
const levelColor = (lvl: string) => lvl === 'ERROR' || lvl === 'CRITICAL' ? 'text-danger' : lvl === 'WARNING' ? 'text-warn' : lvl === 'DEBUG' ? 'text-muted' : 'text-text'
const levelBg = (lvl: string, active: boolean) => {
  if (!active) return 'bg-transparent text-muted border-border hover:border-border-strong hover:text-text'
  if (lvl === 'DEBUG') return 'bg-muted text-muted-fg border-muted'
  if (lvl === 'INFO') return 'bg-info text-info-fg border-info'
  if (lvl === 'WARNING') return 'bg-warn text-warn-fg border-warn'
  return 'bg-danger text-danger-fg border-danger'
}

/** Reusable log viewer — used in LogsPage and ActivityViewer */
export function LogViewer({ compact }: { compact?: boolean }) {
  const [lines, setLines] = useState<{ level: string; msg: string }[]>([])
  const queryClient = useQueryClient()
  const [search, setSearch] = useState('')
  const [matchesOnly, setMatchesOnly] = useState(false)
  const [autoFollow, setAutoFollow] = useState(true)
  const [wrapLines, setWrapLines] = useState(true)
  const [newestFirst, setNewestFirst] = useState(false)
  const [atTop, setAtTop] = useState(true)
  const virtuosoRef = useRef<VirtuosoHandle>(null)
  const { subscribeLogs } = useContext(WsContext)

  // useQuery rather than a bare `.then()`: a rejected read used to be an
  // unhandled rejection with the selector silently stuck on the default.
  const levelQuery = useQuery<{ level: string }>({
    queryKey: ['logs', 'level'],
    queryFn: () => api.logLevel(),
  })
  // The backend's level, INFO while that is loading.
  const currentLevel = levelQuery.data?.level ?? 'INFO'

  const onLog = useCallback((data: { level: string; msg: string }) => {
    setLines(prev => { const next = [...prev, data]; return next.length > LAYOUT.LOG_LINE_CAP ? next.slice(-LAYOUT.LOG_LINE_CAP) : next })
  }, [])

  useEffect(() => {
    subscribeLogs(onLog)
    return () => subscribeLogs(null)
  }, [subscribeLogs, onLog])

  // A refused change keeps the old level selected AND says so — the `if (r.ok)`
  // it replaces dropped both the `{ ok: false }` body and a rejected request.
  const levelMutation = useMutation({
    mutationFn: async (level: string) => {
      const r = await api.setLogLevel(level)
      if (!r?.ok) throw new Error(r?.error || i18nT('pages.logsPage.level_change_failed'))
      return level
    },
    // Into the shared cache, not this viewer's state: the client never treats a
    // read as stale, so a second viewer (the Activity panel's Logs tab, the
    // Developer panel) or this page after a remount would otherwise keep showing
    // and filtering by the level from before the change.
    // A read still in flight is then cancelled, or its older answer would land
    // after this write and put the old level back. The order matters: a manual
    // write becomes the state a cancel reverts to, so writing first keeps the
    // new level and drops the late answer.
    onSuccess: (level) => {
      queryClient.setQueryData(['logs', 'level'], { level })
      void queryClient.cancelQueries({ queryKey: ['logs', 'level'], exact: true })
    },
  })
  const changeLevel = (level: string) => levelMutation.mutate(level)
  const levelLabelId = useId()

  const { filtered, matchCount } = useMemo(() => {
    const levelIdx = LEVELS.indexOf(currentLevel as typeof LEVELS[number])
    const levelFiltered = lines.filter(l => lineRank(l.level) >= levelIdx)
    const q = search.toLowerCase()
    // newestFirst reverses the display (latest at top); default is latest-last (tail).
    if (!q) {
      const base = levelFiltered.map(l => ({ ...l, match: false }))
      return { filtered: newestFirst ? [...base].reverse() : base, matchCount: 0 }
    }
    const result = levelFiltered.map(l => ({ ...l, match: l.msg.toLowerCase().includes(q) }))
    const matched = result.filter(l => l.match)
    const display = matchesOnly ? matched : result
    return { filtered: newestFirst ? [...display].reverse() : display, matchCount: matched.length }
  }, [lines, search, matchesOnly, currentLevel, newestFirst])

  // Re-align to the latest end when filters / tail / direction change.
  useEffect(() => {
    if (autoFollow && filtered.length > 0) {
      virtuosoRef.current?.scrollToIndex({ index: newestFirst ? 0 : filtered.length - 1, behavior: 'smooth' })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, matchesOnly, autoFollow, newestFirst])

  // Newest-first live-follow: followOutput only tracks the bottom, so pin to the
  // top (index 0) as new lines prepend. Gated on atTop so streaming logs don't
  // yank the user back up while they're scrolled down reading older entries —
  // mirrors followOutput's auto-pause in latest-last mode.
  useEffect(() => {
    if (autoFollow && newestFirst && atTop && filtered.length > 0) {
      virtuosoRef.current?.scrollToIndex({ index: 0 })
    }
  }, [filtered.length, autoFollow, newestFirst, atTop])

  const toggleTail = useCallback(() => {
    setAutoFollow(p => !p)
    if (!autoFollow && filtered.length > 0) {
      virtuosoRef.current?.scrollToIndex({ index: newestFirst ? 0 : filtered.length - 1, behavior: 'smooth' })
    }
  }, [autoFollow, filtered.length, newestFirst])

  const highlight = (msg: string) => {
    const q = search.toLowerCase()
    if (!q) return <>{msg}</>
    const parts: (string | ReactNode)[] = []
    let remaining = msg, lower = remaining.toLowerCase(), idx = lower.indexOf(q), key = 0
    while (idx !== -1) {
      parts.push(remaining.slice(0, idx))
      parts.push(<mark key={key++} className="bg-transparent text-accent font-bold">{remaining.slice(idx, idx + q.length)}</mark>)
      remaining = remaining.slice(idx + q.length)
      lower = remaining.toLowerCase()
      idx = lower.indexOf(q)
    }
    parts.push(remaining)
    return <>{parts}</>
  }

  const sz = compact ? { btn: 'px-2 py-0.5 text-[11px]', input: 'px-2 py-0.5 text-[11px]', row: 'text-[12px]', gap: 'gap-1 mb-2', label: 'text-[11px]' }
    : { btn: 'px-3.5 py-[5px] text-[13px]', input: 'px-3 py-1.5 text-[13px]', row: 'text-[13px]', gap: 'gap-1.5 mb-3', label: 'text-[13px]' }

  const toolbarRail = compact ? '' : 'pl-rail-offset-0 pr-rail-offset-0'

  return (
    <div className={`flex-1 flex flex-col min-h-0 ${compact ? '' : 'px-4 md:px-6 pb-8'}`}>
      <div className={`flex ${sz.gap} flex-wrap items-center ${toolbarRail}`}>
        <span id={levelLabelId} className={`${sz.label} text-muted mr-1`}>{i18nT('pages.logsPage.log_level')}</span>
        {/* One-of-four choice: a radio group, so the chosen level is announced
            and not shown by colour alone. */}
        <RadioChipGroup className={`flex flex-wrap items-center ${compact ? 'gap-1' : 'gap-1.5'}`} ariaLabelledBy={levelLabelId}>
          {LEVELS.map(l => (
            <button key={l} type="button" {...radioChip(currentLevel === l)} className={`${sz.btn} rounded-full font-medium font-body cursor-pointer border transition-all ${levelBg(l, currentLevel === l)}`} onClick={() => changeLevel(l)}>{LEVEL_LABEL[l]()}</button>
          ))}
        </RadioChipGroup>
        {/* A log panel holds no draft, so both failures offer the hand-off. */}
        <ErrorNotice message={levelQuery.isError ? errMsg(levelQuery.error) : ''} variant="inline" askAgent testId="logs-level-error" />
        <ErrorNotice message={levelMutation.isError ? errMsg(levelMutation.error) : ''} variant="inline" askAgent onDismiss={() => levelMutation.reset()} testId="logs-level-change-error" />
      </div>
      {/* `flex-wrap` for the same reason the level row above it carries one: the
          three trailing toggles are `whitespace-nowrap` and the filter field is
          `flex-1`, so at 390px the row needs 154px more than it has. Nothing here
          scrolls, so without wrapping `Wrap` sits 74px past the right edge and
          `Tail` 154px past it — off-screen and untappable, which is a WCAG 1.4.10
          Reflow failure rather than a cosmetic one. */}
      <div className={`flex gap-2 flex-wrap ${compact ? 'mb-2' : 'mb-3'} items-center ${toolbarRail}`}>
        <input type="text" aria-label={i18nT('pages.logsPage.filter_logs')} placeholder={i18nT('pages.logsPage.filter_logs_2')} value={search}
          onChange={e => { const v = e.target.value; setSearch(v); if (!v) setMatchesOnly(false) }}
          className={`flex-1 ${sz.input} rounded-lg border border-border bg-bg-elevated text-text font-mono placeholder:text-muted focus:outline-hidden focus-visible:border-accent`}
        />
        {search && (
          <>
            <button className={`${sz.btn} rounded cursor-pointer border transition-all whitespace-nowrap ${matchesOnly ? 'bg-bg-elevated border-border-strong text-text' : 'bg-transparent border-border text-muted'}`}
              aria-pressed={matchesOnly}
              onClick={() => setMatchesOnly(p => !p)}>{i18nT('pages.logsPage.matches_only')}</button>
            <span className={`${sz.label} text-muted whitespace-nowrap`}>{i18nT('pages.logsPage.matches_count', { count: matchCount })}</span>
          </>
        )}
        <button className={`${sz.btn} rounded cursor-pointer border transition-all whitespace-nowrap ml-auto ${newestFirst ? 'bg-bg-elevated border-border-strong text-text' : 'bg-transparent border-border text-muted'}`}
          onClick={() => setNewestFirst(p => !p)}>{newestFirst ? i18nT('pages.logsPage.latest_first') : i18nT('pages.logsPage.latest_last')}</button>
        <button className={`${sz.btn} rounded cursor-pointer border transition-all whitespace-nowrap ${wrapLines ? 'bg-bg-elevated border-border-strong text-text' : 'bg-transparent border-border text-muted'}`}
          onClick={() => setWrapLines(p => !p)}>{wrapLines ? i18nT('pages.logsPage.wrap_on') : i18nT('pages.logsPage.wrap_off')}</button>
        <button className={`${sz.btn} rounded cursor-pointer border transition-all whitespace-nowrap ${autoFollow ? 'bg-bg-elevated border-border-strong text-text' : 'bg-transparent border-border text-muted'}`}
          onClick={toggleTail}>{autoFollow ? i18nT('pages.logsPage.tail_on') : i18nT('pages.logsPage.tail_off')}</button>
      </div>
      <div className={`flex-1 flex flex-col min-h-0 ${compact ? 'border border-border rounded-lg overflow-hidden mb-2' : 'card-glow border border-border bg-card rounded-lg p-5 animate-rise shadow-sm transition-all'}`}>
        <Virtuoso ref={virtuosoRef} data={filtered} followOutput={autoFollow && !newestFirst ? 'smooth' : false}
          atTopStateChange={setAtTop}
          style={{ flex: 1, minHeight: 0 }}
          itemContent={(_i, l) => (
            <div data-testid="log-line" className={`font-mono ${sz.row} ${wrapLines ? 'whitespace-pre-wrap break-words' : 'whitespace-pre'} px-2.5 py-0.5 leading-[1.7] ${l.match ? 'border-l-2 border-accent bg-accent/10' : ''} ${levelColor(l.level)}`}>
              {l.match ? highlight(l.msg) : l.msg}
            </div>
          )}
        />
      </div>
    </div>
  )
}

export default function LogsPage() {
  return (
    <>
      <PageHeader title={i18nT('pages.logsPage.live_logs')} subtitle={i18nT('pages.logsPage.real_time_application_output')} />
      <LogViewer />
    </>
  )
}

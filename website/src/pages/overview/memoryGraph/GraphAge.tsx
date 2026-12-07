import { useEffect, useId, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { Btn } from '../../../components/ui'
import { GraphBar, type GraphLoadSteps } from './GraphLoading'
import { fmtRelative } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'

/** How often the age is worded again: its smallest step past a minute is a minute. */
const TICK_MS = 30_000

/**
 * How old the drawn picture is, and Refresh. While a read a person asked for
 * runs, the age's own slot shows the read's current stage and its count in
 * place of the age, and a 2 px bar runs along the slot's bottom edge, inside
 * the row's height. While the server catches the layout up with no read
 * waiting, its stage and count take the same slot, with no bar; on a phone the
 * count alone shows (`done / total`, the stage's `brief`), the stage and count
 * as its name. The row keeps its height before, during and after either, so the
 * heading, the search row and the canvas never move. One stage at a time; a
 * screen reader hears each stage's name once (never each count). The picture
 * stays until the swap. The age is the product's own relative time
 * (`fmtRelative`, short style). `held`: a dropped picture is read again; the age
 * (the dropped picture's) keeps its place unseen and Refresh is off, with no bar
 * here (the read's step shows in the cleared canvas).
 */
export function GraphAge({ savedAt, refreshing, bar, steps, due = false, onRefresh, held = false }: {
  savedAt: number | undefined
  refreshing: boolean
  /** The read's share done, 0 to 1 (null: no number yet). */
  bar: number | null
  /** The read's stages (the build's while it waits for one); given with no
   *  read, the server's catch-up alone. */
  steps?: GraphLoadSteps | null
  /** A reply named a newer build than the drawn one: Refresh shows as the
   *  primary action, since only it brings the new picture. */
  due?: boolean
  onRefresh: () => void
  held?: boolean
}) {
  const id = useId()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS)
    return () => window.clearInterval(timer)
  }, [savedAt])
  if (savedAt === undefined) return null
  const reading = refreshing && !held
  const stage = reading ? steps?.stages.find(s => s.state === 'current') ?? null : null
  // The server's catch-up with no read waiting: its one stage, in the age's place.
  const catchUp = !refreshing && !held ? steps?.stages.find(s => s.state === 'current') : undefined
  const value = bar === null ? undefined : Math.round(Math.max(0, Math.min(1, bar)) * 100)
  const named = catchUp ? (catchUp.count ? `${catchUp.label} ${catchUp.count}` : catchUp.label) : ''
  // The age and Refresh on one line, one group that wraps whole. On a screen
  // too narrow for it the words give way, never Refresh: a stage's name is cut
  // with an ellipsis and its count stays whole (the bar's name and the live
  // region keep the full text).
  return <span role="group" className="inline-flex min-w-0 max-w-full items-center gap-2 whitespace-nowrap text-sm font-normal" data-testid="memory-graph-age">
    <span className="relative inline-flex min-w-0 items-center self-stretch">
      <span id={id} data-testid="memory-graph-age-text" className={held ? 'flex min-w-0 items-center text-muted invisible' : 'flex min-w-0 items-center text-muted'}>
        {catchUp
          ? <span role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={value} aria-label={named} title={named}
            data-testid="memory-graph-catch-up" className="flex min-w-0 items-center tabular-nums">
            <span aria-hidden="true" className="flex min-w-0 items-center max-md:hidden"><span className="min-w-0 truncate">{catchUp.label}</span>{catchUp.count && <span className="shrink-0 pl-2">{catchUp.count}</span>}</span>
            <span aria-hidden="true" className="shrink-0 md:hidden">{catchUp.brief ?? catchUp.count ?? catchUp.label}</span>
          </span>
          : !reading
          ? <span className="min-w-0 truncate">{i18nT('pages.overview.memoryGraphTab.updated_ago', { ago: fmtRelative(Math.min(savedAt, now), { now, style: 'short' }) })}</span>
          : stage
            ? <><span data-testid="memory-graph-age-stage" className="min-w-0 truncate">{stage.label}</span>{stage.count && <> <span data-testid="memory-graph-age-count" className="ml-1 shrink-0 tabular-nums">{stage.count}</span></>}</>
            : <span className="min-w-0 truncate">{i18nT('pages.overview.memoryGraphTab.loading_graph_data')}</span>}
      </span>
      {reading && <GraphBar progress={bar} labelledBy={id} className="absolute inset-x-0 bottom-0 [&_[role=progressbar]]:h-0.5" />}
    </span>
    {/* The one live region of the read: the stage's name, so each stage is heard once. */}
    <span aria-live="polite" data-testid="memory-graph-age-live" className="sr-only">{reading ? stage?.label ?? '' : ''}</span>
    {/* A press during a read starts no second one. */}
    <Btn data-testid="memory-graph-refresh" disabled={held} primary={due && !refreshing && !held} data-due={(due && !held) || undefined} aria-disabled={refreshing || undefined} className="shrink-0 aria-disabled:opacity-50 aria-disabled:cursor-default disabled:opacity-50 disabled:cursor-default" onClick={() => { if (!refreshing) onRefresh() }}>
      <RefreshCw className="lucide-inline" aria-hidden="true" /> {i18nT('pages.overview.memoryGraphTab.refresh')}
    </Btn>
  </span>
}

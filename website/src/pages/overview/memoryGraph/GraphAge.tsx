import { useEffect, useId, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { Btn } from '../../../components/ui'
import { GraphBar, type GraphLoadSteps } from './GraphLoading'
import { fmtRelative } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'

/** How often the age is worded again: its smallest step past a minute is a minute. */
const TICK_MS = 30_000

/**
 * How old the drawn picture is, and Refresh. While a read runs, the age's own
 * slot shows the read's current stage and its count in place of the age, and a
 * 2 px bar runs along the slot's bottom edge, inside the row's height: the row
 * keeps its height before, during and after a read, so the heading, the search
 * row and the canvas never move. One stage at a time; a screen reader hears each
 * stage's name once (never each count). The picture stays until the swap. The age
 * is the product's own relative time (`fmtRelative`, short style). `held`: a
 * dropped picture is read again; the age (the dropped picture's) keeps its place
 * unseen and Refresh is off, with no bar here (the read's step shows in the
 * cleared canvas).
 */
export function GraphAge({ savedAt, refreshing, bar, steps, onRefresh, held = false }: {
  savedAt: number | undefined
  refreshing: boolean
  /** The read's share done, 0 to 1 (null: no number yet). */
  bar: number | null
  /** The read's stages (the build's while it waits for one). */
  steps?: GraphLoadSteps | null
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
  // The age and Refresh on one line, one group that wraps whole.
  return <span role="group" className="inline-flex items-center gap-2 whitespace-nowrap text-sm font-normal" data-testid="memory-graph-age">
    <span className="relative inline-flex items-center self-stretch">
      <span id={id} data-testid="memory-graph-age-text" className={held ? 'text-muted invisible' : 'text-muted'}>
        {!reading
          ? i18nT('pages.overview.memoryGraphTab.updated_ago', { ago: fmtRelative(Math.min(savedAt, now), { now, style: 'short' }) })
          : stage
            ? <>{stage.label}{stage.count && <> <span data-testid="memory-graph-age-count" className="ml-1 tabular-nums">{stage.count}</span></>}</>
            : i18nT('pages.overview.memoryGraphTab.loading_graph_data')}
      </span>
      {reading && <GraphBar progress={bar} labelledBy={id} className="absolute inset-x-0 bottom-0 [&_[role=progressbar]]:h-0.5" />}
    </span>
    {/* The one live region of the read: the stage's name, so each stage is heard once. */}
    <span aria-live="polite" data-testid="memory-graph-age-live" className="sr-only">{reading ? stage?.label ?? '' : ''}</span>
    {/* A press during a read starts no second one. */}
    <Btn data-testid="memory-graph-refresh" disabled={held} aria-disabled={refreshing || undefined} className="aria-disabled:opacity-50 aria-disabled:cursor-default disabled:opacity-50 disabled:cursor-default" onClick={() => { if (!refreshing) onRefresh() }}>
      <RefreshCw className="lucide-inline" aria-hidden="true" /> {i18nT('pages.overview.memoryGraphTab.refresh')}
    </Btn>
  </span>
}

import { useEffect, useId, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { Btn } from '../../../components/ui'
import { GraphBar, type GraphLoadSteps } from './GraphLoading'
import { fmtRelative } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'

/** How often the age is worded again: its smallest step past a minute is a minute. */
const TICK_MS = 30_000

/**
 * How old the drawn picture is, and Refresh. While a read runs, the bar under
 * them shows how far it has come, with its stage (a layout build's stages, the
 * server's catch-up it waits for, the memories read); the picture stays until
 * the swap. While the server catches the layout up with no read waiting, the
 * same bar shows that with its counts, and nothing moves when it ends. The age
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
  /** The stage under the bar (useGraphPicture's `steps`); given with no read,
   *  the bar shows for the server's catch-up alone. */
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
  // One group that wraps whole: the age and Refresh on one line, the bar under them.
  return <span className="inline-flex flex-col gap-1 text-sm font-normal" data-testid="memory-graph-age">
    <span className="inline-flex items-center gap-2 whitespace-nowrap">
      <span id={id} className={held ? 'text-muted invisible' : 'text-muted'}>{i18nT('pages.overview.memoryGraphTab.updated_ago', { ago: fmtRelative(Math.min(savedAt, now), { now, style: 'short' }) })}</span>
      {/* A press during a read starts no second one. */}
      <Btn data-testid="memory-graph-refresh" disabled={held} aria-disabled={refreshing || undefined} className="aria-disabled:opacity-50 aria-disabled:cursor-default disabled:opacity-50 disabled:cursor-default" onClick={() => { if (!refreshing) onRefresh() }}>
        <RefreshCw className="lucide-inline" aria-hidden="true" /> {i18nT('pages.overview.memoryGraphTab.refresh')}
      </Btn>
    </span>
    {/* An asked read's bar, or the server's catch-up over the drawn picture
        (steps with no read): either way the picture holds still under it. */}
    {(refreshing || steps) && !held && <GraphBar progress={bar} labelledBy={id} stages={steps?.stages} className="w-full" />}
  </span>
}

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
 * runs, the bar under them shows how far it has come, with its stage (a layout
 * build's stages, the server's catch-up it waits for, the memories read); the
 * picture stays until the swap. While the server catches the layout up with no
 * read waiting, its stage and count take the age's place in the title row, with
 * no bar and no row of their own; on a phone the count alone shows, with no
 * word (`done / total`, the stage's `brief`), the stage and count as its name.
 * Refresh sits at the row's end, so neither the switch nor a growing count
 * moves it. The age
 * is the product's own relative time (`fmtRelative`, short style). `held`: a
 * dropped picture is read again; the age (the dropped picture's) keeps its place
 * unseen and Refresh is off, with no bar here (the read's step shows in the
 * cleared canvas).
 */
export function GraphAge({ savedAt, refreshing, bar, steps, due = false, onRefresh, held = false }: {
  savedAt: number | undefined
  refreshing: boolean
  /** The read's share done, 0 to 1 (null: no number yet). */
  bar: number | null
  /** The stage under the bar (useGraphPicture's `steps`); given with no read,
   *  the bar shows for the server's catch-up alone. */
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
  // The server's catch-up with no read waiting: its one stage, in the age's place.
  const catchUp = !refreshing && !held ? steps?.stages.find(s => s.state === 'current') : undefined
  const age = i18nT('pages.overview.memoryGraphTab.updated_ago', { ago: fmtRelative(Math.min(savedAt, now), { now, style: 'short' }) })
  const value = bar === null ? undefined : Math.round(Math.max(0, Math.min(1, bar)) * 100)
  const named = catchUp ? (catchUp.count ? `${catchUp.label} ${catchUp.count}` : catchUp.label) : ''
  // One group: the age and Refresh on one line, a read's bar under them. Below the phone
  // breakpoint the group always takes its own row under the title, so a longer age never
  // moves it to a row of its own and the controls under it never jump.
  return <span className="inline-flex min-w-0 grow flex-col gap-1 text-sm font-normal max-md:basis-full" data-testid="memory-graph-age">
    <span className="flex items-center gap-2 whitespace-nowrap">
      {catchUp
        ? <span id={id} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={value} aria-label={named} title={named}
          data-testid="memory-graph-catch-up" className="text-muted tabular-nums">
          <span aria-hidden="true" className="max-md:hidden">{catchUp.label}{catchUp.count && <span className="pl-2">{catchUp.count}</span>}</span>
          <span aria-hidden="true" className="md:hidden">{catchUp.brief ?? catchUp.count ?? catchUp.label}</span>
        </span>
        : <span id={id} className={held ? 'text-muted invisible' : 'text-muted'}>{age}</span>}
      {/* A press during a read starts no second one. At the row's end, so the text before it never moves it. */}
      <Btn data-testid="memory-graph-refresh" disabled={held} primary={due && !refreshing && !held} data-due={(due && !held) || undefined} aria-disabled={refreshing || undefined} className="ml-auto aria-disabled:opacity-50 aria-disabled:cursor-default disabled:opacity-50 disabled:cursor-default" onClick={() => { if (!refreshing) onRefresh() }}>
        <RefreshCw className="lucide-inline" aria-hidden="true" /> {i18nT('pages.overview.memoryGraphTab.refresh')}
      </Btn>
    </span>
    {/* A read a person asked for: its bar, the picture holding still under it. */}
    {refreshing && !held && <GraphBar progress={bar} labelledBy={id} stages={steps?.stages} className="w-full" />}
  </span>
}

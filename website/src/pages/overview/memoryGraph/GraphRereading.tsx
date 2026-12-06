/**
 * The Graph tab while a dropped picture is read again (a gone check that could
 * not answer): nothing of the dropped picture is drawn or takes input. The frame
 * and the controls stay where they were, off, so nothing moves (Refresh too, in
 * the title row, with no age: the age was the dropped picture's); only the canvas
 * is cleared, and the read's step (`Reading memories`, read of total) shows inside
 * it. The step enters after 300 ms (`animate-rise-late`), so a read that ends
 * sooner shows only the cleared canvas. The caller keeps its own `Card` around
 * this, the one the graph is drawn in, so the card does not mount again (and
 * rise) as the read starts and ends.
 */
import type { ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import { Btn, CardTitle } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { GraphLoading, type GraphLoadSteps } from './GraphLoading'

export function GraphRereading({ name, controls, height, bar, steps }: {
  name: ReactNode; controls: ReactNode; height: number; bar: number | null; steps: GraphLoadSteps | null
}) {
  return <>
    <CardTitle className="flex-wrap gap-y-1">
      {name}
      <span className="inline-flex flex-col gap-1 text-sm font-normal">
        <Btn data-testid="memory-graph-refresh" disabled className="disabled:opacity-50 disabled:cursor-default">
          <RefreshCw className="lucide-inline" aria-hidden="true" /> {i18nT('pages.overview.memoryGraphTab.refresh')}
        </Btn>
      </span>
    </CardTitle>
    {controls}
    <div className="relative">
      <div data-testid="memory-graph-canvas-cleared" className="relative w-full overflow-hidden rounded-md border border-border bg-bg-elevated" style={{ height }} />
      <div data-testid="memory-graph-rereading" className="pointer-events-none absolute inset-x-4 top-4 animate-rise-late">
        <GraphLoading progress={bar} steps={steps} />
      </div>
    </div>
  </>
}

/**
 * The Graph tab's body while a dropped picture is read again (a gone check that
 * could not answer): nothing of the dropped picture is drawn or takes input. The
 * controls stay where they were, off, so nothing moves; only the canvas is cleared,
 * and the read's step (`Reading memories`, read of total) shows inside it. The step
 * enters after 300 ms (`animate-rise-late`), so a read that ends sooner shows only
 * the cleared canvas. The caller keeps its own `Card` and title row around this, the
 * ones the graph is drawn with, so neither mounts again (or moves) as the read
 * starts and ends.
 */
import type { ReactNode } from 'react'
import { GraphLoading, type GraphLoadSteps } from './GraphLoading'

export function GraphRereading({ controls, height, bar, steps }: {
  controls: ReactNode; height: number; bar: number | null; steps: GraphLoadSteps | null
}) {
  return <>
    {controls}
    <div className="relative">
      <div data-testid="memory-graph-canvas-cleared" className="relative w-full overflow-hidden rounded-md border border-border bg-bg-elevated" style={{ height }} />
      <div data-testid="memory-graph-rereading" className="pointer-events-none absolute inset-x-4 top-4 animate-rise-late">
        <GraphLoading progress={bar} steps={steps} />
      </div>
    </div>
  </>
}

/** What the memory graph's tab draws beside its canvas that holds no graph state:
 *  the kind pills' marks, the zoom buttons, and what a search lit or a box picked. */
import type { ReactNode } from 'react'
import { Circle, Maximize2, Minus, Plus, Square, Triangle } from 'lucide-react'
import type { MemoryStoreSummary } from '../../../types'
import { Btn, IconButton, IconButtonGroup } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { fmtNumber } from '../../../i18n/format'
import { CopyToMenu } from '../memoryPage/MemoryCopyTo'
import type { GraphBoxPick } from '../memoryPage/memoryJump'
import type { KindTab } from '../memoryPage/memoryListView'

/** Each kind pill's mark: the shape its memories are drawn as, so the pills are the key. */
// Filled, with a round stroke join, so the square and triangle corners are rounded
// like the canvas marks (scripts/cosmos-rounded-marks.mjs).
const MARK = { size: 10, strokeWidth: 3, fill: 'currentColor', strokeLinejoin: 'round', className: 'shrink-0 text-muted', 'aria-hidden': true } as const
export const KIND_MARKS: Partial<Record<KindTab, ReactNode>> = {
  fact: <Circle {...MARK} />,
  directive: <Square {...MARK} />,
  episode: <Triangle {...MARK} />,
}

/** Fit, then + and − below it, in the canvas's bottom-right corner (CONTROLS_BOX). */
export function GraphZoomControls({ onFit, onZoomIn, onZoomOut }: { onFit: () => void; onZoomIn: () => void; onZoomOut: () => void }) {
  return <div className="absolute bottom-3 right-3 flex flex-col items-center gap-2">
    <IconButtonGroup>
      <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.fit_view')} aria-keyshortcuts="0" onClick={onFit}><Maximize2 size={16} aria-hidden="true" /></IconButton>
    </IconButtonGroup>
    <IconButtonGroup className="flex-col">
      <IconButton aria-label={i18nT('components.canvas.zoom_in')} aria-keyshortcuts="+" onClick={onZoomIn}><Plus size={16} aria-hidden="true" /></IconButton>
      <IconButton aria-label={i18nT('components.canvas.zoom_out')} aria-keyshortcuts="-" onClick={onZoomOut}><Minus size={16} aria-hidden="true" /></IconButton>
    </IconButtonGroup>
  </div>
}

/** The line over the canvas's top-left: how many memories a search lit, or the box
 *  being counted, or the box picked with Show in Memories and Copy to…. `litTotal`
 *  null: nothing is lit. `onShow` absent: the page has no Memories list to hand to. */
export function GraphBoxStatus({ store, litTotal, picked, pending, onShow, copying, onCopy }: {
  store: string
  litTotal: number | null
  picked: GraphBoxPick | null
  pending: boolean
  onShow?: (pick: GraphBoxPick) => void
  copying: boolean
  onCopy: (target: MemoryStoreSummary, pick: GraphBoxPick) => void
}) {
  const counting = i18nT('pages.overview.memoryGraphTab.counting_selection')
  return <>
    {/* How many memories are lit, said once, where the box count is. */}
    {litTotal !== null && !picked && !pending && <div role="status" data-testid="memory-graph-lit" className="pointer-events-auto rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-text tabular-nums shadow-sm">
      {i18nT('memoryPage.graph_found', { count: litTotal, formatted: fmtNumber(litTotal) })}
    </div>}
    {/* While a box is counted (the server first finishes a catch-up that is due):
        "Counting selection…", never an old number, for at most SELECT_GIVE_UP_MS. */}
    {pending && !picked && <div role="status" data-testid="memory-graph-counting" className="pointer-events-auto rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-muted tabular-nums shadow-sm">{counting}</div>}
    {/* Wraps on a narrow canvas, so Copy to… never falls outside it. */}
    {picked && <div role="status" className="pointer-events-auto flex max-w-full flex-wrap items-center gap-2 rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-text shadow-sm">
      <span className="tabular-nums" data-testid={pending ? 'memory-graph-counting' : undefined}>{pending ? counting : i18nT('memoryPage.graph_selected', { count: picked.count, formatted: fmtNumber(picked.count) })}</span>
      {/* Off while "Counting selection…" shows: the count they would act on is not in yet. */}
      {onShow && <Btn primary className="min-h-8 whitespace-nowrap" disabled={pending} onClick={() => onShow(picked)}>{i18nT('memoryPage.show_in_memories')}</Btn>}
      <CopyToMenu store={store} count={picked.count} disabled={copying || pending} className="min-h-8 whitespace-nowrap" onPick={target => onCopy(target, picked)} />
    </div>}
  </>
}

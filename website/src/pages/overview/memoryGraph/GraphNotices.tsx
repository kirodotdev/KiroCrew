/** The Graph tab's notices over a drawn graph: one column over its top edge,
 *  so none moves or resizes the canvas. */
import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import ErrorNotice from '../../../components/ErrorNotice'
import { errMessage } from '../../../utils/thunkError'
import { i18nT } from '../../../i18n/t'
import { noticeText } from './noticeText'

/** The ground a notice over the graph stands on, the chips' own: a notice's tint
 *  is see-through, and the dots and topic names under it would read as its text. */
export const Over = ({ children }: { children: ReactNode }) => <div className="w-full rounded-lg bg-card shadow-sm">{children}</div>

/** The narrowest the column is let be beside an open panel: below that, the panel starts under the column. */
export const NOTICES_MIN_PX = 280

/**
 * The notices over the graph, in one column over its top edge, what the page
 * keeps there (`children`: the counts, a copy's status, a failed read of the
 * picture) first. The column takes no pointer events itself, so the canvas
 * stays live around what it holds. `right` keeps it clear
 * of a panel open on the right; `below` keeps the zoom controls free.
 */
export function GraphNotices({ meaning, live, canvas, right, onHeight, below, children }: {
  /** Search by meaning is not ready; the person can search by words instead. */
  meaning: { error: unknown; onWords: () => void; onClose: () => void } | null
  /** A view's tiles, a box count, a search or a tap failed. */
  live: { error: unknown; onRetry: () => void; onClose: () => void } | null
  /** The canvas could not start: all the area shows, so it has no close control. */
  canvas: { error: unknown } | null
  right: number
  /** Told the column's height while it stands over an open panel, so the panel starts under it; 0 when it stops. */
  onHeight?: (px: number) => void
  /** The height kept free at the graph area's bottom: the zoom controls' column
   *  while they show, so the stack never lies over them, else the margin. */
  below: number
  children?: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!onHeight || !el) return
    const measure = () => onHeight(el.offsetHeight)
    measure()
    const watch = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    watch?.observe(el)
    return () => { watch?.disconnect(); onHeight(0) }
  }, [onHeight])
  // The stack ends above what is kept free at the bottom: past that, it scrolls
  // inside itself, each notice whole. Wheel and touch over it reach no graph
  // listener (those are on the canvas, a sibling), so they scroll the stack.
  return <div className={`pointer-events-none absolute left-3 top-3 flex flex-col items-start gap-2 overflow-y-auto overscroll-contain [&>*]:pointer-events-auto [&>*]:shrink-0`} ref={ref} style={{ right, maxHeight: `calc(100% - ${12 + below}px)` }} data-testid="memory-graph-notices">
    {children}
    {canvas && <Over><ErrorNotice askAgent testId="memory-graph-canvas-error" messagePlacement="below" className="w-full"
      {...noticeText(i18nT('pages.overview.memoryGraphTab.canvas_unavailable'), canvas.error)} /></Over>}
    {meaning && <Over><ErrorNotice askAgent testId="memory-graph-meaning-unavailable" className="w-full" messagePlacement="below" onDismiss={meaning.onClose}
      title={i18nT('memoryPage.meaning_unavailable')} message={errMessage(meaning.error)}
      actions={<button type="button" onClick={meaning.onWords}>{i18nT('memoryPage.search_words_instead')}</button>} /></Over>}
    {live && <Over><ErrorNotice askAgent testId="memory-graph-read-error" className="w-full" messagePlacement="below" onDismiss={live.onClose}
      {...noticeText(i18nT('pages.overview.memoryGraphTab.load_failed'), live.error)}
      actions={<button type="button" onClick={live.onRetry}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</button>} /></Over>}
  </div>
}

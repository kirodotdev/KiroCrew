/**
 * A phone's small card for the memory tapped on the graph: its kind, its topic
 * and its text (cut at three lines), in the box the search and kind controls
 * hold above the canvas, so the canvas stays whole and the tapped memory's
 * lines show. Details opens the full detail sheet; the close ends the open.
 */
import { ChevronDown, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Btn, IconButton } from '../../../components/ui'
import { THUMB } from '../memoryGraph/GraphViewControls'

export function GraphPeek({ title, topic, text, waiting, onExpand, onClose }: {
  /** The memory's kind as the full card names it. */
  title: string
  /** Its topic on the graph with that topic's count. */
  topic?: string | null
  /** The record's text, or the graph's own label while the record has not answered. */
  text?: string
  waiting: boolean
  onExpand: () => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  // Covers the controls' box exactly (its parent is that box), so the canvas never moves.
  return <section aria-label={title} aria-busy={waiting || undefined} data-testid="memory-graph-peek"
    className="absolute inset-0 z-10 flex min-h-0 flex-col overflow-hidden rounded-md border border-border bg-card py-1.5 pl-3 pr-1.5">
    <div className="flex shrink-0 items-center gap-2">
      <p className="m-0 min-w-0 flex-1 truncate text-[13px] leading-5"><span className="font-semibold text-text">{title}</span>{topic && <span className="text-muted"> · {topic}</span>}</p>
      <Btn className="min-h-11 shrink-0" onClick={onExpand}>{t('memoryPage.graph_details')} <ChevronDown className="lucide-inline" aria-hidden="true" /></Btn>
      <IconButton aria-label={t('components.modal.close')} className={`${THUMB} shrink-0`} onClick={onClose}><X className="lucide-inline" aria-hidden="true" /></IconButton>
    </div>
    {/* A tap on another memory changes this text in place and is read out; the tap leaves the focus on the canvas. */}
    <p aria-live="polite" className="m-0 line-clamp-3 min-h-0 whitespace-pre-wrap break-words pr-1.5 text-[14px] leading-5 text-text [overflow-wrap:anywhere]">{text}</p>
  </section>
}

/**
 * The documents that mention the entity tapped on the Knowledge graph, shown
 * the way the memory graph shows a tapped memory (MemoryGraphDetail): a panel
 * over the graph's right edge on a wide screen; on a phone a small card in the
 * box above the canvas (GraphPeek), whose Details opens the full list in a
 * sheet. Each document opens in the page's own document view.
 */
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { FileText, X } from 'lucide-react'
import { IconButton } from '../../components/ui'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { GraphPeek } from '../overview/memoryPage/GraphPeek'
import { CONTROLS_BOX, PANEL_PX } from '../overview/memoryGraph/graphTabConfig'
import { knowledgeApi } from './api'
import type { KnowledgeItem, Source } from './types'
import { pathBasename } from '../../utils/pathBasename'

/** A document as the list names it: its file first, then where it is (the source, the passage's title). */
export function documentLine(it: KnowledgeItem, sourceName: (id?: string) => string | undefined): { file: string; where: string } {
  const file = it._file_path ? pathBasename(it._file_path) || it._file_path : ''
  const source = sourceName(it.source_id)
  // A document with no file (pasted text, an upload) is named by its title.
  const parts = file ? [source, it.title !== file ? it.title : undefined] : [source]
  return { file: file || it.title, where: parts.filter(Boolean).join(' · ') }
}

export function KnowledgeEntityDetail({ name, type, phone, peekHost, top, touch = false, sheet, onClose, onOpenItem }: {
  name: string
  /** The entity's type, as the legend names it. */
  type?: string
  phone: boolean
  /** A phone's box above the canvas: the small card covers it until Details opens the sheet. */
  peekHost?: HTMLElement | null
  /** A wide screen's panel top, in px from the graph area's; else 12. */
  top?: number
  /** A touch screen: the fit and zoom buttons are one row along the bottom, so the panel sits above it. */
  touch?: boolean
  /** A phone's sheet state, held by the caller so it outlives this panel being mounted again; local when unset. */
  sheet?: { open: boolean; onOpen: (open: boolean) => void }
  onClose: () => void
  onOpenItem: (id: string) => void
}) {
  const read = useQuery({
    queryKey: ['knowledge-entity-items', name],
    queryFn: () => knowledgeApi<KnowledgeItem[]>(`/entities/by-name/${encodeURIComponent(name)}/items`),
  })
  const items = read.data ?? []
  // The page already reads its sources; a document's source is named from that list.
  // A failed sources read is said once, over the graph (KnowledgeGraph), not again here.
  const { data: sources } = useQuery({ queryKey: ['knowledge-sources'], queryFn: () => knowledgeApi<Source[]>('/sources') })
  const sourceName = (id?: string) => (id ? sources?.find(s => s.id === id)?.name : undefined)
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = sheet ? sheet.open : localExpanded
  const setExpanded = sheet ? sheet.onOpen : setLocalExpanded
  // Rows stay listed under the notice; a failed refresh over cached rows says they may be stale.
  const failure = read.error
  // Escape does what the sheet's own close does: back to the card when one is shown, before the
  // graph's own layer ends the open; with no card (a failed read, no box for it) the open ends.
  const overCard = !!peekHost && !failure
  useEscapeLayer(phone && expanded, () => (overCard ? setExpanded(false) : onClose()), ESCAPE_PRIORITY.flyout)
  const error = failure && <ErrorNotice askAgent testId="knowledge-entity-items-error" className="mb-2"
    title={i18nT('pages.knowledge.index.entity_items_load_failed')}
    message={errMessage(failure) || i18nT('pages.knowledge.index.error_no_reason')} />
  const list = <div role="list" aria-label={`${i18nT('pages.knowledge.index.items_mentioning')} ${name}`} className="flex flex-col">
    {read.isPending
      ? <p role="status" className="m-0 text-[13px] text-muted">{i18nT('pages.overview.memoryTab.loading')}</p>
      : !items.length && !read.error
        ? <p className="m-0 text-[13px] text-muted">{i18nT('pages.knowledge.index.no_items_found')}</p>
        : items.map(it => {
          const { file, where } = documentLine(it, sourceName)
          return <div role="listitem" key={it.id}>
            <Clickable onClick={() => onOpenItem(it.id)} className="flex min-h-11 w-full items-start gap-2 rounded-md px-2 py-2 text-left hover:bg-bg-elevated">
              <FileText size={14} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1">
                <span className="block text-[14px] font-medium leading-5 text-text [overflow-wrap:anywhere]">{file}</span>
                {where && <span className="block text-[12px] leading-4 text-muted [overflow-wrap:anywhere]">{where}</span>}
              </span>
            </Clickable>
          </div>
        })}
  </div>
  // A failed read opens the sheet at once on a phone, so its ErrorNotice is seen, not a line in the small card.
  if (phone && peekHost && !failure) {
    const text = read.isPending ? i18nT('pages.overview.memoryTab.loading')
      : items.length ? items.map(it => documentLine(it, sourceName).file).join('\n') : i18nT('pages.knowledge.index.no_items_found')
    return <>
      {createPortal(<div className="relative mx-3 my-2 h-[116px]"><GraphPeek title={name} topic={type} text={text} waiting={read.isPending} onExpand={() => setExpanded(true)} onClose={onClose} /></div>, peekHost)}
      {expanded && <Modal open title={name} onClose={() => setExpanded(false)}>{error}{list}</Modal>}
    </>
  }
  if (phone) return <Modal open title={name} onClose={onClose}>{error}{list}</Modal>
  return <aside aria-label={name} data-testid="knowledge-entity-detail"
    // Clear of the zoom and fit buttons, so they stay in reach while it is open: left of their
    // column with a mouse, above their bottom row (CONTROLS_BOX's 56 px, plus 8) on a touch screen.
    className={`absolute z-10 flex flex-col overflow-hidden rounded-2xl border border-border bg-card ${touch ? 'right-3' : 'bottom-3 right-14'}`}
    style={{ top: top ?? 12, width: PANEL_PX, maxWidth: touch ? 'calc(100% - 24px)' : 'calc(100% - 68px)', ...(touch ? { bottom: CONTROLS_BOX({ width: 0, height: 0 }, true).height + 8 } : {}) }}>
    <div className="flex shrink-0 items-start gap-2 px-5 pb-2 pt-4">
      <div className="min-w-0 flex-1">
        <h3 className="m-0 text-[15px] font-semibold text-text [overflow-wrap:anywhere]">{name}</h3>
        {type && <p className="m-0 text-[13px] text-muted">{type}</p>}
      </div>
      <IconButton aria-label={i18nT('pages.knowledge.index.clear_entity_selection')} className="flex h-8 w-8 shrink-0 items-center justify-center" onClick={onClose}><X className="lucide-inline" aria-hidden="true" /></IconButton>
    </div>
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 pb-3">{error}{list}</div>
  </aside>
}

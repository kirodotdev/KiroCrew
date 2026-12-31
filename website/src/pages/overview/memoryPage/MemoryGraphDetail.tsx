/**
 * One memory opened from the Graph tab, over the graph: the same detail view
 * the Memories tab shows (MemoryRecordDetail: a side panel on a wide screen, a
 * sheet on a phone), with the same edit, forget and history actions. The graph
 * stays mounted behind it, so closing returns to the same zoom and place. On a
 * phone a tap first shows only a small card in the controls' box (GraphPeek),
 * so the canvas and the memory's lines stay in sight; its Details opens the sheet.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { X } from 'lucide-react'
import { api } from '../../../api/client'
import { GRAPH_LABEL_CHARS } from '../../../api/client/memory'
import { IconButton } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import Modal from '../../../components/Modal'
import { fmtNumber } from '../../../i18n/format'
import type { MemoryRecordRef } from '../../../types/memoryEditing'
import { MEMORY_QUERY_PREFIXES, memoryQueryRetry, storeDisplayName, useMemoryStores } from '../MemoryStoreCard'
import { MEMORY_RECORD_LABELS, errorText, memoryRecordBody } from '../memoryRecordParts'
import { useMemoryRecordEdit, type MemoryEditSelection } from '../useMemoryRecordEdit'
import { GraphPeek } from './GraphPeek'
import { MemoryRecordActions, MemoryRecordDetail, memoryRecordTitle } from './MemoryRecordDetail'
import { MORE_BELOW_MASK } from '../../../components/ModelEffortDropdown'
import { useScrollEdgesY } from '../../../hooks/useScrollEdges'
import { useEscapeLayer } from '../../../hooks/useEscapeLayer'
import { PANEL_PX } from '../memoryGraph/graphTabConfig'

export { PANEL_PX }

export function MemoryGraphDetail({ store, record, nodeRef, label, topic, related, focusOnOpen, phone, peekHost, onPeek, top, onClose, onEdited, onForgotten, onEditing }: {
  store: string
  /** The memory to open, and its `memory_record_facets.record_ref` to read it by. */
  record: MemoryRecordRef; nodeRef: string
  /** The title the graph already holds for it: shown at once, until the record's read answers. */
  label?: string
  /** Its topic on the graph and how many memories that holds: a touch screen has no hover line to say it. */
  topic?: string | null
  /** The memories it has a line to on the graph, shown under its fields. */
  related?: ReactNode
  /** Opened from another card's list: this card takes the focus once it shows, so the keyboard keeps its place. */
  focusOnOpen?: boolean
  phone: boolean
  /** A phone's controls box above the canvas: the small card covers it until Details opens the sheet. None: the sheet at once. */
  peekHost?: HTMLElement | null
  /** Whether that small card covers the controls now. */
  onPeek?: (shown: boolean) => void
  /** A wide screen's panel top, in px from the graph area's, when notices stand above it; else 12. */
  top?: number
  onClose: () => void
  /** An edit applied: the graph reads that one memory's row again. */
  onEdited?: () => void
  /** The forget applied: the graph takes the memory off the canvas before any read. */
  onForgotten?: () => void
  /** Its edit box opened or closed: while open, the graph keeps this detail mounted. */
  onEditing?: (open: boolean) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  // '' is the page's own Global memory; a listed store reads under its user-facing name.
  const summary = useMemoryStores().data?.stores.find(s => s.name === (store || 'default'))
  const storeName = summary ? storeDisplayName(summary) : store || t('memoryPage.global_memory')
  // Under the Memories tab's own key prefix, so an edit anywhere refreshes it.
  const read = useQuery({
    queryKey: ['memory-records', store, 'graph-detail', nodeRef],
    queryFn: () => api.memoryRecords(store, { q: '', kind: 'all', filters: { ref: [nodeRef] } }, 0, 1),
    // A dot the graph has no record of yet opens before its place is read: no ref to ask by.
    enabled: nodeRef !== '',
    retry: memoryQueryRetry,
    // Every open reads again, cached or not: an answer from an earlier open is not shown.
    refetchOnMount: 'always',
  })
  // A ref that arrives (or changes) on the mounted card, as a tap's place read names it, is
  // read again too: `refetchOnMount` acts only at the mount, and a fresh cached answer from an
  // earlier open would otherwise be taken without a read. The card stays mounted for it, so a
  // phone keeps one sheet. Read once: a read already under way for this ref is the read.
  const lastRef = useRef(nodeRef)
  const recordKey = ['memory-records', store, 'graph-detail', nodeRef]
  const updates = () => client.getQueryState(recordKey)?.dataUpdateCount ?? 0
  /** The last ref that arrived on the mounted card, with how many answers its query held then:
   *  from then on only an answer stored after it shows (any later one: the read started here,
   *  or one after an error, an invalidation or a focus); one cached before never does. */
  const [arrival, setArrival] = useState<{ ref: string; updates: number } | null>(null)
  const { refetch } = read
  useEffect(() => {
    const arrived = nodeRef !== lastRef.current
    lastRef.current = nodeRef
    if (!arrived) return
    setArrival({ ref: nodeRef, updates: updates() })
    // `cancelRefetch: false`: a read the new key started already is joined, not asked twice.
    if (nodeRef) void refetch({ cancelRefetch: false })
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `updates` reads the query of this nodeRef
  }, [nodeRef, refetch])
  // The exact record, read for this open: a cached answer from an earlier open
  // shows nothing until the read made now confirms it is still there.
  const fresh = arrival ? arrival.ref === nodeRef && updates() > arrival.updates : read.isFetchedAfterMount
  const checked = fresh ? read.data : undefined
  // A removed row the owner list holds for its proposal is gone here, as the graph leaves it out.
  const row = checked?.entries.find(r => r.kind === record.kind && r.id === record.id && !r.removed) ?? null
  const [feedback, setFeedback] = useState('')
  // The Memories list's reads, not the graph's: a forget already took the dot
  // off the canvas, and an edit moves nothing the graph draws.
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ['memory-records', store] })
    void client.invalidateQueries({ queryKey: ['member-memory', store] })
    void client.invalidateQueries({ queryKey: ['memory-record-history', store] })
    for (const prefix of MEMORY_QUERY_PREFIXES) void client.invalidateQueries({ queryKey: prefix })
  }
  // The one memory open here is the whole selection an edit acts on.
  const selection: MemoryEditSelection = {
    count: row ? 1 : 0,
    current: () => ({ items: row?.revision ? [{ kind: row.kind, id: row.id, revision: row.revision }] : [] }),
    onMatchedCount: () => {}, onItemsRefreshed: () => {}, clear: () => {},
  }
  const edit = useMemoryRecordEdit({
    store, refresh, selection,
    onApplied: (changed, operation) => {
      if (operation === 'forget' && changed > 0) onForgotten?.()
      else if (changed > 0) onEdited?.()
      setFeedback(t('memoryEditing.applied', { count: fmtNumber(changed) })); refresh()
    },
  })
  const editing = !!edit.dialog
  const panel = useRef<HTMLDivElement | null>(null)
  // The wide panel can be taller than the graph box: its cut bottom edge fades while more of it sits below.
  const [attachScroll, edges, , attachScrollContent] = useScrollEdgesY<HTMLDivElement>()
  const attachPanel = useCallback((el: HTMLDivElement | null) => { panel.current = el; attachScroll(el) }, [attachScroll])
  // A phone's sheet is a Modal, which takes the focus itself.
  const shown = !!row, focused = useRef(false)
  useEffect(() => { if (focusOnOpen && shown && !focused.current) { focused.current = true; panel.current?.focus() } }, [focusOnOpen, shown])
  useEffect(() => { onEditing?.(editing) }, [editing, onEditing])
  // Gone from the store (forgotten here or elsewhere): nothing is left to show,
  // unless its edit box is open with what the person typed: that stays until they
  // close it, and saving meets the gone memory's own error.
  const gone = !!checked && !row && !read.error
  // The graph drew it from a stored picture: it leaves the canvas too. Once per open:
  // the parent hands new callbacks on each render, and a second run would drop it again.
  const leftGone = useRef(false)
  useEffect(() => {
    if (!gone || editing || leftGone.current) return
    leftGone.current = true
    onForgotten?.(); onClose()
  }, [gone, editing, onClose, onForgotten])
  const closeButton = <IconButton aria-label={t('components.modal.close')} className="flex h-8 w-8 shrink-0 items-center justify-center" onClick={onClose}><X className="lucide-inline" aria-hidden="true" /></IconButton>
  let content
  // Until the record answers, the card shows what the graph holds: its kind and title.
  // The title is the one the graph already draws for the dot; the record's text replaces it.
  const waiting = !row && !read.error && !gone
  const kindTitle = t(MEMORY_RECORD_LABELS[record.kind])
  // A label as long as the server's cut was cut there: it ends with an ellipsis, not mid-word.
  const cutLabel = label && label.length >= GRAPH_LABEL_CHARS ? `${label}…` : label
  // The same words the full card shows while its history loads: more is coming.
  const waitingBody = <div className="space-y-4">
    {cutLabel && <p className="whitespace-pre-wrap break-words text-[15px] leading-6 text-text [overflow-wrap:anywhere]">{cutLabel}</p>}
    <p role="status" className="text-[13px] text-muted">{t('pages.overview.memoryTab.loading')}</p>
  </div>
  const onEdit = () => { if (row) edit.begin({ type: 'set', row }) }
  const onForget = () => { if (row) edit.begin({ type: 'forget', row }) }
  const recordBody = row && <MemoryRecordDetail store={store} row={row} phone={phone} inSheet={phone} topic={topic} related={related} fadeLine={read.data?.decay?.fade_line} onClose={onClose}
    onEdit={onEdit} onForget={onForget}
    onRestore={revisionId => edit.restore(row, revisionId)} onKeepCurrent={() => edit.keepCurrent(row)}
    onProposal={(proposal, operation) => edit.takeProposal(row, proposal, operation)} />
  // One sheet from the tap to the record: its title, body and actions change in place,
  // so the dialog never leaves and comes back when the record arrives.
  const sheet = (close: () => void) => <Modal open title={row ? memoryRecordTitle(t, row) : kindTitle} onClose={close}
    footer={row ? <MemoryRecordActions row={row} onEdit={onEdit} onForget={onForget} /> : undefined}>
    {row ? recordBody : <div data-testid="memory-graph-detail-pending" aria-busy="true">{waitingBody}</div>}
  </Modal>
  // A phone's sheet opened from the small card; closing it goes back to that card. A memory
  // pressed in the sheet's list opens in a sheet too: the person was reading the full detail.
  const [expanded, setExpanded] = useState(!!focusOnOpen)
  const peeking = phone && !!peekHost && (waiting || !!row)
  // In the commit that shows or drops the card, so the controls are never hidden with nothing over them.
  useLayoutEffect(() => { onPeek?.(peeking) }, [peeking, onPeek])
  useLayoutEffect(() => () => onPeek?.(false), [onPeek])
  // Escape on the sheet goes back to the card, before the graph's own layer ends the open.
  useEscapeLayer(peeking && expanded, () => setExpanded(false))
  if (peeking) {
    // The card changes in place as the record arrives: the graph's label first, then its text. It
    // stays mounted under the sheet, so the sheet's close gives the focus back to its Details.
    const peek = createPortal(<GraphPeek title={row ? memoryRecordTitle(t, row) : kindTitle} topic={topic} text={row ? memoryRecordBody(row) : cutLabel}
      waiting={waiting} onExpand={() => setExpanded(true)} onClose={onClose} />, peekHost)
    content = <>{peek}{expanded && sheet(() => setExpanded(false))}</>
  } else if (phone) {
    // No controls' box to hold the card (the graph is not drawn): the sheet at once.
    if (waiting || row) content = sheet(onClose)
  } else if (waiting) {
    content = <aside aria-label={kindTitle} aria-busy="true" className="w-full space-y-4 rounded-2xl border border-border bg-card p-5" data-testid="memory-graph-detail-pending">
      <div className="flex items-center justify-between gap-2"><h3 className="m-0 text-[15px] font-semibold text-text">{kindTitle}</h3>{closeButton}</div>
      {waitingBody}
    </aside>
  } else if (row) content = recordBody
  const readError = !!read.error && <div className="flex items-start gap-2 rounded-2xl border border-border bg-card p-4">
    <div className="min-w-0 flex-1"><ErrorNotice askAgent title={t('memoryPage.read_failed', { store: storeName })} message={errorText(read.error)} /></div>
    {closeButton}
  </div>
  const notice = feedback && <div role="status" className="mb-2 flex items-center gap-2 rounded-lg bg-ok-subtle px-3 py-2 text-[13px] text-ok-text">{feedback}<IconButton aria-label={t('components.errorNotice.dismiss')} className="ml-auto flex h-8 w-8 items-center justify-center" onClick={() => setFeedback('')}><X className="lucide-inline" aria-hidden="true" /></IconButton></div>
  return <>
    {/* A phone's detail is its own sheet (one Modal, waiting and full alike); a wide
        screen's sits over the graph's right edge, scrolling on its own. */}
    {phone ? <>{notice && <div className="absolute inset-x-3 top-3 z-10">{notice}</div>}{readError}{content}</> : (content || readError || notice) && <div ref={attachPanel} tabIndex={-1} data-testid="memory-graph-detail" className={`absolute bottom-3 right-3 top-3 z-10 overflow-y-auto overscroll-contain outline-none ${edges.bottom ? MORE_BELOW_MASK : ''}`} style={{ width: PANEL_PX, maxWidth: 'calc(100% - 24px)', ...(top != null ? { top } : {}) }}><div ref={attachScrollContent}>{notice}{readError}{content}</div></div>}
    {edit.dialog}
  </>
}

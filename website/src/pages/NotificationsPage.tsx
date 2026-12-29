import { useState, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import { useIsMobile } from '../hooks/useIsMobile'
import { useAppSelector, useAppDispatch } from '../store'
import { ackNotification, isLocalApprovalRow } from '../store/notificationsSlice'
import { Btn, PageHeader, StatCard, Card, CardTitle, EmptyState } from '../components/ui'
import InfoTip from '../components/InfoTip'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { useShownNotes, useShownUnreadCount } from '../components/notifications/useShownNotes'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import NotificationInboxPane from '../components/notifications/NotificationInboxPane'
import { inboxItemForNote } from '../components/notifications/notificationInboxModel'
import { useBellInbox } from '../components/notifications/useNotificationInbox'
import { useFeedFocusOnDetailClose } from '../components/notifications/feedFocus'
import { useSmartNotificationKept } from '../utils/smartNotification'
import type { Notification } from '../types'

import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'

/** Deep-link query param naming one notification by its `ts` store id:
 *  `/notifications?note=<ts>`. External pushers (e.g. an ntfy bridge relaying
 *  the WS notification stream) hard-code this name in their Click URLs, so it
 *  is part of the page's public contract — documented in
 *  docs/system-specs/modules/app-notifications.md. */
export const NOTE_DEEP_LINK_PARAM = 'note'

/** Deep-link query param naming a notification by its `key` instead:
 *  `/notifications?note_key=<key>` opens the note with that key. For an
 *  in-app link to a note whose `ts` the linking page cannot know, such as the
 *  `config-syntax-error` note a refused save points at. */
export const NOTE_KEY_DEEP_LINK_PARAM = 'note_key'

/**
 * Full Notifications page (route /notifications). Page chrome + master/detail
 * layout only; the feed (filter/list) and detail view are the same shared
 * components rendered by the topbar bell popover, so behavior stays identical
 * in both surfaces. This page owns the selection state and stat cards.
 *
 * With Smart notification on it draws the bell's own inbox (NotificationInboxPane)
 * instead; the notes already read, which that list leaves out, stay in the feed
 * behind "Show read".
 */
export default function NotificationsPage() {
  const dispatch = useAppDispatch()
  const shown = useShownNotes()
  // With Smart notification on the page lists only what waits on the person.
  const smart = useSmartNotificationKept()
  const bellInbox = useBellInbox()
  const inbox = smart ? bellInbox : null
  const [readView, setReadView] = useState(false)
  const read = useMemo(() => shown.filter(n => n.acked && !isLocalApprovalRow(n)), [shown])
  // What the feed below lists: beside the inbox, only the notes already read.
  const items = inbox ? read : shown
  const drawInbox = inbox !== null && !readView
  const feedLoaded = useAppSelector(s => s.notifications.loaded === true)
  const [selectedTs, setSelectedTs] = useState<string | null>(null)
  const [searchParams, setSearchParams] = useSearchParams()
  // Deep-link id captured off the URL, held here until the feed can resolve
  // it. The feed loads asynchronously (fetch on app mount, rows also arrive
  // over WS), so the id must survive past first render instead of being
  // resolved against a possibly-empty list.
  const [pendingNoteTs, setPendingNoteTs] = useState<string | null>(null)
  const [pendingNoteKey, setPendingNoteKey] = useState<string | null>(null)
  // A link by key that the loaded feed has no note for says so, instead of an
  // unexplained empty page. It goes once the note arrives or any note is picked.
  const keyedNoteMissing = pendingNoteKey !== null && feedLoaded
    && !shown.some(i => i.key === pendingNoteKey)
  const isMobile = useIsMobile()

  // Mobile shares ONE page-level scroll container between feed and detail
  // (the feed is `hidden` while a detail is shown). Without intervention the
  // container keeps its large feed scrollTop across the swap, so the browser
  // clamps to the shorter detail's bottom: the user lands mid/end of the
  // detail with Back off-screen, and their feed position is gone when they
  // return. Remember the feed offset at select time, open the detail at the
  // top, and restore the offset on the way back.
  const scrollRef = useRef<HTMLDivElement>(null)
  const feedScrollTop = useRef(0)
  // Layout effect (before paint): an ordinary effect runs after paint, so a
  // tap deep in the feed would flash one frame clamped to the shorter
  // detail's bottom before jumping to the top.
  useLayoutEffect(() => {
    if (!isMobile || !scrollRef.current) return
    if (selectedTs) {
      scrollRef.current.scrollTop = 0
    } else {
      scrollRef.current.scrollTop = feedScrollTop.current
    }
  }, [isMobile, selectedTs])

  const unread = useShownUnreadCount(items)
  const byCat = useCallback((k: string) => items.filter(n => n.kind === k).length, [items])
  // Derived from items so deleting/clearing the selected notification clears the
  // detail automatically (no separate selection bookkeeping needed).
  const selected = items.find(n => n.ts === selectedTs) || null

  // Mobile swaps the feed for the detail in place, so the control that had
  // focus (the row, or Back) is hidden or unmounted and focus falls to
  // <body>. Move it into the detail (its Back button) when one opens, and back
  // to the opened row's open control when the feed returns. preventScroll:
  // the scroll effect above already put each view where it belongs.
  const backRef = useRef<HTMLButtonElement>(null)
  const feedRef = useRef<HTMLDivElement>(null)
  const openedTs = useRef<string | null>(null)
  const shownDetailTs = isMobile && selected ? selected.ts : null
  useEffect(() => {
    if (shownDetailTs) {
      // Only on the swap itself: a detail that changes note while open keeps
      // focus where the user put it inside the detail.
      if (!openedTs.current) backRef.current?.focus({ preventScroll: true })
      openedTs.current = shownDetailTs
      return
    }
    openedTs.current = null
  }, [shownDetailTs])
  // Both layouts: Back or Close, or a detail whose note is gone (Approve,
  // Reject, a delete from another tab), returns focus to the opened row, else
  // the first row, else the feed's first control.
  const liveTs = useMemo(() => items.map(n => n.ts), [items])
  useFeedFocusOnDetailClose(
    selected ? selected.ts : null,
    liveTs,
    feedRef,
    () => feedRef.current?.querySelector<HTMLElement>('input, button') ?? null,
    () => true,
  )

  // Auto-ack on select. Also disarms any still-pending deep link: an explicit
  // user tap outranks the URL, so a deep-link target that shows up later must
  // not yank the selection away from (or auto-ack over) the user's choice.
  const handleSelect = useCallback((n: Notification) => {
    // Capture where the user was in the feed BEFORE the swap hides it, so
    // Back can return them to the same place (the effect above restores it).
    if (scrollRef.current) feedScrollTop.current = scrollRef.current.scrollTop
    setPendingNoteTs(null)
    setPendingNoteKey(null)
    setSelectedTs(n.ts)
    if (!n.acked) dispatch(ackNotification(n.ts))
  }, [dispatch])

  // Capture the deep-link param and consume it immediately (history REPLACE,
  // never push): a reload or back-navigation must not re-select and re-ack.
  // The captured id lives in component state from here on, so consuming the
  // param cannot drop a deep link the still-loading feed has yet to satisfy.
  useEffect(() => {
    const id = searchParams.get(NOTE_DEEP_LINK_PARAM)
    const key = searchParams.get(NOTE_KEY_DEEP_LINK_PARAM)
    if (!id && !key) return
    if (id) setPendingNoteTs(id)
    else setPendingNoteKey(key)
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(NOTE_DEEP_LINK_PARAM)
      next.delete(NOTE_KEY_DEEP_LINK_PARAM)
      return next
    }, { replace: true })
  }, [searchParams, setSearchParams])

  // Deep-link id resolved to a real note: handed to the feed as revealTs so
  // the feed (which owns stacking and its own scroll container) can expand a
  // collapsed stack and bring the row into view.
  const [revealTs, setRevealTs] = useState<string | null>(null)

  // Resolve the pending deep link once the note is in the loaded feed. Routed
  // through handleSelect so ack semantics and detail behavior are identical to
  // a tapped row (mobile then shows the full-width detail via the same
  // `isMobile && selected` branch a tap uses). Stays armed while unmatched:
  // the id belonging to a slow fetch resolves on the store update that
  // delivers it, and an expired/cleared id simply never matches — the plain
  // page renders with nothing selected and no error surface.
  useEffect(() => {
    if (!pendingNoteTs && !pendingNoteKey) return
    // The bell keeps one note per (source, key), so a key names one note.
    const n = pendingNoteTs
      ? shown.find(i => i.ts === pendingNoteTs)
      : shown.find(i => i.key === pendingNoteKey)
    if (!n) return
    if (inbox && inboxItemForNote(inbox.items, n.ts)) {
      // It still waits: its card opens in the inbox, unread until it is answered.
      setPendingNoteTs(null)
      setPendingNoteKey(null)
      setReadView(false)
    } else if (inbox && !n.acked) {
      return
    } else {
      if (inbox) setReadView(true)
      handleSelect(n)
    }
    setRevealTs(n.ts)
  }, [pendingNoteTs, pendingNoteKey, shown, inbox, handleSelect])

  return (
    <>
      <PageHeader title={i18nT('pages.notificationsPage.notifications')} subtitle={smart ? undefined : i18nT('pages.notificationsPage.all_agent_activity_cron_results_webhooks_and_app')} />
      {/* Desktop height-locks the primary/detail split so feed and detail scroll
          as independent panes. On mobile the split collapses to one column and
          the stat grid stacks several rows tall, so height-locking would pin
          the feed/detail to the sliver left under the grid; the page scrolls as
          a whole instead (the standard page skeleton). */}
      <div ref={scrollRef} className={`px-4 md:px-6 pb-8 flex-1 min-h-0 flex flex-col ${isMobile && !drawInbox ? 'overflow-y-auto' : 'overflow-hidden'}`}>
        {!inbox && <div className="grid gap-3.5 grid-cols-[repeat(auto-fit,minmax(120px,1fr))] mb-4 shrink-0">
          <StatCard label={i18nT('pages.notificationsPage.total')} value={fmtNumber(items.length)} accent />
          <StatCard label={i18nT('pages.notificationsPage.unread')} value={fmtNumber(unread)} />
          <StatCard label={i18nT('pages.notificationsPage.cron')} value={fmtNumber(byCat('cron'))} />
          <StatCard label={i18nT('pages.notificationsPage.hooks')} value={fmtNumber(byCat('hook'))} />
          <StatCard label={i18nT('pages.notificationsPage.heartbeat')} value={fmtNumber(byCat('heartbeat'))} />
        </div>}

        {keyedNoteMissing && (
          <p role="status" className="m-0 mb-3 text-[13px] text-muted shrink-0" data-testid="note-key-missing">
            {i18nT('pages.notificationsPage.note_key_missing')}
          </p>
        )}

        {drawInbox && <NotificationInboxPane inbox={inbox} revealTs={revealTs} headerAction={read.length > 0 && (
          <Btn className="px-2 text-[12px]" onClick={() => { setRevealTs(null); setReadView(true) }}>
            {i18nT('components.notifications.notificationInbox.show_read_count', { count: read.length })}
          </Btn>
        )} />}

        {/* Split layout: feed + detail */}
        {!drawInbox && <div className={`flex gap-4 ${isMobile ? '' : 'flex-1 min-h-0'}`}>
          {/* Left: feed */}
          <div ref={feedRef} className={`flex flex-col shrink-0 ${isMobile ? 'w-full' : 'min-w-[320px] max-w-[420px] w-[40%]'} ${isMobile && selected ? 'hidden' : ''}`}>
            <Card className="flex flex-col flex-1 min-h-0">
              {inbox
                ? <Btn className="self-start mb-2 px-2 text-[12px]" onClick={() => { setSelectedTs(null); setRevealTs(null); setReadView(false) }}>
                  <ArrowLeft size={14} aria-hidden="true" /> {i18nT('components.notifications.notificationInbox.title')}
                </Btn>
                : <CardTitle>{i18nT('pages.notificationsPage.activity_feed')} <InfoTip text={i18nT('pages.notificationsPage.click_a_notification_to_view_details_jump_to_the')} /></CardTitle>}
              <NotificationFeed notes={inbox ? read : undefined} selectedTs={selectedTs} onSelect={handleSelect} revealTs={revealTs} />
            </Card>
          </div>

          {/* Right: detail panel */}
          {isMobile && selected ? (
            <div className="flex-1 min-w-0">
              {/* Sticky exit: the natural-height card scrolls with the page, so
                  an in-card Back would leave a long body with no exit in view
                  (and a browser back-swipe leaves /notifications entirely —
                  selection is component state, not history). Sticky against
                  the page scroll container, so it must sit OUTSIDE the Card:
                  .card-glow is overflow-hidden, which disables sticky within. */}
              <div className="sticky top-0 z-10 bg-bg border-b border-border mb-1">
                <button ref={backRef} className="flex items-center gap-1 px-2 py-1.5 text-[13px] text-muted hover:text-text cursor-pointer bg-transparent border-none" onClick={() => setSelectedTs(null)}>
                  <ArrowLeft size={14} /> {i18nT('pages.notificationsPage.back')}
                </button>
              </div>
              {/* Natural height: the page scrolls on mobile, so the detail body
                  grows instead of inner-scrolling a clipped pane. */}
              <Card className="flex flex-col">
                <NotificationDetailPanel key={selected.ts} n={selected} onClose={() => setSelectedTs(null)} />
              </Card>
            </div>
          ) : !isMobile && <div className="flex-1 min-w-0">
            {selected ? (
              <Card className="flex flex-col h-full min-h-0">
                <NotificationDetailPanel key={selected.ts} n={selected} onClose={() => setSelectedTs(null)} />
              </Card>
            ) : (
              <Card className="flex items-center justify-center h-full">
                <EmptyState icon={<ArrowLeft className="lucide-inline" />} title={i18nT('pages.notificationsPage.select_a_notification')} subtitle={i18nT('pages.notificationsPage.click_any_item_to_view_details_and_navigate_to_i')} />
              </Card>
            )}
          </div>}
        </div>}
      </div>
    </>
  )
}

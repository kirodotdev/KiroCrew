import { useCallback, useEffect, useRef, useState } from 'react'
import { matchPath, useLocation, useNavigate } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { useAppSelector, useAppDispatch, useAppStore } from '../store'
import { selectSlotListMayBeShort } from '../store/dashboardSlice'
import { createChatForView, type CreatedChatView } from '../lib/createdChatView'
import { X, Plus } from 'lucide-react'
import ErrorNotice from './ErrorNotice'
import { reportForError } from '../utils/errorReport'
import { AllTabsMenu } from './AllTabsMenu'
import { errMessage } from '../utils/thunkError'
import { safeSetSessionItem } from '../utils/safeStorage'
import { isUntitledSession, sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { useWheelToHorizontal } from '../hooks/useWheelToHorizontal'
import { TAB_ID_ATTR, useRevealActiveTab } from '../hooks/useRevealActiveTab'
import { OWNS_SCROLL_X_PROPS } from '../hooks/useTrackpadSwipe'
import {
  removeTabAt,
  tabStatus,
  truncateTabTitle,
  type TabStatus,
} from '../lib/sessionTabs'
import { sessionTabMenuGlyph, sessionTabStatusMark } from '../lib/sessionTabMark'
import { i18nT } from '../i18n/t'
interface Tab { slug: string }
/** A Sessions tab has no slug, so its position names it. */
const tabId = (tab: Tab, i: number) => tab.slug || `new-${i}`

/** Tab state injected by the host embedding plugin onto `window`. */
interface EmbedTabsWindow extends Window {
  __kirocrewTabs?: string[]
  __kirocrewActiveTabIndex?: number
}

const STORAGE_KEY = 'kirocrew-embed-tabs'
const STORAGE_INDEX_KEY = 'kirocrew-embed-active-index'

/**
 * The tabs to open with. A chat the page was opened on (`/embed/chat/:slug`)
 * is always the active tab: an open tab holding it is selected, a Sessions tab
 * becomes it, and otherwise it is added. Without this the mount navigation
 * below would replace the deep link with the restored tab's URL.
 */
function initialTabs(activeSlot: string | null, linkedSlug: string | null): { tabs: Tab[]; index: number } {
  const restored = loadTabs(activeSlot)
  if (!linkedSlug) return restored
  const open = restored.tabs.findIndex(t => t.slug === linkedSlug)
  if (open !== -1) return { tabs: restored.tabs, index: open }
  if (restored.tabs[restored.index]?.slug === '') {
    return { tabs: restored.tabs.map((t, i) => i === restored.index ? { slug: linkedSlug } : t), index: restored.index }
  }
  return { tabs: [...restored.tabs, { slug: linkedSlug }], index: restored.tabs.length }
}

function loadTabs(activeSlot: string | null): { tabs: Tab[]; index: number } {
  // Priority: sessionStorage > window.__kirocrewTabs > activeSlot > empty
  try {
    const stored = sessionStorage.getItem(STORAGE_KEY)
    const storedIndex = sessionStorage.getItem(STORAGE_INDEX_KEY)
    if (stored) {
      const parsed = JSON.parse(stored) as string[]
      if (parsed.length) return { tabs: parsed.map(s => ({ slug: s })), index: Number(storedIndex) || 0 }
    }
  } catch {}
  const w = window as EmbedTabsWindow
  const injected = w.__kirocrewTabs
  if (injected?.length) return { tabs: injected.map(s => ({ slug: s })), index: w.__kirocrewActiveTabIndex ?? 0 }
  if (activeSlot) return { tabs: [{ slug: activeSlot }], index: 0 }
  return { tabs: [{ slug: '' }], index: 0 }
}

export default function EmbedTabStrip() {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const slots = useAppSelector(s => s.dashboard.slots)
  const activeSlot = useAppSelector(s => s.chat.activeSlot)

  const { pathname } = useLocation()
  const [initial] = useState(() => {
    const linkedSlug = matchPath('/embed/chat/:slug', pathname)?.params.slug || null
    return { ...initialTabs(activeSlot, linkedSlug), linked: !!linkedSlug }
  })
  const [tabs, setTabs] = useState<Tab[]>(initial.tabs)
  const [activeIndex, setActiveIndex] = useState(initial.index)

  const tabsRef = useRef(tabs)
  tabsRef.current = tabs
  const activeIndexRef = useRef(activeIndex)
  activeIndexRef.current = activeIndex

  // On mount, navigate to the URL matching the restored active tab
  const didMountNav = useRef(false)
  useEffect(() => {
    if (didMountNav.current) return
    didMountNav.current = true
    const tab = tabs[activeIndex]
    if (!tab) return
    // A deep link may have changed the restored tabs: store what is shown.
    if (initial.linked) persist(tabs, activeIndex)
    if (tab.slug) navigate(`/embed/chat/${tab.slug}?sid=${tab.slug}`, { replace: true })
    else navigate('/embed/sessions', { replace: true })
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const createSlotMutation = useMutation({
    // The tab the user was on when they asked, passed in so a late success can
    // tell a tab switch. The route is no guide here: the embedded chat rewrites
    // its own `/embed/chat/<slug>` when the create opens the new session. The
    // tab is held by identity, not index: a drag reorder moves the user's tab
    // to another index but keeps the same object, and a Sessions tab has no
    // slug that tells it apart from another.
    mutationFn: (_fromTab: Tab | undefined) => createChatForView(dispatch, store.getState, { crewModeDefault: true, previousProject: true }),
    onSuccess: ({ slot, opened, shown: onSamePage }: CreatedChatView, fromTab: Tab | undefined) => {
      const key = slot?.key
      if (!key) return
      // The `activeSlot` effect below can already have put the new session in
      // a Sessions tab, whether the user asked from it or opened it during
      // the create. That tab shows it, so a second tab for it would be a
      // duplicate.
      if (tabsRef.current.some(t => t.slug === key)) return
      // The tab and the page are separate questions. When the create opened
      // the session and the user is still on the tab they asked from, the
      // store already shows it there, so that tab's place goes to the new
      // tab and the strip stays in step with the chat. Only a user still on
      // the chat page is navigated to it: one who went to a page such as
      // embedded Settings stays there, and its Back lands on the new session
      // under the new tab. A user who switched tabs keeps the tab they
      // picked; the new session still gets its tab, behind it.
      const selected = opened && !!fromTab && tabsRef.current[activeIndexRef.current] === fromTab
      const newTabs = [...tabsRef.current, { slug: key }]
      const newIndex = selected ? newTabs.length - 1 : activeIndexRef.current
      setTabs(newTabs)
      setActiveIndex(newIndex)
      if (selected && onSamePage) navigate(`/embed/chat/${key}?sid=${key}`)
      persist(newTabs, newIndex)
    },
  })

  // Persist to sessionStorage + notify plugin on every change
  const persist = useCallback((newTabs: Tab[], newIndex: number) => {
    const slugs = newTabs.map(t => t.slug)
    // Storage can be full or denied in a host iframe; the host event and the
    // navigation that follow must still happen.
    safeSetSessionItem(STORAGE_KEY, JSON.stringify(slugs))
    safeSetSessionItem(STORAGE_INDEX_KEY, String(newIndex))
    window.dispatchEvent(new CustomEvent('kirocrew-tab-update', {
      detail: { tabs: slugs, activeIndex: newIndex }
    }))
  }, [])

  // Listen for plugin pushing tab state
  useEffect(() => {
    const handler = (e: Event) => {
      const d = (e as CustomEvent).detail
      if (d?.tabs && Array.isArray(d.tabs)) {
        const newTabs = d.tabs.map((s: string) => ({ slug: s }))
        const newIndex = typeof d.activeIndex === 'number' ? d.activeIndex : 0
        setTabs(newTabs)
        setActiveIndex(newIndex)
        persist(newTabs, newIndex)
        const target = newTabs[newIndex]
        if (target?.slug) navigate(`/embed/chat/${target.slug}?sid=${target.slug}`)
        else navigate('/embed/sessions')
      }
    }
    window.addEventListener('kirocrew-tab-state', handler)
    return () => window.removeEventListener('kirocrew-tab-state', handler)
  }, [persist, navigate])

  // When activeSlot changes (user picked a session in a new/empty tab)
  const didHydrate = useRef(false)
  useEffect(() => {
    if (!activeSlot) return
    // Skip the first activeSlot change (Redux hydration from localStorage)
    if (!didHydrate.current) { didHydrate.current = true; return }
    const idx = activeIndexRef.current
    const current = tabsRef.current[idx]
    if (!current || current.slug === activeSlot) return
    // If this slug is already open in another tab, switch to it
    const existingIdx = tabsRef.current.findIndex(t => t.slug === activeSlot)
    if (existingIdx !== -1 && existingIdx !== idx) {
      setActiveIndex(existingIdx)
      if (current.slug === '') {
        const newTabs = tabsRef.current.filter((_, i) => i !== idx)
        const newIndex = existingIdx > idx ? existingIdx - 1 : existingIdx
        setTabs(newTabs)
        setActiveIndex(newIndex)
        persist(newTabs, newIndex)
      } else {
        persist(tabsRef.current, existingIdx)
      }
      return
    }
    // Sessions tab: replace it with the selected chat
    if (current.slug === '') {
      const newTabs = tabsRef.current.map((t, i) => i === idx ? { slug: activeSlot } : t)
      setTabs(newTabs)
      navigate(`/embed/chat/${activeSlot}?sid=${activeSlot}`)
      persist(newTabs, idx)
    }
  }, [activeSlot, persist, navigate])

  // Remove tabs whose slots were deleted (skip if slots not yet hydrated). While the
  // list may still be missing sessions, only one that was listed and has left it is gone.
  const listWaiting = useAppSelector(selectSlotListMayBeShort)
  const prevKeysRef = useRef<ReadonlySet<string>>(new Set())
  useEffect(() => {
    // An empty list prunes nothing, so what was listed before it still counts next time.
    if (slots.length === 0) return
    const prevKeys = prevKeysRef.current
    prevKeysRef.current = new Set(slots.map(s => s.key))
    const currentTabs = tabsRef.current
    const currentIndex = activeIndexRef.current
    const slotKeys = new Set(slots.map(s => s.key))
    if (listWaiting) for (const t of currentTabs) if (!prevKeys.has(t.slug)) slotKeys.add(t.slug)
    const filtered = currentTabs.filter(t => t.slug === '' || slotKeys.has(t.slug))
    if (filtered.length < currentTabs.length) {
      const newTabs = filtered.length > 0 ? filtered : [{ slug: '' }]
      const newIndex = Math.min(currentIndex, newTabs.length - 1)
      const activeTabRemoved = currentTabs[currentIndex]?.slug && !slotKeys.has(currentTabs[currentIndex].slug)
      setTabs(newTabs)
      setActiveIndex(newIndex)
      persist(newTabs, newIndex)
      if (activeTabRemoved) {
        const target = newTabs[newIndex]
        if (target.slug) navigate(`/embed/chat/${target.slug}?sid=${target.slug}`)
        else navigate('/embed/sessions')
      }
    }
  }, [slots, listWaiting, persist, navigate])

  const selectTab = (index: number) => {
    setActiveIndex(index)
    const tab = tabs[index]
    if (tab.slug) navigate(`/embed/chat/${tab.slug}?sid=${tab.slug}`)
    else navigate('/embed/sessions')
    persist(tabs, index)
  }

  const closeTab = (index: number) => {
    const removed = removeTabAt(tabs, index, activeIndex)
    const newTabs = removed.tabs.length ? removed.tabs : [{ slug: '' }]
    const newIndex = removed.activeIndex
    setTabs(newTabs)
    setActiveIndex(newIndex)
    if (activeIndex === index) {
      const tab = newTabs[newIndex]
      if (tab.slug) navigate(`/embed/chat/${tab.slug}?sid=${tab.slug}`)
      else navigate('/embed/sessions')
    }
    persist(newTabs, newIndex)
  }

  const addTab = () => {
    const newTabs = [...tabs, { slug: '' }]
    const newIndex = newTabs.length - 1
    setTabs(newTabs)
    setActiveIndex(newIndex)
    navigate('/embed/sessions')
    persist(newTabs, newIndex)
  }

  // --- Drag reorder: tab follows cursor, reorder on drop ---
  const dragRef = useRef<{ index: number; slug: string; startX: number; originX: number; scroll: number; active: boolean } | null>(null)
  // Armed only when setPointerCapture THROWS on pointer-down (see
  // onPointerDown below). An uncaptured drag gets no retargeting and no
  // lostpointercapture, so a release outside the strip never reaches it and
  // the reorder state strands mid-drag. Window-level up/cancel listeners for
  // that specific pointerId are the one place the terminal event can still
  // be heard — the same acquisition-side fallback the shared usePointerDrag
  // hook arms.
  const fallbackRef = useRef<{ pointerId: number; dispose: () => void } | null>(null)
  const disarmFallback = useCallback(() => {
    fallbackRef.current?.dispose()
    fallbackRef.current = null
  }, [])
  // Latest-ref routing for the window fallback armed in onPointerDown: the
  // end handlers below are defined after it, so the fallback calls through
  // here instead of naming them (same latest-ref pattern as tabsRef).
  const dragEndRef = useRef({
    up: (_e: React.PointerEvent | PointerEvent) => {},
    cancel: () => {},
  })
  // If the component unmounts mid-uncaptured-drag, the window listeners must
  // not outlive it.
  useEffect(() => disarmFallback, [disarmFallback])
  const [dragSlug, setDragSlug] = useState<string | null>(null)
  const [dragOffset, setDragOffset] = useState(0)
  const tabRefs = useRef<(HTMLDivElement | null)[]>([])
  const stripRef = useRef<HTMLDivElement | null>(null)
  const [attachEdges, edges, remeasure] = useScrollEdges<HTMLDivElement>()

  const attachWheel = useWheelToHorizontal<HTMLDivElement>()
  const activeTabId = tabs[activeIndex] ? tabId(tabs[activeIndex], activeIndex) : null
  const [attachReveal, reveal] = useRevealActiveTab<HTMLDivElement>(activeTabId)

  // The hooks own edge measurement, wheel scrolling and reveal; the drag
  // auto-scroll and pointer capture also need the node.
  const setStrip = useCallback((node: HTMLDivElement | null) => {
    stripRef.current = node
    attachEdges(node)
    attachWheel(node)
    attachReveal(node)
  }, [attachEdges, attachWheel, attachReveal])

  // Tabs opening, closing, or renaming keep the strip's own box, so neither
  // the ResizeObserver nor a scroll event reports the changed content width —
  // only this remeasure can refresh the cue. `slots` is in the deps because
  // the rendered label comes from redux, not from `tabs`: a session retitled
  // after its first turn (auto-titling) widens the strip while `tabs` stays
  // identity-stable. remeasure drops same-value writes, so the extra churn
  // from unrelated slot updates costs no re-render.
  useEffect(() => { remeasure() }, [tabs, slots, remeasure])

  const onPointerDown = (e: React.PointerEvent, index: number) => {
    if ((e.target as HTMLElement).closest('button')) return
    const strip = stripRef.current
    if (!strip) return

    // A new press replaces whatever drag dragRef held, so a fallback armed
    // for the outgoing pointer goes with it.
    disarmFallback()
    dragRef.current = {
      index,
      slug: tabs[index].slug || `new-${index}`,
      startX: e.clientX,
      originX: e.clientX,
      scroll: strip.scrollLeft,
      active: false,
    }
    let captured = true
    try { strip.setPointerCapture(e.pointerId) } catch { captured = false }
    if (!captured) {
      // The drag still starts (tab activation below still runs), but the
      // gesture must remain terminable: without retargeting, a release
      // outside the strip never reaches it.
      const pointerId = e.pointerId
      const onWindowEnd = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return
        if (ev.type === 'pointercancel') dragEndRef.current.cancel()
        else dragEndRef.current.up(ev)
      }
      window.addEventListener('pointerup', onWindowEnd)
      window.addEventListener('pointercancel', onWindowEnd)
      fallbackRef.current = {
        pointerId,
        dispose: () => {
          window.removeEventListener('pointerup', onWindowEnd)
          window.removeEventListener('pointercancel', onWindowEnd)
        },
      }
    }

    // Activate the tab being dragged
    if (index !== activeIndex) {
      setActiveIndex(index)
      const tab = tabs[index]
      if (tab.slug) navigate(`/embed/chat/${tab.slug}?sid=${tab.slug}`)
      else navigate('/embed/sessions')
      persist(tabs, index)
    }
  }

  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragRef.current
    if (!d) return
    // Keep the tab under the cursor through any scroll since the last move:
    // the edge auto-scroll below, the wheel, or the reveal that activating the pressed tab causes.
    const strip = stripRef.current
    if (strip) {
      d.startX -= strip.scrollLeft - d.scroll
      d.scroll = strip.scrollLeft
    }
    const dx = e.clientX - d.startX
    // The threshold counts pointer travel only, so a scroll cannot turn a click into a drag.
    if (!d.active && Math.abs(e.clientX - d.originX) > 6) {
      d.active = true
      setDragSlug(d.slug)
    }
    if (!d.active) return
    setDragOffset(dx)

    // Auto-scroll when dragging near edges
    if (strip) {
      const rect = strip.getBoundingClientRect()
      const edgeZone = 40
      if (e.clientX < rect.left + edgeZone) {
        strip.scrollLeft -= 8
      } else if (e.clientX > rect.right - edgeZone) {
        strip.scrollLeft += 8
      }
    }
  }

  const onPointerCancel = () => {
    disarmFallback()
    dragRef.current = null
    setDragSlug(null)
    setDragOffset(0)
  }

  const onPointerUp = (e: React.PointerEvent | PointerEvent) => {
    disarmFallback()
    const d = dragRef.current
    dragRef.current = null
    if (!d?.active) {
      setDragSlug(null)
      setDragOffset(0)
      return
    }

    // Determine drop position based on pointer location
    const pointerX = e.clientX
    let targetIndex = d.index
    for (let i = 0; i < tabRefs.current.length; i++) {
      const el = tabRefs.current[i]
      if (!el || i === d.index) continue
      const rect = el.getBoundingClientRect()
      const mid = rect.left + rect.width / 2
      if (i < d.index && pointerX < mid) {
        targetIndex = i
        break
      }
      if (i > d.index && pointerX > mid) {
        targetIndex = i
      }
    }

    if (targetIndex !== d.index) {
      setTabs(prev => {
        const next = [...prev]
        const [moved] = next.splice(d.index, 1)
        next.splice(targetIndex, 0, moved)
        return next
      })
      // Adjust activeIndex to follow
      setActiveIndex(prev => {
        if (prev === d.index) return targetIndex
        if (d.index < prev && targetIndex >= prev) return prev - 1
        if (d.index > prev && targetIndex <= prev) return prev + 1
        return prev
      })
    }

    setDragSlug(null)
    setDragOffset(0)
    // Persist after state settles
    setTimeout(() => {
      const currentTabs = tabsRef.current
      const currentIndex = activeIndexRef.current
      persist(currentTabs, currentIndex)
    }, 0)
  }

  // Publish the end handlers for the window fallback armed in onPointerDown.
  dragEndRef.current = { up: onPointerUp, cancel: onPointerCancel }

  const getTitle = (slug: string, _index: number) => {
    if (!slug) return i18nT('components.embedTabStrip.sessions')
    // A slug with no slot row has an unknown title, so it shows the slug
    // rather than claiming the session is untitled.
    const slot = slots.find(s => s.key === slug)
    return slot ? sessionDisplayTitle(slot) : slug
  }
  // An untitled tab's hover keeps its key, so two untitled tabs stay tellable
  // apart; the label itself never shows the key.
  const getHoverTitle = (slug: string, title: string) => {
    const slot = slug ? slots.find(s => s.key === slug) : undefined
    return slot && isUntitledSession(slot) ? `${title} · ${slug}` : title
  }

  // Status dot color per tab
  const unreadSlots = useAppSelector(s => s.dashboard.unreadSlots)

  // Status precedence, its colour vocabulary and the close-index arithmetic are
  // shared with the dashboard's own session strip (lib/sessionTabs) so the two
  // shells cannot drift on what a dot means or where a close lands.
  const getStatus = (slug: string): TabStatus => {
    if (!slug) return 'idle'
    return tabStatus(slots.find(s => s.key === slug), unreadSlots, slug)
  }

  return (
    <div className="shrink-0 border-b border-border" style={{ background: 'var(--bg)' }}>
    <div className="flex items-center px-1.5 py-1.5">
      {/* The wrapper exists for the edge cues: absolutely-positioned children
          of the scroller itself would travel with the scrolled content, so the
          fades anchor to this non-scrolling parent. It also owns the flex
          sizing so the scroller keeps filling the row. */}
      <div className="relative min-w-0 flex-1" {...OWNS_SCROLL_X_PROPS}>
        <div
          ref={setStrip}
          className="flex items-center gap-1 overflow-x-auto relative"
          style={{ scrollbarWidth: 'none' }}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerCancel}
        >
        {tabs.map((tab, i) => {
          const active = i === activeIndex
          const title = getTitle(tab.slug, i)
          const truncated = truncateTabTitle(title)
          const isDragged = dragSlug != null && tabId(tab, i) === dragSlug
          return (
            <div
              key={tabId(tab, i)}
              ref={el => { tabRefs.current[i] = el }}
              role="tab"
              {...{ [TAB_ID_ATTR]: tabId(tab, i) }}
              tabIndex={0}
              aria-selected={active}
              title={getHoverTitle(tab.slug, title)}
              onPointerDown={e => onPointerDown(e, i)}
              onClick={() => { if (!dragRef.current?.active) selectTab(i) }}
              onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectTab(i) } }}
              // Inset keyboard ring: the unpadded overflow scroller clips an
              // outset ring.
              className={`group/tab flex items-center gap-2 pl-2 pr-2 py-1.5 rounded-md cursor-pointer select-none shrink-0 text-xs focus-visible:outline-offset-[-2px] ${
                active
                  ? 'bg-bg-elevated text-text border border-border'
                  : 'text-muted hover:text-text hover:bg-bg-elevated/50 border border-transparent'
              }`}
              style={isDragged ? {
                transform: `translateX(${dragOffset}px)`,
                zIndex: 50,
                opacity: 0.85,
                transition: 'none',
                cursor: 'grabbing',
              } : dragSlug ? {
                transition: 'transform 200ms ease',
              } : undefined}
            >
              {tab.slug && (() => {
                const status = getStatus(tab.slug)
                return (
                  <span className="shrink-0 inline-flex items-center self-center mr-0.5">
                    {sessionTabStatusMark(status)}
                  </span>
                )
              })()}
              <span className="whitespace-nowrap">{truncated}</span>
              <button
                onPointerDown={e => e.stopPropagation()}
                onClick={e => { e.stopPropagation(); closeTab(i) }}
                className={`transition-opacity ${
                  active ? 'opacity-60 hover:opacity-100 hover:text-text' : 'opacity-0 group-hover/tab:opacity-60 [@media(hover:none)]:opacity-60 group-focus-within/tab:opacity-60 hover:!opacity-100 hover:text-text'
                }`}
                aria-label={i18nT('components.embedTabStrip.close_tab')}
              >
                <X size={11} />
              </button>
            </div>
          )
        })}
        </div>
        {/* Edge cues, same treatment as the sibling strips: this scroller hides
            its scrollbar entirely (scrollbarWidth: none), so a gradient is the
            only signal that tabs continue past the clipped edge. from-bg
            matches the bar's var(--bg) surface. The dragged tab's z-50 stays
            above the cue on purpose — mid-drag the tab is the content being
            placed, not the content being hinted at. */}
        {edges.left && (
          <div aria-hidden="true" data-testid="embed-tab-strip-cue-left" className="pointer-events-none absolute left-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-r from-bg to-transparent" />
        )}
        {edges.right && (
          <div aria-hidden="true" data-testid="embed-tab-strip-cue-right" className="pointer-events-none absolute right-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-l from-bg to-transparent" />
        )}
      </div>
      <button
        onClick={e => {
          if (e.shiftKey) {
            // Shift+click: create new session directly
            createSlotMutation.mutate(tabsRef.current[activeIndexRef.current])
          } else {
            addTab()
          }
        }}
        className="shrink-0 ml-1 p-1.5 rounded-full text-muted hover:text-text hover:bg-bg-elevated/50 transition-colors"
        aria-label={i18nT('components.embedTabStrip.new_tab')}
        title={i18nT('components.embedTabStrip.new_tab_shift_click_for_new_chat')}
      >
        <Plus size={14} />
      </button>
      <AllTabsMenu
        groups={[{
          id: 'tabs',
          rows: tabs.map((tab, i) => {
            const title = getTitle(tab.slug, i)
            return {
              id: tabId(tab, i),
              glyph: sessionTabMenuGlyph(tab.slug ? getStatus(tab.slug) : null),
              title,
              tooltip: getHoverTitle(tab.slug, title),
            }
          }),
        }]}
        currentId={activeTabId}
        onSelect={id => {
          const i = tabs.findIndex((tab, j) => tabId(tab, j) === id)
          if (i === -1) return
          // Picking the current tab still navigates back to it, as clicking it does.
          selectTab(i)
          if (i === activeIndex) reveal(id)
        }}
        label={i18nT('pages.chat.sidePanel.all_tabs')}
      />
    </div>
      {createSlotMutation.isError && (
        // A rejected createSlot otherwise leaves the "+" looking dead. Its own
        // wrapping row beneath the strip: the tab row is a non-shrinking
        // horizontal scroller, so a notice inside it would add a third action to
        // that row and overflow a 320px viewport. The strip holds no draft (tabs
        // are persisted to sessionStorage on every change), so the hand-off is on.
        <div className="px-2 pb-1.5">
          <ErrorNotice
            variant="inline"
            askAgent
            testId="embed-tab-strip-create-error"
            className="flex-wrap"
            message={errMessage(createSlotMutation.error) || i18nT('components.embedTabStrip.new_chat_failed')}
            report={reportForError(createSlotMutation.error)}
            onDismiss={() => createSlotMutation.reset()}
          />
        </div>
      )}
    </div>
  )
}

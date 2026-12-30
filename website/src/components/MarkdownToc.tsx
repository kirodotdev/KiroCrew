import { memo, useState, useCallback, useEffect, useRef } from 'react'

import { i18nT } from '../i18n/t'
import { useTouchReplay } from '../hooks/useTouchReplay'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from './ModelEffortDropdown'
export interface TocEntry { level: number; text: string; index: number }

/** Every heading the rail reads. The entries' `index` is a position in THIS
 *  query's order, so each reader must go through this one query. */
function queryHeadings(container: ParentNode): NodeListOf<Element> {
  return container.querySelectorAll('h1, h2, h3, h4, h5, h6')
}

/** How long the heading scan waits after the last DOM mutation inside the
 *  scroller. A document commits in pieces, and the comment overlay writes into
 *  the same subtree, so without this window the scan runs once per mutation
 *  batch. Same window MarkdownPanel's own tree observer uses. The rail's ticks
 *  therefore appear a frame or two after a freshly opened document paints. */
const HEADING_SCAN_DEBOUNCE_MS = 60

/** Extract TOC entries from rendered DOM headings — guarantees consistency with what the user sees */
export function extractHeadingsFromDOM(container: HTMLElement | null): TocEntry[] {
  if (!container) return []
  const headings = queryHeadings(container)
  const entries: TocEntry[] = []
  headings.forEach((h, i) => {
    const text = h.textContent?.trim() || ''
    if (!text) return
    entries.push({ level: parseInt(h.tagName[1], 10), text, index: i })
  })
  return entries
}

const easeInOutCubic = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2)

/**
 * Smoothly scroll `container` to `targetTop` with a distance-proportional
 * duration that is CLAMPED — short hops feel snappy, huge jumps don't drag on
 * for seconds. Native `scrollIntoView({behavior:'smooth'})` hands timing to the
 * browser (uncapped, inconsistent across engines), so we run our own rAF loop
 * instead. Honors prefers-reduced-motion (instant), bails if the user grabs the
 * scroll mid-flight, and calls `onDone` exactly once. Returns a cancel fn.
 */
function animateScrollTo(container: HTMLElement, targetTop: number, onDone?: () => void): () => void {
  const start = container.scrollTop
  const max = container.scrollHeight - container.clientHeight
  const dest = Math.max(0, Math.min(targetTop, max))
  const delta = dest - start
  const dist = Math.abs(delta)
  const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  if (reduced || dist < 4) { container.scrollTop = dest; onDone?.(); return () => {} }
  // ~0.4ms/px, floored at 160ms (snappy for near hops) and capped at 520ms so
  // a jump across a huge document never feels sluggish.
  const duration = Math.min(520, Math.max(160, dist * 0.4))
  let startTime = 0
  let lastSet = start
  let cancelled = false
  let raf = 0
  const step = (now: number) => {
    if (cancelled) return
    // If the actual position drifted from what we last set, the user took over
    // (wheel / trackpad / keyboard) — stop fighting them.
    if (startTime && Math.abs(container.scrollTop - lastSet) > 2) { onDone?.(); return }
    if (!startTime) startTime = now
    const t = Math.min(1, (now - startTime) / duration)
    container.scrollTop = start + delta * easeInOutCubic(t)
    lastSet = container.scrollTop
    if (t < 1) raf = requestAnimationFrame(step)
    else onDone?.()
  }
  raf = requestAnimationFrame(step)
  return () => { cancelled = true; cancelAnimationFrame(raf) }
}

// Tick width tapers by heading depth (h1 widest, deeper headings shorter).
const TICK_WIDTH = [16, 11, 8, 6, 5]
const tickWidth = (depth: number) => TICK_WIDTH[Math.min(depth, TICK_WIDTH.length - 1)]

/**
 * The outline rail's view: a minimal column of tick marks pinned to the right
 * edge of the scroll container that floats *over* the content (never reflows
 * it). Hover or focus expands it into a labeled flyout; click a tick or row to
 * jump. The caller owns the headings, which one is active and what a jump does,
 * so the rendered preview (`MarkdownOutlineRail`) and the source editor share it.
 *
 * When a document has more headings than fit vertically, the collapsed ticks
 * become a "follow window" synced to `containerRef`'s scroll: the top of the
 * document shows the first headings, the bottom shows the last, with no separate
 * scrollbar. `containerRef` is the scrollable viewport, so the rail must be
 * rendered inside a `position: relative` ancestor that shares that viewport's box.
 * A new ref object when the viewport element changes re-attaches the listeners.
 */
export const OutlineRail = memo(function OutlineRail({ containerRef, entries, active, onJump }: {
  containerRef: React.RefObject<HTMLElement | null>
  entries: readonly TocEntry[]
  /** Index into `entries` of the current section. */
  active: number
  onJump: (i: number) => void
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [expanded, setExpanded] = useState(false)
  // Which entry currently has keyboard focus (-1 = none / mouse-driven). Mirrored
  // into the flyout as a distinct highlight so a keyboard user can see where Enter
  // will jump — separate from `active`, which marks the current scroll position.
  const [focused, setFocused] = useState(-1)
  const closeTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const clipRef = useRef<HTMLDivElement>(null)
  const stripRef = useRef<HTMLDivElement>(null)
  const flyoutRef = useRef<HTMLDivElement>(null)
  // A long outline is cut at the flyout's 80% cap, and with the scrollbar hidden
  // until scroll a mouse user saw a list that just ended. The bottom fade says
  // more rows sit below (see MORE_BELOW_MASK).
  const [attachFlyoutList, flyoutListEdges, remeasureFlyoutList] = useScrollEdgesY<HTMLDivElement>()
  // Latest active index for the scroll-sync loop to read without re-subscribing.
  const activeRef = useRef(active)
  activeRef.current = active
  // Position the collapsed tick column. When it fits, center it. When it
  // overflows, translate it as a window that follows document scroll — BUT the
  // active tick is never allowed to leave the visible band. Headings aren't
  // evenly distributed (a heading with lots of text below it spans more scroll
  // distance than one with little), so a pure scroll-fraction sync can push the
  // active tick off-screen. Priority: (1) keep the active tick in view,
  // (2) otherwise stay as close to the sync position as possible.
  const positionStrip = useCallback(() => {
    const container = containerRef.current, clip = clipRef.current, strip = stripRef.current
    if (!container || !clip || !strip) return
    const availH = clip.clientHeight
    const stripH = strip.scrollHeight
    if (stripH <= availH) { strip.style.transform = `translateY(${(availH - stripH) / 2}px)`; return }
    const overflow = stripH - availH
    // Desired offset from pure scroll-fraction sync (positive = strip scrolled up).
    const max = container.scrollHeight - container.clientHeight
    const frac = max > 0 ? Math.min(1, Math.max(0, container.scrollTop / max)) : 0
    let offset = frac * overflow
    // Clamp so the active tick stays within a comfortable margin of the band.
    const activeEl = strip.children[activeRef.current] as HTMLElement | undefined
    if (activeEl) {
      const margin = Math.min(24, availH / 4)
      offset = Math.min(offset, activeEl.offsetTop - margin) // larger would hide the tick's top
      offset = Math.max(offset, activeEl.offsetTop + activeEl.offsetHeight - (availH - margin)) // smaller would hide its bottom
    }
    offset = Math.min(overflow, Math.max(0, offset))
    strip.style.transform = `translateY(${-offset}px)`
  }, [containerRef])

  // Reposition on document scroll (rAF-throttled so a 500-heading doc never
  // re-renders the list) and on resize.
  useEffect(() => {
    const container = containerRef.current, clip = clipRef.current, strip = stripRef.current
    if (!container || !clip || !strip) return
    let raf = 0
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; positionStrip() }) }
    positionStrip()
    container.addEventListener('scroll', onScroll, { passive: true })
    const ro = new ResizeObserver(positionStrip)
    ro.observe(clip); ro.observe(strip)
    return () => { container.removeEventListener('scroll', onScroll); ro.disconnect(); cancelAnimationFrame(raf) }
  }, [containerRef, entries, positionStrip])

  // Reposition the instant the active tick changes (e.g. mid-scroll) so the
  // clamp pulls it back into view immediately, not only on the next scroll event.
  useEffect(() => { positionStrip() }, [active, positionStrip])

  // Keep the relevant row visible in the expanded flyout: the keyboard-focused
  // one when navigating by Tab, otherwise the active (current-scroll) one.
  useEffect(() => {
    if (!expanded) return
    const flyout = flyoutRef.current
    if (!flyout) return
    const sel = focused >= 0 ? `[data-focused="true"]` : `[data-active="true"]`
    flyout.querySelector<HTMLElement>(sel)?.scrollIntoView({ block: 'nearest' })
  }, [expanded, active, focused])

  // New headings grow the list inside a box that stays capped, which no
  // observer on the scroller reports.
  useEffect(() => { remeasureFlyoutList() }, [entries, remeasureFlyoutList])

  useEffect(() => () => { clearTimeout(closeTimer.current) }, [])

  // A touch tap's replayed mouseenter (and the focus its mousedown gives the
  // tick) is not a hover: expanding synchronously on it makes iOS read the tap
  // as a hover and drop the tick's click. Recorded on the <nav> through React's
  // synthesized pointer events -- the nav itself is pointer-events-none, so a
  // native listener there would never fire, but the ticks' pointer events
  // bubble up to it (see useTouchReplay).
  const { fromTouch, pointerProps } = useTouchReplay()
  const open = useCallback(() => {
    if (fromTouch()) return
    clearTimeout(closeTimer.current)
    setExpanded(true)
  }, [fromTouch])
  // Small grace period on leave so a quick mouse path off a tick doesn't flicker.
  const scheduleClose = useCallback(() => { closeTimer.current = setTimeout(() => { setExpanded(false); setFocused(-1) }, 120) }, [])

  // Not worth the chrome for a single heading.
  if (entries.length < 2) return null
  const minLevel = Math.min(...entries.map(e => e.level))

  return (
    // Wrapper spans the viewport height but is click-through (pointer-events-none);
    // only the tick column and the expanded flyout opt back into pointer events,
    // so the rail never steals clicks/selection from the document underneath.
    // <nav> is the correct landmark for this TOC rail. The hover handlers only
    // reveal the flyout and are mirrored by onFocusCapture/onBlurCapture for
    // keyboard users, so the pointer listeners add no keyboard-only behavior.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <nav
      aria-label={i18nT('components.markdownToc.table_of_contents')}
      className="absolute inset-y-0 right-0 z-20 pointer-events-none select-none"
      {...pointerProps}
      onMouseEnter={open}
      onMouseLeave={scheduleClose}
      onFocusCapture={open}
      onBlurCapture={scheduleClose}
    >
      {/* Collapsed: tick marks, clipped to the viewport height and translated to
          follow document scroll when they overflow. Fade out as the flyout fades in.
          MUST drop pointer-events when expanded: this clip overlaps the flyout's
          right-edge scrollbar and its `will-change:transform` strip composites it
          above the flyout in hit-testing — so while visible it would swallow wheel
          events over the scrollbar (it's overflow-hidden, so nothing scrolls).
          NOT aria-hidden: the ticks are the always-available accessible TOC (each
          carries an aria-label) and stay focusable in both states — focusable
          elements inside an aria-hidden subtree are a WCAG violation. The flyout is
          a decorative visual mirror and is aria-hidden instead. */}
      <div
        ref={clipRef}
        className={`absolute inset-y-0 right-3 overflow-hidden transition-opacity duration-150 ${expanded ? 'opacity-0 pointer-events-none' : 'opacity-100 pointer-events-auto'}`}
      >
        {/* On a coarse pointer the ticks are the only tap targets (a touch tap
            never opens the flyout), so each tick's button grows to the whole
            12px row pitch and 24px wide. Same pitch as the mouse layout, the
            visible tick stays the 2px bar pinned right, so nothing moves. */}
        <div ref={stripRef} className="flex flex-col items-end gap-[6px] pointer-coarse:gap-0 will-change-transform">
          {entries.map((entry, i) => (
            <button
              key={entry.index}
              type="button"
              className="group flex items-center justify-end h-[6px] pointer-coarse:h-[12px] pointer-coarse:w-[24px] cursor-pointer bg-transparent border-none p-0"
              onClick={() => onJump(i)}
              onFocus={() => setFocused(i)}
              title={entry.text}
              aria-label={entry.text}
            >
              <span
                className="block h-[2px] rounded-full transition-all duration-150 group-hover:!bg-[var(--accent)]"
                style={{ width: tickWidth(entry.level - minLevel), background: active === i ? 'var(--accent)' : 'var(--border-strong)' }}
              />
            </button>
          ))}
        </div>
      </div>

      {/* Expanded: labeled flyout — a decorative visual mirror of the ticks (which
          already carry aria-labels), so it stays aria-hidden to avoid announcing the
          TOC twice. Rows are mouse-only (tabIndex={-1}); keyboard users drive the same
          `focused` highlight via the focusable ticks behind it. */}
      <div
        ref={flyoutRef}
        className={`${expanded ? 'pointer-events-auto opacity-100 translate-x-0' : 'opacity-0 translate-x-2'} absolute top-1/2 right-2 -translate-y-1/2 w-[min(230px,calc(100vw-16px))] max-h-[80%] flex flex-col rounded-lg border border-border bg-bg-elevated shadow-xl transition-all duration-150`}
        aria-hidden
      >
        {/* The fade sits on this inner scroller, not the flyout: a mask clips
            everything outside the masked box, so on the flyout it would also
            erase the border and the drop shadow. */}
        <div ref={attachFlyoutList} data-testid="markdown-toc-flyout-list" className={`min-h-0 overflow-y-auto py-1.5 ${flyoutListEdges.bottom ? MORE_BELOW_MASK : ''}`}>
          <div className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wide text-muted">{i18nT('components.markdownToc.contents')}</div>
          {entries.map((entry, i) => (
            <button
              key={entry.index}
              type="button"
              tabIndex={-1}
              data-active={active === i}
              data-focused={focused === i}
              className={`w-full text-left text-[12px] leading-tight pr-2 py-1.5 rounded-r cursor-pointer transition-colors truncate border-l-2 ${active === i ? 'border-[var(--accent)] text-accent font-medium' : 'border-transparent text-muted hover:text-text'} ${focused === i ? 'bg-bg-hover ring-1 ring-inset ring-[var(--accent)]' : 'bg-transparent hover:bg-bg-hover'}`}
              style={{ paddingLeft: `${(entry.level - minLevel) * 12 + 12}px` }}
              onClick={() => onJump(i)}
              title={entry.text}
            >
              {entry.text}
            </button>
          ))}
        </div>
      </div>
    </nav>
  )
})

/**
 * The outline rail for RENDERED markdown: headings come from the DOM under
 * `containerRef` (so they match what the user sees), the current section is
 * tracked with an IntersectionObserver, and a jump scrolls the viewport to the
 * heading with a clamped animation.
 */
const MarkdownOutlineRail = memo(function MarkdownOutlineRail({ containerRef }: { containerRef: React.RefObject<HTMLElement | null> }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [entries, setEntries] = useState<TocEntry[]>([])
  const [active, setActive] = useState(0)
  // While a click-initiated scroll is animating, freeze the active index so the
  // IntersectionObserver doesn't light up every heading the viewport passes
  // through on the way to the target. Our animation releases it deterministically.
  const scrollLock = useRef(false)
  const animCancel = useRef<(() => void) | undefined>(undefined)
  // Latest outline for the intersection callback, which is created once per
  // scroller and must keep reading the current entries without re-subscribing.
  const entriesRef = useRef<TocEntry[]>(entries)
  entriesRef.current = entries
  // Each observed heading's position in queryHeadings() order, built when the
  // observed set is reconciled. The callback runs per intersection, so it reads
  // its target's index here instead of materialising the heading list.
  const headingIndex = useRef(new Map<Element, number>())
  // The live observer and the set it watches, so the outline can grow without
  // tearing the observer down and re-observing every heading.
  const observerRef = useRef<IntersectionObserver | null>(null)
  const observedRef = useRef(new Set<Element>())

  // Re-extract headings whenever the rendered markdown changes.
  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    const extract = () => {
      const next = extractHeadingsFromDOM(container)
      setEntries(prev => (prev.length === next.length && prev.every((e, i) => e.text === next[i].text && e.level === next[i].level && e.index === next[i].index)) ? prev : next)
    }
    extract()
    let timer = 0
    const mo = new MutationObserver(() => {
      clearTimeout(timer)
      timer = window.setTimeout(extract, HEADING_SCAN_DEBOUNCE_MS)
    })
    mo.observe(container, { childList: true, subtree: true })
    return () => { clearTimeout(timer); mo.disconnect() }
  }, [containerRef])

  // Whether the viewport is scrolled to (within 2px of) the bottom. Guarded
  // on actual scrollability: for a short doc that fits without a scrollbar
  // (scrollHeight === clientHeight) the raw distance is 0, which would
  // wrongly read as "at bottom" — so require a real overflow first. There the
  // observer's top-20% band owns active-tracking and this stays false.
  const atBottom = useCallback(() => {
    const container = containerRef.current
    if (!container) return false
    const max = container.scrollHeight - container.clientHeight
    return max > 2 && container.scrollTop >= max - 2
  }, [containerRef])
  // Scroll-end fallback: when the viewport is scrolled to the bottom, force
  // the last heading active. Without this, any heading whose following
  // content is shorter than 80% of the viewport height (most commonly the
  // final heading) never enters the observer's top-20% band and its tick
  // stays dark even though the user has reached it.
  const syncBottom = useCallback(() => {
    if (scrollLock.current) return
    const count = entriesRef.current.length
    if (count > 0 && atBottom()) setActive(count - 1)
  }, [atBottom])

  // Track the active section while scrolling. One observer per scroller, built
  // once and kept: a document that commits in pieces changes the outline many
  // times over, and rebuilding here would cost a construction plus one
  // observe() per heading each time. The effect below reconciles the observed
  // set instead, so only the headings that actually arrived are subscribed.
  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    const observer = new IntersectionObserver((obs) => {
      if (scrollLock.current) return // a click jump is animating — don't fight it
      // At the very bottom the last heading can never reach the top-20% active
      // band (its trailing content is shorter than the -80% rootMargin), so the
      // observer would leave the final tick perpetually unlit. The scroll
      // listener below owns that case — don't let a stale intersection fight it.
      if (atBottom()) return
      for (const e of obs) {
        if (e.isIntersecting) {
          const domIdx = headingIndex.current.get(e.target)
          if (domIdx == null) break
          const entryIdx = entriesRef.current.findIndex(en => en.index === domIdx)
          if (entryIdx >= 0) setActive(entryIdx)
          break
        }
      }
    }, { root: container, rootMargin: '0px 0px -80% 0px', threshold: 0 })
    observerRef.current = observer
    // Read here, not in the cleanup: the set is mutated in place and never
    // replaced, so this is the same set the reconcile below fills.
    const observed = observedRef.current
    container.addEventListener('scroll', syncBottom, { passive: true })
    return () => {
      observer.disconnect()
      observerRef.current = null
      // A disconnected observer watches nothing, so the next one re-observes
      // every heading from scratch.
      observed.clear()
      container.removeEventListener('scroll', syncBottom)
    }
  }, [containerRef, atBottom, syncBottom])

  // Reconcile the observed headings against the current outline. Runs after the
  // effect above on mount (declaration order), so the observer always exists by
  // the time a changed outline reaches this.
  useEffect(() => {
    const container = containerRef.current
    const observer = observerRef.current
    if (!container || !observer) return
    const next = new Map<Element, number>()
    queryHeadings(container).forEach((h, i) => next.set(h, i))
    headingIndex.current = next
    for (const el of observedRef.current) {
      if (!next.has(el)) { observer.unobserve(el); observedRef.current.delete(el) }
    }
    for (const el of next.keys()) {
      if (!observedRef.current.has(el)) { observer.observe(el); observedRef.current.add(el) }
    }
    syncBottom() // catch the case where the doc loads already scrolled to the end
  }, [containerRef, entries, syncBottom])

  useEffect(() => () => { animCancel.current?.() }, [])

  const jumpTo = useCallback((i: number) => {
    const container = containerRef.current
    const entry = entries[i]
    if (!container || !entry) return
    setActive(i)
    const el = queryHeadings(container)[entry.index]
    if (!el) return
    const targetTop = container.scrollTop + (el.getBoundingClientRect().top - container.getBoundingClientRect().top) - 8
    scrollLock.current = true
    animCancel.current?.()
    animCancel.current = animateScrollTo(container, targetTop, () => { scrollLock.current = false })
  }, [containerRef, entries])

  return <OutlineRail containerRef={containerRef} entries={entries} active={active} onJump={jumpTo} />
})

export default MarkdownOutlineRail

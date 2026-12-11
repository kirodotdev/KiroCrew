/**
 * TranscriptScrollShell — the transcript scroller SKELETON for a virtualized
 * chat surface: the scroll container's full style contract, the virtualizer's
 * sentinel/spacer wiring, and the older-messages loading affordance.
 *
 * Extracted from the main chat page as one unit because these pieces only
 * work as a set: the sentinels drive the window, the spacers reserve the
 * unmounted height the sentinels are measured against, and the scroller's
 * style contract is what keeps all of it scrollable, anchored, and contained.
 * Page-owned content threads through as slots — `aboveRows` (paging bar),
 * `children` (the mounted rows), `belowRows` (footer / survey / tail spacer) —
 * so page state never leaks in here and the shell stays reusable by any host
 * that runs useVirtualChat.
 *
 * The characterization net (ChatPage.scrollShell.recipe.test.tsx, the golden
 * frames, and the mutation harness) pins this file's tokens byte-for-byte;
 * dockClearance geometry stays with the page, which supplies the floating
 * dock's clearance padding via `scrollerStyle`.
 */
import React, { useCallback, useEffect, useLayoutEffect, useState } from 'react'
import { Loader } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { layoutFormChangePending } from '../../lib/layoutFormTransition'
import { afterSlide, forgetAfterSlide, holdReadingPosition, markSlideSettling, onReleaseReadingPosition, slideHeld, watchPanelSlide } from '../../utils/panelSlide'
import { attachUserScrollIntent } from '../../utils/searchScroll'
import { TranscriptLiveRegion } from './TranscriptLiveRegion'

/** Inherited custom property carrying the scroller's usable width in px, so a
 *  descendant that may outgrow the reading column (a top-level assistant table,
 *  see `.markdown-table` in index.css) can size against the pane it is in.
 *
 *  Invariant: publish the width WITHOUT making the scroller a containing block
 *  that can trap `position: fixed` descendants — so no query container or
 *  `contain` on it. McpAppFrame promotes its full-screen sheet IN PLACE (it
 *  must not portal: reparenting the iframe reloads the app), and a scroller
 *  that contained it would centre the sheet on itself and clip its backdrop. */
export const PANE_WIDTH_PROPERTY = '--chat-pane-width'

/** The only reader of PANE_WIDTH_PROPERTY: a table the reader widened past the
 *  reading column (`.markdown-table[data-expanded]`, content-fit.css). */
const PANE_WIDTH_READER = '.markdown-table[data-expanded]'

/** With no reader mounted, how long the width must hold still before it is
 *  published. Longer than three frames, so a panel's open or close tween
 *  (one resize per frame) publishes once, after it ends; shorter than the
 *  hosts' 200ms width-bucket settle, so the published width is in place
 *  before a new height-cache scope asks for it (`canMeasure`). */
export const PANE_WIDTH_REST_MS = 50

/** Publish the scroller's `clientWidth` as PANE_WIDTH_PROPERTY on itself.
 *  `clientWidth` nets out the reserved scrollbar gutter, so it is the width a
 *  child can actually paint into. The measure farm renders inside this same
 *  element, so off-screen rows inherit the identical width. Undebounced while
 *  a widened table is mounted: it must reflow with the pane, like the prose
 *  column does; the hosts' own 200ms-settled width buckets scope the height
 *  cache, not layout. */
function usePaneWidthProperty(scrollerRef: React.RefObject<HTMLDivElement | null>): void {
  useLayoutEffect(() => {
    const el = scrollerRef.current
    if (!el) return
    let resting: ReturnType<typeof setTimeout> | undefined
    const publish = () => {
      clearTimeout(resting)
      resting = undefined
      el.style.setProperty(PANE_WIDTH_PROPERTY, `${el.clientWidth}px`)
    }
    if (typeof ResizeObserver === 'undefined') { publish(); return }
    // The first width comes from the observer's first delivery, which runs
    // after the frame's layout: reading `clientWidth` here would force a
    // layout of the page inside the commit that opens a session.
    let first = true
    const observer = new ResizeObserver(() => {
      if (first) { first = false; publish(); return }
      // While a side panel slides (panelSlide), only the final width is
      // published: each change restyles the whole transcript.
      if (slideHeld()) { clearTimeout(resting); afterSlide(publish); return }
      // The property is inherited, so each publish restyles every element
      // under the scroller, and a panel that opens or closes with a click
      // resizes the scroller on every frame of its tween. With no widened
      // table mounted nothing on screen reads the value, so it waits until
      // the width rests.
      if (el.querySelector(PANE_WIDTH_READER)) { publish(); return }
      clearTimeout(resting)
      resting = setTimeout(publish, PANE_WIDTH_REST_MS)
    })
    observer.observe(el)
    return () => {
      observer.disconnect()
      clearTimeout(resting)
      forgetAfterSlide(publish)
    }
  }, [scrollerRef])
}

/** The blocks a reading position is anchored to: leaves only (a block holding
 *  another is skipped), so the anchor is the line the reader sees, not the top
 *  of a long reply that reflows under it. */
const anchorBlockSelector = ['p', 'li', 'tr', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'img'].join(', ')
/** Where in the viewport the anchored line is, as a share of its height. */
const ANCHOR_LINE = 0.3
/** Within this of the bottom, the transcript follows the bottom instead. */
const ANCHOR_AT_BOTTOM_PX = 4
/** How long after a slide ends the anchor still holds: the pane width, the
 *  tables and the virtualizer's settled heights land in this window. */
const ANCHOR_AFTER_SLIDE_MS = 600

function pickSlideAnchor(el: HTMLElement): { node: Element; want: number } | null {
  const top = el.getBoundingClientRect().top
  const line = top + el.clientHeight * ANCHOR_LINE
  for (const b of el.querySelectorAll(anchorBlockSelector)) {
    if (b.querySelector(anchorBlockSelector)) continue
    const r = b.getBoundingClientRect()
    if (r.height === 0 || r.bottom <= line) continue
    return { node: b, want: r.top - top }
  }
  return null
}

/**
 * Keep the line the reader is looking at in place while a side panel slides
 * (utils/panelSlide). The column changes width on every frame, so every block
 * above that line rewraps (tables most of all) and, with the scroll offset
 * left alone, the text under the reader's eyes moved up and down with the
 * drag. Not at the bottom only: there the transcript follows the bottom.
 *
 * The correction runs in a ResizeObserver on the scroller, after the frame's
 * layout and before its paint, so the reflowed frame is drawn already
 * corrected; a scroll offset change needs no new layout. After the slide it
 * holds a little longer, frame by frame, while the held width work lands. The
 * reader's own scroll input ends it at once (`attachUserScrollIntent`: a
 * wheel the page's swipe did not cancel, a scrollbar press, a scrolling key, a
 * touch).
 */
function useSlideAnchor(scrollerRef: React.RefObject<HTMLDivElement | null>): void {
  useEffect(() => {
    const el = scrollerRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    let anchor: { node: Element; want: number } | null = null
    // At the bottom: the transcript stays pinned there. The follow logic pins
    // too, but on its own schedule; when the slide lands, the held width
    // rewraps the rows in that same commit, and a pin a frame later let one
    // frame paint the transcript a message's height off (Ray's 120fps
    // recording: a single-frame flash at the top, the bottom pinned).
    let bottom = false
    let raf = 0
    let until = 0
    const correct = () => {
      if (bottom) {
        const top = el.scrollHeight - el.clientHeight
        if (Math.abs(el.scrollTop - top) >= 0.5) el.scrollTop = top
        return
      }
      if (!anchor || !anchor.node.isConnected) return
      const d = anchor.node.getBoundingClientRect().top - el.getBoundingClientRect().top - anchor.want
      if (Math.abs(d) >= 0.5) el.scrollTop += d
    }
    const ro = new ResizeObserver(correct)
    // The browser's own scroll anchoring picks its own node and would pull
    // against this one every frame: off while this anchor holds
    // (`data-slide-anchor`, chat-transcript.css; the follow logic writes the
    // inline value, so a stylesheet rule wins over it).
    const drop = () => {
      anchor = null
      bottom = false
      el.removeAttribute('data-slide-anchor')
      holdReadingPosition(el, false)
      onReleaseReadingPosition(el, null)
      markSlideSettling(el, false)
      ro.disconnect()
      if (raf) cancelAnimationFrame(raf)
      raf = 0
    }
    // The reader's own input (a wheel the page's swipe did not claim, a
    // scrollbar press, a scrolling key, a touch) ends the hold at once: the
    // next correction would undo their scroll.
    // A downward input (a trackpad's momentum tail) agrees with the bottom pin, so it keeps it.
    const detachIntent = attachUserScrollIntent(el, (dir) => {
      if (bottom && dir === 'down') return
      if (anchor || bottom) drop()
    })
    const unwatch = watchPanelSlide((sliding, retired) => {
      if (sliding) {
        drop()
        if (el.scrollHeight - el.scrollTop - el.clientHeight <= ANCHOR_AT_BOTTOM_PX) {
          bottom = true
          onReleaseReadingPosition(el, drop)
        } else {
          anchor = pickSlideAnchor(el)
          if (!anchor) return
          el.setAttribute('data-slide-anchor', '')
          holdReadingPosition(el, true, drop)
        }
        markSlideSettling(el, true)
        // The scroller resizes on every frame of the slide; its children (the
        // rows, the virtualizer's spacers) also change height when it rests
        // and the held width lands, with the scroller's own size unchanged.
        // A ResizeObserver runs after layout and before paint, so the
        // corrected position is the one painted.
        ro.observe(el)
        for (const child of el.children) ro.observe(child)
        return
      }
      // Dropped rather than landed (a session switch): the scroller may show
      // another session now, whose own restore owns the position.
      if (retired) { drop(); return }
      if (!anchor && !bottom) return
      until = performance.now() + ANCHOR_AFTER_SLIDE_MS
      const tick = () => {
        correct()
        if (performance.now() < until) raf = requestAnimationFrame(tick)
        else drop()
      }
      correct()
      raf = requestAnimationFrame(tick)
    })
    return () => {
      unwatch()
      drop()
      detachIntent()
    }
  }, [scrollerRef])
}

const WIDTH_BUCKET_STEP = 16
const WIDTH_SETTLE_MS = 200
const bucketWidth = (px: number) => Math.round(px / WIDTH_BUCKET_STEP) * WIDTH_BUCKET_STEP
const publishedBucket = (el: HTMLElement) =>
  bucketWidth(Number.parseFloat(el.style.getPropertyValue(PANE_WIDTH_PROPERTY)))

/** One width scope for both transcript hosts. Layout stays live during a drag,
 * but a height may enter the settled cache only when BOTH the pane and its
 * published table width belong to that scope. Reading both at write time makes
 * this independent of which ResizeObserver callback the browser delivers first.
 *
 * Element-bound, not ref-bound: a host can mount before its shell (the main
 * page's welcome hero) and replace the shell on the same stable ref, so the
 * shell binds its live element here on mount and unbinds on unmount. */
export function useTranscriptWidth() {
  const [scroller, bindScroller] = useState<HTMLDivElement | null>(null)
  const [widthBucket, setWidthBucket] = useState(() =>
    bucketWidth(typeof window !== 'undefined' ? window.innerWidth : 944))
  // Set once the pane's width has been read for this element; until then the
  // follow-up effect below has nothing to compare against.
  const [measured, setMeasured] = useState<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    if (!scroller) return
    const measure = () => setWidthBucket(bucketWidth(scroller.clientWidth))
    if (typeof ResizeObserver === 'undefined') { measure(); setMeasured(scroller); return }
    let timer: ReturnType<typeof setTimeout> | undefined
    // The first width comes from the observer's first delivery, after the
    // frame's layout, for the same reason as `usePaneWidthProperty`.
    let first = true
    // Settle only on a width the table width has been published at, so the
    // swap commit can measure and its reseed holds the reader. WebKit can lay
    // out a new width before any observer callback reports and publishes it,
    // and a held panel slide publishes at its end with no callback after it.
    // Nor while a form switch waits for its update: the old form at the new
    // viewport is a width the pane leaves when the update lands, so the
    // whole switch stays one transition for the virtualizer's hold.
    const settle = () => {
      if (!layoutFormChangePending() && publishedBucket(scroller) === bucketWidth(scroller.clientWidth)) measure()
      else timer = setTimeout(settle, WIDTH_SETTLE_MS)
    }
    const observer = new ResizeObserver(() => {
      if (first) { first = false; measure(); setMeasured(scroller); return }
      clearTimeout(timer)
      timer = setTimeout(settle, WIDTH_SETTLE_MS)
    })
    observer.observe(scroller)
    return () => {
      observer.disconnect()
      clearTimeout(timer)
    }
  }, [scroller])
  // The pane can move on between the settle and the commit (a sidebar sliding
  // back in): move to the width the rows show before this commit paints.
  useLayoutEffect(() => {
    if (!scroller || measured !== scroller) return
    const pane = bucketWidth(scroller.clientWidth)
    if (pane !== widthBucket && publishedBucket(scroller) === pane) setWidthBucket(pane)
  }, [scroller, widthBucket, measured])
  // No bound element means no settled scope to measure against.
  const canMeasure = useCallback(() => {
    // Before the first width read there is no settled scope yet, and asking
    // `clientWidth` here would force the layout that read waits for.
    if (!scroller || measured !== scroller || scroller.clientWidth <= 0) return false
    return bucketWidth(scroller.clientWidth) === widthBucket && publishedBucket(scroller) === widthBucket
  }, [scroller, widthBucket, measured])
  return { widthBucket, canMeasure, bindScroller }
}

export interface TranscriptVirtWiring {
  topSentinelRef: React.MutableRefObject<HTMLDivElement | null>
  bottomSentinelRef: React.MutableRefObject<HTMLDivElement | null>
  /** The virtualizer's ref for the wrapper around `belowRows`: its
   *  ResizeObserver watches that wrapper so chrome mounting or growing below
   *  the rows (the working footer under a reply gone quiet) is followed like
   *  tail growth. Optional so a wiring that predates it (tests, a host with no
   *  trailing chrome) still type-checks; the wrapper renders either way. */
  trailingRef?: React.MutableRefObject<HTMLDivElement | null>
  offsetBefore: number
  offsetAfter: number
}

export default function TranscriptScrollShell({
  scrollerRef,
  onScroll,
  virt,
  loadingOlder,
  spinnerNearTop,
  scrollerStyle,
  headerSpacer = true,
  announcement,
  aboveRows,
  belowRows,
  onScrollerElement,
  children,
}: {
  /** The single scroll controller's element ref (owned by the host's virtualizer). */
  scrollerRef: React.MutableRefObject<HTMLDivElement | null>
  onScroll: () => void
  virt: TranscriptVirtWiring
  loadingOlder: boolean
  /** Whether the reader is still near the top, where the header-pinned loading
   *  overlay belongs. Omitted (undefined) means "always show it" — the overlay
   *  has zero layout footprint, so a host that does not track this cannot be
   *  hurt by it. */
  spinnerNearTop?: boolean
  /** Host-owned geometry merged onto the scroller (e.g. the fade-band clearance padding). */
  scrollerStyle?: React.CSSProperties
  /** Reserve the main chat's overlay-header band (h-16) above the rows. On by
   *  default — the page contract. A host whose scroller sits directly under
   *  its own title bar (a split pane, the side panel, an embed) turns it off;
   *  its padding travels through `scrollerStyle` instead. */
  headerSpacer?: boolean
  /** Text for the transcript's one live region, spoken politely when it
   *  changes. The scroller itself cannot carry `aria-live` (see the element
   *  below), so a host announcing a settled message passes its text here.
   *  Empty or omitted stays silent, which is what a host does while a turn is
   *  still streaming. The host also owns RELEASING it: the text is a second
   *  copy of the message in the DOM, so leaving it set puts the newest reply
   *  ahead of the whole transcript in browse order. */
  announcement?: string
  /** Page content above the rows (the earlier-messages paging bar). */
  aboveRows?: React.ReactNode
  /** Page content below the rows (footer, survey, tail spacer). */
  belowRows?: React.ReactNode
  /** Receives this shell's scroller element on mount and `null` on unmount
   *  (`useTranscriptWidth`'s `bindScroller`), after the pane width is published. */
  onScrollerElement?: (el: HTMLDivElement | null) => void
  children: React.ReactNode
}) {
  usePaneWidthProperty(scrollerRef)
  useSlideAnchor(scrollerRef)
  useLayoutEffect(() => {
    if (!onScrollerElement) return
    onScrollerElement(scrollerRef.current)
    return () => onScrollerElement(null)
  }, [scrollerRef, onScrollerElement])
  return (
    <div
      ref={scrollerRef}
      // -1 so the bar can hand focus here on unmount without adding a tab stop.
      tabIndex={-1}
      // stable theming hook 'chat-container' — see website/docs/theming-contract.md
      className="chat-container"
      style={{
        // Host geometry merges FIRST so the shell's own tokens below always
        // win: the scroll contract (overflow axes, anchoring, containment,
        // gutter, and the flex-fill that makes the scroller consume its column
        // — every current host mounts it in a flex column) is this component's
        // whole reason to exist, and a consumer
        // overriding e.g. overflowX would silently reinstate the horizontal
        // scrollbar bug documented below. Hosts may only ADD properties the
        // shell does not claim (like the fade-band clearance padding).
        ...scrollerStyle,
        flex: 1,
        overflowY: 'auto',
        // overflow-x must be pinned, not left to default `visible`: with
        // overflowY `auto`, CSS forces the `visible` axis to compute to
        // `auto`, so one over-wide child (a long path, a wide code block,
        // a widget) gives the whole list a draggable horizontal scrollbar
        // above the composer. The conversation never pans sideways —
        // wide children scroll within themselves.
        overflowX: 'hidden',
        // Reserve a stable scrollbar gutter so the 6px scrollbar always
        // occupies the same right-edge column the title overlay is inset
        // from — keeps the thumb visible and grabbable at the top instead
        // of hidden behind the header.
        scrollbarGutter: 'stable',
        // Native scroll anchoring: when items above the viewport
        // resize (e.g. widget iframes loading async), the browser
        // adjusts scrollTop to keep the user's content stable.
        // This is more precise than item-level anchoring because
        // it works at the DOM-element granularity.
        overflowAnchor: 'auto',
        // Keep wheel/touch momentum inside the message list. Without
        // this, a delta that arrives at the top or bottom edge chains
        // to the nearest scrollable ancestor — the document, which
        // `body{overflow-y:auto}` leaves scrollable — and drags the
        // whole app shell by however many pixels of slack exist
        // (a browser-extension node parked past the shell is enough).
        overscrollBehavior: 'contain',
      } as React.CSSProperties}
      aria-label={i18nT('pages.chatPage.chat_messages')}
      // DELIBERATELY NOT a live region. A live region announces the subtree
      // that changed under it, and the rows under this element are
      // virtualized: VirtualTranscript drops every unmounted row (`if
      // (!vi.mounted) return null`), so ordinary scrolling inserts and removes
      // real DOM here. To a screen reader those insertions are
      // indistinguishable from a new message, so `aria-live` on this element
      // re-announced rows the reader had already heard every time the window
      // moved, and re-announced a streaming row on each flush. `aria-relevant`
      // cannot separate the two cases, because both are additions. New
      // messages are announced by the one stable live region below, which
      // windowing never remounts; the label survives for the focus handoff
      // that lands on this element.
      onScroll={onScroll}
    >
      {/* The transcript's ONLY live region. Kept outside `children` so the
          virtualizer can never unmount and remount it — a remount would
          re-announce text already spoken. `aria-atomic` so a host swapping one
          settled message for the next reads as one utterance rather than a
          diff of the two. */}
      <TranscriptLiveRegion announcement={announcement ?? ''} />
      {/* Header spacer */}
      {headerSpacer && <div className="h-16" />}
      {aboveRows}
      {/* Top sentinel: drives upward window expansion via virtualizer's IO. */}
      <div ref={virt.topSentinelRef} aria-hidden style={{ height: 1 }} />
      {/* top-16 matches the h-16 header spacer above, so the spinner clears the
          overlay header instead of sitting under it.
          overflow-anchor:none so appearing/vanishing here cannot become the
          browser's scroll anchor and jump the list mid-fetch. */}
      {loadingOlder && spinnerNearTop !== false && (
        /* ABSOLUTE overlay, not sticky: a sticky element still owns flow
           space, so mounting/unmounting it on every loadingOlder flip
           inserted/removed its own ~32px above the content — measured on the
           momentum rig as ±32px content twitches for a reader parked at the
           top, once per landing. An absolute box has zero layout footprint;
           the transcript never moves. The badge keeps its own background so
           the glyph stays legible over transcript text it now overlaps.
           `spinnerNearTop` lets the page hide it once the reader has scrolled
           away from the top, where an overlay pinned to the header would
           otherwise float over unrelated content. */
        <div className="absolute top-16 inset-x-0 z-[1] flex justify-center py-2 pointer-events-none" data-testid="older-messages-loading" role="status" aria-label={i18nT('pages.chatPage.loading_earlier_messages')} style={{ overflowAnchor: 'none' }}>
          <span className="rounded-full px-2 py-1" style={{ background: 'var(--bg)' }}>
            <Loader size={16} className="animate-spin text-muted" />
          </span>
        </div>
      )}
      {/* Top spacer — reserves the height of all items above the mounted
          window so the scrollbar stays accurate while only the window
          renders real DOM (keeps fast scroll cheap — O(window) nodes).
          overflow-anchor:none so the browser anchors on real content,
          not on this spacer (which resizes as the window moves).
          `vc-spacer-skeleton` paints placeholder bars at the transcript's own
          column width: an unmounted region used to read as a blank void,
          which looks like content that vanished rather than content not yet
          drawn.
          Its height is rounded to a whole pixel. The measure farm re-prices
          unmounted rows above a reader who is sitting still, and
          Chromium's scroll anchoring moves scrollTop only by whole pixels, so
          a fractional change would leave the text shifted by the remainder,
          each line snapping to its own pixel row. The bottom spacer needs no
          rounding: a change below the reader moves nothing on screen. */}
      <div aria-hidden className="vc-spacer-skeleton mx-auto w-full" style={{ height: Math.round(virt.offsetBefore), maxWidth: 'var(--mc-content-width, 900px)', overflowAnchor: 'none' }} />
      {children}
      {/* Bottom spacer — reserves the height of all items below the
          mounted window. overflow-anchor:none (see top spacer). */}
      <div aria-hidden className="vc-spacer-skeleton mx-auto w-full" style={{ height: virt.offsetAfter, maxWidth: 'var(--mc-content-width, 900px)', overflowAnchor: 'none' }} />
      {/* Bottom sentinel: drives downward window expansion when in jump mode. */}
      <div ref={virt.bottomSentinelRef} aria-hidden style={{ height: 1 }} />
      {/* Trailing chrome, in one block so the virtualizer can OBSERVE it: the
          footer that mounts here when a reply goes quiet grows the content
          under a bottom-pinned reader with no row resize and no viewport
          change to announce it. A plain block wrapper, no class of its own,
          so the slot content keeps its width and the theming contract. */}
      <div ref={virt.trailingRef} data-vc-trailing="">
        {belowRows}
      </div>
    </div>
  )
}

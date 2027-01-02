// Measurement and height-cache orchestration for the chat virtualizer.
//
// Owns the per-scope HeightIndex (the single read surface for row heights --
// see HeightIndex.ts), the geometry the hook renders from it, and every writer
// of a measurement: the ResizeObserver's per-entry pass, the row ref seed, and
// the background measure farm. WHEN a written measurement becomes geometry is
// decided by geometryScheduling.ts; which rows' measurements are retired or
// renamed by a list change is planned by the shift capture
// (shiftCompensation.ts, via planHeightRetirement) and drained here.

import { useCallback, useLayoutEffect, useMemo, useRef, useSyncExternalStore, type MutableRefObject, type RefObject } from 'react'
import { isRailSettling } from '../useRailWidth'
import { inPlaceDeltaAbove, resizedInPlaceBelow } from './inPlaceResize'
import { HeightIndex } from './HeightIndex'
import { boundWidthFamilyFor } from '../../utils/widthFamilyGc'
import { SCROLL_SETTLE_MS, repriceAboveFoldDelta } from './FollowController'
import type { WindowRange } from './WindowCalculator'
import { composerExplainsViewportChange } from '../../utils/composerResize'
import type { ShiftCapture } from './shiftCompensation'
import type { GeometrySync, StreamingGrace } from './geometryScheduling'
import type { UseVirtualChatOptions } from './types'
import type { FollowState } from './followPolicy'

type Ref<V> = MutableRefObject<V>

/** How far from the mounted window the measure farm reaches, in viewport
 *  heights: history above (an estimate error there lands as a jump when the
 *  reader scrolls up into it) and a short run below. See farmInReach. */
export const FARM_REACH_ABOVE_SCREENS = 40
export const FARM_REACH_BELOW_SCREENS = 4

/** How long messages that landed at a row's end go on changing its height: the
 *  ease of a code block that fits itself to its content (320ms), and some room. */
const TAIL_SETTLE_MS = 400

/** Border-box height at sub-pixel precision, quantized to quarter-pixels.
 *
 * `offsetHeight` ROUNDS to an integer, but real rows are fractional whenever
 * content scales to width (an image at 342px width and a 696:204 ratio is
 * 100.24px tall). Each row then contributes up to half a pixel of signed
 * error to the offset tree, and over a long list the accumulated drift (tens
 * of px across ~100 rows) cashes out at window boundaries as a few-pixel
 * hiccup — invisible on engines with native scroll anchoring, visible on iOS
 * Safari. The rect height carries the fraction; quarter-pixel quantization
 * (finer than any real DPR grid) keeps float noise from tripping the strict
 * height-change comparisons into churn. jsdom reports all-zero rects, so a
 * degenerate rect falls back to offsetHeight — test doubles that mock
 * offsetHeight keep working unchanged.
 */
function measureBorderBoxHeight(el: HTMLElement): number {
  return measureBorderBox(el).height
}

/** The height above plus the row's viewport top, from ONE rect read (a seed
 *  needs both, and a second read of the same node is a cost the row-ref path
 *  does not need to pay). `top` is null when the node cannot answer. */
function measureBorderBox(el: HTMLElement): { height: number; top: number | null } {
  if (typeof el.getBoundingClientRect === 'function') {
    const r = el.getBoundingClientRect()
    const height = r.height > 0 ? Math.round(r.height * 4) / 4 : el.offsetHeight
    return { height, top: r.top }
  }
  return { height: el.offsetHeight, top: null }
}

/** Whether `height` is what `box` was laid out at. A row can draw nothing (a reply
 *  without visible text, a turn of hidden steps): its box then has a width and no
 *  height, and its 0 is a measurement like any other. A 0 without a width is a box
 *  that was not laid out, under a hidden ancestor or in a DOM without layout, and
 *  says nothing about the row. */
const isLaidOut = (height: number, box: HTMLElement | null): boolean => height > 0 || (box !== null && box.offsetWidth > 0)

/** The height owner and announced version the committed spacers were rendered
 *  from: what the DOM shows, which the tree can have moved past. */
export interface PaintedHeights {
  owner: HeightIndex
  version: number
}

export interface HeightOwner {
  heightIndexRef: Ref<HeightIndex | null>
  heightIndex: HeightIndex
  getH: (index: number) => number
  /** The owner, re-synced for this render's row count and estimate. */
  offsetIndex: HeightIndex
  /** The owner's announced geometry version (a subscribed value). */
  heightCommit: number
  totalHeight: number
  offsetBefore: number
  offsetAfter: number
  /** Persist pending measurements (the unmount teardown). */
  flushHeights: () => void
  /** What the last commit's spacers were rendered from (see PaintedHeights). */
  paintedHeightsRef: Ref<PaintedHeights | null>
}

export function useHeightOwner<T>(ctx: {
  sessionId: string
  heightScopeKey: string | undefined
  itemCount: number
  estimatedHeight: number
  itemsRef: Ref<T[]>
  getKeyRef: Ref<(item: T, index: number) => string>
  rowHeightModelRef?: Ref<UseVirtualChatOptions<T>['rowHeightModel']>
  windowRange: WindowRange
  /** The range of the last commit. */
  windowRangeRef: Ref<WindowRange>
  shift: Pick<ShiftCapture, 'renamedKeysRef' | 'retiredKeysRef'>
}): HeightOwner {
  const { sessionId, heightScopeKey, itemCount, estimatedHeight, itemsRef, getKeyRef, rowHeightModelRef, windowRange, windowRangeRef } = ctx
  const { renamedKeysRef, retiredKeysRef } = ctx.shift

  // ---- Height owner (single read surface for row heights) ----
  //
  // `HeightIndex` holds the persisted `HeightCache` AND the O(log N) prefix-sum
  // tree, and is the only thing this hook asks about heights. No owner
  // reads `HeightCache` directly -- see HeightIndex's own doc for why the read
  // surface is three methods (resolved height vs measurement-or-undefined, and
  // promoting vs not) rather than one.
  //
  // The hot paths (per-rAF scroll window recompute, offset/total spacers, the
  // 120ms streaming tick) would otherwise walk all N rows via the O(N) free
  // functions (getOffset / getTotalHeight / computeWindow), which dominates
  // scroll frames on 5000+ row transcripts. The tree is synced HERE on an
  // itemCount / estimate change so the offset memos have fresh data on the same
  // render, and additionally on height changes by `scheduleHeightSync` (the
  // 120ms tick). It is NOT synced on the per-rAF scroll path (a same-count sync
  // still O(N)-scans the prefix).
  //
  // ONE session guard, and ONE record of session identity. Previously the cache
  // and the tree each carried their own guard and both had to agree: switching to
  // a different session with the SAME item count changes neither itemCount nor
  // the getter's identity, so a guard on only one of them left the tree serving
  // the previous transcript's heights -- a transcript opening at the wrong scroll
  // position. Because the owner holds both, the tree cannot outlive its cache.
  //
  // The guard reads the session off the OWNER rather than a parallel ref beside
  // it. A second spelling of the same identity is the very pattern this change
  // exists to remove, and it could drift from the owner it describes; asking the
  // owner what session it holds cannot. `?.` covers the first render, where the
  // absent owner reads as "not this session" and constructs.
  // Height identity = session PLUS the caller's height scope (width bucket).
  // Measured heights are only valid for the width they were measured at: a
  // phone loading a desktop-measured cache treats every wrong height as a
  // "measurement", and the per-row corrections on mount read as continuous
  // jumping (and near the top, as runaway pagination). Scroll restore and
  // prepend detection stay keyed on the pure sessionId -- a resize must
  // re-scope heights without yanking the reader's position.
  const heightScope = heightScopeKey ?? sessionId
  const heightIndexRef = useRef<HeightIndex | null>(null)
  if (heightIndexRef.current?.sessionId !== heightScope) {
    heightIndexRef.current?.flush()
    // Seed the row count so the eviction cap is size-aware from the first
    // measurement: a session longer than the baseline floor must be allowed to
    // retain its oldest heights, or scrolling back to the top re-enters
    // all-estimate territory even on a revisit. `itemCount` is legitimately 0
    // here when a slot switch changes sessionId before the transcript loads;
    // HeightCache treats that as "unknown" and sizes the cap from the persisted
    // blob instead, so no measurements are discarded before the real count
    // arrives via setRowCount() below.
    heightIndexRef.current = new HeightIndex(heightScope, {
      rowCount: itemCount,
      estimate: estimatedHeight,
      // The prior is read once per scope; the features resolve late through
      // the same live refs as keyAt, so they price this render's items.
      model: rowHeightModelRef?.current
        ? {
            prior: rowHeightModelRef.current.prior,
            features: (i) => {
              const it = itemsRef.current[i]
              const m = rowHeightModelRef.current
              return it && m ? m.features(it, i) : null
            },
          }
        : undefined,
      // Late-bound on purpose: resolved at call time from the live refs, so a
      // steered bubble's rewritten `ts` cannot orphan its measurement.
      keyAt: (i) => {
        const it = itemsRef.current[i]
        return it ? getKeyRef.current(it, i) : null
      },
      // Bound this slot's per-width family on the FIRST persist of this width's
      // blob -- NOT here at construction. A brand-new width has no blob when its
      // HeightIndex is constructed (construction only loads; the write happens
      // later, when a measured row flushes), so binding at construction would
      // skip every fresh width a reader drags the pane through and only ever
      // fire on a remount or warm return to a width already written. The first
      // flush that creates the blob (absent -> present) is the one moment a new
      // width joins the family, so that is when the bound runs. It spares the
      // scope just written (the current width, and the warm return a reader
      // oscillates back to), reclaims only the least-recently-used OTHER widths,
      // operates only on persisted derived caches -- never this live owner, a
      // draft, or config -- and never caps the measurable width. No-op for a
      // scope with no `:w<bucket>` suffix (a caller that did not width-scope).
      onFirstPersist: () => boundWidthFamilyFor(heightScope),
    })
  } else {
    // Transcripts grow while mounted; keep the cap in step with the row count.
    heightIndexRef.current.setRowCount(itemCount)
    heightIndexRef.current.setEstimate(estimatedHeight)
  }
  const heightIndex = heightIndexRef.current

  // A transient row is MEASURED while it is mounted, and `getHeight` prices every
  // UNMEASURED row from the running MEAN of the measured ones — so a measurement
  // is never local to its own row. When the row then leaves the list its height
  // stays in the cache and goes on pricing the transcript, holding the height
  // credited above the reader at a value no live row justifies; a "thinking"
  // placeholder is a fraction of a real message tall, so everything above the
  // reader stays under-priced until the entry is evicted — and past a reload,
  // once the blob is persisted. Compensating the commit cannot reach that: the
  // reprice recurs on every later sync. Retire it instead, HERE — after the owner
  // exists — so the reprice lands in the SAME commit whose shift the splice
  // capture (useShiftCapture) already compensates. Retiring KEEPS the measurement itself (see
  // HeightCache.retire), which is what makes an optimistic removal the server
  // later refuses restorable rather than re-priced: regenerate and edit-resend
  // both snapshot, truncate, and replace the snapshot back on refusal.
  //
  // The tree is re-synced HERE rather than left to the `offsetIndex` memo below,
  // because that memo is keyed on `itemCount` and an equal-count SWAP moves none
  // of its dependencies: the memo body would not run, and the spacers this render
  // reads would keep prices the retirement just invalidated. A render-phase
  // `sync` is the same call the memo makes, at the same phase, so the geometry
  // read further down sees the corrected tree in this commit. On a commit that
  // DOES change the count the memo syncs too, which is idempotent -- a second
  // walk over the same heights.
  const renamedKeys = renamedKeysRef.current
  if (renamedKeys) {
    renamedKeysRef.current = null
    heightIndex.rename(renamedKeys)
    heightIndex.sync(itemCount)
  }
  const retiredKeys = retiredKeysRef.current
  if (retiredKeys) {
    retiredKeysRef.current = null
    heightIndex.retire(retiredKeys)
    heightIndex.sync(itemCount)
  }

  // ---- Height lookup ----
  // Kept as a stable getter because the O(N) free functions still take one.
  const getH = heightIndex.getHeight

  const offsetIndex = useMemo(() => {
    heightIndex.sync(itemCount)
    return heightIndex
    // `estimatedHeight` is an intentional invalidation key, not a value this body
    // reads: a changed estimate must re-sync so still-unmeasured rows pick up the
    // new placeholder height. eslint cannot see that because the estimate reaches
    // the tree through the owner (setEstimate above) rather than this closure.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [heightIndex, itemCount, estimatedHeight])
  // The memo mutates the shared tree in render, and the transcript arrives through
  // a deferred value, so React can sync the tree to a list it then throws away
  // while the next render reuses the memo. Re-sync to this render's count.
  // Another list under the same height scope (two lists of one chat share their
  // rows' heights) can hold as many rows as the last one, which moves none of the
  // memo's dependencies either: price the tree for the rows of the list on hand.
  const pricedListRef = useRef(sessionId)
  if (heightIndex.syncedCount() !== itemCount || pricedListRef.current !== sessionId) {
    pricedListRef.current = sessionId
    heightIndex.sync(itemCount)
  }
  // A row that leaves the drawn range gives its place to a spacer. The tree can still
  // hold an older height for it, because the sync waits while the reader moves: the
  // spacer has to be as tall as the row that it replaces.
  const drawn = windowRangeRef.current
  heightIndex.settleRows(drawn.start, Math.min(drawn.end, windowRange.start))
  heightIndex.settleRows(Math.max(drawn.start, windowRange.end), drawn.end)

  // NOTE: geometry invalidation is NOT a piece of state here. It lives on the
  // height owner, which announces a change in the same call that mutates the
  // tree -- see the `useSyncExternalStore` subscription further down, and
  // HeightIndex.syncAndAnnounce. A local counter used to serve this role, which
  // meant every writer had to remember to bump it: after a content SHRINK
  // (streaming finalize, widget settle, markdown reflow) a missed bump left
  // `totalHeight` stale-large and inflated `offsetAfter` into a phantom bottom
  // spacer (the "blank space at the bottom" bug, and the "flicker when the
  // scroll stops"), with nothing to catch it.
  // Geometry is READ, not memoized-and-invalidated. Subscribing to the owner is
  // what schedules a re-render when heights move; the three values below are then
  // read fresh during that render, so there is no invalidation token to list in a
  // dependency array and no way for one to go stale. `totalHeight()` is O(1) and
  // `offsetOf` is O(log N), so memoizing them was never buying much -- and what it
  // cost was a hand-maintained key that eslint could not see and review could not
  // check.
  const heightCommit = useSyncExternalStore(offsetIndex.subscribe, offsetIndex.getVersion)
  const totalHeight = offsetIndex.totalHeight()
  const offsetBefore = offsetIndex.offsetOf(windowRange.start)
  // Height of all items AFTER the window — used as the bottom spacer so the
  // scroll content keeps its full size while only the window renders real DOM.
  const offsetAfter = Math.max(0, totalHeight - offsetIndex.offsetOf(windowRange.end))

  const flushHeights = useCallback(() => {
    heightIndexRef.current?.flush()
  }, [])

  // Advanced in this owner's layout effect, which runs before every later
  // owner's effect in the same commit -- the scope reseed among them, which
  // announces a reprice -- so it names what the DOM shows rather than what the
  // tree has moved on to (see recomputeWindow's transient frame).
  const paintedHeightsRef = useRef<PaintedHeights | null>(null)
  useLayoutEffect(() => {
    paintedHeightsRef.current = { owner: heightIndex, version: heightCommit }
  })

  return {
    heightIndexRef,
    heightIndex,
    getH,
    offsetIndex,
    heightCommit,
    totalHeight,
    offsetBefore,
    offsetAfter,
    flushHeights,
    paintedHeightsRef,
  }
}

/** One ResizeObserver fire, classified: what resized and what it moved. */
export interface ResizeBatch {
  /** A mounted row changed height (not a first measurement). */
  genuineResize: boolean
  /** A row was measured for the first time. */
  firstMount: boolean
  /** The scroller's own box shrank for a reason other than the composer. */
  viewportResized: boolean
  /** A resized row is the tail, the streaming row, or the row in its post-stream grace. */
  tailRowResized: boolean
  /** The trailing-chrome wrapper (the host's `belowRows`) changed height: the
   *  working footer mounting under a quiet reply, a survey card, a tail spacer.
   *  Content below the last row, so growth there is tail growth for follow. */
  trailingChromeResized: boolean
  /** The caller-designated streaming row (or the row in its grace) resized. */
  streamingRowResized: boolean
  /** The scrollTop write, in px, that puts the reader's row back where this
   *  fire's reprices moved it from -- the RESIDUAL after whatever the engine's
   *  own scroll anchoring already absorbed (see the anchor pass in
   *  measureResizeEntries). Zero when nothing above the reader repriced, when
   *  no anchor row is known, or when the reader's own input has moved the
   *  viewport since the row was last seen. */
  aboveFoldReprice: number
}

/** The reader's row the last ResizeObserver fire measured, and where its write
 *  puts it. Owned by useRowMeasurement; the window recompute only reads it.
 *  `holdsBottom`: the fire credited the row's own re-wrap as a straddler's,
 *  keeping its bottom where the reader saw it. Until the next frame is read
 *  afresh, later fires keep that same edge (see the anchor pass).
 *  `carried`: kept through a scroll event's re-read (see noteRowTops), so it
 *  holds only while the width gate stays unsettled.
 *
 *  The window recompute keeps this row mounted. During a width transition a
 *  scroll's frame callback can run between a reflow and the fire that pays
 *  for it, so scrollTop still holds the reflow's displacement; mapped through
 *  it, the window drops the reader's row, and the next fire picks the row
 *  below as the reader's and misses whatever lay between them (probe,
 *  1400 -> 382 under load: row 31 unmounted, row 32 landed 33px low). */
export interface FiredAnchor { node: Element; wantedTop: number; holdsBottom: boolean; carried?: boolean }

export interface RowMeasurement {
  /** The ResizeObserver's per-entry pass: record measurements, classify the fire. */
  measureResizeEntries: (entries: ResizeObserverEntry[], el: HTMLDivElement) => ResizeBatch
  measureRef: (index: number) => (el: HTMLElement | null) => void
  farmIsMeasured: (index: number) => boolean
  farmRecord: (index: number, key: string, px: number) => boolean
  farmRowMounted: (index: number) => boolean
  farmInReach: (index: number) => boolean
  /** Seed the current owner from every mounted row's live height (gated). */
  reseedMounted: () => void
  /** Record where every mounted row sits in the viewport right now -- the
   *  positions the next fire's residual is measured against. Called from the
   *  scroll listener, so the record is the last frame the reader saw.
   *  `placed`: a restore just wrote the reader to their row, so this frame is
   *  read whatever it holds. The record is kept on purpose while the column
   *  changes width: kept through that write too, the next fire would undo it. */
  noteRowTops: (el: HTMLDivElement, placed?: boolean) => void
  /** The fire's own scrollTop write just moved every row up by `delta`:
   *  carry the record with it, without re-reading a frame that is still
   *  mid-delivery (see noteRowTops's doc). */
  shiftRowTops: (delta: number, missed?: number) => void
}

export function useRowMeasurement<T>(ctx: {
  itemsRef: Ref<T[]>
  getKeyRef: Ref<(item: T, index: number) => string>
  streamingIndexRef: Ref<number | undefined>
  eagerFirstMeasureRef: Ref<boolean>
  elIndexRef: Ref<Map<Element, number>>
  resizeObserverRef: Ref<ResizeObserver | null>
  trailingRef: RefObject<HTMLDivElement>
  heightIndexRef: Ref<HeightIndex | null>
  canMeasure?: () => boolean
  windowRangeRef: Ref<WindowRange>
  scrollerRef: RefObject<HTMLDivElement | null>
  grace: Pick<StreamingGrace, 'graceIndexRef'>
  sync: Pick<GeometrySync, 'scheduleHeightSync'>
  follow: Pick<FollowState, 'lastScrollClientHRef' | 'lastReaderScrollAtRef' | 'lastHardInputAtRef'>
  firedAnchorRef: Ref<FiredAnchor | null>
  /** A row's last and first message identities (`getStableId` / `getAltId`). */
  getStableIdRef?: Ref<((item: T, index: number) => string) | undefined>
  getAltIdRef?: Ref<((item: T, index: number) => string) | undefined>
}): RowMeasurement {
  const {
    itemsRef, getKeyRef, streamingIndexRef, eagerFirstMeasureRef, elIndexRef, resizeObserverRef,
    trailingRef, heightIndexRef, windowRangeRef, canMeasure, scrollerRef, getStableIdRef, getAltIdRef,
  } = ctx
  const { graceIndexRef } = ctx.grace
  const { scheduleHeightSync } = ctx.sync
  // During a debounced width transition the DOM has reflowed but the owner
  // still holds the old width. All writers must refuse that measurement.
  const canMeasureRef = useRef(canMeasure)
  canMeasureRef.current = canMeasure
  const measurementIndex = useCallback(() =>
    canMeasureRef.current?.() === false ? null : heightIndexRef.current, [heightIndexRef])

  // ---- Live height, per mounted node ----
  // The height the DOM last showed for a mounted row, whichever scope owns the
  // cache. Classifying a fire -- first mount vs resize, and the above-fold
  // delta the compensation adds to scrollTop -- needs the row's height at its
  // PREVIOUS fire, and the persisted cache cannot supply it during a width
  // transition: the gate refuses the write, so the cache keeps the old width's
  // height for the whole drag plus the settle debounce. Reading that refused
  // height would price every fire from the OLD width (100 -> 120 -> 140
  // credited 20 + 40 rather than 20 + 20, a repeated 140 credited 40 rather
  // than 0), each added straight to scrollTop; skipping classification would
  // leave the reader displaced by every re-wrap above them, since WebKit has
  // no native anchor to fall back on. Keyed by node, not index: it follows a
  // row across an index shift and dies with the element -- the ref callback
  // drops the entry when the node detaches, and a remounted row is a new node
  // with no history.
  const liveHeightRef = useRef<Map<Element, number>>(new Map())

  // ---- Last seen top, per mounted node ----
  // Where each mounted row sat in the viewport (relative to the scroller's
  // top) the last time this hook saw the frame: at its seed, after a fire's
  // own write, and at every scroll event. Paired with the live height above,
  // it is what lets a fire measure how far the reader's row ACTUALLY moved
  // rather than summing how far the batch's heights say it should have.
  //
  // The distinction is the engine's native scroll anchoring. Chromium adjusts
  // scrollTop for a reprice above the viewport DURING the layout that
  // reprices it -- before any ResizeObserver callback, before its own scroll
  // event -- so by the time the fire arrives the reader's row may already be
  // held and the rects read here already include that adjustment. Summing
  // the batch's growth and adding it to scrollTop then pays a second time for
  // what the engine already paid (probe: three rows +320 above the reader,
  // engine +960, hook +960 again), and classifying rows by their post-layout
  // rects reads a row native pushed under the fold as straddling (+320 more).
  // The residual against the row's last seen position is exact whatever the
  // engine did: nothing (WebKit), everything (Chromium holding this row), or
  // something else (Chromium holding a different row).
  //
  // Node-keyed like the height, and dropped with it when the node detaches.
  //
  // WHY THE RECORD IS NEVER STALE AGAINST THE READER'S OWN INPUT. The user's
  // scroll -- wheel, touch, key, scrollbar -- reaches the main thread's
  // scrollTop at the start of a rendering update, and its scroll event is
  // dispatched in that same update's scroll steps, BEFORE style, layout and
  // the ResizeObserver callbacks; every scroll event re-reads this record. So
  // by the time a fire reads rects, any user scroll those rects reflect has
  // already refreshed the record. What can change scrollTop between the
  // scroll steps and the fire is layout itself -- the engine's scroll
  // anchoring -- and that is exactly the part the residual must net out. An
  // earlier version guarded the fire with follow's hardware-input stamp
  // instead; a click or a key that scrolls nothing left the stamp newer than
  // the record forever and every later fire stood down (probe: click, wait
  // 2s, resize -- 1280px never paid), and a PageDown whose animation had not
  // yet moved scrollTop dropped the payment for a scroll that landed a frame
  // later. Neither input had moved the rows the record describes. A record
  // is invalid only when its row is gone (row identity: the node is no
  // longer mounted).
  //
  // Re-read at SCROLL EVENTS and seeds only, never at the end of a fire. A
  // scroll event is dispatched for the previous frame's position with layout
  // clean, so the rects read then are the frame the reader saw. A fire is
  // mid-frame: the observer delivers one layout's notifications over several
  // callbacks (the scroller's own box came alone, the rows an iteration
  // later, in the width probe), and every rect already shows the whole
  // reflow -- re-reading there would baseline the rows' fire on the reflowed
  // positions and measure no displacement at all (probe: the hook paid 0 of
  // 1280 with anchoring off). The fire's own write instead carries the record
  // along arithmetically (shiftRowTops), and the scroll event that write
  // raises re-reads everything a frame later.
  const liveTopRef = useRef<Map<Element, number>>(new Map())

  // ---- Last seen first and last message, per mounted node ----
  // An older page can land INTO a row: a turn whose opening message is still
  // unloaded takes the page's earlier messages at its head, keeping its key and
  // its last message. That growth moves everything the row already drew, which
  // the straddling rules cannot see when the row's top is inside the viewport
  // (the reader at the very top, where Chromium's native anchoring does not
  // act either). A changed first message with the same last one names that
  // case. The other end grows the same way: a turn that the foot of the list cuts
  // takes the messages of the page below it, and a running turn takes its next
  // step, with no row named as streaming. What the row already drew stays in place.
  // `tailGrewAt` is when that last happened (see TAIL_SETTLE_MS). Node-keyed and
  // dropped with the node, like the two records above.
  const rowIdsSeenRef = useRef<Map<Element, { lead: string; tail: string; tailGrewAt?: number }>>(new Map())
  const rowIdsOf = useCallback((it: T, index: number): { lead: string; tail: string } | null => {
    const tailFn = getStableIdRef?.current
    const leadFn = getAltIdRef?.current
    return tailFn && leadFn ? { lead: leadFn(it, index), tail: tailFn(it, index) } : null
  }, [getStableIdRef, getAltIdRef])

  // ---- Last seen height, per mounted node ----
  // The height each row had in the SAME frame its last seen top was read, so
  // the record names one layout. The live height above cannot stand in for it:
  // it advances at every fire, while the top advances at scroll events, and
  // a scroll event's rect read lays out whatever width the column has by then.
  // Under a column that changes width over several frames (a sidebar animating
  // out at the phone breakpoint) the top was read at one width and the live
  // height at another: a row last seen 3,800px above the fold with its
  // 116px-wide height of 5,700px reads as straddling the viewport, becomes the
  // reader's row, and its keep-the-bottom rule moves the transcript by the
  // whole difference. The reader's row and its own reprice are chosen from
  // this record; the live height still classifies the fire.
  const seenHeightRef = useRef<Map<Element, number>>(new Map())
  // The scroller width the record above was last made at: by a scroll
  // event's re-read or by a fire. A scroll event whose rect read lays out a
  // DIFFERENT width (the column moved on since the last fire classified it)
  // would record the re-wrapped frame, which the reader has not been held
  // through yet: the next fire would see no displacement and pay none, and
  // on WebKit, with no native anchoring, the whole re-wrap would reach the
  // reader. So that read keeps the earlier record, and the fire for the new
  // width measures the re-wrap from it.
  //
  // Except when the scroll is the reader's own gesture: opened by hardware
  // input, and continued by every scroll event within the settle window of the
  // one before (a fling's momentum arrives with no further input, so the input
  // stamp alone lapses mid-gesture). Their travel moved the rows by an amount
  // the frozen record cannot tell apart from the re-wrap, so the next fire
  // would pay it back and undo their scroll. That read re-records the frame,
  // as every scroll event does outside a transition: their position stands,
  // and the re-wrap that landed in the same frame is left to the engine (as it
  // is on any reader scroll). The follow policy's own scroll clock cannot be
  // reused here: it is stamped by every scroll the hook did not write, the
  // engine's anchoring included, and by this very event before this runs.
  const recordWidthRef = useRef<number | null>(null)
  /** The last scroll event that belonged to a reader gesture (see above). */
  const gestureScrollAtRef = useRef(Number.NEGATIVE_INFINITY)
  // Shared with the window recompute, which keeps this row mounted (see
  // FiredAnchor).
  const { firedAnchorRef } = ctx
  const { lastScrollClientHRef, lastReaderScrollAtRef, lastHardInputAtRef } = ctx.follow
  const noteRowTops = useCallback((el: HTMLDivElement, placed = false) => {
    if (typeof el.getBoundingClientRect !== 'function') return
    const now = performance.now()
    const readerGesture = !placed && (
      now - lastHardInputAtRef.current <= SCROLL_SETTLE_MS ||
      now - gestureScrollAtRef.current <= SCROLL_SETTLE_MS)
    if (readerGesture) gestureScrollAtRef.current = now
    const afresh = readerGesture || placed
    if (recordWidthRef.current !== null && el.clientWidth !== recordWidthRef.current && !afresh) return
    const foldTop = el.getBoundingClientRect().top
    const tops = liveTopRef.current
    const heights = seenHeightRef.current
    const live = liveHeightRef.current
    const fired = firedAnchorRef.current
    // Likewise a frame where a row at or above the reader's row (the fired
    // row, else the first on record reaching below the fold) shows a height
    // the observer has not delivered: a commit between frames re-wrapped it,
    // and recorded, the coming fire would pay nothing. A row below the reader
    // moves nothing they see, and a row that grows by appending (the streaming
    // reply, undelivered in most frames) is credited nothing by the fire:
    // freezing for either would hand a jump's travel to the fire.
    const firedRow = fired && tops.has(fired.node) ? fired.node : null
    const boxes = [...elIndexRef.current].sort((a, b) => a[1] - b[1])
      .map(([node, idx]) => [node, measureBorderBox(node as HTMLElement), idx] as const)
    if (!afresh) {
      for (const [node, box, idx] of boxes) {
        const delivered = live.get(node)
        const appends = (idx === streamingIndexRef.current || idx === graceIndexRef.current) && !isRailSettling()
        if (!appends && delivered !== undefined && box.height !== delivered && isLaidOut(box.height, node as HTMLElement)) return
        const top = tops.get(node)
        const height = heights.get(node) ?? delivered
        if (firedRow ? node === firedRow : top !== undefined && height && top + height > 0) break
      }
    }
    recordWidthRef.current = el.clientWidth
    for (const [node, box] of boxes) {
      if (box.top !== null) tops.set(node, box.top - foldTop)
      if (isLaidOut(box.height, node as HTMLElement)) heights.set(node, box.height)
    }
    // A whole frame read afresh: the reader's row is chosen anew next fire.
    // Except a straddler held by its bottom while the width transition is
    // still unsettled, when the scroll is not the reader's: that is the
    // scroll event of the fire's own write. The write can bring the row's
    // top inside the fold (a shrink), so chosen anew the reader's row would
    // become the row above it, and the held row's next re-wrap would move
    // the content below it, what the reader was reading, by its whole change.
    // A scroll that took the row off screen (a jump no reader input caused)
    // has left it, so the reader's row is chosen anew then too.
    const firedTop = fired ? tops.get(fired.node) : undefined
    const firedHeight = fired ? heights.get(fired.node) : undefined
    const firedOnScreen = firedTop !== undefined && firedHeight !== undefined &&
      firedTop < el.clientHeight && firedTop + firedHeight > 0
    if (fired?.holdsBottom && !afresh && measurementIndex() === null && firedOnScreen) {
      fired.wantedTop = firedTop
      fired.carried = true
      return
    }
    firedAnchorRef.current = null
  }, [elIndexRef, firedAnchorRef, lastHardInputAtRef, measurementIndex, streamingIndexRef, graceIndexRef])
  const shiftRowTops = useCallback((delta: number, missed = 0) => {
    const tops = liveTopRef.current
    for (const [node, top] of tops) tops.set(node, top - delta)
    // The reader's row is the one the write was computed for, so its
    // position after it is known exactly (less what whole-pixel scrollTop
    // rounded away); the others are carried by the write alone and re-read
    // at the scroll event it raises.
    const fired = firedAnchorRef.current
    if (fired && tops.has(fired.node)) tops.set(fired.node, fired.wantedTop + missed)
  }, [firedAnchorRef])
  /** Last observed scroller clientHeight, so a viewport resize has a direction. */
  const viewportHeightRef = useRef(0)

  // ---- ResizeObserver: the per-entry pass ----
  // Feeds the height cache and classifies the fire; the observer's own callback
  // (observers.ts) then routes the result to the compensation, the rail-settle
  // deferral, the follow decision and the sync scheduling, in that order.
  const measureResizeEntries = useCallback((entries: ResizeObserverEntry[], el: HTMLDivElement): ResizeBatch => {
    let genuineResize = false
    let firstMount = false
    // True when a resized row is at the TAIL (last item, the streaming row,
    // or the row inside its post-stream grace) -- the only growth a
    // bottom-parked reader should be carried along by. See the assignment
    // below for why an arbitrary row's growth must not pin.
    let tailRowResized = false
    // True when one of the resized entries is the caller-designated
    // streaming row (see `streamingIndex` option / syncHeightsNow's doc).
    let streamingRowResized = false
    // True when the trailing-chrome wrapper resized. It holds no row, so it
    // feeds no height into the cache; it only tells follow that content grew
    // BELOW the tail. A footer mounting there is what a reader parked at the
    // bottom is waiting to see, and no engine carries anyone down to it (see
    // the observer in observers.ts).
    let trailingChromeResized = false
    // True when the SCROLLER's own box resized (the observer watches it
    // alongside the rows). Chrome around the transcript changes the viewport
    // height with no scroll event and no row resize — the composer autosizes
    // when a slot switch restores a long draft, attachment strips and
    // banners mount, the browser window resizes. A viewport SHRINK while
    // pinned leaves scrollTop at the old, now-too-small bottom target — the
    // view rests slightly above the latest message ("switching sessions
    // doesn't land at the bottom"). A GROW is clamped by the browser itself.
    // Routed through pinAuto, so the race-proof guard still applies:
    // with follow released (reading history, anchor restore in flight) a
    // viewport resize never moves the viewport.
    let viewportResized = false
    // What this fire owes the reader in scrollTop -- see the anchor pass after
    // the loop. Only an in-place note ABOVE the fold in the reader's own row
    // is credited by arithmetic here; everything else is measured.
    let aboveFoldReprice = 0
    const foldTop = el.getBoundingClientRect().top
    // THE READER'S ROW, chosen BEFORE this fire's heights land: of the rows
    // whose last seen box reached below the fold, the one seen highest. Its
    // own reprice in this batch (if any) is classified against its LAST SEEN
    // top by the straddling-row rules below, and after the loop its actual
    // displacement decides the write.
    const seenTops = liveTopRef.current
    // The height from the frame its top was read in (see seenHeightRef); a
    // node seeded at mount but not yet seen at a scroll falls back to its
    // live height, which its seed recorded in that same frame.
    const seenHeightOf = (node: Element) => seenHeightRef.current.get(node) ?? liveHeightRef.current.get(node)
    let anchor: { node: Element; prevTop: number; prevHeight: number; holdsBottom: boolean } | null = null
    // Until the next scroll event re-reads the frame, a fire that already
    // wrote keeps its reader's row: after that write only ITS position on
    // record is exact (shiftRowTops), so choosing afresh could pick a row
    // whose carried position is off by the layout pushes it did not see.
    // A carried hold ends with the transition: once the width settles, a row
    // that grows in place is not a re-wrap, and its top stays the reader's.
    if (firedAnchorRef.current?.carried && measurementIndex() !== null) firedAnchorRef.current = null
    const fired = firedAnchorRef.current
    if (fired && seenTops.has(fired.node) && elIndexRef.current.has(fired.node)) {
      // 0 when that fire left the row with nothing to draw: its position on
      // record is exact all the same.
      const prevHeight = seenHeightOf(fired.node)
      if (prevHeight !== undefined) {
        anchor = { node: fired.node, prevTop: seenTops.get(fired.node)!, prevHeight, holdsBottom: fired.holdsBottom }
      }
    }
    if (!anchor) {
      for (const [node, prevTop] of seenTops) {
        const prevHeight = seenHeightOf(node)
        if (prevHeight === undefined || prevHeight <= 0) continue
        if (prevTop + prevHeight <= 0 || prevTop >= el.clientHeight) continue
        if (!anchor || prevTop < anchor.prevTop) anchor = { node, prevTop, prevHeight, holdsBottom: false }
      }
    }
    // The reader's row's own credited change, per the straddling rules, and
    // the height it was laid out at in this fire.
    let anchorOwnReprice = 0
    let anchorNewHeight: number | undefined
    for (const entry of entries) {
      if (entry.target === el) {
        // Three cases, and the DIRECTION separates only the first from the other
        // two -- the CAUSE separates those.
        //
        // GROWTH (composer collapses, keyboard closes): a taller viewport LOWERS
        // the maximum scrollTop, so a bottom-flush reader is out of range and the
        // engine clamps them back to flush for free. A pin adds nothing there,
        // and for a reader parked above the bottom that same clamp is the yank --
        // which `resolveUserScrollStick` is told about via `viewportGrowth` so it
        // does not mistake the clamp for the reader coming back. Skipped here.
        //
        // SHRINK BY CHROME (a banner, an attachment strip, the queue band): a
        // shrink RAISES the maximum, and no engine ever pushes a reader DOWN, so
        // a flush follower is stranded above the new bottom with no native
        // mechanism that will ever move them (reported as a session not landing
        // at the end). This is the one case that REQUIRES a write, and it is
        // gated on `stick` so a reading user is never yanked.
        //
        // SHRINK BY THE COMPOSER (the reader's own typing taking the space):
        // identical geometry to the case above, so only the cause tells them
        // apart. Following it walks the transcript up by a line every few
        // characters -- the bounce reported from a real phone. Skipped.
        const prevCh = viewportHeightRef.current
        viewportHeightRef.current = el.clientHeight
        // A viewport change that lands while the reader is AT REST (no scroll
        // event of THEIRS within the settle window) has no clamp to attribute
        // and is not part of any gesture, so it must not surface as the next
        // reader scroll event's delta: re-baseline the scroll-event height
        // here. When a reader gesture IS in flight the baseline is left
        // alone, because the observer can run before the clamp's own scroll
        // event and that event needs to see the growth (see
        // lastScrollClientHRef in followPolicy.ts). "In flight" is judged on
        // BOTH reader clocks, the same way `noteHardInput` opens a gesture: the
        // input that starts a drag lands BEFORE its first scroll event, so on
        // the first frame of a gesture the scroll clock is still lapsed while
        // the input clock is fresh -- keyed on the scroll clock alone, the
        // growth of that first frame (Safari's collapse under the drag that
        // caused it) was folded away here before the nudge's scroll event
        // could see it. Our own pins do not count as a gesture -- a streaming
        // turn pins every few frames, and keyed on those this re-baseline
        // never ran for the whole turn, so a mid-turn growth was charged to
        // whatever gesture the reader made next.
        const now = performance.now()
        const readerAtRest =
          now - lastReaderScrollAtRef.current > SCROLL_SETTLE_MS &&
          now - lastHardInputAtRef.current > SCROLL_SETTLE_MS
        if (readerAtRest) {
          lastScrollClientHRef.current = el.clientHeight
        }
        if (prevCh > 0 && el.clientHeight > prevCh) continue
        if (composerExplainsViewportChange()) continue
        viewportResized = true
        continue
      }
      if (trailingRef.current !== null && entry.target === trailingRef.current) {
        trailingChromeResized = true
        continue
      }
      const idx = elIndexRef.current.get(entry.target)
      if (idx === undefined) continue
      const it = itemsRef.current[idx]
      if (!it) continue
      const ids = rowIdsOf(it, idx)
      const idsSeen = rowIdsSeenRef.current.get(entry.target)
      const tailGrewAt = ids && idsSeen && idsSeen.lead === ids.lead && idsSeen.tail !== ids.tail ? performance.now() : idsSeen?.tailGrewAt
      if (ids) rowIdsSeenRef.current.set(entry.target, { ...ids, tailGrewAt })
      const newH = measureBorderBoxHeight(entry.target as HTMLElement)
      // A hidden ancestor (display:none tab/panel) makes the observer report an
      // empty content box, which is not a row height. Writing it would poison
      // the cache, pricing the whole region at nothing until every row
      // remounts, and collapse offsetBefore into the blank-above symptom. The
      // measureRef seed path applies the same floor; skipping loses nothing
      // because re-showing the ancestor fires the observer again with the
      // real size.
      if (!isLaidOut(newH, entry.target as HTMLElement)) continue
      // What the DOM showed for this node at its last fire, then this one:
      // read whether or not the scope may be written.
      const live = liveHeightRef.current
      const prevLive = live.get(entry.target)
      live.set(entry.target, newH)
      // Resolved at call time, never captured: a callback that closed over the
      // owner would keep writing into the PREVIOUS session's heights after a
      // slot switch -- the same wrong-transcript class this owner exists to
      // close, reintroduced through a stale closure. Null while the width
      // transition is unsettled: the cache keeps the old width's height, and
      // ONLY the write below stands down for it.
      const hi = measurementIndex()
      // readMeasured (promoting): this row is mounted, so the read is genuine
      // access. `undefined` MUST stay reachable here -- the branch below tells
      // a first mount apart from a genuine resize by exactly that, so a
      // resolved height would classify every scroll-driven mount as a resize.
      const prevCached = hi?.readMeasured(idx)
      if (hi && prevCached !== newH) hi.setMeasured(idx, newH)
      // Classify against what the DOM showed last; a node with no live height
      // (its seed measured 0 under a hidden ancestor) falls back to the owner's
      // measurement.
      const prevH = prevLive ?? prevCached
      if (prevH !== newH) {
        // First-mount (prev undefined) happens during scroll-driven window
        // expansion; re-pinning then would interrupt the user's scroll. Only
        // genuine resizes (streaming growth, widget load) drive the pin —
        // EXCEPT while actively following (see below).
        if (prevH !== undefined) {
          genuineResize = true
          // Correcting a reprice ABOVE the reader belongs HERE, in the fire
          // that knows the row and both heights -- not in the index-keyed
          // effect, which cannot run until the debounced sync lands and so
          // leaves the reader displaced for that whole window (measured: one
          // 108 CSS px step, undone ~100ms later).
          // Only the READER'S row is classified: a row above it is measured
          // by how far it actually pushed the reader (the pass after the
          // loop), and a row below it moves nothing the reader sees. The
          // rules for the reader's own row are the recorded straddler rules,
          // applied to where it was LAST SEEN -- its post-layout rect already
          // carries this batch's displacement and any native adjustment.
          if (anchor && entry.target === anchor.node) {
            anchorNewHeight = newH
            const inPlace = resizedInPlaceBelow(entry.target, foldTop)
            // An on-screen disclosure change is not compensated; a change noted
            // above the fold in the same row still is, by exactly its size.
            if (inPlace) aboveFoldReprice += inPlaceDeltaAbove(entry.target, foldTop)
            anchorOwnReprice = repriceAboveFoldDelta({
              // A straddler held by its bottom in an earlier fire of this
              // transition stays held by it: that write can bring its top
              // inside the fold (a shrink), and re-classified from there the
              // row would be held by its top instead, moving the content
              // below it -- what the reader was reading -- by the next
              // re-wrap. So it is classified from just above the fold.
              rowTop: foldTop + (anchor.holdsBottom ? Math.min(anchor.prevTop, -1) : anchor.prevTop),
              // Against the height of the frame its top was seen in: the live
              // height can be from a layout that top was never read at.
              prevHeight: anchor.prevHeight,
              newHeight: newH,
              foldTop,
              // The streaming row (and the row in its post-stream settle grace)
              // grows by APPENDING at its bottom. Same identity the immediate
              // sync below keys on; a straddling row growing this way moves
              // nothing above the fold, so the predicate must not compensate
              // it (#10810 -- the "pushed up while reading the middle" drift).
              //
              // EXCEPT during the rail's collapse animation: for those ~150ms
              // the content column's width changes every frame and the row
              // RE-WRAPS, so its height change is a reprice distributed over
              // the whole row -- including the part above the fold -- not an
              // append. Keep the straddling-row compensation for that window
              // (WebKit has no native anchor to fall back on); the per-token
              // drift it re-admits is bounded by RAIL_SETTLE_MS.
              //
              // A disclosure the reader toggled on screen (see inPlaceResize)
              // changes the row below the fold only, the same geometry as an
              // append: compensating it would scroll the page by its height.
              //
              // So does a row that took messages at its end (see rowIdsSeenRef).
              // A SHRINK at that moment is a fold of its earlier steps, not an append.
              appendsAtBottom:
                ((idx === streamingIndexRef.current || idx === graceIndexRef.current) && !isRailSettling())
                || inPlace
                || (newH > anchor.prevHeight && tailGrewAt !== undefined && performance.now() - tailGrewAt <= TAIL_SETTLE_MS),
              growsAtHead: !!ids && !!idsSeen && idsSeen.tail === ids.tail && idsSeen.lead !== ids.lead,
            })
          }
          // Which row grew decides whether growth is FOLLOWABLE. Streaming
          // and widget-load growth happens at the TAIL, where following it
          // keeps a bottom-parked reader at the bottom. A disclosure the
          // user just opened mid-transcript ("Worked through N steps", a
          // tool's error output) grows an OLDER row by hundreds to thousands
          // of px, and a bottom pin then shoves the content they opened up
          // past the viewport top -- once per RO fire as the revealed lines
          // render, which is the bounce. A boolean OR across entries cannot
          // tell these apart, so keep the identity.
          if (
            idx >= itemsRef.current.length - 1 ||
            idx === streamingIndexRef.current ||
            idx === graceIndexRef.current
          ) {
            tailRowResized = true
          }
          // Immediate (non-debounced) sync for the actively-streaming row OR
          // the row still inside its post-stream settle grace. The
          // grace is a FIXED window from stream completion and is deliberately
          // NOT re-armed here: re-arming per resize would let an oscillating
          // auto-height widget in a just-ended message keep the row immediate
          // forever, defeating the debounce's render-storm protection.
          if (idx === streamingIndexRef.current || idx === graceIndexRef.current) {
            streamingRowResized = true
          }
        }
        // A row that drew nothing until this fire comes into the list in it, so
        // a followed reader is carried past it as past a row that mounts.
        if (!prevH) firstMount = true
      }
    }
    // THE RESIDUAL. Where the reader's row should be after this fire is its
    // last seen top, moved by whatever its own reprice is credited (a
    // re-wrapped straddler keeps its BOTTOM, so its top moves up by its
    // growth; an appending or in-place one keeps its top). Where it IS is its
    // rect now, after layout and after any native adjustment. The difference
    // is the one write that holds the reader, however the engine split the
    // work: on an engine with no scroll anchoring it equals the batch's whole
    // growth above the reader plus the row's own credit -- the arithmetic
    // this replaces -- and on Chromium it is only what native left undone.
    //
    // Only a row that is no longer mounted stands this down (see the record's
    // doc for why the reader's own input cannot make the record stale).
    if (anchor && genuineResize && elIndexRef.current.has(anchor.node)) {
      const nowTop = anchor.node.getBoundingClientRect().top - foldTop
      const wantedTop = anchor.prevTop - anchorOwnReprice
      aboveFoldReprice += nowTop - wantedTop
      firedAnchorRef.current = {
        node: anchor.node, wantedTop, holdsBottom: anchor.holdsBottom || anchorOwnReprice !== 0,
        carried: fired?.carried === true && fired.node === anchor.node,
      }
      // The reader's row is re-recorded from this frame, top and height
      // together (see seenHeightRef): where it is now, at the height it has
      // now. A write then carries it to `wantedTop` (shiftRowTops); a fire
      // that writes nothing (the residual is under half a pixel, or follow or
      // a slide anchor owns the position) leaves it where it is. Keeping the
      // old top beside the new height read a straddler that re-wrapped
      // without a write as displaced by its whole change on the next fire.
      liveTopRef.current.set(anchor.node, nowTop)
      if (anchorNewHeight !== undefined) seenHeightRef.current.set(anchor.node, anchorNewHeight)
    }
    // This fire classified the layout at the scroller's current width.
    recordWidthRef.current = el.clientWidth
    return { genuineResize, firstMount, viewportResized, tailRowResized, trailingChromeResized, streamingRowResized, aboveFoldReprice }
  }, [elIndexRef, firedAnchorRef, itemsRef, measurementIndex, streamingIndexRef, graceIndexRef, trailingRef, lastScrollClientHRef, lastReaderScrollAtRef, lastHardInputAtRef, rowIdsOf])

  // ---- measureRef: per-item ref callback (memoized per index) ----
  //
  // Returning a STABLE function identity for a given index is critical. React
  // only re-invokes a ref callback when its identity changes (or the element
  // mounts/unmounts). The naive `(index) => (el) => …` minted a fresh closure
  // on every render, so React detached (called with null) and reattached every
  // mounted row each render — and each reattach runs unobserve()+observe() on
  // the shared ResizeObserver. The chat re-renders on every streaming chunk,
  // so that fired synchronous RO churn for all mounted rows each frame, a
  // measurable source of scroll jank. Caching the callback by index means a
  // row that stays mounted keeps the same ref and React never re-invokes it;
  // observe/unobserve then happen only on genuine mount/unmount. Indices are
  // positional and reused across sessions, so the cache stays bounded by the
  // max item count and the closures read live state through refs.
  const measureRefCacheRef = useRef<Map<number, (el: HTMLElement | null) => void>>(new Map())
  const measureRef = useCallback((index: number) => {
    const cache = measureRefCacheRef.current
    const existing = cache.get(index)
    if (existing) return existing
    const fn = (el: HTMLElement | null) => {
      const ro = resizeObserverRef.current
      for (const [oldEl, oldIdx] of elIndexRef.current.entries()) {
        if (oldIdx === index && oldEl !== el) {
          elIndexRef.current.delete(oldEl)
          // The node's live height and top go with it: a remount is a new
          // node, and a re-keyed row is re-seeded below in this same commit.
          liveHeightRef.current.delete(oldEl)
          liveTopRef.current.delete(oldEl)
          seenHeightRef.current.delete(oldEl)
          rowIdsSeenRef.current.delete(oldEl)
          ro?.unobserve(oldEl)
        }
      }
      if (el) {
        elIndexRef.current.set(el, index)
        ro?.observe(el)
        // Seed the cache with the current height so the next render has a real
        // height for placeholders. A changed value must also reach the tree:
        // this seed is the SECOND cache writer (besides the RO)
        // and the RO won't re-fire for a value we just seeded, so without this
        // the geometry keeps a stale height and leaves a phantom spacer.
        const it = itemsRef.current[index]
        if (it) {
          const ids = rowIdsOf(it, index)
          if (ids) rowIdsSeenRef.current.set(el, ids)
          const box = measureBorderBox(el)
          const h = box.height
          const laidOut = isLaidOut(h, el)
          // Recorded even while the gate refuses the cache write below, so the
          // observer's first fire on this node is classified against the height
          // shown at mount rather than as a first mount.
          if (laidOut) liveHeightRef.current.set(el, h)
          // Its position too, so a row that mounts and then reprices before
          // any scroll or fire has a last seen top to measure against. A
          // scroller that cannot answer leaves the row anchorless until the
          // first scroll event.
          const sc = scrollerRef.current
          if (box.top !== null && sc && typeof sc.getBoundingClientRect === 'function') {
            liveTopRef.current.set(el, box.top - sc.getBoundingClientRect().top)
            if (laidOut) seenHeightRef.current.set(el, h)
          }
          // Owner resolved at call time, not captured -- see the ResizeObserver
          // callback above for why a closed-over owner is a wrong-session write.
          const hi = measurementIndex()
          if (hi && laidOut && hi.readMeasured(index) !== h) {
            hi.setMeasured(index, h)
            // Eager (per the option): this branch fires at most once per row
            // (the guard above skips re-attaches whose height is already
            // cached), so it cannot be the render storm the debounce guards
            // against. Under a scroll-driven mounting streak the debounced
            // path starves — each seed resets the timer — leaving the offset
            // tree frozen at estimates for the whole gesture; see the option
            // doc on UseVirtualChatOptions.eagerFirstMeasure. Default (chat)
            // keeps the debounce so the upward-anchor compensation's commit
            // ordering is untouched.
            scheduleHeightSync(eagerFirstMeasureRef.current)
          }
        }
      }
    }
    cache.set(index, fn)
    return fn
  }, [scheduleHeightSync, resizeObserverRef, elIndexRef, itemsRef, measurementIndex, eagerFirstMeasureRef, scrollerRef, rowIdsOf])

  // A scope switch does not remount stable row refs, and the observer may have
  // already reported their new size while the old scope was still active (and
  // was refused above). Seed the new owner from live DOM; never copy the
  // refused measurements across scopes.
  const reseedMounted = useCallback(() => {
    const hi = measurementIndex()
    if (!hi) return
    for (const [node, index] of elIndexRef.current) {
      const height = measureBorderBoxHeight(node as HTMLElement)
      if (hi.peekMeasured(index) !== height && isLaidOut(height, node as HTMLElement)) hi.setMeasured(index, height)
    }
    // Immediate, not debounced: this runs in the swap commit's layout phase,
    // where the DOM shows the cold owner's flat-estimate spacer with the reader's
    // rows displaced under it. Announcing now schedules the reseeded prices in
    // the same layout phase, and the height-sync consumer pays the swap in that
    // re-render from the anchor TRIGGER 7 captured against the last committed
    // frame (shiftCompensation.ts); the Chromium probe sampled no frame showing
    // the cold spacer. Debounced, that frame is shown for the 120ms window, and
    // every window recompute inside it maps scrollTop through a tree whose
    // mounted rows are still estimates. A one-shot per scope change, so it is
    // not the render storm the debounce protects against.
    scheduleHeightSync(true)
  }, [measurementIndex, elIndexRef, scheduleHeightSync])

  // ---- Measure-farm API ----
  // Background off-screen measurement writes real heights for rows the
  // reader has not reached yet, so estimate territory shrinks to zero in
  // idle time instead of being corrected under the reader's finger.
  //
  // `farmRecord` revalidates identity at write time: a page landing can
  // shift indices between the farm picking a target and its measurement
  // committing, and an index-keyed write would then price the WRONG row.
  // The stale write is dropped (returns false) — the row stays unmeasured
  // and a later sweep picks it up under its new index.
  const farmIsMeasured = useCallback((index: number): boolean => {
    return heightIndexRef.current?.peekMeasured(index) !== undefined
  }, [heightIndexRef])
  // MOUNTED rows belong to the ResizeObserver, exclusively. The farm
  // renders a row in its DEFAULT disclosure state, which can differ from
  // the live row's by thousands of px (a collapsed tool group); letting
  // both write the same cache slot made them overwrite each other through
  // the remount cycle their own announcements caused -- the bottom rig
  // recorded a persistent ±2666px oscillation against a parked reader.
  const farmRowMounted = useCallback((index: number): boolean => {
    const r = windowRangeRef.current
    return index >= r.start && index < r.end
  }, [windowRangeRef])
  // Rows near enough to the reader for the farm to measure: a few screens of
  // history above the mounted window (where an estimate error lands as a jump
  // on the way up) and a short run below. The rest of a long transcript is
  // measured when the reader comes near it, so an opened 3000-row session
  // does not keep a core busy for minutes rendering rows nobody reaches.
  const farmInReach = useCallback((index: number): boolean => {
    const hi = heightIndexRef.current
    const sc = scrollerRef.current
    if (!hi || !sc) return true
    const r = windowRangeRef.current
    const view = Math.max(sc.clientHeight, 1)
    if (index < r.start) return hi.offsetOf(r.start) - hi.offsetOf(index + 1) <= FARM_REACH_ABOVE_SCREENS * view
    if (index >= r.end) return hi.offsetOf(index) - hi.offsetOf(r.end) <= FARM_REACH_BELOW_SCREENS * view
    return true
  }, [heightIndexRef, scrollerRef, windowRangeRef])
  const farmRecord = useCallback((index: number, key: string, px: number): boolean => {
    if (!isLaidOut(px, scrollerRef.current)) return false
    // A row that mounted between pick and measure is the RO's now: drop
    // the farm's reading (see farmRowMounted).
    const r = windowRangeRef.current
    if (index >= r.start && index < r.end) return false
    const it = itemsRef.current[index]
    if (!it || getKeyRef.current(it, index) !== key) return false
    const hi = measurementIndex()
    if (!hi) return false
    if (hi.readMeasured(index) !== px) {
      hi.setMeasured(index, px)
      // Debounced, never eager: farm writes are background geometry — the
      // anchor-compensated debounced sync is exactly the safe landing path.
      scheduleHeightSync(false)
    }
    return true
  }, [scheduleHeightSync, scrollerRef, windowRangeRef, itemsRef, getKeyRef, measurementIndex])

  return { measureResizeEntries, measureRef, farmIsMeasured, farmRecord, farmRowMounted, farmInReach, reseedMounted, noteRowTops, shiftRowTops }
}

/** Reseed mounted rows when the height scope or its measurement gate changes.
 *
 * Called by the facade after the reading-position restore, so the slot-entry
 * placement and every compensation of the commit have already run: this only
 * writes measurements and announces them (the anchor-compensated sync, in this
 * commit's layout phase rather than debounced -- see reseedMounted), never a
 * scroll position. */
export function useMeasurementScopeReseed(ctx: {
  heightIndex: HeightIndex
  canMeasure: (() => boolean) | undefined
  measurement: Pick<RowMeasurement, 'reseedMounted'>
}): void {
  const { heightIndex, canMeasure } = ctx
  const { reseedMounted } = ctx.measurement
  useLayoutEffect(() => {
    if (!canMeasure) return
    reseedMounted()
  }, [heightIndex, canMeasure, reseedMounted])
}

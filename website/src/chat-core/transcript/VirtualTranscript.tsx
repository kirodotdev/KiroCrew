/**
 * VirtualTranscript — the virtualized transcript unit every chat surface can
 * mount (chat-core P5-e): `useVirtualChat` over grouped `DisplayItem`s, the
 * shared scroller skeleton (`TranscriptScrollShell`), ChatPage's row-identity
 * rules (`rowKeys`), and the earlier-history paging bar, behind one component
 * with an imperative handle.
 *
 * What the host still owns: the rows themselves (`renderRow` — ChatMessageList
 * supplies the shared renderer), the data (what `items` holds, how much history
 * is loaded, how "load earlier" widens it), and the chrome around the scroller
 * (edge fades, the jump-to-bottom pill, footers via `belowRows`). What the host
 * no longer owns: the scroll container, stick-to-bottom follow, and the DOM
 * cost of a long transcript — only the viewport window (plus overscan) is
 * mounted, so a 3000-row thread costs the same DOM as a 30-row one.
 *
 * The main chat page still wires `useVirtualChat` inline; this component now
 * carries the surface that migration needs (the level-triggered older-history
 * walk via `onTopReached`/`prefetchStartIndex`, and `getFollow`/
 * `farmIsMeasured`/`restoreGate` on the handle), so it is the same recipe with
 * the page's private state removed.
 */
import React, {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
} from 'react'
import { useVirtualChat } from '../../hooks/virtualizer/useVirtualChat'
import EarlierMessagesBar from '../../pages/chat/EarlierMessagesBar'
import { useEarlierHistoryWalk } from './useEarlierHistoryWalk'
import TranscriptScrollShell, { useTranscriptWidth } from '../../pages/chat/TranscriptScrollShell'
import type { DisplayItem } from '../../pages/chat/types'
import { anchorAltIdFor, stableAnchorIdFor, uniqueRowKeys, virtualKeyFor } from './rowKeys'
import { useStableMessageKey } from './useStableMessageKey'

/** The host's earlier-history paging state, rendered as the bar above the rows.
 *
 *  Supplying it also arms the automatic walk (`useEarlierHistoryWalk`): a
 *  reader who climbs to the top gets the next page without pressing the bar,
 *  under the main page's gates. The bar stays as the visible affordance, the
 *  control for a scroll method the walk cannot see, and the retry on failure. */
export interface TranscriptEarlierPaging {
  /** Older rows exist beyond what `items` holds; the bar renders only when true. */
  hasMore: boolean
  loading: boolean
  failed: boolean
  onLoad: () => void
  /** Offer the failure's ask-the-agent hand-off (default on). Off for a host
   *  whose unsaved composer draft the hand-off's navigation would discard. */
  handOff?: boolean
  /** A loading sign the bar draws beside its button (`EarlierMessagesBar`). */
  spinner?: React.ReactNode
}

/** Imperative surface hosts use for bottom pins and virtualized row steering. */
export interface VirtualTranscriptHandle {
  scrollToBottom: (behavior?: ScrollBehavior) => void
  /** Ensure a row is mounted without scrolling; `unionOnly` preserves a far window. */
  mountIndex: (index: number, opts?: { unionOnly?: boolean }) => boolean
  /** Estimate a row's scroller-coordinate top while it is unmounted. */
  estimateRowTop: (index: number) => number | null
  /** Current stick-to-bottom state, read imperatively by host scroll effects
   *  that must not force a render (the main page mirrors it into a ref to gate
   *  its older-history walk). */
  getFollow: () => boolean
  /** Whether the measure farm has recorded a real height for a row, so a host
   *  gate can wait for measurement instead of trusting an estimate. */
  farmIsMeasured: (index: number) => boolean
  /** True while an anchored entry is still waiting for its row to hydrate: the
   *  host covers the transcript with a skeleton for exactly this window (see
   *  `useVirtualChat`'s own `restoreGate`). */
  restoreGate: boolean
  /** Count a reader gesture the host forwarded to the transcript from outside
   *  the scroller (the pinned prompt card's wheel or touch move) as real input
   *  for the `earlier` walk, which otherwise trusts only input on the scroller.
   *  Optional because test doubles of this handle leave it out. */
  noteReaderInput?: () => void
}

export interface VirtualTranscriptProps {
  /** Grouped display rows in display order (the list `ChatMessageList` computes). */
  items: readonly DisplayItem[]
  /** Chronological index of each row in `items`, when the display order is not
   *  chronological (`orderTurnsNewestFirst`'s `chrono`). Row keys read it. */
  rowChrono?: readonly number[]
  /** Renders one row's content; the component supplies the measured wrapper. */
  renderRow: (item: DisplayItem, index: number) => React.ReactNode
  /** Partitions the persisted height cache and scroll anchor. Prefix it per
   *  host (`pane:`, `side:`, `embed:`) so a split pane and the main page never
   *  restore each other's anchor for the same slot. */
  sessionId: string
  /** A turn is producing output: gates the automatic bottom pin. */
  running?: boolean
  /** Index of the row receiving live growth, so its height changes apply
   *  immediately instead of through the debounced sync. */
  streamingIndex?: number
  /** Pin to the bottom on appends (chat contract). Default true. */
  followOutput?: boolean
  /** Where the list opens with no saved anchor. Default 'bottom'. */
  initialPlacement?: 'top' | 'bottom'
  /** Share the scroll container with a host hook that reads it (usePinnedPrompt). */
  scrollerRef?: React.MutableRefObject<HTMLDivElement | null>
  /** Host scroll listener, composed after the virtualizer's own. */
  onScroll?: () => void
  /** Fires when the rendered at-bottom state flips (drives a jump pill). */
  onAtBottomChange?: (atBottom: boolean) => void
  /** Host padding and geometry merged onto the scroller. */
  scrollerStyle?: React.CSSProperties
  /** Content above the rows (empty states, hydrate errors). The paging bar
   *  from `earlier` renders first. */
  aboveRows?: React.ReactNode
  /** Content below the rows (footers, working indicators). */
  belowRows?: React.ReactNode
  earlier?: TranscriptEarlierPaging
  /** Level-triggered older-history walk: fires while the reader is parked near
   *  the top with more history to load. An alternative to the `earlier` model
   *  for a host (the main page) that drives its own walk and bar rather than
   *  taking this component's — supply one model, not both. */
  onTopReached?: () => void
  /** Prefetch lead for the older-history walk (rows from the top at which to
   *  begin fetching). Only meaningful alongside `onTopReached`. */
  prefetchStartIndex?: number
  /** Rows to hide by `visibility` (a bubble the pinned banner stands in for). */
  isRowHidden?: (item: DisplayItem, index: number) => boolean
  /** Rows that stay mounted, out of sight, once the reader has had them on
   *  screen and scrolls away: an iframe whose state a remount would lose. */
  keepMounted?: (item: DisplayItem) => boolean
  /** The hidden row's action strip is still uncovered — on screen below the
   *  card standing in for the row's bubble. Written as the `folding` value of
   *  the row's `data-pinned-standin` marker — what index.css keys the row's
   *  re-shown action strip on. Not "the fold is in progress": the card reaches
   *  its clamp while the strip, hanging under the bubble, is still sliding under
   *  it, and the strip has to stay shown until it has. A sibling flag rather
   *  than a richer `isRowHidden` answer: at most one row is hidden, so this is a
   *  property of the pin, not of a row. */
  hiddenRowStripUncovered?: boolean
  /** Text for the shell's one live region; see TranscriptScrollShell's
   *  `announcement`. The host decides when to speak (useTranscriptAnnouncement). */
  announcement?: string
  /** Which end of the list is live. 'top' is the top-down chat layout: the
   *  host passes rows newest block first, the virtualizer follows scrollTop 0,
   *  and the `earlier` bar renders after the rows, where history is. Default
   *  'bottom'. */
  followEdge?: 'bottom' | 'top'
}

/** Virtualizer tuning shared with the main chat page. */
const ESTIMATED_ROW_HEIGHT = 100
const OVERSCAN = 6

/** A `keepMounted` row off the window has no box: the spacer holds its height,
 *  and nothing that measures rows or reads their geometry may find it. */
const OFF_WINDOW_ROW = {
  ref: undefined, 'data-display-index': undefined, style: { visibility: 'hidden', height: 0, overflow: 'hidden' },
} as const

const VirtualTranscript = forwardRef<VirtualTranscriptHandle, VirtualTranscriptProps>(
  function VirtualTranscript({
    items,
    rowChrono,
    renderRow,
    sessionId,
    running,
    streamingIndex,
    followOutput,
    initialPlacement,
    scrollerRef: externalScrollerRef,
    onScroll,
    onAtBottomChange,
    scrollerStyle,
    aboveRows,
    belowRows,
    earlier,
    onTopReached,
    prefetchStartIndex,
    isRowHidden,
    keepMounted,
    hiddenRowStripUncovered,
    announcement,
    followEdge = 'bottom',
  }, ref) {
    const ownScrollerRef = useRef<HTMLDivElement | null>(null)
    const scrollerRef = externalScrollerRef ?? ownScrollerRef
    const msgKey = useStableMessageKey()
    const { widthBucket, canMeasure, bindScroller } = useTranscriptWidth()

    // Keys are computed list-wide (collision tie-break), then served per row.
    const rowKeys = useMemo(() => uniqueRowKeys(items, msgKey, undefined, rowChrono), [items, msgKey, rowChrono])
    const getKey = useCallback(
      (it: DisplayItem, i: number) => rowKeys[i] ?? virtualKeyFor(it, i, msgKey),
      [rowKeys, msgKey],
    )
    const getStableId = useCallback(
      (it: DisplayItem, i: number) => stableAnchorIdFor(it, i, msgKey),
      [msgKey],
    )
    const getAltId = useCallback(
      (it: DisplayItem, i: number) => anchorAltIdFor(it, i, msgKey),
      [msgKey],
    )

    // The `keepMounted` rows the window has held in this session, by key.
    const keptRef = useRef(new Set<string>())
    const isSticky = useCallback(
      (it: DisplayItem, i: number) => keptRef.current.has(rowKeys[i]) && keepMounted?.(it) === true,
      [rowKeys, keepMounted],
    )
    useLayoutEffect(() => () => keptRef.current.clear(), [sessionId])

    // Only the shipped host prefixes encode a raw slot after one colon.
    // Put that slot first for storageGc, retaining the host as a height-only
    // partition. The namespace separates a known host (pane:slot) from an
    // opaque caller with the reversed ID (slot:pane); removing it aliases
    // their height caches. Other caller IDs stay opaque; sessionId owns anchors.
    // A `:topdown` suffix (the top-down layout's own entry identity) gets a
    // distinct height partition because the positional height tree must not
    // survive reversing every row at equal count.
    const hostedSession = /^(pane|side|embed):([^:]+)(:topdown)?$/.exec(sessionId)
    const virt = useVirtualChat<DisplayItem>({
      items: items as DisplayItem[],
      getKey,
      getStableId,
      getAltId,
      sessionId,
      heightScopeKey: hostedSession
        ? `${hostedSession[2]}:tables1:${hostedSession[1]}${hostedSession[3] ?? ''}:w${widthBucket}`
        : `${sessionId}:tables1:w${widthBucket}`,
      canMeasure,
      estimatedHeight: ESTIMATED_ROW_HEIGHT,
      overscan: OVERSCAN,
      eagerFirstMeasure: true,
      externalScrollerRef: scrollerRef,
      streamingIndex,
      runActive: running,
      followOutput,
      initialPlacement,
      onTopReached,
      prefetchStartIndex,
      isSticky: keepMounted ? isSticky : undefined,
      // Omitted for the default so a bottom mount passes exactly what it did.
      ...(followEdge === 'top' ? { followEdge } : null),
    })
    useLayoutEffect(() => {
      if (keepMounted) for (const vi of virt.virtualItems) if (keepMounted(vi.data)) keptRef.current.add(vi.key)
    }, [virt.virtualItems, keepMounted])

    // The `earlier` model's automatic half: pages the host's onLoad in when the
    // reader climbs to the bar, so the bar is not one click per page. Reads the
    // virtualizer's follow and measurement state, which is why it lives here
    // and not in each host.
    const { noteReaderInput, loadEarlierByHand } = useEarlierHistoryWalk({
      scrollerRef,
      sessionId,
      earlier,
      getFollow: virt.getFollow,
      getMountedIndices: () => virt.virtualItems.filter(v => !v.offWindow).map(v => v.index),
      farmIsMeasured: virt.farmIsMeasured,
      itemCount: items.length,
      ...(followEdge === 'top' ? { historyAtBottom: true } : null),
    })

    // Two older-history models must not run on one mount: the `earlier` model's
    // walk and the level-triggered onTopReached walk would both fetch the
    // same older slice, racing two prepends into `items`. The prop docs say
    // "supply one model, not both"; warn a host that wired both, at author time.
    if (import.meta.env.DEV && onTopReached && earlier?.hasMore) {
      // eslint-disable-next-line no-console -- intentional dev-only author-time diagnostic
      console.warn(
        'VirtualTranscript: both older-history models are wired (onTopReached AND earlier.hasMore). '
        + 'Supply one, not both — they will double-fetch older history.',
      )
    }

    useImperativeHandle(ref, () => ({
      scrollToBottom: virt.scrollToBottom,
      mountIndex: virt.mountIndex,
      estimateRowTop: virt.estimateRowTop,
      getFollow: virt.getFollow,
      farmIsMeasured: virt.farmIsMeasured,
      restoreGate: virt.restoreGate,
      noteReaderInput,
    }), [
      virt.scrollToBottom,
      virt.mountIndex,
      virt.estimateRowTop,
      virt.getFollow,
      virt.farmIsMeasured,
      virt.restoreGate,
      noteReaderInput,
    ])

    const { isAtBottom } = virt
    useEffect(() => { onAtBottomChange?.(isAtBottom) }, [isAtBottom, onAtBottomChange])

    // The virtualizer listens on the element it owns; the shell's onScroll is
    // the host's slot (pinned-prompt tracking), so nothing here double-handles.
    const handleScroll = useCallback(() => { onScroll?.() }, [onScroll])

    const releaseFocusToScroller = useCallback(() => { scrollerRef.current?.focus() }, [scrollerRef])

    const earlierBar = earlier?.hasMore ? (
      <EarlierMessagesBar
        loading={earlier.loading}
        failed={earlier.failed}
        onLoad={loadEarlierByHand}
        onFocusRelease={releaseFocusToScroller}
        handOff={earlier.handOff}
        spinner={earlier.spinner}
      />
    ) : null
    const topDown = followEdge === 'top'

    return (
      <TranscriptScrollShell
        scrollerRef={scrollerRef}
        onScrollerElement={bindScroller}
        onScroll={handleScroll}
        virt={virt}
        // The bar carries its own busy state.
        headerSpacer={false}
        announcement={announcement}
        liveEdgeAtTop={topDown}
        scrollerStyle={scrollerStyle}
        aboveRows={<>
          {!topDown && earlierBar}
          {aboveRows}
        </>}
        belowRows={topDown ? <>{earlierBar}{belowRows}</> : belowRows}
      >
        {virt.virtualItems.map((vi) => {
          // Unmounted rows are the spacers' job; a placeholder here would be
          // a second copy of that height.
          if (!vi.mounted) return null
          const hidden = isRowHidden?.(vi.data, vi.index) === true
          // A plain block wrapper: it takes the row's own box (padding
          // included), so its rect IS the row's rect for the geometry that
          // reads `data-display-index`, and it adds no class of its own so the
          // theming contract on the inner row is untouched. `data-pinned-standin`
          // marks the hidden row for index.css, which re-shows the message's
          // action strip beneath the card standing in for its bubble — only
          // while the value is `folding`, i.e. while that strip is still uncovered.
          return (
            <div
              key={vi.key}
              ref={virt.measureRef(vi.index)}
              data-display-index={vi.index}
              // One display item is one turn (or one loose row): the image
              // viewer pages a reply's images together with its file cards
              // inside it (dispatchLightbox).
              data-image-turn=""
              data-pinned-standin={hidden ? (hiddenRowStripUncovered ? 'folding' : '') : undefined}
              style={hidden ? { visibility: 'hidden' } : undefined}
              {...(vi.offWindow ? OFF_WINDOW_ROW : undefined)}
            >
              {renderRow(vi.data, vi.index)}
            </div>
          )
        })}
      </TranscriptScrollShell>
    )
  },
)

export default VirtualTranscript

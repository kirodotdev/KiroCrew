import { memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { GraphTabShown } from './memoryPage/graphTabShown'
import { Maximize, Minimize, Network as NetworkIcon, RefreshCw } from 'lucide-react'
import type { Graph as CosmosGraph } from '@cosmos.gl/graph'
import { api } from '../../api/client'
import type { GraphBbox, GraphKind, GraphNodeRow } from '../../api/client/memory'
import { Btn, Card, CardTitle } from '../../components/ui'
import { InstantTip, keyboardFocused, useInstantTip } from '../../components/InstantTip'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { isIdPick, useJumpToMemories, type GraphBoxPick, type GraphIdPick, type GraphPick } from './memoryPage/memoryJump'
import { boxSelection, useMemoryCopy } from './memoryPage/MemoryCopyTo'
import { MANUAL_LIMIT } from './useMemoryRecordEdit'
import { MemoryGraphDetail, PANEL_PX } from './memoryPage/MemoryGraphDetail'
import { ConnectedMemories } from './memoryPage/ConnectedMemories'
import { GraphControls } from './memoryGraph/GraphControls'
import { noticeText } from './memoryGraph/noticeText'
import { useClosable } from './memoryGraph/useClosable'
import type { KindTab, SearchMode } from './memoryPage/memoryListView'
import { attachGraphGestures, type Box } from './memoryGraphGestures'
import {
  FETCH_MARGIN, LABEL_PX, MOTION_MS, MAX_LABELS, LINK_BUDGET, TOPIC_LINE_HEIGHT, labelGrid, topicLinePx, topicLinesFor, topicOrder, canvasLabel, memoryLines, contains, dotPxAt, drawnLinks, fitBox, linkAlpha, linkLevel, linkRule, linksInView, viewInk, hubLinkAlpha, topicLinks, withTopicLinks, labelBudget, zoomFromFit, nextInDirection, panBy, placeLabels, scanOnScreen, screenRectToBox, drawnInBox, DRAW_MARGIN, drawnLabel,
  morphStart, toScreen, visibleBox, DOT_ALPHA, zoomAt, zoomTo, type Dir, type DrawnLink, type LabelCandidate, type PlacedLabel, type ScreenMark, type Size, type TopicAnchor, type View,
} from './memoryGraph/graphView'
import { NodeCache, neededTiles, sameBuild, type Tile } from './memoryGraph/nodeCache'
import { KIND_SHAPE, KIND_SIZE, readGraphColors, topicColors, type GraphColors } from './memoryGraph/graphColors'
import { silenceCosmosZoom } from './memoryGraph/cosmosZoom'
import { GraphLoading } from './memoryGraph/GraphLoading'
import { GraphAge } from './memoryGraph/GraphAge'
import { GraphViewControls } from './memoryGraph/GraphViewControls'
import { escapeOwnedElsewhere, imeKey, useGraphFullScreen } from './memoryGraph/useGraphFullScreen'
import { atFloor, floorK, floored, restingView, stretchK } from './memoryGraph/zoomFloor'
import { NO_DIM, SELECTION_DIM_SHARE, SelectionDim, type DimSink } from './memoryGraph/SelectionDim'
import { CLICKED_LINK, REST_LINK_WIDTH, STILL_PRESS_PX, connectedView, isClickedLink, mixInto, ownLinesFrom, searchKept, withClickedLinks, type ClickFocus } from './memoryGraph/clickFocus'
import { useClickFocus } from './memoryGraph/useClickFocus'
import { boxHoldsDot, checkReply, discBoxes, discsMoved, dotsInBox, openedIn, pictureRows, picturedMatches, placeOf, reach, readDetails, readDrawnDetails, type DiscBox, type OpenedMemory } from './memoryGraph/graphPicture'
import { __resetGraphPicturesForTests, useGraphPicture } from './memoryGraph/useGraphPicture'
import { ActivityRunner, LINK_BOW, MEMORY_ACTIVITY_EVENT, queueDraw, type ActivityFrame } from './memoryGraph/graphActivityRunner'
import { LinkGrowth } from './memoryGraph/linkGrow'
import { useForgetDerived } from './memoryGraph/useForgetDerived'
import { useGoneCheck } from './memoryGraph/useGoneCheck'
import { useNewPicture } from './memoryGraph/useNewPicture'
import { liveMark } from './memoryGraph/liveMarks'
import { GraphLabel, GraphLabels } from './memoryGraph/GraphLabels'
import { GraphBoxStatus } from './memoryGraph/GraphOverlay'
import { GraphNotices, NOTICES_MIN_PX, Over } from './memoryGraph/GraphNotices'
import { MIN_CANVAS, canvasFloor, SEARCH_DEBOUNCE_MS, DENSE_LABELS, KEEP_TOPIC_PX, KEEP_RANK, SETTLE_MS, SWAP_MS, MORPH_MS, MOTION_GRACE_MS, REFRESH_RANK, HOLD_MAX_MS, FETCH_LANES, DETAIL_ROWS, DETAIL_MARGIN, CONTROLS_BOX, SELECT_HINT_BOX, ZOOM_STEP, LINK_NEAR_PX, LINK_FAR_PX, LINK_TRACE, COSMOS_SPACE, SELECT_GIVE_UP_MS } from './memoryGraph/graphTabConfig'
import { easeOut, lerp, litFrom, litLinkAlpha, litTopic, type Fade, type LitMatch, type Lit } from './memoryGraph/graphLight'
import { SEARCH_DIM_MS } from './memoryGraph/graphSearchLight'
import { apiErrorCode } from '../../api/apiError'

// Bundle shape, not runtime: cosmos.gl's d3 modules sit in the `vendor-d3`
// chunk, which stays a lazy chunk of its own only while a page reaches it
// through `import('d3')`, as this tab did before cosmos.gl. Without this edge
// the bundler folds that chunk into the shared ones and re-cuts unrelated
// chunks: the first load grew 52.6 KB and Excalidraw's font chunk merged into
// `prod` (check-bundle-size.mjs on an analyze build, 2026-11-26).
export const loadD3 = () => import('d3')

export { MOTION_MS, MORPH_MS, MOTION_GRACE_MS, SEARCH_DEBOUNCE_MS }

const TAB_KIND: Record<Exclude<KindTab, 'all'>, GraphKind> = { fact: 'fact', directive: 'lesson', episode: 'episode' }
/** A topic's name size, the same for every topic: 13 px on a phone-wide canvas, 15 wider. */
const topicPx = (width: number) => (width < 600 ? 13 : 15)

/** The memories handed to the canvas, in the order cosmos.gl indexes them. */
type Shown = { items: GraphNodeRow[] }

/** cosmos.gl with this repo's patch (scripts/cosmos-graph-activity.mjs). */
type PatchedGraph = CosmosGraph & { setLinkColorsNow: (colors: Float32Array) => boolean }

/** A memory's dot size for the view: smallest with the whole store in view. */
const dotPx = (view: View, size: Size, bounds: GraphBbox | undefined) => dotPxAt(zoomFromFit(view, size, bounds))

/** Forget every picture this page holds: each test starts from an empty tab. */
export const dropKeptTiles = () => { __resetGraphPicturesForTests() }

/** The graph of one store: `store` names a bot's memory; empty is Global memory.
 *  Memoized: the page around it re-renders on its own polls, and re-rendering
 *  this tab then cost a pan or zoom a 250 ms frame on a phone. */
export default memo(MemoryGraphTab)

function MemoryGraphTab({ store = '' }: { store?: string }) {
  const languageGeneration = useLanguageGeneration()
  const wrapRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLDivElement>(null)
  const cosmosRef = useRef<CosmosGraph | null>(null)
  /** cosmos.gl carries this repo's shader patch: false in the dev pre-bundle, which skips it. */
  const patchedRef = useRef(false)
  const originRef = useRef<{ ox: number; oy: number } | null>(null)
  const viewRef = useRef<View>({ cx: 0, cy: 0, k: 1 })
  /** The camera last handed to the canvas, and the camera of the canvas's last draw
   *  (copied at kcAfterDraw): the names stand on the picture the canvas shows. */
  const handedViewRef = useRef<View | null>(null)
  const drawnViewRef = useRef<View | null>(null)
  const sizeRef = useRef<Size>({ width: 800, height: MIN_CANVAS })
  const shownRef = useRef<Shown>({ items: [] })
  /** The marks' places before the store was read again, kept until the view's new tiles are in. */
  const holdRef = useRef<{ at: number; from: Map<string, readonly [number, number]> } | null>(null)
  /** The layout revision of the marks on screen: the last one while a re-read is held. */
  const drawnLayoutRef = useRef<string | undefined>(undefined)
  /** The overview's links between neighbouring topics (topicLinks). */
  const topicLinksRef = useRef<DrawnLink[]>([])
  // Filled from the store's picture (useGraphPicture) on mount and on each swap.
  const cacheRef = useRef(new NodeCache())
  const colorsRef = useRef<GraphColors | null>(null)
  const hoveredRef = useRef<number | null>(null)
  /** A hover a stored copy held back before its first check answered: taken once it answers. */
  const heldHoverRef = useRef<(() => void) | null>(null)
  /** The shown set cosmos.gl last picked a point against: at a press, and at each new
   *  hover. Its click passes that pick's index, so a set that changes between the
   *  press and the click must not be read with it. */
  const pickedShownRef = useRef<Shown | null>(null)
  const reduced = useReducedMotion()
  /** The light a memory read spreads (graphActivityRunner). */
  const activityRef = useRef<ActivityRunner | null>(null)
  /** Whether the canvas is on screen at all (scrolled to, its tab shown). */
  const onScreenRef = useRef(true)
  /** The layout box and zoom of the last node pick, including picks that keep every node. */
  const drawnBoxRef = useRef<{ box: GraphBbox; k: number } | null>(null)
  const phone = useIsMobile()
  // A touch screen gets thumb-sized controls (GraphViewControls).
  const touch = useIsTouchDevice()
  const touchRef = useRef(touch)
  touchRef.current = touch
  /** Whether the last pointer on the canvas was a finger (a touch laptop has both). */
  const touchInputRef = useRef(false)
  const reducedRef = useRef(reduced)
  reducedRef.current = reduced
  const jump = useJumpToMemories()
  /** The memory a tap or Enter opened, shown over the graph (MemoryGraphDetail). */
  const [opened, setOpened] = useState<(Pick<GraphNodeRow, 'id' | 'ref' | 'record' | 'cluster' | 'label'> & { at?: string }) | null>(null)
  /** The controls' box, which a phone's small card for the opened memory covers; and whether it does now. */
  const [peekHost, setPeekHost] = useState<HTMLDivElement | null>(null)
  const [peeking, setPeeking] = useState(false)
  /** The opened memory's focus on the canvas (clickFocus), set with `opened`; null while none is open. */
  const clickRef = useRef<ClickFocus | null>(null)
  /** Its lines growing out of it on the open (linkGrow); the patched line shader reads it each draw. */
  const [growth] = useState(() => new LinkGrowth(() => { const g = cosmosRef.current; if (g) queueDraw(g) }, () => motionRef.current.running))
  /** The memory whose card opened at a tap and waits for the tap's read: set with that
   *  card, cleared once the card shown is any other (closed, replaced, or its record in).
   *  A late answer opens only a card still waiting, so one the person closed stays closed. */
  const waitingTap = useRef<string | null>(null)
  useEffect(() => { if (!opened || opened.ref || opened.id !== waitingTap.current) waitingTap.current = null }, [opened])
  /** The opened detail's edit box is open: its typed text outlives a drop, a new build or a gone memory. */
  const editingRef = useRef(false)
  /** The one way a page event closes the opened detail: when `drops` says so, and never
   *  while its edit box is open (saving then meets the gone memory's own error). Only a
   *  person's close and Escape close it directly. */
  const dropOpened = useCallback((drops: (o: NonNullable<typeof opened>) => boolean) => {
    setOpened(o => (o && !editingRef.current && drops(o) ? null : o))
  }, [])
  /** A drop kept the opened detail; the fresh picture decides (see the effect below). */
  const keptThroughDrop = useRef(false)
  /** The one element the opened detail is drawn into (one portal, so it never remounts). */
  const [detailHost] = useState(() => document.createElement('div'))
  /** Puts `detailHost` where the current state's layout keeps the detail. */
  const anchorDetail = useCallback((el: HTMLDivElement | null) => { if (el && detailHost.parentNode !== el) el.appendChild(detailHost) }, [detailHost])

  const [height, setHeight] = useState(MIN_CANVAS)
  const [kind, setKind] = useState<KindTab>('all')
  const kinds = useMemo(() => (kind === 'all' ? undefined : [TAB_KIND[kind]]), [kind])
  const kindsRef = useRef(kinds)
  kindsRef.current = kinds
  const [searchInput, setSearchInput] = useState('')
  const [search, setSearch] = useState('')
  const searchRef = useRef(search)
  searchRef.current = search
  /** Words or Meaning, as the Memories list reads its search box. */
  const [mode, setMode] = useState<SearchMode>('words')
  const modeRef = useRef(mode)
  modeRef.current = mode
  /** A search by meaning the server refused: the embedding model is not ready. */
  const [meaningUnavailable, setMeaningUnavailable] = useState<unknown>(null)
  /** What a search lit, and how many memories that is. */
  const [lit, setLit] = useState<{ set: Lit; total: number; matches: LitMatch[] } | null>(null)
  const litRef = useRef(lit)
  litRef.current = lit
  /** The lighting on the canvas: fading from one lit set (or none) to the next. */
  const fadeRef = useRef<Fade>({ from: null, to: null, t: 1 })
  const [box, setBox] = useState<Box | null>(null)
  const [picked, setPicked] = useState<GraphPick | null>(null)
  const copy = useMemoryCopy(store)
  const boxPickRef = useRef(picked)
  boxPickRef.current = picked
  const [selectPending, setSelectPending] = useState(false)
  const [touchSelect, setTouchSelect] = useState(false) // The select switch: a drag (a mouse or one finger) draws a box where it would pan, until a lifted box holds a drawn memory.
  const [liftTook, setLiftTook] = useState(false) // The last box held a drawn memory when it was lifted: known before its count.
  const touchSelectRef = useRef(touchSelect), dimSink = useRef<DimSink>(NO_DIM)
  touchSelectRef.current = touchSelect
  const cancelGesture = useRef<(() => void) | null>(null)
  /** Bumped when a box count in flight no longer matches what is on screen. */
  const selectGen = useRef(0)
  /** The picture a box drag began on (its shifts and drawn layout): its box means that one. */
  const boxOn = useRef<{ shifts?: Float64Array; layout?: string } | null>(null)
  /** The disc boxes the standing selection (counted or being counted) and its dim stand for. */
  const dimBoxes = useRef<readonly DiscBox[] | null>(null)
  /** Marks held or moving between two pictures: a box drawn now would mean neither. */
  const marksMove = () => !!holdRef.current || motionRef.current.running
  /** The one check of a count's generation: nothing cleared or replaced the
   *  selection since the count was asked (`gen` was `selectGen` then). */
  const countIsCurrent = useCallback((gen: number) => gen === selectGen.current, [])
  /** The one writer of a count's answer: a stale answer does nothing and returns
   *  false; a current one ends the count and writes the selection. */
  const takeSelection = useCallback((gen: number, pick: GraphPick | null) => {
    if (!countIsCurrent(gen)) return false
    setSelectPending(false)
    setPicked(pick)
    return true
  }, [countIsCurrent])
  /** The one way to clear the selection: every gesture that clears or replaces it
   *  comes here, so a count asked before is dropped (`takeSelection`). */
  const clearSelection = useCallback(() => {
    cancelGesture.current?.()
    selectGen.current++
    setSelectPending(false); setPicked(null); setBox(null)
    dimBoxes.current = null
  }, [])
  /** Count a kept box again (a swap of the same build, a forget): the same box,
   *  its count read now. One that comes back empty clears the selection. */
  const recountBox = useCallback((kept: GraphBoxPick) => {
    const gen = ++selectGen.current
    const recount = () => {
      const stamp = picRef.current.forgetStamp()
      setSelectPending(true)
      void api.memoryGraphSelect(store, kept.boxes, kept.kinds, kept.q, kept.mode).then(r => {
        // Counted before a forget: the count may hold the memory; count again, writing nothing yet.
        if (picRef.current.startedBeforeForget(stamp)) { if (countIsCurrent(gen)) recount(); return }
        // The same rule as a fresh box: any placement of this build is the same box.
        const { rows: count, other } = checkReply(layoutRef.current, [r.layout], r.count)
        if (!takeSelection(gen, count && r.layout ? { ...kept, layout: r.layout, count } : null)) return
        if (count === null) { clearSelection(); liveFns.current.relayout(other) }
        // A failed recount keeps the kept box shown, with its notice.
      }, error => { if (countIsCurrent(gen)) { setSelectPending(false); setLiveError({ error, retry: () => recountRef.current(kept) }) } })
    }
    recount()
  }, [clearSelection, countIsCurrent, store, takeSelection])
  const recountRef = useRef(recountBox)
  recountRef.current = recountBox
  // Escape cancels a drag, a pending count or a selection through the shared stack.
  // Escape on a box being drawn also ends selection mode, whichever of the two layers
  // below was armed last, so the next drag pans.
  useEscapeLayer(picked !== null || box !== null || selectPending, e => { if (escapeOwnedElsewhere(e, fullRef.current)) return 'yield'; if (box) setTouchSelect(false); clearSelection() })
  // Escape turns the switch off and drops a box still being drawn, so its lift cannot replace the selection.
  useEscapeLayer(touchSelect, e => { if (escapeOwnedElsewhere(e, fullRef.current)) return 'yield'; cancelGesture.current?.(); setTouchSelect(false) })
  // Never "Counting selection…" for good: past SELECT_GIVE_UP_MS, the count it has.
  useEffect(() => {
    if (!selectPending) return
    const timer = window.setTimeout(() => setSelectPending(false), SELECT_GIVE_UP_MS)
    return () => window.clearTimeout(timer)
  }, [selectPending])
  // Escape closes an opened memory first; the graph behind it keeps its view.
  useEscapeLayer(opened !== null, e => { if (escapeOwnedElsewhere(e, fullRef.current)) return 'yield'; setOpened(null) })
  /** The names on the canvas live in their own layer (GraphLabels): placing them
   *  re-renders only that layer, not the whole tab, which cost a settle 100+ ms. */
  const labelsRef = useRef<PlacedLabel[]>([])
  const labelSink = useRef<(labels: PlacedLabel[]) => void>(() => {})
  /** The camera each name was placed under, and its element: between placements a
   *  name rides the live camera, so it stays on its cluster in the frame the marks move. */
  const labelViews = useRef(new WeakMap<PlacedLabel, View>())
  const labelEls = useRef(new Map<PlacedLabel, HTMLElement>())
  const drawnAt = useCallback((l: PlacedLabel) => {
    const from = labelViews.current.get(l)
    const at = from && drawnLabel(l.box, from, drawnViewRef.current ?? viewRef.current, sizeRef.current, l.at)
    return at ? { ...at, shown: !at.cut && labelsRef.current.includes(l) } : null
  }, [])
  const followLabel = useCallback((l: PlacedLabel, el: HTMLElement) => {
    // The name rides its point under the camera the marks were drawn with. One the move
    // cuts at the canvas edge fades out (the settle places it whole again), and one the
    // last placement dropped is hidden too; a press reads the same test (flyIntoTopicAt).
    const at = drawnAt(l)
    if (!at) return
    el.style.translate = `${at.d.x}px ${at.d.y}px`
    el.style.filter = at.shown ? '' : 'opacity(0)'
  }, [drawnAt])
  const trackLabel = useCallback((l: PlacedLabel, el: HTMLElement | null) => {
    if (!el) { labelEls.current.delete(l); return }
    labelEls.current.set(l, el); followLabel(l, el)
  }, [followLabel])
  const followLabels = useCallback(() => { for (const [l, el] of labelEls.current) followLabel(l, el) }, [followLabel])
  const setLabels = useCallback((next: PlacedLabel[]) => {
    if (next.length === 0 && labelsRef.current.length === 0) return
    // A name kept from the last placement keeps the camera it was placed under.
    for (const l of next) if (!labelViews.current.has(l)) labelViews.current.set(l, { ...viewRef.current })
    labelsRef.current = next; labelSink.current(next)
    for (const [l, el] of labelEls.current) if (!next.includes(l)) followLabel(l, el)
  }, [followLabel])
  /** A topic's name and how many memories it holds ("Deploy notes · 312 memories"),
   *  the count alone for a topic with no name: a dot's hover line and its opened memory show it. */
  const topicLine = useCallback((cluster: number) => {
    const c = clustersRef.current.find(x => x.id === cluster)
    if (!c) return null
    const count = i18nT('memoryPage.topic_memories', { count: c.count, formatted: fmtNumber(c.count) })
    // The server clears a topic's name after a forget in it: its count still says how big it is.
    return c.label ? `${c.label} · ${count}` : count
  }, [])
  /** Fly into the topic whose name is drawn under a press, if one is; true when it did. */
  /** Fly into a topic by its name's id (`c<id>`): a press on the name and Enter on it. */
  const flyIntoTopic = useCallback((id: string) => {
    const c = clustersRef.current.find(t => `c${t.id}` === id)
    if (!c) return false
    // Its disc as drawn: out to its farthest memory, past the server's radius when one lies there.
    const p = picRef.current.picture, at = p ? p.topics.findIndex(t => t.id === c.id) : -1
    const r = p && at >= 0 ? reach(p)[at] : c.r
    liveFns.current.flyTo(fitBox([c.x - r, c.y - r, c.x + r, c.y + r], sizeRef.current))
    return true
  }, [])
  const flyIntoTopicAt = useCallback((e: MouseEvent) => {
    const el = canvasRef.current
    if (!el) return false
    const r = el.getBoundingClientRect()
    const x = e.clientX - r.left - el.clientLeft, y = e.clientY - r.top - el.clientTop
    for (const l of labelsRef.current) {
      // Topic names are the centred labels; a memory's title is not.
      if (!l.centred) continue
      const drawn = drawnAt(l)
      if (!drawn?.shown) continue
      const bx = drawn.x, by = drawn.y
      if (x < bx || y < by || x > bx + l.box.width || y > by + l.box.height) continue
      if (flyIntoTopic(l.id)) return true
    }
    return false
  }, [drawnAt, flyIntoTopic])
  /** The topic names drawn on screen now, where each is drawn: keyboard targets. */
  const drawnTopics = useCallback(() => {
    const size = sizeRef.current, out: { id: string; at: { x: number; y: number } }[] = []
    for (const l of labelsRef.current) {
      if (!l.centred) continue
      const at = drawnAt(l)
      if (!at?.shown) continue
      const x = at.x + l.box.width / 2, y = at.y + l.box.height / 2
      if (x >= 0 && y >= 0 && x <= size.width && y <= size.height) out.push({ id: l.id, at: { x, y } })
    }
    return out
  }, [drawnAt])
  const [hover, setHover] = useState<PlacedLabel | null>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  const focusRef = useRef(focusId)
  focusRef.current = focusId
  const [tick, setTick] = useState(0)
  /** A node, search or box read that failed, with the step that tries it again. */
  const [liveError, setLiveError] = useState<{ error: unknown; retry: () => void; tiles?: true } | null>(null)
  /** The canvas could not load or start (no WebGL, a failed chunk). */
  const [canvasError, setCanvasError] = useState<unknown>(null)
  /** The notices column's height while it stands over an open panel on a narrow pane. */
  const [columnPx, setColumnPx] = useState(0)
  /** Bumped by Refresh, so the search runs again too. */
  const [reloads, setReloads] = useState(0)

  // The store's picture: drawn at once from what was stored, read again in the
  // background and swapped in whole (useGraphPicture). Nothing here reads dots
  // from the network; a view's titles and links are read for it (readDetails).
  // Coming back to the Graph tab counts as an open (the page keeps the tab mounted).
  const shownTab = useContext(GraphTabShown)
  const pic = useGraphPicture(store, { shown: shownTab })
  const picRef = useRef(pic)
  picRef.current = pic
  const overview = pic.overview
  const clusters = useMemo(() => overview?.clusters ?? [], [overview])
  const clustersRef = useRef(clusters)
  clustersRef.current = clusters
  const totals = overview?.totals ?? {}
  const total = (totals.episode || 0) + (totals.fact || 0) + (totals.lesson || 0)
  const selectedTotal = kinds ? kinds.reduce((n, k) => n + (totals[k] || 0), 0) : total
  const ready = overview?.status === 'ready' && total > 0
  const boundsRef = useRef(overview?.bounds)
  boundsRef.current = overview?.bounds
  const totalRef = useRef(selectedTotal)
  totalRef.current = selectedTotal
  /** The full build the drawn positions came from; a reply from another one means it moved. */
  const layoutRef = useRef(overview?.layout)
  /** The overview `revision` the cached nodes were read under; cleared to read them again. */
  const revisionRef = useRef(overview?.revision)
  /** A tile has arrived and can be drawn, read before the last store change or not. */
  const tileCached = useCallback((kindKey: string, t: Tile) => cacheRef.current.has(`${kindKey}|${t.key}`), [])
  /** A tile read failed: its notice shows only while a tile in view is missing. */
  const settleTileNotice = useCallback(() => {
    const visible = neededTiles(viewRef.current, sizeRef.current, kindsRef.current, boundsRef.current, totalRef.current, true)
    if (visible.tiles.every(t => tileCached(visible.kindKey, t))) setLiveError(e => (e?.tiles ? null : e))
  }, [tileCached])

  // ---- drawing -------------------------------------------------------------

  /** The position motion the current graph runs (a new build's morph):
   *  whether one runs, the draw, the change of the shown set and the names a re-read's
   *  morph took down (they wait for its end), the places it moves to and how long it
   *  takes, and its two timers. Set from cosmos.gl's onTransitionStart/End; reset with
   *  the graph (resetMotion). */
  const motionRef = useRef<{ running: boolean; waiting: boolean; refresh: 'camera' | 'tiles' | 'reset' | null; names: Set<string> | null; final: Float32Array | null; ms: number; deadline: number | null; release: number | null }>(
    { running: false, waiting: false, refresh: null, names: null, final: null, ms: 0, deadline: null, release: null })
  /** The canvas drew its first frame with dots: until then the card holds its
   *  wait (no age, Refresh or controls over an empty canvas). */
  const [drawn, setDrawn] = useState(false)
  // Full screen: the card covers the page area (useGraphFullScreen); only over a drawn graph.
  const fullRef = useRef<HTMLDivElement>(null)
  // A focused memory on the canvas is dropped by the canvas's own Escape first.
  const full = useGraphFullScreen(fullRef, ready, e => e.target === canvasRef.current && focusId !== null)
  // The full-screen button stays mounted, so focus stays on it; its hint closes whenever the card
  // moves (a press, Escape, a tab switch), so none is left where the button was.
  const fullTip = useInstantTip({ placement: 'below' })
  const hideFullTip = useRef(fullTip.hide)
  hideFullTip.current = fullTip.hide
  useEffect(() => { hideFullTip.current() }, [full.on])
  const fullName = full.on ? i18nT('components.mcpAppFrame.exit_full_screen') : i18nT('components.mcpAppFrame.full_screen')
  const [outOff, setOutOff] = useState(true) // At the fit view: zoom out is off.
  const firstDrawRef = useRef(false)
  useEffect(() => { performance.mark('memory-graph:mount') }, [])
  const resetMotion = useCallback(() => {
    const m = motionRef.current
    if (m.deadline !== null) clearTimeout(m.deadline)
    if (m.release !== null) clearTimeout(m.release)
    motionRef.current = { running: false, waiting: false, refresh: null, names: null, final: null, ms: 0, deadline: null, release: null }
  }, [])
  /**
   * Draw what the setters staged. cosmos.gl's render() starts the staged
   * transitions and so ends a running position motion where it is, which leaves
   * the memories part way, a clump at their topic's centre. During a motion the
   * draw waits for its end; the motion's frames keep drawing meanwhile.
   */
  const draw = useCallback(() => {
    const g = cosmosRef.current, motion = motionRef.current
    if (!g) return
    if (motion.running) { motion.waiting = true; return }
    motion.waiting = false
    g.render(0, 0)
  }, [])

  /** Push the view to cosmos.gl: its transform puts layout point (cx, cy) mid-screen. */
  const applyView = useCallback(() => {
    const g = cosmosRef.current, o = originRef.current
    if (!g || !o) return
    const { cx, cy, k } = viewRef.current, { width: w, height: h } = sizeRef.current
    handedViewRef.current = { cx, cy, k }
    g.setViewTransform({ k, x: w / 2 - k * cx + k * o.ox - (k * w) / 2, y: h / 2 + k * cy - k * o.oy - (k * h) / 2 })
    dimSink.current.place(viewRef.current, sizeRef.current)
  }, [])

  const measureRef = useRef<{ ctx: CanvasRenderingContext2D | null; family: string; widths: Map<string, number> } | null>(null)
  const widthOf = useCallback((t: string, px: number, bold = px > LABEL_PX) => {
    if (!measureRef.current) {
      const ctx = document.createElement('canvas').getContext('2d')
      // Measured in the labels' own font, read from the page like scrollPeek does.
      const cs = canvasRef.current ? getComputedStyle(canvasRef.current) : null
      measureRef.current = { ctx, family: cs?.fontFamily ?? 'sans-serif', widths: new Map() }
    }
    const { ctx, family, widths } = measureRef.current
    const key = `${px}|${bold ? 1 : 0}|${t}`
    let w = widths.get(key)
    if (w === undefined) {
      if (ctx) ctx.font = `${bold ? 600 : 400} ${px}px ${family}`
      w = Math.ceil(ctx ? ctx.measureText(t).width : t.length * px * 0.6) + 12; widths.set(key, w)
    }
    return w
  }, [])
  /** The memory each topic name stood on in the last placement (scanOnScreen), by topic. */
  const topicAnchorRef = useRef(new Map<number, string>())
  const placeOverlay = useCallback((keepPrevious = false) => {
    const m = motionRef.current
    // While a re-read's morph runs, the names wait for its end (endMotion).
    if (m.running && m.names) return
    const shown = shownRef.current, view = viewRef.current, size = sizeRef.current
    // A topic is named over its cluster in a shade of the cluster's own hue, inside a glow (topicColors).
    const ink = topicColors(clusters, boundsRef.current, colorsRef.current?.dark ?? false)
    // Topic names are placed in spiral order (topicOrder), one size for the view,
    // each over its topic's memories. A topic big enough to hold its name always
    // shows it; a smaller one is skipped when its grid cell already has a name or
    // it would touch one already placed. While a set is lit, only the topics
    // holding hits keep their names, each with its hit count.
    const zoom = zoomFromFit(view, size, boundsRef.current)
    const lit = fadeRef.current.to
    // The names on screen now, and those a morph took down: a settle keeps them first and
    // adds others only where there is room.
    const shownIds = new Set([...labelsRef.current.map(l => l.id), ...(m.names ?? [])])
    m.names = null
    // `anchors` stands each name on a drawn memory of its topic instead of the topic's
    // centre, and leaves out a topic with none on screen.
    const topics = (anchors: Map<number, TopicAnchor>) => {
      const named = clusters.filter(c => c.label && c.count > 0 && (!lit || lit.clusters.has(c.id)) && anchors.has(c.id))
      const order = topicOrder(named, view, size, boundsRef.current, zoom)
      const px = topicPx(size.width)
      return named.map((c, i) => {
        const hits = lit?.clusters.get(c.id)
        const lines = topicLinesFor(hits ? litTopic(c.label!, fmtNumber(hits)) : c.label!, line => widthOf(line, px, true), topicLinePx(size.width), 2 * c.r * view.k)
        // A name already shown keeps its place while its cluster stays in view and big enough.
        const keep = shownIds.has(`c${c.id}`) && 2 * c.r * view.k >= KEEP_TOPIC_PX
        const a = anchors.get(c.id)!
        return { id: `c${c.id}`, at: a.at, anchor: a.id, text: lines.join(' '), lines, rank: -order[i] + (keep ? KEEP_RANK : 0), kept: keep, px, color: ink.text.get(c.id), glow: ink.glow.get(c.id), centred: true, room: 2 * c.r * view.k }
      })
    }
    let cands: LabelCandidate[]
    let marks: ScreenMark[] = []
    // A topic's name stands on one of its memories on screen: its centre may
    // lie between them (a small topic's, or any zoomed in close).
    const markPx = dotPx(view, size, boundsRef.current)
    // Only what is on screen is counted and named: cutting a label for each of
    // tens of thousands of memories cost a settle hundreds of ms on a phone.
    // While a set is lit, only its hits are named; a mark whose memory left is never named.
    const pic = picRef.current.answering
    const scan = scanOnScreen(shown.items, view, size, new Map(clusters.map(c => [c.id, toScreen(view, size, c)])), topicAnchorRef.current, DENSE_LABELS + 1, n => !liveMark(pic, n) || (!!lit && !lit.glow.has(n.id)))
    const anchors = scan.anchors
    // A dense view names its topics; single memories get names once few are on screen.
    if (scan.count > DENSE_LABELS) cands = topics(anchors)
    else {
      // Each memory is named by its short title over at most two lines, never
      // cut: one that does not fit, or would cover others, is left unnamed.
      cands = scan.seen.flatMap(({ n, at }) => {
        const lines = memoryLines(canvasLabel(n), line => widthOf(line, LABEL_PX))
        return lines ? [{ id: n.id, at, text: lines.join(' '), lines, rank: n.weight + (lit?.glow.has(n.id) ? 10 : 0) + (shownIds.has(n.id) ? KEEP_RANK : 0), mark: markPx }] : []
      })
      marks = cands.map(n => ({ id: n.id, at: n.at, px: markPx }))
    }
    // Topic names spread over the whole view, as many as fit without touching.
    const budget = marks.length === 0 ? MAX_LABELS : labelBudget(zoom)
    // Topic names: one per cell of a grid about 2 names wide by 3 names tall.
    const nameH = Math.round(topicPx(size.width) * TOPIC_LINE_HEIGHT * 2 + topicPx(size.width) * 0.5)
    const avoid = [CONTROLS_BOX(size, touchRef.current), ...(touchSelectRef.current ? [SELECT_HINT_BOX(size, touchRef.current)] : [])]
    const grid = labelGrid(size, topicLinePx(size.width), nameH)
    const placed = placeLabels(cands, size, budget, widthOf, marks, marks.length ? undefined : grid, avoid)
    // A sparse view can have no title that fits; keep naming its topics then.
    const next = placed.length ? placed : placeLabels(topics(anchors), size, MAX_LABELS, widthOf, [], grid, avoid)
    // A camera move may leave every topic anchor off screen before any title
    // fits. Hold the last names until there is a replacement, not an empty set.
    if (next.length || !keepPrevious) {
      topicAnchorRef.current = new Map(next.flatMap(l => (l.anchor ? [[Number(l.id.slice(1)), l.anchor] as const] : [])))
      setLabels(next)
    }
  }, [clusters, setLabels, widthOf])

  const linksRef = useRef<DrawnLink[]>([])
  const allLinksRef = useRef<DrawnLink[]>([])
  /** The drawn links' colours: their cluster's colour, faint with the whole store
   *  in view and stronger zoomed in; with no selection, a hovered or focused
   *  memory's own links lit and the rest dimmed. A zoom frame (`zoomFrame`) sends them with no
   *  `render()`, which would run cosmos.gl's whole data update on every frame
   *  and cut short a running motion; every other caller renders after. */
  const paintLinks = useCallback((zoomFrame = false) => {
    const g = cosmosRef.current, colors = colorsRef.current
    if (!g || !colors) return
    const links = linksRef.current, shown = shownRef.current
    const zoom = zoomFromFit(viewRef.current, sizeRef.current, boundsRef.current)
    const topic = topicColors(clustersRef.current, boundsRef.current, colors.dark).dot
    const focusIndex = focusRef.current ? shown.items.findIndex(x => x.id === focusRef.current) : -1
    const pointed = hoveredRef.current ?? (focusIndex >= 0 ? focusIndex : null)
    // A clicked memory's own links stand out and the rest dim with their memories (clickFocus).
    const click = clickRef.current, clickAt = click ? shown.items.findIndex(x => x.id === click.id) : -1
    // While a memory is clicked or a Select all stands, a pointer or the keyboard on any
    // memory changes no line: the person is reading that selection's connections.
    const at = clickAt >= 0 || click?.pick ? null : pointed
    const { from, to, t } = fadeRef.current, e = easeOut(t)
    const rgba = new Float32Array(links.length * 4)
    links.forEach((l, i) => {
      const rgb = topic.get(l.cluster) ?? colors.unclustered
      let alpha: number
      if (at === null && isClickedLink(l, clickAt)) {
        mixInto(rgba, i * 4, rgb, colors.labelRgb, CLICKED_LINK.toward); rgba[i * 4 + 3] = CLICKED_LINK.alpha
        return
      }
      if (at !== null) alpha = linkAlpha(zoom, l.sim, l.a === at || l.b === at ? 'lit' : 'dim')
      else {
        // A lit set strengthens the links between its hits, topic links too, from each
        // link's own baseline; one memory's own links outrank it.
        const base = l.hub ? hubLinkAlpha(zoom, l.sim) : linkAlpha(zoom, l.sim, 'none')
        const a = shown.items[l.a].id, b = shown.items[l.b].id
        const next = litLinkAlpha(base, to, a, b)
        alpha = e >= 1 ? next : lerp(litLinkAlpha(base, from, a, b), next, e)
      }
      // Written in place: a temporary array per link fed the garbage collector.
      mixInto(rgba, i * 4, rgb, colors.backgroundRgb, at === null && click?.dim && (click.pick || clickAt >= 0) ? SELECTION_DIM_SHARE : 0); rgba[i * 4 + 3] = alpha
    })
    // shortcut: the dev pre-bundle has no patched setLinkColorsNow, so a zoom frame
    // there only stages the colours, and the links take their new ink when the zoom
    // settles (syncView's last settle step); a built page recolours them every frame.
    if (zoomFrame && patchedRef.current && (g as unknown as PatchedGraph).setLinkColorsNow(rgba)) return
    g.setLinkColors(rgba)
  }, [])

  /** The box, zoom and level the drawn links were picked for, and from which links. */
  const pickedRef = useRef<{ box: GraphBbox; k: number; level: string; all: DrawnLink[] } | null>(null)
  /** Hand cosmos.gl the links worth drawing for this view (linksInView). Handing
   *  links over rebuilds cosmos.gl's link tables (about 90 ms on a throttled
   *  phone), so a settle keeps the drawn set while the view stays inside the box
   *  it was picked for (the view plus FETCH_MARGIN) at about the same zoom. */
  const pickLinks = useCallback((onSettle = false) => {
    const g = cosmosRef.current
    if (!g) return
    const shown = shownRef.current, view = viewRef.current, all = allLinksRef.current
    const level = linkLevel(zoomFromFit(view, sizeRef.current, boundsRef.current))
    const last = pickedRef.current
    if (onSettle && last && last.all === all && last.level === level && Math.abs(Math.log(view.k / last.k)) < Math.log(1.5)
      && contains(last.box, visibleBox(view, sizeRef.current))) { paintLinks(); return }
    const box = visibleBox(view, sizeRef.current, FETCH_MARGIN)
    pickedRef.current = { box, k: view.k, level, all }
    // The overview joins topics, not memories; closer in, each memory's closest
    // few, inside its topic and then to its neighbours (linkLevel). The links
    // between topics stay at every level: a link the user saw never vanishes on
    // the way in, it only fades under the memories' own (paintLinks).
    const links = level === 'topics' ? topicLinksRef.current
      : withTopicLinks(linksInView(all, shown.items, box, LINK_BUDGET, linkRule(level, view.k, LINK_FAR_PX)), topicLinksRef.current)
    // A clicked memory's own links are drawn at every level, wider than the rest.
    const click = clickRef.current, clickAt = click ? shown.items.findIndex(x => x.id === click.id) : -1
    const drawn = withClickedLinks(links, shown.items, clickAt, click?.connected ?? [])
    linksRef.current = drawn
    growth.from = clickAt; growth.firstOwn = ownLinesFrom(drawn, clickAt)
    const pairs = new Float32Array(drawn.length * 2), widths = new Float32Array(drawn.length)
    drawn.forEach((l, i) => { pairs[i * 2] = l.a; pairs[i * 2 + 1] = l.b; widths[i] = isClickedLink(l, clickAt) ? CLICKED_LINK.width : clickAt >= 0 ? REST_LINK_WIDTH : 1 })
    g.setLinks(pairs)
    g.setLinkWidths(widths)
    paintLinks()
  }, [growth, paintLinks])

  /** Each shown memory's size factor for its kind; the zoom's dot size multiplies
   *  it on the GPU (scaleMarks). */
  const sizesRef = useRef(new Float32Array())
  const markSizes = useCallback(() => {
    const shown = shownRef.current
    // One buffer per shown set: a new array each time fed the garbage collector.
    if (sizesRef.current.length !== shown.items.length) sizesRef.current = new Float32Array(shown.items.length)
    const sizes = sizesRef.current
    shown.items.forEach((node, i) => { sizes[i] = KIND_SIZE[node.kind] })
    return sizes
  }, [])

  /**
   * Size and ink the memories for the camera, in the frame it moves: cosmos.gl's
   * `pointSizeScale` (the zoom's dot size) and the patched shader's ink
   * (viewInk), so a zoom sends no per-memory buffer and the look never steps.
   * Without the shader patch (the dev pre-bundle) the stock `pointOpacity`
   * carries the ink instead; with it `pointOpacity` stays 1, so the ink is never
   * applied twice.
   */
  const scaleMarks = useCallback(() => {
    const g = cosmosRef.current
    if (!g) return
    const nodePx = dotPx(viewRef.current, sizeRef.current, boundsRef.current)
    // Each topic's dots ink a fixed share of its round on screen: light where they pile up, full once zoomed in; it scales DOT_ALPHA.
    const ink = viewInk(clustersRef.current, nodePx, viewRef.current.k, viewRef.current.k / zoomFromFit(viewRef.current, sizeRef.current, boundsRef.current), colorsRef.current?.dark ?? false)
    if (activityRef.current) activityRef.current.uniforms.ink = ink
    const opacity = patchedRef.current ? 1 : ink
    // cosmos.gl compares its whole config on each call: skip it when nothing changed.
    if (g.config.pointSizeScale !== nodePx || g.config.pointOpacity !== opacity) g.setConfigPartial({ pointSizeScale: nodePx, pointOpacity: opacity })
  }, [])

  /** Colours, sizes and shapes of what is shown, for the theme, filter and focus;
   *  a search lights its hits in the point shader (ActivityRunner.setSearch). */
  const paint = useCallback(() => {
    const g = cosmosRef.current, colors = colorsRef.current
    if (!g || !colors) return
    const shown = shownRef.current, n = shown.items.length
    const topic = topicColors(clustersRef.current, boundsRef.current, colors.dark).dot
    const rgba = new Float32Array(n * 4), shapes = new Float32Array(n)
    // A clicked memory keeps its colour and that of the memories it links to; the rest
    // go toward the canvas's colour as a box selection's veil takes them (clickFocus).
    const click = clickRef.current, kept = click?.dim && (click.pick || shown.items.some(x => x.id === click.id)) ? click.kept : null
    shown.items.forEach((node, i) => {
      shapes[i] = KIND_SHAPE[node.kind]
      const rgb = topic.get(node.cluster) ?? colors.unclustered
      // One opacity for every kind; the zoom's ink multiplies it in the shader (scaleMarks).
      mixInto(rgba, i * 4, rgb, colors.backgroundRgb, kept && !kept.has(node.id) ? SELECTION_DIM_SHARE : 0); rgba[i * 4 + 3] = DOT_ALPHA
    })
    g.setPointColors(rgba)
    g.setPointSizes(markSizes())
    scaleMarks()
    g.setPointShapes(shapes)
    const focusIndex = focusRef.current ? shown.items.findIndex(x => x.id === focusRef.current) : -1
    g.setConfigPartial({ focusedPointIndex: focusIndex >= 0 ? focusIndex : undefined })
    paintLinks()
  }, [markSizes, paintLinks, scaleMarks])

  /**
   * Show the memories of the current view, at every zoom: each tile that has
   * arrived is drawn, and the rest join as they come. False when it waited: for
   * a running motion (it then runs at the motion's end) or for a new build's
   * hold that keeps the last picture; its caller must not act as if it had run.
   */
  const refreshShown = useCallback((reason: 'camera' | 'tiles' | 'reset' = 'reset'): boolean => {
    const g = cosmosRef.current
    if (!g) return true
    const before = shownRef.current
    // While a motion runs the canvas holds its points, so the shown set stays the one it
    // holds: hover, click, the lights and the names read it by index. A change of the set
    // is made whole when the motion ends; only a change that starts a motion of its own
    // (a re-read's morph) goes at once.
    const motion = motionRef.current
    // The strongest change waits: a reset redraws all, a tile swap redraws, a camera pick may keep the set.
    const defer = () => { if (!motion.refresh || REFRESH_RANK[reason] > REFRESH_RANK[motion.refresh]) motion.refresh = reason }
    if (motion.running && !holdRef.current) { defer(); return false }
    const wasDrawn = { layout: drawnLayoutRef.current, box: drawnBoxRef.current }
    const tiles = neededTiles(viewRef.current, sizeRef.current, kindsRef.current, boundsRef.current, totalRef.current, true)
    const cached = (t: Tile) => tileCached(tiles.kindKey, t)
    // After a new build the last picture stays until every tile in view is back, then
    // each mark moves from where it was. Under one build each tile is replaced as it lands.
    const hold = holdRef.current
    if (hold && performance.now() - hold.at < HOLD_MAX_MS && !tiles.tiles.every(cached)) return false
    holdRef.current = null
    // Lights, a hover and a keyboard focus index one build's marks: another build's start clear.
    const newBuild = drawnLayoutRef.current !== undefined && !sameBuild(drawnLayoutRef.current, layoutRef.current)
    drawnLayoutRef.current = layoutRef.current
    const moving = handHeld.current || performance.now() - handMovedAt.current < SETTLE_MS
    const want = kindsRef.current
    const all = cacheRef.current.all().filter(n => !want || want.includes(n.kind))
    // Only the clusters around the view go to the canvas: each frame costs per memory drawn.
    const box = visibleBox(viewRef.current, sizeRef.current, DRAW_MARGIN)
    const next: Shown = { items: drawnInBox(all, clusters, box) }
    drawnBoxRef.current = { box, k: viewRef.current.k }
    // Camera picks and arriving tiles keep the layout and kind filter.
    const keepActivity = !newBuild && reason !== 'reset'
    // A released hold always redraws: the re-read rows may carry new labels under the same ids.
    if (reason === 'camera' && !hold && keepActivity && next.items.length === before.items.length && next.items.every((n, i) => n.id === before.items[i].id)) {
      // Keep the array, link tables and GPU positions for an unchanged camera pick;
      // a zoom only sizes and inks them (scaleMarks), in this frame.
      if (lastK.current !== viewRef.current.k) { scaleMarks(); paintLinks(true) }
      return true
    }
    const pos = new Float32Array(next.items.length * 2)
    next.items.forEach((it, i) => { pos[i * 2] = it.x; pos[i * 2 + 1] = it.y })
    const start = hold ? morphStart(next.items, hold.from, pos) : null
    if (motion.running && (reducedRef.current || !start)) {
      holdRef.current = hold; drawnLayoutRef.current = wasDrawn.layout; drawnBoxRef.current = wasDrawn.box
      defer(); return false
    }
    shownRef.current = next
    if (!keepActivity && (newBuild || next.items !== before.items)) activityRef.current?.reset()
    if (newBuild) { hoveredRef.current = null; hoverShownRef.current = false; setHover(null); setFocusId(null) }
    // Links join the memories drawn now.
    allLinksRef.current = drawnLinks(next.items)
    topicLinksRef.current = topicLinks(allLinksRef.current, next.items, clusters)
    pickLinks()
    if (start && !reducedRef.current) {
      g.setPointPositions(start, true)
      // Lights kept through the move follow their memories to the new indices;
      // other lit marks (a search) are sent again now that the points are in place.
      if (keepActivity) activityRef.current?.remap(before.items)
      else activityRef.current?.refit()
      paint()
      g.render(0, 0)
      g.setPointPositions(pos, true)
      // The places it moves to are the array cosmos.gl holds: kept for the deadline, not copied.
      motionRef.current.final = pos; motionRef.current.ms = MORPH_MS
      g.render(0, MORPH_MS)
      // A name stays on its memory through the move: the names of the memories that move
      // (by morphStart's own test) go now and are placed again where the move ends them;
      // the others stay as they are.
      const still = new Set((next.items as GraphNodeRow[]).filter((_, i) => Math.abs(start[i * 2] - pos[i * 2]) <= 1e-3 && Math.abs(start[i * 2 + 1] - pos[i * 2 + 1]) <= 1e-3).map(n => n.id))
      const stays = (l: PlacedLabel) => still.has(l.anchor ?? l.id)
      motionRef.current.names = new Set([...(motionRef.current.names ?? []), ...labelsRef.current.filter(l => !stays(l)).map(l => l.id)])
      setLabels(labelsRef.current.filter(stays))
    } else {
      // Memories that arrived since the last draw join at their places, with no motion.
      g.setPointPositions(pos, true)
      if (keepActivity) activityRef.current?.remap(before.items)
      else activityRef.current?.refit()
      paint()
      draw()
    }
    // The names are picked again at the settle; until then they ride the camera.
    if (!moving) placeOverlay()
    return true
  }, [clusters, draw, paint, paintLinks, pickLinks, placeOverlay, scaleMarks, setLabels, tileCached])

  // ---- fetching nodes for the view -------------------------------------------

  /**
   * Read the tiles the view needs, in the background, while the canvas keeps
   * drawing what it has. A tile is read once on the fixed grid, so moving the
   * view never reloads one; each tile that arrives joins the drawing at once.
   * A pass already running only marks that the view moved, and reads again.
   */
  const fetchGen = useRef(0)
  /** Bumped by each tap that opens a memory: only the latest one's answer opens. */
  const tapSeq = useRef(0)
  const inflight = useRef(new Set<string>())
  const passRef = useRef<{ running: boolean; again: boolean }>({ running: false, again: false })
  const swapFrame = useRef<number | null>(null)
  const swappedAt = useRef(0)
  /** When the view last moved (syncView). */
  const movedAt = useRef(0)
  /** The last pan or zoom by hand (finger, wheel, keys), not a camera flight. */
  const handMovedAt = useRef(-Infinity)
  /** The last press on the canvas: where it went down and how far it travelled before it lifted.
   *  A click that ends a pan or a box drag travelled; only a still press closes the opened memory. */
  const pressRef = useRef({ x: 0, y: 0, moved: 0, down: false })
  /** A finger or a pan drag is down: the view counts as moving until it lifts. */
  const handHeld = useRef(false)
  const swapIn = useCallback(() => {
    if (swapFrame.current !== null) return
    // Each swap re-uploads every drawn mark: tiles arriving together join in one.
    const wait = Math.max(0, swappedAt.current + SWAP_MS - performance.now())
    const swap = () => {
      // Not while the view moves: the swap would cost a pan or zoom its frames.
      // The view's own tiles still come in at once when nothing is drawn for it.
      const still = movedAt.current + SETTLE_MS - performance.now()
      if (still > 0 && shownRef.current.items.length > 0) { swapFrame.current = window.setTimeout(swap, still); return }
      swapFrame.current = null
      swappedAt.current = performance.now()
      liveFns.current.refreshShown('tiles')
    }
    swapFrame.current = window.setTimeout(swap, wait)
  }, [])
  /** Once every tile the current filter and bounds need is read again, the
   *  tiles of another filter, other bounds or a whole-store read go, with the rows
   *  only they held: a memory removed elsewhere leaves the graph. */
  const pruneTiles = useCallback(() => {
    const { kindKey, tiles } = neededTiles(viewRef.current, sizeRef.current, kindsRef.current, boundsRef.current, totalRef.current, false)
    if (cacheRef.current.retain(new Set(tiles.map(t => `${kindKey}|${t.key}`)))) swapIn()
  }, [swapIn])
  /** Titles and links came in for the drawn memories: the links are joined again
   *  and the names placed again, with no new points for the canvas. */
  const detailsIn = useCallback(() => {
    const items = shownRef.current.items
    allLinksRef.current = drawnLinks(items)
    topicLinksRef.current = topicLinks(allLinksRef.current, items, clustersRef.current)
    pickLinks(); paintLinks(); draw(); placeOverlay(true)
  }, [draw, paintLinks, pickLinks, placeOverlay])
  /** A view of at most DETAIL_ROWS memories reads their titles, links and records
   *  (the picture holds none), then draws its tiles again with them. */
  const detailRead = useRef<{ running: boolean; again: boolean }>({ running: false, again: false })
  const fetchDetails = useCallback(() => {
    const { picture } = picRef.current, details = picRef.current.liveDetails()
    if (!picture) return
    const askKinds = kindsRef.current
    const seen = dotsInBox(picture, visibleBox(viewRef.current, sizeRef.current), askKinds)
    if (!seen.length || seen.length > DETAIL_ROWS || seen.every(r => details?.has(r.id))) return
    const run = detailRead.current
    if (run.running) { run.again = true; return }
    run.running = true
    const gen = fetchGen.current, stamp = picRef.current.forgetStamp(), swap = picRef.current.swapStamp()
    // By disc: each disc's part of the view, in the build's frame.
    readDrawnDetails(store, picture, visibleBox(viewRef.current, sizeRef.current, DETAIL_MARGIN), askKinds).then(({ rows, other }) => {
      // A reply of another build says nothing about this picture's dots: none is marked read.
      liveFns.current.relayout(other)
      if (!rows || gen !== fetchGen.current || picRef.current.picture !== picture) return
      // The view's rows have been read: one that did not come back gets none, and is not asked again.
      const got = new Set(rows.map(r => r.id))
      // Names and links change; the points the canvas holds do not.
      const held = picRef.current.liveDetails()
      const took = picRef.current.addDetails([...rows, ...seen.filter(r => !got.has(r.id) && !held?.has(r.id))], stamp, swap)
      // Read before a forget or a swap: asked again.
      if (took === null) { run.again = true; return }
      if (took && cosmosRef.current) liveFns.current.detailsIn()
    }, error => {
      if (gen === fetchGen.current) setLiveError({ error, retry: () => liveFns.current.fetchDetails() })
    }).finally(() => {
      run.running = false
      if (run.again) { run.again = false; if (cosmosRef.current) liveFns.current.fetchDetails() }
    })
  }, [store])
  /** A dot with no title yet (no view read one: a far view of a large store),
   *  hovered or focused: its own title is read, once at a time, and `named` runs
   *  when it joined the picture's rows. */
  const naming = useRef(new Set<string>())
  /** `ended` runs once the read is over, whatever it brought (or when none is sent): a caller pacing several reads moves on. */
  const nameDot = useCallback((node: GraphNodeRow, named: () => void, ended?: () => void) => {
    // Read where the current picture places it, in the build's frame, at the moment
    // of the read: the row hovered or focused may be from before a swap.
    const place = placeOf(picRef.current.picture, node.id)
    if (node.label || naming.current.has(node.id) || !place) { ended?.(); return }
    const at = [place.x, place.y] as const
    naming.current.add(node.id)
    // Read at its own place, in the build's frame, not where its disc is drawn.
    const e = 0.01, [x, y] = at, stamp = picRef.current.forgetStamp(), swap = picRef.current.swapStamp()
    let again = false
    readDetails(store, [x - e, y - e, x + e, y + e]).then(read => {
      const { rows, other } = checkReply(layoutRef.current, read.layouts, read.rows)
      if (!rows) { liveFns.current.relayout(other); return }
      const fresh = rows.find(r => r.id === node.id)
      const took = fresh ? picRef.current.addDetails([fresh], stamp, swap) : false
      // Read before a forget or a swap: asked again.
      if (took === null) again = true
      else if (took) named()
    }, error => {
      setLiveError({ error, retry: () => nameDotRef.current(node, named, ended) })
    }).finally(() => { naming.current.delete(node.id); if (again) nameDotRef.current(node, named, ended); else ended?.() })
  }, [store])
  const nameDotRef = useRef(nameDot)
  nameDotRef.current = nameDot
  const fetchVisible = useCallback(() => {
    // Every view change asks the notice rule first, even while a pass is in flight.
    settleTileNotice()
    const pass = passRef.current
    if (pass.running) { pass.again = true; return }
    const gen = fetchGen.current
    // One filter per tile read: a reply is stored under the filter it was asked for.
    const askKinds = kindsRef.current
    const { kindKey, tiles } = neededTiles(viewRef.current, sizeRef.current, askKinds, boundsRef.current, totalRef.current, false)
    // The tiles nearest the middle of the view first, so what is on screen arrives
    // before the rest of a store that is read whole.
    const { cx, cy } = viewRef.current
    const away = (t: Tile) => Math.hypot((t.box[0] + t.box[2]) / 2 - cx, (t.box[1] + t.box[3]) / 2 - cy)
    const queue = tiles.filter(t => !cacheRef.current.fresh(`${kindKey}|${t.key}`) && !inflight.current.has(`${kindKey}|${t.key}`))
      .sort((a, b) => away(a) - away(b))
    if (!queue.length) { if (!inflight.current.size) { pruneTiles(); liveFns.current.fetchDetails() } return }
    pass.running = true
    const readTile = async (tile: Tile) => {
      const key = `${kindKey}|${tile.key}`
      inflight.current.add(key)
      // A store change during the read leaves the tile stale, so it is read once more.
      const epoch = cacheRef.current.epoch
      try {
        // The tile's dots come from the picture, with the titles read for views so far.
        const { picture } = picRef.current
        await Promise.resolve()
        if (gen !== fetchGen.current || !picture) return // the cache was cleared for a new picture
        // The whole picture, wherever the bounds put each dot.
        const rows = dotsInBox(picture, null, askKinds)
        cacheRef.current.add(key, rows, epoch)
        settleTileNotice()
        // The last needed tile can land after its pass ended (a lane failed, Retry
        // ran): the tiles no view needs go then. Before that this keeps every tile.
        pruneTiles()
        swapIn()
      } finally {
        inflight.current.delete(key)
      }
    }
    const lanes = Array.from({ length: Math.min(FETCH_LANES, queue.length) }, async () => {
      // A pass thrown away (a new build, another filter) sends none of the pages still queued.
      for (let tile = queue.shift(); tile && gen === fetchGen.current; tile = queue.shift()) await readTile(tile)
    })
    void Promise.all(lanes).catch(error => {
      // The store is read whole: a failed tile off screen says nothing until it comes into view.
      const visible = neededTiles(viewRef.current, sizeRef.current, kindsRef.current, boundsRef.current, totalRef.current, true)
      const missing = visible.tiles.some(t => !tileCached(visible.kindKey, t))
      if (gen === fetchGen.current && missing) setLiveError({ error, retry: fetchVisible, tiles: true })
    }).finally(() => {
      pass.running = false
      if (gen === fetchGen.current) { pruneTiles(); if (!pass.again && cosmosRef.current) liveFns.current.fetchDetails() }
      // A tab that unmounted (its canvas destroyed) starts no new pass.
      if (pass.again) { pass.again = false; if (cosmosRef.current) liveFns.current.fetchVisible() }
    })
  }, [pruneTiles, settleTileNotice, swapIn, tileCached])

  /**
   * Every view change, at most once a frame: move the camera, swap clusters and
   * nodes when the level changes, fetch what came into view. Keep the placed
   * names until the replacement is ready, so a move never blanks the overlay.
   */
  const frameRef = useRef<number | null>(null)
  const settleRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const hoverShownRef = useRef(false)
  const lastK = useRef(0)
  /** The canvas holds memories far outside the view: a set picked two zoom steps further out. */
  const drawsTooMuch = useCallback(() => {
    const d = drawnBoxRef.current
    return !!d && viewRef.current.k / d.k > 2
  }, [])
  /** Draw the current view now: camera, dot sizes, memories, and labels after it settles. */
  const syncView = useCallback(() => {
    movedAt.current = performance.now()
    // The names follow in kcAfterDraw, in the frame cosmos.gl draws this view.
    applyView()
    const drawnBox = drawnBoxRef.current
    // A view that left the memories handed to the canvas picks them again at once.
    const outgrown = drawnBox !== null && !contains(drawnBox.box, visibleBox(viewRef.current, sizeRef.current))
    // A pick that waits for a motion or a re-read's hold leaves this zoom frame to the repaint below.
    const picked = outgrown && refreshShown('camera')
    if (!picked && lastK.current !== viewRef.current.k) {
      // Dots and links are sized and inked by zoom, in the frame the camera moves;
      // a pan changes none of them. No zoom frame calls render(): the dots take two
      // uniforms (scaleMarks) and the links one colour buffer (at most LINK_BUDGET
      // plus the topic links). A repaint every 100 ms stepped the canvas's
      // brightness in a sawtooth, up to a quarter in one frame.
      scaleMarks()
      paintLinks(true)
    }
    lastK.current = viewRef.current.k; setOutOff(atFloor(viewRef.current.k, floorK(boundsRef.current, sizeRef.current)))
    if (hoverShownRef.current) { hoverShownRef.current = false; setHover(null) }
    if (settleRef.current) clearTimeout(settleRef.current)
    // Replace the names and update links once the view stops moving.
    // Each step is its own task, so a settle never holds one frame for all of them;
    // a new move cancels the steps not yet run.
    const steps = [
      // Zoomed in well past the drawn set: hand the canvas fewer memories.
      () => { if (drawsTooMuch()) refreshShown('camera') },
      () => placeOverlay(true),
      () => { pickLinks(true); draw() },
    ]
    const next = () => { const step = steps.shift(); if (!step) return; step(); settleRef.current = setTimeout(next, 0) }
    // A hand still down holds the names where they are: lifting it settles the view.
    settleRef.current = setTimeout(() => { if (!handHeld.current) next() }, SETTLE_MS)
    fetchVisible()
  }, [applyView, draw, drawsTooMuch, fetchVisible, paintLinks, pickLinks, placeOverlay, refreshShown, scaleMarks])
  const viewChanged = useCallback(() => {
    if (frameRef.current !== null) return
    frameRef.current = requestAnimationFrame(() => { frameRef.current = null; syncView() })
  }, [syncView])

  /** Move the camera to `target` (the fit view if it is zoomed out past it) over MOTION_MS,
   *  easing out and ending on it exactly, or at once with reduced motion. Every frame redraws
   *  the whole view, so dots grow as it moves; a new move, pan or zoom stops it where it is. */
  const animRef = useRef<number | null>(null)
  /** Where the move in flight is going. */
  const flightTo = useRef<View | null>(null)
  const stopFlight = useCallback(() => {
    if (animRef.current !== null) { cancelAnimationFrame(animRef.current); animRef.current = null }
  }, [])
  const flyTo = useCallback((target: View) => {
    stopFlight(); const to = floored(target, boundsRef.current, sizeRef.current)
    flightTo.current = to
    if (reducedRef.current) { viewRef.current = to; viewChanged(); return }
    const from = { ...viewRef.current }, t0 = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, (now - t0) / MOTION_MS), e = easeOut(t)
      viewRef.current = t < 1 ? { cx: from.cx + (to.cx - from.cx) * e, cy: from.cy + (to.cy - from.cy) * e, k: from.k * (to.k / from.k) ** e } : floored(to, boundsRef.current, sizeRef.current)
      animRef.current = t < 1 ? requestAnimationFrame(step) : null
      syncView()
    }
    animRef.current = requestAnimationFrame(step)
  }, [stopFlight, syncView, viewChanged])

  /** Keep the memories drawn until every tile in view is read again (`HOLD_MAX_MS`). */
  const holdPicture = useCallback(() => {
    // A box being drawn means the picture it began on: a new one ends it, dots shown or not.
    cancelGesture.current?.()
    const shown = shownRef.current
    if (!shown.items.length) return
    const hold = { at: performance.now(), from: new Map(shown.items.map(n => [n.id, [n.x, n.y] as const])) }
    holdRef.current = hold
    // A tile that never comes back still ends the hold: only this hold, as a tile
    // swap would, so the lights of the memories it keeps stay on them.
    window.setTimeout(() => { if (cosmosRef.current && holdRef.current === hold) liveFns.current.refreshShown('tiles') }, HOLD_MAX_MS + 50)
  }, [])
  /** A reply of another build (a search, a box count): the server rebuilt the
   *  layout. The picture stays until the person presses Refresh, which shows it is due. */
  const relayout = useCallback((layout?: string) => { picRef.current.noteLayout(layout) }, [])
  /** Light reads only with motion allowed and the tab in view. */
  const syncActivity = useCallback(() => {
    activityRef.current?.setRunning(!reducedRef.current && document.visibilityState !== 'hidden' && onScreenRef.current)
  }, [])
  const liveFns = useRef({ viewChanged, flyTo, stopFlight, paint, paintLinks, relayout, refreshShown, fetchVisible, fetchDetails, detailsIn, placeOverlay, syncActivity, followLabels, nameDot })
  liveFns.current = { viewChanged, flyTo, stopFlight, paint, paintLinks, relayout, refreshShown, fetchVisible, fetchDetails, detailsIn, placeOverlay, syncActivity, followLabels, nameDot }
  // The select hint takes the bottom-left corner while the switch is on: the names leave it, and come back after.
  useEffect(() => { if (cosmosRef.current) liveFns.current.placeOverlay(true) }, [touchSelect])
  useEffect(() => { syncActivity() }, [reduced, syncActivity])
  useEffect(() => {
    document.addEventListener('visibilitychange', syncActivity)
    return () => document.removeEventListener('visibilitychange', syncActivity)
  }, [syncActivity])
  // Scrolled away or its tab hidden (display: none), the canvas stops too.
  useEffect(() => {
    const el = canvasRef.current
    if (!ready || !el || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(entries => {
      onScreenRef.current = entries[entries.length - 1].isIntersecting
      syncActivity()
    })
    observer.observe(el)
    return () => { observer.disconnect(); onScreenRef.current = true }
  }, [ready, syncActivity])
  // The gateway reports each memory read on the dashboard socket (useWebSocket):
  // only this store's light up here.
  useEffect(() => {
    const onRead = (e: Event) => {
      const frame = (e as CustomEvent<ActivityFrame>).detail
      if (frame && (frame.store || '') === store) activityRef.current?.push(frame)
    }
    window.addEventListener(MEMORY_ACTIVITY_EVENT, onRead)
    return () => window.removeEventListener(MEMORY_ACTIVITY_EVENT, onRead)
  }, [store])
  // The swap. The overview changes only when a new picture is swapped in (a
  // background read, Refresh, a forget) or the topics' names arrive; neither a
  // store write nor the page's own re-read changes it. A picture of the same
  // build re-reads every drawn tile from it at once, replaced in one draw; another
  // build holds the drawn marks until its tiles are in, then moves them.
  const drawnPicture = useRef(pic.picture)
  useEffect(() => {
    const was = layoutRef.current
    layoutRef.current = overview?.layout
    revisionRef.current = overview?.revision
    if (drawnPicture.current === pic.picture) {
      // Only the names came in.
      if (cosmosRef.current) liveFns.current.placeOverlay()
      return
    }
    const before = drawnPicture.current
    drawnPicture.current = pic.picture
    // The first picture is drawn by the canvas's mount.
    if (was === undefined) return
    // No canvas (an empty picture took it away): nothing to draw now, but what was
    // read for the old picture goes, so a canvas made for a later one reads afresh.
    if (!cosmosRef.current) { fetchGen.current++; cacheRef.current.clear(); return }
    // A box over a swap of the same build is counted again at the new layout, and one
    // still being counted keeps its count (it names its layout); another build's
    // picture has cleared it (useNewPicture). A box whose discs the new picture draws
    // at another shift is cleared, as at its lift: its dim would no longer lie over
    // what it selects.
    const kept = boxPickRef.current, shown = dimBoxes.current
    if (shown && before && pic.picture && discsMoved(before, pic.picture, shown)) clearSelection()
    else if (was !== overview?.layout && kept && !isIdPick(kept) && sameBuild(was, overview?.layout)) recountBox(kept)
    // One step: the drawn marks hold until the view's tiles are read from the new
    // picture, then each moves from where it was (at once under reduced motion).
    fetchGen.current++; holdPicture(); cacheRef.current.clear()
    liveFns.current.fetchVisible()
  }, [clearSelection, holdPicture, overview, pic.picture, recountBox])

  // ---- the canvas ---------------------------------------------------------

  useEffect(() => {
    const el = canvasRef.current
    if (!ready || !el) return
    // Stamps for timing a mount: the card, the canvas, the first frame of dots.
    performance.mark('memory-graph:card')
    let disposed = false
    let teardown: (() => void) | undefined
    // The counter itself, not its value: cleanup bumps it so a fetch in flight stops.
    const generation = fetchGen
    // cosmos.gl (WebGL) loads with the canvas, as its own chunk.
    void import('@cosmos.gl/graph').then(({ Graph }) => {
    if (disposed) return
    // The real size before the first view: the transform is computed from it.
    // The content box (inside the 1px border), the size cosmos.gl draws in and
    // centres its transform on; the border box would put every mark k px off.
    if (el.clientWidth > 0) sizeRef.current = { width: el.clientWidth, height: el.clientHeight }
    colorsRef.current = readGraphColors()
    let g: CosmosGraph
    const activity = new ActivityRunner({
      graph: () => cosmosRef.current,
      shown: () => shownRef.current,
      dark: () => colorsRef.current?.dark ?? false,
      movedAt: () => movedAt.current,
      draw,
    })
    try {
    // `kcActivity` is this repo's own key: only the patched shader reads it.
    g = new Graph(el, {
      enableSimulation: false,
      // Culling draws every mark twice (a depth pass, then colour); side by side
      // on the 23k store, both themes, it changed no pixel by more than 2 levels.
      pointOcclusionCulling: false,
      enableZoom: false,
      enableDrag: false,
      rescalePositions: false,
      fitViewOnInit: false,
      scalePointsOnZoom: false,
      // Thin links between related memories, coloured and faded by paintLinks,
      // 1 CSS px wide at every zoom. A link longer on screen than the range fades
      // to a trace, so neighbours read as joined and long crossings stay quiet.
      renderLinks: true,
      linkDefaultWidth: 1,
      scaleLinksOnZoom: false,
      linkVisibilityDistanceRange: [LINK_NEAR_PX, LINK_FAR_PX],
      // The links between topics are long on screen once zoomed in: they keep a
      // trace instead of fading out; a long link inside a topic keeps one too.
      linkVisibilityMinTransparency: LINK_TRACE,
      // A slight bow, so two links that meet at a memory read apart.
      curvedLinks: true,
      curvedLinkSegments: 9,
      curvedLinkControlPointDistance: LINK_BOW,
      backgroundColor: colorsRef.current.background,
      focusedPointRingColor: colorsRef.current.ring,
      hoveredPointRingColor: colorsRef.current.ring,
      renderHoveredPointRing: true,
      pixelRatio: window.devicePixelRatio || 1,
      transitionDuration: MOTION_MS,
      attribution: '',
      // Read by the patched point shader each draw (scripts/cosmos-graph-activity.mjs).
      kcActivity: activity.uniforms,
      kcGrow: growth,
      kcAfterDraw: () => {
        // The draw that just ran used the camera handed over last: the names move
        // onto it, in the same frame as the marks. The mount hands a
        // camera over before any draw can run, and before one the drawn camera stays empty either way.
        drawnViewRef.current = handedViewRef.current
        liveFns.current.followLabels()
        // The first frame with dots on screen: the card shows whole from here.
        if (!firstDrawRef.current && shownRef.current.items.length) {
          firstDrawRef.current = true
          performance.mark('memory-graph:dots')
          setDrawn(true)
        }
      },
      onPointMouseOver: function hoverOn(index) {
        // A mark whose memory left the picture is draw-only: it is not hovered at all.
        const item = liveMark(picRef.current.answering, shownRef.current.items[index])
        hoveredRef.current = item ? index : null
        const under = shownRef.current.items[index]
        heldHoverRef.current = !item && under && !picRef.current.answering ? () => { if (shownRef.current.items[index]?.id === under.id) hoverOn(index) } : null
        pickedShownRef.current = shownRef.current
        // A finger has no hover: a mark under it while panning names nothing.
        if (!item || touchInputRef.current) return
        // A dot no view read a title for (a far view): its own title is read, and
        // shown when it lands if the pointer is still on it.
        const label = item.label || picRef.current.detail(item.id)?.label || ''
        if (!label) liveFns.current.nameDot(item, () => { if (hoveredRef.current === index && shownRef.current.items[index]?.id === item.id && picRef.current.detail(item.id)?.label) hoverOn(index) })
        const at = toScreen(viewRef.current, sizeRef.current, item)
        const size = sizeRef.current
        const fit = (t: string) => memoryLines(t, line => widthOf(line, LABEL_PX, true), Math.min(320, size.width))
        // The memory's title, then its topic and how many memories that topic holds,
        // on lines of their own; a topic line that does not fit is left out.
        const title = fit(label)
        const topic = topicLine(item.cluster)
        const topicLines = title && topic ? fit(topic) : null
        const lines = title && (topicLines ? [...title, ...topicLines] : title)
        const text = topicLines ? `${label} · ${topic}` : label
        const avoid = [CONTROLS_BOX(size, touchRef.current), ...(touchSelectRef.current ? [SELECT_HINT_BOX(size, touchRef.current)] : [])]
        const placed = lines ? placeLabels([{ id: 'hover', at, text, lines, rank: 1, centred: true }], size, 1, widthOf, [], undefined, avoid)[0] : undefined
        hoverShownRef.current = !!placed
        setHover(placed ?? null)
        // Its own links light up and the rest dim.
        liveFns.current.paintLinks(); draw()
      },
      onTransitionStart: () => {
        const m = motionRef.current
        m.running = true
        // cosmos.gl ends a motion silently when it aborts one: past its length the tab ends it.
        if (m.deadline !== null) clearTimeout(m.deadline)
        m.deadline = window.setTimeout(() => endMotion(m.final), m.ms + MOTION_GRACE_MS)
      },
      onTransitionEnd: () => endMotion(null),
      onPointMouseOut: () => { hoveredRef.current = null; heldHoverRef.current = null; hoverShownRef.current = false; setHover(null); liveFns.current.paintLinks(); draw() },
      onPointClick: (index, _at, event) => {
        // A topic's name is drawn over its memories: a press on the name flies into the topic.
        if (event && flyIntoTopicAt(event)) return
        // The index is cosmos.gl's pick at the press (or a later hover), so it names a
        // memory of the set shown then, even when the set changed before the click.
        const shown = pickedShownRef.current ?? shownRef.current
        const node = liveMark(picRef.current.answering, shown.items[index])
        if (node) openRef.current(node)
      },
      // A press on empty canvas closes the opened memory, and with it the dim it holds.
      // Not the end of a pan (it moved the view just now), nor a press that belongs to drawing a box.
      onBackgroundClick: (event) => { if (!flyIntoTopicAt(event) && !touchSelectRef.current && pressRef.current.moved < STILL_PRESS_PX) dropOpened(() => true) },
    } as ConstructorParameters<typeof Graph>[1])
    } catch (err) {
      // No WebGL here (an old browser, a locked-down VM): say so; search and filters stay usable.
      // eslint-disable-next-line no-console -- intentional init-failure diagnostic
      console.warn('MemoryGraph: the canvas could not start', err)
      setCanvasError(err)
      return
    }
    cosmosRef.current = g
    performance.mark('memory-graph:canvas')
    /** The motion ended: by cosmos.gl's signal, or at its deadline with `final`, its own
     *  places, put first so the memories end there. What waited runs in a task of its own,
     *  after any motion started in the same call, and waits again for that one. */
    const endMotion = (final: Float32Array | null) => {
      const m = motionRef.current
      // A callback of an older graph never touches the current graph's record.
      if (cosmosRef.current !== g) return
      if (m.deadline !== null) { clearTimeout(m.deadline); m.deadline = null }
      if (!m.running) return
      m.running = false
      if (final) { g.setPointPositions(final, true); m.waiting = false; g.render(0, 0) }
      if ((m.waiting || m.refresh || m.names) && m.release === null) m.release = window.setTimeout(() => {
        m.release = null
        if (m.running || cosmosRef.current !== g) return
        const refresh = m.refresh
        m.refresh = null
        if (refresh) liveFns.current.refreshShown(refresh)
        if (m.waiting) draw()
        // The names a morph took down come back where it ended them, unless the refresh
        // placed them or moves again; while a hand still moves the view, its settle places them.
        if (m.names && !m.running && !(handHeld.current || performance.now() - handMovedAt.current < SETTLE_MS)) liveFns.current.placeOverlay()
      }, 0)
    }
    // The tab's gestures are the camera's only owner; cosmos.gl's own d3-zoom
    // would pan from a stale transform on a touch or a press over a point.
    silenceCosmosZoom(g)
    activityRef.current = activity
    patchedRef.current = typeof (g as Partial<PatchedGraph>).setLinkColorsNow === 'function'
    // A search that answered before the canvas was up lights as soon as it is.
    if (litRef.current) activity.setSearch(litRef.current.matches)
    activity.setKept(searchKept(clickRef.current))
    liveFns.current.syncActivity()
    // The WebGL device starts after the constructor returns, so a browser without
    // WebGL fails here rather than in the try above.
    // What was lit before the device was up was refused: send it again once it is.
    g.ready.then(() => {
      // shortcut: a view that never gets a dot to draw (a kind filter with none on
      // screen) shows the card whole 3 s after the device is up; a draw signal for
      // an empty view would end this sooner.
      window.setTimeout(() => { if (!disposed && cosmosRef.current === g) setDrawn(true) }, 3000)
      if (!disposed && activityRef.current === activity) activity.refit()
    }, err => {
      if (disposed) return
      activity.dispose(); activityRef.current = null
      setCanvasError(err)
    })
    // cosmos.gl's world origin: the centre of its `spaceSize` square (default 4096).
    originRef.current = { ox: COSMOS_SPACE / 2, oy: COSMOS_SPACE / 2 }
    if (overview?.bounds) viewRef.current = fitBox(overview.bounds, sizeRef.current)
    refreshShown()
    applyView()
    fetchVisible()

    const { detach, cancel } = attachGraphGestures(el, {
      // A pan or zoom by hand stops a camera move in flight, where it is, and goes to the canvas
      // at once (input lands before the frame's callbacks, so this frame shows it). Past the
      // fit view a hand's zoom out is stretched (zoomFloor); its release flies back to it.
      panBy: d => { handMovedAt.current = performance.now(); liveFns.current.stopFlight(); viewRef.current = panBy(viewRef.current, d, boundsRef.current); applyView(); liveFns.current.viewChanged() },
      zoomAt: (at, f) => { handMovedAt.current = performance.now(); liveFns.current.stopFlight(); const v = viewRef.current, size = sizeRef.current; viewRef.current = zoomTo(v, size, at, stretchK(v.k, f, floorK(boundsRef.current, size), !reducedRef.current)); applyView(); liveFns.current.viewChanged() },
      release: () => { const to = !handHeld.current && animRef.current === null && restingView(viewRef.current, boundsRef.current, sizeRef.current); if (to) liveFns.current.flyTo(to) },
      hold: down => {
        handHeld.current = down; handMovedAt.current = performance.now()
        // A hand that lands stops a camera move and a settle under way; lifting it
        // starts the one settle that places the names again.
        if (down) { liveFns.current.stopFlight(); if (settleRef.current) clearTimeout(settleRef.current) }
        else liveFns.current.viewChanged()
      },
    }, {
      overNode: () => hoveredRef.current !== null,
      onBox: setBox,
      // A drag begun while the marks move means no picture; one begun at rest means the drawn one.
      onBoxStart: () => { const p = picRef.current.picture; boxOn.current = { shifts: p?.shifts, layout: drawnLayoutRef.current }; if (marksMove()) cancelGesture.current?.() },
      onClear: clearSelection,
      selectBox: () => touchSelectRef.current,
      onSelect: area => {
        // Marks that moved since the drag began, or another picture drawn: the box means neither.
        const on = boxOn.current, p0 = picRef.current.picture
        if (marksMove() || !on || on.shifts !== p0?.shifts || on.layout !== drawnLayoutRef.current) { clearSelection(); return }
        const b = screenRectToBox(viewRef.current, sizeRef.current, area); dimSink.current.mark(b)
        // A fresh box drops the standing pick at the lift, through the one clear: the dim, the chip and its actions all name this box.
        clearSelection()
        // The box took a drawn memory: the switch goes off here, at the lift, never when the count
        // is back, and the finger pans again. A box over nothing leaves it drawing, and dims nothing
        // while it is counted.
        const drawnDots = picRef.current.picture
        const took = !!drawnDots && boxHoldsDot(drawnDots, b, kindsRef.current, searchRef.current ? litRef.current?.set.glow : undefined)
        setLiftTook(took)
        if (touchSelectRef.current && took) setTouchSelect(false)
        // Counted at the revision on screen: a box drawn over a held picture is the old one's.
        const drawnLayout = drawnLayoutRef.current, askSearch = searchRef.current, askMode = modeRef.current
        const gen = ++selectGen.current, askKinds = kindsRef.current
        // Asked by disc: each disc the box meets, with the box moved back into the
        // build's frame by that disc's shift, so the server counts what is drawn in it.
        const p = picRef.current.picture
        const boxes = p ? discBoxes(p, b) : []
        dimBoxes.current = boxes
        const select = () => {
          // A box drawn over another build's held picture means that build's memories.
          if (!sameBuild(layoutRef.current, drawnLayout)) { clearSelection(); return }
          if (!boxes.length) { clearSelection(); return }
          setSelectPending(true)
          const stamp = picRef.current.forgetStamp()
          void api.memoryGraphSelect(store, boxes, askKinds, askSearch || undefined, askMode).then(r => {
            // Counted before a forget: the count may hold the memory; count again, writing nothing yet.
            if (picRef.current.startedBeforeForget(stamp)) { if (countIsCurrent(gen)) select(); return }
            // Under one build every other memory kept its place, so a count from a newer
            // placement (a memory written elsewhere since) is the same box: it is taken at
            // the layout the server counted under, which the hand-off names (`memory_edit` checks it).
            const { rows: count, other } = checkReply(drawnLayout, [r.layout], r.count)
            if (!takeSelection(gen, count && r.layout ? { boxes, layout: r.layout, count, kinds: askKinds, ...(askSearch ? { q: askSearch, mode: askMode } : {}) } : null)) return
            // Counted on another build: the box means other memories now; only Refresh brings that build.
            if (count === null) { clearSelection(); liveFns.current.relayout(other) }
          })
            .catch(error => {
              if (!takeSelection(gen, null)) return
              // The search already says meaning is not ready; a Retry here would only refuse again.
              if (askMode === 'meaning' && apiErrorCode(error) === 'meaning_unavailable') { setMeaningUnavailable(error); return }
              // Retry asks again only while this box is the selection.
              setLiveError({ error, retry: () => { if (takeSelection(gen, null)) select() } })
            })
        }
        select()
      },
    })
    cancelGesture.current = cancel
    const notePointer = (e: PointerEvent) => { touchInputRef.current = e.pointerType === 'touch' }
    // Capture runs before cosmos.gl's own pointerdown, which picks against the set shown now.
    const notePress = (e: PointerEvent) => { notePointer(e); pickedShownRef.current = shownRef.current; pressRef.current = { x: e.clientX, y: e.clientY, moved: 0, down: true } }
    // How far the press travels, on the window: a pan or a box drag may leave the canvas before it lifts.
    const noteTravel = (e: PointerEvent) => { const p = pressRef.current; if (p.down) p.moved = Math.max(p.moved, Math.hypot(e.clientX - p.x, e.clientY - p.y)) }
    const noteLift = () => { pressRef.current.down = false }
    el.addEventListener('pointerdown', notePress, true)
    el.addEventListener('pointermove', notePointer, true)
    window.addEventListener('pointermove', noteTravel, true)
    window.addEventListener('pointerup', noteLift, true)
    // Recolour live when the user switches light/dark (`<html data-theme>`).
    const themeObserver = new MutationObserver(() => {
      colorsRef.current = readGraphColors()
      activity.retheme()
      g.setConfigPartial({ backgroundColor: colorsRef.current.background, focusedPointRingColor: colorsRef.current.ring, hoveredPointRingColor: colorsRef.current.ring })
      liveFns.current.paint(); draw(); liveFns.current.placeOverlay()
    })
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    teardown = () => {
      activity.dispose(); activityRef.current = null
      detach(); cancelGesture.current = null; themeObserver.disconnect()
      el.removeEventListener('pointerdown', notePress, true); el.removeEventListener('pointermove', notePointer, true)
      window.removeEventListener('pointermove', noteTravel, true); window.removeEventListener('pointerup', noteLift, true)
      pickedShownRef.current = null
      g.destroy(); cosmosRef.current = null
      firstDrawRef.current = false; setDrawn(false)
      handedViewRef.current = null; drawnViewRef.current = null
      // destroy() ends a running motion with no signal: nothing waits on this graph.
      resetMotion()
    }
    }).catch(err => { if (!disposed) setCanvasError(err) })
    return () => {
      disposed = true
      teardown?.(); growth.stop()
      if (animRef.current !== null) { cancelAnimationFrame(animRef.current); animRef.current = null }
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current)
      frameRef.current = null
      if (settleRef.current) clearTimeout(settleRef.current)
      if (swapFrame.current !== null) clearTimeout(swapFrame.current)
      swapFrame.current = null
      generation.current++ // a fetch still in flight stops at its next page
    }
    // The canvas is built and fitted once per store; a later overview (new bounds after a
    // write or a rebuild) reaches it through refs and keeps the camera where the user put it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, store])

  // A new kind filter fetches its own nodes; the cache is kept per kind set.
  useEffect(() => {
    // Answers still in flight were asked for the old filter, and so were its lights,
    // even where the same clusters stay drawn.
    fetchGen.current++; clearSelection(); activityRef.current?.reset()
    if (cosmosRef.current) { liveFns.current.refreshShown(); liveFns.current.fetchVisible() }
  }, [clearSelection, kinds])

  // The canvas fills the window below it, follows its box, and keeps the view centred.
  useLayoutEffect(() => {
    const el = wrapRef.current
    if (!el) return
    let page: HTMLElement | null = el.parentElement
    while (page && !/(auto|scroll)/.test(getComputedStyle(page).overflowY)) page = page.parentElement
    // A hidden tab (Show in Memories) has no box to measure: it is fitted again when it shows.
    let unfitted = false
    const fit = () => {
      if (el.closest('[hidden]')) { unfitted = true; return }
      unfitted = false
      const bottom = page ? page.getBoundingClientRect().bottom : window.innerHeight
      setHeight(Math.max(canvasFloor(page ? page.clientHeight : window.innerHeight), Math.floor(bottom - el.getBoundingClientRect().top - 32)))
    }
    fit()
    window.addEventListener('resize', fit)
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      const c = canvasRef.current
      if (c && c.clientWidth > 0) { sizeRef.current = { width: c.clientWidth, height: c.clientHeight }; if (unfitted) fit() }
      setTick(t => t + 1)
    })
    if (canvasRef.current) observer?.observe(canvasRef.current)
    return () => { window.removeEventListener('resize', fit); observer?.disconnect() }
    // Entering or leaving full screen, and the page area's new size in it, fit it again.
  }, [ready, full.style?.top, full.style?.left, full.style?.width, full.style?.height])
  // A frame or a store that changed under a view at rest past the new fit view jumps to it; a move under way ends on its own floored target.
  useEffect(() => { const to = !handHeld.current && animRef.current === null && restingView(viewRef.current, boundsRef.current, sizeRef.current); if (to) viewRef.current = to; if (cosmosRef.current) viewChanged() }, [tick, viewChanged, overview?.bounds])

  // ---- search over every node, on the server -----------------------------------

  // A box counts what the search lights in one mode: another query or mode drops it.
  useEffect(() => { clearSelection() }, [clearSelection, searchInput, search, mode])
  /** The query the camera last fitted (search, mode, kinds), so a re-read of it does not fly. */
  const flownFor = useRef<string | null>(null)
  useEffect(() => { const t = setTimeout(() => setSearch(searchInput.trim()), SEARCH_DEBOUNCE_MS); return () => clearTimeout(t) }, [searchInput])
  useEffect(() => {
    if (!ready) return
    setMeaningUnavailable(null)
    if (!search) { setLit(null); flownFor.current = null; return }
    let live = true
    const stamp = picRef.current.forgetStamp()
    void api.memoryGraphSearch(store, search, { kinds, mode }).then(r => {
      if (!live) return
      // Asked before a forget: its matches and counts may still hold the memory; ask again.
      if (picRef.current.startedBeforeForget(stamp)) { setReloads(n => n + 1); return }
      // Another build: its places are not the picture's. The lights go and Refresh is due.
      const { rows: hits, other } = checkReply(layoutRef.current, [r.layout], r.matches)
      if (!hits) { setLit(null); liveFns.current.relayout(other); return }
      // Only hits the picture holds light, each where the picture draws it.
      const p = picRef.current.picture
      const matches = p ? picturedMatches(p, hits) : []
      setLit({ set: litFrom(matches), total: r.total, matches })
      // The camera fits what lit up, wherever in the store it is: for a new query
      // only. The same query read again over a swap updates the lights and leaves
      // the camera where the person put it.
      const asked = [search, mode, kinds?.join() ?? ''].join('\u0000')
      const fresh = flownFor.current !== asked
      flownFor.current = asked
      if (fresh && matches.length) {
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
        for (const m of matches) { x0 = Math.min(x0, m.x); y0 = Math.min(y0, m.y); x1 = Math.max(x1, m.x); y1 = Math.max(y1, m.y) }
        flyTo(fitBox([x0, y0, x1, y1], sizeRef.current, 64))
      }
    }).catch(error => {
      if (!live) return
      setLit(null)
      // As the list does: say the model is not ready and offer words instead.
      if (mode === 'meaning' && apiErrorCode(error) === 'meaning_unavailable') setMeaningUnavailable(error)
      else setLiveError({ error, retry: () => setReloads(n => n + 1) })
    })
    return () => { live = false }
  }, [search, mode, kinds, ready, store, flyTo, reloads, overview?.layout])
  // A drawn picture the server could not check stays drawn until the fresh read swaps in:
  // an opened detail then stays only when that picture holds its memory, as after a drop.
  useEffect(() => { if (pic.untrusts) keptThroughDrop.current = true }, [pic.untrusts])
  // The one new-picture path (dropped, or another build): nothing that held the old picture's ids stays.
  useNewPicture(pic.picture, pic.drops, () => {
    // A drop keeps the opened detail (its edit box and typed text) until the fresh
    // picture says whether it still holds that memory; a new build names every memory
    // anew, so it keeps the detail only while its edit box is open.
    if (!picRef.current.picture) keptThroughDrop.current = true
    else dropOpened(() => true)
    clearSelection(); setLit(null); flownFor.current = null; setReloads(n => n + 1); hoveredRef.current = null; hoverShownRef.current = false; setHover(null); setLabels([]) })

  /** Light the new set (or clear it): the dots light in the point shader, by
   *  rank (ActivityRunner.setSearch); here only the links between hits follow,
   *  over the same beat. At once with reduced motion. Names hide while it
   *  spreads and come back for the new set. */
  const fadeFrame = useRef<number | null>(null)
  useEffect(() => {
    const next = lit?.set ?? null
    if (fadeFrame.current !== null) { cancelAnimationFrame(fadeFrame.current); fadeFrame.current = null }
    activityRef.current?.setSearch(lit?.matches ?? null)
    // shortcut: a set that lands mid-fade starts from the one it was fading to;
    // blend from the drawn colours if that step ever shows.
    fadeRef.current = { from: fadeRef.current.to, to: next, t: reducedRef.current || !cosmosRef.current ? 1 : 0 }
    const repaint = () => { liveFns.current.paintLinks(); draw() }
    if (fadeRef.current.t >= 1) { repaint(); liveFns.current.placeOverlay(); return }
    setLabels([])
    const t0 = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, (now - t0) / SEARCH_DIM_MS)
      fadeRef.current = { ...fadeRef.current, t }
      repaint()
      if (t < 1) fadeFrame.current = requestAnimationFrame(step)
      else { fadeFrame.current = null; liveFns.current.placeOverlay() }
    }
    fadeFrame.current = requestAnimationFrame(step)
  }, [draw, lit, setLabels])
  useEffect(() => () => { if (fadeFrame.current !== null) cancelAnimationFrame(fadeFrame.current) }, [])
  // A face the page loads only once a label uses it (the semibold topic names)
  // measures as its fallback until then, which cuts those names short: measure
  // again once it is in.
  useEffect(() => {
    const fonts = typeof document === 'undefined' ? undefined : document.fonts
    const remeasure = () => { measureRef.current?.widths.clear(); liveFns.current.placeOverlay() }
    fonts?.addEventListener?.('loadingdone', remeasure)
    return () => fonts?.removeEventListener?.('loadingdone', remeasure)
  }, [])

  // ---- zoom controls: + and − about the centre, and fit the whole store ---------

  // A second press during a move zooms on from where the first one was going; flyTo stops it at the fit view.
  const zoomBy = (factor: number) => { const size = sizeRef.current, from = animRef.current !== null && flightTo.current ? flightTo.current : viewRef.current; flyTo(zoomAt(from, size, { x: size.width / 2, y: size.height / 2 }, factor)) }
  const fitAll = () => { if (boundsRef.current) flyTo(fitBox(boundsRef.current, sizeRef.current)) }

  // ---- keyboard: arrows move between the nodes on screen, Enter opens one ----------

  const onKey = (e: React.KeyboardEvent) => {
    // An IME's key (composing, or keyCode 229) is the IME's, not a move, an open or a zoom.
    if (imeKey(e.nativeEvent)) return
    const dirs: Record<string, Dir> = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' }
    const shown = shownRef.current, view = viewRef.current, size = sizeRef.current
    const items = shown.items.filter(n => liveMark(picRef.current.answering, n)).map(n => ({ id: n.id, at: toScreen(view, size, n) }))
    const onScreen = items.filter(p => p.at.x >= 0 && p.at.y >= 0 && p.at.x <= size.width && p.at.y <= size.height)
    // The topic names drawn on screen are targets too, before the dots: the walk starts
    // on the nearest name and goes name to name; from a dot it goes dot to dot. Each
    // falls back to the other where its own kind has nothing in that direction.
    const topics = drawnTopics()
    if (e.key in dirs) {
      e.preventDefault()
      const onTopic = topics.find(p => p.id === focusId), onDot = onScreen.find(p => p.id === focusId)
      const centre = { x: size.width / 2, y: size.height / 2 }
      const nearest = (set: typeof topics) => [...set].sort((a, b) => Math.hypot(a.at.x - centre.x, a.at.y - centre.y) - Math.hypot(b.at.x - centre.x, b.at.y - centre.y))[0]?.id ?? null
      const from = onTopic ?? onDot
      const [first, then] = onTopic ? [topics, onScreen] : [onScreen, topics]
      const next = from
        ? nextInDirection(first, from.at, dirs[e.key]) ?? nextInDirection(then, from.at, dirs[e.key])
        : nearest(topics) ?? nearest(onScreen)
      if (next) setFocusId(next)
    } else if (e.key === 'Enter' && focusId) {
      e.preventDefault()
      // A focused topic name flies into its topic, as a press on it does.
      if (topics.some(p => p.id === focusId)) { setFocusId(null); flyIntoTopic(focusId); return }
      const node = liveMark(picRef.current.answering, shown.items.find(x => x.id === focusId))
      if (node) openNode(node)
    } else if (e.key === 'Escape') { setFocusId(null); clearSelection() }
    else if (e.key === '+' || e.key === '=') { e.preventDefault(); zoomBy(1 / ZOOM_STEP) }
    else if (e.key === '-' || e.key === '_') { e.preventDefault(); zoomBy(ZOOM_STEP) }
    else if (e.key === '0') { e.preventDefault(); fitAll() }
  }
  useEffect(() => { focusRef.current = focusId; if (cosmosRef.current) { paint(); draw() } }, [draw, focusId, paint])
  /** Bumped when a focused dot's own title lands (`nameDot`). */
  const [focusNamed, setFocusNamed] = useState(0)
  const focusedText = useMemo(() => {
    if (!focusId) return ''
    // A topic name says its name and how many memories it holds.
    if (labelsRef.current.some(l => l.centred && l.id === focusId)) return topicLine(Number(focusId.slice(1))) ?? ''
    const node = liveMark(picRef.current.answering, shownRef.current.items.find(n => n.id === focusId))
    if (!node) return ''
    const label = node.label || picRef.current.detail(node.id)?.label || ''
    // No view read its title (a far view): its own is read, and said when it lands.
    if (!label) nameDot(node, () => setFocusNamed(n => n + 1))
    const topic = topicLine(node.cluster)
    return topic ? `${label} · ${topic}` : label
    // `tick` re-reads after the shown set changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusId, tick, languageGeneration, focusNamed, pic.answering])

  // ---- render ------------------------------------------------------------------

  /** A memory forgotten leaves the canvas at once, with its name and links, before any read. */
  const forgotten = useCallback((id: string) => { cacheRef.current.forget(id); if (cosmosRef.current) liveFns.current.refreshShown('tiles') }, [])
  /** A memory gone since the picture was read leaves it, here and in what is stored. */
  const gone = useCallback((id: string) => { forgotten(id); picRef.current.forget(id) }, [forgotten])
  // A memory forgotten anywhere leaves at the next check; an opened detail of one closes.
  // The fresh picture after a drop: the opened detail stays when it holds the memory,
  // or while its edit box is open (saving then meets the gone memory's own error).
  useEffect(() => {
    if (!keptThroughDrop.current || !pic.picture) return
    keptThroughDrop.current = false
    const held = pic.picture.ids
    dropOpened(o => !held.includes(o.id))
  }, [dropOpened, pic.picture])
  // The picture's first check answered: what was filtered out while it was pending
  // (every mark, through liveMark) is placed again: the names on the canvas (and so
  // the keyboard's topic targets), the held hover, and the focus line (its memo below).
  useEffect(() => {
    if (!pic.answering) return
    if (cosmosRef.current) liveFns.current.placeOverlay()
    const held = heldHoverRef.current; heldHoverRef.current = null; held?.()
  }, [pic.answering])
  useGoneCheck(pic.picture !== null, store, pic.checks, () => picRef.current.checkGone(), ids => { if (ids.length) { cacheRef.current.forgetAll(ids); if (cosmosRef.current) liveFns.current.refreshShown('tiles') } dropOpened(o => ids.includes(o.id)) })
  const openedNow = (o: OpenedMemory) => openedIn(picRef.current.picture, picRef.current.liveDetails(), layoutRef.current, o)
  // What the screen worked out from the picture is worked out again on a forget, here only.
  useForgetDerived(pic.forgets, {
    keptBox: () => {
      const kept = boxPickRef.current
      if (!kept) return
      if (!isIdPick(kept)) { recountBox(kept); return }
      // A forgotten memory leaves a Select all; the rest stays selected. None left clears it.
      const held = new Set(picRef.current.picture?.ids ?? [])
      const keep = kept.ids.map((id, i) => [id, i] as const).filter(([id]) => held.has(id)).map(([, i]) => i)
      if (keep.length === kept.ids.length) return
      if (!keep.length) { clearSelection(); return }
      takeSelection(++selectGen.current, { ...kept, ids: keep.map(i => kept.ids[i]), refs: keep.map(i => kept.refs[i]), items: keep.map(i => kept.items[i]), count: keep.length })
    },
    searchCount: () => { if (searchRef.current) setReloads(n => n + 1) },
    hoverAndFocus: () => { hoveredRef.current = null; hoverShownRef.current = false; setHover(null); setFocusId(null) },
    canvasNames: () => {
      // At once, before they are placed again: a memory name whose dot left, and
      // every topic name (a topic's name may hold the forgotten memory's words).
      const ids = new Set(picRef.current.picture?.ids ?? [])
      setLabels(labelsRef.current.filter(l => ids.has(l.id)))
      if (cosmosRef.current) liveFns.current.placeOverlay()
    },
  })
  /** Open a tapped memory. A dot drawn from the stored picture alone (no view
   *  read its record yet: a far view of a large store) is read at its place
   *  first: one that is not there is gone (or moved, and back at the next
   *  read), and leaves the picture with nothing opened. */
  const openNode = useCallback((node: GraphNodeRow, retried = false) => {
    // The latest tap wins: an answer to an earlier, slower one opens nothing. A retry is the same tap.
    const seq = retried ? tapSeq.current : ++tapSeq.current
    // The title the graph already draws for the dot (its name, its hover line), if a view read one.
    const label = node.label || picRef.current.detail(node.id)?.label || ''
    // A dot whose record a view already read opens at once with that title; the detail
    // reads the exact record again before it shows the record's own text, and one gone
    // since closes and leaves the picture (onForgotten).
    if (node.ref) { setOpened({ id: node.id, ref: node.ref, record: node.record, cluster: node.cluster, label, at: layoutRef.current }); return }
    // Read where the current picture places it, at the moment of the read, in the
    // build's frame (not where its disc is drawn): the pressed row may be from
    // before a swap that moved it. A dot the picture no longer holds opens nothing,
    // and a card still waiting for an earlier tap closes.
    const at = placeOf(picRef.current.picture, node.id)
    if (!at) { dropOpened(o => !o.ref); return }
    // The card opens at once with what the graph holds (its kind, and that title); it
    // asks for the record once the read below names it. An answer that opens nothing
    // closes this card, and only this one; a card the person closed meanwhile stays closed.
    setOpened({ id: node.id, ref: '', record: node.record, cluster: node.cluster, label, at: layoutRef.current })
    waitingTap.current = node.id
    const waiting = () => waitingTap.current === node.id
    const unopen = () => dropOpened(o => o.id === node.id && !o.ref)
    const e = 0.01
    const stamp = picRef.current.forgetStamp(), swap = picRef.current.swapStamp()
    readDetails(store, [at.x - e, at.y - e, at.x + e, at.y + e]).then(read => {
      const { rows, other } = checkReply(layoutRef.current, read.layouts, read.rows)
      liveFns.current.relayout(other)
      if (seq !== tapSeq.current || !waiting()) return
      // Read before a forget: asked again.
      if (picRef.current.startedBeforeForget(stamp)) { openRef.current(node); return }
      if (!rows) { unopen(); return }
      const fresh = rows.find(r => r.id === node.id)
      // Only an answer for the layout that gave the place, lacking it, says it is gone;
      // a build under way or a layout that moved says nothing about it, and it stays.
      if (!fresh) {
        const placed = checkReply(at.layout, read.layouts, rows).placed
        // A newer placement of this build moved the memory: the picture is read again, and
        // when that read ends this tap is tried once more at the memory's new place; the card waits.
        if (!placed && !retried) { movedTap.current = { seq, id: node.id }; picRef.current.refresh(); return }
        unopen()
        if (placed) gone(node.id)
        return
      }
      // The record opens either way: it is the server's now. Only the picture it was read for keeps it.
      picRef.current.addDetails([fresh], stamp, swap)
      setOpened({ id: fresh.id, ref: fresh.ref, record: fresh.record, cluster: node.cluster, label: fresh.label, at: layoutRef.current })
    }, (error: unknown) => { if (seq === tapSeq.current && waiting()) { unopen(); setLiveError({ error, retry: () => openNode(node) }) } })
  }, [gone, store, dropOpened])
  const openRef = useRef(openNode)
  openRef.current = openNode
  /** A memory as the picture holds it now: read for a view, drawn, or only placed (no title yet). */
  const rowOf = useCallback((id: string) => picRef.current.detail(id) ?? shownRef.current.items.find(n => n.id === id)
    ?? (placeOf(picRef.current.picture, id) ? { id, label: '' } as GraphNodeRow : undefined), [])
  const repaintFocus = useCallback(() => { activityRef.current?.setKept(searchKept(clickRef.current)); if (cosmosRef.current) { pickLinks(); paint(); draw() } }, [pickLinks, paint, draw])
  /** A standing Select all's memories, which the canvas keeps in colour until the selection clears. */
  const pickIds = useMemo(() => (isIdPick(picked) ? new Set(picked.ids) : null), [picked])
  // No canvas (WebGL failed): nothing to grow, and no frame loop to outlive the tab.
  const growLines = useCallback((open: boolean) => { if (open && cosmosRef.current) growth.start(reducedRef.current); else growth.stop() }, [growth])
  // Reduced motion turned on mid-growth: the lines are whole at once.
  useEffect(() => { if (reduced) growth.stop() }, [reduced, growth])
  const connected = useClickFocus({ openedId: opened?.id ?? null, dim: !lit && !picked && !selectPending && !box, pick: pickIds, rowOf, nameDot, focus: clickRef, repaint: repaintFocus, grow: growLines })
  /** The memory last opened from the card's list: its card takes the keyboard focus the pressed row had. */
  const pickedFromList = useRef<string | null>(null)
  // Any other open (a click on a dot, a close) is not from the list: its card leaves the focus where it is.
  useEffect(() => { if (!opened || opened.id !== pickedFromList.current) pickedFromList.current = null }, [opened])
  /** The Select all of the opened memory and every memory it links to, or null until every one of
   *  them has its record read (the list is complete only then; a partial set would not be "all").
   *  Null too past MANUAL_LIMIT memories in all: the server takes no more picks in one copy, nor
   *  refs in one list filter, so a larger set gets no button rather than one that does half.
   *  And null while a search is lit: that dims on its own, and one dim shows at a time. */
  const selectAllPick = (from: NonNullable<typeof opened>): GraphIdPick | null => {
    const ids = connected.ids
    if (lit || ids.length < 2 || ids.length > MANUAL_LIMIT || connected.rows.length !== ids.length - 1) return null
    const refs: string[] = [], items: GraphIdPick['items'] = []
    for (const id of ids) {
      const row = id === from.id ? from : picRef.current.detail(id)
      if (!row?.ref || !row.record?.id) return null
      refs.push(row.ref); items.push(row.record)
    }
    return { ids: [...ids], refs, items, count: ids.length }
  }
  /** Select all: the opened memory and its connected memories become the graph's selection, with
   *  the chip's count and actions. On a phone the sheet closes so the chip and the canvas show. */
  const selectAll = () => {
    const pick = opened && selectAllPick(opened)
    if (!pick) return
    cancelGesture.current?.(); setBox(null); dimBoxes.current = null
    takeSelection(++selectGen.current, pick)
    if (phone) dropOpened(() => true)
  }
  /** A press on a connected memory in the card: it opens as a click on its dot does, and the view moves to it. */
  const pickConnected = useCallback((id: string) => {
    const drawn = shownRef.current.items.find(n => n.id === id), row = picRef.current.detail(id) ?? drawn
    if (!row?.ref) return
    pickedFromList.current = id
    openRef.current(row)
    // Not drawn: where the picture draws it, its topic's shift included (placeOf is the server's frame, for reads).
    const pic = picRef.current.picture, placed = pic ? pictureRows(pic).find(r => r.id === id) : undefined
    const to = connectedView(drawn, placed, viewRef.current, sizeRef.current.width, phone ? 0 : PANEL_PX + 24)
    if (to) flyTo(to)
  }, [flyTo, phone])
  /** A tap whose dot had moved: tried once more when the read it started ends. */
  const movedTap = useRef<{ seq: number; id: string } | null>(null)
  useEffect(() => {
    const tap = movedTap.current
    if (!tap || pic.refreshing) return
    movedTap.current = null
    // Tried again only while its card still waits: one the person closed stays closed.
    const still = waitingTap.current === tap.id
    const row = pic.picture && tap.seq === tapSeq.current && still ? pictureRows(pic.picture).find(r => r.id === tap.id) : undefined
    if (row) openRef.current(row, true)
    // The memory is not in the picture read again: the card that waited for it closes.
    // A newer tap owns the card now (it may be on the same dot): it is left to that tap's read.
    else if (tap.seq === tapSeq.current) dropOpened(o => o.id === tap.id && !o.ref)
  }, [pic.picture, pic.refreshing, dropOpened])
  /** A memory edited in the detail: its one row is read again at its place for
   *  its new title and links. The picture is not read again; the search, which
   *  the edit may no longer match, is asked again where it is opened. */
  const rereadDot = useCallback((id: string) => {
    const at = placeOf(picRef.current.picture, id)
    if (!at) return
    const e = 0.01, x = at.x, y = at.y, stamp = picRef.current.forgetStamp(), swap = picRef.current.swapStamp()
    readDetails(store, [x - e, y - e, x + e, y + e]).then(read => {
      const { rows, other } = checkReply(layoutRef.current, read.layouts, read.rows)
      if (!rows) { liveFns.current.relayout(other); return }
      const fresh = rows.find(r => r.id === id)
      const took = fresh ? picRef.current.addDetails([fresh], stamp, swap) : false
      // Read before a forget or a swap: asked again.
      if (took === null) { rereadRef.current(id); return }
      if (took && cosmosRef.current) liveFns.current.detailsIn()
    }, error => { setLiveError({ error, retry: () => rereadRef.current(id) }) })
  }, [store])
  const rereadRef = useRef(rereadDot)
  rereadRef.current = rereadDot
  /** Read the picture again now; the drawn one stays until the swap. The search runs again with it. */
  const reload = () => {
    setLiveError(null)
    pic.refresh({ reconcile: true })
    setReloads(n => n + 1)
  }
  const failed = !overview && !!pic.error
  // A failure over something the person can use can be closed; a closed one stays gone for
  // that failure, and the next one shows. A failure that is all an area shows (the first read,
  // the canvas that could not start) is that area's state and has no close control.
  const [loadShown, closeLoad] = useClosable(pic.error, pic.refreshing)
  const controls = (counts: Record<string, number>, o: { hidden?: boolean }) => <GraphControls phone={phone} {...o}
    mode={mode} onMode={setMode} search={searchInput} onSearch={setSearchInput} kind={kind} counts={counts} onKind={k => { setKind(k); clearSelection() }} />
  /** A read that failed over a picture already drawn (or an empty one): it stays, and says so. */
  const loadError = <ErrorNotice askAgent testId="memory-graph-load-error" className="w-full" messagePlacement="below" onDismiss={closeLoad}
    // Over a drawn picture the title says how to bring it up to date; over an empty store, that nothing loaded.
    {...noticeText(i18nT(ready ? 'pages.overview.memoryGraphTab.refresh_failed' : 'pages.overview.memoryGraphTab.load_failed'), loadShown)}
    actions={<button type="button" aria-disabled={pic.refreshing || undefined} className="aria-disabled:opacity-50 aria-disabled:cursor-default" onClick={() => { if (!pic.refreshing) pic.refresh({ reconcile: true }) }}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</button>} />
  // The title never breaks inside itself. On a phone the age and Refresh always
  // have their own line under it, so a read's longer words in the age's slot
  // never wrap the row and move what is under it; wider, they wrap only when the
  // title row is too narrow for them.
  const name = <span className={phone ? 'inline-flex basis-full items-center gap-2 whitespace-nowrap' : 'inline-flex items-center gap-2 whitespace-nowrap'}><NetworkIcon className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.memory_graph')}</span>
  // One title row in every state, the Card's first child, so it is the same element
  // (and a grouped frame lifts it out of the box alike) in every state.
  const title = <CardTitle className="flex-wrap gap-y-1">
    {name}
    {/* Shown with the first frame of dots (never an age over an empty canvas), held unseen in its place until then. */}
    {overview && <span className={drawn || !ready || canvasError != null ? 'contents' : 'contents invisible'}><GraphAge savedAt={pic.picture?.savedAt} refreshing={pic.refreshing} bar={pic.bar} steps={pic.steps} due={pic.due} onRefresh={reload} /></span>}
    {/* After Refresh, the same bordered button with an icon only, over a drawn graph only: four corners, drawn
        inward while on. Its icons are sized, not `lucide-inline`: a grouped card's title hides those as
        decoration, and here the icon is all the button shows. Its hint opens below and to the right, inside
        the card (above, it would cross the card's top edge in full screen); a phone shows none. */}
    {ready && drawn && canvasError == null && <Btn data-testid="memory-graph-full-screen" className="shrink-0 self-stretch px-1.5"
      onClick={full.toggle} {...(phone || touch ? {} : { ...fullTip.tipHandlers, onFocus: (e: React.FocusEvent<HTMLElement>) => { if (keyboardFocused(e.currentTarget)) fullTip.tipHandlers.onFocus(e) } })} aria-label={fullName}>
      {full.on ? <Minimize size={14} aria-hidden="true" /> : <Maximize size={14} aria-hidden="true" />}
      {!(phone || touch) && <InstantTip tip={fullTip.tip} tipId={fullTip.tipId} className="w-max max-w-[min(20rem,calc(100vw-1rem))] break-words">{fullName}</InstantTip>}</Btn>}
  </CardTitle>
  // The opened detail, with its edit box and typed text, is mounted by its own state,
  // never by which state the page is in: one portal into one element (`detailHost`),
  // which every state's layout holds in place (`anchorDetail`). A re-read, a failed
  // read, an empty store or a dropped picture moves that element; nothing remounts.
  // One mount per open (keyed by the memory), so every open reads that memory again.
  const detail = opened && <MemoryGraphDetail key={opened.id} store={store} record={opened.record} nodeRef={opened.ref} label={opened.label} topic={topicLine(openedNow(opened)?.cluster ?? Number.NaN)} phone={phone} peekHost={peekHost} onPeek={setPeeking}
    related={connected.rows.length ? <ConnectedMemories rows={connected.rows} onPick={pickConnected} onSelectAll={selectAllPick(opened) ? selectAll : undefined} /> : undefined} focusOnOpen={pickedFromList.current === opened.id}
    top={columnPx > 0 ? 12 + columnPx + 8 : undefined}
    onClose={() => { editingRef.current = false; setOpened(null) }} onEditing={open => { editingRef.current = open }}
    // Not found in the drawn picture (a rebuild named it anew): the picture is read again, without it.
    onForgotten={() => { const now = openedNow(opened); gone(now ? now.id : opened.id); if (!now) pic.refresh() }}
    onEdited={() => { picRef.current.edited(); const now = openedNow(opened); if (now) rereadDot(now.id); else pic.refresh() }} />
  const withDetail = (tree: React.ReactNode) => <>{tree}{createPortal(detail || null, detailHost)}</>
  /** Where the detail sits when no graph is drawn: room for its panel while one is open. */
  const detailRoom = <div ref={anchorDetail} className="relative" style={opened ? { minHeight: height } : undefined} />
  // A first read that failed, with nothing stored to draw. A failed background read keeps the picture and says so above it.
  const loadFailure = noticeText(i18nT('pages.overview.memoryGraphTab.load_failed'), pic.error)
  if (failed) return withDetail(<Card>{title}<div className="mb-3 flex flex-col items-start gap-2">
    {pic.refreshing ? <GraphLoading progress={pic.bar} steps={pic.steps} />
      : <ErrorNotice askAgent testId="memory-graph-load-error" {...loadFailure} messagePlacement="below" className="w-full" />}
    <HiddenWhileWaiting message={loadFailure.message}><Btn className="aria-disabled:opacity-30 aria-disabled:cursor-default" aria-disabled={pic.refreshing || undefined} onClick={() => { if (!pic.refreshing) pic.refresh({ reconcile: true }) }}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</Btn></HiddenWhileWaiting>
  </div>{detailRoom}</Card>)
  // The full-page bar: only a first open with nothing stored, once that is known.
  // While the browser's store has not answered: the title alone.
  // A drawn picture is never replaced by this bar: a read over it swaps in place.
  if (!overview) return withDetail(<Card>{title}{!pic.looking && <GraphLoading progress={pic.bar} steps={pic.steps} />}{detailRoom}</Card>)
  if (!ready) return withDetail(<Card>{title}{loadShown != null && <div className="mb-3">{loadError}</div>}<p className="text-muted text-sm">{i18nT('pages.overview.memoryGraphTab.no_memory_data_to_visualize_add_preferences_proj')}</p>{detailRoom}</Card>)

  const counts = { fact: totals.fact || 0, directive: totals.lesson || 0, episode: totals.episode || 0 }
  // Until the canvas's first frame of dots the controls hold their place unseen
  // and the wait shows over the canvas (it enters after 300 ms, so a quick return shows none).
  const held = !drawn && canvasError == null
  /** The height kept free at the graph area's bottom: the zoom controls, and the select line over them while it shows. */
  // An open panel on a wide screen: the column stands beside it when the canvas has room for both
  // (676 px: 12 + NOTICES_MIN_PX + PANEL_PX + 24); narrower, the column takes the full width and the
  // panel starts under it, so no notice covers the panel's title, close, Edit or Forget.
  const besidePanel = !!opened && !phone && sizeRef.current.width >= 12 + NOTICES_MIN_PX + PANEL_PX + 24
  const abovePanel = !!opened && !phone && !besidePanel
  const keptFree = (size: { width: number; height: number }) => Math.max(CONTROLS_BOX(size, touch).height, touchSelect ? size.height - SELECT_HINT_BOX(size, touch).y : 0)
  // In full screen the card covers the page area (`full.style`); `full.hold` keeps its room in the page.
  return withDetail(<div style={full.hold}><div ref={fullRef} style={full.style} data-testid="memory-graph-full"
    {...(full.on ? { role: 'region', 'aria-label': i18nT('pages.overview.memoryGraphTab.memory_graph'), className: 'z-40 overflow-auto bg-bg px-3 pt-3 md:px-5' } : {})}><Card className="mb-0 max-w-none">
    {title}
    {/* Held in place unseen under a phone's small card: the typed search and the kind stay as they were. */}
    <div ref={setPeekHost} className="relative mb-3">{controls(counts, { hidden: held || peeking })}</div>
    <div ref={wrapRef} className="relative">
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- role="application" is the graph's own keyboard surface (arrows move between memories, Enter opens one), like CanvasEditor's */}
      <div key="canvas" ref={canvasRef} tabIndex={0} role="application" aria-roledescription={i18nT('pages.overview.memoryGraphTab.memory_graph')}
        aria-label={i18nT('pages.overview.memoryGraphTab.memory_graph')} aria-describedby="memory-graph-keys"
        onKeyDown={onKey} onBlur={() => setFocusId(null)} data-testid="memory-graph-canvas"
        className={`relative w-full overflow-hidden rounded-md border ${touchSelect ? 'border-accent' : 'border-border'} bg-bg-elevated focus-ring`}
        style={touch ? { height, transition: 'none' } : { height }} />
      <p id="memory-graph-keys" className="sr-only">{i18nT('pages.overview.memoryGraphTab.keyboard_hint')}</p>
      <p className="sr-only" aria-live="polite">{focusedText}</p>
      {/* inset-px: the canvas's border, so the overlay's origin is the drawing's. */}
      <div aria-hidden="true" className="pointer-events-none absolute inset-px overflow-hidden">
        {canvasError == null && <GraphLabels sink={labelSink} initial={labelsRef} track={trackLabel} focused={focusId} kept={pickIds ?? (opened && shownRef.current.items.some(x => x.id === opened.id) ? connected.kept : null)} />}
        <SelectionDim sink={dimSink} on={!box && ((picked !== null && !isIdPick(picked)) || (selectPending && liftTook))} view={viewRef} size={sizeRef} />
        {hover && <GraphLabel label={hover} reduced testId="memory-graph-hover" />}
        {box && <div data-testid="memory-graph-box" className="absolute rounded-sm border border-accent bg-[color-mix(in_srgb,var(--accent)_12%,transparent)]" style={{ left: box.x, top: box.y, width: box.width, height: box.height }} />}
      </div>
      {held && <div className="pointer-events-none absolute inset-x-4 top-4 animate-rise-late"><GraphLoading /></div>}
      {drawn && canvasError == null && touchSelect && <p id="memory-graph-select-hint" data-testid="memory-graph-select-hint" className={`pointer-events-none absolute m-0 rounded-md border border-border bg-card px-2 py-1 text-[12px] text-text shadow-sm ${touch ? 'bottom-[58px] right-2 max-w-[calc(100%-16px)]' : 'bottom-3 left-3'}`}>{i18nT('pages.overview.memoryGraphTab.select_drag_hint')}</p>}
      {drawn && canvasError == null && <GraphViewControls onFit={fitAll} onZoom={zoomBy} outOff={outOff} touch={touch} select={{ on: touchSelect, toggle: () => setTouchSelect(on => !on), describedBy: touchSelect ? 'memory-graph-select-hint' : undefined }} />}
      {/* The opened detail sits here when the graph is shown (see `detailHost`). */}
      <div ref={anchorDetail} />
      <GraphNotices right={besidePanel ? PANEL_PX + 24 : 12} onHeight={abovePanel ? setColumnPx : undefined}
        below={abovePanel ? sizeRef.current.height / 2 : drawn && canvasError == null ? keptFree(sizeRef.current) + 8 : 12}
        meaning={meaningUnavailable != null ? { error: meaningUnavailable, onWords: () => setMode('words'), onClose: () => setMeaningUnavailable(null) } : null}
        live={liveError && { error: liveError.error, onRetry: () => { const { retry } = liveError; setLiveError(null); retry() }, onClose: () => setLiveError(null) }}
        canvas={canvasError != null ? { error: canvasError } : null}>
        <GraphBoxStatus store={store || 'default'} litTotal={lit ? lit.total : null} picked={picked} pending={selectPending} touch={touch} onClear={clearSelection}
          // A Select all names its records: the list shows exactly those, and Copy sends them as picks.
          onShow={jump ? pick => (isIdPick(pick) ? jump(pick.refs) : jump([], undefined, pick)) : undefined} copying={copy.running} onCopy={(target, pick) => {
            clearSelection()
            void copy.start(target, isIdPick(pick) ? { items: pick.items } : { selection: boxSelection(pick), count: pick.count })
          }} />
        {copy.status && <Over>{copy.status}</Over>}
        {/* A failed read over a drawn picture (timed, Refresh or Retry) says so until a read lands or it is closed. */}
        {loadShown != null && <Over>{loadError}</Over>}
      </GraphNotices>
    </div>
  </Card></div></div>)
}

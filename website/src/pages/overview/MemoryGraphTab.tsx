import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import { Circle, Maximize2, Minus, Network as NetworkIcon, Plus, RefreshCw, Square, Triangle } from 'lucide-react'
import type { Graph as CosmosGraph } from '@cosmos.gl/graph'
import { api } from '../../api/client'
import type { GraphBbox, GraphKind, GraphNodeRow } from '../../api/client/memory'
import { Card, CardTitle, Btn, IconButton, IconButtonGroup } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { errMessage } from '../../utils/thunkError'
import { queryReadFailed } from '../../utils/queryReadFailed'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useJumpToMemories, type GraphBoxPick } from './memoryPage/memoryJump'
import { MEMORY_PAGE_POLL_MS } from './memoryPage/useReturnCount'
import { CopyToMenu, boxSelection, useMemoryCopy } from './memoryPage/MemoryCopyTo'
import { MemoryGraphDetail } from './memoryPage/MemoryGraphDetail'
import { KindPills } from './memoryPage/KindPills'
import { SearchModeSwitch } from './memoryPage/MemoryListParts'
import type { KindTab, SearchMode } from './memoryPage/memoryListView'
import { attachGraphGestures, type Box } from './memoryGraphGestures'
import {
  FETCH_MARGIN, LABEL_PX, MAX_LABELS, LINK_BUDGET, TOPIC_LINE_HEIGHT, labelGrid, topicLinePx, topicLinesFor, topicOrder, canvasLabel, memoryLines, contains, dotPxAt, drawnLinks, fitBox, linkAlpha, linkLevel, linkRule, linksInView, viewInk, hubLinkAlpha, topicLinks, withTopicLinks, labelBudget, zoomFromFit, nextInDirection, panBy, placeLabels, scanOnScreen, screenRectToBox, drawnInBox, DRAW_MARGIN, followOffset,
  morphStart, toScreen, visibleBox, zoomAt, type Dir, type DrawnLink, type LabelCandidate, type PlacedLabel, type ScreenMark, type Size, type TopicAnchor, type View,
} from './memoryGraph/graphView'
import { NodeCache, PAGE_ROWS, gridStep, sameBuild, tilesFor } from './memoryGraph/nodeCache'
import { KIND_SHAPE, KIND_SIZE, readGraphColors, topicColors, type GraphColors } from './memoryGraph/graphColors'
import { silenceCosmosZoom } from './memoryGraph/cosmosZoom'
import { GraphLoading } from './memoryGraph/GraphLoading'
import { graphBuildSteps } from './memoryGraph/graphBuildSteps'
import { ActivityRunner, LINK_BOW, MEMORY_ACTIVITY_EVENT, type ActivityFrame } from './memoryGraph/graphActivityRunner'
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

/** Smallest canvas height; otherwise it fills the window below its toolbar. */
const MIN_CANVAS = 420
/** The dashboard's standard motion: a camera move, a fade into a lit set. */
export const MOTION_MS = 250
export const SEARCH_DEBOUNCE_MS = 300
/** Past this many nodes on screen, labels name topics rather than memories. */
const DENSE_LABELS = 300
/** A topic name stays through a settle while its topic is at least this wide on screen (CSS px). */
const KEEP_TOPIC_PX = 24
/** Rank added to a name already shown, so a settle keeps it before it adds others. */
const KEEP_RANK = 1e6
/** A faded experience never drops below this opacity, so it stays findable. */
const MIN_ALPHA = 0.45
/** Place replacement labels this long after the view stops moving. */
const SETTLE_MS = 120
/** Tiles that arrive within this long of each other join the drawing together. */
const SWAP_MS = 250
/** A re-read store moves its marks to their new places over this long. */
export const MORPH_MS = 900
/** A motion whose end cosmos.gl has not reported this long after its own length is ended by the tab. */
export const MOTION_GRACE_MS = 250
/** Which change of the shown set wins while one waits for a motion. */
const REFRESH_RANK = { camera: 0, tiles: 1, reset: 2 } as const
/** Longest the last picture is kept while a re-read's tiles come in. */
const HOLD_MAX_MS = 15_000
/** About how often the tab reads all its memories again whatever the `revision`
 *  says, checked at each poll on the tab's own clock, which runs only while the
 *  tab does. That read asks the server to reconcile first, so a write that
 *  bypasses Kiro Crew's own memory writers shows within it. */
const REREAD_AFTER_MS = 10 * 60_000
/** Tile reads in flight at once. */
const FETCH_LANES = 4
/** The zoom controls' corner (bottom-3 right-3, Fit above a vertical +/− group),
 *  kept clear of labels so none is drawn under a button. */
const CONTROLS_BOX = (size: Size) => ({ x: size.width - 60, y: size.height - 160, width: 60, height: 160 })
/** The "Hold Space to pan" line's corner (bottom-3 left-3), kept clear of labels too. */
const PAN_HINT_BOX = (size: Size) => ({ x: 0, y: size.height - 44, width: 200, height: 44 })
/** Zoom step of the + and − buttons and keys. */
const ZOOM_STEP = 1.6
/** On-screen link length (CSS px) where a link starts to fade, and where it is a trace. */
const LINK_NEAR_PX = 60
const LINK_FAR_PX = 220
/** What cosmos.gl keeps of a link longer on screen than LINK_FAR_PX. */
const LINK_TRACE = 0.6
/** cosmos.gl's default `spaceSize`; its transform is centred on half of it. */
const COSMOS_SPACE = 4096

const TAB_KIND: Record<Exclude<KindTab, 'all'>, GraphKind> = { fact: 'fact', directive: 'lesson', episode: 'episode' }
/** Each kind pill's mark: the shape its memories are drawn as, so the pills are the key. */
// Filled, with a round stroke join, so the square and triangle corners are rounded
// like the canvas marks (scripts/cosmos-rounded-marks.mjs).
const MARK = { size: 10, strokeWidth: 3, fill: 'currentColor', strokeLinejoin: 'round', className: 'shrink-0 text-muted', 'aria-hidden': true } as const
const KIND_MARKS: Partial<Record<KindTab, React.ReactNode>> = {
  fact: <Circle {...MARK} />,
  directive: <Square {...MARK} />,
  episode: <Triangle {...MARK} />,
}
/** A topic's name size, the same for every topic: 13 px on a phone-wide canvas, 15 wider. */
const topicPx = (width: number) => (width < 600 ? 13 : 15)

/** The memories handed to the canvas, in the order cosmos.gl indexes them. */
type Shown = { items: GraphNodeRow[] }

type Tile = { key: string; box: GraphBbox }
/** cosmos.gl with this repo's patch (scripts/cosmos-graph-activity.mjs). */
type PatchedGraph = CosmosGraph & { setLinkColorsNow: (colors: Float32Array) => boolean }

/** A memory's dot size for the view: smallest with the whole store in view. */
const dotPx = (view: View, size: Size, bounds: GraphBbox | undefined) => dotPxAt(zoomFromFit(view, size, bounds))

/**
 * The tiles to read, keyed by filter, on one fixed grid per layout. A store of
 * one page is one read; a larger one is read whole, in parallel tiles, so a pan
 * or zoom never reaches an unread place, whatever its size. `inView` keeps only
 * the tiles the view touches: the ones a new build's held picture waits for.
 */
function neededTiles(view: View, size: Size, kinds: string[] | undefined, bounds: GraphBbox | undefined, total: number, inView: boolean) {
  const kindKey = kinds?.join(',') || 'all'
  if (!bounds) return { kindKey, tiles: [] as Tile[] }
  if (total <= PAGE_ROWS) return { kindKey, tiles: [{ key: 'whole', box: bounds }] }
  // The whole store is read from its bounds, wherever the camera is: a camera left
  // outside bounds that shrank (memories forgotten elsewhere) still gets every tile
  // read again, so no tile it held keeps a memory that is gone.
  if (!inView) return { kindKey, tiles: tilesFor(bounds, gridStep(bounds)) }
  const seen = visibleBox(view, size, 0)
  // Tiles outside the layout hold nothing and are never read.
  const clip: GraphBbox = [Math.max(seen[0], bounds[0]), Math.max(seen[1], bounds[1]), Math.min(seen[2], bounds[2]), Math.min(seen[3], bounds[3])]
  if (clip[0] > clip[2] || clip[1] > clip[3]) return { kindKey, tiles: [] as Tile[] }
  return { kindKey, tiles: tilesFor(clip, gridStep(bounds)) }
}

/** The last store's tiles, kept while the tab is unmounted (the page left in the
 *  app, then opened again): a return draws every dot it knew at once and reads
 *  each tile again in place. One store at a time, so it holds at most what that
 *  store's tab held; leaving a different store's tab replaces it, a new build
 *  drops it on the return, and a page reload starts empty. */
let keptTiles: { store: string; cache: NodeCache; layout: string | undefined; goneAt: string | undefined } | null = null
/** Forget the kept tiles: each test starts from an empty tab. */
export const dropKeptTiles = () => { keptTiles = null }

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
  // A return to the tab draws every tile it already read at once (`keptTiles`).
  const [firstCache] = useState(() => (keptTiles?.store === store ? keptTiles : null))
  const cacheRef = useRef(firstCache?.cache ?? new NodeCache())
  /** The overview's `gone_at` the cache's rows are current to: the next overview
   *  names every memory that left since (`gone_since`). A kept cache with none
   *  sends one the server cannot answer, so it is dropped and read again. */
  const goneAtRef = useRef(firstCache ? firstCache.goneAt ?? '' : undefined)
  /** A kept cache is drawn at once but acts on nothing (no title, open or focus)
   *  until this mount's first overview has dropped what left while it was away. */
  const confirmedRef = useRef(!firstCache)
  /** When this mount began: a cached overview from before it confirms nothing. */
  const [mountedAt] = useState(() => Date.now())
  const colorsRef = useRef<GraphColors | null>(null)
  const hoveredRef = useRef<number | null>(null)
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
  // A touch screen has no Space key: one finger pans there.
  const touch = useIsTouchDevice()
  const touchRef = useRef(touch)
  touchRef.current = touch
  /** Whether the last pointer on the canvas was a finger (a touch laptop has both). */
  const touchInputRef = useRef(false)
  const reducedRef = useRef(reduced)
  reducedRef.current = reduced
  const jump = useJumpToMemories()
  /** The memory a tap or Enter opened, shown over the graph (MemoryGraphDetail). */
  const [opened, setOpened] = useState<Pick<GraphNodeRow, 'id' | 'ref' | 'record' | 'cluster'> | null>(null)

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
  const [picked, setPicked] = useState<GraphBoxPick | null>(null)
  const copy = useMemoryCopy(store)
  const [selectPending, setSelectPending] = useState(false)
  const cancelGesture = useRef<(() => void) | null>(null)
  /** Bumped when a box count in flight no longer matches what is on screen. */
  const selectGen = useRef(0)
  /** A box counted under a placement newer than the overview's: counted once more
   *  when the overview read it asked for lands. */
  const retrySelect = useRef<{ gen: number; run: () => void } | null>(null)
  /** The one check of a count's generation: nothing cleared or replaced the
   *  selection since the count was asked (`gen` was `selectGen` then). */
  const countIsCurrent = useCallback((gen: number) => gen === selectGen.current, [])
  /** The one writer of a count's answer: a stale answer does nothing and returns
   *  false; a current one ends the count and writes the selection. */
  const takeSelection = useCallback((gen: number, pick: GraphBoxPick | null) => {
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
  }, [])
  // Escape cancels a drag, a pending count or a selection through the shared stack.
  useEscapeLayer(picked !== null || box !== null || selectPending, clearSelection)
  // Escape closes an opened memory first; the graph behind it keeps its view.
  useEscapeLayer(opened !== null, () => setOpened(null))
  /** The names on the canvas live in their own layer (GraphLabels): placing them
   *  re-renders only that layer, not the whole tab, which cost a settle 100+ ms. */
  const labelsRef = useRef<PlacedLabel[]>([])
  const labelSink = useRef<(labels: PlacedLabel[]) => void>(() => {})
  /** The camera each name was placed under, and its element: between placements a
   *  name rides the live camera, so it stays on its cluster in the frame the marks move. */
  const labelViews = useRef(new WeakMap<PlacedLabel, View>())
  const labelEls = useRef(new Map<PlacedLabel, HTMLElement>())
  /** Where a placed name is drawn now, and whether it shows. The name rides its
   *  point: a title beside its mark keeps its screen gap from it. A name is placed
   *  under the newest view; each move after that follows the camera the marks were
   *  drawn with (the newest view before a graph's first draw), so in a frame both
   *  layers stand on the same camera. A name the move carries past the canvas edge
   *  fades out instead of showing cut (the settle places it whole again), and a name
   *  the last placement dropped is hidden too, whether or not its fade-out has run.
   *  Drawing and a press on a name both read this, so only a shown name takes a press. */
  const labelDrawn = useCallback((l: PlacedLabel) => {
    const from = labelViews.current.get(l)
    if (!from) return null
    const size = sizeRef.current
    const d = followOffset(from, drawnViewRef.current ?? viewRef.current, size, l.at)
    const x = l.box.x + d.x, y = l.box.y + d.y
    const out = x < 0 || y < 0 || x + l.box.width > size.width || y + l.box.height > size.height
    return { d, x, y, shown: !out && labelsRef.current.includes(l) }
  }, [])
  const followLabel = useCallback((l: PlacedLabel, el: HTMLElement) => {
    const at = labelDrawn(l)
    if (!at) return
    el.style.translate = `${at.d.x}px ${at.d.y}px`
    el.style.filter = at.shown ? '' : 'opacity(0)'
  }, [labelDrawn])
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
  const flyIntoTopicAt = useCallback((e: MouseEvent) => {
    const el = canvasRef.current
    if (!el) return false
    const r = el.getBoundingClientRect()
    const x = e.clientX - r.left - el.clientLeft, y = e.clientY - r.top - el.clientTop
    for (const l of labelsRef.current) {
      // Topic names are the centred labels; a memory's title is not.
      if (!l.centred) continue
      // A name clipped by the canvas edge is not drawn, so a press goes to what is under it.
      const at = labelDrawn(l) ?? { x: l.box.x, y: l.box.y, shown: labelsRef.current.includes(l) }
      if (!at.shown) continue
      const bx = at.x, by = at.y
      if (x < bx || y < by || x > bx + l.box.width || y > by + l.box.height) continue
      const c = clustersRef.current.find(t => `c${t.id}` === l.id)
      if (!c) continue
      liveFns.current.flyTo(fitBox([c.x - c.r, c.y - c.r, c.x + c.r, c.y + c.r], sizeRef.current))
      return true
    }
    return false
  }, [labelDrawn])
  const [hover, setHover] = useState<PlacedLabel | null>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  const focusRef = useRef(focusId)
  focusRef.current = focusId
  const [tick, setTick] = useState(0)
  /** A node, search or box read that failed, with the step that tries it again. */
  const [liveError, setLiveError] = useState<{ error: unknown; retry: () => void; tiles?: true } | null>(null)
  /** The first read of the store is under way: the tab's loading line shows over
   *  the canvas until that pass ends. A re-read with memories drawn shows nothing. */
  const [firstRead, setFirstRead] = useState(!firstCache)
  /** The canvas could not load or start (no WebGL, a failed chunk). */
  const [canvasError, setCanvasError] = useState<unknown>(null)
  /** Bumped by Refresh, so the search runs again too. */
  const [reloads, setReloads] = useState(0)

  /** The next overview read asks the server to reconcile first: set by Refresh
   *  and the periodic full re-read, never by a plain poll. */
  const reconcileRef = useRef(false)
  const overviewRead = useQuery({
    queryKey: ['memory-graph', 'overview', store],
    queryFn: () => {
      const since = goneAtRef.current === undefined ? {} : { goneSince: goneAtRef.current }
      if (!reconcileRef.current) return goneAtRef.current === undefined ? api.memoryGraphOverview(store) : api.memoryGraphOverview(store, since)
      // Cleared once answered, so a read that was cancelled and asked again still asks.
      return api.memoryGraphOverview(store, { reconcile: true, ...since }).then(r => { reconcileRef.current = false; return r })
    },
    // The first open of a store starts its layout build: check again until it is in.
    // Then every MEMORY_PAGE_POLL_MS while the tab is shown, so a memory forgotten
    // anywhere leaves the picture (`gone`) however the tile reads are going.
    refetchInterval: q => (q.state.data?.status === 'building' ? 1000 : MEMORY_PAGE_POLL_MS),
    // A return to the tab asks at once, however fresh the cached answer: the kept
    // picture acts on nothing until an overview of this mount names what left.
    refetchOnMount: 'always',
  })
  const { data: overview, isError, error, isFetching, refetch } = overviewRead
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
  /** When the tab last started reading all its memories (the tab's one clock). */
  const readAtRef = useRef(0)
  /** A tile has arrived and can be drawn, read before the last store change or not. */
  const tileCached = useCallback((kindKey: string, t: Tile) => cacheRef.current.has(`${kindKey}|${t.key}`), [])

  // ---- drawing -------------------------------------------------------------

  /** The position motion the current graph runs (a new build's morph):
   *  whether one runs, the draw, the change of the shown set and the names a re-read's
   *  morph took down (they wait for its end), the places it moves to and how long it
   *  takes, and its two timers. Set from cosmos.gl's onTransitionStart/End; reset with
   *  the graph (resetMotion). */
  const motionRef = useRef<{ running: boolean; waiting: boolean; refresh: 'camera' | 'tiles' | 'reset' | null; names: Set<string> | null; final: Float32Array | null; ms: number; deadline: number | null; release: number | null }>(
    { running: false, waiting: false, refresh: null, names: null, final: null, ms: 0, deadline: null, release: null })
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
    // A topic is named over its cluster in a deeper shade of the cluster's colour, as data maps do.
    const tint = topicColors(clusters, boundsRef.current, colorsRef.current?.dark ?? false).text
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
        return { id: `c${c.id}`, at: a.at, anchor: a.id, text: lines.join(' '), lines, rank: -order[i] + (keep ? KEEP_RANK : 0), kept: keep, px, color: tint.get(c.id), centred: true, room: 2 * c.r * view.k }
      })
    }
    let cands: LabelCandidate[]
    let marks: ScreenMark[] = []
    // A topic's name stands on one of its memories on screen: its centre may
    // lie between them (a small topic's, or any zoomed in close).
    const markPx = dotPx(view, size, boundsRef.current)
    // Only what is on screen is counted and named: cutting a label for each of
    // tens of thousands of memories cost a settle hundreds of ms on a phone.
    // While a set is lit, only its hits are named.
    const scan = scanOnScreen(shown.items, view, size, new Map(clusters.map(c => [c.id, toScreen(view, size, c)])), topicAnchorRef.current, DENSE_LABELS + 1, lit ? n => !lit.glow.has(n.id) : undefined)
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
    const avoid = touchRef.current ? [CONTROLS_BOX(size)] : [CONTROLS_BOX(size), PAN_HINT_BOX(size)]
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
   *  in view and stronger zoomed in; a hovered or focused memory's own links lit
   *  and the rest dimmed. A zoom frame (`zoomFrame`) sends them with no
   *  `render()`, which would run cosmos.gl's whole data update on every frame
   *  and cut short a running motion; every other caller renders after. */
  const paintLinks = useCallback((zoomFrame = false) => {
    const g = cosmosRef.current, colors = colorsRef.current
    if (!g || !colors) return
    const links = linksRef.current, shown = shownRef.current
    const zoom = zoomFromFit(viewRef.current, sizeRef.current, boundsRef.current)
    const topic = topicColors(clustersRef.current, boundsRef.current, colors.dark).dot
    const focusIndex = focusRef.current ? shown.items.findIndex(x => x.id === focusRef.current) : -1
    const at = hoveredRef.current ?? (focusIndex >= 0 ? focusIndex : null)
    const { from, to, t } = fadeRef.current, e = easeOut(t)
    const rgba = new Float32Array(links.length * 4)
    links.forEach((l, i) => {
      const rgb = topic.get(l.cluster) ?? colors.unclustered
      let alpha: number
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
      rgba[i * 4] = rgb[0]; rgba[i * 4 + 1] = rgb[1]; rgba[i * 4 + 2] = rgb[2]; rgba[i * 4 + 3] = alpha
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
    linksRef.current = links
    const pairs = new Float32Array(links.length * 2)
    links.forEach((l, i) => { pairs[i * 2] = l.a; pairs[i * 2 + 1] = l.b })
    g.setLinks(pairs)
    g.setLinkWidths(new Float32Array(links.length).fill(1))
    paintLinks()
  }, [paintLinks])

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
    // Each topic's dots ink a fixed share of its round on screen: light where they pile up, solid once zoomed in.
    const ink = viewInk(clustersRef.current, nodePx, viewRef.current.k)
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
    shown.items.forEach((node, i) => {
      shapes[i] = KIND_SHAPE[node.kind]
      const rgb = topic.get(node.cluster) ?? colors.unclustered
      // An experience fades with recall's weight for it; facts and lessons do
      // not. The zoom's ink multiplies this in the shader (scaleMarks).
      const alpha = node.kind === 'episode' ? Math.max(MIN_ALPHA, Math.min(1, node.weight)) : 1
      rgba[i * 4] = rgb[0]; rgba[i * 4 + 1] = rgb[1]; rgba[i * 4 + 2] = rgb[2]; rgba[i * 4 + 3] = alpha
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
    // After a new build, the last picture stays until every tile in view is
    // back, so the graph never shows a few tiles of the whole; then each mark
    // moves from where it was. A change under one build needs no hold: its tiles
    // stay drawn and each is replaced as its read lands.
    const hold = holdRef.current
    if (hold && performance.now() - hold.at < HOLD_MAX_MS && !tiles.tiles.every(cached)) return false
    holdRef.current = null
    // Lights index the drawn memories of one build: another build's marks start dark.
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
  const inflight = useRef(new Set<string>())
  /** Tiles whose latest read failed, each with its notice; a tile leaves when a read of it lands. */
  const failedTiles = useRef(new Map<string, NonNullable<typeof liveError>>())
  /** The tile notice shows while a failed tile is in view, old dots drawn or not. */
  const settleTileNotice = useCallback((newFailure?: string) => {
    const visible = neededTiles(viewRef.current, sizeRef.current, kindsRef.current, boundsRef.current, totalRef.current, true)
    const keys = visible.tiles.map(t => `${visible.kindKey}|${t.key}`)
    const showNew = newFailure !== undefined && keys.includes(newFailure)
    const key = showNew ? newFailure : keys.find(k => failedTiles.current.has(k))
    const notice = key ? failedTiles.current.get(key) : null
    setLiveError(e => e && !e.tiles && !showNew ? e : notice ?? null)
  }, [])
  const passRef = useRef<{ running: boolean; again: boolean }>({ running: false, again: false })
  const swapFrame = useRef<number | null>(null)
  const swappedAt = useRef(0)
  /** When the view last moved (syncView). */
  const movedAt = useRef(0)
  /** The last pan or zoom by hand (finger, wheel, keys), not a camera flight. */
  const handMovedAt = useRef(-Infinity)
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
    if (!queue.length) { if (!inflight.current.size) { pruneTiles(); setFirstRead(false) } return }
    // A pass that starts with nothing drawn (no tile read, no held picture) is a
    // first read: the half-drawn view says it is still loading until the pass ends.
    if (!cacheRef.current.tileCount && !holdRef.current) setFirstRead(true)
    pass.running = true
    const readTile = async (tile: Tile) => {
      const key = `${kindKey}|${tile.key}`
      inflight.current.add(key)
      // A store change during the read leaves the tile stale, so it is read once more.
      const epoch = cacheRef.current.epoch
      const rows: GraphNodeRow[] = []
      let cursor: string | null = null
      try {
        // shortcut: a very large store can make one tile large; subdivide tiles
        // whose first page returns a cursor when that cost needs bounding.
        do {
          const page = await api.memoryGraphNodes(store, tile.box, { kinds: askKinds, cursor })
          if (gen !== fetchGen.current) return // the cache was cleared for a new layout
          // A row placed since is another layout of the same build: every other row kept its place.
          if (!sameBuild(page.layout, layoutRef.current)) { liveFns.current.relayout(); return }
          rows.push(...page.nodes)
          cursor = page.cursor
        } while (cursor)
        cacheRef.current.add(key, rows, epoch)
        if (cacheRef.current.fresh(key)) failedTiles.current.delete(key)
        settleTileNotice()
        // The last needed tile can land after its pass ended (a lane failed, Retry
        // ran): the tiles no view needs go then. Before that this keeps every tile.
        pruneTiles()
        swapIn()
      } catch (error) {
        if (gen === fetchGen.current && !cacheRef.current.fresh(key)) {
          failedTiles.current.set(key, { error, retry: fetchVisible, tiles: true })
          settleTileNotice(key)
        }
        throw error
      } finally {
        inflight.current.delete(key)
      }
    }
    const lanes = Array.from({ length: Math.min(FETCH_LANES, queue.length) }, async () => {
      // A pass thrown away (a new build, another filter) sends none of the pages still queued.
      for (let tile = queue.shift(); tile && gen === fetchGen.current; tile = queue.shift()) await readTile(tile)
    })
    // readTile reported the failure; release the pass so Retry need not wait for other lanes.
    void Promise.all(lanes).catch(() => {}).finally(() => {
      pass.running = false
      if (gen === fetchGen.current) { pruneTiles(); if (!pass.again) setFirstRead(false) }
      // A tab that unmounted (its canvas destroyed) starts no new pass.
      if (pass.again) { pass.again = false; if (cosmosRef.current) liveFns.current.fetchVisible() }
    })
  }, [pruneTiles, settleTileNotice, store, swapIn])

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
    lastK.current = viewRef.current.k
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

  /** Move the camera to `to` over MOTION_MS, easing out, or at once with reduced
   *  motion. Every frame redraws the whole view, so dots grow as the camera
   *  moves; a new move, pan or zoom stops it where it is. */
  const animRef = useRef<number | null>(null)
  /** Where the move in flight is going. */
  const flightTo = useRef<View | null>(null)
  const stopFlight = useCallback(() => {
    if (animRef.current !== null) { cancelAnimationFrame(animRef.current); animRef.current = null }
  }, [])
  const flyTo = useCallback((to: View) => {
    stopFlight()
    flightTo.current = to
    if (reducedRef.current) { viewRef.current = to; viewChanged(); return }
    const from = { ...viewRef.current }, t0 = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, (now - t0) / MOTION_MS), e = easeOut(t)
      viewRef.current = { cx: from.cx + (to.cx - from.cx) * e, cy: from.cy + (to.cy - from.cy) * e, k: from.k * (to.k / from.k) ** e }
      animRef.current = t < 1 ? requestAnimationFrame(step) : null
      syncView()
    }
    animRef.current = requestAnimationFrame(step)
  }, [stopFlight, syncView, viewChanged])

  /** This render's callbacks, for the handlers the canvas binds once: a newer
   *  overview (Refresh, a store write) gives them new clusters. */
  /** Positions moved on the server (a rebuilt layout was adopted): drop every
   *  cached node and count, read the overview again, then the nodes in view. */
  /** A relayout's view is read by the overview effect once React commits the new
   *  overview: before that, this render's callbacks still hold the old clusters. */
  const relayoutPending = useRef(false)
  /** Keep the memories drawn until every tile in view is read again (`HOLD_MAX_MS`). */
  const holdPicture = useCallback(() => {
    const shown = shownRef.current
    if (!shown.items.length) return
    const hold = { at: performance.now(), from: new Map(shown.items.map(n => [n.id, [n.x, n.y] as const])) }
    holdRef.current = hold
    // A tile that never comes back still ends the hold: only this hold, as a tile
    // swap would, so the lights of the memories it keeps stay on them.
    window.setTimeout(() => { if (cosmosRef.current && holdRef.current === hold) liveFns.current.refreshShown('tiles') }, HOLD_MAX_MS + 50)
  }, [])
  const relayout = useCallback(() => {
    relayoutPending.current = true
    fetchGen.current++; clearSelection()
    // A new build moves every mark: the old picture stays until its tiles are in.
    holdPicture()
    failedTiles.current.clear()
    cacheRef.current.clear()
    void refetch().then(r => {
      // A failed read runs no overview effect, so none would clear the flag.
      if (!r.isSuccess) relayoutPending.current = false
    })
  }, [clearSelection, holdPicture, refetch])
  /** Light reads only with motion allowed and the tab in view. */
  const syncActivity = useCallback(() => {
    activityRef.current?.setRunning(!reducedRef.current && document.visibilityState !== 'hidden' && onScreenRef.current)
  }, [])
  const liveFns = useRef({ viewChanged, flyTo, stopFlight, paint, paintLinks, relayout, refreshShown, fetchVisible, placeOverlay, syncActivity, followLabels, refetch })
  liveFns.current = { viewChanged, flyTo, stopFlight, paint, paintLinks, relayout, refreshShown, fetchVisible, placeOverlay, syncActivity, followLabels, refetch }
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
  // A return draws the kept tiles of the same build at once and reads each again;
  // another build's are dropped. Leaving keeps this store's tiles for the next return.
  const storeRef = useRef(store)
  storeRef.current = store
  /** The kept tiles' layout while no overview has landed since the return. */
  const keptLayoutRef = useRef<string | undefined>(undefined)
  useEffect(() => {
    // One store at a time: another store's kept tiles go as soon as this tab mounts.
    if (keptTiles && keptTiles.store !== storeRef.current) keptTiles = null
    // The cache is one object for the tab's life: the one the cleanup keeps.
    const cache = cacheRef.current
    if (firstCache) {
      if (layoutRef.current === undefined) {
        // The overview was dropped while the tab was away: the kept tiles stay drawn and
        // the first overview to land decides, as a store change does (same build: read
        // each tile again; another build: drop them).
        keptLayoutRef.current = firstCache.layout
        cacheRef.current.markStale()
      } else if (sameBuild(firstCache.layout, layoutRef.current)) cacheRef.current.markStale()
      else cacheRef.current.clear()
    }
    return () => { keptTiles = { store: storeRef.current, cache, layout: layoutRef.current, goneAt: goneAtRef.current } }
  }, [firstCache])
  /** Memories forgotten here or anywhere (an overview's `gone`) leave every reader
   *  at once, before any read: the canvas with their names and links, the lights,
   *  the hover title, the focus and an opened detail. The server already has no row. */
  const forgotten = useCallback((ids: readonly string[]) => {
    if (!ids.length) return
    const gone = new Set(ids)
    for (const id of ids) cacheRef.current.forget(id)
    setOpened(o => (o && gone.has(o.id) ? null : o))
    setFocusId(f => (f && gone.has(f) ? null : f))
    setLit(l => (l && ids.some(id => l.set.glow.has(id)) ? { ...l, set: { ...l.set, glow: new Map([...l.set.glow].filter(([id]) => !gone.has(id))) } } : l))
    hoveredRef.current = null; hoverShownRef.current = false; setHover(null)
    if (labelsRef.current.some(l => gone.has(l.anchor ?? l.id))) setLabels(labelsRef.current.filter(l => !gone.has(l.anchor ?? l.id)))
    if (cosmosRef.current) liveFns.current.refreshShown('tiles')
  }, [setLabels])
  /** A dot a person may act on (hover title, open, focus): still in the cache, and
   *  the cache checked by an overview of this mount. A gone one waits only on its
   *  repaint (the end of a motion), and acts on nothing meanwhile. */
  const live = (id: string) => confirmedRef.current && cacheRef.current.get(id) !== undefined
  // A successful overview refresh can change node text or membership without
  // moving the layout. React Query may share an identical overview object.
  // The server's `revision` moves with every change made through Kiro Crew's own
  // memory writers that the server's cheap check sees (the store's file stamp,
  // then its revision counter), so an answer at the revision the cache was read
  // under keeps everything drawn. About every REREAD_AFTER_MS while the tab runs
  // (checked at each poll), and on Refresh, the overview is asked again with
  // `reconcile`, so the server reconciles whatever the stamps say, and that
  // answer reads every memory again. An answer without a revision (an older
  // gateway) reads the nodes again.
  useEffect(() => {
    // A box counted under a newer placement waits on this read: it is counted once
    // more after it, unless the read cleared the selection (another build) or asked
    // the server again (the reconcile backstop), which the box then waits on.
    const retry = retrySelect.current && countIsCurrent(retrySelect.current.gen) ? retrySelect.current : null
    retrySelect.current = null
    let readAgain = false
    try { readAgain = read() } finally {
      if (retry && countIsCurrent(retry.gen)) { if (readAgain) retrySelect.current = retry; else retry.run() }
    }
    /** Take this overview; true when it asked the server again before drawing. */
    function read(): boolean {
      const kept = overview ? keptLayoutRef.current : undefined
      if (overview) keptLayoutRef.current = undefined
      const was = layoutRef.current ?? kept
      const wasRevision = revisionRef.current
      // What left the layout goes before the revision is acted on: `forget` keeps a
      // tile read begun before it from bringing the row back (NodeCache.add).
      const gone = overview?.gone
      if (overview?.gone_at !== undefined) goneAtRef.current = overview.gone_at
      if (gone) forgotten(gone)
      else if (gone === null && was !== undefined && sameBuild(was, overview?.layout)) {
        // The server cannot say what left (another process, a token too old): drop
        // the picture and read it again, never guess; no hold keeps it drawn.
        fetchGen.current++; clearSelection(); setOpened(null); setFocusId(null)
        failedTiles.current.clear(); cacheRef.current.clear()
        if (cosmosRef.current) liveFns.current.refreshShown('tiles')
      }
      if (overview?.status === 'ready' && overviewRead.dataUpdatedAt >= mountedAt) confirmedRef.current = true
      layoutRef.current = overview?.layout
      revisionRef.current = overview?.revision
      if (relayoutPending.current) {
        // The relayout already dropped the cache and the selection; draw the new build.
        relayoutPending.current = false
        readAtRef.current = performance.now()
        if (cosmosRef.current) { liveFns.current.refreshShown(); liveFns.current.fetchVisible() }
        return false
      }
      const fresh = performance.now() - readAtRef.current < REREAD_AFTER_MS
      if (!fresh && wasRevision !== undefined && overview?.revision !== undefined && was === overview?.layout) {
        // The backstop: reconcile first, then read under the answer that brings.
        revisionRef.current = undefined
        reconcileRef.current = true
        void refetch()
        return true
      }
      if (wasRevision !== undefined && wasRevision === overview?.revision && was === overview?.layout) {
        // Only a tile that never arrived (a failed read) is asked for again.
        if (cosmosRef.current) liveFns.current.fetchVisible()
        return false
      }
      readAtRef.current = performance.now()
      if (was !== undefined && overview?.revision !== undefined && sameBuild(was, overview?.layout)) {
        // The same build (a row placed, a weight or a record changed, a Refresh or
        // the periodic re-read): every cached tile stays drawn and is read again,
        // each replaced as its read lands, so a store written to faster than a full
        // read never empties the picture. A box waiting on this read is counted again.
        if (was !== overview?.layout && !retry) clearSelection()
        cacheRef.current.markStale()
        if (cosmosRef.current) liveFns.current.fetchVisible()
        return false
      }
      if (was !== undefined) {
        fetchGen.current++
        if (was !== overview?.layout) clearSelection()
        holdPicture()
        failedTiles.current.clear()
        cacheRef.current.clear()
        if (cosmosRef.current) { liveFns.current.refreshShown(); liveFns.current.fetchVisible() }
      }
      return false
    }
  }, [clearSelection, countIsCurrent, forgotten, holdPicture, mountedAt, overview, overviewRead.dataUpdatedAt, refetch])

  // ---- the canvas ---------------------------------------------------------

  useEffect(() => {
    const el = canvasRef.current
    if (!ready || !el) return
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
      kcAfterDraw: () => {
        // The draw that just ran used the camera handed over last: the names move
        // onto it, in the same frame as the marks. The mount hands a
        // camera over before any draw can run, and before one the drawn camera stays empty either way.
        drawnViewRef.current = handedViewRef.current
        liveFns.current.followLabels()
      },
      onPointMouseOver: (index) => {
        const item = shownRef.current.items[index]
        hoveredRef.current = index
        pickedShownRef.current = shownRef.current
        // A finger has no hover: a mark under it while panning names nothing.
        if (!item || touchInputRef.current || !live(item.id)) return
        const at = toScreen(viewRef.current, sizeRef.current, item)
        const size = sizeRef.current
        const fit = (t: string) => memoryLines(t, line => widthOf(line, LABEL_PX, true), Math.min(320, size.width))
        // The memory's title, then its topic and how many memories that topic holds,
        // on lines of their own; a topic line that does not fit is left out.
        const title = fit(item.label)
        const topic = topicLine(item.cluster)
        const topicLines = title && topic ? fit(topic) : null
        const lines = title && (topicLines ? [...title, ...topicLines] : title)
        const text = topicLines ? `${item.label} · ${topic}` : item.label
        const avoid = touchRef.current ? [CONTROLS_BOX(size)] : [CONTROLS_BOX(size), PAN_HINT_BOX(size)]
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
      onPointMouseOut: () => { hoveredRef.current = null; hoverShownRef.current = false; setHover(null); liveFns.current.paintLinks(); draw() },
      onPointClick: (index, _at, event) => {
        // A topic's name is drawn over its memories: a press on the name flies into the topic.
        if (event && flyIntoTopicAt(event)) return
        // The index is cosmos.gl's pick at the press (or a later hover), so it names a
        // memory of the set shown then, even when the set changed before the click.
        const shown = pickedShownRef.current ?? shownRef.current
        const node = shown.items[index]
        if (node && live(node.id)) setOpened({ id: node.id, ref: node.ref, record: node.record, cluster: node.cluster })
      },
      onBackgroundClick: (event) => { flyIntoTopicAt(event) },
    } as ConstructorParameters<typeof Graph>[1])
    } catch (err) {
      // No WebGL here (an old browser, a locked-down VM): say so; search and filters stay usable.
      // eslint-disable-next-line no-console -- intentional init-failure diagnostic
      console.warn('MemoryGraph: the canvas could not start', err)
      setCanvasError(err)
      return
    }
    cosmosRef.current = g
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
    liveFns.current.syncActivity()
    // The WebGL device starts after the constructor returns, so a browser without
    // WebGL fails here rather than in the try above.
    // What was lit before the device was up was refused: send it again once it is.
    g.ready.then(() => { if (!disposed && activityRef.current === activity) activity.refit() }, err => {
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
      // A pan or zoom by hand stops a camera move in flight, where it is. The camera
      // goes to the canvas at once: the browser hands input over before the frame's
      // callbacks, so the marks and the names drawn this frame show this move.
      panBy: d => { handMovedAt.current = performance.now(); liveFns.current.stopFlight(); viewRef.current = panBy(viewRef.current, d, boundsRef.current); applyView(); liveFns.current.viewChanged() },
      zoomAt: (at, f) => { handMovedAt.current = performance.now(); liveFns.current.stopFlight(); viewRef.current = zoomAt(viewRef.current, sizeRef.current, at, f); applyView(); liveFns.current.viewChanged() },
      hold: down => {
        handHeld.current = down; handMovedAt.current = performance.now()
        // A hand that lands stops a settle under way; lifting it starts the one
        // settle that places the names again.
        if (down) { if (settleRef.current) clearTimeout(settleRef.current) }
        else liveFns.current.viewChanged()
      },
    }, {
      overNode: () => hoveredRef.current !== null,
      onBox: setBox,
      onClear: clearSelection,
      onSelect: area => {
        const b = screenRectToBox(viewRef.current, sizeRef.current, area)
        // Counted at the revision on screen: a box drawn over a held picture is the old one's.
        const bbox = b.join(','), drawn = drawnLayoutRef.current, askSearch = searchRef.current, askMode = modeRef.current
        const gen = ++selectGen.current, askKinds = kindsRef.current
        const select = (again: boolean) => {
          // A box drawn over another build's held picture means that build's memories.
          if (!sameBuild(layoutRef.current, drawn)) { clearSelection(); return }
          // Under one build every other memory kept its place: the box is counted
          // under the newest placement the overview names.
          const drawnLayout = layoutRef.current
          setSelectPending(true)
          void api.memoryGraphSelect(store, b, askKinds, askSearch || undefined, askMode).then(r => {
            // The hand-off names the exact layout (`memory_edit` checks it).
            const same = r.layout === drawnLayout
            // A memory placed since, under the same build: read the overview again and
            // count the same box once more when it lands, so the person does not drag
            // twice. The count is still running, so nothing is written yet.
            if (!same && !again && sameBuild(r.layout, drawnLayout)) {
              if (!countIsCurrent(gen)) return
              retrySelect.current = { gen, run: () => select(true) }
              void liveFns.current.refetch().then(q => { if (!q.isSuccess && retrySelect.current?.gen === gen) { retrySelect.current = null; clearSelection() } })
              return
            }
            if (!takeSelection(gen, same && r.count && drawnLayout ? { bbox, layout: drawnLayout, count: r.count, kinds: askKinds, ...(askSearch ? { q: askSearch, mode: askMode } : {}) } : null)) return
            // Counted on another build, or a second newer placement: the box goes.
            if (!same) { clearSelection(); if (!sameBuild(r.layout, drawnLayout)) liveFns.current.relayout() }
          })
            .catch(error => {
              if (!takeSelection(gen, null)) return
              // The search already says meaning is not ready; a Retry here would only refuse again.
              if (askMode === 'meaning' && apiErrorCode(error) === 'meaning_unavailable') { setMeaningUnavailable(error); return }
              // Retry asks again only while this box is the selection.
              setLiveError({ error, retry: () => { if (takeSelection(gen, null)) select(again) } })
            })
        }
        select(false)
      },
    })
    cancelGesture.current = cancel
    const notePointer = (e: PointerEvent) => { touchInputRef.current = e.pointerType === 'touch' }
    // Capture runs before cosmos.gl's own pointerdown, which picks against the set shown now.
    const notePress = (e: PointerEvent) => { notePointer(e); pickedShownRef.current = shownRef.current }
    el.addEventListener('pointerdown', notePress, true)
    el.addEventListener('pointermove', notePointer, true)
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
      pickedShownRef.current = null
      g.destroy(); cosmosRef.current = null
      handedViewRef.current = null; drawnViewRef.current = null
      // destroy() ends a running motion with no signal: nothing waits on this graph.
      resetMotion()
    }
    }).catch(err => { if (!disposed) setCanvasError(err) })
    return () => {
      disposed = true
      teardown?.()
      if (animRef.current !== null) cancelAnimationFrame(animRef.current)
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
    const fit = () => {
      const bottom = page ? page.getBoundingClientRect().bottom : window.innerHeight
      setHeight(Math.max(MIN_CANVAS, Math.floor(bottom - el.getBoundingClientRect().top - 32)))
    }
    fit()
    window.addEventListener('resize', fit)
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      const c = canvasRef.current
      if (c && c.clientWidth > 0) sizeRef.current = { width: c.clientWidth, height: c.clientHeight }
      setTick(t => t + 1)
    })
    if (canvasRef.current) observer?.observe(canvasRef.current)
    return () => { window.removeEventListener('resize', fit); observer?.disconnect() }
  }, [ready])
  useEffect(() => { if (cosmosRef.current) viewChanged() }, [tick, viewChanged])

  // ---- search over every node, on the server -----------------------------------

  // A box counts what the search lights in one mode: another query or mode drops it.
  useEffect(() => { clearSelection() }, [clearSelection, searchInput, search, mode])
  useEffect(() => { const t = setTimeout(() => setSearch(searchInput.trim()), SEARCH_DEBOUNCE_MS); return () => clearTimeout(t) }, [searchInput])
  useEffect(() => {
    if (!ready) return
    setMeaningUnavailable(null)
    if (!search) { setLit(null); return }
    let live = true
    const epoch = cacheRef.current.epoch
    void api.memoryGraphSearch(store, search, { kinds, mode }).then(r => {
      if (!live) return
      // Asked before a forget, the answer may still light the forgotten memory and
      // fit the camera to its place: ask again, as a tile read is left without it.
      if (r.matches.some(m => cacheRef.current.forgottenSince(m.id, epoch))) { setReloads(n => n + 1); return }
      if (!sameBuild(r.layout, layoutRef.current)) { liveFns.current.relayout(); return }
      // A memory placed since the overview was read: read it again, so the tiles that
      // hold the hits are read again too and every hit has a dot to open.
      if (r.layout !== layoutRef.current) void liveFns.current.refetch()
      setLit({ set: litFrom(r.matches), total: r.total, matches: r.matches })
      // The camera fits what lit up, wherever in the store it is.
      if (r.matches.length) {
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
        for (const m of r.matches) { x0 = Math.min(x0, m.x); y0 = Math.min(y0, m.y); x1 = Math.max(x1, m.x); y1 = Math.max(y1, m.y) }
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

  const zoomBy = (factor: number) => {
    const size = sizeRef.current
    // A second press during a move zooms on from where the first one was going.
    const from = animRef.current !== null && flightTo.current ? flightTo.current : viewRef.current
    flyTo(zoomAt(from, size, { x: size.width / 2, y: size.height / 2 }, factor))
  }
  const fitAll = () => { if (boundsRef.current) flyTo(fitBox(boundsRef.current, sizeRef.current)) }

  // ---- keyboard: arrows move between the nodes on screen, Enter opens one ----------

  const onKey = (e: React.KeyboardEvent) => {
    const dirs: Record<string, Dir> = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' }
    const shown = shownRef.current, view = viewRef.current, size = sizeRef.current
    // Only a dot a person may act on takes keyboard focus (and has its title announced).
    const items = shown.items.filter(n => live(n.id)).map(n => ({ id: n.id, at: toScreen(view, size, n) }))
    const onScreen = items.filter(p => p.at.x >= 0 && p.at.y >= 0 && p.at.x <= size.width && p.at.y <= size.height)
    if (e.key in dirs) {
      e.preventDefault()
      const from = onScreen.find(p => p.id === focusId)?.at ?? { x: size.width / 2, y: size.height / 2 }
      const next = focusId && onScreen.some(p => p.id === focusId) ? nextInDirection(onScreen, from, dirs[e.key]) : onScreen.sort((a, b) => Math.hypot(a.at.x - from.x, a.at.y - from.y) - Math.hypot(b.at.x - from.x, b.at.y - from.y))[0]?.id ?? null
      if (next) setFocusId(next)
    } else if (e.key === 'Enter' && focusId) {
      e.preventDefault()
      const node = shown.items.find(x => x.id === focusId)
      if (node && live(node.id)) setOpened({ id: node.id, ref: node.ref, record: node.record, cluster: node.cluster })
    } else if (e.key === 'Escape') { setFocusId(null); clearSelection() }
    else if (e.key === '+' || e.key === '=') { e.preventDefault(); zoomBy(1 / ZOOM_STEP) }
    else if (e.key === '-' || e.key === '_') { e.preventDefault(); zoomBy(ZOOM_STEP) }
    else if (e.key === '0') { e.preventDefault(); fitAll() }
  }
  useEffect(() => { focusRef.current = focusId; if (cosmosRef.current) { paint(); draw() } }, [draw, focusId, paint])
  const focusedText = useMemo(() => {
    if (!focusId) return ''
    const node = shownRef.current.items.find(n => n.id === focusId)
    if (!node) return ''
    const topic = topicLine(node.cluster)
    return topic ? `${node.label} · ${topic}` : node.label
    // `tick` re-reads after the shown set changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusId, tick, languageGeneration])

  // ---- render ------------------------------------------------------------------

  /** Read everything again: the overview, the nodes in view and the search. */
  const reload = () => {
    setLiveError(e => e?.tiles ? e : null)
    fetchGen.current++; clearSelection()
    // The user asked: the server reconciles first, and the nodes are read again
    // whatever revision comes back.
    revisionRef.current = undefined
    reconcileRef.current = true
    setReloads(n => n + 1)
    void refetch()
  }
  const failed = queryReadFailed(overviewRead)
  const title = <CardTitle><NetworkIcon className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.memory_graph')}
    <Btn onClick={reload} className="ml-2"><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.refresh')}</Btn>
  </CardTitle>
  // A failed Refresh over a graph already drawn keeps the canvas (and its renderer) and says so above it.
  if (failed && !ready) return <Card>{title}<div className="mb-3 flex flex-col items-start gap-2">
    {isError ? <ErrorNotice askAgent testId="memory-graph-load-error" title={i18nT('pages.overview.memoryGraphTab.load_failed')} message={errMessage(error) || i18nT('pages.overview.memoryGraphTab.load_failed_unknown')} messagePlacement="below" className="w-full" />
      : <GraphLoading progress={overview?.progress} />}
    <Btn className="aria-disabled:opacity-30 aria-disabled:cursor-default" aria-disabled={isFetching || undefined} onClick={() => { if (!isFetching) void refetch() }}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</Btn>
  </div></Card>
  if (!overview || overview.status === 'building') return <Card>{title}<GraphLoading progress={overview?.progress} steps={graphBuildSteps(overview)} /></Card>
  if (!ready) return <Card>{title}<p className="text-muted text-sm">{i18nT('pages.overview.memoryGraphTab.no_memory_data_to_visualize_add_preferences_proj')}</p></Card>

  const counts = { fact: totals.fact || 0, directive: totals.lesson || 0, episode: totals.episode || 0 }
  return <Card className="mb-0 max-w-none">
    {title}
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {/* The Memories list's mode switch, in the same place: flush at the box's end, or on its own row on a phone. */}
      {/* 22rem, as the list keeps: room for the typed words beside the switch; the kind pills wrap below instead. */}
      <div className={`relative flex-1 ${phone ? 'min-w-0 basis-full' : 'min-w-[22rem]'}`}>
        {/* type=search: the browser's own clear button and Escape empty it, and the graph fades back. */}
        <input type="search" aria-label={i18nT('pages.overview.memoryGraphTab.search_memory_nodes')}
          className={`w-full bg-bg-elevated border border-border rounded-md px-3 py-1.5 text-text text-sm font-body outline-hidden transition-colors focus-ring ${phone ? '' : 'pr-[188px]'}`}
          placeholder={i18nT(mode === 'meaning' ? 'memoryPage.meaning_placeholder' : 'pages.overview.memoryGraphTab.search_nodes')} value={searchInput} onChange={e => setSearchInput(e.target.value)} />
        {!phone && <div className="absolute right-1 top-1/2 -translate-y-1/2"><SearchModeSwitch mode={mode} onChange={setMode} /></div>}
      </div>
      {phone && <div className="basis-full"><SearchModeSwitch wide mode={mode} onChange={setMode} /></div>}
      <KindPills wrap={!phone} kind={kind} counts={counts} marks={KIND_MARKS} onChange={k => { setKind(k); clearSelection() }} />
    </div>
    {failed && isError && <ErrorNotice askAgent testId="memory-graph-load-error" className="mb-3 w-full" messagePlacement="below"
      title={i18nT('pages.overview.memoryGraphTab.load_failed')} message={errMessage(error) || i18nT('pages.overview.memoryGraphTab.load_failed_unknown')}
      actions={<button type="button" disabled={isFetching} onClick={() => { void refetch() }}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</button>} />}
    {meaningUnavailable != null && <ErrorNotice askAgent testId="memory-graph-meaning-unavailable" className="mb-3 w-full" messagePlacement="below"
      title={i18nT('memoryPage.meaning_unavailable')} message={errMessage(meaningUnavailable)} onDismiss={() => setMeaningUnavailable(null)}
      actions={<button type="button" onClick={() => setMode('words')}>{i18nT('memoryPage.search_words_instead')}</button>} />}
    {liveError && <ErrorNotice askAgent testId="memory-graph-read-error" className="mb-3 w-full" messagePlacement="below"
      title={i18nT('pages.overview.memoryGraphTab.load_failed')} message={errMessage(liveError.error) || i18nT('pages.overview.memoryGraphTab.load_failed_unknown')}
      actions={<button type="button" onClick={() => { if (!liveError.tiles) setLiveError(null); liveError.retry() }}><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryGraphTab.retry')}</button>} />}
    {copy.status && <div className="mb-3">{copy.status}</div>}
    <div ref={wrapRef} className="relative">
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- role="application" is the graph's own keyboard surface (arrows move between memories, Enter opens one), like CanvasEditor's */}
      <div ref={canvasRef} tabIndex={0} role="application" aria-roledescription={i18nT('pages.overview.memoryGraphTab.memory_graph')}
        aria-label={i18nT('pages.overview.memoryGraphTab.memory_graph')} aria-describedby="memory-graph-keys"
        onKeyDown={onKey} onBlur={() => setFocusId(null)} data-testid="memory-graph-canvas"
        className="relative w-full overflow-hidden rounded-md border border-border bg-bg-elevated focus-ring" style={{ height }} />
      {canvasError != null && <div className="absolute inset-x-3 top-3">
        <ErrorNotice askAgent testId="memory-graph-canvas-error" messagePlacement="below"
          title={i18nT('pages.overview.memoryGraphTab.canvas_unavailable')} message={errMessage(canvasError) || i18nT('pages.overview.memoryGraphTab.load_failed_unknown')} />
      </div>}
      <p id="memory-graph-keys" className="sr-only">{i18nT('pages.overview.memoryGraphTab.keyboard_hint')}</p>
      <p className="sr-only" aria-live="polite">{focusedText}</p>
      {/* inset-px: the canvas's border, so the overlay's origin is the drawing's. */}
      <div aria-hidden="true" className="pointer-events-none absolute inset-px overflow-hidden">
        {canvasError == null && <GraphLabels sink={labelSink} initial={labelsRef} track={trackLabel} />}
        {hover && <GraphLabel label={hover} reduced testId="memory-graph-hover" />}
        {box && <div data-testid="memory-graph-box" className="absolute rounded-sm border border-accent bg-[color-mix(in_srgb,var(--accent)_12%,transparent)]" style={{ left: box.x, top: box.y, width: box.width, height: box.height }} />}
      </div>
      {canvasError == null && !touch && <p data-testid="memory-graph-pan-hint" className="pointer-events-none absolute bottom-3 left-3 m-0 rounded-md border border-border bg-card px-2 py-1 text-[12px] text-text shadow-sm">{i18nT('pages.overview.memoryGraphTab.hold_space_to_pan')}</p>}
      {canvasError == null && <div className="absolute bottom-3 right-3 flex flex-col items-center gap-2">
        <IconButtonGroup>
          <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.fit_view')} aria-keyshortcuts="0" onClick={fitAll}><Maximize2 size={16} aria-hidden="true" /></IconButton>
        </IconButtonGroup>
        <IconButtonGroup className="flex-col">
          <IconButton aria-label={i18nT('components.canvas.zoom_in')} aria-keyshortcuts="+" onClick={() => zoomBy(1 / ZOOM_STEP)}><Plus size={16} aria-hidden="true" /></IconButton>
          <IconButton aria-label={i18nT('components.canvas.zoom_out')} aria-keyshortcuts="-" onClick={() => zoomBy(ZOOM_STEP)}><Minus size={16} aria-hidden="true" /></IconButton>
        </IconButtonGroup>
      </div>}
      {opened && <MemoryGraphDetail store={store} record={opened.record} nodeRef={opened.ref} topic={topicLine(opened.cluster)} phone={phone}
        onClose={() => setOpened(null)} onRefresh={reload} onForgotten={() => forgotten([opened.id])} />}
      <div className="pointer-events-none absolute left-3 right-3 top-3 flex flex-col items-start gap-2">
        {firstRead && canvasError == null && <p role="status" data-testid="memory-graph-reading" className="m-0 rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-muted shadow-sm">
          {i18nT('pages.overview.memoryGraphTab.loading_graph_data')}
        </p>}
        {/* How many memories are lit, said once, where the box count is. */}
        {lit && !picked && <div role="status" data-testid="memory-graph-lit" className="pointer-events-auto rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-text tabular-nums shadow-sm">
          {i18nT('memoryPage.graph_found', { count: lit.total, formatted: fmtNumber(lit.total) })}
        </div>}
        {/* Wraps on a narrow canvas, so Copy to… never falls outside it. */}
        {picked && <div role="status" className="pointer-events-auto flex max-w-full flex-wrap items-center gap-2 rounded-lg border border-border bg-card px-3 py-1.5 text-[13px] text-text shadow-sm">
          <span className="tabular-nums">{i18nT('memoryPage.graph_selected', { count: picked.count, formatted: fmtNumber(picked.count) })}</span>
          {jump && <Btn primary className="min-h-8 whitespace-nowrap" onClick={() => jump([], undefined, picked)}>{i18nT('memoryPage.show_in_memories')}</Btn>}
          <CopyToMenu store={store || 'default'} count={picked.count} disabled={copy.running} className="min-h-8 whitespace-nowrap" onPick={target => {
            const pick = picked
            clearSelection()
            void copy.start(target, { selection: boxSelection(pick), count: pick.count })
          }} />
        </div>}
      </div>
    </div>
  </Card>
}

/** The names drawn over the canvas, re-rendered on their own when they move. */
function GraphLabels({ sink, initial, track }: { sink: React.MutableRefObject<(labels: PlacedLabel[]) => void>; initial: React.MutableRefObject<PlacedLabel[]>; track: (l: PlacedLabel, el: HTMLElement | null) => void }) {
  const [labels, setLabels] = useState(initial.current)
  const reduced = useReducedMotion()
  useLayoutEffect(() => { sink.current = setLabels; return () => { sink.current = () => {} } }, [sink])
  return <div data-testid="memory-graph-labels"><AnimatePresence initial={false}>
    {labels.map(l => <GraphLabel key={`${l.id}:${l.anchor ?? ''}:${l.text}`} label={l} reduced={reduced} track={track} />)}
  </AnimatePresence></div>
}

/** Placement and rendering use the same padded box, including hover names. */
function GraphLabel({ label: l, reduced, testId, track }: { label: PlacedLabel; reduced: boolean; testId?: string; track?: (l: PlacedLabel, el: HTMLElement | null) => void }) {
  // The element follows the label it shows now, bound after each render. Through a
  // ref callback on the motion element, a name kept across placements went on riding
  // its first placement's box and camera in Chromium, beside its disc.
  const ref = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!track || !el) return
    track(l, el)
    return () => track(l, null)
  }, [l, track])
  return <motion.span ref={ref} data-testid={testId} initial={{ opacity: reduced ? 1 : 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
    transition={{ duration: reduced ? 0 : MOTION_MS / 1000, ease: easeOut }}
    className={`absolute box-border px-1.5 text-text transition-[filter] duration-150 motion-reduce:transition-none [text-shadow:0_0_3px_var(--bg-elevated),0_0_3px_var(--bg-elevated),0_0_6px_var(--bg-elevated)] flex flex-col justify-center whitespace-nowrap ${l.centred ? 'font-semibold items-center text-center' : 'items-start text-left'}`}
    style={{ left: l.box.x, top: l.box.y, width: l.box.width, height: l.box.height, fontSize: l.px ?? LABEL_PX, lineHeight: TOPIC_LINE_HEIGHT, color: l.color }}>
    {(l.lines ?? [l.text]).map((line, i) => <span key={i}>{line}</span>)}
  </motion.span>
}

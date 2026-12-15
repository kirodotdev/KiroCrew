/**
 * The Knowledge page's entity graph, drawn the way the Memory page draws its
 * graph: cosmos.gl dots in their group's hue, thin bowed links, names placed
 * over the canvas so none overlap (placeLabels, GraphLabels), the same zoom
 * and fit buttons and the same hand gestures. A tap on an entity lights it and
 * its neighbours and lists the documents that mention it (KnowledgeEntityDetail).
 * The data is the Knowledge library's own: the top entities by links
 * (GET /api/knowledge/graph), laid out here (knowledgeGraphLayout).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Network, RotateCcw, Filter, Circle, Square, Triangle, Diamond } from 'lucide-react'
import type { Graph as CosmosGraph } from '@cosmos.gl/graph'
import { Btn, EmptyState } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { errMessage } from '../../utils/thunkError'
import SimpleSelect from '../../components/SimpleSelect'
import { knowledgeApi } from './api'
import type { GraphData, Source } from './types'
import type { GraphBbox } from '../../api/client/memory'
import { queryReadFailed } from '../../utils/queryReadFailed'
import { i18nT } from '../../i18n/t'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { attachGraphGestures } from '../overview/memoryGraphGestures'
import { silenceCosmosZoom } from '../overview/memoryGraph/cosmosZoom'
import { GraphLabel, GraphLabels } from '../overview/memoryGraph/GraphLabels'
import { GraphViewControls } from '../overview/memoryGraph/GraphViewControls'
import { CONTROLS_BOX, COSMOS_SPACE, LINK_FAR_PX, LINK_NEAR_PX, LINK_TRACE, SETTLE_MS, ZOOM_STEP } from '../overview/memoryGraph/graphTabConfig'
import { readGraphColors, topicColors, type GraphColors } from '../overview/memoryGraph/graphColors'
import { mixInto } from '../overview/memoryGraph/clickFocus'
import { SELECTION_DIM_SHARE } from '../overview/memoryGraph/SelectionDim'
import { easeOut } from '../overview/memoryGraph/graphLight'
import { DOT_ALPHA, MOTION_MS, dotPxAt, fitBox, panBy, placeLabels, toScreen, zoomFromFit, zoomTo, type PlacedLabel, type Size, type View } from '../overview/memoryGraph/graphView'
import { atFloor, floorK, restingView, stretchK } from '../overview/memoryGraph/zoomFloor'
import { KnowledgeEntityDetail } from './KnowledgeEntityDetail'
import { PANEL_PX } from '../overview/memoryPage/MemoryGraphDetail'
import { layoutKnowledgeGraph, type KnowledgeLayout } from './knowledgeGraphLayout'

/** Each entity type's mark, as the memory graph marks each kind by shape (cosmos.gl `PointShape`). */
const TYPE_SHAPE: Record<string, number> = { service: 0, technology: 1, concept: 2, org: 3 }
const MARK = { size: 10, strokeWidth: 3, fill: 'currentColor', strokeLinejoin: 'round', className: 'shrink-0 text-muted', 'aria-hidden': true } as const
const TYPE_MARKS: Record<string, React.ReactNode> = {
  service: <Circle {...MARK} />, technology: <Square {...MARK} />, concept: <Triangle {...MARK} />, org: <Diamond {...MARK} />,
}
/** A mark's area grows with its links, gently: a hub reads bigger, never a blot. */
const markSize = (degree: number) => 1 + Math.min(1.2, Math.log2(1 + degree) * 0.3)
/** Most names on screen at once: a phone has less room. */
const NAMES = { phone: 24, wide: 48 }
/** The canvas's height on a wide screen; a phone takes most of its own screen. */
const CANVAS_PX = 500

export default function KnowledgeGraph({ selectedEntity = null, onSelectEntity, onOpenItem }: {
  /** The entity open on the graph, by name (the page addresses entities by name). */
  selectedEntity?: string | null
  onSelectEntity?: (name: string | null) => void
  /** Open one document in the page's document view. */
  onOpenItem?: (id: string) => void
}) {
  const [selectedSourceId, setSelectedSourceId] = useState<string>('')
  const phone = useIsMobile()
  const { data: sources } = useQuery({
    queryKey: ['knowledge-sources'],
    queryFn: () => knowledgeApi<Source[]>('/sources'),
  })
  const graphQueryParams = selectedSourceId ? `/graph?limit=200&source_id=${selectedSourceId}` : '/graph?limit=200'
  const { data: graphData, isLoading, isError, error, isFetching, isPending, errorUpdateCount, refetch } = useQuery({
    queryKey: ['knowledge-graph', selectedSourceId],
    queryFn: () => knowledgeApi<GraphData>(graphQueryParams),
  })
  const layout = useMemo(() => (graphData?.nodes.length ? layoutKnowledgeGraph(graphData) : null), [graphData])
  // queryReadFailed, not `isError`: with no graph cached a Retry clears `error`
  // and returns to pending, so a notice keyed on `isError` alone would unmount
  // this Retry -- and the keyboard focus on it -- for the whole retry.
  const failed = queryReadFailed({ isError, isPending, errorUpdateCount })
  // With no graph drawn (empty or failed), Escape still closes an entity opened from a document or the search (GraphCanvas has its own).
  useEscapeLayer(!!selectedEntity && !layout && (!!graphData || failed), () => onSelectEntity?.(null))
  if (isLoading && !failed) {
    return <div className="text-muted text-sm p-4">{i18nT('pages.knowledge.knowledgeGraph.loading_graph')}</div>
  }
  // A failed read is not an empty graph; over a graph from an earlier read the
  // notice sits above it, so a failed refetch is not passed off as fresh.
  const loadError = failed ? (
    <div className="p-4 flex flex-col items-start gap-2">
      {isFetching ? (
        <p role="status" className="text-muted text-sm w-full">{i18nT('pages.knowledge.knowledgeGraph.loading_graph')}</p>
      ) : (
        <ErrorNotice askAgent testId="knowledge-graph-load-error" title={i18nT('pages.knowledge.knowledgeGraph.load_failed')}
          message={errMessage(error) || i18nT('pages.knowledge.knowledgeGraph.load_failed_unknown')} messagePlacement="below" className="w-full" />
      )}
      {/* busy, not native `disabled`: a disabled button leaves the tab order. */}
      <Btn busy={isFetching} onClick={() => void refetch()}>
        <RotateCcw size={12} className="lucide-inline" /> {i18nT('pages.knowledge.knowledgeGraph.retry')}
      </Btn>
    </div>
  ) : null
  // A failed graph read leaves the entity's documents, a separate read, in reach.
  if (failed && !graphData?.nodes.length) {
    if (!selectedEntity || !onOpenItem) return loadError
    return <div className="relative min-h-[420px]">{loadError}
      <KnowledgeEntityDetail key={selectedEntity} name={selectedEntity} phone={phone} onClose={() => onSelectEntity?.(null)} onOpenItem={onOpenItem} />
    </div>
  }
  if (!graphData || !graphData.nodes.length || !layout) {
    const empty = <EmptyState icon={<Network size={40} />} title={i18nT('pages.knowledge.knowledgeGraph.no_graph_data_yet')}
      subtitle={i18nT('pages.knowledge.knowledgeGraph.ingest_documents_to_build_the_entity_graph')} />
    // An entity opened from a document or the search still lists its documents with no graph to draw.
    if (!selectedEntity || !onOpenItem) return empty
    return <div className="relative min-h-[420px]">{empty}
      <KnowledgeEntityDetail key={selectedEntity} name={selectedEntity} phone={phone} onClose={() => onSelectEntity?.(null)} onOpenItem={onOpenItem} />
    </div>
  }
  const counts = i18nT('pages.knowledge.knowledgeGraph.graph_counts', {
    nodes: i18nT('pages.knowledge.knowledgeGraph.nodes_count', { count: graphData.nodes.length }),
    edges: i18nT('pages.knowledge.knowledgeGraph.edges_count', { count: graphData.edges.length }),
  })
  const filter = sources && sources.length > 1 ? <span className="flex shrink-0 items-center gap-1">
    <Filter size={10} />
    <SimpleSelect options={sources.map(s => s.id)} optionLabels={sources.map(s => s.name)} value={selectedSourceId} onChange={setSelectedSourceId}
      clearLabel={i18nT('pages.knowledge.knowledgeGraph.all_sources')} aria-label={i18nT('pages.knowledge.knowledgeGraph.filter_by_source')} className={phone ? 'min-w-[9rem]' : 'h-6 min-w-[8.5rem] text-[11px] px-1.5'} />
  </span> : null
  return <GraphCanvas layout={layout} loadError={loadError} counts={counts} filter={filter}
    selectedEntity={selectedEntity} onSelectEntity={onSelectEntity} onOpenItem={onOpenItem} />
}

function GraphCanvas({ layout, loadError, counts, filter, selectedEntity, onSelectEntity, onOpenItem }: {
  layout: KnowledgeLayout
  loadError: React.ReactNode
  counts: string
  filter: React.ReactNode
  selectedEntity: string | null
  onSelectEntity?: (name: string | null) => void
  onOpenItem?: (id: string) => void
}) {
  const phone = useIsMobile()
  const touch = useIsTouchDevice()
  const reduced = useReducedMotion()
  // Read at each gesture and flight, so turning reduced motion on takes effect at once.
  const reducedRef = useRef(reduced)
  reducedRef.current = reduced
  const canvasRef = useRef<HTMLDivElement>(null)
  const cosmosRef = useRef<CosmosGraph | null>(null)
  const viewRef = useRef<View>({ cx: 0, cy: 0, k: 1 })
  const sizeRef = useRef<Size>({ width: 800, height: CANVAS_PX })
  const colorsRef = useRef<GraphColors | null>(null)
  const hoveredRef = useRef<number | null>(null)
  const pressRef = useRef<{ x: number; y: number; moved: number }>({ x: 0, y: 0, moved: 0 })
  const settleRef = useRef<number | null>(null)
  const flightRef = useRef<number | null>(null)
  const labelSink = useRef<(labels: PlacedLabel[]) => void>(() => {})
  const labelsRef = useRef<PlacedLabel[]>([])
  const [hover, setHover] = useState<PlacedLabel | null>(null)
  const [outOff, setOutOff] = useState(true)
  const [peekHost, setPeekHost] = useState<HTMLDivElement | null>(null)
  /** Why the canvas could not start (no WebGL): shown with its reason, as the memory graph shows it. */
  const [canvasError, setCanvasError] = useState<{ error: unknown } | null>(null)
  /** The canvas of this layout is up and measured: an entity opened before then is flown to after. */
  const [ready, setReady] = useState<KnowledgeLayout | null>(null)
  const phoneRef = useRef(phone)
  phoneRef.current = phone
  const onSelectRef = useRef(onSelectEntity)
  onSelectRef.current = onSelectEntity
  const touchRef = useRef(touch)
  touchRef.current = touch

  // Entities are addressed by name; the canvas by index. The first of a name wins.
  const indexOf = useMemo(() => {
    const m = new Map<string, number>()
    layout.nodes.forEach((n, i) => { if (!m.has(n.name)) m.set(n.name, i) })
    return m
  }, [layout])
  const selected = selectedEntity != null ? indexOf.get(selectedEntity) ?? null : null
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  /** The opened entity and its neighbours: these keep their colour and their names. */
  const kept = useMemo(() => (selected === null ? null : new Set([selected, ...layout.neighbours[selected]])), [selected, layout])
  const keptRef = useRef(kept)
  keptRef.current = kept
  const keptIds = useMemo(() => (kept ? new Set([...kept].map(i => layout.nodes[i].id)) : null), [kept, layout])

  const measure = useRef<{ ctx: CanvasRenderingContext2D | null; family: string; widths: Map<string, number> } | null>(null)
  const widthOf = useCallback((t: string, px: number, bold = false) => {
    if (!measure.current) {
      const cs = canvasRef.current ? getComputedStyle(canvasRef.current) : null
      measure.current = { ctx: document.createElement('canvas').getContext('2d'), family: cs?.fontFamily || 'sans-serif', widths: new Map() }
    }
    const { ctx, family, widths } = measure.current
    const key = `${bold ? 1 : 0}:${px}:${t}`
    let w = widths.get(key)
    if (w === undefined) {
      if (ctx) { ctx.font = `${bold ? 600 : 400} ${px}px ${family}`; w = ctx.measureText(t).width + 12 } else w = t.length * px * 0.6 + 12
      widths.set(key, w)
    }
    return w
  }, [])

  const dotPx = () => dotPxAt(zoomFromFit(viewRef.current, sizeRef.current, layout.bounds))
  /** Names for the view: highest-linked first, the opened entity and its neighbours before all. */
  const placeNames = useCallback(() => {
    const view = viewRef.current, size = sizeRef.current, px = dotPx(), keep = keptRef.current
    const cands = layout.nodes.flatMap((n, i) => {
      const at = toScreen(view, size, n)
      if (at.x < 0 || at.y < 0 || at.x > size.width || at.y > size.height) return []
      return [{ id: n.id, at, text: n.name, rank: (keep?.has(i) ? 1e6 : 0) + (i === selectedRef.current ? 1e6 : 0) + n.degree, mark: px * markSize(n.degree) }]
    })
    const placed = placeLabels(cands, size, phoneRef.current ? NAMES.phone : NAMES.wide, widthOf, [], undefined, [CONTROLS_BOX(size, touchRef.current)])
    labelsRef.current = placed
    labelSink.current(placed)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- dotPx reads refs only
  }, [layout, widthOf])
  /** While a hand moves the view the names ride with their entities; the settle places them again. */
  const followNames = useCallback(() => {
    const view = viewRef.current, size = sizeRef.current
    const byId = new Map(layout.nodes.map(n => [n.id, n]))
    const moved = labelsRef.current.map(l => {
      const n = byId.get(l.id)
      if (!n) return l
      const at = toScreen(view, size, n)
      return { ...l, at, box: { ...l.box, x: l.box.x + at.x - l.at.x, y: l.box.y + at.y - l.at.y } }
    })
    labelsRef.current = moved
    labelSink.current(moved)
  }, [layout])

  /** Push the view to cosmos.gl: its transform puts layout point (cx, cy) mid-screen. */
  const applyView = useCallback(() => {
    const g = cosmosRef.current
    if (!g) return
    const { cx, cy, k } = viewRef.current, { width: w, height: h } = sizeRef.current, o = COSMOS_SPACE / 2
    g.setViewTransform({ k, x: w / 2 - k * cx + k * o - (k * w) / 2, y: h / 2 + k * cy - k * o - (k * h) / 2 })
    const px = dotPx()
    if (g.config.pointSizeScale !== px) g.setConfigPartial({ pointSizeScale: px })
    setOutOff(atFloor(viewRef.current.k, floorK(layout.bounds, sizeRef.current)))
    // eslint-disable-next-line react-hooks/exhaustive-deps -- dotPx reads refs only
  }, [layout])
  const viewChanged = useCallback(() => {
    applyView(); followNames(); setHover(null)
    if (settleRef.current) clearTimeout(settleRef.current)
    settleRef.current = window.setTimeout(() => { settleRef.current = null; placeNames() }, SETTLE_MS)
  }, [applyView, followNames, placeNames])
  const stopFlight = () => { if (flightRef.current !== null) { cancelAnimationFrame(flightRef.current); flightRef.current = null } }
  /** Move the camera to `to` in the memory graph's motion (MOTION_MS, ease out); at once when motion is reduced. */
  const flyTo = useCallback((to: View) => {
    stopFlight()
    const from = viewRef.current
    if (reducedRef.current) { viewRef.current = to; applyView(); placeNames(); return }
    const start = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, (now - start) / MOTION_MS), e = easeOut(t)
      viewRef.current = { cx: from.cx + (to.cx - from.cx) * e, cy: from.cy + (to.cy - from.cy) * e, k: from.k * (to.k / from.k) ** e }
      applyView(); followNames()
      if (t < 1) flightRef.current = requestAnimationFrame(step)
      else { flightRef.current = null; placeNames() }
    }
    flightRef.current = requestAnimationFrame(step)
  }, [applyView, followNames, placeNames])
  const fit = useCallback(() => flyTo(fitBox(layout.bounds, sizeRef.current)), [flyTo, layout])

  /** Colours for the theme and the opened entity: the rest go toward the canvas's colour. */
  const paint = useCallback(() => {
    const g = cosmosRef.current, colors = colorsRef.current
    if (!g || !colors) return
    const hue = topicColors(layout.groups, layout.bounds, colors.dark).dot, keep = keptRef.current, sel = selectedRef.current
    const rgba = new Float32Array(layout.nodes.length * 4)
    layout.nodes.forEach((n, i) => {
      mixInto(rgba, i * 4, hue.get(n.group) ?? colors.unclustered, colors.backgroundRgb, keep && !keep.has(i) ? SELECTION_DIM_SHARE : 0)
      rgba[i * 4 + 3] = DOT_ALPHA
    })
    g.setPointColors(rgba)
    const lines = new Float32Array(layout.links.length * 4), [lr, lg, lb] = colors.labelRgb
    layout.links.forEach(([a, b], i) => {
      const lit = sel !== null && (a === sel || b === sel)
      lines.set([lr, lg, lb, lit ? 0.9 : sel !== null ? 0.04 : colors.dark ? 0.18 : 0.24], i * 4)
    })
    g.setLinkColors(lines)
    g.setConfigPartial({ focusedPointIndex: sel ?? undefined })
    g.render(0, 0)
  }, [layout])

  // The canvas, built once per layout.
  useEffect(() => {
    const el = canvasRef.current
    if (!el) return
    let disposed = false, teardown: (() => void) | undefined
    void import('@cosmos.gl/graph').then(({ Graph }) => {
      if (disposed) return
      if (el.clientWidth > 0) sizeRef.current = { width: el.clientWidth, height: el.clientHeight }
      colorsRef.current = readGraphColors()
      let g: CosmosGraph
      try {
        g = new Graph(el, {
          enableSimulation: false, pointOcclusionCulling: false, enableZoom: false, enableDrag: false, rescalePositions: false,
          fitViewOnInit: false, scalePointsOnZoom: false, renderLinks: true, linkDefaultWidth: 1, scaleLinksOnZoom: false,
          linkVisibilityDistanceRange: [LINK_NEAR_PX, LINK_FAR_PX], linkVisibilityMinTransparency: LINK_TRACE,
          curvedLinks: true, curvedLinkSegments: 9, curvedLinkControlPointDistance: 0.12,
          backgroundColor: colorsRef.current.background, focusedPointRingColor: colorsRef.current.ring, hoveredPointRingColor: colorsRef.current.ring,
          renderHoveredPointRing: true, pixelRatio: window.devicePixelRatio || 1, transitionDuration: MOTION_MS, attribution: '',
          onPointMouseOver: (index: number) => {
            hoveredRef.current = index
            // A finger has no hover: the names already on screen say what is there.
            if (touchRef.current) return
            const n = layout.nodes[index]
            if (!n || labelsRef.current.some(l => l.id === n.id)) { setHover(null); return }
            const at = toScreen(viewRef.current, sizeRef.current, n)
            setHover(placeLabels([{ id: 'hover', at, text: n.name, rank: 1, mark: dotPx() * markSize(n.degree) }], sizeRef.current, 1, widthOf, [], undefined, [CONTROLS_BOX(sizeRef.current, false)])[0] ?? null)
          },
          onPointMouseOut: () => { hoveredRef.current = null; setHover(null) },
          onPointClick: (index: number) => {
            const n = layout.nodes[index]
            if (n) onSelectRef.current?.(n.name)
          },
          // A press on empty canvas closes the opened entity; not the end of a pan.
          onBackgroundClick: () => { if (pressRef.current.moved < 4) onSelectRef.current?.(null) },
        } as ConstructorParameters<typeof Graph>[1])
      } catch (err) {
        // eslint-disable-next-line no-console -- intentional init-failure diagnostic
        console.warn('KnowledgeGraph: the canvas could not start', err)
        setCanvasError({ error: err })
        return
      }
      cosmosRef.current = g
      silenceCosmosZoom(g)
      // The WebGL device starts after the constructor returns, so a browser without it fails here.
      g.ready.then(undefined, err => { if (!disposed) setCanvasError({ error: err }) })
      const pos = new Float32Array(layout.nodes.length * 2), sizes = new Float32Array(layout.nodes.length), shapes = new Float32Array(layout.nodes.length)
      layout.nodes.forEach((n, i) => { pos[i * 2] = n.x; pos[i * 2 + 1] = n.y; sizes[i] = markSize(n.degree); shapes[i] = TYPE_SHAPE[n.type] ?? 0 })
      g.setPointPositions(pos, true)
      g.setPointSizes(sizes)
      g.setPointShapes(shapes)
      const pairs = new Float32Array(layout.links.length * 2)
      layout.links.forEach(([a, b], i) => { pairs[i * 2] = a; pairs[i * 2 + 1] = b })
      g.setLinks(pairs)
      viewRef.current = fitBox(layout.bounds, sizeRef.current)
      applyView()
      paint()
      placeNames()
      setReady(layout)
      const press = (e: PointerEvent) => { pressRef.current = { x: e.clientX, y: e.clientY, moved: 0 } }
      const drag = (e: PointerEvent) => { const p = pressRef.current; p.moved = Math.max(p.moved, Math.hypot(e.clientX - p.x, e.clientY - p.y)) }
      el.addEventListener('pointerdown', press, { capture: true })
      el.addEventListener('pointermove', drag)
      const { detach } = attachGraphGestures(el, {
        panBy: d => { stopFlight(); viewRef.current = panBy(viewRef.current, d, layout.bounds); viewChanged() },
        zoomAt: (at, f) => { stopFlight(); const v = viewRef.current, size = sizeRef.current; viewRef.current = zoomTo(v, size, at, stretchK(v.k, f, floorK(layout.bounds, size), !reducedRef.current)); viewChanged() },
        release: () => { const to = restingView(viewRef.current, layout.bounds, sizeRef.current); if (to) flyTo(to) },
      }, { overNode: () => hoveredRef.current !== null, onBox: () => {}, onSelect: () => {}, onClear: () => {} })
      let raf = 0
      const resize = new ResizeObserver(() => {
        // Cancel and ask again, never wait on a pending frame: one that never fires would block every later resize.
        if (raf) cancelAnimationFrame(raf)
        raf = requestAnimationFrame(() => {
          raf = 0
          if (disposed || !el.clientWidth) return
          sizeRef.current = { width: el.clientWidth, height: el.clientHeight }
          applyView(); placeNames()
        })
      })
      resize.observe(el)
      // The page's theme: the canvas, the hues and the ring follow it.
      const theme = new MutationObserver(() => {
        colorsRef.current = readGraphColors()
        g.setConfigPartial({ backgroundColor: colorsRef.current.background, focusedPointRingColor: colorsRef.current.ring, hoveredPointRingColor: colorsRef.current.ring })
        paint()
      })
      theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] })
      teardown = () => {
        detach(); resize.disconnect(); theme.disconnect(); if (raf) cancelAnimationFrame(raf)
        el.removeEventListener('pointerdown', press, { capture: true }); el.removeEventListener('pointermove', drag)
        g.destroy()
      }
    }).catch(err => {
      // The renderer chunk failed to load (offline, a new deploy): say so instead of a blank box.
      if (!disposed) setCanvasError({ error: err })
    })
    return () => {
      disposed = true
      stopFlight()
      if (settleRef.current) { clearTimeout(settleRef.current); settleRef.current = null }
      teardown?.()
      cosmosRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one canvas per layout; the callbacks read refs
  }, [layout])

  // An opened entity, tapped or picked from a document or the search, is flown to once the canvas is up.
  useEffect(() => {
    if (ready !== layout) return
    paint(); placeNames()
    if (selected === null) return
    const size = sizeRef.current
    // A wide screen's panel covers the right edge: the opened entity and its neighbours
    // are fitted into the part left free, so none of them sits under the panel.
    const freeWidth = phoneRef.current ? size.width : Math.max(size.width / 2, size.width - PANEL_PX - 68)
    const near = [layout.nodes[selected], ...[...layout.neighbours[selected]].map(i => layout.nodes[i])]
    const box: GraphBbox = [Math.min(...near.map(p => p.x)), Math.min(...near.map(p => p.y)), Math.max(...near.map(p => p.x)), Math.max(...near.map(p => p.y))]
    const fitK = fitBox(layout.bounds, size).k
    const into = fitBox(box, { width: freeWidth, height: size.height }, 48)
    // Never further out than the whole graph, never closer in than six times it.
    const k = Math.min(fitK * 6, Math.max(fitK, into.k))
    flyTo({ cx: into.cx + (size.width / 2 - freeWidth / 2) / k, cy: into.cy, k })
  }, [ready, selected, layout, paint, placeNames, flyTo])
  const close = useCallback(() => onSelectEntity?.(null), [onSelectEntity])
  useEscapeLayer(selectedEntity !== null, close)

  const zoomBy = (f: number) => { const v = viewRef.current, size = sizeRef.current; flyTo(zoomTo(v, size, { x: size.width / 2, y: size.height / 2 }, stretchK(v.k, f, floorK(layout.bounds, size), false))) }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === '+' || e.key === '=') { e.preventDefault(); zoomBy(1 / ZOOM_STEP) }
    else if ((e.key === '-' || e.key === '_') && !outOff) { e.preventDefault(); zoomBy(ZOOM_STEP) }
    else if (e.key === '0') { e.preventDefault(); fit() }
  }

  const node = selected !== null ? layout.nodes[selected] : null
  const legend = <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
    {Object.keys(TYPE_SHAPE).map(t => <span key={t} className="flex items-center gap-1">{TYPE_MARKS[t]}{t}</span>)}
  </span>
  return (
    <div className="border border-border rounded-lg overflow-hidden flex flex-col">
      {loadError}
      {/* A phone's small card for the opened entity covers this box, so the canvas stays whole. */}
      {/* On a phone the box keeps the card's height whether or not one is open, so the canvas never moves. */}
      <div ref={setPeekHost} className={`relative px-4 py-2 border-b border-border flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px] text-muted shrink-0 ${phone ? 'min-h-[116px] content-center' : ''}`}>
        <span>{counts}</span>
        {filter}
        <span className={phone ? 'basis-full' : 'ml-auto'}>{legend}</span>
      </div>
      <div className="relative w-full" style={{ height: phone ? 'max(320px, 62vh)' : CANVAS_PX }}>
        {canvasError
          ? <div className="p-4"><ErrorNotice askAgent testId="knowledge-graph-canvas-error" title={i18nT('pages.knowledge.knowledgeGraph.canvas_unavailable')}
            message={errMessage(canvasError.error) || i18nT('pages.knowledge.knowledgeGraph.load_failed_unknown')} messagePlacement="below" className="w-full" /></div>
          // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- role="application" is the graph's keyboard surface for the keys the fit and zoom buttons name (aria-keyshortcuts), as on the Memory graph
          : <div ref={canvasRef} role="application" aria-label={i18nT('pages.knowledge.knowledgeGraph.graph_region_label')} className="absolute inset-0 focus-ring" data-testid="knowledge-graph-canvas" tabIndex={0} onKeyDown={onKey} />}
        <div className="pointer-events-none absolute inset-0 overflow-hidden">
          <GraphLabels sink={labelSink} initial={labelsRef} track={noTrack} kept={keptIds} />
          {hover && <GraphLabel label={hover} reduced={reduced} testId="knowledge-graph-hover" />}
        </div>
        {!canvasError && <GraphViewControls touch={touch} outOff={outOff} onFit={fit} onZoom={zoomBy} />}
        {/* An entity the graph does not draw (past the top 200, or outside the source filter) still lists its documents. */}
        {selectedEntity !== null && onOpenItem && <KnowledgeEntityDetail key={node?.id ?? `name:${selectedEntity}`} name={node?.name ?? selectedEntity} type={node?.type} phone={phone} touch={touch} peekHost={peekHost} onClose={close} onOpenItem={onOpenItem} />}
      </div>
    </div>
  )
}

const noTrack = () => {}

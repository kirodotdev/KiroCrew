/**
 * A FigJam-style canvas editor: stickies, shapes, text, sections and connectors
 * on an infinite dot grid.
 *
 * Layers, back to front:
 * - the world: shapes (DOM) and connectors (SVG), moved and scaled by the view;
 * - screen chrome: selection, handles, connect dots and the selection toolbar.
 *   Placed from each shape's box on every render, so they follow drags, pans and
 *   zooms and stay crisp at any zoom;
 * - the tool dock and zoom control.
 *
 * Controlled: the parent owns the canvas; every change, live ones included, comes
 * back through `onChange`. Undo history is kept here, one step per gesture.
 * `readOnly` keeps pan and zoom and drops everything that edits.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MutableRefObject, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useImeGuard } from '../../hooks/useImeGuard'
import { copyToClipboard } from '../../utils/clipboard'
import {
  ArrowUpRight, ChevronDown, Circle, Diamond, Frame, Hand, ImagePlus, Maximize2, Minus, MousePointer2, Plus, Square, StickyNote, Type, X,
} from 'lucide-react'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { useIsMobile } from '../../hooks/useIsMobile'
import { InstantTip, useInstantTip } from '../InstantTip'
import {
  CONN_INK, DEFAULT_SIZE, alignOf, defaultAlign, defaultFontSize, fontSizeOf, DEFAULT_TEXT_SIZE, MAX_TEXT_SIZE, MIN_TEXT_SIZE, SECTION_TITLE_H, SWATCH_STYLE, boundsOf, labelScale, nestedSections, newId, pointBounds, sectionMembers, shapeAt, wheelPanStep, wheelZoomFactor, zOrdered,
  type Canvas, type Connector, type Pt, type Shape, type ShapeKind, type Swatch, type TextAlign,
  type EmphasisStyle, emphasisChord, isPlaceholder,
} from './canvasModel'
import { gapPath, guidesFor, inView, snapDelta, type Guides } from './canvasGuides'
import CanvasContextMenu, { type ExtraMenuItem, type MenuAction } from './CanvasContextMenu'
import { newShapeStyle, sharedGroup, sharedStyle, withDefault, type StyleGroup } from './canvasDefaults'
import type { CanvasCamera } from './playback/useCanvasPlayback'
import {
  ACTIVE_STICKER, FLOAT_SHADOW, NOTE_DROP, TAPE, TAPE_SHADOW, noteClip, noteFold, LABEL_ORIGIN, SECTION_RIM, STICKER_EDGE, TAG_SHADOW, solidBorder, stickerRim,
} from './canvasPaint'
import { CANVAS_CLIPBOARD_TYPE, clipForCanvas, copyShapes, pasteClip, restack, setLocked, unlockAll, type CanvasClip } from './canvasEditing'
import ConnectorLabel, { clearOfLabel, labelSize, routeMidpoint } from './ConnectorLabel'
import ConnectorLabelEditor, { labelFrom } from './ConnectorLabelEditor'
import ConnectorToolbar from './ConnectorToolbar'
import DashedOutline from './DashedOutline'
import { emphasisStyle, shapeLook, swatchStyle, textInk } from './shapeLook'
import TextToolbar from './TextToolbar'
import CanvasImage from './CanvasImage'
import CanvasEmbed, { type EmbedRenderer } from './CanvasEmbed'
import ErrorNotice from '../ErrorNotice'
import ImageToolbar from './ImageToolbar'
import { IMAGE_TYPES, lockAspect } from './canvasImages'
import { useCanvasImages, type UploadImage } from './useCanvasImages'
import ShapeToolbar from './ShapeToolbar'
import { textBoxType, useFittedCanvas } from './textFit'
import PageBody, { PAGE_TYPE } from './PageBody'
import {
  SIDES, connectorRoute, lineLookOf, movedSegment, pointBox, segmentDrag, sideAnchor, sideNear, type SegmentDrag, type Side,
} from './connectorGeometry'
import { attach, collapsed, detach, endBox, freePoints, isFree, routeBetween, sameLine, shifted, touches, type End } from './connectorEnds'
import { planLines, plansLines, type PlannedRoute } from './diagramRoutes'
import { BoardLookContext, badgeBox, boardLookFor, dashOf, frameHeadFor, strokeOf, useBoardLook, workText } from './workLook'

type Tool = 'select' | 'hand' | 'connector' | ShapeKind | `host:${string}`

type Box = { x: number; y: number; w: number; h: number }

/**
 * *box* widened, where needed, to the width the text-size menu gives a text box of
 * *fontSize*; its height follows its text on its own (`textFit.ts`).
 */
function fitBox(kind: ShapeKind, fontSize: number | undefined, box: Box): Box {
  if (kind !== 'text' || fontSize === undefined) return box
  return { ...box, w: Math.max(box.w, Math.ceil(fontSize * 4)) }
}

/** A new shape in *box*, styled by *canvas*'s default for its group. */
function newShape(canvas: Canvas, kind: ShapeKind, box: Box): Omit<Shape, 'id'> {
  const style = newShapeStyle(canvas.defaults, kind)
  return { kind, ...fitBox(kind, style.fontSize, box), text: '', ...style }
}

interface View { x: number; y: number; zoom: number }
/** A resize handle: a corner moves two sides, an edge one. */
type Corner = 'nw' | 'ne' | 'sw' | 'se' | 'n' | 'e' | 's' | 'w'
const EDGE_CURSOR: Record<'n' | 'e' | 's' | 'w', string> = { n: 'ns-resize', s: 'ns-resize', e: 'ew-resize', w: 'ew-resize' }

type Drag =
  | { kind: 'pan'; sx: number; sy: number; view0: View }
  | { kind: 'move'; start: Pt; origin: Map<string, Pt>; snapshot: Canvas; moved: boolean; copy: boolean; sel: Set<string> }
  | { kind: 'resize'; id: string; corner: Corner; start: Pt; box0: Shape; snapshot: Canvas }
  | { kind: 'marquee'; sx: number; sy: number; cx: number; cy: number; base: Set<string> }
  // A new connector from a shape (`fromSide` is the connect dot it was dragged
  // from), or, with no `from`, a free line from the point `start`.
  // `free` is Ctrl held, which places a free end off the grid.
  | { kind: 'connect'; from?: string; fromSide?: Side; start: Pt; at: Pt; free?: boolean }
  // One end of the selected connector, dragged to another side or shape, or off onto the canvas.
  | { kind: 'reattach'; id: string; end: End; start: Pt; at: Pt; free?: boolean }
  // The selected line by its body, when both its ends are free: the whole line moves.
  | { kind: 'line'; id: string; start: Pt; snapshot: Canvas; moved: boolean }
  // One segment of the selected elbow, slid sideways to reshape its route.
  | { kind: 'segment'; id: string; seg: SegmentDrag; start: Pt; snapshot: Canvas }
  // A press with a shape tool: a click drops a default-sized shape, a drag sizes
  // it. `id` is set once the drag has started and the shape exists.
  | { kind: 'create'; shape: ShapeKind; start: Pt; snapshot: Canvas; id: string | null }

const MIN_ZOOM = 0.2
const MAX_ZOOM = 3
const GRID = 24
/** Drags snap at half the dot spacing, so a shape can sit on a dot or midway. */
const SNAP = GRID / 2
/** How close, in screen pixels, an edge or centre must come to another shape's to snap to it. */
const GUIDE_REACH = 6
/** The guides' colour. */
const GUIDE_INK = 'var(--accent)'
const HISTORY_CAP = 100
/** Screen px around a hovered shape that still count as hovering it, so its connect dots (14px out) stay reachable. */
const HOVER_MARGIN = 24
/** Screen px within which a dragged connector end snaps onto a side's midpoint. */
const SIDE_REACH = 28
/** Screen px a line end must travel before a release on empty canvas leaves it there: shorter is a slip. */
const FREE_REACH = 8
const DOT_OFFSET = 18
/** Two presses on one line this close together are a double-click (ms). */
const DOUBLE_PRESS_MS = 450
/** How long the pointer rests on a dock tool before its tooltip shows. */
const TIP_DELAY_MS = 500
/** Screen px between a selected shape and its ring: clear of the sticker's white edge. */
const SEL_GAP = 9
/** Screen px between a selection and its toolbar. */
const TOOLBAR_GAP = 14
/** Screen px a selection toolbar needs, with a margin to the canvas edge. */
const TOOLBAR_ROOM = 60
/** Screen px the tallest toolbar panel (the colour picker) needs to open in. */
const PANEL_ROOM = 340

/**
 * Where a dragged connector end lands: on a side's midpoint when it is within
 * reach (so a dot is a precise target, even just outside its shape), else on the
 * body of the shape under it, which leaves the side to face the other end.
 */
function dropOn(shapes: Shape[], p: Pt, zoom: number, not?: string): { shape: Shape; side?: Side } | null {
  const reach = SIDE_REACH / zoom
  let best: { shape: Shape; side: Side; d: number } | null = null
  for (const s of shapes) {
    // A section is a container, not something a line joins to.
    if (s.id === not || s.kind === 'section') continue
    const side = sideNear(s, p, reach)
    if (!side) continue
    const a = sideAnchor(s, side)
    const d = Math.hypot(a.x - p.x, a.y - p.y)
    if (!best || d < best.d) best = { shape: s, side, d }
  }
  if (best) return { shape: best.shape, side: best.side }
  const hit = shapeAt(shapes, p, { zoom })
  return hit && hit.id !== not && hit.kind !== 'section' ? { shape: hit } : null
}

/** Whether *p* is on shape *id*, the shape `dropOn` leaves out as a target, locked or not. */
const releasedOn = (shapes: Shape[], p: Pt, zoom: number, id: string) => shapeAt(shapes, p, { zoom, locked: true })?.id === id

const connColor = (c: Pick<Connector, 'color'>) => (c.color ? SWATCH_STYLE[c.color].stroke : CONN_INK)
/** A sticky's folded corner and its tape, in canvas units. */
const NOTE_FOLD = 22
const NOTE_TAPE = { w: 56, h: 18 }

/**
 * How far a sticky leans, in degrees: the same for a note every time it is drawn
 * (read from its id), between -3 and 3, so a board of notes looks pinned up by
 * hand. Only the drawing leans; its box, selection and connectors stay square.
 */
export function noteTilt(id: string): number {
  let h = 0
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0
  return Math.round(((((h % 61) + 61) % 61) / 10 - 3) * 10) / 10
}

/**
 * What Copy last took, and the canvas it came from. Kept for the tab rather than
 * per canvas, so a copy pastes into another canvas too (transferring stored
 * pictures where supported, see `clipForCanvas`); it never leaves the page.
 */
let canvasClipboard: { clip: CanvasClip; from: string | undefined } | null = null

/** Below this zoom the connect dots are hidden: you are surveying the canvas, not wiring shapes. */
const MIN_CONNECT_ZOOM = 0.5

/** The closest the background dots may sit on screen, in px, before every other one drops out. */
const MIN_DOT_GAP = 16

/**
 * The dots' spacing on screen at *zoom*. Zooming out would pack them tighter and
 * tighter, so as in FigJam each time the gap falls under MIN_DOT_GAP the grid
 * doubles (every other row and column goes) and the gap springs back.
 */
export function dotSpacing(zoom: number): number {
  const gap = GRID * zoom
  const halvings = gap >= MIN_DOT_GAP ? 0 : Math.ceil(Math.log2(MIN_DOT_GAP / gap))
  return gap * 2 ** halvings
}

/** Arrow key to the (x, y) direction it nudges. */
const ARROWS: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
/** Snap a world coordinate to the snap grid; Ctrl held during a drag turns it off. */
const snap = (v: number, on: boolean) => (on ? Math.round(v / SNAP) * SNAP : Math.round(v))
/** A free line end on the grid, as a moved shape lands; off it while Ctrl is held. */
const snapPt = (p: Pt, on: boolean): Pt => ({ x: snap(p.x, on), y: snap(p.y, on) })

const TOOL_KEYS: { tool: Tool; key: string }[] = [
  { tool: 'select', key: 'V' },
  { tool: 'hand', key: 'H' },
  { tool: 'sticky', key: 'S' },
  { tool: 'rect', key: 'R' },
  { tool: 'ellipse', key: 'O' },
  { tool: 'diamond', key: 'D' },
  { tool: 'text', key: 'T' },
  { tool: 'section', key: 'F' },
  { tool: 'connector', key: 'L' },
]
const TOOL_BY_KEY = new Map(TOOL_KEYS.map(t => [t.key.toLowerCase(), t.tool]))

export interface CanvasEditorProps {
  canvas: Canvas
  onChange: (next: Canvas) => void
  /** Pan and zoom only: no tools, no selection, no edits. */
  readOnly?: boolean
  /**
   * Changes when the canvas is replaced from outside (another tab, an agent, a
   * reload) rather than by an edit here. The undo history goes with it: undoing
   * would write back a document that no longer exists, over the one that does.
   */
  epoch?: number
  /** The address of an image shape's file, or undefined when this canvas cannot serve it. */
  imageSrc?: (file: string) => string | undefined
  /** What an embed's pointer shows, drawn by the host (`CanvasEmbed`). */
  renderEmbed?: EmbedRenderer
  /** Stores a picture for this canvas; without it, pictures cannot be added here. */
  uploadImage?: UploadImage
  /**
   * Which canvas this is (the artifact's slug), so a paste can tell a copy from
   * another canvas, whose pictures this one cannot serve. Without it every paste
   * counts as coming from this canvas.
   */
  documentId?: string
  /**
   * Drawn above the shapes, told where each shape is on screen, so it pans and
   * zooms with the canvas. Its layer takes no pointer events; a child that should
   * be clickable turns them back on.
   */
  overlay?: (view: OverlayView) => ReactNode
  /** More right-click items after the canvas's own, for where the menu opened and the shapes it acts on. */
  extraMenuItems?: (at: Pt, ids: string[]) => ExtraMenuItem[]
  /** The host's own dock tools, after the canvas's. */
  hostTools?: HostTool[]
  /** Drawn just above the dock, for a host tool that opens something there. */
  aboveDock?: ReactNode
  /** The host's own control just left of the zoom, top right (the board's mode). */
  besideZoom?: ReactNode
  /** Filled with a handle on the view, for a host that moves the camera itself (change playback). */
  camera?: MutableRefObject<CanvasCamera | null>
}

/** *b* with line *id*'s label set to *label*. */
const withLabel = (b: Canvas, id: string, label: string | undefined): Canvas => ({ ...b, connectors: b.connectors.map(k => (k.id === id ? { ...k, label } : k)) })

/**
 * A dock tool the host owns. A `place` tool is picked like any other and hands the
 * next click on the canvas to `onPlace`, then the dock goes back to Select; a
 * `toggle` tool only calls `onToggle`, and `active` says whether it is on.
 */
export type HostTool =
  | { id: string; icon: ReactNode; label: string; key?: string; mode: 'place'; onPlace: (at: Pt) => void }
  | { id: string; icon: ReactNode; label: string; key?: string; mode: 'toggle'; active: boolean; onToggle: () => void }

/** A shape's box in the canvas's own px. */
export interface ScreenBox { x: number; y: number; w: number; h: number }

/** Where things on the canvas are on screen, in the canvas's own px. */
export interface OverlayView { place: (s: Shape) => ScreenBox; point: (p: Pt) => Pt }

export default function CanvasEditor({ canvas: stored, onChange: save, readOnly = false, epoch = 0, imageSrc, renderEmbed, uploadImage, documentId, overlay, extraMenuItems, hostTools = [], aboveDock, besideZoom, camera }: CanvasEditorProps) {
  const { t } = useTranslation()
  const root = useRef<HTMLDivElement>(null)
  // Only the copy/cut event belonging to a keyboard selection may replace the system clipboard.
  const pendingCopy = useRef(false)
  // While a menu copy cannot replace the system payload, that payload may still
  // be an older screenshot. Keep pasting the board until we leave the window.
  const menuCopy = useRef<typeof canvasClipboard>(null)
  useEffect(() => {
    const clear = () => { menuCopy.current = null }
    window.addEventListener('blur', clear)
    return () => window.removeEventListener('blur', clear)
  }, [])
  // Everything here works on the canvas as shown, each text box at the height its
  // text takes; what goes out, and into the undo history, is what the file says.
  const { canvas, toFile } = useFittedCanvas(stored, root)
  const onChange = useCallback((next: Canvas) => save(toFile(next)), [save, toFile])
  const [view, setView] = useState<View>({ x: 120, y: 100, zoom: 1 })
  const [tool, setTool] = useState<Tool>('select')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [selectedConn, setSelectedConn] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  /** The embed whose live view takes the pointer (entered with a double-click). */
  const [entered, setEntered] = useState<string | null>(null)
  useEffect(() => {
    if (!entered) return
    const leave = (e: KeyboardEvent) => { if (e.key === 'Escape') setEntered(null) }
    window.addEventListener('keydown', leave)
    return () => window.removeEventListener('keydown', leave)
  }, [entered])
  /** The line whose label is being typed. */
  const [labeling, setLabeling] = useState<string | null>(null)
  const linePress = useRef<{ id: string; t: number; x: number; y: number } | null>(null)
  // Selecting another line, or none, ends the typing.
  if (labeling && labeling !== selectedConn) setLabeling(null)
  const [hovered, setHovered] = useState<string | null>(null)
  // True once the pointer was on the hovered shape or its dots: only then may its margin outrank a shape below.
  const reachedHovered = useRef(false)
  const [drag, setDrag] = useState<Drag | null>(null)
  /** Alignment and spacing guides shown while a shape is moved, drawn or resized. */
  const [guides, setGuides] = useState<Guides | null>(null)
  /** The open right-click menu: where (canvas px and canvas units) and which shapes it acts on. */
  const [menu, setMenu] = useState<{ x: number; y: number; at: Pt; ids: string[] } | null>(null)
  const closeMenu = useCallback(() => setMenu(null), [])
  const [spaceDown, setSpaceDown] = useState(false)

  const tools: { tool: Tool; icon: ReactNode; label: string; key: string }[] = [
    { tool: 'select', icon: <MousePointer2 size={18} />, label: t('components.canvas.tool_select'), key: 'V' },
    { tool: 'hand', icon: <Hand size={18} />, label: t('components.canvas.tool_hand'), key: 'H' },
    { tool: 'sticky', icon: <StickyNote size={18} />, label: t('components.canvas.tool_sticky'), key: 'S' },
    { tool: 'rect', icon: <Square size={18} />, label: t('components.canvas.tool_rect'), key: 'R' },
    { tool: 'ellipse', icon: <Circle size={18} />, label: t('components.canvas.tool_ellipse'), key: 'O' },
    { tool: 'diamond', icon: <Diamond size={18} />, label: t('components.canvas.tool_diamond'), key: 'D' },
    { tool: 'text', icon: <Type size={18} />, label: t('components.canvas.tool_text'), key: 'T' },
    { tool: 'section', icon: <Frame size={18} />, label: t('components.canvas.tool_section'), key: 'F' },
    { tool: 'connector', icon: <ArrowUpRight size={18} />, label: t('components.canvas.tool_connector'), key: 'L' },
  ]

  // The latest values for handlers that outlive a render (window listeners).
  const canvasRef = useRef(canvas)
  canvasRef.current = canvas
  const viewRef = useRef(view)
  viewRef.current = view
  useEffect(() => {
    if (!camera) return
    camera.current = {
      get: () => viewRef.current,
      set: v => { viewRef.current = v; setView(v) },
      size: () => ({ w: root.current?.clientWidth ?? 0, h: root.current?.clientHeight ?? 0 }),
    }
    return () => { camera.current = null }
  }, [camera])
  const undo = useRef<{ before: Canvas; after: Canvas }[]>([])
  const redo = useRef<{ before: Canvas; after: Canvas }[]>([])
  /** Further values replace the top colour entry unless a fresh gesture starts. */
  const liveColour = useRef(false)
  /** The image whose alt text is being typed: each keystroke replaces its one history entry. */
  const liveAlt = useRef<string | null>(null)

  /** The line whose label is being typed and its label when typing began; the typing is saved as it goes. */
  const labelStart = useRef<{ id: string; label: string | undefined } | null>(null)

  const commit = useCallback((next: Canvas, before: Canvas = canvasRef.current) => {
    liveColour.current = false
    liveAlt.current = null
    const after = toFile(next)
    // A label typed so far is its own undo step, taken before this one (an image
    // landing mid-edit, say), so each undo takes back one thing.
    const typed = labelStart.current
    const now = typed ? before.connectors.find(k => k.id === typed.id)?.label : undefined
    const steps = typed && now !== typed.label ? [{ before: toFile(withLabel(before, typed.id, typed.label)), after: toFile(before) }] : []
    if (typed) labelStart.current = { ...typed, label: now }
    undo.current = [...undo.current, ...steps, { before: toFile(before), after }].slice(-HISTORY_CAP)
    redo.current = []
    save(after)
  }, [save, toFile])

  // Going read-only (a past version opened, say) drops whatever was mid-edit.
  useEffect(() => {
    if (!readOnly) return
    setSelected(new Set())
    setSelectedConn(null)
    setEditing(null)
    setMenu(null)
    setTool('select')
  }, [readOnly])

  // A locked shape is never picked, however it became locked: an undo can restore
  // a lock on a shape that is selected, and an outside change can lock or remove
  // one. Every action on the selection (resize, delete, edit, restyle) reads this
  // set, so pruning it here keeps all of them off locked shapes.
  useEffect(() => {
    const usable = new Set(canvas.shapes.filter(s => !s.locked).map(s => s.id))
    setSelected(cur => ([...cur].every(id => usable.has(id)) ? cur : new Set([...cur].filter(id => usable.has(id)))))
  }, [canvas.shapes])

  const screenBox = (s: { x: number; y: number; w: number; h: number }) => ({
    x: s.x * view.zoom + view.x, y: s.y * view.zoom + view.y, w: s.w * view.zoom, h: s.h * view.zoom,
  })
  const toScreen = (p: Pt): Pt => ({ x: p.x * view.zoom + view.x, y: p.y * view.zoom + view.y })
  const toWorld = useCallback((clientX: number, clientY: number): Pt => {
    const r = root.current?.getBoundingClientRect()
    const v = viewRef.current
    return { x: (clientX - (r?.left ?? 0) - v.x) / v.zoom, y: (clientY - (r?.top ?? 0) - v.y) / v.zoom }
  }, [])

  const byId = useMemo(() => new Map(canvas.shapes.map(s => [s.id, s])), [canvas.shapes])
  const nested = useMemo(() => nestedSections(canvas.shapes), [canvas.shapes])
  const selShapes = canvas.shapes.filter(s => selected.has(s.id))
  const selBox = boundsOf(selShapes)
  // The selection toolbar acts on shapes of one kind: a single shape, or several
  // of the same kind so ten cards take a colour at once. Kinds mixed together
  // share no controls, so the toolbar stays away; such a selection still moves,
  // deletes and copies as one.
  const oneKind = selShapes.length > 0 && selShapes.every(s => s.kind === selShapes[0].kind)
  const hoveredShape = hovered ? byId.get(hovered) : undefined
  // Connect dots: on the hovered shape or the one selected, never on a section, and not
  // when zoomed out so far that you are looking at the overall picture, not joining things.
  const dotCandidate = hoveredShape ?? (selShapes.length === 1 && !selShapes[0].locked ? selShapes[0] : undefined)
  const dotShape = !readOnly && dotCandidate && dotCandidate.kind !== 'section' && view.zoom >= MIN_CONNECT_ZOOM ? dotCandidate : undefined

  // ---- zoom ------------------------------------------------------------------

  const zoomAt = useCallback((sx: number, sy: number, factor: number) => {
    setView(v => {
      const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, v.zoom * factor))
      const k = zoom / v.zoom
      return { zoom, x: sx - (sx - v.x) * k, y: sy - (sy - v.y) * k }
    })
  }, [])

  useEffect(() => {
    const el = root.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      if ((e.target as HTMLElement).closest('[data-canvas-ui]')) return
      e.preventDefault()
      if (e.ctrlKey || e.metaKey) {
        const r = el.getBoundingClientRect()
        zoomAt(e.clientX - r.left, e.clientY - r.top, wheelZoomFactor(e.deltaY))
      } else {
        setView(v => ({ ...v, x: v.x - wheelPanStep(e.deltaX, e.deltaMode), y: v.y - wheelPanStep(e.deltaY, e.deltaMode) }))
      }
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [zoomAt])

  const fit = () => {
    // Free line ends count too, so a line drawn away from every shape stays in view.
    const b = pointBounds([...canvas.shapes.flatMap(s => [{ x: s.x, y: s.y }, { x: s.x + s.w, y: s.y + s.h }]), ...freePoints(canvas.connectors)])
    const r = root.current?.getBoundingClientRect()
    if (!b || !r) { setView({ x: 120, y: 100, zoom: 1 }); return }
    const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.min((r.width - 160) / b.w, (r.height - 200) / b.h, 1.4)))
    setView({ zoom, x: (r.width - b.w * zoom) / 2 - b.x * zoom, y: (r.height - b.h * zoom) / 2 - b.y * zoom - 30 })
  }

  /** Zoom by *factor* about the middle of the canvas, as the zoom menu's steps do. */
  const zoomBy = (factor: number) => {
    const r = root.current?.getBoundingClientRect()
    if (r) zoomAt(r.width / 2, r.height / 2, factor)
  }

  // A phone's canvas is narrower than a selection toolbar and its panels, so there
  // the toolbar sits across the top of the canvas (under zoom, or under what the host
  // floats over that edge: `--canvas-top-inset`) instead of over the selection, and its
  // panels open beneath it, as wide as the canvas.
  //
  // On a desktop the toolbar sits above what it acts on, and goes below it when
  // the canvas has no room above for the toolbar, or less room above than below
  // for the panels it opens (`below` turns them downwards, see `TOOLBAR_PANEL`).
  const narrow = useIsMobile()
  const toolbarAt = (x: number, top: number, bottom: number): { style: CSSProperties; below: boolean } => {
    if (narrow) return { style: { left: 12, right: 12, top: 'var(--canvas-top-inset, 56px)', display: 'flex', justifyContent: 'center', zIndex: 8 }, below: true }
    // Unmeasured (not laid out yet), the canvas counts as unbounded below.
    const height = root.current?.clientHeight || Infinity
    const roomAbove = top - TOOLBAR_GAP
    const roomBelow = height - bottom - TOOLBAR_GAP
    const below = roomAbove < TOOLBAR_ROOM || (roomAbove < PANEL_ROOM && roomBelow > roomAbove)
    return below
      ? { style: { left: x, top: Math.min(bottom + TOOLBAR_GAP, height - TOOLBAR_ROOM), transform: 'translateX(-50%)', zIndex: 8 }, below }
      : { style: { left: x, top: top - TOOLBAR_GAP, transform: 'translate(-50%, -100%)', zIndex: 8 }, below }
  }

  // ---- creating and editing ------------------------------------------------------

  const images = useCanvasImages({
    uploadImage, readOnly, canvasRef, commit, toWorld,
    viewCentre: () => {
      const r = root.current?.getBoundingClientRect()
      return r ? toWorld(r.left + r.width / 2, r.top + r.height / 2) : { x: 0, y: 0 }
    },
    select: ids => { setSelected(new Set(ids)); setSelectedConn(null) },
  })

  // A new shape is selected and ready to type into, as in FigJam.
  const finishCreate = (id: string) => {
    setSelected(new Set([id]))
    setSelectedConn(null)
    setTool('select')
    setEditing(id)
  }

  const create = (kind: ShapeKind, at: Pt) => {
    const size = DEFAULT_SIZE[kind]
    const shape: Shape = { id: newId(), ...newShape(canvasRef.current, kind, { x: snap(at.x - size.w / 2, true), y: snap(at.y - size.h / 2, true), ...size }) }
    commit({ ...canvasRef.current, shapes: [...canvasRef.current.shapes, shape] })
    finishCreate(shape.id)
  }
  // The drag listeners live across renders; this keeps them on the current `create`.
  const createRef = useRef(create)
  createRef.current = create

  /** The shapes in view, bar those `skip` names, that guides compare against, and the snap reach in canvas units. */
  const guideTargets = (shapes: Shape[], skip: (id: string) => boolean) => {
    const v = viewRef.current
    const r = root.current!.getBoundingClientRect()
    const area = { x: -v.x / v.zoom, y: -v.y / v.zoom, w: r.width / v.zoom, h: r.height / v.zoom }
    return { others: shapes.filter(s => !skip(s.id) && inView(s, area)), tol: GUIDE_REACH / v.zoom }
  }

  /** The box a drag from `a` to `b` draws, on the grid unless `free`; stickies stay square, and so does any shape while `square` (Shift) is held. */
  const dragBox = (kind: ShapeKind, a0: Pt, b0: Pt, free = false, square = false) => {
    const a = { x: snap(a0.x, !free), y: snap(a0.y, !free) }
    const b = { x: snap(b0.x, !free), y: snap(b0.y, !free) }
    let w = Math.max(GRID, Math.abs(b.x - a.x))
    let h = Math.max(GRID, Math.abs(b.y - a.y))
    if (kind === 'sticky' || (square && kind !== 'text')) { w = h = Math.max(w, h) }
    const x = b.x < a.x ? a.x - w : a.x
    const y = b.y < a.y ? a.y - h : a.y
    return { x, y, w, h }
  }

  const setText = (id: string, text: string) => {
    onChange({ ...canvasRef.current, shapes: canvasRef.current.shapes.map(s => (s.id === id ? { ...s, text } : s)) })
  }

  const editStart = useRef<Canvas | null>(null)
  useEffect(() => { if (editing) editStart.current = toFile(canvasRef.current) }, [editing, toFile])
  /**
   * Ends the text edit and returns the document it leaves. A handler that goes on
   * to read the canvas reads this, since the render that carries it comes later.
   */
  const endEdit = (): Canvas => {
    const id = editing
    setEditing(null)
    const b = canvasRef.current
    if (!id) return b
    const shape = b.shapes.find(s => s.id === id)
    // An empty text box or sticky is nothing: it goes when its edit ends.
    const removed = !!shape && isPlaceholder(shape)
    const shown = removed ? removeShapes(b, new Set([id])) : b
    // Compared as the file says it: a box fitted on screen but not edited is no change.
    const next = toFile(shown)
    const top = undo.current[undo.current.length - 1]
    // Only a shape that was already empty when its edit began is a placeholder.
    // One that had text (a paste, a duplicate) is a real deletion, so it gets its
    // own undo step even when that leaves the canvas as it was before the paste.
    const wasEmpty = !editStart.current?.shapes.find(s => s.id === id)?.text.trim()
    if (removed && wasEmpty && top && JSON.stringify(top.before) === JSON.stringify(next)) {
      // A new shape left empty: the canvas is back where it was before the shape
      // was made, so the step that made it goes rather than a second step being
      // added, and one undo never brings back an empty placeholder.
      undo.current.pop()
      save(next)
    } else if (editStart.current && JSON.stringify(editStart.current) !== JSON.stringify(next)) commit(next, editStart.current)
    else if (removed) save(next)
    editStart.current = null
    return shown
  }

  const removeShapes = (b: Canvas, ids: Set<string>): Canvas => ({
    ...b,
    shapes: b.shapes.filter(s => !ids.has(s.id)),
    connectors: b.connectors.filter(c => !touches(c, ids)),
  })

  const deleteSelection = () => {
    const b = canvasRef.current
    if (selectedConn) { commit({ ...b, connectors: b.connectors.filter(c => c.id !== selectedConn) }); setSelectedConn(null); return }
    if (!selected.size) return
    commit(removeShapes(b, selected))
    setSelected(new Set())
  }

  /** A connector's route; the end being dragged follows the pointer and snaps to sides. */
  const lines = lineLookOf(canvas.mode)
  const boardLook = useMemo(() => boardLookFor(canvas.mode), [canvas.mode])
  const corners = boardLook.corners
  // A diagram board's lines are routed together, round what lies between their shapes.
  const planned = useMemo(() => (plansLines(canvas.mode) ? planLines(canvas.shapes, canvas.connectors, lines) : null), [canvas.mode, canvas.shapes, canvas.connectors, lines])
  const labelAt = (c: Connector, route: { points: Pt[] }) => (route as Partial<PlannedRoute>).label?.at ?? routeMidpoint(route.points, c.line === 'curve')
  const routeOf = (c: Connector) => {
    if (drag?.kind === 'reattach' && drag.id === c.id) {
      const from = endBox(c, 'from', byId)
      const to = endBox(c, 'to', byId)
      if (!from || !to) return null
      const drop = dropOn(canvas.shapes, drag.at, view.zoom, drag.end === 'from' ? c.to : c.from)
      const box = drop?.shape ?? pointBox(snapPt(drag.at, !drag.free))
      return drag.end === 'from'
        ? connectorRoute(box, to, { ...c, fromSide: drop?.side, route: undefined }, lines)
        : connectorRoute(from, box, { ...c, toSide: drop?.side, route: undefined }, lines)
    }
    return planned?.get(c.id) ?? routeBetween(c, byId, lines)
  }

  const updateConn = (id: string, patch: Partial<Connector>) => {
    const b = canvasRef.current
    const next = { ...b, connectors: b.connectors.map(c => (c.id === id ? { ...c, ...patch } : c)) }
    commit(next)
    // A gesture that starts in this same event reads the document the edit leaves.
    canvasRef.current = next
  }

  /** Arrow keys: move the selection to the next grid snap point in that direction. */
  const nudgeSelection = (ax: number, ay: number) => {
    const b = canvasRef.current
    const picked = b.shapes.filter(s => selected.has(s.id) && !s.locked)
    if (!picked.length) return
    // As in a drag, a section carries what it holds, and the first shape sets the step so the group keeps its layout.
    const carried = new Set(picked.map(s => s.id))
    for (const s of picked) if (s.kind === 'section') sectionMembers(b.shapes, s).forEach(m => carried.add(m.id))
    const step = (v: number, dir: number) => (dir > 0 ? (Math.floor(v / SNAP) + 1) * SNAP : dir < 0 ? (Math.ceil(v / SNAP) - 1) * SNAP : v)
    const dx = step(picked[0].x, ax) - picked[0].x
    const dy = step(picked[0].y, ay) - picked[0].y
    commit({ ...b, shapes: b.shapes.map(s => (carried.has(s.id) ? { ...s, x: s.x + dx, y: s.y + dy } : s)) })
  }

  // A label being typed is saved as it goes, so the page's leave guards see the
  // draft; the whole edit is one undo step. Only the label is remembered, never the
  // document, so anything that changed meanwhile (an image dropped on) is kept.
  // Typing that ends with no blur (the line deselected from outside) is still recorded.
  useEffect(() => {
    if (labeling || !labelStart.current) return
    const typed = labelStart.current
    labelStart.current = null
    const b = canvasRef.current
    if (b.connectors.find(k => k.id === typed.id)?.label === typed.label) return
    undo.current = [...undo.current, { before: toFile(withLabel(b, typed.id, typed.label)), after: toFile(b) }].slice(-HISTORY_CAP)
    redo.current = []
  }, [labeling, toFile])
  const typeLabel = (id: string, text: string) => {
    const b = canvasRef.current
    if (labelStart.current?.id !== id) labelStart.current = { id, label: b.connectors.find(k => k.id === id)?.label }
    const next = withLabel(b, id, labelFrom(text))
    onChange(next)
    canvasRef.current = next
  }
  const endLabel = (id: string, text: string | null) => {
    const start = labelStart.current
    labelStart.current = null
    if (!start || start.id !== id) return
    const label = text === null ? start.label : labelFrom(text)
    const now = canvasRef.current
    const next = withLabel(now, id, label)
    if (label === start.label) onChange(next)
    else commit(next, withLabel(now, id, start.label))
    canvasRef.current = next
  }

  const duplicateSelection = () => {
    const b = canvasRef.current
    const copies = b.shapes.filter(s => selected.has(s.id)).map(s => ({ ...s, id: newId(), x: s.x + 24, y: s.y + 24 }))
    if (!copies.length) return
    commit({ ...b, shapes: [...b.shapes, ...copies] })
    setSelected(new Set(copies.map(c => c.id)))
  }

  // ---- default styles ---------------------------------------------------------------

  /** *b* with *group*'s default set to *shapes*' shared look, or reset when *shapes* is null. */
  const withGroupDefault = (b: Canvas, group: StyleGroup, shapes: Shape[] | null): Canvas => {
    const style = shapes ? sharedStyle(shapes)?.style ?? null : null
    const { defaults: _old, ...rest } = b
    void _old
    const defaults = withDefault(b.defaults, group, style)
    return defaults ? { ...rest, defaults } : rest
  }

  /** What *shapes* can do with their group's default; null when they share no group. */
  const defaultActions = (shapes: Shape[]): { canSet: boolean; canReset: boolean; onSet: () => void; onReset: () => void } | null => {
    const group = sharedGroup(shapes)
    if (!group) return null
    const b = canvasRef.current
    const shared = sharedStyle(shapes)
    const current = JSON.stringify(b.defaults?.[group] ?? {})
    return {
      canSet: !!shared && JSON.stringify(shared.style) !== current,
      canReset: !!b.defaults?.[group],
      onSet: () => { if (sharedStyle(shapes)) commit(withGroupDefault(canvasRef.current, group, shapes)) },
      onReset: () => { if (canvasRef.current.defaults?.[group]) commit(withGroupDefault(canvasRef.current, group, null)) },
    }
  }

  // Picking a swatch swaps a custom colour out.
  const recolor = (color: Swatch) => restyle({ color, hex: undefined })

  /** A change to every selected shape's look, as one undo step. */
  const restyle = (patch: Partial<Pick<Shape, 'color' | 'fill' | 'weight' | 'border' | 'borderColor' | 'hex' | 'borderHex' | 'ink' | 'inkHex' | 'bold' | 'italic' | 'underline' | 'strike' | 'align'>>) => {
    const b = canvasRef.current
    commit({ ...b, shapes: b.shapes.map(s => (selected.has(s.id) ? { ...s, ...patch } : s)) })
  }

  /** Switches one text style on or off for every selected shape; off is stored as unset. */
  const restyleEmphasis = (style: EmphasisStyle, on: boolean) => restyle({ [style]: on || undefined })

  /**
   * A style chord on *ids*, sections aside: on for all of them unless every one
   * already has it, then off. One undo step.
   */
  const toggleEmphasis = (ids: Set<string>, style: EmphasisStyle) => {
    const b = canvasRef.current
    const hit = b.shapes.filter(s => ids.has(s.id) && s.kind !== 'section')
    if (hit.length === 0) return
    const on = !hit.every(s => s[style])
    const next = { ...b, shapes: b.shapes.map(s => (hit.includes(s) ? { ...s, [style]: on || undefined } : s)) }
    // A placeholder being typed in goes when the edit ends, taking its creation
    // step with it, so styling it records no step of its own.
    const typing = editing ? b.shapes.find(s => s.id === editing) : undefined
    if (typing && isPlaceholder(typing)) { onChange(next); return }
    // Mid-edit, the text typed so far is its own undo step, and the edit restarts
    // from the styled canvas so ending it does not record a step from the old text.
    // Both sides are compared as the file says them, so a fitted height is no change.
    const start = editing ? editStart.current : null
    if (start && JSON.stringify(start) !== JSON.stringify(toFile(b))) commit(b, start)
    commit(next, b)
    if (editing) editStart.current = toFile(next)
  }

  /** Live colours replace one history entry, retaining the gesture's first state. */
  const restyleLive = (patch: Partial<Pick<Shape, 'hex' | 'borderHex' | 'inkHex'>>, final: boolean, fresh: boolean) => {
    const b = canvasRef.current
    const next = toFile({ ...b, shapes: b.shapes.map(s => (selected.has(s.id) ? { ...s, ...patch } : s)) })
    const top = liveColour.current && !fresh ? undo.current.pop() : undefined
    const before = top?.before ?? toFile(b)
    undo.current = [...undo.current, { before, after: next }].slice(-HISTORY_CAP)
    redo.current = []
    liveColour.current = !final
    if (final && JSON.stringify(before) === JSON.stringify(next)) undo.current.pop()
    liveAlt.current = null
    onChange(next)
  }

  /** Alt text typed in one visit to the field is one history entry, retaining the text it started from. */
  const setAltLive = (id: string, alt: string) => {
    const b = canvasRef.current
    const next = toFile({ ...b, shapes: b.shapes.map(s => (s.id === id ? { ...s, alt: alt || undefined } : s)) })
    const top = liveAlt.current === id ? undo.current.pop() : undefined
    const before = top?.before ?? toFile(b)
    undo.current = [...undo.current, { before, after: next }].slice(-HISTORY_CAP)
    redo.current = []
    liveColour.current = false
    liveAlt.current = id
    // Typed back to where it began: no step, and the next keystroke starts a fresh one
    // rather than replacing whatever entry is now on top.
    if (JSON.stringify(before) === JSON.stringify(next)) {
      undo.current.pop()
      liveAlt.current = null
    }
    onChange(next)
  }

  // A canvas replaced from outside takes the undo history with it, and every
  // gesture still open: each holds a copy of the old document as its starting
  // point (a text edit, a colour being dragged, a move or resize), and finishing
  // it would record that copy as the step to undo back to.
  useEffect(() => {
    undo.current = []
    redo.current = []
    editStart.current = null
    liveColour.current = false
    liveAlt.current = null
    setEditing(null)
    setLabeling(null)
    labelStart.current = null
    setDrag(null)
    setGuides(null)
  }, [epoch])

  /**
   * A new text size for every selected shape that holds text. A text box takes
   * the height its text needs at the new size (see `textFit.ts`) and widens to
   * hold a few characters; a shape keeps its size and its text reflows inside it.
   */
  const resizeText = (size: number) => {
    const b = canvasRef.current
    const px = Math.round(Math.min(MAX_TEXT_SIZE, Math.max(MIN_TEXT_SIZE, size)))
    commit({
      ...b,
      shapes: b.shapes.map(s => {
        if (!selected.has(s.id) || s.kind === 'section') return s
        const { fontSize: _was, ...plain } = s
        void _was
        if (s.kind !== 'text') return { ...plain, ...fontSizeOf(s.kind, px) }
        return { ...plain, ...(px !== DEFAULT_TEXT_SIZE ? { fontSize: px } : {}), w: Math.round(Math.max(s.w, px * 4)) }
      }),
    })
  }

  /** One alignment for every selected shape, stored only where it differs from that kind's default. */
  const setAlign = (a: TextAlign) => {
    const b = canvasRef.current
    commit({
      ...b,
      shapes: b.shapes.map(s => {
        if (!selected.has(s.id) || s.kind === 'section') return s
        const { align: _old, ...rest } = s
        void _old
        return { ...rest, ...alignOf(s.kind, a) }
      }),
    })
  }

  /** Turn every selected shape into another kind, keeping its place, text and colour; a sticky is square. */
  const changeKind = (kind: ShapeKind) => {
    const b = canvasRef.current
    commit({
      ...b,
      shapes: b.shapes.map(s => {
        if (!selected.has(s.id) || s.kind === kind || s.kind === 'image' || s.kind === 'embed') return s
        return kind === 'sticky' ? { ...s, kind, w: Math.max(s.w, s.h), h: Math.max(s.w, s.h) } : { ...s, kind }
      }),
    })
  }

  const doUndo = () => {
    liveColour.current = false
    liveAlt.current = null
    const prev = undo.current.pop()
    if (!prev) return
    redo.current.push({ before: prev.before, after: toFile(canvasRef.current) })
    save(prev.before)
  }
  const doRedo = () => {
    liveColour.current = false
    liveAlt.current = null
    const next = redo.current.pop()
    if (!next) return
    undo.current.push({ before: toFile(canvasRef.current), after: next.after })
    save(next.after)
  }

  // ---- pointer gestures ------------------------------------------------------------

  const onPointerDown = (e: React.PointerEvent) => {
    const target = e.target as HTMLElement
    if (target.closest('[data-canvas-ui]') || (editing && target.closest('textarea'))) return
    // A press anywhere but inside the entered embed leaves it.
    if (entered) setEntered(null)
    // The right button opens the menu (onContextMenu); it never starts a drag.
    if (e.button === 2) return
    // Ending an edit can remove an empty text box or sticky, so the press reads the
    // document that leaves rather than the one this render was given. A label being
    // typed is committed by the focus move, so it is read after that.
    if (labeling) (document.activeElement as HTMLElement | null)?.blur()
    const doc = editing ? endEdit() : labeling ? canvasRef.current : canvas
    root.current?.focus({ preventScroll: true })
    const world = toWorld(e.clientX, e.clientY)
    const panning = readOnly || tool === 'hand' || spaceDown || e.button === 1
    if (panning) { setDrag({ kind: 'pan', sx: e.clientX, sy: e.clientY, view0: viewRef.current }); return }

    const handle = target.closest('[data-handle]') as HTMLElement | null
    if (handle) {
      const id = handle.dataset.shape!
      const box0 = doc.shapes.find(s => s.id === id)
      if (box0) setDrag({ kind: 'resize', id, corner: handle.dataset.handle as Corner, start: world, box0, snapshot: doc })
      return
    }
    const dot = target.closest('[data-connect]') as HTMLElement | null
    if (dot) { setDrag({ kind: 'connect', from: dot.dataset.connect!, fromSide: dot.dataset.side as Side, start: world, at: world }); return }
    // A second press on the same line, quickly, types its label. It is caught here
    // rather than by dblclick: the first press puts a segment handle under the
    // pointer, and a press on that starts a drag, so no dblclick fires.
    const pressedLine = target.closest('[data-conn-seg]') ? selectedConn : (target.closest('[data-conn-id]') as HTMLElement | null)?.dataset.connId
    if (pressedLine && tool === 'select') {
      const prev = linePress.current
      linePress.current = { id: pressedLine, t: e.timeStamp, x: e.clientX, y: e.clientY }
      if (prev && prev.id === pressedLine && e.timeStamp - prev.t < DOUBLE_PRESS_MS && Math.hypot(e.clientX - prev.x, e.clientY - prev.y) < 6) {
        linePress.current = null
        // Only once it is let go where it was pressed: a quick press that drags
        // the segment handle reshapes the line instead.
        const sx = e.clientX
        const sy = e.clientY
        window.addEventListener('pointerup', ev => { if (Math.hypot(ev.clientX - sx, ev.clientY - sy) < 4) setLabeling(pressedLine) }, { once: true })
      }
    }
    const connEnd = target.closest('[data-conn-end]') as HTMLElement | null
    if (connEnd && selectedConn) { setDrag({ kind: 'reattach', id: selectedConn, end: connEnd.dataset.connEnd as End, start: world, at: world }); return }
    const segEl = target.closest('[data-conn-seg]') as HTMLElement | null
    const segConn = segEl && doc.connectors.find(c => c.id === selectedConn)
    const segRoute = segConn && routeOf(segConn)
    if (segEl && segConn && segRoute) {
      const seg = segmentDrag(segRoute.points, Number(segEl.dataset.connSeg), ...segRoute.sides)
      setDrag({ kind: 'segment', id: segConn.id, seg, start: world, snapshot: doc })
      return
    }
    const conn = target.closest('[data-conn-id]') as HTMLElement | null
    if (conn && tool === 'select') {
      const id = conn.dataset.connId!
      setSelected(new Set())
      setSelectedConn(id)
      // A free line is carried by its body; a line on a shape moves with that shape instead.
      const c = doc.connectors.find(k => k.id === id)
      if (c && isFree(c, 'from') && isFree(c, 'to')) setDrag({ kind: 'line', id, start: world, snapshot: doc, moved: false })
      return
    }

    if (tool.startsWith('host:')) {
      const host = hostTools.find(h => `host:${h.id}` === tool)
      setTool('select')
      if (host?.mode === 'place') host.onPlace(world)
      return
    }
    if (tool !== 'select' && tool !== 'connector') {
      // The press creates a shape and focuses its text editor. Left to its
      // default, the same press then moves focus to the canvas, which ends the
      // edit at once (and an empty text box or sticky is deleted when its edit ends).
      e.preventDefault()
      setDrag({ kind: 'create', shape: tool as ShapeKind, start: world, snapshot: doc, id: null })
      return
    }
    const hit = shapeAt(doc.shapes, world, { zoom: view.zoom })
    if (tool === 'connector') {
      // From a shape, a connector; from anywhere else, a free line from that point.
      setDrag(hit && hit.kind !== 'section' ? { kind: 'connect', from: hit.id, start: world, at: world } : { kind: 'connect', start: world, at: world })
      return
    }
    setSelectedConn(null)
    if (hit) {
      let next = selected
      if (e.shiftKey) {
        next = new Set(selected)
        if (next.has(hit.id)) next.delete(hit.id)
        else next.add(hit.id)
      } else if (!selected.has(hit.id)) next = new Set([hit.id])
      setSelected(next)
      // A section carries what it holds, as in FigJam.
      const carried = new Set(next)
      for (const s of doc.shapes) if (s.kind === 'section' && next.has(s.id)) sectionMembers(doc.shapes, s).forEach(m => carried.add(m.id))
      const origin = new Map(doc.shapes.filter(s => carried.has(s.id)).map(s => [s.id, { x: s.x, y: s.y }]))
      setDrag({ kind: 'move', start: world, origin, snapshot: doc, moved: false, copy: e.altKey, sel: next })
      return
    }
    const r = root.current!.getBoundingClientRect()
    if (!e.shiftKey) setSelected(new Set())
    setDrag({ kind: 'marquee', sx: e.clientX - r.left, sy: e.clientY - r.top, cx: e.clientX - r.left, cy: e.clientY - r.top, base: e.shiftKey ? new Set(selected) : new Set() })
  }

  useEffect(() => {
    if (!drag) return
    const move = (e: PointerEvent) => {
      const world = toWorld(e.clientX, e.clientY)
      let b = canvasRef.current
      if (drag.kind === 'pan') {
        setView({ ...drag.view0, x: drag.view0.x + e.clientX - drag.sx, y: drag.view0.y + e.clientY - drag.sy })
      } else if (drag.kind === 'move') {
        const dx = world.x - drag.start.x
        const dy = world.y - drag.start.y
        if (!drag.moved && Math.hypot(dx, dy) * viewRef.current.zoom < 3) return
        drag.moved = true
        if (drag.copy) {
          // Option at the start of the drag: the originals stay, and the
          // dragged selection becomes copies of the carried shapes (a
          // section's contents included). Connectors are not copied.
          drag.copy = false
          const ids = new Map<string, string>()
          const copies = b.shapes.filter(s => drag.origin.has(s.id)).map(s => { const id = newId(); ids.set(s.id, id); return { ...s, id } })
          drag.origin = new Map([...drag.origin].map(([id, o]) => [ids.get(id)!, o]))
          setSelected(new Set([...drag.sel].map(id => ids.get(id)!)))
          b = { ...b, shapes: [...b.shapes, ...copies] }
        }
        // The grabbed group moves as one: snapping its first shape decides the
        // step, so shapes keep their spacing relative to each other.
        const lead = drag.origin.values().next().value
        let sdx = lead ? snap(lead.x + dx, !e.ctrlKey) - lead.x : Math.round(dx)
        let sdy = lead ? snap(lead.y + dy, !e.ctrlKey) - lead.y : Math.round(dy)
        // Guides win over the grid: the carried shapes, as one box where the pointer puts them, snap to what is in view.
        const carried = b.shapes.filter(s => drag.origin.has(s.id))
        if (e.ctrlKey || carried.length === 0) setGuides(null)
        else {
          const place = (ox: number, oy: number, s: Shape): Shape => ({ ...s, x: ox, y: oy })
          const { others, tol } = guideTargets(b.shapes, id => drag.origin.has(id))
          const g = snapDelta(boundsOf(carried.map(s => place(drag.origin.get(s.id)!.x + dx, drag.origin.get(s.id)!.y + dy, s)))!, others, tol, undefined, undefined, true)
          if (g.dx !== null) sdx = Math.round(dx + g.dx)
          if (g.dy !== null) sdy = Math.round(dy + g.dy)
          setGuides(guidesFor(boundsOf(carried.map(s => place(drag.origin.get(s.id)!.x + sdx, drag.origin.get(s.id)!.y + sdy, s)))!, others, undefined, undefined, true))
        }
        onChange({ ...b, shapes: b.shapes.map(s => { const o = drag.origin.get(s.id); return o ? { ...s, x: o.x + sdx, y: o.y + sdy } : s }) })
      } else if (drag.kind === 'resize') {
        const { box0, corner } = drag
        const on = !e.ctrlKey
        const left = corner.includes('w')
        const top = corner.includes('n')
        // An edge moves one side only; a corner moves both. A text box's height
        // follows its text, so every handle on one sets its width alone.
        const movesX = corner !== 'n' && corner !== 's'
        const movesY = corner !== 'e' && corner !== 'w' && box0.kind !== 'text'
        // The dragged side snaps to what is in view, else lands on the grid; the opposite side stays put.
        // Guides read the side where the pointer puts it (not a sticky: it must stay square).
        const rawX = (left ? box0.x : box0.x + box0.w) + world.x - drag.start.x
        const rawY = (top ? box0.y : box0.y + box0.h) + world.y - drag.start.y
        const xs = on && box0.kind !== 'sticky' && movesX ? [left ? 0 : 1] : []
        const ys = on && box0.kind !== 'sticky' && movesY ? [top ? 0 : 1] : []
        const { others, tol } = xs.length + ys.length === 0 ? { others: [], tol: 0 } : guideTargets(b.shapes, id => id === drag.id)
        const raw = {
          x: left ? rawX : box0.x, w: left ? box0.x + box0.w - rawX : rawX - box0.x,
          y: top ? rawY : box0.y, h: top ? box0.y + box0.h - rawY : rawY - box0.y,
        }
        const g = snapDelta(raw, others, tol, xs, ys)
        const cx = g.dx !== null ? Math.round(rawX + g.dx) : snap(rawX, on)
        const cy = g.dy !== null ? Math.round(rawY + g.dy) : snap(rawY, on)
        const min = on ? GRID : 32
        let w = movesX ? Math.max(min, left ? box0.x + box0.w - cx : cx - box0.x) : box0.w
        let h = movesY ? Math.max(min, top ? box0.y + box0.h - cy : cy - box0.y) : box0.h
        // Stickies stay square, like paper notes: an edge drag grows both ways.
        if (box0.kind === 'sticky') { w = h = movesX && movesY ? Math.max(w, h) : movesX ? w : h }
        // Images keep their proportions, whichever handle is dragged; Shift does the same on a corner.
        if (box0.kind === 'image' || (e.shiftKey && movesX && movesY && box0.kind !== 'sticky')) ({ w, h } = lockAspect(box0, w, h, movesX, movesY))
        const x = left ? box0.x + box0.w - w : box0.x
        const y = top ? box0.y + box0.h - h : box0.y
        setGuides(xs.length + ys.length === 0 ? null : guidesFor({ x, y, w, h }, others, xs, ys))
        onChange({ ...b, shapes: b.shapes.map(s => (s.id === drag.id ? { ...s, x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) } : s)) })
      } else if (drag.kind === 'marquee') {
        const r = root.current!.getBoundingClientRect()
        const cx = e.clientX - r.left
        const cy = e.clientY - r.top
        setDrag({ ...drag, cx, cy })
        const v = viewRef.current
        const x0 = (Math.min(drag.sx, cx) - v.x) / v.zoom
        const y0 = (Math.min(drag.sy, cy) - v.y) / v.zoom
        const x1 = (Math.max(drag.sx, cx) - v.x) / v.zoom
        const y1 = (Math.max(drag.sy, cy) - v.y) / v.zoom
        // A section is selected only when the marquee takes all of it, so a marquee
        // drawn inside one picks its cards, not the section around them.
        const hit = b.shapes.filter(s => !s.locked && (s.kind === 'section'
          ? s.x >= x0 && s.x + s.w <= x1 && s.y - SECTION_TITLE_H >= y0 && s.y + s.h <= y1
          : s.x < x1 && s.x + s.w > x0 && s.y < y1 && s.y + s.h > y0)).map(s => s.id)
        setSelected(new Set([...drag.base, ...hit]))
      } else if (drag.kind === 'connect' || drag.kind === 'reattach') {
        setDrag({ ...drag, at: world, free: e.ctrlKey })
      } else if (drag.kind === 'line') {
        const dx = world.x - drag.start.x
        const dy = world.y - drag.start.y
        if (!drag.moved && Math.hypot(dx, dy) * viewRef.current.zoom < 3) return
        drag.moved = true
        const c0 = drag.snapshot.connectors.find(c => c.id === drag.id)
        // The start point lands on the grid and the line keeps its shape, as a moved group does.
        const lead = c0?.fromPt
        if (c0 && lead) {
          const sdx = snap(lead.x + dx, !e.ctrlKey) - lead.x
          const sdy = snap(lead.y + dy, !e.ctrlKey) - lead.y
          onChange({ ...b, connectors: b.connectors.map(c => (c.id === drag.id ? shifted(c0, sdx, sdy) : c)) })
        }
      } else if (drag.kind === 'segment') {
        const { seg } = drag
        const value = snap(seg.points[seg.seg][seg.axis] + world[seg.axis] - drag.start[seg.axis], !e.ctrlKey)
        const route = movedSegment(seg, value)
        onChange({ ...b, connectors: b.connectors.map(c => (c.id === drag.id ? { ...c, route } : c)) })
      } else if (drag.kind === 'create') {
        // Below a few screen pixels it is still a click, not a drag.
        if (!drag.id && Math.hypot(world.x - drag.start.x, world.y - drag.start.y) * viewRef.current.zoom < 4) return
        const box = dragBox(drag.shape, drag.start, world, e.ctrlKey, e.shiftKey)
        // The corner being drawn to snaps to what is in view, read where the pointer puts it (not a sticky, nor any shape drawn square with Shift: it must stay square).
        const right = world.x >= drag.start.x
        const down = world.y >= drag.start.y
        const squared = drag.shape === 'sticky' || (e.shiftKey && drag.shape !== 'text')
        const xs = e.ctrlKey || squared ? [] : [right ? 1 : 0]
        const ys = e.ctrlKey || squared || drag.shape === 'text' ? [] : [down ? 1 : 0] // a text box's height follows its text
        if (xs.length === 0) setGuides(null)
        else {
          const { others, tol } = guideTargets(b.shapes, id => id === drag.id)
          // The fixed corner is where the press landed on the grid, whichever way the box was rounded.
          const fx = snap(drag.start.x, true)
          const fy = snap(drag.start.y, true)
          const g = snapDelta({ x: Math.min(fx, world.x), y: Math.min(fy, world.y), w: Math.abs(world.x - fx), h: Math.abs(world.y - fy) }, others, tol, xs, ys)
          if (g.dx !== null) { box.w = Math.max(GRID, right ? Math.round(world.x + g.dx) - fx : fx - Math.round(world.x + g.dx)); box.x = right ? fx : fx - box.w }
          if (g.dy !== null) { box.h = Math.max(GRID, down ? Math.round(world.y + g.dy) - fy : fy - Math.round(world.y + g.dy)); box.y = down ? fy : fy - box.h }
          setGuides(guidesFor(box, others, xs, ys))
        }
        if (!drag.id) {
          drag.id = newId()
          const shape: Shape = { id: drag.id, ...newShape(b, drag.shape, box) }
          onChange({ ...b, shapes: [...b.shapes, shape] })
          setSelected(new Set([drag.id]))
        } else {
          onChange({ ...b, shapes: b.shapes.map(s => (s.id === drag.id ? { ...s, ...fitBox(s.kind, s.fontSize, box) } : s)) })
        }
      }
    }
    const up = (e: PointerEvent) => {
      const b = canvasRef.current
      if (drag.kind === 'move' && drag.moved) commit(b, drag.snapshot)
      else if (drag.kind === 'resize' && JSON.stringify(b) !== JSON.stringify(drag.snapshot)) commit(b, drag.snapshot)
      else if (drag.kind === 'segment' && JSON.stringify(b) !== JSON.stringify(drag.snapshot)) commit(b, drag.snapshot)
      else if (drag.kind === 'create') {
        if (drag.id) { commit(b, drag.snapshot); finishCreate(drag.id) } else createRef.current(drag.shape, drag.start)
      }
      else if (drag.kind === 'line' && drag.moved) commit(b, drag.snapshot)
      else if (drag.kind === 'connect') {
        const at = toWorld(e.clientX, e.clientY)
        const drop = dropOn(b.shapes, at, viewRef.current.zoom, drag.from)
        const travelled = Math.hypot(at.x - drag.start.x, at.y - drag.start.y) * viewRef.current.zoom >= FREE_REACH
        const repeat = drop && drag.from !== undefined && b.connectors.some(c => c.from === drag.from && c.to === drop.shape.id)
        // From a shape's dot, landing on another shape is the gesture. From a free point,
        // only travel is: a click beside a shape would otherwise snap a line onto it.
        // A release back inside the starting shape is no target at all, not a free end in it.
        const inOwn = drag.from !== undefined && releasedOn(b.shapes, at, viewRef.current.zoom, drag.from)
        if ((drag.from !== undefined && drop ? true : travelled) && !repeat && !inOwn) {
          const base: Connector = { id: newId('c') }
          const grid = !e.ctrlKey
          const started = drag.from !== undefined ? attach(base, 'from', drag.from, drag.fromSide) : detach(base, 'from', snapPt(drag.start, grid))
          const conn = drop ? attach(started, 'to', drop.shape.id, drop.side) : detach(started, 'to', snapPt(at, grid))
          // An elbow suits two shapes' sides; between two loose points a straight line is what was drawn.
          if (!drop && drag.from === undefined) conn.line = 'straight'
          // Two ends snapped onto one point leave nothing to draw or grab.
          if (!collapsed(conn, new Map(b.shapes.map(s => [s.id, s])))) commit({ ...b, connectors: [...b.connectors, conn] })
        }
        if (tool === 'connector') setTool('select')
      }
      else if (drag.kind === 'reattach') {
        const c = b.connectors.find(k => k.id === drag.id)
        const at = toWorld(e.clientX, e.clientY)
        const drop = c && dropOn(b.shapes, at, viewRef.current.zoom, drag.end === 'from' ? c.to : c.from)
        const travelled = Math.hypot(at.x - drag.start.x, at.y - drag.start.y) * viewRef.current.zoom >= FREE_REACH
        // Dropped on a side's dot: pinned there. On a shape's body: that side faces the other end.
        // On empty canvas: free at that point. Either way only after more than a slip, so a
        // click on a free end's handle beside a shape does not snap it on. Inside the shape
        // the other end is on, it is neither: the line keeps its end where it was.
        const other = c && (drag.end === 'from' ? c.to : c.from)
        const inOther = other !== undefined && releasedOn(b.shapes, at, viewRef.current.zoom, other)
        const next = !c || !travelled || inOther ? null : drop ? attach(c, drag.end, drop.shape.id, drop.side) : detach(c, drag.end, snapPt(at, !e.ctrlKey))
        if (c && next && !sameLine(next, c) && !collapsed(next, new Map(b.shapes.map(s => [s.id, s])))) commit({ ...b, connectors: b.connectors.map(k => (k.id === c.id ? next : k)) })
      }
      setDrag(null)
      setGuides(null)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    return () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  }, [drag, toWorld, onChange, commit, tool])

  const onHover = (e: React.PointerEvent) => {
    if (readOnly || drag || tool !== 'select') { if (hovered) setHovered(null); return }
    const target = e.target as HTMLElement
    if (target.closest('[data-canvas-ui]')) return
    // The connect dots sit outside the shape: reaching for one must not unhover it.
    if (target.closest('[data-connect]')) { reachedHovered.current = true; return }
    const world = toWorld(e.clientX, e.clientY)
    const hit = shapeAt(canvas.shapes, world, { zoom: view.zoom })
    const s = hovered ? byId.get(hovered) : undefined
    if (s && hit?.id === hovered) reachedHovered.current = true
    else if (s) {
      // In the margin the hovered shape keeps hover (so its dots stay reachable) when nothing is
      // under the pointer, or only a shape below it, as long as the pointer came from the shape or its dots.
      const pad = HOVER_MARGIN / view.zoom
      const inMargin = world.x >= s.x - pad && world.x <= s.x + s.w + pad && world.y >= s.y - pad && world.y <= s.y + s.h + pad
      const order = zOrdered(canvas.shapes)
      const below = !hit || order.findIndex(o => o.id === hit.id) < order.findIndex(o => o.id === s.id)
      if (inMargin && below && (!hit || reachedHovered.current)) return
    }
    reachedHovered.current = !!hit
    if ((hit?.id ?? null) !== hovered) setHovered(hit?.id ?? null)
  }

  const onCopy = (e: React.ClipboardEvent) => {
    const tookSelection = pendingCopy.current
    pendingCopy.current = false
    menuCopy.current = null
    const tg = e.target as HTMLElement
    if (!tookSelection || readOnly || tg.tagName === 'TEXTAREA' || tg.tagName === 'INPUT') return
    e.preventDefault()
    e.clipboardData.setData(CANVAS_CLIPBOARD_TYPE, '1')
    e.clipboardData.setData('text/plain', '')
  }

  // The board marker wins over pictures. Other pastes run here (not on the key)
  // once pictures can be added, so the browser can deliver the clipboard payload.
  const onPaste = (e: React.ClipboardEvent) => {
    const tg = e.target as HTMLElement
    if (readOnly || tg.tagName === 'TEXTAREA' || tg.tagName === 'INPUT') return
    const fromMenu = menuCopy.current !== null && menuCopy.current === canvasClipboard
    if (!fromMenu && !e.clipboardData.types.includes(CANVAS_CLIPBOARD_TYPE) && images.onPaste(e)) return
    if (images.enabled) { e.preventDefault(); runAction('paste', []) }
  }

  const onDoubleClick = (e: React.MouseEvent) => {
    if (readOnly || (e.target as HTMLElement).closest('[data-canvas-ui]')) return
    // A line under the pointer (the first click captured the pointer, so the event
    // lands on the canvas).
    const under = document.elementsFromPoint?.(e.clientX, e.clientY) ?? []
    // Only when the event landed on the canvas itself: anything stacked above the line (a shape's text) wins.
    const line = ((e.target as Element).closest('[data-conn-id]') ?? (e.target === e.currentTarget ? under[0]?.closest('[data-conn-id]') : null)) as HTMLElement | null | undefined
    if (line) {
      setSelected(new Set())
      setSelectedConn(line.dataset.connId!)
      setLabeling(line.dataset.connId!)
      return
    }
    const world = toWorld(e.clientX, e.clientY)
    const hit = shapeAt(canvas.shapes, world, { zoom: view.zoom })
    // Empty canvas is left alone: a double-click made out of habit must not drop
    // a shape. New shapes come from the dock or a tool key.
    if (!hit) return
    setSelected(new Set([hit.id]))
    if (hit.kind === 'embed') setEntered(hit.id)
    else if (hit.kind !== 'image') setEditing(hit.id)
  }

  // ---- keys --------------------------------------------------------------------------

  const onKeyDown = (e: React.KeyboardEvent) => {
    pendingCopy.current = false
    const tg = e.target as HTMLElement
    if (tg.tagName === 'TEXTAREA' || tg.tagName === 'INPUT') return
    // A key on one of the canvas's own controls (the dock, zoom, a toolbar or
    // menu) belongs to that control: Space and Enter press it, and no single-key
    // shortcut runs. Chords (undo, copy) still reach the canvas, since a click on
    // a toolbar button leaves focus there.
    if (tg !== e.currentTarget && tg.closest('[data-canvas-ui]') && !(e.metaKey || e.ctrlKey)) return
    if (e.key === ' ') { setSpaceDown(true); e.preventDefault(); return }
    if (readOnly) return
    const mod = e.metaKey || e.ctrlKey
    if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); if (e.shiftKey) doRedo(); else doUndo(); return }
    if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); doRedo(); return }
    if (mod && e.key.toLowerCase() === 'd') { e.preventDefault(); duplicateSelection(); return }
    if (mod && e.key.toLowerCase() === 'a') { e.preventDefault(); setSelected(new Set(canvas.shapes.filter(s => !s.locked).map(s => s.id))); return }
    if (mod && !e.shiftKey && e.code === 'KeyC') { pendingCopy.current = !!runAction('copy', [...selected]); return }
    const chord = emphasisChord(e)
    if (chord) { e.preventDefault(); toggleEmphasis(selected, chord); return }
    if (mod && !e.shiftKey && e.code === 'KeyX') { pendingCopy.current = !!runAction('copy', [...selected]); runAction('delete', [...selected]); return }
    if (mod && !e.shiftKey && e.code === 'KeyV') { if (!images.enabled) { e.preventDefault(); runAction('paste', []) } return }
    if (mod && e.shiftKey && e.code === 'KeyL') { e.preventDefault(); runAction(e.altKey ? 'unlockAll' : 'lock', [...selected]); return }
    if (e.code === 'BracketRight' || e.code === 'BracketLeft') {
      e.preventDefault()
      const up = e.code === 'BracketRight'
      runAction(mod ? (up ? 'forward' : 'backward') : (up ? 'front' : 'back'), [...selected])
      return
    }
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSelection(); return }
    if (e.key === 'Escape') { setSelected(new Set()); setSelectedConn(null); setTool('select'); return }
    if (e.key === 'Enter' && selectedConn) { e.preventDefault(); setLabeling(selectedConn); return }
    const arrow = ARROWS[e.key]
    if (arrow && !drag && !mod && !e.altKey && !e.shiftKey) { e.preventDefault(); nudgeSelection(...arrow); return }
    if (e.key === 'Enter' && selected.size === 1) {
      e.preventDefault()
      // A picture has no text to edit; editing it would only hide its toolbar and handles.
      const only = canvas.shapes.find(s => selected.has(s.id))
      if (only?.kind === 'embed') setEntered(only.id)
      else if (only && only.kind !== 'image') setEditing(only.id)
      return
    }
    if (!mod && !e.altKey) {
      const next = TOOL_BY_KEY.get(e.key.toLowerCase())
      const host = hostTools.find(h => h.key?.toLowerCase() === e.key.toLowerCase())
      if (next) setTool(next)
      else if (host?.mode === 'place') setTool(`host:${host.id}`)
      else if (host?.mode === 'toggle') host.onToggle()
    }
  }

  // ---- the right-click menu ---------------------------------------------------------

  /** What a paste here would add, or null when there is nothing this canvas can take. */
  const pasteable = () => (canvasClipboard ? clipForCanvas(canvasClipboard.clip, canvasClipboard.from, documentId, images.enabled) : null)

  /** One menu action on *ids*; Paste lands at *at*, or beside what was copied. */
  const runAction = (a: MenuAction, ids: string[], at?: Pt) => {
    const b = canvasRef.current
    // Only Lock reaches a locked shape; every other action skips it.
    const locked = new Set(b.shapes.filter(s => s.locked).map(s => s.id))
    const set = new Set(a === 'lock' ? ids : ids.filter(id => !locked.has(id)))
    if (a === 'copy') {
      const clip = copyShapes(b, set)
      if (clip) canvasClipboard = { clip, from: documentId }
      return !!clip
    }
    if (a === 'paste') {
      const clip = pasteable()
      if (!clip) return
      const from = canvasClipboard?.from
      if (images.enabled && from !== undefined && documentId !== undefined && from !== documentId && clip.shapes.some(s => s.kind === 'image')) {
        void images.transferClip(clip, from, at)
        return
      }
      const pasted = pasteClip(b, clip, at)
      commit(pasted.canvas)
      setSelectedConn(null)
      setSelected(new Set(pasted.ids))
      return
    }
    if (a === 'setDefault' || a === 'resetDefault') {
      const acts = defaultActions(b.shapes.filter(s => set.has(s.id)))
      if (a === 'setDefault' && acts?.canSet) acts.onSet()
      if (a === 'resetDefault' && acts?.canReset) acts.onReset()
      return
    }
    if (a === 'unlockAll') { if (b.shapes.some(s => s.locked)) commit(unlockAll(b)); return }
    if (!set.size) return
    if (a === 'delete') { commit(removeShapes(b, set)); setSelected(new Set()); return }
    if (a === 'lock') {
      // Mixed: lock them all, as FigJam does; all locked already: unlock them.
      const lock = !b.shapes.filter(s => set.has(s.id)).every(s => s.locked)
      commit(setLocked(b, set, lock))
      setSelected(lock ? new Set() : set)
      if (editing && set.has(editing)) setEditing(null)
      return
    }
    commit(restack(b, set, a))
  }

  const onContextMenu = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest('[data-canvas-ui]')) return
    e.preventDefault()
    if (readOnly) return
    const doc = editing ? endEdit() : canvas
    const r = root.current!.getBoundingClientRect()
    const at = toWorld(e.clientX, e.clientY)
    // A locked shape still takes a right-click, so it can be unlocked.
    const hit = shapeAt(doc.shapes, at, { locked: true, zoom: view.zoom })
    let ids: string[] = []
    if (hit && selected.has(hit.id)) ids = [...selected]
    else if (hit) { ids = [hit.id]; setSelected(hit.locked ? new Set() : new Set([hit.id])) }
    else setSelected(new Set())
    setSelectedConn(null)
    setMenu({ x: e.clientX - r.left, y: e.clientY - r.top, at, ids })
  }

  const onKeyUp = (e: React.KeyboardEvent) => {
    pendingCopy.current = false
    if (e.key === ' ') setSpaceDown(false)
  }

  const cursor = drag?.kind === 'pan' ? 'grabbing' : readOnly || tool === 'hand' || spaceDown ? 'grab' : tool === 'select' ? 'default' : 'crosshair'
  const showChrome = !readOnly && (!drag || drag.kind === 'marquee')
  // The selection ring and handles stay up while a shape is resized: a text box
  // has no fill or edge of its own, so without them there is nothing to see.
  const showFrame = showChrome || (!readOnly && drag?.kind === 'resize')

  return (
    // The canvas is one keyboard-driven surface (tools, shortcuts, arrow-free
    // pointer gestures) announced as an application, so it takes focus and keys
    // itself; every chrome control inside it is a real button.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- role="application" is the canvas's own keyboard surface; its controls are real buttons
    <div ref={root} role="application" tabIndex={0}
      aria-label={readOnly ? t('components.canvas.label_readonly') : t('components.canvas.label')}
      className="relative h-full w-full overflow-hidden select-none"
      data-testid="canvas-editor"
      onPointerDown={onPointerDown}
      onPointerMove={onHover}
      onDoubleClick={onDoubleClick}
      onContextMenu={onContextMenu}
      onKeyDown={onKeyDown}
      onKeyUp={onKeyUp}
      onDragOver={images.onDragOver}
      onDrop={images.onDrop}
      onCopy={onCopy}
      onCut={onCopy}
      onPaste={onPaste}
      onBlur={e => { pendingCopy.current = false; if (!root.current?.contains(e.relatedTarget as Node)) setSpaceDown(false) }}
      style={{
        cursor,
        // Every finger gesture on the board is the canvas's own (move, draw, pan),
        // so the browser must not take a drag as a page scroll.
        touchAction: 'none',
        // FigJam's canvas: a slightly grey ground with round, clearly visible dots.
        background: 'color-mix(in srgb, var(--bg) 95%, var(--text))',
        backgroundImage: 'radial-gradient(circle, color-mix(in srgb, var(--text) 26%, transparent) 1.3px, transparent 1.6px)',
        backgroundSize: `${dotSpacing(view.zoom)}px ${dotSpacing(view.zoom)}px`,
        backgroundPosition: `${view.x}px ${view.y}px`,
      }}
    >
      {/* The world: shapes, then connectors over them (a line across a shape shows),
          both moved and scaled by the view. */}
      <div style={{ position: 'absolute', left: 0, top: 0, transform: `translate(${view.x}px, ${view.y}px) scale(${view.zoom})`, transformOrigin: '0 0' }}>
        <BoardLookContext.Provider value={boardLook}>{zOrdered(canvas.shapes).map(s => (s.kind === 'embed'
          ? <CanvasEmbed key={s.id} shape={s} render={renderEmbed} entered={entered === s.id} zoom={view.zoom} />
          : s.kind === 'image'
          ? <CanvasImage key={s.id} shape={s} src={s.file ? imageSrc?.(s.file) : undefined} />
          : <ShapeView key={s.id} shape={s} editing={editing === s.id} zoom={view.zoom} nested={nested.has(s.id)} onText={text => setText(s.id, text)} onEndEdit={endEdit} onEmphasis={style => toggleEmphasis(new Set([s.id]), style)} />
        ))}</BoardLookContext.Provider>
        <svg style={{ position: 'absolute', left: 0, top: 0, width: 1, height: 1, overflow: 'visible' }} aria-hidden>
          <defs>
            <marker id="canvas-arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse" overflow="visible">
              {/* An open chevron, as on FigJam connectors; sized in stroke widths. */}
              <path d="M4,0.5 L8.5,5 L4,9.5" fill="none" stroke="context-stroke" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round" />
            </marker>
          </defs>
          {canvas.connectors.map(c => {
            const route = routeOf(c)
            if (!route) return null
            const on = selectedConn === c.id
            const arrows = c.arrows ?? 'end'
            return (
              <g key={c.id} data-conn-id={c.id} data-testid="canvas-connector" data-line={c.line ?? 'elbow'}>
                <path d={route.d} fill="none" stroke="transparent" strokeWidth={14 / view.zoom} style={{ pointerEvents: readOnly ? 'none' : 'stroke', cursor: 'pointer' }} />
                {on && <path d={route.d} fill="none" stroke="var(--accent)" strokeOpacity={0.25} strokeWidth={lines.stroke + 6} strokeLinecap="round" strokeLinejoin="round" style={{ pointerEvents: 'none' }} />}
                <path d={route.d} fill="none" stroke={connColor(c)} strokeOpacity={c.faint ? 0.35 : undefined} strokeWidth={strokeOf(c, lines)} strokeLinecap="round" strokeLinejoin="round"
                  strokeDasharray={dashOf(c, lines)}
                  markerEnd={arrows !== 'none' ? 'url(#canvas-arrow)' : undefined} markerStart={arrows === 'both' ? 'url(#canvas-arrow)' : undefined}
                  style={{ pointerEvents: 'none' }} />
                {c.label && labeling !== c.id && <ConnectorLabel text={c.label} points={route.points} curve={c.line === 'curve'} interactive={!readOnly} place={(route as Partial<PlannedRoute>).label} />}
              </g>
            )
          })}
          {drag?.kind === 'connect' && (drag.from === undefined || byId.get(drag.from)) && (() => {
            const drop = dropOn(canvas.shapes, drag.at, view.zoom, drag.from)
            const start = drag.from !== undefined ? byId.get(drag.from)! : pointBox(snapPt(drag.start, !drag.free))
            const line = !drop && drag.from === undefined ? 'straight' : undefined
            const route = connectorRoute(start, drop?.shape ?? pointBox(snapPt(drag.at, !drag.free)), { fromSide: drag.fromSide, toSide: drop?.side, line }, lines)
            return <path d={route.d} fill="none" stroke="var(--accent)" strokeWidth={lines.stroke} strokeDasharray="8 6" strokeLinecap="round" strokeLinejoin="round" markerEnd="url(#canvas-arrow)" />
          })()}
        </svg>
      </div>

      {/* Selection outline and resize handles. */}
      {showFrame && selShapes.map(s => {
        const r = screenBox(s)
        // Concentric with the shape's own corners at every zoom: its radius as drawn
        // on screen, plus the gap the ring sits out by.
        const corner = s.kind === 'section' ? corners.section : s.kind === 'rect' ? corners.rect : s.kind === 'sticky' ? corners.sticky : 0
        return (
          // A ring just outside the sticker's white edge, so the edge stays visible.
          <div key={`sel-${s.id}`} className="pointer-events-none absolute" style={{ left: r.x - SEL_GAP, top: r.y - SEL_GAP, width: r.w + SEL_GAP * 2, height: r.h + SEL_GAP * 2, border: '3px solid var(--accent)', borderRadius: s.kind === 'ellipse' ? '50%' : corner * view.zoom + SEL_GAP }} />
        )
      })}
      {/* Edges of the selected shape: hover one and drag to move just that side.
          Drawn before the corner handles, so a corner still wins where they meet. */}
      {showFrame && selShapes.length === 1 && !editing && !selShapes[0].locked && (selShapes[0].kind === 'text' ? ['e', 'w'] as const : ['n', 'e', 's', 'w'] as const).map(c => {
        const r = screenBox(selShapes[0])
        const th = 10
        const pos = c === 'n' ? { left: r.x, top: r.y - th / 2, width: r.w, height: th }
          : c === 's' ? { left: r.x, top: r.y + r.h - th / 2, width: r.w, height: th }
            : c === 'w' ? { left: r.x - th / 2, top: r.y, width: th, height: r.h }
              : { left: r.x + r.w - th / 2, top: r.y, width: th, height: r.h }
        return <div key={c} data-handle={c} data-shape={selShapes[0].id} data-testid={`handle-${c}`} className="absolute" style={{ ...pos, cursor: EDGE_CURSOR[c] }} />
      })}
      {showFrame && selShapes.length === 1 && !editing && (['nw', 'ne', 'sw', 'se'] as Corner[]).map(c => {
        const r = screenBox(selShapes[0])
        // Rounded-square handles (white fill, accent border) so they read differently from the round connect dots, centred on the selection ring's corners.
        const left = (c.endsWith('w') ? r.x - SEL_GAP : r.x + r.w + SEL_GAP) - 8
        const top = (c.startsWith('n') ? r.y - SEL_GAP : r.y + r.h + SEL_GAP) - 8
        return (
          <div key={c} data-handle={c} data-shape={selShapes[0].id} data-testid={`handle-${c}`} className="absolute"
            style={{ left, top, width: 16, height: 16, borderRadius: 4, background: '#fff', border: '2px solid var(--accent)', boxShadow: '0 1px 3px rgba(0,0,0,.3)', cursor: c === 'nw' || c === 'se' ? 'nwse-resize' : 'nesw-resize' }} />
        )
      })}

      {/* Connect dots on the hovered shape, or on the one selected shape: drag one onto another shape. */}
      {!drag && !editing && dotShape && (() => {
        const r = screenBox(dotShape)
        const o = DOT_OFFSET
        const dots = [{ x: r.x + r.w / 2, y: r.y - o }, { x: r.x + r.w + o, y: r.y + r.h / 2 }, { x: r.x + r.w / 2, y: r.y + r.h + o }, { x: r.x - o, y: r.y + r.h / 2 }]
        return dots.map((d, i) => (
          <div key={i} data-connect={dotShape.id} data-side={SIDES[i]} data-testid="connect-dot" className="absolute"
            style={{ left: d.x - 6, top: d.y - 6, width: 12, height: 12, borderRadius: '50%', background: 'var(--accent)', border: '2px solid var(--bg)', boxShadow: '0 1px 4px rgba(0,0,0,.25)', cursor: 'crosshair' }} />
        ))
      })()}

      {/* While an end is dragged: the side midpoints of the shape it would land on. */}
      {(drag?.kind === 'connect' || drag?.kind === 'reattach') && (() => {
        const c = drag.kind === 'reattach' ? canvas.connectors.find(k => k.id === drag.id) : null
        const not = drag.kind === 'connect' ? drag.from : c ? (drag.end === 'from' ? c.to : c.from) : undefined
        const drop = dropOn(canvas.shapes, drag.at, view.zoom, not)
        if (!drop) return null
        return SIDES.map(side => {
          const p = toScreen(sideAnchor(drop.shape, side))
          const snapped = drop.side === side
          return (
            <div key={side} data-testid="connect-target" data-snapped={snapped || undefined} className="pointer-events-none absolute"
              style={{ left: p.x - 6, top: p.y - 6, width: 12, height: 12, borderRadius: '50%', background: snapped ? 'var(--accent)' : 'var(--bg)', border: '2px solid var(--accent)' }} />
          )
        })
      })()}

      {/* The selected connector: a handle on each end to re-attach it, and its toolbar. */}
      {selectedConn && !drag && !readOnly && (() => {
        const c = canvas.connectors.find(k => k.id === selectedConn)
        const route = c && routeOf(c)
        if (!c || !route) return null
        const ends: ['from' | 'to', Pt][] = [['from', toScreen(route.a)], ['to', toScreen(route.b)]]
        const pts = route.points.map(toScreen)
        const span = pointBounds(pts) ?? { x: 0, y: 0, w: 0, h: 0 }
        const top = span.y
        const cx = span.x + span.w / 2
        return (
          <>
            {/* A pill on each elbow segment long enough to grab: drag it sideways to reshape the route. */}
            {(c.line ?? 'elbow') === 'elbow' && pts.slice(0, -1).map((p, j) => {
              const q = pts[j + 1]
              const flat = Math.abs(p.y - q.y) < 0.5
              if (Math.hypot(q.x - p.x, q.y - p.y) < 36) return null
              // Beside the label, not on it, when the label is on this segment.
              const pill = c.label && labeling !== c.id ? labelSize(c.label) : null
              const h = pill ? clearOfLabel(p, q, toScreen(labelAt(c, route)), ((flat ? pill.w : pill.h) * view.zoom) / 2 + 20, 24) : clearOfLabel(p, q, null, 0)
              return (
                <div key={`seg-${j}`} data-conn-seg={j} data-testid="conn-seg" className="absolute"
                  style={{
                    left: h.x - (flat ? 12 : 3), top: h.y - (flat ? 3 : 12), width: flat ? 24 : 6, height: flat ? 6 : 24,
                    borderRadius: 3, background: 'var(--accent)', border: '1px solid var(--bg)', cursor: flat ? 'ns-resize' : 'ew-resize', zIndex: 7,
                  }} />
              )
            })}
            {ends.map(([end, p]) => (
              <div key={end} data-conn-end={end} data-testid={`conn-end-${end}`} className="absolute"
                style={{ left: p.x - 8, top: p.y - 8, width: 16, height: 16, borderRadius: '50%', background: 'var(--bg)', border: '2.5px solid var(--accent)', boxShadow: '0 1px 4px rgba(0,0,0,.2)', cursor: 'grab', zIndex: 7 }} />
            ))}
            <ToolbarPlace narrow={narrow} at={toolbarAt(cx, top, top + span.h)}>
              <ConnectorToolbar conn={c} onChange={patch => updateConn(c.id, patch)} onLabel={() => setLabeling(c.id)}
                onDelete={() => { commit({ ...canvasRef.current, connectors: canvasRef.current.connectors.filter(k => k.id !== c.id) }); setSelectedConn(null) }} />
            </ToolbarPlace>
            {labeling === c.id && (
              <ConnectorLabelEditor key={c.id} value={c.label ?? ''} at={toScreen(labelAt(c, route))} zoom={view.zoom}
                onType={text => typeLabel(c.id, text)}
                onDone={(text, byKey) => {
                  setLabeling(null)
                  endLabel(c.id, text)
                  // After a click away, focus stays where the click put it.
                  if (byKey) root.current?.focus({ preventScroll: true })
                }} />
            )}
          </>
        )
      })()}

      {/* Alignment and spacing guides, over the shapes while one is moved, drawn or resized. */}
      {guides && (guides.lines.length > 0 || guides.gaps.length > 0) && (
        <svg data-testid="canvas-guides" className="pointer-events-none absolute" style={{ left: 0, top: 0, width: 1, height: 1, overflow: 'visible' }} aria-hidden>
          <g transform={`translate(${view.x} ${view.y}) scale(${view.zoom})`} stroke={GUIDE_INK} strokeWidth={1} fill="none">
            {guides.lines.map(l => (l.axis === 'x'
              ? <line key={`${l.axis}${l.at}`} x1={l.at} x2={l.at} y1={l.from} y2={l.to} vectorEffect="non-scaling-stroke" />
              : <line key={`${l.axis}${l.at}`} y1={l.at} y2={l.at} x1={l.from} x2={l.to} vectorEffect="non-scaling-stroke" />))}
            {guides.gaps.map(m => <path key={`${m.axis}:${m.from}:${m.to}:${m.at}`} d={gapPath(m, 7 / view.zoom)} vectorEffect="non-scaling-stroke" />)}
          </g>
        </svg>
      )}

      {/* Marquee. */}
      {drag?.kind === 'marquee' && (
        <div className="pointer-events-none absolute" style={{
          left: Math.min(drag.sx, drag.cx), top: Math.min(drag.sy, drag.cy), width: Math.abs(drag.cx - drag.sx), height: Math.abs(drag.cy - drag.sy),
          background: 'color-mix(in srgb, var(--accent) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 60%, transparent)', borderRadius: 4,
        }} />
      )}

      {/* The selection toolbar: kind, colours, outline, delete, over the whole selection. */}
      {showChrome && oneKind && selBox && !editing && (() => {
        const r = screenBox(selBox)
        return (
          <ToolbarPlace narrow={narrow} at={toolbarAt(r.x + r.w / 2, r.y, r.y + r.h)}>
            {selShapes[0].kind === 'embed' ? null : selShapes[0].kind === 'image' ? (
              <ImageToolbar shape={selShapes[0]} onDelete={deleteSelection}
                onAlt={alt => setAltLive(selShapes[0].id, alt)} onAltDone={() => { liveAlt.current = null }} />
            ) : selShapes.every(s => s.kind === 'text') ? (
              <TextToolbar shapes={selShapes}
                onInk={ink => restyle({ ink, inkHex: undefined })} onInkHex={(inkHex, final, fresh) => restyleLive({ inkHex }, final, fresh)}
                onSize={resizeText}
                onEmphasis={restyleEmphasis}
                onAlign={setAlign} onDelete={deleteSelection} />
            ) : <ShapeToolbar shapes={selShapes} onColor={recolor} onFill={fill => restyle({ fill: fill === 'solid' ? undefined : fill })}
              onKind={changeKind} onWeight={weight => restyle({ weight: weight === 'medium' ? undefined : weight })}
              onBorder={border => restyle({ border: border === 'solid' ? undefined : border })} onBorderColor={borderColor => restyle({ borderColor, borderHex: undefined })}
              onHex={(hex, final, fresh) => restyleLive({ hex }, final, fresh)} onBorderHex={(borderHex, final, fresh) => restyleLive({ borderHex }, final, fresh)}
              onAlign={setAlign} onSize={resizeText} onEmphasis={restyleEmphasis} onDelete={deleteSelection} />}
          </ToolbarPlace>
        )
      })()}

      {/* Empty canvas. */}
      {canvas.shapes.length === 0 && canvas.connectors.length === 0 && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className="text-center text-muted">
            <div className="text-base font-medium text-text">{t('components.canvas.empty_title')}</div>
            {!readOnly && <div className="mt-1 text-sm">{t('components.canvas.empty_hint')}</div>}
          </div>
        </div>
      )}

      {overlay && (
        <div className="pointer-events-none absolute inset-0" style={{ zIndex: 6 }} data-testid="canvas-overlay">
          {overlay({ place: screenBox, point: toScreen })}
        </div>
      )}

      {menu && (() => {
        const menuDefaults = defaultActions(canvas.shapes.filter(s => menu.ids.includes(s.id) && !s.locked))
        return (
        <CanvasContextMenu x={menu.x} y={menu.y} bounds={{ w: root.current?.clientWidth ?? 9999, h: root.current?.clientHeight ?? 9999 }}
          hasSelection={menu.ids.length > 0} canEdit={menu.ids.some(id => !canvas.shapes.find(s => s.id === id)?.locked)} canPaste={!!pasteable()} anyLocked={canvas.shapes.some(s => s.locked)}
          canSetDefault={!!menuDefaults?.canSet} canResetDefault={!!menuDefaults?.canReset}
          extra={extraMenuItems?.(menu.at, menu.ids)}
          onAction={a => {
            const copied = runAction(a, menu.ids, menu.at)
            // Guard immediately, including while an async clipboard write is pending.
            // The shared fallback writes empty text through its copy event on HTTP.
            if (a === 'copy' && copied) {
              const clip = canvasClipboard
              menuCopy.current = clip
              void copyToClipboard('').then(ok => {
                // A failed write leaves the guard in place; an older completion
                // must not clear a later menu copy's guard.
                if (ok && menuCopy.current === clip) menuCopy.current = null
              })
            }
          }} onClose={() => { closeMenu(); root.current?.focus({ preventScroll: true }) }} />
        )
      })()}

      {/* The dock scrolls within the canvas, including a narrow desktop split pane. */}
      {!readOnly && (
        <div data-canvas-ui role="toolbar" aria-label={t('components.canvas.tools')} className="absolute bottom-3 left-1/2 flex max-w-[calc(100%-1.5rem)] -translate-x-1/2 items-center gap-1 overflow-x-auto rounded-2xl bg-bg-elevated p-2 text-text md:bottom-5" style={{ zIndex: 9, boxShadow: FLOAT_SHADOW }} onPointerDown={e => e.stopPropagation()} data-testid="canvas-dock">
          {tools.map(tl => (
            <DockTool key={tl.tool} tool={tl.tool} icon={tl.icon} label={tl.label} shortcut={tl.key} active={tool === tl.tool}
              onPick={() => { setTool(tl.tool); root.current?.focus() }} />
          ))}
          {images.enabled && (
            <>
              <button type="button" aria-label={t('components.canvas.add_image')} title={t('components.canvas.add_image')} data-testid="canvas-add-image"
                disabled={images.busy > 0} onClick={images.openPicker}
                className="relative flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-text transition-colors hover:bg-bg-hover disabled:opacity-50">
                <ImagePlus size={18} aria-hidden />
              </button>
              <input ref={images.picker} type="file" multiple hidden accept={IMAGE_TYPES.join(',')} aria-label={t('components.canvas.add_image')} data-testid="canvas-image-input"
                onChange={e => images.onPicked(e.target.files)} />
            </>
          )}
          {hostTools.length > 0 && <span aria-hidden className="mx-1 h-6 w-px shrink-0 bg-border" />}
          {hostTools.map(h => (
            <DockTool key={h.id} tool={`host:${h.id}`} icon={h.icon} label={h.label} shortcut={h.key ?? ''}
              active={h.mode === 'toggle' ? h.active : tool === `host:${h.id}`}
              onPick={() => { if (h.mode === 'toggle') h.onToggle(); else { setTool(`host:${h.id}`); root.current?.focus() } }} />
          ))}
        </div>
      )}
      {!readOnly && aboveDock && (
        <div data-canvas-ui data-testid="canvas-above-dock" className="absolute bottom-[68px] left-1/2 w-[min(560px,calc(100%-1.5rem))] -translate-x-1/2 md:bottom-[84px]"
          style={{ zIndex: 9 }} onPointerDown={e => e.stopPropagation()}>
          {aboveDock}
        </div>
      )}

      {images.failed && (
        <div data-canvas-ui className="absolute left-1/2 top-3 w-[min(420px,calc(100%-1.5rem))] -translate-x-1/2" style={{ zIndex: 9 }}
          onPointerDown={e => e.stopPropagation()}>
          {/* Hand-off: a failed upload leaves the board as it was, and the page's leave
              guards (a waiting save, a comment draft) are asked before it navigates. */}
          <ErrorNotice title={t('components.canvas.image_upload_failed')} message={images.failed} askAgent
            onDismiss={images.dismissFailed} testId="canvas-image-error" />
        </div>
      )}

      {images.note && (
        <div data-canvas-ui role="status" data-testid="canvas-image-note"
          className="absolute left-1/2 top-3 flex -translate-x-1/2 items-center gap-2 rounded-2xl bg-bg-elevated px-3 py-2 text-sm text-text"
          style={{ zIndex: 9, boxShadow: FLOAT_SHADOW }} onPointerDown={e => e.stopPropagation()}>
          {images.note === 'size' ? t('components.canvas.image_note_size') : t('components.canvas.image_note_type')}
          <button type="button" onClick={images.dismissNote} aria-label={t('components.canvas.dismiss')} title={t('components.canvas.dismiss')}
            className="rounded-lg p-1 text-muted hover:bg-bg-hover hover:text-text"><X size={14} aria-hidden /></button>
        </div>
      )}

      {/* Zoom stays top right, off the dock's row at every canvas width. */}
      <div data-canvas-ui className="absolute right-3 top-3 flex items-center gap-1.5" style={{ zIndex: 9 }} onPointerDown={e => e.stopPropagation()}>
      {besideZoom}
      <div data-testid="canvas-zoom" className="flex items-center rounded-2xl bg-bg-elevated p-1.5 text-text" style={{ boxShadow: FLOAT_SHADOW }}>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" aria-label={t('components.canvas.zoom_menu')} title={t('components.canvas.zoom_menu')} data-testid="canvas-zoom-menu"
              className="flex min-w-[56px] items-center justify-center gap-0.5 rounded-lg px-1.5 py-1 text-[12px] tabular-nums text-text hover:bg-bg-hover">
              {t('components.canvas.zoom_percent', { percent: Math.round(view.zoom * 100) })}
              <ChevronDown size={12} className="text-muted" aria-hidden />
            </button>
          </DropdownMenuTrigger>
          {/* Marked as canvas chrome: its keys belong to the menu, never to the canvas's shortcuts. */}
          <DropdownMenuContent align="end" data-canvas-ui>
            <DropdownMenuItem onSelect={() => zoomBy(1.2)}><Plus size={13} aria-hidden />{t('components.canvas.zoom_in')}</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => zoomBy(1 / 1.2)}><Minus size={13} aria-hidden />{t('components.canvas.zoom_out')}</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setView(v => ({ ...v, zoom: 1 }))}>{t('components.canvas.reset_zoom')}</DropdownMenuItem>
            <DropdownMenuItem onSelect={fit}><Maximize2 size={13} aria-hidden />{t('components.canvas.fit')}</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      </div>
    </div>
  )
}

/**
 * Where a selection toolbar sits. `data-below` turns the panels it opens
 * downwards (`TOOLBAR_PANEL`), so a toolbar below its selection never opens
 * them back over the top edge of the canvas.
 */
function ToolbarPlace({ at, narrow, children }: { at: { style: CSSProperties; below: boolean }; narrow: boolean; children: ReactNode }) {
  const root = useRef<HTMLDivElement>(null)
  const [widths, setWidths] = useState({ canvas: 0, toolbar: 0 })
  useLayoutEffect(() => {
    if (narrow) return
    const el = root.current
    const canvas = el?.parentElement
    if (!el || !canvas) return
    const edge = 12
    const panels = new Set<HTMLElement>()
    // Re-measure panels after a toolbar resize commits its clamped position.
    const measure = () => {
      const width = canvas.clientWidth
      if (!width) return
      const toolbar = el.offsetWidth
      setWidths(current => current.canvas === width && current.toolbar === toolbar ? current : { canvas: width, toolbar })
      const bounds = canvas.getBoundingClientRect()
      for (const panel of panels) {
        if (!el.contains(panel)) { observer.unobserve(panel); panels.delete(panel); continue }
        // A pane narrower than the panel: cap its width too, its rows wrap.
        panel.style.maxWidth = `${width - 2 * edge}px`
        const trigger = panel.parentElement!.getBoundingClientRect()
        const panelWidth = panel.offsetWidth
        // Prefer the trigger's left edge; flip to its right edge if needed,
        // then clamp a wide panel that would cross the opposite canvas edge.
        const left = trigger.left + panelWidth > bounds.left + width - edge ? trigger.right - panelWidth : trigger.left
        panel.style.left = `${Math.max(bounds.left + edge, Math.min(left, bounds.left + width - edge - panelWidth)) - trigger.left}px`
      }
    }
    const observer = new ResizeObserver(measure)
    const mounted = () => {
      for (const panel of el.querySelectorAll<HTMLElement>('[data-toolbar-panel]')) {
        if (!panels.has(panel)) { panels.add(panel); observer.observe(panel) }
      }
      measure()
    }
    observer.observe(canvas)
    observer.observe(el)
    // Menus open inside their own component without re-rendering this wrapper.
    const mutations = new MutationObserver(mounted)
    mutations.observe(el, { childList: true, subtree: true })
    mounted()
    return () => {
      observer.disconnect()
      mutations.disconnect()
      for (const panel of panels) { panel.style.left = ''; panel.style.maxWidth = '' }
    }
    // The numbers, not the object: React can replay a queued width update and
    // hand back an equal but new object, which would re-measure without end.
  }, [at, narrow, widths.canvas, widths.toolbar])
  const half = widths.toolbar / 2
  const left = widths.canvas ? Math.max(12 + half, Math.min(Number(at.style.left), widths.canvas - 12 - half)) : at.style.left
  return (
    <div ref={root} data-canvas-ui data-testid="canvas-toolbar-place" data-below={at.below} className="group absolute" style={narrow ? at.style : { ...at.style, left, width: 'max-content' }} onPointerDown={e => e.stopPropagation()}>
      {children}
    </div>
  )
}

/** A dock choice with its hint portalled outside the scrolling strip. */
function DockTool({ tool, icon, label, shortcut, active, onPick }: {
  tool: Tool; icon: ReactNode; label: string; shortcut: string; active: boolean; onPick: () => void
}) {
  const { tip, tipHandlers, tipId } = useInstantTip({ openDelayMs: TIP_DELAY_MS })
  return (
    <>
      <button type="button" aria-label={label} aria-keyshortcuts={shortcut} aria-pressed={active} data-testid={`tool-${tool}`}
        {...tipHandlers} onClick={onPick}
        style={active ? { boxShadow: ACTIVE_STICKER } : undefined}
        className={`relative flex h-9 w-9 shrink-0 items-center justify-center rounded-xl transition-colors ${active ? 'bg-accent text-accent-fg' : 'text-text hover:bg-bg-hover'}`}>
        {icon}
      </button>
      <InstantTip tip={tip} tipId={tipId} arrow className="whitespace-nowrap">
        <span data-testid="canvas-tool-tip" className="flex items-center gap-2">{label}<span className="opacity-60">{shortcut}</span></span>
      </InstantTip>
    </>
  )
}

function SectionView({ shape: s, editing, zoom, nested, onText, onEndEdit }: { shape: Shape; editing: boolean; zoom: number; nested: boolean; onText: (text: string) => void; onEndEdit: () => void }) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  const { corners, work } = useBoardLook()
  const head = frameHeadFor(work, s, nested)
  const sw = swatchStyle(s.color, s.hex)
  const look = shapeLook(s)
  // The label is drawn larger as the canvas shrinks, from its bottom-left corner, so it stays the same size on screen.
  const k = labelScale(zoom, nested)
  const labelW = Math.min(s.w / k, 260)
  const title: CSSProperties = {
    position: 'absolute', left: 2, bottom: '100%', marginBottom: 6 * k, height: SECTION_TITLE_H - 8, maxWidth: labelW,
    transform: k > 1 ? `scale(${+k.toFixed(3)})` : undefined, transformOrigin: LABEL_ORIGIN,
    fontSize: 14, fontWeight: 600, lineHeight: `${SECTION_TITLE_H - 8}px`, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
    // The title is a white tag stuck above the section, as the shapes are stickers.
    background: STICKER_EDGE, color: SWATCH_STYLE.white.ink, padding: '0 10px', borderRadius: 8, boxShadow: TAG_SHADOW,
  }
  // A diagram's frame names itself inside its top-left corner, at the board's scale,
  // so a zoomed-out board's titles never grow over the frame above.
  const inside: CSSProperties | null = s.titleInside ? {
    position: 'absolute', left: head.x, top: head.title, maxWidth: s.w - head.x * 2, fontSize: head.titleSize, fontWeight: 700,
    lineHeight: 1.25, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: SWATCH_STYLE.white.ink,
  } : null
  const shown = inside ?? title
  // A section keeps its white rim until it is given an outline of its own.
  const custom = s.fill === 'none' || !!s.border || !!s.borderColor || !!s.borderHex
  return (
    <div
      data-shape-id={s.id} data-testid="canvas-shape" data-kind="section"
      style={{
        position: 'absolute', left: s.x, top: s.y, width: s.w, height: s.h, borderRadius: corners.section,
        background: s.fill === 'none' ? 'transparent' : `color-mix(in srgb, ${sw.fill} 85%, transparent)`,
        border: custom ? solidBorder(look.width, look.dashed ? 'transparent' : look.border) : undefined,
        boxShadow: custom ? undefined : SECTION_RIM,
      }}
    >
      {custom && look.dashed && <DashedOutline w={s.w} h={s.h} width={look.width} color={look.border} radius={corners.section} />}
      {editing ? (
        <input
          autoFocus
          aria-label={t('components.canvas.section_title')}
          data-testid="canvas-shape-editor"
          value={s.text}
          placeholder={t('components.canvas.section_placeholder')}
          onChange={e => onText(e.target.value)}
          // The Enter that picks an IME candidate must not end the edit, so Enter commits only once claimed.
          {...ime.bindComposition<HTMLInputElement>({ onBlur: onEndEdit, onFocus: e => e.currentTarget.select() })}
          onKeyDown={e => {
            e.stopPropagation()
            if (e.key === 'Escape' || (e.key === 'Enter' && ime.claimEnter(e))) e.currentTarget.blur()
          }}
          onPointerDown={e => e.stopPropagation()}
          style={{
            ...shown, width: inside ? s.w - head.x * 2 : labelW, border: 'none', outline: 'none', font: 'inherit',
            fontSize: inside ? head.titleSize : 14, fontWeight: inside ? 700 : 600, ...(inside ? { background: 'transparent' } : {}),
          }}
        />
      ) : (
        <div style={{ ...shown, textOverflow: 'ellipsis' }}>
          {/* A pattern is the person's example for the board's agents to follow. */}
          {s.pattern && (
            <span data-testid="section-pattern-tag" title={s.pattern.description || s.pattern.name}
              style={{ marginRight: 6, padding: '1px 6px', borderRadius: 6, fontSize: 11, fontWeight: 600, background: SWATCH_STYLE.violet.fill, color: SWATCH_STYLE.violet.ink }}>
              {t('components.canvasSurface.pattern_tag')}
            </span>
          )}
          {/* A whiteboard group's heading is its own text, inside the box: no placeholder over it. */}
          {s.text || (inside ? null : <span style={{ opacity: 0.45 }}>{t('components.canvas.section_placeholder')}</span>)}
        </div>
      )}
      {inside && s.subtitle && !editing && (
        <div data-testid="section-subtitle" style={{
          position: 'absolute', left: head.x, top: head.subtitle, maxWidth: s.w - head.x * 2, fontSize: head.subtitleSize,
          lineHeight: 1.3, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: SWATCH_STYLE.dark.fill,
        }}>
          {s.subtitle}
        </div>
      )}
    </div>
  )
}

/** One shape in world space, with its text editor while it is being edited. */
function ShapeView({ shape: s, editing, zoom, nested, onText, onEndEdit, onEmphasis }: { shape: Shape; editing: boolean; zoom: number; nested: boolean; onText: (text: string) => void; onEndEdit: () => void; onEmphasis: (style: EmphasisStyle) => void }) {
  const { t } = useTranslation()
  // A shape's text is centred both ways while it is typed, as in FigJam: the field
  // is as tall as its lines and the box centres it, rather than filling the box
  // from the top.
  // A page is a rect whose text is a document: written and read from the top left.
  const page = s.format === 'md'
  const centred = !page && (s.kind === 'rect' || s.kind === 'ellipse' || s.kind === 'diamond')
  const field = useRef<HTMLTextAreaElement>(null)
  const { corners } = useBoardLook()
  useLayoutEffect(() => {
    const el = field.current
    if (!el || !centred || !editing) return
    el.style.height = '0px'
    el.style.height = `${el.scrollHeight}px`
  }, [centred, editing, s.text, s.w, s.h, s.fontSize, s.bold, s.italic])
  if (s.kind === 'section') return <SectionView shape={s} editing={editing} zoom={zoom} nested={nested} onText={onText} onEndEdit={onEndEdit} />
  const sw = swatchStyle(s.color, s.hex)
  const look = shapeLook(s)
  // A dashed outline is an SVG stroke over a transparent border of the same width.
  const outline = solidBorder(look.width, look.dashed ? 'transparent' : look.border)
  const text: CSSProperties = s.kind === 'sticky'
    ? { fontSize: s.fontSize ?? defaultFontSize(s.kind), lineHeight: 1.35, color: look.ink, textAlign: s.align ?? defaultAlign(s.kind), padding: 16, fontWeight: s.bold ? 700 : undefined }
    : s.kind === 'text'
      ? { ...textBoxType(s), color: textInk(s), textAlign: s.align ?? defaultAlign(s.kind) }
      : { fontSize: s.fontSize ?? defaultFontSize(s.kind), lineHeight: 1.35, color: look.ink, textAlign: s.align ?? defaultAlign(s.kind), padding: s.kind === 'diamond' ? '18% 22%' : 14 }
  Object.assign(text, emphasisStyle(s), workText(s))
  // Each shape is its own stacking context, so its text (raised over its own
  // paint) never shows through a shape stacked above it.
  const box: CSSProperties = { position: 'absolute', left: s.x, top: s.y, width: s.w, height: s.h, display: 'flex', isolation: 'isolate' }
  // A sticker carries its white edge and lift as box-shadow; an outlined shape its border.
  const paint = (radius: number | string): CSSProperties => (look.sticker
    ? { background: s.kind === 'sticky' ? sw.paper : look.fill, borderRadius: radius, boxShadow: stickerRim(look.edge, look.edgeWidth) }
    : { background: look.fill, border: outline, borderRadius: radius })
  // A sticky's paper is drawn by its own layers below; its box only carries the
  // lift, which follows the folded outline, and the tilt, dropped while typing.
  const shell: CSSProperties =
    s.kind === 'sticky' ? { filter: NOTE_DROP, transform: editing ? undefined : `rotate(${noteTilt(s.id)}deg)` }
      : s.kind === 'rect' ? paint(corners.rect)
        : s.kind === 'ellipse' ? paint('50%')
          : {}
  if (page) Object.assign(text, { textAlign: 'left', padding: PAGE_TYPE.pad, fontSize: PAGE_TYPE.body, lineHeight: 1.4 })
  const align: CSSProperties = s.kind === 'sticky' || s.kind === 'text' || page
    ? { alignItems: 'flex-start', justifyContent: 'flex-start' }
    : { alignItems: 'center', justifyContent: 'center' }
  return (
    <div data-shape-id={s.id} data-testid="canvas-shape" data-kind={s.kind} style={{ ...box, ...shell, ...align, ...badgeBox(s, corners) }}>
      {s.kind === 'sticky' && (
        <>
          <span aria-hidden style={{ position: 'absolute', inset: 0, borderRadius: corners.sticky, background: look.solid ? sw.paper : look.fill, clipPath: noteClip(NOTE_FOLD) }} />
          <span aria-hidden style={{ position: 'absolute', right: 0, top: 0, width: NOTE_FOLD, height: NOTE_FOLD, borderBottomLeftRadius: corners.sticky, background: noteFold(sw.stroke) }} />
          <span aria-hidden data-testid="sticky-tape" style={{ position: 'absolute', top: -NOTE_TAPE.h / 2, left: '50%', width: NOTE_TAPE.w, height: NOTE_TAPE.h, transform: 'translateX(-50%) rotate(-3deg)', background: TAPE, boxShadow: TAPE_SHADOW, borderRadius: 2 }} />
        </>
      )}
      {look.dashed && s.kind !== 'text' && s.kind !== 'sticky' && (
        // A diamond has no CSS border, so its outline starts at the box edge.
        <DashedOutline w={s.w} h={s.h} width={look.width} color={look.border} ellipse={s.kind === 'ellipse'} diamond={s.kind === 'diamond'}
          offset={s.kind === 'diamond' ? 0 : look.width} radius={corners.rect} />
      )}
      {s.kind === 'diamond' && (
        // Drawn in the shape's own units so the stroke is as thick as the other
        // shapes' borders and scales with zoom, without stretching on wide diamonds.
        // A sticker diamond's white edge is a stroke twice the edge wide, painted
        // under the fill, so only its outer half shows.
        // Sized to the shape's own box, so its units are canvas units with no viewBox.
        <svg width={s.w} height={s.h} style={{ position: 'absolute', inset: 0, overflow: 'visible', }} aria-hidden>
          <polygon
            points={`${s.w / 2},${look.width} ${s.w - look.width},${s.h / 2} ${s.w / 2},${s.h - look.width} ${look.width},${s.h / 2}`}
            fill={look.fill} strokeLinejoin="round"
            {...(look.sticker
              ? { stroke: look.edge, strokeWidth: look.edgeWidth * 2, paintOrder: 'stroke' }
              : { stroke: look.dashed ? 'none' : look.border, strokeWidth: look.width })}
          />
        </svg>
      )}
      {editing ? (
        <textarea
          ref={field}
          autoFocus
          rows={1}
          placeholder={centred ? t('components.canvas.add_text') : undefined}
          aria-label={t('components.canvas.shape_text')}
          data-testid="canvas-shape-editor"
          value={s.text}
          onChange={e => onText(e.target.value)}
          onBlur={onEndEdit}
          onFocus={e => e.currentTarget.select()}
          onKeyDown={e => {
            e.stopPropagation()
            if (e.key === 'Escape') { e.currentTarget.blur(); return }
            // A style chord restyles the whole box while typing.
            const chord = emphasisChord(e)
            if (chord) { e.preventDefault(); onEmphasis(chord) }
          }}
          onPointerDown={e => e.stopPropagation()}
          style={{ ...text, position: 'relative', zIndex: 1, width: '100%', height: centred ? undefined : '100%', maxHeight: '100%', resize: 'none', border: 'none', outline: 'none', background: 'transparent', fontFamily: 'inherit', fontSize: text.fontSize, fontWeight: text.fontWeight, fontStyle: text.fontStyle, textDecoration: text.textDecoration, overflow: 'hidden' }}
        />
      ) : page ? (
        <PageBody text={s.text} ink={look.ink} />
      ) : (
        // A text box's text spans the box, so its alignment has room to act; in the
        // flex box it would otherwise shrink to the width of its own words.
        <div style={{ ...text, position: 'relative', zIndex: 1, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', overflow: 'hidden', maxHeight: '100%', width: s.kind === 'text' || centred ? '100%' : undefined }}>
          {s.text || (s.kind === 'text' ? <span style={{ opacity: 0.4 }}>{t('components.canvas.text_placeholder')}</span> : null)}
        </div>
      )}
    </div>
  )
}

/**
 * A canvas artifact's data: shapes, the connectors between them, and the pure
 * helpers the editor uses to read, hit-test and lay them out.
 *
 * On disk a canvas is one JSON Canvas document with Kiro's fields added (the
 * `.canvas` format; `jsonCanvas.ts` reads and writes it). Reading never throws:
 * an unknown value is dropped, and a document that is not a canvas at all is
 * reported as unreadable, so the editor can refuse to save over it rather than
 * replace it with an empty canvas.
 */

import { chordCode } from '../../lib/shortcutRegistry'

import type { CanvasDefaults } from './canvasDefaults'
import { toHex } from './colorMath'
import { fromJsonCanvas, toJsonCanvas } from './jsonCanvas'

export const CANVAS_KIND = 'kirocrew-canvas'
export const CANVAS_SCHEMA = 1

/**
 * A `section` is a FigJam section: a titled container that carries what sits in it.
 * An `image` is a picture stored beside the canvas (`file`), resized only with its
 * aspect ratio kept.
 */
/** `embed` is a live view of an artifact or a Bot's Dashboard: a `file` pointer, as an image is. */
export type ShapeKind = 'sticky' | 'rect' | 'ellipse' | 'diamond' | 'text' | 'section' | 'image' | 'embed'
export type Swatch =
  | 'black' | 'dark' | 'red' | 'orange' | 'yellow' | 'green' | 'teal' | 'blue' | 'violet' | 'magenta' | 'white'
  | 'silver' | 'smoke' | 'rose' | 'peach' | 'cream' | 'mint' | 'ice' | 'sky' | 'lavender' | 'blush'

/** How a shape is filled: solid, see-through, or not at all (just the outline). */
export type FillMode = 'solid' | 'transparent' | 'none'
/** How heavy a shape's outline is. */
export type StrokeWeight = 'thin' | 'medium' | 'thick'
/** A shape's outline: solid, dashed, or none. */
export type BorderStyle = 'solid' | 'dashed' | 'none'
export type TextAlign = 'left' | 'center' | 'right'

/** FigJam's named text sizes, in canvas units; any other size is a custom one. */
export const TEXT_SIZES = { small: 16, medium: 20, large: 28, xlarge: 40, huge: 64 } as const
export type TextSizeName = keyof typeof TEXT_SIZES
export const DEFAULT_TEXT_SIZE = TEXT_SIZES.medium
/** A kind's text size when none is set: a text box is medium, the text inside a shape or sticky small. */
export const defaultFontSize = (kind: ShapeKind): number => (kind === 'text' ? DEFAULT_TEXT_SIZE : TEXT_SIZES.small)
/** A stored text size, clamped and kept only when it differs from the kind's default. */
export function fontSizeOf(kind: ShapeKind, v: unknown): { fontSize?: number } {
  if (kind === 'section' || kind === 'image' || kind === 'embed' || typeof v !== 'number' || !Number.isFinite(v)) return {}
  const px = Math.round(Math.min(MAX_TEXT_SIZE, Math.max(MIN_TEXT_SIZE, v)))
  return px === defaultFontSize(kind) ? {} : { fontSize: px }
}
export const MIN_TEXT_SIZE = 8
export const MAX_TEXT_SIZE = 400

export interface Shape {
  id: string
  kind: ShapeKind
  x: number
  y: number
  w: number
  h: number
  text: string
  color: Swatch
  /** Locked shapes cannot be picked, moved or edited until unlocked. */
  locked?: boolean
  /** Unset is solid. */
  fill?: FillMode
  /** Unset is medium. */
  weight?: StrokeWeight
  /** Unset is solid. */
  border?: BorderStyle
  /** The outline's own colour; unset, it follows the fill's. */
  borderColor?: Swatch
  /** A custom fill colour, `#RRGGBB`. Overrides `color`; unset, the swatch is used. */
  hex?: string
  /** A custom outline colour, `#RRGGBB`. Overrides `borderColor`. */
  borderHex?: string
  /** A text box only: its text colour; unset, the theme's ink. */
  ink?: Swatch
  /** A text box only: a custom text colour, `#RRGGBB`. Overrides `ink`. */
  inkHex?: string
  /** The text's size in canvas units; unset is the kind's default (see `defaultFontSize`). */
  fontSize?: number
  /** Whole-box text styles, applied to every word in the box; unset is off. */
  bold?: boolean
  italic?: boolean
  underline?: boolean
  strike?: boolean
  /** How the text lines up; unset is the kind's own default (see `defaultAlign`). */
  align?: TextAlign
  /** An image only: where its file is, relative to the canvas. Never rewritten when the file is missing. */
  file?: string
  /** An image only: its text description. */
  alt?: string
  /** A section only: marks what is inside it as an example the board's agents follow. */
  pattern?: SectionPattern
  /** `md`: a page, whose text is a short markdown document drawn top-left (PageBody.tsx). */
  format?: 'md'
  /** A section only: a line under its title. */
  subtitle?: string
  /** A section only: its title and subtitle drawn inside its top-left at the board's scale, as a diagram's frame. */
  titleInside?: boolean
  /** A section a figure drew inside itself (a lane, a loop): it keeps the small frame title on a Work board. */
  smallTitle?: boolean
  /** A text on a Work board only: a coloured plate behind it, round on a short number (workLook.ts). */
  badge?: Swatch
  /** A text on a Work board only: set in spaced capitals, as an eyebrow. */
  caps?: boolean
}

/** A section marked as a pattern: a name agents ask for it by, and what it is for. */
/** How agents use a pattern: work its thinking into new content, or copy it as it is. */
export type PatternMode = 'follow' | 'copy'
export interface SectionPattern { name: string; description: string; mode?: PatternMode }

/** Lowercase letters, digits and hyphens, as agents name a pattern. */
export const PATTERN_NAME = /^[a-z0-9][a-z0-9-]{0,39}$/

/** A pattern name from free text: "Issue triage!" becomes "issue-triage". */
export const patternName = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40)

/** A stored pattern, kept only on a section and only when its name is well formed. */
/** A shape's page and frame-heading fields: a page is a rect, the heading fields a section's. */
export function headingOf(kind: ShapeKind, o: Record<string, unknown>): Pick<Shape, 'format' | 'subtitle' | 'titleInside' | 'smallTitle'> {
  if (kind === 'rect' && o.format === 'md') return { format: 'md' }
  if (kind !== 'section') return {}
  return {
    ...(typeof o.subtitle === 'string' && o.subtitle ? { subtitle: o.subtitle } : {}),
    ...(o.titleInside === true ? { titleInside: true } : {}),
    ...(kind === 'section' && o.smallTitle === true ? { smallTitle: true } : {}),
  }
}

export function patternOf(kind: ShapeKind, v: unknown): { pattern?: SectionPattern } {
  if (kind !== 'section' || !v || typeof v !== 'object') return {}
  const o = v as Record<string, unknown>
  if (typeof o.name !== 'string' || !PATTERN_NAME.test(o.name)) return {}
  const description = typeof o.description === 'string' ? o.description : ''
  return { pattern: { name: o.name, description, ...(o.mode === 'copy' ? { mode: 'copy' as const } : {}) } }
}

/** Where a kind's text lines up when nothing says otherwise: shapes centre it, as in FigJam. */
export const defaultAlign = (kind: ShapeKind): TextAlign => (kind === 'rect' || kind === 'ellipse' || kind === 'diamond' ? 'center' : 'left')

/** A stored alignment, kept only when it differs from the kind's default. */
export function alignOf(kind: ShapeKind, v: unknown): { align?: TextAlign } {
  return (v === 'left' || v === 'center' || v === 'right') && v !== defaultAlign(kind) && kind !== 'section' && kind !== 'image' && kind !== 'embed' ? { align: v } : {}
}

/** A text box's colour fields to spread onto a shape: only those valid and not the default. */
export function textStyleOf(o: Record<string, unknown>): Partial<Pick<Shape, 'ink' | 'inkHex' | 'badge' | 'caps'>> {
  const ink = toSwatch(o.ink)
  const inkHex = toHex(o.inkHex)
  const badge = toSwatch(o.badge)
  return {
    ...(ink ? { ink } : {}),
    ...(inkHex ? { inkHex } : {}),
    ...(badge ? { badge } : {}),
    ...(o.caps === true ? { caps: true } : {}),
  }
}

/** The four whole-box text styles, named by their `Shape` field. */
export type EmphasisStyle = 'bold' | 'italic' | 'underline' | 'strike'

/**
 * The text style a key chord toggles: Cmd/Ctrl+B, +I, +U, and Cmd/Ctrl+Shift+X
 * (Cmd+Shift+L is already Lock). Matched on the letter typed, as the dashboard's
 * other shortcuts are, so on Dvorak Ctrl+C stays Copy; the key's position is the
 * fallback only for non-Latin input.
 */
export function emphasisChord(e: { metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean; key: string; code: string }): EmphasisStyle | null {
  if (!(e.metaKey || e.ctrlKey) || e.altKey) return null
  const code = chordCode(e.key, e.code)
  if (e.shiftKey) return code === 'KeyX' ? 'strike' : null
  return code === 'KeyB' ? 'bold' : code === 'KeyI' ? 'italic' : code === 'KeyU' ? 'underline' : null
}

/** An empty text box or sticky: a placeholder that goes when its edit ends. */
export function isPlaceholder(s: Shape): boolean {
  return (s.kind === 'text' || s.kind === 'sticky') && !s.text.trim()
}

/** The stored bold, italic, underline and strikethrough of a shape's text: only those switched on. */
export function emphasisOf(o: Record<string, unknown>): Partial<Pick<Shape, 'bold' | 'italic' | 'underline' | 'strike'>> {
  return {
    ...(o.bold === true ? { bold: true } : {}),
    ...(o.italic === true ? { italic: true } : {}),
    ...(o.underline === true ? { underline: true } : {}),
    ...(o.strike === true ? { strike: true } : {}),
  }
}

export type ConnectorSide = 'top' | 'right' | 'bottom' | 'left'
export type ConnectorLine = 'elbow' | 'straight' | 'curve'
export type ConnectorArrows = 'end' | 'both' | 'none'

/**
 * A line. Each end is on a shape (`from` / `to`, the shape's id) or free at a
 * point on the canvas (`fromPt` / `toPt`), never both; `connectorEnds.ts` reads
 * and changes ends. Everything else is optional: an unpinned side faces the
 * other end, the line is an elbow, the colour is the canvas's ink, solid, with
 * an arrow at the end.
 */
export interface Connector {
  id: string
  from?: string
  to?: string
  fromPt?: Pt
  toPt?: Pt
  /** Only on an end that is on a shape. */
  fromSide?: ConnectorSide
  toSide?: ConnectorSide
  line?: ConnectorLine
  color?: Swatch
  dashed?: boolean
  /** `center`: a straight line aimed between the two shapes' centres, meeting each at its
   *  outline (a mind map's spokes). Unset, it leaves and arrives on side midpoints. */
  aim?: 'center'
  arrows?: ConnectorArrows
  /** An elbow's corners once someone has dragged its segments; unset, it routes itself. */
  route?: Pt[]
  /** Text drawn on the middle of the line, as JSON Canvas's edge label. */
  label?: string
  /** Drawn light, for lines that only guide the eye: a chart's gridlines, a lifeline. */
  faint?: boolean
  /** A Work board's line only: drawn heavier for the main path; unset is thin. */
  weight?: 'medium' | 'thick'
  /** A Work board's line only: dotted, for what is weaker still than dashed. */
  dotted?: boolean
}

export type Obj = Readonly<Record<string, unknown>>

/** A board's mode: which rules its agents draw by. The person picks it; agents follow it. */
export type BoardMode = 'whiteboard' | 'thinking' | 'diagram'
export const BOARD_MODE_FIELD = 'mode'
export const boardModeOf = (v: unknown): { mode?: BoardMode } =>
  (v === 'diagram' || v === 'thinking' ? { mode: v } : {})
/** Thinking and Diagram boards are both drawn as diagrams: typed nodes, frames, lines. */
export const drawnAsDiagram = (mode?: string): boolean => mode === 'diagram' || mode === 'thinking'

export interface Canvas {
  kind: typeof CANVAS_KIND
  schema: typeof CANVAS_SCHEMA
  shapes: Shape[]
  connectors: Connector[]
  /** The look new objects start with, per group of kinds; unset, the built-in look. */
  defaults?: CanvasDefaults
  /** How the board's agents draw: the default whiteboard, or diagrams and docs. Unset is whiteboard. */
  mode?: BoardMode
  /** Frozen file values and stacking order, shared by every edit and undo snapshot. */
  source?: Readonly<{
    nodes: Readonly<Record<string, Obj>>
    edges: Readonly<Record<string, Obj>>
    /** Lines with a free end, kept outside `edges` (see jsonCanvas.ts). */
    freeLines: Readonly<Record<string, Obj>>
    nodeOrder: readonly string[]
    edgeOrder: readonly string[]
    freeOrder: readonly string[]
    top: Obj
  }>
}

/** The strong row of FigJam's colour picker, then its light row. */
export const STRONG_SWATCHES: Swatch[] = ['black', 'dark', 'red', 'orange', 'yellow', 'green', 'teal', 'blue', 'violet', 'magenta', 'white']
export const LIGHT_SWATCHES: Swatch[] = ['silver', 'smoke', 'rose', 'peach', 'cream', 'mint', 'ice', 'sky', 'lavender', 'blush']
export const SWATCHES: Swatch[] = [...STRONG_SWATCHES, ...LIGHT_SWATCHES]

export { CONN_INK } from './canvasPaint'

/** A colour name from a file, or undefined if it is not one. */
export function toSwatch(v: unknown): Swatch | undefined {
  return typeof v === 'string' && SWATCHES.includes(v as Swatch) ? (v as Swatch) : undefined
}

const FILLS = new Set<FillMode>(['solid', 'transparent', 'none'])
const WEIGHTS = new Set<StrokeWeight>(['thin', 'medium', 'thick'])
const BORDERS = new Set<BorderStyle>(['solid', 'dashed', 'none'])
export const toFill = (v: unknown): FillMode | undefined => (FILLS.has(v as FillMode) ? (v as FillMode) : undefined)
export const toBorder = (v: unknown): BorderStyle | undefined => (BORDERS.has(v as BorderStyle) ? (v as BorderStyle) : undefined)
export const toWeight = (v: unknown): StrokeWeight | undefined => (WEIGHTS.has(v as StrokeWeight) ? (v as StrokeWeight) : undefined)

/**
 * Per swatch: a sticky's paper, a shape's fill and its border, and the ink that
 * reads on it. A strong colour fills with itself and borders in a deeper shade; a
 * light colour fills pale and borders in its strong sibling, as in FigJam. These
 * are the shapes' own paint, not the app's chrome, so they are literal colours
 * that look the same in every theme, like paper on a desk.
 */
export const SWATCH_STYLE: Record<Swatch, { paper: string; fill: string; stroke: string; ink: string }> = {
  black: { paper: '#1E1E1E', fill: '#1E1E1E', stroke: '#000000', ink: '#FFFFFF' },
  dark: { paper: '#757575', fill: '#757575', stroke: '#4D4D4D', ink: '#FFFFFF' },
  red: { paper: '#F2573C', fill: '#F2573C', stroke: '#C13A22', ink: '#1F2328' },
  orange: { paper: '#FFA23D', fill: '#FFA23D', stroke: '#D07A1C', ink: '#1F2328' },
  yellow: { paper: '#FFC83D', fill: '#FFC83D', stroke: '#E3A021', ink: '#1F2328' },
  green: { paper: '#6CD26E', fill: '#6CD26E', stroke: '#3CA03E', ink: '#1F2328' },
  teal: { paper: '#58D8CC', fill: '#58D8CC', stroke: '#2E9F96', ink: '#1F2328' },
  blue: { paper: '#3FAAFF', fill: '#3FAAFF', stroke: '#0B78D6', ink: '#1F2328' },
  violet: { paper: '#874FFF', fill: '#874FFF', stroke: '#5A2BD0', ink: '#FFFFFF' },
  magenta: { paper: '#F057C8', fill: '#F057C8', stroke: '#B72E91', ink: '#1F2328' },
  white: { paper: '#FFFFFF', fill: '#FFFFFF', stroke: '#6B6B6B', ink: '#1F2328' },
  silver: { paper: '#B3B3B3', fill: '#B3B3B3', stroke: '#757575', ink: '#1F2328' },
  smoke: { paper: '#D9D9D9', fill: '#D9D9D9', stroke: '#8A8A8A', ink: '#1F2328' },
  rose: { paper: '#F7C9C4', fill: '#F7C9C4', stroke: '#F2573C', ink: '#1F2328' },
  peach: { paper: '#FCE0C4', fill: '#FCE0C4', stroke: '#FFA23D', ink: '#1F2328' },
  cream: { paper: '#FFF0C2', fill: '#FFF0C2', stroke: '#FFC83D', ink: '#1F2328' },
  mint: { paper: '#D5F2D3', fill: '#D5F2D3', stroke: '#6CD26E', ink: '#1F2328' },
  ice: { paper: '#D2F6F4', fill: '#D2F6F4', stroke: '#58D8CC', ink: '#1F2328' },
  sky: { paper: '#CDE4FD', fill: '#CDE4FD', stroke: '#3FAAFF', ink: '#1F2328' },
  lavender: { paper: '#DCD0FA', fill: '#DCD0FA', stroke: '#874FFF', ink: '#1F2328' },
  blush: { paper: '#F6C6EB', fill: '#F6C6EB', stroke: '#F057C8', ink: '#1F2328' },
}

export const DEFAULT_SIZE: Record<ShapeKind, { w: number; h: number }> = {
  sticky: { w: 200, h: 200 },
  rect: { w: 220, h: 130 },
  ellipse: { w: 180, h: 130 },
  diamond: { w: 170, h: 150 },
  text: { w: 220, h: 40 },
  section: { w: 300, h: 360 },
  image: { w: 320, h: 200 },
  embed: { w: 640, h: 420 },
}

export const emptyCanvas = (): Canvas => ({ kind: CANVAS_KIND, schema: CANVAS_SCHEMA, shapes: [], connectors: [] })

export type ShapeLookFields = Partial<Pick<Shape, 'fill' | 'weight' | 'border' | 'borderColor' | 'hex' | 'borderHex'>>

/** The look fields to spread onto a shape: only those that are valid and not the default. */
export function lookOf(src: { fill?: unknown; weight?: unknown; border?: unknown; borderColor?: unknown; hex?: unknown; borderHex?: unknown }): ShapeLookFields {
  const fill = toFill(src.fill)
  const weight = toWeight(src.weight)
  const border = toBorder(src.border)
  const borderColor = toSwatch(src.borderColor)
  const hex = toHex(src.hex)
  const borderHex = toHex(src.borderHex)
  return {
    ...(fill && fill !== 'solid' ? { fill } : {}),
    ...(weight && weight !== 'medium' ? { weight } : {}),
    ...(border && border !== 'solid' ? { border } : {}),
    ...(borderColor ? { borderColor } : {}),
    ...(hex ? { hex } : {}),
    ...(borderHex ? { borderHex } : {}),
  }
}

export type ParsedCanvas = { ok: true; canvas: Canvas } | { ok: false }

/**
 * A canvas from its document. An empty document is an empty canvas (a canvas
 * just created). Anything that is not a JSON Canvas document is `ok: false`.
 */
export function parseCanvas(raw: string): ParsedCanvas {
  if (!raw.trim()) return { ok: true, canvas: emptyCanvas() }
  try {
    const data: unknown = JSON.parse(raw)
    const canvas = fromJsonCanvas(data)
    return canvas ? { ok: true, canvas } : { ok: false }
  } catch {
    return { ok: false }
  }
}

export const serializeCanvas = (c: Canvas) => JSON.stringify(toJsonCanvas(c), null, 1)

/**
 * A fresh shape or connector id: the prefix and 96 random bits. A paste makes
 * hundreds in one synchronous loop, so nothing time-based can tell them apart;
 * two shapes sharing an id select, move and delete together. `getRandomValues`
 * rather than `randomUUID`, which is missing outside a secure context (a
 * dashboard opened by LAN address over http).
 */
export const newId = (prefix = 's') => {
  const bytes = new Uint8Array(12)
  crypto.getRandomValues(bytes)
  return prefix + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

/**
 * How much one wheel or pinch event zooms. A trackpad pinch sends many small
 * events and a mouse wheel few big ones, so the step is clamped: a notch of the
 * wheel changes the zoom by about a fifth, and a pinch follows the fingers gently.
 */
export function wheelZoomFactor(deltaY: number): number {
  return Math.exp(-Math.max(-40, Math.min(40, deltaY)) * 0.005)
}

/** How far one wheel event pans the canvas, in screen px, for a delta in the event's own units. */
export function wheelPanStep(delta: number, deltaMode: number): number {
  // A mouse wheel may report lines (mode 1) or pages (mode 2) rather than pixels.
  const px = deltaMode === 1 ? delta * 16 : deltaMode === 2 ? delta * 400 : delta
  return px * 1.6
}

// ---- geometry ----------------------------------------------------------------

export interface Pt { x: number; y: number }

export const center = (s: Shape): Pt => ({ x: s.x + s.w / 2, y: s.y + s.h / 2 })

// Connector routes (sides, elbows, curves) live in connectorGeometry.ts.

/** Height of a section's title tab, drawn above its box. */
export const SECTION_TITLE_H = 30

/**
 * How much a section's label is drawn larger than the canvas is, so it keeps its
 * on-screen size as you zoom out (as FigJam's do) and stays easy to grab. At 100%
 * and above it is the canvas's own size and zooms with it.
 */
/**
 * Where a diagram frame draws its title and subtitle inside its top-left, in canvas
 * units, and the band they take; canvas_diagram.py pads a frame's contents below it.
 */
export const FRAME_HEAD = { x: 24, title: 12, titleSize: 14, subtitle: 32, subtitleSize: 11, band: 40, bandWithSubtitle: 56 } as const

export const labelScale = (zoom: number, nested = false) => (nested ? 1 : Math.max(1, 1 / zoom))

/**
 * Sections drawn wholly inside another section. Their labels zoom with the canvas
 * instead of keeping their on-screen size: zoomed out, a nested label held at full
 * size would grow past the gap above it and cover the group next to it, while the
 * outer section's label still names the whole group.
 */
export function nestedSections(shapes: Shape[]): Set<string> {
  const secs = shapes.filter(s => s.kind === 'section')
  const out = new Set<string>()
  for (const s of secs) {
    if (secs.some(o => o !== s && s.x >= o.x && s.y >= o.y && s.x + s.w <= o.x + o.w && s.y + s.h <= o.y + o.h)) out.add(s.id)
  }
  return out
}

/** Sections draw first, under everything they hold. */
export const zOrdered = (shapes: Shape[]) => [...shapes.filter(s => s.kind === 'section'), ...shapes.filter(s => s.kind !== 'section')]

/**
 * The shape under *p*, topmost first. A section is picked by its title tab only,
 * as in FigJam: a press on its body is a press on the canvas (a marquee, a new
 * sticky), so it never gets in the way of the cards inside it. Locked shapes are
 * passed over, as presses go through them, unless *opts.locked* asks for them.
 * *opts.zoom* sizes the label's grab area to match its on-screen size.
 */
export function shapeAt(shapes: Shape[], p: Pt, opts: { locked?: boolean; zoom?: number } = {}): Shape | null {
  const nested = nestedSections(shapes)
  for (let i = shapes.length - 1; i >= 0; i--) {
    const s = shapes[i]
    if (s.locked && !opts.locked) continue
    if (s.kind === 'section') continue
    if (p.x >= s.x && p.x <= s.x + s.w && p.y >= s.y && p.y <= s.y + s.h) return s
  }
  for (let i = shapes.length - 1; i >= 0; i--) {
    const s = shapes[i]
    if (s.locked && !opts.locked) continue
    if (s.kind !== 'section') continue
    if (s.titleInside) {
      // A diagram frame is grabbed by the band its title is drawn in, inside its top.
      const band = s.subtitle ? FRAME_HEAD.bandWithSubtitle : FRAME_HEAD.band
      if (p.x >= s.x && p.x <= s.x + s.w && p.y >= s.y && p.y <= s.y + band) return s
      continue
    }
    const k = labelScale(opts.zoom ?? 1, nested.has(s.id))
    if (p.x >= s.x && p.x <= s.x + Math.min(s.w, 260 * k) && p.y >= s.y - SECTION_TITLE_H * k && p.y <= s.y) return s
  }
  return null
}

const centerIn = (s: Shape, box: Shape) => {
  const c = center(s)
  return c.x >= box.x && c.x <= box.x + box.w && c.y >= box.y && c.y <= box.y + box.h
}

/** What a section holds: every non-section shape whose centre is inside it. */
export const sectionMembers = (shapes: Shape[], sec: Shape) =>
  shapes.filter(s => s.kind !== 'section' && centerIn(s, sec))

export function boundsOf(shapes: Shape[]): { x: number; y: number; w: number; h: number } | null {
  if (!shapes.length) return null
  // One pass, not Math.min(...array): a spread passes every shape as an argument,
  // and a large canvas exceeds the engine's argument limit and throws.
  let x = Infinity, y = Infinity, r = -Infinity, b = -Infinity
  for (const s of shapes) {
    if (s.x < x) x = s.x
    if (s.y < y) y = s.y
    if (s.x + s.w > r) r = s.x + s.w
    if (s.y + s.h > b) b = s.y + s.h
  }
  return { x, y, w: r - x, h: b - y }
}

/** The box around *points*, in one pass, or null for none. */
export function pointBounds(points: Pt[]): { x: number; y: number; w: number; h: number } | null {
  if (!points.length) return null
  let x = Infinity, y = Infinity, r = -Infinity, b = -Infinity
  for (const p of points) {
    if (p.x < x) x = p.x
    if (p.y < y) y = p.y
    if (p.x > r) r = p.x
    if (p.y > b) b = p.y
  }
  return { x, y, w: r - x, h: b - y }
}

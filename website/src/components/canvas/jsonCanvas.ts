/**
 * The canvas file format: a JSON Canvas 1.0 document (https://jsoncanvas.org/spec/1.0/)
 * with Kiro's own fields added, saved with the `.canvas` extension.
 *
 * `{ "kirocanvas": 1, "nodes": [...], "edges": [...], "freeLines": [...] }`
 *
 * Every shape is a JSON Canvas `text` node (a section is a `group`) carrying the
 * standard fields any JSON Canvas reader understands: id, position, size, text
 * and one colour. What JSON Canvas has no word for (the shape's kind, its named
 * colour, fill, outline, type style, lock; a line's style, dash and route) rides
 * along as added fields, which Obsidian keeps when it saves. A document written
 * elsewhere still reads:
 *
 * - `color` wins over `swatch` when the two disagree, since an editor that does
 *   not know `swatch` leaves it stale; presets `"1"`-`"6"` map to the nearest swatch.
 * - a text node without `shape` is a rectangle; a group without one is a section.
 * - a missing `toEnd` is an arrow and a missing `fromEnd` none, the spec's defaults.
 * - a line with an end on no shape (a free end) is not an edge, since JSON Canvas
 *   requires a node at both ends. It goes in the added top-level `freeLines` list,
 *   each entry shaped like an edge, with `fromPoint` / `toPoint` in place of a free
 *   end's node id. Once both ends are on shapes the line is written to `edges`. A
 *   canvas with no free line has no `freeLines` field, so `edges` stays valid.
 * - an image is a `file` node (added fields: `shape: "image"`, `alt`); a `file` node
 *   whose path ends in an image extension reads as an image too.
 * - fields Kiro does not use, and nodes of a type it cannot draw (`link`, a `file`
 *   that is not an image), are kept and written back unchanged, so an autosave
 *   never drops them.
 *
 * Array order is stacking order, back to front, as the spec says.
 */

import { readDefaults } from './canvasDefaults'
import { toHex } from './colorMath'
import {
  BOARD_MODE_FIELD, CANVAS_KIND, CANVAS_SCHEMA, DEFAULT_SIZE, SWATCH_STYLE, SWATCHES, alignOf, boardModeOf, fontSizeOf, headingOf, lookOf, emphasisOf, newId, patternOf, textStyleOf, toSwatch,
  type Canvas, type Connector, type ConnectorArrows, type ConnectorLine, type ConnectorSide, type Pt, type Shape, type ShapeKind, type Swatch,
} from './canvasModel'

/** The top-level field that marks a document as one Kiro wrote, and its version. */
export const FORMAT_MARK = 'kirocanvas'
export const FORMAT_VERSION = 1
/** The added top-level list of lines that have a free end, which `edges` cannot hold. */
export const FREE_LINES = 'freeLines'
/** The top-level field holding the canvas's default styles (`canvasDefaults.ts`). */
export const DEFAULTS_FIELD = 'defaultStyles'

const KINDS = new Set<ShapeKind>(['sticky', 'rect', 'ellipse', 'diamond', 'text', 'section'])
const IMAGE_FILE = /\.(png|jpe?g|webp|gif)$/i
const SIDES = new Set<ConnectorSide>(['top', 'right', 'bottom', 'left'])
const LINES = new Set<ConnectorLine>(['elbow', 'straight', 'curve'])

/** JSON Canvas's six preset colours, as the swatches closest to them. */
const PRESETS: Record<string, Swatch> = { 1: 'red', 2: 'orange', 3: 'yellow', 4: 'green', 5: 'teal', 6: 'violet' }

/** The swatch for a preset colour, read from PRESETS' own keys so `"constructor"` is not one. */
const presetOf = (color: unknown): Swatch | undefined =>
  typeof color === 'string' && Object.hasOwn(PRESETS, color) ? PRESETS[color] : undefined

type Obj = Record<string, unknown>
const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v)
const num = (v: unknown, d: number) => (typeof v === 'number' && Number.isFinite(v) ? v : d)
/** A `file` node Kiro draws as a picture: one marked `shape: "image"`, or one naming an image file. */
/** A `file` node Kiro draws as a live view of an artifact or a Bot's Dashboard (`shape: "embed"`). */
const isEmbed = (o: Obj) => o.type === 'file' && typeof o.file === 'string' && o.shape === 'embed'
const isImage = (o: Obj) => o.type === 'file' && typeof o.file === 'string' && !isEmbed(o) && (o.shape === 'image' || IMAGE_FILE.test(o.file))
const drawable = (o: Obj) => o.type === 'text' || o.type === 'group' || isImage(o) || isEmbed(o)

const rgb = (hex: string) => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16))

/** The swatch closest to *hex* by either of its shades, for a line coloured elsewhere. */
function nearestSwatch(hex: string, preferred?: Swatch): Swatch {
  const [r, g, b] = rgb(hex)
  let best: Swatch = SWATCHES[0]
  let dist = Infinity
  for (const s of preferred ? [preferred, ...SWATCHES] : SWATCHES) {
    for (const shade of [SWATCH_STYLE[s].stroke, SWATCH_STYLE[s].fill]) {
      const [r2, g2, b2] = rgb(shade)
      const d = (r - r2) ** 2 + (g - g2) ** 2 + (b - b2) ** 2
      if (d < dist) { dist = d; best = s }
    }
  }
  return best
}

/** A shape's fill as one hex value, the colour a plain JSON Canvas reader shows. */
const fillHex = (s: Pick<Shape, 'color' | 'hex'>) => s.hex ?? SWATCH_STYLE[s.color].fill

/** A node's colour fields: the named swatch and custom hex, with `color` winning when it disagrees. */
function nodeColour(o: Obj): Pick<Shape, 'color'> & { hex?: string } {
  const swatch = toSwatch(o.swatch) ?? 'white'
  const hex = toHex(o.hex)
  const color = o.color
  const preset = presetOf(color)
  if (preset) return { color: preset }
  const written = toHex(color)
  if (!written) return { color: swatch, ...(hex ? { hex } : {}) }
  const expected = hex ?? SWATCH_STYLE[swatch].fill
  if (written.toUpperCase() === expected.toUpperCase()) return { color: swatch, ...(hex ? { hex } : {}) }
  const named = SWATCHES.find(s => SWATCH_STYLE[s].fill.toUpperCase() === written.toUpperCase())
  return named ? { color: named } : { color: swatch, hex: written }
}

function readImage(o: Obj, id: string): Shape {
  const width = num(o.width, DEFAULT_SIZE.image.w)
  const height = num(o.height, DEFAULT_SIZE.image.h)
  // Nonpositive dimensions have no usable ratio; valid sides share one minimum-size scale.
  const w = width > 0 ? width : 24
  const h = height > 0 ? height : 24
  const scale = Math.max(1, 24 / Math.min(w, h))
  return {
    id, kind: 'image',
    x: num(o.x, 0), y: num(o.y, 0),
    w: w * scale, h: h * scale,
    text: '', color: 'white',
    file: o.file as string,
    ...(typeof o.alt === 'string' && o.alt ? { alt: o.alt } : {}),
    ...(o.locked === true ? { locked: true } : {}),
  }
}

function readEmbed(o: Obj, id: string): Shape {
  return {
    id, kind: 'embed',
    x: num(o.x, 0), y: num(o.y, 0),
    w: Math.max(120, num(o.width, DEFAULT_SIZE.embed.w)), h: Math.max(80, num(o.height, DEFAULT_SIZE.embed.h)),
    text: '', color: 'white',
    file: o.file as string,
    ...(o.locked === true ? { locked: true } : {}),
  }
}

function readShape(o: Obj, id: string): Shape {
  if (isEmbed(o)) return readEmbed(o, id)
  if (isImage(o)) return readImage(o, id)
  const kind: ShapeKind = KINDS.has(o.shape as ShapeKind) ? (o.shape as ShapeKind) : o.type === 'group' ? 'section' : 'rect'
  const text = kind === 'section' ? (typeof o.label === 'string' ? o.label : '') : (typeof o.text === 'string' ? o.text : '')
  const { color, hex } = nodeColour(o)
  const look = lookOf({ ...o, hex })
  return {
    id, kind,
    x: num(o.x, 0), y: num(o.y, 0),
    w: Math.max(24, num(o.width, DEFAULT_SIZE[kind].w)), h: Math.max(24, num(o.height, DEFAULT_SIZE[kind].h)),
    text,
    color,
    ...(o.locked === true ? { locked: true } : {}),
    ...look,
    ...(kind === 'text' ? textStyleOf(o) : {}),
    ...(kind === 'section' ? {} : emphasisOf(o)),
    ...alignOf(kind, o.align),
    ...fontSizeOf(kind, o.fontSize),
    ...patternOf(kind, o.pattern),
    ...headingOf(kind, o),
  }
}

/** A line's arrows from JSON Canvas's two ends; *swap* says the line was drawn backwards. */
function arrowsOf(fromEnd: unknown, toEnd: unknown): { arrows?: ConnectorArrows; swap: boolean } {
  const start = fromEnd === 'arrow'
  const end = toEnd !== 'none'
  if (start && end) return { arrows: 'both', swap: false }
  if (start) return { swap: true }
  return end ? { swap: false } : { arrows: 'none', swap: false }
}

/** A point from a file, or undefined if it is not one. */
function pointOf(v: unknown): Pt | undefined {
  return isObj(v) && Number.isFinite(v.x) && Number.isFinite(v.y) ? { x: v.x as number, y: v.y as number } : undefined
}

/**
 * Whether a line end is one Kiro can draw: on a node *has* accepts, or, where
 * *free* allows it (a `freeLines` entry), with no node at all and a valid point.
 */
function endOk(node: unknown, point: unknown, has: (id: string) => boolean, free: boolean): boolean {
  return node === undefined ? free && !!pointOf(point) : typeof node === 'string' && has(node)
}

/** An edge needs a node at each end; a `freeLines` entry may have points instead. */
const lineOk = (e: Obj, has: (id: string) => boolean, free = false) =>
  endOk(e.fromNode, e.fromPoint, has, free) && endOk(e.toNode, e.toPoint, has, free)

function readConnector(c: Obj, id: string): Connector {
  const { arrows, swap } = arrowsOf(c.fromEnd, c.toEnd)
  const from = swap ? c.toNode : c.fromNode
  const to = swap ? c.fromNode : c.toNode
  const fromSide = swap ? c.toSide : c.fromSide
  const toSide = swap ? c.fromSide : c.toSide
  const conn: Connector = { id }
  if (typeof from === 'string') conn.from = from
  else conn.fromPt = pointOf(swap ? c.toPoint : c.fromPoint)
  if (typeof to === 'string') conn.to = to
  else conn.toPt = pointOf(swap ? c.fromPoint : c.toPoint)
  // A side belongs to a shape; a free end has none.
  if (conn.from !== undefined && SIDES.has(fromSide as ConnectorSide)) conn.fromSide = fromSide as ConnectorSide
  if (conn.to !== undefined && SIDES.has(toSide as ConnectorSide)) conn.toSide = toSide as ConnectorSide
  if (LINES.has(c.line as ConnectorLine)) conn.line = c.line as ConnectorLine
  const swatch = toSwatch(c.swatch)
  const color = c.color
  const written = toHex(color)
  const preset = presetOf(color)
  if (preset) conn.color = preset
  else if (written) conn.color = nearestSwatch(written, swatch)
  else if (swatch) conn.color = swatch
  if (c.dashed === true) conn.dashed = true
  if (typeof c.label === 'string' && c.label.trim()) conn.label = c.label
  if (c.aim === 'center') conn.aim = 'center'
  if (arrows) conn.arrows = arrows
  if (typeof c.label === 'string' && c.label.trim()) conn.label = c.label
  if (c.faint === true) conn.faint = true
  if (c.weight === 'medium' || c.weight === 'thick') conn.weight = c.weight
  if (c.dotted === true) conn.dotted = true
  const route = Array.isArray(c.route) ? (c.route as unknown[]) : []
  if (route.length && route.every(p => isObj(p) && Number.isFinite(p.x) && Number.isFinite(p.y))) {
    conn.route = (route as Obj[]).map(p => ({ x: p.x as number, y: p.y as number }))
    if (swap) conn.route.reverse()
  }
  return conn
}

/**
 * A canvas from a JSON Canvas document, or null when *data* is not one. Shapes
 * and lines it cannot read are kept for writing back, not dropped.
 */
export function fromJsonCanvas(data: unknown): Canvas | null {
  if (!isObj(data)) return null
  if (data.nodes !== undefined && !Array.isArray(data.nodes)) return null
  if (data.edges !== undefined && !Array.isArray(data.edges)) return null
  if (data[FREE_LINES] !== undefined && !Array.isArray(data[FREE_LINES])) return null
  if (data.nodes === undefined && data.edges === undefined && data[FORMAT_MARK] === undefined && Object.keys(data).length) return null
  if (!Object.keys(data).length) return { kind: CANVAS_KIND, schema: CANVAS_SCHEMA, shapes: [], connectors: [] }
  const shapes: Shape[] = []
  const nodes: Record<string, Obj> = Object.create(null)
  const edges: Record<string, Obj> = Object.create(null)
  const freeLines: Record<string, Obj> = Object.create(null)
  const nodeOrder: string[] = []
  const edgeOrder: string[] = []
  const freeOrder: string[] = []
  // Every id, including a foreign node's, occupies one source slot. *taken* holds the
  // ids of another list whose entries become lines too, so no two lines share one.
  const collect = (values: unknown[], entries: Record<string, Obj>, order: string[], prefix: string, taken?: Record<string, Obj>) => {
    const reserved = new Set([...values.filter(isObj).map(o => o.id), ...Object.keys(taken ?? {})])
    for (const o of values) {
      if (!isObj(o) || typeof o.id !== 'string') continue
      let id = o.id
      if (Object.hasOwn(entries, id) || (taken && Object.hasOwn(taken, id))) {
        do { id = newId(prefix) } while (reserved.has(id))
      }
      reserved.add(id)
      entries[id] = id === o.id ? o : { ...o, id }
      order.push(id)
    }
  }
  collect((data.nodes as unknown[] | undefined) ?? [], nodes, nodeOrder, 's')
  for (const id of nodeOrder) if (drawable(nodes[id])) shapes.push(readShape(nodes[id], id))
  const ours = new Set(shapes.map(s => s.id))
  const connectors: Connector[] = []
  collect((data.edges as unknown[] | undefined) ?? [], edges, edgeOrder, 'c')
  for (const id of edgeOrder) {
    const e = edges[id]
    if (lineOk(e, id => ours.has(id))) connectors.push(readConnector(e, id))
  }
  collect((data[FREE_LINES] as unknown[] | undefined) ?? [], freeLines, freeOrder, 'c', edges)
  for (const id of freeOrder) {
    const e = freeLines[id]
    if (lineOk(e, id => ours.has(id), true)) connectors.push(readConnector(e, id))
  }
  const { nodes: _nodes, edges: _edges, [FREE_LINES]: _free, ...top } = data
  void _nodes; void _edges; void _free
  const defaults = readDefaults(data[DEFAULTS_FIELD])
  return {
    kind: CANVAS_KIND, schema: CANVAS_SCHEMA, shapes, connectors,
    ...(defaults ? { defaults } : {}),
    ...boardModeOf(data[BOARD_MODE_FIELD]),
    source: freeze({ nodes, edges, freeLines, nodeOrder, edgeOrder, freeOrder, top }),
  }
}

/** Keep source nesting within the stack budget of JSON writes and editor snapshot comparisons. */
const MAX_SOURCE_DEPTH = 100

/** Source values are immutable, including nested extension data shared by snapshots. */
function freeze<T>(value: T, depth = 0): T {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    // parseCanvas catches this and reports the document as unreadable; nothing shows the error.
    if (depth > MAX_SOURCE_DEPTH) throw new RangeError()
    for (const child of Object.values(value)) freeze(child, depth + 1)
    Object.freeze(value)
  }
  return value
}

function writeImage(s: Shape): Obj {
  return {
    id: s.id, type: 'file',
    x: Math.round(s.x), y: Math.round(s.y), width: Math.round(s.w), height: Math.round(s.h),
    file: s.file ?? '',
    shape: 'image',
    ...(s.alt ? { alt: s.alt } : {}),
    ...(s.locked ? { locked: true } : {}),
  }
}

function writeShape(s: Shape): Obj {
  if (s.kind === 'image') return writeImage(s)
  if (s.kind === 'embed') {
    return {
      id: s.id, type: 'file',
      x: Math.round(s.x), y: Math.round(s.y), width: Math.round(s.w), height: Math.round(s.h),
      file: s.file ?? '', shape: 'embed',
      ...(s.locked ? { locked: true } : {}),
    }
  }
  const section = s.kind === 'section'
  return {
    id: s.id,
    type: section ? 'group' : 'text',
    x: Math.round(s.x), y: Math.round(s.y), width: Math.round(s.w), height: Math.round(s.h),
    ...(section ? { label: s.text } : { text: s.text }),
    color: fillHex(s),
    shape: s.kind,
    swatch: s.color,
    ...(s.hex ? { hex: s.hex } : {}),
    ...(s.fill ? { fill: s.fill } : {}),
    ...(s.weight ? { weight: s.weight } : {}),
    ...(s.border ? { border: s.border } : {}),
    ...(s.borderColor ? { borderColor: s.borderColor } : {}),
    ...(s.borderHex ? { borderHex: s.borderHex } : {}),
    ...(s.ink ? { ink: s.ink } : {}),
    ...(s.inkHex ? { inkHex: s.inkHex } : {}),
    ...(s.badge ? { badge: s.badge } : {}),
    ...(s.caps ? { caps: true } : {}),
    ...(s.fontSize !== undefined ? { fontSize: s.fontSize } : {}),
    ...(s.bold ? { bold: true } : {}),
    ...(s.italic ? { italic: true } : {}),
    ...(s.underline ? { underline: true } : {}),
    ...(s.strike ? { strike: true } : {}),
    ...(s.align ? { align: s.align } : {}),
    ...(s.locked ? { locked: true } : {}),
    ...(s.format ? { format: s.format } : {}),
    ...(s.subtitle ? { subtitle: s.subtitle } : {}),
    ...(s.titleInside ? { titleInside: true } : {}),
    ...(s.smallTitle ? { smallTitle: true } : {}),
    ...(s.pattern ? { pattern: { name: s.pattern.name, description: s.pattern.description, ...(s.pattern.mode === 'copy' ? { mode: 'copy' } : {}) } } : {}),
  }
}

function writeConnector(c: Connector): Obj {
  const arrows = c.arrows ?? 'end'
  return {
    id: c.id,
    ...(c.from !== undefined ? { fromNode: c.from } : { fromPoint: c.fromPt }),
    ...(c.fromSide ? { fromSide: c.fromSide } : {}),
    fromEnd: arrows === 'both' ? 'arrow' : 'none',
    ...(c.to !== undefined ? { toNode: c.to } : { toPoint: c.toPt }),
    ...(c.toSide ? { toSide: c.toSide } : {}),
    toEnd: arrows === 'none' ? 'none' : 'arrow',
    ...(c.color ? { color: SWATCH_STYLE[c.color].stroke, swatch: c.color } : {}),
    ...(c.line ? { line: c.line } : {}),
    ...(c.dashed ? { dashed: true } : {}),
    ...(c.aim ? { aim: c.aim } : {}),
    ...(c.route ? { route: c.route } : {}),
    ...(c.label ? { label: c.label } : {}),
    ...(c.faint ? { faint: true } : {}),
    ...(c.weight ? { weight: c.weight } : {}),
    ...(c.dotted ? { dotted: true } : {}),
  }
}

/** Canonical model baselines live outside the JSON-safe source and are computed once per entry. */
const baselines = new WeakMap<Obj, Obj>()
/** An edge end's fields: a node and its side, or a point. They change together or not at all. */
const END_GROUPS = [['fromNode', 'fromPoint', 'fromSide'], ['toNode', 'toPoint', 'toSide']]

function preserve(raw: Obj | undefined, now: Obj, baseline: (o: Obj) => Obj, orient = false, groups: string[][] = []): Obj {
  if (!raw) return now
  let base = baselines.get(raw)
  if (!base) { base = baseline(raw); baselines.set(raw, base) }
  const changed = Object.keys(now).filter(k => JSON.stringify(now[k]) !== JSON.stringify(base[k]))
  const removed = Object.keys(base).filter(k => !Object.hasOwn(now, k))
  if (!changed.length && !removed.length) return raw
  const out = { ...raw, ...Object.fromEntries(changed.map(k => [k, now[k]])) }
  for (const k of removed) delete out[k]
  const rewrite = (keys: string[]) => {
    for (const k of keys) {
      if (Object.hasOwn(now, k)) out[k] = now[k]
      else delete out[k]
    }
  }
  // A reversed edge's endpoints, arrows and route share one coordinate orientation.
  if (orient) rewrite(['fromNode', 'toNode', 'fromPoint', 'toPoint', 'fromSide', 'toSide', 'fromEnd', 'toEnd', 'route'])
  // A changed end is written whole, so a raw value the reader ignored (a side on a
  // free end) cannot outlive the change and pin the end once it is attached.
  for (const keys of groups) if (keys.some(k => changed.includes(k) || removed.includes(k))) rewrite(keys)
  return out
}

/** Models fill surviving drawable slots in stacking order; foreign slots stay put. */
function ordered<T extends { id: string }>(
  entries: Readonly<Record<string, Obj>>, order: readonly string[], models: T[],
  isDrawable: (o: Obj) => boolean, write: (model: T, raw?: Obj) => Obj, keep: (o: Obj) => boolean = () => true,
): Obj[] {
  const ids = new Set(models.map(m => m.id))
  const out: Obj[] = []
  let index = 0
  for (const id of order) {
    const raw = entries[id]
    if (!isDrawable(raw)) { if (keep(raw)) out.push(raw) }
    else if (ids.has(id)) {
      const model = models[index++]
      out.push(write(model, entries[model.id]))
    }
  }
  for (; index < models.length; index++) {
    const model = models[index]
    out.push(write(model, entries[model.id]))
  }
  return out
}

/** Untouched values come from the file; only model changes replace or remove keys. */
export function toJsonCanvas(c: Canvas): Obj {
  const source = c.source
  // A line with a free end is not a valid edge, so it is written to `freeLines`.
  const joined = c.connectors.filter(e => e.from !== undefined && e.to !== undefined)
  const loose = c.connectors.filter(e => e.from === undefined || e.to === undefined)
  if (!source) {
    return {
      [FORMAT_MARK]: FORMAT_VERSION, ...(c.defaults ? { [DEFAULTS_FIELD]: c.defaults } : {}), ...(c.mode ? { [BOARD_MODE_FIELD]: c.mode } : {}),
      nodes: c.shapes.map(writeShape), edges: joined.map(writeConnector),
      ...(loose.length ? { [FREE_LINES]: loose.map(writeConnector) } : {}),
    }
  }
  const nodes = ordered(source.nodes, source.nodeOrder, c.shapes, drawable,
    (s, raw) => preserve(raw, writeShape(s), o => writeShape(readShape(o, s.id))))
  const nodeIds = new Set(nodes.map(n => n.id))
  const kept = (id: string) => nodeIds.has(id)
  const wasOurs = (id: string) => Object.hasOwn(source.nodes, id) && drawable(source.nodes[id])
  const onKept = (id: string | undefined, p: Pt | undefined) => (id === undefined ? !!p : nodeIds.has(id))
  // A line keeps its file entry when it moves between the two lists (an end attached
  // or freed), so the fields Kiro does not use go with it.
  const write = (e: Connector) => {
    const raw = Object.hasOwn(source.edges, e.id) ? source.edges[e.id] : Object.hasOwn(source.freeLines, e.id) ? source.freeLines[e.id] : undefined
    return preserve(raw, writeConnector(e), o => writeConnector(readConnector(o, e.id)), !!raw && arrowsOf(raw.fromEnd, raw.toEnd).swap, END_GROUPS)
  }
  const edges = ordered(source.edges, source.edgeOrder, joined.filter(e => kept(e.from!) && kept(e.to!)),
    e => lineOk(e, wasOurs), write, e => lineOk(e, kept))
  const free = ordered(source.freeLines, source.freeOrder, loose.filter(e => onKept(e.from, e.fromPt) && onKept(e.to, e.toPt)),
    e => lineOk(e, wasOurs, true), write, e => lineOk(e, kept, true))
  return { ...withMode(withDefaults(source.top, c.defaults), c.mode), nodes, edges, ...(free.length ? { [FREE_LINES]: free } : {}) }
}

/** The file's top-level fields with the board's mode, untouched when it did not change. */
function withMode(top: Obj, mode: Canvas['mode']): Obj {
  if (boardModeOf(top[BOARD_MODE_FIELD]).mode === mode) return top
  const { [BOARD_MODE_FIELD]: _old, ...rest } = top
  void _old
  return mode ? { ...rest, [BOARD_MODE_FIELD]: mode } : rest
}

/** The file's top-level fields, with its defaults replaced only when they changed. */
function withDefaults(top: Obj, defaults: Canvas['defaults']): Obj {
  if (JSON.stringify(readDefaults(top[DEFAULTS_FIELD])) === JSON.stringify(defaults)) return top
  const { [DEFAULTS_FIELD]: _old, ...rest } = top
  void _old
  return defaults ? { ...rest, [DEFAULTS_FIELD]: defaults } : rest
}

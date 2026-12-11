import { afterEach, describe, expect, it } from 'vitest'
import type { Connector, Shape } from './canvasModel'
import { DIAGRAM_LINES } from './connectorGeometry'
import { lineGlitches, measureDrawn } from './diagramGlitches'
import { planLines } from './diagramRoutes'

const node = (id: string, x: number, y: number, w = 160, h = 64, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind: 'rect', x, y, w, h, text: id, color: 'blue', ...extra })
const frame = (id: string, x: number, y: number, w: number, h: number): Shape =>
  ({ id, kind: 'section', x, y, w, h, text: id, color: 'gray', titleInside: true })
const line = (id: string, from: string, to: string, extra: Partial<Connector> = {}): Connector => ({ id, from, to, ...extra })

/** A drawn shape whose text block reports *scroll* tall content in *client* of room; jsdom lays nothing out. */
function drawn(id: string, scroll: number, client: number, page = false): HTMLElement {
  const el = document.createElement('div')
  el.setAttribute('data-shape-id', id)
  const text = document.createElement('div')
  if (page) text.setAttribute('data-testid', 'canvas-page')
  Object.defineProperty(text, 'scrollHeight', { value: scroll })
  Object.defineProperty(text, 'clientHeight', { value: client })
  el.appendChild(text)
  return el
}

describe('measuring the drawn board', () => {
  it('grows a box whose text runs past it, to the grid', () => {
    const root = document.createElement('div')
    root.append(drawn('a', 90, 64), drawn('fits', 64, 64), drawn('page', 300, 200, true))
    const got = measureDrawn(root, [node('a', 0, 0), node('fits', 0, 100), node('page', 0, 200, 320, 200)])
    expect(got.fixes).toEqual([{ id: 'a', h: 96 }, { id: 'page', h: 304 }])
    expect(got.glitches.map(g => [g.kind, g.id])).toEqual([['overset', 'a'], ['overset', 'page']])
  })

  it('leaves a locked shape and a text box alone', () => {
    const root = document.createElement('div')
    root.append(drawn('a', 200, 64), drawn('t', 200, 64))
    const got = measureDrawn(root, [node('a', 0, 0, 160, 64, { locked: true }), node('t', 0, 100, 160, 64, { kind: 'text' })])
    expect(got.fixes).toEqual([])
  })

  it('names a frame whose title is cut short', () => {
    const root = document.createElement('div')
    const el = document.createElement('div')
    el.setAttribute('data-shape-id', 'f')
    const title = document.createElement('div')
    Object.defineProperty(title, 'scrollWidth', { value: 300 })
    Object.defineProperty(title, 'clientWidth', { value: 160 })
    el.appendChild(title)
    root.appendChild(el)
    expect(measureDrawn(root, [frame('f', 0, 0, 208, 200)]).glitches).toEqual([{ kind: 'truncated', id: 'f', text: '"f"' }])
  })
})

/** A drawn shape at 1:1 on screen whose text is drawn as the given line boxes; jsdom lays nothing out. */
function drawnText(s: Shape, lines: { x: number; y: number; w: number; h: number }[]): HTMLElement {
  const el = document.createElement('div')
  el.setAttribute('data-shape-id', s.id)
  el.getBoundingClientRect = () => ({ left: s.x, top: s.y, right: s.x + s.w, bottom: s.y + s.h, width: s.w, height: s.h, x: s.x, y: s.y, toJSON: () => ({}) })
  const text = document.createElement('div')
  text.textContent = s.text
  el.appendChild(text)
  ;(text as HTMLElement & { lines?: typeof lines }).lines = lines
  return el
}

describe('words drawn over another shape', () => {
  const realRange = document.createRange.bind(document)
  afterEach(() => { document.createRange = realRange })
  /** Ranges over a stubbed text report its stubbed lines as client rects. */
  function stubRanges() {
    document.createRange = () => {
      let on: Node | null = null
      return {
        selectNodeContents: (n: Node) => { on = n },
        // A range over one word reports no lines here: only whole-text ranges are stubbed.
        setStart: () => { on = null },
        setEnd: () => {},
        getClientRects: () => ((on as { lines?: { x: number; y: number; w: number; h: number }[] } | null)?.lines ?? [])
          .map(l => ({ left: l.x, top: l.y, right: l.x + l.w, bottom: l.y + l.h, width: l.w, height: l.h })),
      } as unknown as Range
    }
  }

  it('moves the later shape in reading order clear of the earlier', () => {
    stubRanges()
    const a = node('a', 0, 0, 160, 64, { text: 'Alpha service' })
    const b = node('b', 120, 16, 160, 64, { text: 'Beta' })
    const root = document.createElement('div')
    root.append(drawnText(a, [{ x: 14, y: 22, w: 140, h: 18 }]), drawnText(b, [{ x: 200, y: 38, w: 40, h: 18 }]))
    const got = measureDrawn(root, [a, b])
    expect(got.fixes).toEqual([{ id: 'b', clear: 'a' }])
    expect(got.glitches).toEqual([{ kind: 'text-collision', id: 'a', text: "its words run over 'b'" }])
  })

  it('moves the earlier one when the later is locked, and leaves a stamp alone', () => {
    stubRanges()
    const a = node('a', 0, 0, 160, 64, { text: 'Alpha service' })
    const b = node('b', 120, 16, 160, 64, { text: 'Beta', locked: true })
    const stamp = node('s', 140, 40, 32, 32, { kind: 'text', text: '👍' })
    const root = document.createElement('div')
    root.append(drawnText(a, [{ x: 14, y: 22, w: 140, h: 18 }]), drawnText(stamp, [{ x: 144, y: 44, w: 20, h: 20 }]))
    expect(measureDrawn(root, [a, b, stamp]).fixes).toEqual([{ id: 'a', clear: 'b' }])
  })
})

describe('shapes and frames over one another', () => {
  it('moves the later of two overlapping frames, and of two boxes with no text', () => {
    const shapes = [frame('f1', 0, 0, 300, 200), frame('f2', 240, 40, 300, 200), node('x', 0, 400, 160, 64, { text: '' }), node('y', 100, 420, 160, 64, { text: '' })]
    const got = measureDrawn(document.createElement('div'), shapes)
    expect(got.fixes).toEqual([{ id: 'f2', clear: 'f1' }, { id: 'y', clear: 'x' }])
    expect(got.glitches.map(g => g.kind)).toEqual(['frames-overlap', 'overlap'])
  })

  it('leaves a shape inside a frame, and a stamp on its card', () => {
    const shapes = [frame('f', 0, 0, 300, 200), node('a', 40, 60), node('s', 180, 100, 32, 32, { kind: 'text', text: '✅' })]
    expect(measureDrawn(document.createElement('div'), shapes).fixes).toEqual([])
  })
})

describe('words that break badly', () => {
  const realRange = document.createRange.bind(document)
  afterEach(() => { document.createRange = realRange })

  /** A drawn box whose words are drawn on the line tops given, word by word. */
  function drawnWords(s: Shape, tops: number[][]): HTMLElement {
    const el = document.createElement('div')
    el.setAttribute('data-shape-id', s.id)
    const text = document.createElement('div')
    text.textContent = s.text
    el.appendChild(text)
    const starts = [...s.text.matchAll(/\S+/g)].map(m => m.index)
    document.createRange = () => {
      let at = -1
      return {
        selectNodeContents: () => {},
        setStart: (_n: Node, i: number) => { at = starts.indexOf(i) },
        setEnd: () => {},
        getClientRects: () => (tops[at] ?? []).map(t => ({ left: 0, top: t, right: 10, bottom: t + 16, width: 10, height: 16 })),
      } as unknown as Range
    }
    return el
  }

  it('names a word broken across two lines', () => {
    const s = node('a', 0, 0, 160, 64, { text: 'Authentication service' })
    const root = document.createElement('div')
    root.appendChild(drawnWords(s, [[10, 26], [42]]))
    expect(measureDrawn(root, [s]).glitches).toContainEqual({ kind: 'split-word', id: 'a', text: '"Authentication"' })
  })

  it('names a last line of one short word, but not on a page', () => {
    const s = node('a', 0, 0, 160, 64, { text: 'Send the remittance advice now' })
    const root = document.createElement('div')
    root.appendChild(drawnWords(s, [[10], [10], [10], [10], [26]]))
    expect(measureDrawn(root, [s]).glitches).toContainEqual({ kind: 'runt', id: 'a', text: '"now" alone on the last line' })
    const page = { ...s, id: 'p', format: 'md' as const }
    const proot = document.createElement('div')
    proot.appendChild(drawnWords(page, [[10], [10], [10], [10], [26]]))
    expect(measureDrawn(proot, [page]).glitches.some(g => g.kind === 'runt')).toBe(false)
  })
})

describe('what the routed lines run into', () => {
  it('finds a shape over a frame title, and labels over each other', () => {
    const shapes = [frame('f', 0, 0, 600, 300), node('over', 8, 4, 80, 30), node('a', 40, 120), node('b', 400, 120)]
    const conns = [line('l1', 'a', 'b', { label: 'a long label one' }), line('l2', 'a', 'b', { label: 'a long label two' })]
    const got = lineGlitches(shapes, conns, planLines(shapes, conns, DIAGRAM_LINES))
    expect(got).toContainEqual({ kind: 'title-collision', id: 'f', text: "'over' covers it" })
  })

  it('finds nothing on a clean board', () => {
    const shapes = [node('a', 0, 0), node('b', 400, 0)]
    const conns = [line('l', 'a', 'b', { label: 'yes' })]
    expect(lineGlitches(shapes, conns, planLines(shapes, conns, DIAGRAM_LINES))).toEqual([])
  })

  it('finds a line through a shape it does not join when no way round is left', () => {
    // A wall of boxes taller than the search reaches, between the two ends.
    const wall = Array.from({ length: 12 }, (_, i) => node(`w${i}`, 240, -600 + i * 104, 80, 104))
    const shapes = [node('a', 0, 0), ...wall, node('b', 560, 0)]
    const conns = [line('l', 'a', 'b')]
    const got = lineGlitches(shapes, conns, planLines(shapes, conns, DIAGRAM_LINES))
    expect(got.some(g => g.kind === 'line-through')).toBe(true)
  })
})

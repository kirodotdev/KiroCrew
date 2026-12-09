/**
 * The canvas artifact's editor: its data (parse, connector geometry, edits) and
 * the editor driven through real pointer and key events.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor, { noteTilt } from '../components/canvas/CanvasEditor'
import {
  boundsOf, emptyCanvas, labelScale, LIGHT_SWATCHES, nestedSections, newId, parseCanvas, pointBounds, sectionMembers, serializeCanvas, shapeAt, STRONG_SWATCHES, wheelPanStep, wheelZoomFactor,
  type Canvas, type Shape,
} from '../components/canvas/canvasModel'
import { fitDash, ovalDash } from '../components/canvas/dashFit'
import { darker, hexToHsv, hsvToHex, inkOn, luminance, toHex } from '../components/canvas/colorMath'
import { shapeLook } from '../components/canvas/shapeLook'
import { swatchName } from '../components/canvas/swatchNames'
import { clipForCanvas, copyShapes, pasteClip, restack } from '../components/canvas/canvasEditing'
import { STICKER_EDGE, STICKER_EDGE_W } from '../components/canvas/canvasPaint'
import { connectorRoute, connectorSides, movedSegment, segmentDrag } from '../components/canvas/connectorGeometry'

const sticky = (id: string, x: number, y: number, text = ''): Shape => ({ id, kind: 'sticky', x, y, w: 200, h: 200, text, color: 'yellow' })
/** A canvas document read back, failing the test when it is not one. */
const reread = (raw: string): Canvas => {
  const p = parseCanvas(raw)
  if (!p.ok) throw new Error('not a canvas')
  return p.canvas
}

/** One step from the zoom menu: open it from its trigger, then pick the item. */
function zoomStep(label: string) {
  act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-zoom-menu'), { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  act(() => { fireEvent.click(screen.getByRole('menuitem', { name: label })) })
}

describe('canvas model', () => {
  it('ids never repeat, even made by the thousand in one go as a paste does', () => {
    const ids = new Set(Array.from({ length: 200_000 }, () => newId()))
    expect(ids.size).toBe(200_000)
    // A paste of thousands of shapes, in one synchronous loop.
    const many: Canvas = { ...emptyCanvas(), shapes: Array.from({ length: 5_000 }, (_, i) => sticky(`p${i}`, i, 0)) }
    const { canvas: pasted, ids: fresh } = pasteClip(emptyCanvas(), copyShapes(many, new Set(many.shapes.map(s => s.id)))!)
    expect(new Set(fresh).size).toBe(5_000)
    expect(new Set(pasted.shapes.map(s => s.id)).size).toBe(5_000)
  })

  it('a clip pasted into another canvas leaves out its pictures and their connectors', () => {
    const pic: Shape = { id: 'p', kind: 'image', x: 0, y: 0, w: 100, h: 100, text: '', color: 'white', file: 'assets/x.png' }
    const b: Canvas = {
      ...emptyCanvas(), shapes: [pic, sticky('a', 200, 0), sticky('b', 500, 0)],
      connectors: [{ id: 'pa', from: 'p', to: 'a' }, { id: 'ab', from: 'a', to: 'b' }],
    }
    const clip = copyShapes(b, new Set(['p', 'a', 'b']))!
    expect(clipForCanvas(clip, 'one', 'one')).toBe(clip)
    expect(clipForCanvas(clip, 'one', undefined)).toBe(clip)
    const other = clipForCanvas(clip, 'one', 'two')!
    expect(other.shapes.map(s => s.id)).toEqual(['a', 'b'])
    expect(other.connectors.map(c => c.id)).toEqual(['ab'])
    expect(clipForCanvas(copyShapes(b, new Set(['p']))!, 'one', 'two')).toBeNull()
    expect(clipForCanvas(copyShapes(b, new Set(['a']))!, undefined, 'two')!.shapes.map(s => s.id)).toEqual(['a'])
  })

  it('a file that repeats an id keeps both shapes, under different ids', () => {
    const raw = serializeCanvas({ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('a', 300, 0)], connectors: [{ id: 'c', from: 'a', to: 'a' }, { id: 'c', from: 'a', to: 'a' }] })
    const back = reread(raw)
    expect(back.shapes).toHaveLength(2)
    expect(new Set(back.shapes.map(s => s.id)).size).toBe(2)
    expect(new Set(back.connectors.map(c => c.id)).size).toBe(2)
  })

  it('round-trips through its file, and drops what it cannot read', () => {
    const b: Canvas = { ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')], connectors: [{ id: 'c', from: 'a', to: 'gone' }] }
    const back = reread(serializeCanvas(b))
    expect(back.shapes).toEqual(b.shapes)
    expect(back.connectors).toEqual([])
    // A node with no id is dropped, and one of a type it cannot draw is kept but not
    // drawn; the rest of the canvas is read.
    const doc = JSON.parse(serializeCanvas(b))
    const odd = JSON.stringify({ ...doc, nodes: [...doc.nodes, { id: 'x', type: 'hexagon' }, { type: 'text' }] })
    expect(reread(odd).shapes.map(s => s.id)).toEqual(['a'])
  })

  it('a connector joins the facing sides at their midpoints, and is an elbow unless told otherwise', () => {
    const r = connectorRoute(sticky('a', 0, 0), sticky('b', 400, 0), {})
    expect(r.a).toEqual({ x: 200, y: 100 })
    expect(r.b).toEqual({ x: 400, y: 100 })
    // Level shapes: the elbow has no corner left, it is one straight run.
    expect(r.points).toEqual([{ x: 200, y: 100 }, { x: 400, y: 100 }])
    expect(connectorSides(sticky('a', 0, 0), sticky('b', 0, 400))).toEqual(['bottom', 'top'])
  })

  it('the drawn line starts and stops clear of its shapes, further for an arrowhead, while the route\'s ends stay on the sides', () => {
    const a = sticky('a', 0, 0)
    const b = sticky('b', 400, 0)
    const arrow = connectorRoute(a, b, { line: 'straight' })
    // 12 clear of each sticker's edge, and 9 more where an arrowhead sits.
    expect(arrow.d).toBe('M212,100 L379,100')
    expect(arrow.b).toEqual({ x: 400, y: 100 })
    expect(connectorRoute(a, b, { line: 'straight', arrows: 'none' }).d).toBe('M212,100 L388,100')
    expect(connectorRoute(a, b, { line: 'straight', arrows: 'both' }).d).toBe('M221,100 L379,100')
    expect(connectorRoute(a, b, { line: 'curve' }).d).toMatch(/ 379,100$/)
  })

  it('a connector whose stored route collapses to one point still draws, rather than crashing the canvas', () => {
    // Touching shapes joined right-to-left, with the corner a file brought in.
    const a: Shape = { ...sticky('a', 0, 0), kind: 'rect' }
    const b: Shape = { ...sticky('b', 200, 0), kind: 'rect' }
    const r = connectorRoute(a, b, { fromSide: 'right', toSide: 'left', route: [{ x: 200, y: 100 }] })
    expect(r.d).toMatch(/^M/)
  })

  it('an elbow from a side to a side turns once, with a rounded corner', () => {
    const a: Shape = { ...sticky('a', 0, 0), w: 200, h: 100 }
    const b: Shape = { ...sticky('b', 400, 200), w: 200, h: 100 }
    const r = connectorRoute(a, b, { fromSide: 'right', toSide: 'top' })
    expect(r.points).toEqual([{ x: 200, y: 50 }, { x: 500, y: 50 }, { x: 500, y: 200 }])
    expect(r.d).toContain('Q500,50')
    // Back to back (a's left side to b's right side): it goes round, between them, never through.
    const back = connectorRoute(a, b, { fromSide: 'left', toSide: 'right' })
    expect(back.points).toEqual([
      { x: 0, y: 50 }, { x: -24, y: 50 }, { x: -24, y: 150 }, { x: 624, y: 150 }, { x: 624, y: 250 }, { x: 600, y: 250 },
    ])
    expect(connectorRoute(a, b, { line: 'straight' }).d).toMatch(/^M[\d.]+,[\d.]+ L[\d.]+,[\d.]+$/)
    expect(connectorRoute(a, b, { line: 'curve' }).d).toContain(' C')
  })

  it('an elbow between aligned shapes whose sides do not face goes round both, never through them', () => {
    const a: Shape = { ...sticky('a', 0, 0), kind: 'rect', w: 100, h: 100 }
    const b: Shape = { ...sticky('b', 200, 0), kind: 'rect', w: 100, h: 100 }
    // a's left to b's right, side by side at the same height: over the top of both.
    expect(connectorRoute(a, b, { fromSide: 'left', toSide: 'right' }).points).toEqual([
      { x: 0, y: 50 }, { x: -24, y: 50 }, { x: -24, y: -24 }, { x: 324, y: -24 }, { x: 324, y: 50 }, { x: 300, y: 50 },
    ])
    // Both on their right sides: out past b, then back into b's right side from outside.
    expect(connectorRoute(a, b, { fromSide: 'right', toSide: 'right' }).points).toEqual([
      { x: 100, y: 50 }, { x: 124, y: 50 }, { x: 124, y: -24 }, { x: 324, y: -24 }, { x: 324, y: 50 }, { x: 300, y: 50 },
    ])
    // Beside a taller shape that reaches higher, the detour takes the shorter way round: below.
    const tall: Shape = { ...b, y: -60, h: 160 }
    expect(connectorRoute(a, tall, { fromSide: 'left', toSide: 'right' }).points).toEqual([
      { x: 0, y: 50 }, { x: -24, y: 50 }, { x: -24, y: 124 }, { x: 324, y: 124 }, { x: 324, y: 20 }, { x: 300, y: 20 },
    ])
    // Stacked at the same x, top to bottom: round the side of both.
    const c: Shape = { ...a, y: 200 }
    expect(connectorRoute(a, c, { fromSide: 'top', toSide: 'bottom' }).points).toEqual([
      { x: 50, y: 0 }, { x: 50, y: -24 }, { x: -24, y: -24 }, { x: -24, y: 324 }, { x: 50, y: 324 }, { x: 50, y: 300 },
    ])
    // Not aligned: the route between them is unchanged.
    const far: Shape = { ...b, y: 200 }
    expect(connectorRoute(a, far, { fromSide: 'left', toSide: 'right' }).points).toEqual([
      { x: 0, y: 50 }, { x: -24, y: 50 }, { x: -24, y: 150 }, { x: 324, y: 150 }, { x: 324, y: 250 }, { x: 300, y: 250 },
    ])
    // A shaped route that doubles back keeps the turn, so its last leg still enters b from outside.
    const shaped = connectorRoute(a, b, { fromSide: 'left', toSide: 'right', route: [{ x: -24, y: 50 }, { x: 324, y: 50 }] })
    expect(shaped.points).toEqual([{ x: 0, y: 50 }, { x: -24, y: 50 }, { x: 324, y: 50 }, { x: 300, y: 50 }])
  })

  it('facing elbows keep their turns inside a narrow gap, including touching shapes', () => {
    const a: Shape = { ...sticky('a', 0, 0), kind: 'rect', w: 100, h: 100 }
    const b: Shape = { ...a, id: 'b', x: 112 }
    expect(connectorRoute(a, b, {}).points).toEqual([{ x: 100, y: 50 }, { x: 112, y: 50 }])

    const offset: Shape = { ...b, y: 40 }
    const turned = connectorRoute(a, offset, { fromSide: 'right', toSide: 'left' })
    expect(turned.points).toEqual([
      { x: 100, y: 50 }, { x: 106, y: 50 }, { x: 106, y: 90 }, { x: 112, y: 90 },
    ])
    for (const s of [a, offset]) {
      expect(turned.points.some(p => p.x > s.x && p.x < s.x + s.w && p.y > s.y && p.y < s.y + s.h)).toBe(false)
    }

    const stacked: Shape = { ...b, x: 0, y: 112 }
    expect(connectorRoute(a, stacked, {}).points).toEqual([{ x: 50, y: 100 }, { x: 50, y: 112 }])
    expect(connectorRoute(a, { ...b, x: 100 }, {}).d).toMatch(/^M/)

    const crossesInterior = (s: Shape, p: { x: number; y: number }, q: { x: number; y: number }) =>
      p.x === q.x
        ? p.x > s.x && p.x < s.x + s.w && Math.max(p.y, q.y) > s.y && Math.min(p.y, q.y) < s.y + s.h
        : p.y > s.y && p.y < s.y + s.h && Math.max(p.x, q.x) > s.x && Math.min(p.x, q.x) < s.x + s.w
    for (const [from, to, side] of [[a, b, 'right'], [b, a, 'left'], [a, stacked, 'bottom']] as const) {
      const route = connectorRoute(from, to, { fromSide: side, toSide: side })
      for (const s of [from, to]) {
        expect(route.points.some(p => p.x > s.x && p.x < s.x + s.w && p.y > s.y && p.y < s.y + s.h)).toBe(false)
        expect(route.points.some((p, i) => i > 0 && crossesInterior(s, route.points[i - 1], p))).toBe(false)
      }
    }
    // A point being dragged has no interior across the ray, so it never limits the stub.
    expect(connectorRoute(a, { ...b, y: 50, w: 0, h: 0 }, { fromSide: 'right', toSide: 'right' }).points).toEqual([
      { x: 100, y: 50 }, { x: 136, y: 50 }, { x: 112, y: 50 },
    ])

    // At and above two full stubs, facing ends keep their existing route.
    for (const x of [148, 200]) {
      expect(connectorRoute(a, { ...offset, x }, { fromSide: 'right', toSide: 'left' }).points).toEqual([
        { x: 100, y: 50 }, { x: (100 + x) / 2, y: 50 }, { x: (100 + x) / 2, y: 90 }, { x, y: 90 },
      ])
    }
  })

  it('an elbow corner beside a small touching shape eases instead of curving into it', () => {
    // The last leg runs along tiny's bottom edge, so the corner before it is eased.
    const tiny: Shape = { ...sticky('a', 0, 0), kind: 'rect', w: 24, h: 24 }
    const touching: Shape = { ...tiny, id: 't', x: -24, y: 12 }
    const { d } = connectorRoute(tiny, touching, { fromSide: 'top', toSide: 'right' })
    const num = '(-?[\\d.]+)'
    const bends = [...d.matchAll(new RegExp(`L${num},${num} Q${num},${num} ${num},${num}`, 'g'))].map(m => m.slice(1).map(Number))
    expect(bends.length).toBeGreaterThan(0)
    const inside = (p: { x: number; y: number }, s: Shape) => p.x > s.x && p.x < s.x + s.w && p.y > s.y && p.y < s.y + s.h
    for (const [sx, sy, px, py, ex, ey] of bends) {
      for (const t of [0.25, 0.5, 0.75]) {
        const u = 1 - t
        const m = { x: u * u * sx + 2 * u * t * px + t * t * ex, y: u * u * sy + 2 * u * t * py + t * t * ey }
        expect(inside(m, tiny) || inside(m, touching)).toBe(false)
      }
    }
    // Moved clear of tiny's edge, the same route keeps every corner rounded as before.
    expect(connectorRoute(tiny, { ...touching, y: 40 }, { fromSide: 'top', toSide: 'right' }).d).toBe(
      'M12,-12 L12,-18 Q12,-24 18,-24 L18,-24 Q24,-24 24,-18 L24,46 Q24,52 18,52 L12,52',
    )
    // A corner already inside an overlapping shape keeps its rounding too.
    const over: Shape = { ...tiny, id: 'o', x: -58, y: -26, w: 60, h: 40 }
    expect(connectorRoute(tiny, over, { fromSide: 'left', toSide: 'top' }).d).toBe(
      'M-12,12 L-18,12 Q-24,12 -24,6 L-24,-48 Q-24,-50 -26,-50 L-26,-50 Q-28,-50 -28,-48 L-28,-38',
    )
  })

  it('dragging an elbow segment reshapes it; an end segment keeps a stub on its shape and adds a jog', () => {
    const a: Shape = { ...sticky('a', 0, 0), w: 200, h: 100 }
    const b: Shape = { ...sticky('b', 400, 200), w: 200, h: 100 }
    const r = connectorRoute(a, b, { fromSide: 'right', toSide: 'top' })
    // The first segment touches a: a 24px stub stays, the segment past it moves down to 120.
    const first = segmentDrag(r.points, 0, ...r.sides)
    expect(first.axis).toBe('y')
    const route = movedSegment(first, 120)
    const shaped = connectorRoute(a, b, { fromSide: 'right', toSide: 'top', route })
    expect(shaped.points).toEqual([{ x: 200, y: 50 }, { x: 224, y: 50 }, { x: 224, y: 120 }, { x: 500, y: 120 }, { x: 500, y: 200 }])
    // After b moves, the shaped route still meets it squarely.
    const moved = connectorRoute(a, { ...b, x: 460 }, { fromSide: 'right', toSide: 'top', route })
    expect(moved.points[moved.points.length - 2]).toEqual({ x: 560, y: 120 })
    // A middle segment just slides.
    const back = connectorRoute(a, b, { fromSide: 'left', toSide: 'right' })
    const mid = segmentDrag(back.points, 2, ...back.sides)
    expect(movedSegment(mid, 400)).toEqual([{ x: -24, y: 50 }, { x: -24, y: 400 }, { x: 624, y: 400 }, { x: 624, y: 250 }])
  })

  it('keeps a connector\'s sides and style through its file, and drops values it does not know', () => {
    const b: Canvas = {
      ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)],
      connectors: [{ id: 'c', from: 'a', to: 'b', fromSide: 'right', toSide: 'top', line: 'curve', color: 'green', dashed: true, arrows: 'both' }],
    }
    expect(reread(serializeCanvas(b)).connectors).toEqual(b.connectors)
    const odd = JSON.stringify({ ...JSON.parse(serializeCanvas(b)), edges: [{ id: 'c', fromNode: 'a', toNode: 'b', fromSide: 'middle', line: 'zigzag', color: 'neon', toEnd: 'sideways' }] })
    expect(reread(odd).connectors).toEqual([{ id: 'c', from: 'a', to: 'b' }])
  })

  it('reads an empty document as an empty canvas, and refuses one that is not a canvas', () => {
    expect(parseCanvas('')).toEqual({ ok: true, canvas: emptyCanvas() })
    expect(parseCanvas('not json').ok).toBe(false)
    expect(parseCanvas('[]').ok).toBe(false)
    expect(parseCanvas(JSON.stringify({ kind: 'kirocrew-board', shapes: [] })).ok).toBe(false)
    expect(parseCanvas(JSON.stringify({ nodes: {} })).ok).toBe(false)
    expect(parseCanvas('{}')).toEqual({ ok: true, canvas: emptyCanvas() })
    expect(JSON.parse(serializeCanvas(emptyCanvas()))).toEqual({ kirocanvas: 1, nodes: [], edges: [] })
  })

  it('a section is picked by its title tab, so a press on its body reaches the canvas', () => {
    const sec: Shape = { id: 'sec', kind: 'section', x: 0, y: 0, w: 400, h: 400, text: 'To do', color: 'smoke' }
    const card = sticky('a', 40, 40)
    const shapes = [sec, card]
    expect(shapeAt(shapes, { x: 10, y: -10 })?.id).toBe('sec')
    expect(shapeAt(shapes, { x: 4, y: 396 })).toBeNull()
    expect(shapeAt(shapes, { x: 45, y: 45 })?.id).toBe('a')
    expect(sectionMembers(shapes, sec).map(s => s.id)).toEqual(['a'])
  })
})

describe('the canvas', () => {
  function Harness({ initial, ...rest }: { initial: Canvas } & Partial<React.ComponentProps<typeof CanvasEditor>>) {
    const [board, setBoard] = useState(initial)
    ;(Harness as unknown as { last: Canvas }).last = board
    return (
      <div style={{ width: 1200, height: 800 }}>
        <CanvasEditor canvas={board} onChange={setBoard} {...rest} />
      </div>
    )
  }
  const latest = () => (Harness as unknown as { last: Canvas }).last
  const canvas = () => screen.getByTestId('canvas-editor')
  /** World = screen minus the starting view offset (120, 100) at zoom 1. */
  const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })
  const press = (x: number, y: number, extra = {}) => act(() => { fireEvent.pointerDown(canvas(), { ...at(x, y), ...extra }) })
  const moveTo = (x: number, y: number, extra = {}) => act(() => { fireEvent.pointerMove(window, { ...at(x, y), ...extra }) })
  const release = (x: number, y: number) => act(() => { fireEvent.pointerUp(window, at(x, y)) })

  it('every shape is its own stacking context, so its text never shows through a shape above it', () => {
    const a: Shape = { ...sticky('a', 0, 0, 'under'), kind: 'rect' }
    const b: Shape = { ...sticky('b', 100, 100, 'over'), kind: 'rect' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b] }} />)
    for (const el of screen.getAllByTestId('canvas-shape')) expect(el.style.isolation).toBe('isolate')
  })

  it('Space released outside the canvas does not leave the next drawing gesture in pan mode', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-rect'))
    fireEvent.keyDown(canvas(), { key: ' ' })
    expect(canvas().style.cursor).toBe('grab')
    fireEvent.blur(canvas(), { relatedTarget: document.body })
    fireEvent.keyUp(document.body, { key: ' ' })
    press(100, 100)
    moveTo(190, 150)
    release(190, 150)
    expect(latest().shapes).toEqual([expect.objectContaining({ kind: 'rect', x: 96, y: 96, w: 96, h: 60 })])
  })

  it('a desktop split canvas keeps the dock capped and scrollable, with zoom off its row', () => {
    render(<Harness initial={emptyCanvas()} />)
    const dock = screen.getByTestId('canvas-dock').className.split(' ')
    expect(dock).toContain('max-w-[calc(100%-1.5rem)]')
    expect(dock).toContain('overflow-x-auto')
    expect(dock).not.toContain('md:max-w-none')
    expect(dock).not.toContain('md:overflow-visible')
    const zoom = screen.getByTestId('canvas-zoom').parentElement!.className.split(' ')
    expect(zoom).toContain('top-3')
    expect(zoom).not.toContain('md:bottom-5')
    expect(zoom).not.toContain('md:top-auto')
  })

  it('the dock\'s sticky tool drops a sticky where you click, ready to type into', () => {
    render(<Harness initial={emptyCanvas()} />)
    expect(screen.getByText('A blank canvas')).toBeTruthy()
    fireEvent.click(screen.getByTestId('tool-sticky'))
    press(300, 300)
    release(300, 300)
    expect(latest().shapes).toHaveLength(1)
    // Centred on the click, then onto the 12px snap grid.
    expect(latest().shapes[0]).toMatchObject({ kind: 'sticky', x: 204, y: 204 })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    fireEvent.change(editor, { target: { value: 'An idea' } })
    act(() => { editor.blur() })
    expect(latest().shapes[0].text).toBe('An idea')
  })

  it('dragging with a shape tool sizes the new shape, live, as one undo step', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-rect'))
    press(100, 100)
    moveTo(190, 150)
    // It exists while you drag, so you can see what you are sizing; both corners snap.
    expect(latest().shapes).toEqual([expect.objectContaining({ kind: 'rect', x: 96, y: 96, w: 96, h: 60 })])
    moveTo(50, 290)
    release(50, 290)
    // Dragging up-left of the start flips the box instead of going negative.
    expect(latest().shapes).toEqual([expect.objectContaining({ kind: 'rect', x: 48, y: 96, w: 48, h: 192 })])
    expect(screen.getByTestId('canvas-shape-editor')).toBeTruthy()
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(0)
  })

  it('the text tool keeps the new text box: the press that makes it does not take focus away', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-text'))
    let notPrevented = true
    act(() => { notPrevented = fireEvent.pointerDown(canvas(), at(300, 300)) })
    // A browser would move focus to the canvas on this press and end the edit.
    expect(notPrevented).toBe(false)
    release(300, 300)
    expect(latest().shapes).toEqual([expect.objectContaining({ kind: 'text' })])
    expect(screen.getByTestId('canvas-shape-editor')).toBeTruthy()
  })

  it('arrow keys nudge the selection to the next grid snap point, one undo step each', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 5, 12, 'A'), sticky('b', 300, 300, 'B')] }} />)
    press(20, 30)
    release(20, 30)
    act(() => { fireEvent.keyDown(canvas(), { key: 'ArrowRight' }) })
    // Off-grid x lands on the next snap point; y is untouched.
    expect(latest().shapes[0]).toMatchObject({ x: 12, y: 12 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'ArrowRight' }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'ArrowUp' }) })
    expect(latest().shapes[0]).toMatchObject({ x: 24, y: 0 })
    expect(latest().shapes[1]).toMatchObject({ x: 300, y: 300 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ x: 24, y: 12 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'ArrowLeft' }) })
    expect(latest().shapes[0]).toMatchObject({ x: 12 })
  })

  it('an arrow key pressed mid-drag is ignored, so the drag stays one undo step', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'A')] }} />)
    press(100, 100)
    moveTo(160, 140)
    act(() => { fireEvent.keyDown(canvas(), { key: 'ArrowRight' }) })
    moveTo(184, 140)
    release(184, 140)
    expect(latest().shapes[0]).toMatchObject({ x: 84, y: 36 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: 0 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: 0 })
  })

  it('dragging a shape moves it; Delete removes it; undo brings each step back', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Move me')] }} />)
    press(100, 100)
    moveTo(160, 140)
    release(160, 140)
    // A 60 by 40 drag lands on the nearest 12px snap step.
    expect(latest().shapes[0]).toMatchObject({ x: 60, y: 36 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'Delete' }) })
    expect(latest().shapes).toHaveLength(0)
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ x: 60, y: 36 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: 0 })
  })

  it('dragging a section by its title carries the cards inside it', () => {
    const section: Shape = { id: 'sec', kind: 'section', x: 0, y: 0, w: 300, h: 400, text: 'To do', color: 'smoke' }
    const card: Shape = { ...sticky('c', 20, 20, 'Card'), w: 260, h: 80 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [section, card] }} />)
    press(10, -10)
    moveTo(106, 86)
    release(106, 86)
    expect(latest().shapes.find(s => s.id === 'sec')).toMatchObject({ x: 96, y: 96 })
    expect(latest().shapes.find(s => s.id === 'c')).toMatchObject({ x: 116, y: 116 })
  })

  it('resize handles are rounded squares and connect dots are circles', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    expect(screen.getByTestId('handle-se').style.borderRadius).toBe('4px')
    expect(screen.getAllByTestId('connect-dot')[0].style.borderRadius).toBe('50%')
  })

  it('a corner handle resizes; a sticky stays square', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-se'), at(200, 200)) })
    moveTo(290, 260)
    release(290, 260)
    // The dragged corner snaps to (288, 264); a sticky takes the larger side.
    expect(latest().shapes[0]).toMatchObject({ w: 288, h: 288 })
  })

  it('Shift while drawing a shape keeps it square, and follows Shift pressed or released mid-drag', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-ellipse'))
    press(100, 100)
    moveTo(290, 160, { shiftKey: true })
    expect(latest().shapes[0]).toMatchObject({ kind: 'ellipse', x: 96, y: 96, w: 192, h: 192 })
    moveTo(290, 160)
    expect(latest().shapes[0]).toMatchObject({ w: 192, h: 60 })
    release(290, 160)
  })

  it('Shift on a corner handle scales a shape from the opposite corner at its own proportions', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 96, y: 96, w: 192, h: 96, text: '', color: 'sky' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(150, 150)
    release(150, 150)
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-se'), at(288, 192)) })
    moveTo(384, 216, { shiftKey: true })
    release(384, 216)
    expect(latest().shapes[0]).toMatchObject({ x: 96, y: 96, w: 288, h: 144 })
  })

  it('a text box left empty leaves no undo step behind, so Undo never brings back an empty box', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-text'))
    press(600, 300)
    release(600, 300)
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    expect(latest().shapes.map(s => s.kind)).toEqual(['sticky'])
    // Nothing to undo: the abandoned box left the canvas as it was.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes.map(s => s.kind)).toEqual(['sticky'])
  })

  it('double-clicking empty canvas adds nothing and leaves no undo step', () => {
    const onChange = vi.fn()
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')] }} onChange={onChange} />)
    act(() => { fireEvent.doubleClick(canvas(), at(600, 300)) })
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(1)
    expect(screen.queryByTestId('canvas-shape-editor')).toBeNull()
  })

  it('double-clicking a shape opens its text for editing', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')] }} />)
    act(() => { fireEvent.doubleClick(canvas(), at(50, 50)) })
    expect((screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).value).toBe('Idea')
  })

  it('a new sticky left empty goes when its edit ends, and leaves no undo step behind', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')] }} />)
    fireEvent.click(screen.getByTestId('tool-sticky'))
    press(600, 300)
    release(600, 300)
    expect(latest().shapes.map(s => s.kind)).toEqual(['sticky', 'sticky'])
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    expect(latest().shapes.map(s => s.id)).toEqual(['a'])
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes.map(s => s.id)).toEqual(['a'])
  })

  it('a sticky whose text is cleared goes when its edit ends, and one undo brings it back with its text', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')] }} />)
    act(() => { fireEvent.doubleClick(canvas(), at(50, 50)) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    fireEvent.change(editor, { target: { value: '   ' } })
    act(() => { editor.blur() })
    expect(latest().shapes).toEqual([])
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toEqual([expect.objectContaining({ id: 'a', text: 'Idea' })])
  })

  it('a duplicated sticky whose text is cleared goes as its own undo step, so undo brings it back with its text', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea')] }} />)
    press(50, 50)
    release(50, 50)
    act(() => { fireEvent.keyDown(canvas(), { key: 'd', metaKey: true }) })
    expect(latest().shapes).toHaveLength(2)
    const copy = latest().shapes[1].id
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    fireEvent.change(editor, { target: { value: '' } })
    act(() => { editor.blur() })
    expect(latest().shapes.map(s => s.id)).toEqual(['a'])
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toEqual([expect.objectContaining({ id: 'a' }), expect.objectContaining({ id: copy, text: 'Idea' })])
  })

  it('a drag that ends an empty text box\'s edit undoes to a canvas without that box', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-text'))
    press(600, 300)
    release(600, 300)
    expect(latest().shapes.map(s => s.kind)).toEqual(['sticky', 'text'])
    // The press on the sticky ends the edit, which removes the empty box.
    press(100, 100)
    moveTo(140, 100)
    release(140, 100)
    expect(latest().shapes).toEqual([expect.objectContaining({ id: 'a', x: 36, y: 0 })])
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', ctrlKey: true }) })
    expect(latest().shapes).toEqual([expect.objectContaining({ id: 'a', x: 0, y: 0 })])
  })

  it('a shape drawn while an emptied text box is still in edit undoes in one step to a canvas without that box', () => {
    const text: Shape = { id: 't', kind: 'text', x: 0, y: 0, w: 220, h: 40, text: 'Hello', color: 'smoke' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [text] }} />)
    press(10, 10)
    release(10, 10)
    // The rectangle tool from its key, then Enter edits the selected box: the edit
    // is still open when the next press lands, since nothing took focus.
    act(() => { fireEvent.keyDown(canvas(), { key: 'r' }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    fireEvent.change(screen.getByTestId('canvas-shape-editor'), { target: { value: '' } })
    press(300, 300)
    moveTo(450, 450)
    release(450, 450)
    expect(latest().shapes.map(s => s.kind)).toEqual(['rect'])
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', ctrlKey: true }) })
    expect(latest().shapes).toEqual([])
    // The step before that is the emptying of the box: undo brings its text back.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', ctrlKey: true }) })
    expect(latest().shapes).toEqual([expect.objectContaining({ id: 't', text: 'Hello' })])
  })

  it('pressing a resize handle and letting go without moving records no undo step, so redo survives', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    act(() => { fireEvent.keyDown(canvas(), { key: 'd', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(1)
    press(100, 60)
    release(100, 60)
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-e'), at(240, 60)) })
    release(240, 60)
    // The duplicate undone above can still be redone: the still press changed nothing.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true, shiftKey: true }) })
    expect(latest().shapes).toHaveLength(2)
  })

  it('dragging a side of the selected shape moves only that side; a sticky stays square', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect, sticky('s', 600, 0)] }} />)
    press(100, 60)
    release(100, 60)
    expect(screen.getByTestId('handle-e').style.cursor).toBe('ew-resize')
    expect(screen.getByTestId('handle-n').style.cursor).toBe('ns-resize')
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-e'), at(240, 60)) })
    moveTo(340, 90)
    release(340, 90)
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: 0, w: 336, h: 120 })
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-n'), at(100, 0)) })
    moveTo(100, -50)
    release(100, -50)
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: -48, w: 336, h: 168 })
    // A sticky's side drag widens it and its height follows, so it stays square.
    press(700, 100)
    release(700, 100)
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-e'), at(800, 100)) })
    moveTo(860, 100)
    release(860, 100)
    expect(latest().shapes[1]).toMatchObject({ x: 600, y: 0, w: 264, h: 264 })
  })

  it('holding Ctrl drags, resizes and draws off the grid', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    moveTo(160, 140, { ctrlKey: true })
    release(160, 140)
    expect(latest().shapes[0]).toMatchObject({ x: 60, y: 40 })
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-se'), at(260, 240)) })
    moveTo(310, 250, { ctrlKey: true })
    release(310, 250)
    expect(latest().shapes[0]).toMatchObject({ w: 250, h: 250 })
    fireEvent.click(screen.getByTestId('tool-rect'))
    press(500, 500)
    moveTo(570, 530, { ctrlKey: true })
    release(570, 530)
    expect(latest().shapes[1]).toMatchObject({ kind: 'rect', x: 500, y: 500, w: 70, h: 30 })
  })

  it('Alt no longer turns the grid off', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    moveTo(163, 140, { altKey: true })
    release(163, 140)
    expect(latest().shapes[0].x).not.toBe(63)
  })

  it('Option held at the start of a drag moves a copy, leaves the original, and undoes in one step', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0, 'Idea'), sticky('b', 400, 0)], connectors: [{ id: 'c', from: 'a', to: 'b' }] }} />)
    press(100, 100, { altKey: true })
    moveTo(160, 140, { ctrlKey: true })
    release(160, 140)
    const shapes = latest().shapes
    expect(shapes).toHaveLength(3)
    expect(shapes[0]).toMatchObject({ id: 'a', x: 0, y: 0 })
    expect(shapes[2]).toMatchObject({ text: 'Idea', x: 60, y: 40 })
    expect(shapes[2].id).not.toBe('a')
    expect(latest().connectors).toHaveLength(1)
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(2)
  })

  it('pressing Option mid-drag does not copy, and an Option press without movement adds nothing', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    moveTo(160, 140, { altKey: true })
    release(160, 140)
    expect(latest().shapes).toHaveLength(1)
    press(160, 140, { altKey: true })
    release(160, 140)
    expect(latest().shapes).toHaveLength(1)
  })

  it('Option+drag copies a section with the shapes inside it', () => {
    const section: Shape = { id: 's', kind: 'section', x: 0, y: 0, w: 300, h: 400, text: 'To do', color: 'smoke' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [section, sticky('in', 20, 20)] }} />)
    press(10, -10, { altKey: true })
    moveTo(106, 86)
    release(106, 86)
    const copies = latest().shapes.slice(2)
    expect(copies.map(c => c.kind).sort()).toEqual(['section', 'sticky'])
    expect(latest().shapes.slice(0, 2).map(c => c.id)).toEqual(['s', 'in'])
  })

  it('the connector tool links two shapes, and the link follows the shapes', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(100, 100)
    moveTo(500, 100)
    release(500, 100)
    expect(latest().connectors).toEqual([expect.objectContaining({ from: 'a', to: 'b' })])
    expect(screen.getAllByTestId('canvas-connector')).toHaveLength(1)
  })

  it('the connect dots stay while you reach for one, and dragging from one links two shapes', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)] }} />)
    const hover = (x: number, y: number) => act(() => { fireEvent.pointerMove(canvas(), at(x, y)) })
    hover(100, 100)
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
    // Off the shape's right edge, on the way to its right dot: still hovered.
    hover(sticky('a', 0, 0).w + 14, 100)
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
    const dot = screen.getAllByTestId('connect-dot')[1]
    act(() => { fireEvent.pointerMove(dot, at(sticky('a', 0, 0).w + 14, 100)) })
    act(() => { fireEvent.pointerDown(dot, at(sticky('a', 0, 0).w + 14, 100)) })
    moveTo(500, 100)
    release(500, 100)
    // It leaves from the dot it was dragged from; dropped on b's body, b's side faces a.
    expect(latest().connectors).toEqual([{ id: expect.any(String), from: 'a', to: 'b', fromSide: 'right' }])
    // Well clear of every shape, the dots go.
    hover(250, 400)
    expect(screen.queryAllByTestId('connect-dot')).toHaveLength(0)
  })

  it('a shape on top of another keeps its dots while you reach for one, and an arrow starts from them', () => {
    const back: Shape = { ...sticky('back', -300, -300), w: 1000, h: 1000 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [back, sticky('a', 0, 0), sticky('b', 800, 0)] }} />)
    const hover = (x: number, y: number) => act(() => { fireEvent.pointerMove(canvas(), at(x, y)) })
    const dots = () => screen.queryAllByTestId('connect-dot')
    const owner = () => dots()[0]?.getAttribute('data-connect')
    hover(100, 100)
    expect(owner()).toBe('a')
    // Off a's right edge the pointer is over the big shape below: a keeps hover, so its dots stay.
    hover(214, 100)
    expect(owner()).toBe('a')
    const dot = dots()[1]
    act(() => { fireEvent.pointerMove(dot, at(214, 100)) })
    act(() => { fireEvent.pointerDown(dot, at(214, 100)) })
    moveTo(900, 100)
    release(900, 100)
    expect(latest().connectors).toEqual([expect.objectContaining({ from: 'a', to: 'b', fromSide: 'right' })])
  })

  it('a shape inside a section keeps its dots when the margin reaches the section title', () => {
    const section: Shape = { id: 'sec', kind: 'section', x: 0, y: 0, w: 600, h: 500, text: 'To do', color: 'smoke' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [section, sticky('a', 100, 10)] }} />)
    const hover = (x: number, y: number) => act(() => { fireEvent.pointerMove(canvas(), at(x, y)) })
    hover(200, 100)
    hover(200, -14)
    expect(screen.getAllByTestId('connect-dot')[0].getAttribute('data-connect')).toBe('a')
  })

  it('hover still moves to a shape above, and to the one below once the pointer comes from it or leaves the margin', () => {
    const back: Shape = { ...sticky('back', 0, 0), w: 600, h: 600 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [back, sticky('a', 100, 100)] }} />)
    const hover = (x: number, y: number) => act(() => { fireEvent.pointerMove(canvas(), at(x, y)) })
    const owner = () => screen.getAllByTestId('connect-dot')[0].getAttribute('data-connect')
    hover(500, 500)
    expect(owner()).toBe('back')
    // Entering the shape stacked above takes hover; coming back out into its margin does not give it up.
    hover(200, 200)
    expect(owner()).toBe('a')
    // Arriving in a's margin from the shape below does not steal hover from it.
    hover(500, 500)
    hover(310, 200)
    expect(owner()).toBe('back')
    // Past the margin the pointer is on the shape below, which takes hover.
    hover(200, 200)
    hover(400, 200)
    expect(owner()).toBe('back')
  })

  it('a connector dropped near a side\'s dot pins that side, even just outside the shape', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)] }} />)
    act(() => { fireEvent.pointerMove(canvas(), at(100, 100)) })
    const bottom = screen.getAllByTestId('connect-dot')[2]
    act(() => { fireEvent.pointerDown(bottom, at(100, 214)) })
    // Over b's top dot, 10px above b: its side dots show, the top one snapped.
    moveTo(500, -10)
    expect(screen.getAllByTestId('connect-target')).toHaveLength(4)
    expect(screen.getAllByTestId('connect-target').filter(d => d.dataset.snapped)).toHaveLength(1)
    release(500, -10)
    expect(latest().connectors).toEqual([{ id: expect.any(String), from: 'a', to: 'b', fromSide: 'bottom', toSide: 'top' }])
    expect(screen.queryAllByTestId('connect-target')).toHaveLength(0)
  })

  it('a wheel notch zooms by about a fifth and a pinch follows gently, whichever way it is clamped', () => {
    expect(wheelZoomFactor(0)).toBe(1)
    expect(wheelZoomFactor(4)).toBeCloseTo(0.98, 2)
    expect(wheelZoomFactor(120)).toBeCloseTo(Math.exp(-0.2), 5)
    expect(wheelZoomFactor(-120)).toBeCloseTo(Math.exp(0.2), 5)
    expect(wheelZoomFactor(-4) * wheelZoomFactor(4)).toBeCloseTo(1, 10)
  })

  it('scrolling pans 60% further than the raw delta, and a line-based wheel is read in lines', () => {
    expect(wheelPanStep(10, 0)).toBe(16)
    expect(wheelPanStep(-10, 0)).toBe(-16)
    expect(wheelPanStep(3, 1)).toBeCloseTo(76.8, 5)
    expect(wheelPanStep(1, 2)).toBe(640)
  })

  it('right-click opens the menu on a shape; its order, copy, paste and delete act on that shape', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 100, 100), sticky('c', 1000, 0)], connectors: [] }} />)
    const ids = () => latest().shapes.map(s => s.id)
    act(() => { fireEvent.contextMenu(canvas(), at(50, 50)) })
    expect(screen.getByTestId('canvas-context-menu')).toBeTruthy()
    expect((screen.getByRole('menuitem', { name: /^Copy/ }) as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(screen.getByRole('menuitem', { name: /Bring forward/ }))
    // a overlapped b, so one step forward puts it over b; c is far away and unaffected.
    expect(ids()).toEqual(['b', 'a', 'c'])
    expect(screen.queryByTestId('canvas-context-menu')).toBeNull()
    act(() => { fireEvent.contextMenu(canvas(), at(50, 50)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /Send to back/ }))
    expect(ids()).toEqual(['a', 'b', 'c'])
    act(() => { fireEvent.contextMenu(canvas(), at(50, 50)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /^Copy/ }))
    // Paste lands where the menu was opened: on empty board at (600, 600).
    act(() => { fireEvent.contextMenu(canvas(), at(600, 600)) })
    expect((screen.getByRole('menuitem', { name: /^Delete/ }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('menuitem', { name: /^Paste/ }))
    expect(latest().shapes).toHaveLength(4)
    expect(latest().shapes[3]).toMatchObject({ x: 600, y: 600, color: 'yellow' })
    expect(latest().shapes[3].id).not.toBe('a')
    act(() => { fireEvent.contextMenu(canvas(), at(1100, 100)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /^Delete/ }))
    expect(ids()).not.toContain('c')
  })

  it('a locked shape cannot be picked or moved, yet a right-click unlocks it', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    act(() => { fireEvent.keyDown(canvas(), { key: 'L', code: 'KeyL', metaKey: true, shiftKey: true }) })
    expect(latest().shapes[0].locked).toBe(true)
    expect(reread(serializeCanvas(latest())).shapes[0].locked).toBe(true)
    // A press on it goes through: nothing is picked and a drag does not move it.
    press(100, 100)
    moveTo(300, 300)
    release(300, 300)
    expect(latest().shapes[0]).toMatchObject({ x: 0, y: 0 })
    expect(screen.queryByTestId('canvas-toolbar')).toBeNull()
    act(() => { fireEvent.contextMenu(canvas(), at(100, 100)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /Lock\/Unlock/ }))
    expect(latest().shapes[0].locked).toBeUndefined()
    // Unlock all objects frees every locked shape at once.
    act(() => { fireEvent.keyDown(canvas(), { key: 'L', code: 'KeyL', metaKey: true, shiftKey: true }) })
    act(() => { fireEvent.contextMenu(canvas(), at(600, 600)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /Unlock all objects/ }))
    expect(latest().shapes[0].locked).toBeUndefined()
  })

  it('a right-click on a locked shape offers only Lock/Unlock, so its menu cannot delete or restack it', () => {
    const onChange = vi.fn()
    const initial: Canvas = { ...emptyCanvas(), shapes: [sticky('a', 0, 0), { ...sticky('b', 100, 100), locked: true }] }
    render(<Harness initial={initial} onChange={onChange} />)
    act(() => { fireEvent.contextMenu(canvas(), at(250, 250)) })
    const item = (name: RegExp) => screen.getByRole('menuitem', { name }) as HTMLButtonElement
    for (const name of [/^Copy/, /^Delete/, /Bring to front/, /Bring forward/, /Send backward/, /Send to back/]) expect(item(name).disabled).toBe(true)
    expect(item(/Lock\/Unlock/).disabled).toBe(false)
    expect(item(/Unlock all objects/).disabled).toBe(false)
    fireEvent.click(item(/^Delete/))
    fireEvent.click(item(/Send to back/))
    expect(onChange).not.toHaveBeenCalled()
    expect(latest()).toBe(initial)
  })

  it('an undo that locks a selected shape again lets go of it, so it cannot be resized, edited or deleted', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    act(() => { fireEvent.keyDown(canvas(), { key: 'L', code: 'KeyL', metaKey: true, shiftKey: true }) })
    act(() => { fireEvent.contextMenu(canvas(), at(100, 100)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /Lock\/Unlock/ }))
    expect(screen.getByTestId('canvas-toolbar')).toBeTruthy()
    // Undoing the unlock locks it again while it is still picked.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].locked).toBe(true)
    expect(screen.queryByTestId('canvas-toolbar')).toBeNull()
    expect(document.querySelector('[data-handle]')).toBeNull()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Backspace' }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    expect(latest().shapes).toHaveLength(1)
    expect(screen.queryByTestId('canvas-shape-editor')).toBeNull()
  })

  it('opening a second toolbar panel closes the first, so panels never pile up', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    fireEvent.click(screen.getByLabelText('Colour'))
    expect(screen.getAllByTestId('swatch-panel')).toHaveLength(1)
    // The press lands inside the toolbar, whose wrapper stops it reaching the canvas.
    const border = screen.getByLabelText('Border')
    fireEvent.pointerDown(border)
    fireEvent.click(border)
    expect(screen.getAllByTestId('swatch-panel')).toHaveLength(1)
    expect(screen.getByLabelText('Colour').getAttribute('aria-expanded')).toBe('false')
    expect(border.getAttribute('aria-expanded')).toBe('true')
  })

  it('zoom is one menu, its trigger reading the zoom, with steps, 100% and fit inside', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    expect(within(screen.getByTestId('canvas-zoom')).getAllByRole('button')).toHaveLength(1)
    const trigger = screen.getByTestId('canvas-zoom-menu')
    expect(trigger.textContent).toContain('100%')
    zoomStep('Zoom in')
    expect(trigger.textContent).toContain('120%')
    zoomStep('Reset zoom to 100%')
    expect(trigger.textContent).toContain('100%')
    zoomStep('Fit to canvas')
    expect(screen.getByTestId('canvas-zoom-menu').textContent).toMatch(/%/)
  })

  it('on a desktop the selection toolbar goes below a selection near the top of the canvas, and above one with room', () => {
    const near: Shape = { ...sticky('n', 0, -90), kind: 'rect', w: 240, h: 120 }
    const far: Shape = { ...sticky('f', 600, 300), kind: 'rect', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [near, far] }} />)
    Object.defineProperty(canvas(), 'clientHeight', { configurable: true, value: 600 })
    // The view starts at (120, 100): `near` spans screen y 10-130, `far` 400-520.
    press(100, -30)
    release(100, -30)
    let place = screen.getByTestId('canvas-toolbar-place')
    expect(place.dataset.below).toBe('true')
    expect(place.style.top).toBe('144px')
    expect(place.style.transform).toBe('translateX(-50%)')
    press(700, 360)
    release(700, 360)
    place = screen.getByTestId('canvas-toolbar-place')
    expect(place.dataset.below).toBe('false')
    expect(place.style.top).toBe('386px')
    expect(place.style.transform).toBe('translate(-50%, -100%)')
  })

  it.each(['text', 'rect'] as const)('opens the text-size panel upward when the %s toolbar is above its selection', kind => {
    const shape: Shape = { ...sticky('a', 0, 450, 'Text'), kind, h: 40 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [shape] }} />)
    Object.defineProperty(canvas(), 'clientHeight', { configurable: true, value: 600 })
    press(100, 470)
    release(100, 470)
    expect(screen.getByTestId('canvas-toolbar-place')).toHaveAttribute('data-below', 'false')
    fireEvent.click(screen.getByRole('button', { name: 'Text size' }))
    const panel = screen.getByRole('menu', { name: 'Text size' })
    expect(panel).toHaveClass('md:bottom-full', 'md:top-auto', 'md:group-data-[below=true]:top-full', 'md:group-data-[below=true]:bottom-auto')
    expect(panel).toHaveAttribute('data-toolbar-panel')
    expect(within(panel).getByRole('textbox', { name: 'Custom text size' })).toBeTruthy()
  })

  it.each([
    ['left edge', -100, 300], ['right edge', 1000, 420], ['centre', 480, 340],
  ] as const)('desktop toolbar horizontal bounds: %s', (edge, x, width) => {
    let toolbarWidth: number = width
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: () => void) {}
      observe(target: Element) { observers.set(target, this.callback) }
      disconnect() { for (const [target, callback] of observers) if (callback === this.callback) observers.delete(target) }
      unobserve(target: Element) { observers.delete(target) }
    })
    const measured = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function () {
      return this.dataset.testid === 'canvas-toolbar-place' ? toolbarWidth : 0
    })
    try {
      const shape: Shape = { ...sticky('r', x, 300), kind: 'rect', w: 40, h: 120 }
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape] }} />)
      Object.defineProperty(canvas(), 'clientWidth', { configurable: true, value: 1200 })
      press(x + 20, 360)
      release(x + 20, 360)
      const place = screen.getByTestId('canvas-toolbar-place')
      const centre = Number.parseFloat(place.style.left)
      expect(centre - width / 2).toBeGreaterThanOrEqual(0)
      expect(centre + width / 2).toBeLessThanOrEqual(1200)
      if (edge === 'centre') expect(centre).toBe(x + 120 + 20)
      // A resized split pane and a wider toolbar must be remeasured, too.
      Object.defineProperty(canvas(), 'clientWidth', { configurable: true, value: 1000 })
      toolbarWidth += 80
      act(() => { observers.get(canvas())?.() })
      const resizedCentre = Number.parseFloat(place.style.left)
      expect(resizedCentre - toolbarWidth / 2).toBeGreaterThanOrEqual(0)
      expect(resizedCentre + toolbarWidth / 2).toBeLessThanOrEqual(1000)
      if (edge === 'centre') expect(resizedCentre).toBe(x + 120 + 20)
    } finally {
      measured.mockRestore()
      vi.unstubAllGlobals()
    }
  })

  it.each(['Shape', 'Colour', 'Border', 'Text size'])('desktop panel horizontal bounds: %s', async label => {
    const panelWidth = label === 'Colour' || label === 'Border' ? 320 : 180
    const measured = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function () {
      return this.dataset.testid === 'canvas-toolbar-place' ? 340 : panelWidth
    })
    const rects = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    try {
      const shape: Shape = { ...sticky('r', 1000, 300, 'Text'), kind: 'rect', w: 40, h: 120 }
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape] }} />)
      Object.defineProperty(canvas(), 'clientWidth', { configurable: true, value: 1200 })
      press(1020, 360)
      release(1020, 360)
      // Canvas starts at page x=80; the trigger is at its toolbar's right end.
      let triggerLeft = 80 + 1140
      rects.mockImplementation(function () {
        return this.dataset.testid === 'canvas-editor' ? new DOMRect(80, 0, 1200, 600) : new DOMRect(triggerLeft, 0, 40, 30)
      })
      await act(async () => { fireEvent.click(screen.getByLabelText(label)) })
      const panel = label === 'Colour' || label === 'Border' ? screen.getByTestId('swatch-panel') : screen.getByRole('menu', { name: label })
      // Flips right-aligned, instead of clipping on the right.
      expect(Number.parseFloat(panel.style.left)).toBe(40 - panelWidth)
      expect(triggerLeft + Number.parseFloat(panel.style.left) + panelWidth).toBeLessThanOrEqual(1280)
      fireEvent.keyDown(document, { key: 'Escape' })
      // At the left edge the normal left alignment must survive.
      triggerLeft = 80 + 12
      await act(async () => { fireEvent.click(screen.getByLabelText(label)) })
      const reopened = label === 'Colour' || label === 'Border' ? screen.getByTestId('swatch-panel') : screen.getByRole('menu', { name: label })
      expect(Number.parseFloat(reopened.style.left)).toBe(0)
    } finally {
      measured.mockRestore()
      rects.mockRestore()
    }
  })

  it.each(['Shape', 'Colour', 'Border', 'Text size'])('desktop panel fits a narrow canvas pane: %s', async label => {
    // A ~320px canvas pane beside companion chat; the colour panel is ~346px wide.
    const panelWidth = label === 'Colour' || label === 'Border' ? 346 : 180
    const measured = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function () {
      return this.dataset.testid === 'canvas-toolbar-place' ? 280 : panelWidth
    })
    const rects = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    try {
      const shape: Shape = { ...sticky('r', 100, 300, 'Text'), kind: 'rect', w: 40, h: 120 }
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape] }} />)
      Object.defineProperty(canvas(), 'clientWidth', { configurable: true, value: 320 })
      press(120, 360)
      release(120, 360)
      rects.mockImplementation(function () {
        return this.dataset.testid === 'canvas-editor' ? new DOMRect(80, 0, 320, 600) : new DOMRect(80 + 200, 0, 40, 30)
      })
      await act(async () => { fireEvent.click(screen.getByLabelText(label)) })
      const panel = label === 'Colour' || label === 'Border' ? screen.getByTestId('swatch-panel') : screen.getByRole('menu', { name: label })
      // Never wider than the canvas less both 12px edges; the rows inside wrap.
      expect(panel.style.maxWidth).toBe('296px')
    } finally {
      measured.mockRestore()
      rects.mockRestore()
    }
  })

  it('on a phone the selection toolbar sits across the top of the canvas, and colour rows wrap to fit', () => {
    const real = window.matchMedia
    window.matchMedia = ((q: string) => ({
      matches: q.includes('max-width'), media: q, onchange: null,
      addEventListener: () => undefined, removeEventListener: () => undefined, addListener: () => undefined, removeListener: () => undefined, dispatchEvent: () => false,
    })) as typeof window.matchMedia
    try {
      const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', w: 240, h: 120 }
      render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
      press(100, 60)
      release(100, 60)
      const place = screen.getByTestId('canvas-toolbar-place')
      expect(place.style.left).toBe('12px')
      expect(place.style.right).toBe('12px')
      expect(place.style.transform).toBe('')
      fireEvent.click(screen.getByLabelText('Colour'))
      const rows = [...screen.getByTestId('swatch-panel').children].filter(c => c.className.includes('gap-2'))
      expect(rows.every(r => r.className.includes('flex-wrap'))).toBe(true)
    } finally {
      window.matchMedia = real
    }
  })

  it('a canvas far too big to spread into Math.min still has bounds', () => {
    const many = Array.from({ length: 200_000 }, (_, i) => ({ ...sticky(`s${i}`, i, -i), w: 10, h: 10 }))
    expect(boundsOf(many)).toEqual({ x: 0, y: -199_999, w: 200_009, h: 200_009 })
    expect(pointBounds(many.map(s => ({ x: s.x, y: s.y })))).toEqual({ x: 0, y: -199_999, w: 199_999, h: 199_999 })
    expect(boundsOf([])).toBeNull()
    expect(pointBounds([])).toBeNull()
  })

  it('Space and Enter on a toolbar button press the button, not the canvas shortcuts', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    const button = within(screen.getByTestId('canvas-toolbar')).getAllByRole('button')[0]
    act(() => { button.focus() })
    // Not prevented: the browser's own activation of the button still happens.
    expect(fireEvent.keyDown(button, { key: ' ' })).toBe(true)
    expect(fireEvent.keyDown(button, { key: 'Enter' })).toBe(true)
    expect(screen.queryByTestId('canvas-shape-editor')).toBeNull()
    // A chord still reaches the canvas from a toolbar button.
    act(() => { fireEvent.keyDown(button, { key: 'd', metaKey: true }) })
    expect(latest().shapes).toHaveLength(2)
  })

  it.each(['same shape', 'another shape'])('a dismissed colour drag stays separate from the next drag on %s', target => {
    const a: Shape = { ...sticky('a', 0, 0), kind: 'rect', hex: '#FF0000', w: 240, h: 120 }
    const b: Shape = { ...a, id: 'b', x: 400 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b] }} />)
    press(100, 60)
    release(100, 60)
    const openSquare = () => {
      fireEvent.click(screen.getByLabelText('Colour'))
      const custom = screen.getByLabelText('Colour: custom colour')
      if (custom.getAttribute('aria-expanded') === 'false') fireEvent.click(custom)
      const square = screen.getByTestId('custom-square')
      square.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100, x: 0, y: 0, toJSON: () => ({}) })
      return square
    }
    const first = openSquare()
    fireEvent.pointerDown(first, { clientX: 50, clientY: 50, pointerId: 1 })
    expect(latest().shapes.map(s => s.hex)).toEqual(['#804040', '#FF0000'])
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('custom-square')).toBeNull()
    fireEvent.pointerUp(window, { clientX: 50, clientY: 50, pointerId: 1 })

    if (target === 'another shape') { press(500, 60); release(500, 60) }
    const second = openSquare()
    fireEvent.pointerDown(second, { clientX: 100, clientY: 75, pointerId: 2 })
    fireEvent.pointerUp(second, { clientX: 100, clientY: 75, pointerId: 2 })
    expect(latest().shapes.map(s => s.hex)).toEqual(target === 'same shape' ? ['#400000', '#FF0000'] : ['#804040', '#400000'])

    fireEvent.keyDown(canvas(), { key: 'z', metaKey: true })
    expect(latest().shapes.map(s => s.hex)).toEqual(['#804040', '#FF0000'])
    fireEvent.keyDown(canvas(), { key: 'z', metaKey: true })
    expect(latest().shapes.map(s => s.hex)).toEqual(['#FF0000', '#FF0000'])
  })

  it('a colour typed and then dismissed with Escape is its own undo step, so later undos never jump past newer edits', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    fireEvent.click(screen.getByLabelText('Colour'))
    fireEvent.click(screen.getByLabelText('Colour: custom colour'))
    const hexField = screen.getByLabelText('Hex colour') as HTMLInputElement
    fireEvent.focus(hexField)
    fireEvent.change(hexField, { target: { value: '#112233' } })
    // Dismissed mid-gesture: the colour shows, but no final value was ever sent.
    act(() => { fireEvent.keyDown(document, { key: 'Escape' }) })
    expect(latest().shapes[0].hex).toBe('#112233')
    act(() => { fireEvent.keyDown(canvas(), { key: 'd', metaKey: true }) })
    expect(latest().shapes).toHaveLength(2)
    // Undo takes back the duplicate, then the colour; nothing is skipped or lost.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(1)
    expect(latest().shapes[0].hex).toBe('#112233')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].hex).toBeUndefined()
  })

  it('the menu\'s shortcuts work on the selection: brackets restack, Cmd+C then Cmd+V pastes a copy with its links', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 100, 100), sticky('c', 400, 0)], connectors: [{ id: 'k', from: 'a', to: 'c' }] }} />)
    press(50, 50)
    release(50, 50)
    act(() => { fireEvent.keyDown(canvas(), { key: ']', code: 'BracketRight' }) })
    expect(latest().shapes.map(s => s.id)).toEqual(['b', 'c', 'a'])
    act(() => { fireEvent.keyDown(canvas(), { key: '[', code: 'BracketLeft' }) })
    expect(latest().shapes.map(s => s.id)).toEqual(['a', 'b', 'c'])
    act(() => { fireEvent.keyDown(canvas(), { key: 'a', code: 'KeyA', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'c', code: 'KeyC', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'v', code: 'KeyV', metaKey: true }) })
    expect(latest().shapes).toHaveLength(6)
    // Pasted beside the originals, with the link between a and c copied between their copies.
    expect(latest().shapes[3]).toMatchObject({ x: 24, y: 24 })
    expect(latest().connectors).toHaveLength(2)
    const copy = latest().connectors[1]
    expect([copy.from, copy.to]).toEqual([latest().shapes[3].id, latest().shapes[5].id])
  })

  it('a board keeps its diagram mode through a save, and back in whiteboard mode the field goes', () => {
    const diagram = parseCanvas(serializeCanvas({ ...emptyCanvas(), mode: 'diagram' }))
    expect(diagram.ok && diagram.canvas.mode).toBe('diagram')
    if (!diagram.ok) return
    const { mode: _m, ...plain } = diagram.canvas
    void _m
    expect(JSON.parse(serializeCanvas(plain)).mode).toBeUndefined()
    expect(JSON.parse(serializeCanvas(diagram.canvas)).mode).toBe('diagram')
  })

  it('a section marked as a pattern keeps it through a save, shows a tag, and a pasted copy is plain', () => {
    const sec: Shape = { id: 'p', kind: 'section', x: 0, y: 0, w: 300, h: 200, text: 'Standup', color: 'smoke', pattern: { name: 'standup', description: 'Yesterday, today, blocked' } }
    const back = parseCanvas(serializeCanvas({ ...emptyCanvas(), shapes: [sec] }))
    expect(back.ok && back.canvas.shapes[0].pattern).toEqual({ name: 'standup', description: 'Yesterday, today, blocked' })
    const exact = parseCanvas(serializeCanvas({ ...emptyCanvas(), shapes: [{ ...sec, pattern: { name: 'form', description: '', mode: 'copy' } }] }))
    expect(exact.ok && exact.canvas.shapes[0].pattern?.mode).toBe('copy')
    const bad = parseCanvas(serializeCanvas({ ...emptyCanvas(), shapes: [{ ...sec, pattern: { name: 'Not OK', description: '' } }] }))
    expect(bad.ok && bad.canvas.shapes[0].pattern).toBeUndefined()
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sec] }} />)
    expect(screen.getByTestId('section-pattern-tag').textContent).toBe('Pattern')
    const doc = { ...emptyCanvas(), shapes: [sec] }
    const { canvas: pasted, ids } = pasteClip(doc, copyShapes(doc, new Set(['p']))!)
    expect(pasted.shapes.find(s => s.id === ids[0])?.pattern).toBeUndefined()
  })

  it('a section label keeps its on-screen size as you zoom out, and its grab area grows with it', () => {
    expect(labelScale(1)).toBe(1)
    expect(labelScale(2)).toBe(1)
    expect(labelScale(0.5)).toBe(2)
    const section: Shape = { id: 'sec', kind: 'section', x: 0, y: 0, w: 300, h: 200, text: 'To do', color: 'smoke' }
    // At 100% the tab is 30 high above the section; zoomed out to 25% it is 4 times that, so it can still be grabbed.
    expect(shapeAt([section], { x: 200, y: -100 }, { zoom: 1 })).toBeNull()
    expect(shapeAt([section], { x: 200, y: -100 }, { zoom: 0.25 })?.id).toBe('sec')
    expect(shapeAt([section], { x: 200, y: -125 }, { zoom: 0.25 })).toBeNull()
    render(<Harness initial={{ ...emptyCanvas(), shapes: [section] }} />)
    const label = () => screen.getByText('To do') as HTMLElement
    expect(label().style.transform).toBe('')
    zoomStep('Zoom out')
    zoomStep('Zoom out')
    zoomStep('Zoom out')
    // 1 / 1.2^3 = 0.579 of the board's size: the label is drawn 1.728 times larger from its bottom-left corner.
    expect(label().style.transform).toBe('scale(1.728)')
    expect(label().style.transformOrigin).toBe('left bottom')
  })

  it('a section inside another zooms its label with the board, so zoomed out it never covers the group beside it', () => {
    const outer: Shape = { id: 'out', kind: 'section', x: 0, y: 0, w: 900, h: 600, text: 'Board', color: 'smoke' }
    const inner: Shape = { id: 'in', kind: 'section', x: 24, y: 72, w: 300, h: 200, text: 'Windows', color: 'sky' }
    expect(nestedSections([outer, inner])).toEqual(new Set(['in']))
    expect(labelScale(0.25, true)).toBe(1)
    // Zoomed out to 25%, the inner tab stays 30 high in board units; the outer one grows to 120.
    expect(shapeAt([outer, inner], { x: 100, y: 72 - 40 }, { zoom: 0.25 })).toBeNull()
    expect(shapeAt([outer, inner], { x: 100, y: 72 - 20 }, { zoom: 0.25 })?.id).toBe('in')
    expect(shapeAt([outer, inner], { x: 100, y: -100 }, { zoom: 0.25 })?.id).toBe('out')
    render(<Harness initial={{ ...emptyCanvas(), shapes: [outer, inner] }} />)
    zoomStep('Zoom out')
    zoomStep('Zoom out')
    expect((screen.getByText('Windows') as HTMLElement).style.transform).toBe('')
    expect((screen.getByText('Board') as HTMLElement).style.transform).not.toBe('')
  })

  it('zooming out thins the dots by halves instead of packing them tighter', () => {
    render(<Harness initial={emptyCanvas()} />)
    const gap = () => parseFloat(canvas().style.backgroundSize)
    expect(gap()).toBe(24)
    const seen: number[] = []
    for (let i = 0; i < 14; i++) {
      zoomStep('Zoom out')
      seen.push(gap())
    }
    // Never tighter than 16px, and never looser than twice that.
    for (const g of seen) { expect(g).toBeGreaterThanOrEqual(16); expect(g).toBeLessThan(32.01) }
    // The gap fell, then sprang back at least once when every other dot dropped.
    expect(seen.some((g, i) => i > 0 && g > seen[i - 1])).toBe(true)
  })

  it('connectors are drawn over the shapes they cross, not under them', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0), sticky('c', 200, 0)], connectors: [{ id: 'c1', from: 'a', to: 'b' }] }} />)
    const line = screen.getByTestId('canvas-connector')
    for (const shape of screen.getAllByTestId('canvas-shape')) {
      // Later in the document is higher, as shapes and the line share a stacking context.
      expect(shape.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it('shapes are stickers: a white edge by default, a picked colour paints the edge, and only dashes make an outline', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 200, h: 120, text: '', color: 'blue' }
    const red: Shape = { ...rect, id: 'o', x: 400, borderColor: 'red' }
    const dashed: Shape = { ...rect, id: 'd', x: 800, border: 'dashed' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect, red, dashed], connectors: [{ id: 'c1', from: 'r', to: 'o' }] }} />)
    const [plain, edged, outlined] = screen.getAllByTestId('canvas-shape')
    expect(plain.style.boxShadow).toContain(`${STICKER_EDGE_W}px ${STICKER_EDGE}`)
    expect(plain.style.border).toBe('')
    expect(edged.style.boxShadow).toContain(`${STICKER_EDGE_W}px #F2573C`)
    expect(outlined.style.boxShadow).toBe('')
    expect(outlined.style.border).toContain('solid')
    // A line carries no halo: it stops short of the shapes instead.
    const paths = screen.getByTestId('canvas-connector').querySelectorAll('path')
    expect([...paths].some(p => p.getAttribute('stroke') === STICKER_EDGE)).toBe(false)
  })

  it('a text box gets its own toolbar: colour, size, bold, strikethrough and alignment, each kept in the file', () => {
    const text: Shape = { id: 't', kind: 'text', x: 0, y: 0, w: 220, h: 40, text: 'Hello', color: 'smoke' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [text] }} />)
    press(20, 20)
    release(20, 20)
    expect(screen.getByTestId('canvas-text-toolbar')).toBeTruthy()
    expect(screen.queryByTestId('canvas-toolbar')).toBeNull()
    fireEvent.click(screen.getByLabelText('Text size'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Huge' }))
    // The box grows to hold a line at the new size.
    expect(latest().shapes[0]).toMatchObject({ fontSize: 64 })
    expect(latest().shapes[0].h).toBeGreaterThanOrEqual(64)
    fireEvent.click(screen.getByLabelText('Bold'))
    fireEvent.click(screen.getByLabelText('Strikethrough'))
    fireEvent.click(screen.getByLabelText('Alignment'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Align right' }))
    expect(latest().shapes[0]).toMatchObject({ bold: true, strike: true, align: 'right' })
    const shown = screen.getByText('Hello') as HTMLElement
    expect(shown.style.textAlign).toBe('right')
    expect(shown.style.fontWeight).toBe('700')
    expect(reread(serializeCanvas(latest())).shapes[0]).toMatchObject({ fontSize: 64, bold: true, strike: true, align: 'right' })
  })

  it('a shape or sticky styles all its text from the toolbar and by chord, each style kept in the file', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Done', color: 'blue' }
    const note = sticky('s', 400, 0, 'Later')
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect, note] }} />)
    press(20, 20)
    release(20, 20)
    // Bold and strikethrough have buttons; italic and underline only chords.
    expect(screen.queryByLabelText('Italic')).toBeNull()
    expect(screen.queryByLabelText('Underline')).toBeNull()
    fireEvent.click(screen.getByLabelText('Bold'))
    fireEvent.click(screen.getByLabelText('Strikethrough'))
    act(() => { fireEvent.keyDown(canvas(), { key: 'i', code: 'KeyI', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'u', code: 'KeyU', ctrlKey: true }) })
    expect(latest().shapes[0]).toMatchObject({ bold: true, italic: true, underline: true, strike: true })
    expect(latest().shapes[1].bold).toBeUndefined()
    const shown = screen.getByText('Done') as HTMLElement
    expect(shown.style.fontWeight).toBe('700')
    expect(shown.style.fontStyle).toBe('italic')
    expect(shown.style.textDecoration).toBe('underline line-through')
    expect(reread(serializeCanvas(latest())).shapes[0]).toMatchObject({ bold: true, italic: true, underline: true, strike: true })
    // The same chord again turns the style off, and the file drops it.
    act(() => { fireEvent.keyDown(canvas(), { key: 'i', code: 'KeyI', metaKey: true }) })
    expect(latest().shapes[0].italic).toBeUndefined()
    expect(reread(serializeCanvas(latest())).shapes[0].italic).toBeUndefined()
    act(() => { fireEvent.keyDown(canvas(), { key: 'x', code: 'KeyX', metaKey: true, shiftKey: true }) })
    expect(latest().shapes[0].strike).toBeUndefined()
  })

  it('a style chord restyles the whole box while typing in it', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Draft', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(20, 20)
    release(20, 20)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    act(() => { fireEvent.keyDown(editor, { key: 'u', code: 'KeyU', metaKey: true }) })
    expect(latest().shapes[0].underline).toBe(true)
    expect(editor.style.textDecoration).toBe('underline')
    expect(screen.getByTestId('canvas-shape-editor')).toBe(editor)
  })

  it('a chord while typing keeps the typed text and the style as two undo steps, in order', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Before', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(20, 20)
    release(20, 20)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    fireEvent.change(editor, { target: { value: 'After' } })
    act(() => { fireEvent.keyDown(editor, { key: 'b', code: 'KeyB', metaKey: true }) })
    act(() => { editor.blur() })
    expect(latest().shapes[0]).toMatchObject({ text: 'After', bold: true })
    // Ending the edit adds no step of its own: undo first drops the bold, then the text.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].text).toBe('After')
    expect(latest().shapes[0].bold).toBeUndefined()
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].text).toBe('Before')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].text).toBe('Before')
  })

  it('the field being typed in keeps the box\'s bold and italic', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Styled', color: 'blue', bold: true, italic: true }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(20, 20)
    release(20, 20)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    expect(editor.style.fontWeight).toBe('700')
    expect(editor.style.fontStyle).toBe('italic')
  })

  it('a chord in a new text box left empty leaves no undo step behind', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-text'))
    press(200, 200)
    release(200, 200)
    expect(latest().shapes).toHaveLength(1)
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    act(() => { fireEvent.keyDown(editor, { key: 'b', code: 'KeyB', metaKey: true }) })
    expect(latest().shapes[0].bold).toBe(true)
    act(() => { editor.blur() })
    expect(latest().shapes).toHaveLength(0)
    // Nothing to undo: no empty box comes back.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(0)
  })

  it('a chord in a new sticky left empty leaves no undo step behind', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-sticky'))
    press(200, 200)
    release(200, 200)
    expect(latest().shapes).toHaveLength(1)
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    act(() => { fireEvent.keyDown(editor, { key: 'b', code: 'KeyB', metaKey: true }) })
    act(() => { editor.blur() })
    expect(latest().shapes).toHaveLength(0)
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes).toHaveLength(0)
  })

  it('a chord follows the letter typed, so Ctrl+C on Dvorak stays Copy', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Draft', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(20, 20)
    release(20, 20)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    // On Dvorak the key that types "c" sits where QWERTY's "i" is.
    const copy = fireEvent.keyDown(editor, { key: 'c', code: 'KeyI', ctrlKey: true })
    expect(copy).toBe(true)
    expect(latest().shapes[0].italic).toBeUndefined()
    // And the key that types "i" (QWERTY's "c") makes it italic.
    act(() => { fireEvent.keyDown(editor, { key: 'i', code: 'KeyC', ctrlKey: true }) })
    expect(latest().shapes[0].italic).toBe(true)
  })

  it('the field being typed in re-measures its height when a chord makes the text bold', () => {
    const rect: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: 'Wraps when bold', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(20, 20)
    release(20, 20)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
    // jsdom lays nothing out, so stand in a taller wrapped height for bold text.
    Object.defineProperty(editor, 'scrollHeight', { configurable: true, get: () => (editor.style.fontWeight === '700' ? 44 : 22) })
    act(() => { fireEvent.change(editor, { target: { value: 'Wraps when bold!' } }) })
    expect(editor.style.height).toBe('22px')
    act(() => { fireEvent.keyDown(editor, { key: 'b', code: 'KeyB', metaKey: true }) })
    expect(editor.style.height).toBe('44px')
  })

  it('a toggle or chord applies to every selected shape, and reads on when all have it and mixed when some do', () => {
    const a: Shape = { id: 'a', kind: 'rect', x: 0, y: 0, w: 200, h: 100, text: 'one', color: 'blue', bold: true, italic: true }
    const b: Shape = { id: 'b', kind: 'rect', x: 0, y: 200, w: 200, h: 100, text: 'two', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b] }} />)
    press(-50, -50)
    moveTo(300, 400)
    release(300, 400)
    // One of the two is bold: the button reads mixed, and a click makes both bold.
    expect(screen.getByLabelText('Bold').getAttribute('aria-pressed')).toBe('mixed')
    expect(screen.getByLabelText('Bold').querySelector('[data-testid="toggle-mixed-dot"]')).not.toBeNull()
    expect(screen.getByLabelText('Strikethrough').querySelector('[data-testid="toggle-mixed-dot"]')).toBeNull()
    expect(screen.getByLabelText('Strikethrough').getAttribute('aria-pressed')).toBe('false')
    fireEvent.click(screen.getByLabelText('Bold'))
    expect(latest().shapes.map(s => s.bold)).toEqual([true, true])
    expect(screen.getByLabelText('Bold').getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByLabelText('Bold').querySelector('[data-testid="toggle-mixed-dot"]')).toBeNull()
    act(() => { fireEvent.keyDown(canvas(), { key: 'i', code: 'KeyI', metaKey: true }) })
    expect(latest().shapes.map(s => s.italic)).toEqual([true, true])
  })

  it('with an empty shape selected, the toolbar and the chord judge the same shapes', () => {
    const a: Shape = { id: 'a', kind: 'rect', x: 0, y: 0, w: 200, h: 100, text: 'one', color: 'blue', bold: true }
    const b: Shape = { id: 'b', kind: 'rect', x: 0, y: 200, w: 200, h: 100, text: '', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b] }} />)
    press(-50, -50)
    moveTo(300, 400)
    release(300, 400)
    expect(screen.getByLabelText('Bold').getAttribute('aria-pressed')).toBe('mixed')
    // A click and a chord on the same mixed selection both turn bold on for both.
    fireEvent.click(screen.getByLabelText('Bold'))
    expect(latest().shapes.map(s => s.bold)).toEqual([true, true])
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'b', code: 'KeyB', metaKey: true }) })
    expect(latest().shapes.map(s => s.bold)).toEqual([true, true])
  })

  it('a shape shows text alignment and size only once it has text, and centres its text by default', () => {
    const empty: Shape = { id: 'r', kind: 'rect', x: 0, y: 0, w: 240, h: 120, text: '', color: 'blue' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [empty] }} />)
    press(100, 60)
    release(100, 60)
    expect(screen.queryByLabelText('Alignment')).toBeNull()
    expect(screen.queryByLabelText('Text size')).toBeNull()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    fireEvent.change(screen.getByTestId('canvas-shape-editor'), { target: { value: 'Ship it' } })
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    expect((screen.getByText('Ship it') as HTMLElement).style.textAlign).toBe('center')
    fireEvent.click(screen.getByLabelText('Alignment'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Align left' }))
    expect(latest().shapes[0].align).toBe('left')
    // Back to the kind's default drops the field.
    fireEvent.click(screen.getByLabelText('Alignment'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Align centre' }))
    expect(latest().shapes[0].align).toBeUndefined()
    fireEvent.click(screen.getByLabelText('Text size'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Large' }))
    // A shape keeps its size; only its text changes.
    expect(latest().shapes[0]).toMatchObject({ fontSize: 28, w: 240, h: 120 })
  })

  it('a sticky is taped, dog-eared paper with a steady lean that straightens while it is typed in', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('n1', 0, 0, 'Idea')] }} />)
    const note = screen.getByTestId('canvas-shape')
    expect(screen.getByTestId('sticky-tape')).toBeTruthy()
    expect(note.style.boxShadow).toBe('')
    expect(note.style.transform).toBe(`rotate(${noteTilt('n1')}deg)`)
    expect(Math.abs(noteTilt('n1'))).toBeLessThanOrEqual(3)
    expect(noteTilt('n1')).toBe(noteTilt('n1'))
    act(() => { fireEvent.doubleClick(canvas(), at(50, 50)) })
    expect(screen.getByTestId('canvas-shape').style.transform).toBe('')
    // Only the drawing leans: no border picker for paper notes.
    act(() => { (screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement).blur() })
    expect(screen.queryByLabelText('Border')).toBeNull()
  })

  it('a dock tool shows its name and key in a tooltip after the pointer rests on it, and only that one', () => {
    vi.useFakeTimers()
    try {
      render(<Harness initial={emptyCanvas()} />)
      fireEvent.mouseEnter(screen.getByTestId('tool-text'))
      expect(screen.queryByTestId('canvas-tool-tip')).toBeNull()
      act(() => { vi.advanceTimersByTime(600) })
      const tips = screen.getAllByTestId('canvas-tool-tip')
      expect(tips).toHaveLength(1)
      expect(tips[0].textContent).toContain('Text')
      expect(tips[0].textContent).toContain('T')
      expect(canvas().contains(tips[0])).toBe(false)
      fireEvent.mouseLeave(screen.getByTestId('tool-text'))
      expect(screen.queryByTestId('canvas-tool-tip')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('a selected connector shows its end handles and a toolbar that restyles it, one undo step each', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'c1', from: 'a', to: 'b' }] }} />)
    expect(screen.getByTestId('canvas-connector').dataset.line).toBe('elbow')
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    expect(screen.getByTestId('conn-end-from')).toBeTruthy()
    expect(screen.getByTestId('conn-end-to')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Curved line'))
    fireEvent.click(screen.getByLabelText('Dashed line'))
    fireEvent.click(screen.getByLabelText('Arrows at both ends'))
    fireEvent.click(screen.getByLabelText('Line colour'))
    fireEvent.click(screen.getByLabelText('Line colour: Green'))
    expect(latest().connectors[0]).toMatchObject({ line: 'curve', dashed: true, arrows: 'both', color: 'green' })
    expect(screen.getByTestId('canvas-connector').dataset.line).toBe('curve')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors[0]).toMatchObject({ line: 'curve', dashed: true, arrows: 'both' })
    expect(latest().connectors[0].color).toBeUndefined()
    fireEvent.click(screen.getByLabelText('Delete connector'))
    expect(latest().connectors).toEqual([])
  })

  it('a selected elbow has a handle per segment; dragging one reshapes the route as one undo step', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'c1', from: 'a', to: 'b' }] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    const segs = screen.getAllByTestId('conn-seg')
    expect(segs).toHaveLength(1)
    act(() => { fireEvent.pointerDown(segs[0], at(300, 100)) })
    moveTo(300, 203)
    release(300, 203)
    // A straight run between facing sides becomes a step down, with a stub kept on each shape.
    expect(latest().connectors[0].route).toEqual([{ x: 224, y: 100 }, { x: 224, y: 204 }, { x: 376, y: 204 }, { x: 376, y: 100 }])
    expect(screen.getAllByTestId('conn-seg').length).toBeGreaterThan(1)
    // Switching the line type drops the hand-made route.
    fireEvent.click(screen.getByLabelText('Straight line'))
    expect(latest().connectors[0].route).toBeUndefined()
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors[0]).toEqual({ id: 'c1', from: 'a', to: 'b' })
  })

  it('dragging a connector\'s end handle re-attaches it to another shape\'s side', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0), sticky('c', 400, 400)], connectors: [{ id: 'c1', from: 'a', to: 'b' }] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(400, 100)) })
    moveTo(500, 404)
    release(500, 404)
    expect(latest().connectors).toEqual([{ id: 'c1', from: 'a', to: 'c', toSide: 'top' }])
    // A press on the handle that barely moves is a slip, and changes nothing.
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(500, 400)) })
    moveTo(503, 402)
    release(503, 402)
    expect(latest().connectors).toEqual([{ id: 'c1', from: 'a', to: 'c', toSide: 'top' }])
    // Dropped on empty board, the end comes off its shape and stays there.
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(500, 400)) })
    moveTo(900, 700)
    release(900, 700)
    expect(latest().connectors).toEqual([{ id: 'c1', from: 'a', toPt: { x: 900, y: 696 } }])
  })

  it.each(['Colour', 'Border'])('the %s picker wraps its mode row on a phone without shrinking the labels', label => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 100)
    release(100, 100)
    fireEvent.click(screen.getByLabelText(label))
    // On desktop the panel sizes to its content, one line of modes and one
    // row per colour group, rather than to the narrow trigger it hangs from.
    expect(screen.getByTestId('swatch-panel')).toHaveClass('md:w-max')
    const modes = screen.getByTestId('picker-modes')
    // Wraps only on a phone's full-width panel; on desktop the row keeps one
    // line and sets the panel's width, as before.
    expect(modes).toHaveClass('flex-wrap', 'md:flex-nowrap')
    for (const button of within(modes).getAllByRole('radio')) {
      expect(button).toHaveClass('shrink-0', 'md:shrink')
      expect(button).not.toHaveClass('truncate')
    }
  })

  it.each([
    ['Colour', 'rect', 320], ['Border', 'rect', 320], ['Text colour', 'text', 320],
    ['Colour', 'rect', 768], ['Border', 'rect', 768], ['Text colour', 'text', 768],
  ] as const)('the %s picker bounds custom colour scrolling only on a phone (%s, %ipx)', (label, kind, width) => {
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(q => ({
      matches: width < 768 && q.includes('max-width'), media: q, onchange: null,
      addEventListener: () => undefined, removeEventListener: () => undefined,
      addListener: () => undefined, removeListener: () => undefined, dispatchEvent: () => false,
    }))
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: () => void) {}
      observe(target: Element) { observers.set(target, this.callback) }
      disconnect() { for (const [target, callback] of observers) if (callback === this.callback) observers.delete(target) }
      unobserve(target: Element) { observers.delete(target) }
    })
    const rects = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    try {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [{ ...sticky('r', 0, 0, 'Text'), kind }] }} />)
      // Near the top: a text box is only as tall as its one line.
      press(100, 10)
      release(100, 10)
      // A 320x568 phone leaves a 420px canvas starting at y=148. Measure the
      // actual panel top, including the toolbar and its margin, not a fixed guess.
      let height = 420
      let panelTop = 244
      rects.mockImplementation(function () {
        return this.dataset.testid === 'canvas-editor'
          ? new DOMRect(0, 148, width, height)
          : new DOMRect(12, panelTop, width - 24, 450)
      })
      fireEvent.click(screen.getByLabelText(label))
      fireEvent.click(screen.getByLabelText(`${label}: custom colour`))
      const panel = screen.getByTestId('swatch-panel')
      expect(within(panel).getByLabelText('Hex colour')).toBeTruthy()
      expect(screen.getByTestId('custom-square').style.touchAction).toBe('none')
      if (width < 768) {
        expect(panel.style.maxHeight).toBe('324px')
        expect(panel).toHaveClass('overflow-y-auto', 'overscroll-contain', 'touch-pan-y', '[&>*]:shrink-0')
        const background = canvas().style.backgroundPosition
        fireEvent.pointerDown(panel, { ...at(100, 100), pointerType: 'touch' })
        moveTo(100, 160)
        release(100, 160)
        expect(canvas().style.backgroundPosition).toBe(background)
        // Both a resized canvas and a taller/wrapped toolbar change the budget.
        height = 500
        act(() => { observers.get(canvas())?.() })
        expect(panel.style.maxHeight).toBe('404px')
        panelTop = 264
        act(() => { observers.get(screen.getByTestId('canvas-toolbar-place'))?.() })
        expect(panel.style.maxHeight).toBe('384px')
      } else {
        expect(panel.style.maxHeight).toBe('')
        for (const token of ['overflow-y-auto', 'overscroll-contain', 'touch-pan-y', '[&>*]:shrink-0']) expect(panel).not.toHaveClass(token)
        // Desktop observes the canvas for horizontal toolbar/panel placement.
        expect(observers.has(canvas())).toBe(true)
      }
      expect(panel).toHaveClass('md:w-max')
      fireEvent.keyDown(document, { key: 'Escape' })
      expect(observers.has(canvas())).toBe(width >= 768)
    } finally {
      rects.mockRestore()
      media.mockRestore()
      vi.unstubAllGlobals()
    }
  })

  it('the colour picker opens FigJam\'s two rows, and closes on a pick or Escape', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    expect(screen.queryByTestId('swatch-panel')).toBeNull()
    fireEvent.click(screen.getByLabelText('Colour'))
    const panel = screen.getByTestId('swatch-panel')
    // Every offered colour is labelled, alongside the fill modes and custom picker.
    for (const swatches of [STRONG_SWATCHES, LIGHT_SWATCHES]) {
      expect(swatches.length).toBeGreaterThan(0)
      for (const colour of swatches) {
        expect(within(panel).getByRole('button', { name: `Colour: ${swatchName(colour)}` })).toBeTruthy()
      }
    }
    expect(within(panel).getByTestId('picker-modes')).toHaveAttribute('role', 'radiogroup')
    expect(within(panel).getByRole('button', { name: 'Colour: custom colour' })).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Colour: Mint'))
    expect(latest().shapes[0].color).toBe('mint')
    expect(screen.queryByTestId('swatch-panel')).toBeNull()
    fireEvent.click(screen.getByLabelText('Colour'))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('swatch-panel')).toBeNull()
  })

  it('restacks a step only past a shape it overlaps, and to the front or back in one go', () => {
    const b = { ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('far', 2000, 0), sticky('b', 100, 100)] }
    const order = (x: Canvas) => x.shapes.map(s => s.id)
    expect(order(restack(b, new Set(['a']), 'forward'))).toEqual(['far', 'b', 'a'])
    expect(order(restack(b, new Set(['b']), 'backward'))).toEqual(['b', 'a', 'far'])
    expect(order(restack(b, new Set(['b']), 'back'))).toEqual(['b', 'a', 'far'])
    expect(order(restack(b, new Set(['a', 'far']), 'front'))).toEqual(['b', 'a', 'far'])
    // Already on top: forward changes nothing.
    expect(order(restack(b, new Set(['b']), 'forward'))).toEqual(['a', 'far', 'b'])
  })

  it('the toolbar sets a shape\'s fill mode, outline weight and kind, each one undo step', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    fireEvent.click(screen.getByLabelText('Colour'))
    expect(screen.getByRole('radio', { name: 'Fill' }).getAttribute('aria-checked')).toBe('true')
    fireEvent.click(screen.getByRole('radio', { name: 'No fill' }))
    expect(latest().shapes[0].fill).toBe('none')
    const shape = screen.getByTestId('canvas-shape')
    expect(shape.style.background).toContain('transparent')
    fireEvent.click(screen.getByRole('radio', { name: 'Transparent' }))
    expect(latest().shapes[0].fill).toBe('transparent')
    // Back to solid drops the field, so older files stay as they were.
    fireEvent.click(screen.getByRole('radio', { name: 'Fill' }))
    expect(latest().shapes[0].fill).toBeUndefined()
    // The border has its own picker: style, colour and weight.
    fireEvent.click(screen.getByLabelText('Border'))
    expect(screen.getByRole('radio', { name: 'Solid' }).getAttribute('aria-checked')).toBe('true')
    fireEvent.click(screen.getByRole('radio', { name: 'Thick' }))
    expect(latest().shapes[0].weight).toBe('thick')
    // On a sticker the weight is the edge's: thick is 8 wide.
    expect(screen.getByTestId('canvas-shape').style.boxShadow).toContain('8px')
    fireEvent.click(screen.getByRole('radio', { name: 'Dashed' }))
    expect(latest().shapes[0].border).toBe('dashed')
    // Drawn as SVG strokes: each side fitted with whole dashes, the corners solid.
    const outline = screen.getByTestId('dashed-outline')
    expect(outline.querySelectorAll('line')).toHaveLength(4)
    expect(screen.getByTestId('dashed-corners')).toBeTruthy()
    expect(screen.getByTestId('canvas-shape').style.borderStyle).toBe('solid')
    fireEvent.click(screen.getByLabelText('Border: Red'))
    expect(latest().shapes[0].borderColor).toBe('red')
    // The fill keeps its own colour.
    expect(latest().shapes[0].color).toBe('blue')
    fireEvent.click(screen.getByLabelText('Border'))
    fireEvent.click(screen.getByRole('radio', { name: 'White (default)' }))
    expect(latest().shapes[0].borderColor).toBeUndefined()
    // The panel stays open after a mode or the default, like FigJam's.
    fireEvent.click(screen.getByRole('radio', { name: 'None' }))
    expect(latest().shapes[0].border).toBe('none')
    fireEvent.click(screen.getByRole('radio', { name: 'Solid' }))
    expect(latest().shapes[0].border).toBeUndefined()
    fireEvent.keyDown(document, { key: 'Escape' })
    fireEvent.click(screen.getByLabelText('Shape'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Ellipse' }))
    expect(latest().shapes[0]).toMatchObject({ kind: 'ellipse', x: 0, y: 0, w: 240, h: 120, color: 'blue', weight: 'thick' })
    fireEvent.click(screen.getByLabelText('Shape'))
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Sticky note' }))
    expect(latest().shapes[0]).toMatchObject({ kind: 'sticky', w: 240, h: 240 })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].kind).toBe('ellipse')
  })

  it('a solid shape is a sticker whose edge takes the border colour and weight; only dashes bring an outline back', () => {
    const base = { color: 'blue' as const }
    expect(shapeLook(base)).toMatchObject({ fill: '#3FAAFF', border: 'transparent', width: 0, dashed: false, solid: true, sticker: true, edge: '#FFFFFF', edgeWidth: 5 })
    // The border colour and weight paint the edge, black as black; none drops the edge but keeps the lift.
    expect(shapeLook({ ...base, weight: 'thick', borderColor: 'black' })).toMatchObject({ sticker: true, edge: '#1E1E1E', edgeWidth: 8 })
    expect(shapeLook({ ...base, border: 'none' })).toMatchObject({ sticker: true, edgeWidth: 0 })
    // Dashes are an outline, in a deeper shade of the fill.
    expect(shapeLook({ ...base, border: 'dashed', weight: 'thick' })).toMatchObject({ border: '#0B78D6', width: 6, sticker: false })
    // An unfilled or see-through shape keeps its outline: an edge around nothing reads as a hole.
    expect(shapeLook({ ...base, fill: 'transparent' }).sticker).toBe(false)
    expect(shapeLook({ ...base, fill: 'none' })).toMatchObject({ fill: 'transparent', border: '#3FAAFF' })
    expect(shapeLook({ color: 'black', fill: 'none' }).border).toBe('var(--text)')
    expect(shapeLook({ ...base, border: 'dashed', borderColor: 'red' }).border).toBe('#F2573C')
    expect(shapeLook({ ...base, border: 'dashed', weight: 'thin' })).toMatchObject({ dashed: true, width: 2 })
    expect(shapeLook({ ...base, fill: 'none', border: 'none', borderColor: 'red' }).border).toBe('transparent')
  })

  it('dashed outlines are drawn for every kind of shape that has a border, and not for a solid one', () => {
    const shapes: Shape[] = [
      { ...sticky('r', 0, 0), kind: 'rect', border: 'dashed' },
      { ...sticky('e', 300, 0), kind: 'ellipse', border: 'dashed' },
      { ...sticky('s', 600, 0), kind: 'section', fill: 'none', border: 'dashed' },
      { ...sticky('d', 900, 0), kind: 'diamond', border: 'dashed' },
      { ...sticky('x', 1200, 0), kind: 'rect' },
    ]
    render(<Harness initial={{ ...emptyCanvas(), shapes }} />)
    // Sections draw first, then the rectangle, the ellipse and the diamond.
    const outlines = screen.getAllByTestId('dashed-outline')
    expect(outlines).toHaveLength(4)
    expect(outlines.map(o => o.querySelectorAll('line').length)).toEqual([4, 4, 0, 4])
    expect(outlines[2].querySelector('ellipse')).toBeTruthy()
    // The diamond's own polygon is only the fill; its corners get a disc each so none is left open.
    expect(document.querySelector('[data-shape-id="d"] polygon')!.getAttribute('stroke')).toBe('none')
    expect(outlines[3].querySelectorAll('circle')).toHaveLength(4)
  })

  it('dashes fit whole to each side, so a corner always lands on a dash', () => {
    // A 200-unit side at width 3.5: 19.25 dash, 10.5 gap -> 7 dashes and 6 gaps exactly fill it.
    const fit = fitDash(200, 3.5)!.split(' ').map(Number)
    expect(fit[1]).toBeCloseTo(10.5, 10)
    expect(7 * fit[0] + 6 * fit[1]).toBeCloseTo(200, 8)
    // Whatever the length, a whole number of dashes and gaps spans it end to end.
    for (const len of [37, 90, 123.4, 480, 1001]) {
      const [d, g] = fitDash(len, 3.5)!.split(' ').map(Number)
      const n = Math.round((len + g) / (d + g))
      expect(n * d + (n - 1) * g).toBeCloseTo(len, 8)
      expect(d).toBeGreaterThan(g)
    }
    // Too short for two dashes: solid.
    expect(fitDash(20, 3.5)).toBeUndefined()
    const [pd, pg] = ovalDash(100, 60, 3.5)!.split(' ').map(Number)
    const perimeter = Math.PI * (3 * 160 - Math.sqrt((3 * 100 + 60) * (100 + 3 * 60)))
    expect(Math.round(perimeter / (pd + pg)) * (pd + pg)).toBeCloseTo(perimeter, 6)
  })

  it('colour maths: hex in many spellings, a round trip through HSV, a darker border, readable ink', () => {
    expect(toHex('#abc')).toBe('#AABBCC')
    expect(toHex('3fAAff')).toBe('#3FAAFF')
    expect(toHex('#12345')).toBeUndefined()
    expect(toHex('blue')).toBeUndefined()
    expect(toHex(7)).toBeUndefined()
    for (const hex of ['#3FAAFF', '#F2573C', '#000000', '#FFFFFF', '#808080', '#874FFF']) expect(hsvToHex(hexToHsv(hex))).toBe(hex)
    // Darker keeps the hue and loses brightness; white and black stay in range.
    const d = hexToHsv(darker('#FFC83D'))
    expect(d.h).toBeCloseTo(hexToHsv('#FFC83D').h, 0)
    expect(d.v).toBeCloseTo(hexToHsv('#FFC83D').v * 0.78, 1)
    expect(luminance(darker('#FFC83D'))).toBeLessThan(luminance('#FFC83D'))
    expect(darker('#FFFFFF')).toBe('#C7C7C7')
    expect(darker('#000000')).toBe('#000000')
    expect(inkOn('#FFC83D')).toBe('#1F2328')
    expect(inkOn('#1E1E1E')).toBe('#FFFFFF')
    expect(inkOn('#874FFF')).toBe('#FFFFFF')
  })

  it('a custom fill colour picks its own darker border and a readable ink', () => {
    expect(shapeLook({ color: 'blue', hex: '#FFC83D' })).toMatchObject({ fill: '#FFC83D', sticker: true, ink: '#1F2328' })
    expect(shapeLook({ color: 'blue', hex: '#FFC83D', border: 'dashed' }).border).toBe(darker('#FFC83D'))
    expect(shapeLook({ color: 'blue', hex: '#1E2A5E' }).ink).toBe('#FFFFFF')
    // With no fill, the custom colour is the outline itself; a border colour of its own wins over both.
    expect(shapeLook({ color: 'blue', hex: '#FFC83D', fill: 'none' }).border).toBe('#FFC83D')
    expect(shapeLook({ color: 'blue', hex: '#FFC83D', borderHex: '#112233' }).edge).toBe('#112233')
    expect(shapeLook({ color: 'blue', hex: '#FFC83D', borderColor: 'red' }).edge).toBe('#F2573C')
  })

  it('the free colour picker sets a fill colour live, as one undo step, and a swatch swaps it out', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    fireEvent.click(screen.getByLabelText('Colour'))
    fireEvent.click(screen.getByLabelText('Colour: custom colour'))
    const hexField = screen.getByLabelText('Hex colour') as HTMLInputElement
    // Typing shows each valid colour at once...
    fireEvent.focus(hexField)
    fireEvent.change(hexField, { target: { value: '#FFC83D' } })
    expect(latest().shapes[0].hex).toBe('#FFC83D')
    expect(screen.getByTestId('canvas-shape').style.background.toLowerCase()).toBe('#ffc83d')
    fireEvent.change(hexField, { target: { value: '#12AB' } })
    expect(latest().shapes[0].hex).toBe('#FFC83D')
    fireEvent.change(hexField, { target: { value: '1e2a5e' } })
    expect(latest().shapes[0].hex).toBe('#1E2A5E')
    // ...and leaving the field records the whole edit as one undo step.
    fireEvent.blur(hexField)
    expect(reread(serializeCanvas(latest())).shapes[0].hex).toBe('#1E2A5E')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].hex).toBeUndefined()
    expect(latest().shapes[0].color).toBe('blue')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true, shiftKey: true }) })
    expect(latest().shapes[0].hex).toBe('#1E2A5E')
    // A swatch swaps the custom colour out (the panel is still open).
    fireEvent.click(screen.getByLabelText('Colour: Mint'))
    expect(latest().shapes[0]).toMatchObject({ color: 'mint' })
    expect(latest().shapes[0].hex).toBeUndefined()
  })

  it('the square and the hue bar move the colour; the border has a free colour of its own', () => {
    const rect: Shape = { ...sticky('r', 0, 0), kind: 'rect', color: 'blue', hex: '#FF0000', w: 240, h: 120 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect] }} />)
    press(100, 60)
    release(100, 60)
    fireEvent.click(screen.getByLabelText('Border'))
    fireEvent.click(screen.getByLabelText('Border: custom colour'))
    fireEvent.change(screen.getByLabelText('Hex colour'), { target: { value: '#00AA55' } })
    fireEvent.blur(screen.getByLabelText('Hex colour'))
    expect(latest().shapes[0]).toMatchObject({ hex: '#FF0000', borderHex: '#00AA55' })
    // Picking the default gives the sticker its white edge back.
    fireEvent.click(screen.getByRole('radio', { name: 'White (default)' }))
    expect(latest().shapes[0].borderHex).toBeUndefined()
    expect(screen.getByTestId('custom-hue').getAttribute('aria-valuenow')).toBeTruthy()
    expect(screen.getByTestId('custom-square')).toBeTruthy()
  })

  it('sections get no connect dots and are not joined by lines; the dots go once zoomed far out', () => {
    const section: Shape = { id: 'sec', kind: 'section', x: 0, y: 100, w: 500, h: 300, text: 'To do', color: 'smoke' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [section, sticky('a', 600, 100)] }} />)
    const hover = (x: number, y: number) => act(() => { fireEvent.pointerMove(canvas(), at(x, y)) })
    // Hovering or selecting a section (by its label) shows no dots.
    hover(100, 80)
    expect(screen.queryAllByTestId('connect-dot')).toHaveLength(0)
    press(100, 80)
    release(100, 80)
    hover(900, 900)
    expect(screen.queryAllByTestId('connect-dot')).toHaveLength(0)
    // A shape beside it has them, and a line dragged from there passes over the section without joining it.
    press(700, 200)
    release(700, 200)
    hover(900, 900)
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
    act(() => { fireEvent.pointerDown(screen.getAllByTestId('connect-dot')[3], at(586, 200)) })
    moveTo(200, 250)
    release(200, 250)
    // Over the section's body the end stays free, where it was let go.
    expect(latest().connectors).toEqual([{ id: expect.any(String), from: 'a', fromSide: 'left', toPt: { x: 204, y: 252 } }])
    // The connector tool does not start a line from a section's label either: it starts there, free.
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(100, 80)
    moveTo(700, 200)
    release(700, 200)
    expect(latest().connectors[1]).toEqual({ id: expect.any(String), fromPt: { x: 96, y: 84 }, to: 'a' })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors).toEqual([])
    // Zoomed out to just under half, the dots are gone from a shape that has them at 100%.
    fireEvent.click(screen.getByTestId('tool-select'))
    press(700, 200)
    release(700, 200)
    zoomStep('Zoom out')
    zoomStep('Zoom out')
    zoomStep('Zoom out')
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
    zoomStep('Zoom out')
    expect(screen.queryAllByTestId('connect-dot')).toHaveLength(0)
    zoomStep('Zoom in')
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
  })

  it('a selected shape keeps its four connect dots, and they go with the selection', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    press(100, 100)
    release(100, 100)
    act(() => { fireEvent.pointerMove(canvas(), at(900, 900)) })
    expect(screen.getAllByTestId('connect-dot')).toHaveLength(4)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Escape' }) })
    expect(screen.queryAllByTestId('connect-dot')).toHaveLength(0)
  })

  it('marquee selects what it touches, and a selection of mixed kinds shows no toolbar', () => {
    const rect: Shape = { ...sticky('b', 300, 0), kind: 'rect' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), rect, sticky('c', 0, 600)] }} />)
    press(-50, -50)
    moveTo(550, 250)
    release(550, 250)
    expect(screen.queryByTestId('canvas-toolbar-place')).toBeNull()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Delete' }) })
    expect(latest().shapes.map(s => s.id)).toEqual(['c'])
    // One shape selected gets its toolbar back.
    press(100, 700)
    release(100, 700)
    expect(screen.getByTestId('canvas-toolbar-place')).toBeTruthy()
  })

  it('a selection of one kind keeps its toolbar over the whole group, and a pick restyles every shape in it', () => {
    const a: Shape = { ...sticky('a', 0, 300), kind: 'rect', color: 'blue' }
    const b: Shape = { ...sticky('b', 400, 600), kind: 'rect', color: 'green' }
    const c: Shape = { ...sticky('c', 0, 1200) }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b, c] }} />)
    press(100, 400)
    release(100, 400)
    press(500, 700, { shiftKey: true })
    release(500, 700)
    const place = screen.getByTestId('canvas-toolbar-place')
    // Centred on the two rectangles together (world x 0..600 at zoom 1, view +120),
    // above the top of the higher one (world y 300, view +100, less the gap).
    expect(place.style.left).toBe('420px')
    expect(place.style.top).toBe('386px')
    expect(place.style.transform).toBe('translate(-50%, -100%)')
    expect(screen.getByTestId('canvas-toolbar')).toBeTruthy()
    // No single value to show while the colours differ; a pick gives both one.
    fireEvent.click(screen.getByLabelText('Colour'))
    fireEvent.click(screen.getByLabelText('Colour: Mint'))
    expect(latest().shapes.filter(s => s.kind === 'rect').map(s => s.color)).toEqual(['mint', 'mint'])
    expect(latest().shapes.find(s => s.id === 'c')?.color).toBe('yellow')
    // Resize handles stay for a single shape only.
    expect(screen.queryByTestId('handle-se')).toBeNull()
    // Adding a sticky to the rectangles mixes the kinds, and the toolbar goes.
    press(100, 1300, { shiftKey: true })
    release(100, 1300)
    expect(screen.queryByTestId('canvas-toolbar-place')).toBeNull()
  })

  it('a group whose custom colours differ highlights no palette swatch, even when the shapes record the same one underneath', () => {
    const a: Shape = { ...sticky('a', 0, 300), kind: 'rect', color: 'blue', hex: '#FFC83D' }
    const b: Shape = { ...sticky('b', 400, 600), kind: 'rect', color: 'blue', hex: '#112233' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [a, b] }} />)
    press(100, 400)
    release(100, 400)
    press(500, 700, { shiftKey: true })
    release(500, 700)
    fireEvent.click(screen.getByLabelText('Colour'))
    const panel = screen.getByTestId('swatch-panel')
    // Neither rectangle is blue: each shows its own custom colour, so nothing is ringed.
    expect(within(panel).getByRole('button', { name: 'Colour: Blue' }).style.outline).not.toContain('var(--accent)')
    expect(within(panel).getByRole('button', { name: 'Colour: custom colour' }).style.outline).not.toContain('var(--accent)')
  })

  it('several text boxes share the text toolbar, and bold applies to all of them', () => {
    const t1: Shape = { ...sticky('t1', 0, 0, 'one'), kind: 'text', w: 160, h: 40 }
    const t2: Shape = { ...sticky('t2', 0, 200, 'two'), kind: 'text', w: 160, h: 40 }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [t1, t2] }} />)
    press(-50, -50)
    moveTo(200, 300)
    release(200, 300)
    expect(screen.getByTestId('canvas-text-toolbar')).toBeTruthy()
    expect(screen.queryByTestId('canvas-toolbar')).toBeNull()
    fireEvent.click(screen.getByLabelText('Bold'))
    expect(latest().shapes.map(s => s.bold)).toEqual([true, true])
  })

})

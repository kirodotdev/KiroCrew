/**
 * Free lines on the canvas: a line end that is on no shape. Drawn from any
 * point, kept through the file, attached by dropping it on a shape, freed by
 * dragging it off or deleting its shape, and carried by its body.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Connector, type Shape } from '../components/canvas/canvasModel'
import { attach, collapsed, detach, freePoints, joins, sameLine, shifted, touches } from '../components/canvas/connectorEnds'
import { connectorRoute, pointBox } from '../components/canvas/connectorGeometry'
import { copyShapes } from '../components/canvas/canvasEditing'

const sticky = (id: string, x: number, y: number): Shape => ({ id, kind: 'sticky', x, y, w: 200, h: 200, text: '', color: 'yellow' })

const reread = (raw: string): Canvas => {
  const p = parseCanvas(raw)
  if (!p.ok) throw new Error('not a canvas')
  return p.canvas
}

describe('a line end', () => {
  it('attaching and freeing an end replaces that end only, and drops a hand-shaped route', () => {
    const c: Connector = { id: 'c', from: 'a', fromSide: 'right', to: 'b', toSide: 'left', route: [{ x: 1, y: 2 }], dashed: true }
    expect(detach(c, 'to', { x: 10.4, y: 20.6 })).toEqual({ id: 'c', from: 'a', fromSide: 'right', toPt: { x: 10, y: 21 }, dashed: true })
    expect(attach(detach(c, 'from', { x: 0, y: 0 }), 'from', 'z')).toEqual({ id: 'c', from: 'z', to: 'b', toSide: 'left', dashed: true })
  })

  it('moving a free line by its body moves both its points and its route', () => {
    const c: Connector = { id: 'c', fromPt: { x: 0, y: 0 }, toPt: { x: 10, y: 10 }, route: [{ x: 0, y: 0 }] }
    expect(shifted(c, 5, -5)).toEqual({ id: 'c', fromPt: { x: 5, y: -5 }, toPt: { x: 15, y: 5 }, route: [{ x: 5, y: -5 }] })
  })

  it('a line on a deleted shape goes with it, a free end or not', () => {
    const ids = new Set(['a'])
    expect(touches({ id: 'ab', from: 'a', to: 'b' }, ids)).toBe(true)
    expect(touches({ id: 'f', fromPt: { x: 0, y: 0 }, to: 'a' }, ids)).toBe(true)
    expect(touches({ id: 'g', fromPt: { x: 0, y: 0 }, to: 'b' }, ids)).toBe(false)
    expect(touches({ id: 'h', fromPt: { x: 0, y: 0 }, toPt: { x: 1, y: 1 } }, ids)).toBe(false)
  })

  it('a copy carries only lines that run between two copied shapes', () => {
    const b: Canvas = { ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'ab', from: 'a', to: 'b' }, { id: 'f', fromPt: { x: 0, y: 0 }, to: 'a' }] }
    expect(copyShapes(b, new Set(['a', 'b']))!.connectors.map(c => c.id)).toEqual(['ab'])
    expect(joins({ id: 'x', fromPt: { x: 0, y: 0 }, to: 'a' }, new Set(['a']))).toBe(false)
  })

  it('ends on its point, with no gap kept for an edge, and its arrow tip on the point', () => {
    expect(connectorRoute(pointBox({ x: 0, y: 0 }), pointBox({ x: 100, y: 0 }), { line: 'straight' }).d).toBe('M0,0 L100,0')
    // The shape end still stands clear of the sticky's edge and leaves room for nothing at its start.
    expect(connectorRoute(sticky('a', 0, 0), pointBox({ x: 400, y: 100 }), { line: 'straight' }).d).toBe('M212,100 L400,100')
    expect(connectorRoute(pointBox({ x: 0, y: 100 }), sticky('b', 400, 0), { line: 'straight' }).d).toBe('M0,100 L379,100')
    // An elbow and a curve route to a point too.
    expect(connectorRoute(sticky('a', 0, 0), pointBox({ x: 400, y: 300 }), {}).d).toMatch(/ L400,300$/)
    expect(connectorRoute(sticky('a', 0, 0), pointBox({ x: 400, y: 300 }), { line: 'curve' }).d).toMatch(/ 400,300$/)
  })
})

const node = (id: string, x = 0) => ({ id, type: 'text', x, y: 0, width: 200, height: 200, text: '' })

describe('free lines in the file', () => {
  it('go in their own freeLines list, with a point in place of a free end\'s node id, so edges stay valid JSON Canvas', () => {
    const c: Canvas = {
      ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)],
      connectors: [{ id: 'ab', from: 'a', to: 'b' }, { id: 'l', fromPt: { x: -40, y: 10 }, to: 'a', toSide: 'left' }, { id: 'm', fromPt: { x: 0, y: 0 }, toPt: { x: 50, y: 60 }, line: 'straight' }],
    }
    const doc = JSON.parse(serializeCanvas(c))
    expect(doc.edges.map((e: { id: string }) => e.id)).toEqual(['ab'])
    expect(doc.freeLines[0]).toEqual({ id: 'l', fromPoint: { x: -40, y: 10 }, fromEnd: 'none', toNode: 'a', toSide: 'left', toEnd: 'arrow' })
    expect(doc.freeLines[1]).not.toHaveProperty('fromNode')
    expect(reread(serializeCanvas(c)).connectors).toEqual(c.connectors)
  })

  it('a canvas with no free line has no freeLines field', () => {
    const c: Canvas = { ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'ab', from: 'a', to: 'b' }] }
    expect(JSON.parse(serializeCanvas(c))).not.toHaveProperty('freeLines')
    const imported = reread(JSON.stringify({ nodes: [node('a'), node('b', 400)], edges: [], freeLines: [{ id: 'f', fromNode: 'a', toPoint: { x: 1, y: 1 } }] }))
    expect(JSON.parse(serializeCanvas({ ...imported, connectors: [] }))).not.toHaveProperty('freeLines')
  })

  it('reads a start-only arrow with a free end the right way round', () => {
    const doc = { nodes: [node('a')], edges: [], freeLines: [{ id: 'e', fromNode: 'a', fromSide: 'right', fromEnd: 'arrow', toPoint: { x: 500, y: 90 }, toEnd: 'none' }] }
    expect(reread(JSON.stringify(doc)).connectors).toEqual([{ id: 'e', fromPt: { x: 500, y: 90 }, to: 'a', toSide: 'right' }])
  })

  it('drops lines it cannot draw: a point inside edges, a missing node, a bad point; and ignores a side on a free end', () => {
    const doc = {
      nodes: [node('a')],
      edges: [{ id: 'pt', fromNode: 'a', toPoint: { x: 1, y: 2 } }, { id: 'gone', fromNode: 'a', toNode: 'missing' }],
      freeLines: [
        { id: 'bad', fromNode: 'a', toPoint: { x: 'one', y: 2 } },
        { id: 'none', fromNode: 'a' },
        { id: 'lost', fromNode: 'missing', toPoint: { x: 1, y: 2 } },
        { id: 'ok', fromNode: 'a', toPoint: { x: 1, y: 2 }, toSide: 'top' },
      ],
    }
    expect(reread(JSON.stringify(doc)).connectors).toEqual([{ id: 'ok', from: 'a', toPt: { x: 1, y: 2 } }])
  })

  it('a freeLines field that is not a list makes the document unreadable, and an id shared with an edge gets a fresh one', () => {
    expect(parseCanvas(JSON.stringify({ nodes: [], edges: [], freeLines: {} })).ok).toBe(false)
    const c = reread(JSON.stringify({ nodes: [node('a'), node('b', 400)], edges: [{ id: 'x', fromNode: 'a', toNode: 'b' }], freeLines: [{ id: 'x', fromNode: 'a', toPoint: { x: 1, y: 1 } }] }))
    expect(new Set(c.connectors.map(k => k.id)).size).toBe(2)
  })

  it('an imported free line is written back unchanged, and goes when the shape it is on is deleted', () => {
    const line = { id: 'e', fromNode: 'a', toPoint: { x: 500, y: 90 }, plugin: true }
    const c = reread(JSON.stringify({ nodes: [node('a')], edges: [], freeLines: [line] }))
    expect(JSON.parse(serializeCanvas(c)).freeLines).toEqual([line])
    expect(JSON.parse(serializeCanvas({ ...c, shapes: [] }))).not.toHaveProperty('freeLines')
  })

  it('a line moves between the lists as its ends attach and free, keeping the fields Kiro does not use', () => {
    const c = reread(JSON.stringify({
      nodes: [node('a'), node('b', 400)],
      edges: [{ id: 'ab', fromNode: 'a', toNode: 'b', plugin: 1 }],
      freeLines: [{ id: 'f', fromPoint: { x: 50, y: 400 }, fromSide: 'left', toNode: 'b', extra: 2 }],
    }))
    const [ab, f] = c.connectors
    // Freed: out of edges, into freeLines, with its own fields.
    const freed = JSON.parse(serializeCanvas({ ...c, connectors: [detach(ab, 'to', { x: 900, y: 50 }), f] }))
    expect(freed.edges).toEqual([])
    expect(freed.freeLines).toContainEqual({ id: 'ab', fromNode: 'a', toPoint: { x: 900, y: 50 }, plugin: 1 })
    // Attached: into edges, written whole, so a side the reader ignored on the free end is not kept.
    const joined = JSON.parse(serializeCanvas({ ...c, connectors: [ab, attach(f, 'from', 'a')] }))
    expect(joined).not.toHaveProperty('freeLines')
    expect(joined.edges).toContainEqual({ id: 'f', fromNode: 'a', toNode: 'b', extra: 2 })
  })
})

describe('free lines in the editor', () => {
  function Harness({ initial }: { initial: Canvas }) {
    const [board, setBoard] = useState(initial)
    ;(Harness as unknown as { last: Canvas }).last = board
    return (
      <div style={{ width: 1200, height: 800 }}>
        <CanvasEditor canvas={board} onChange={setBoard} />
      </div>
    )
  }
  const latest = () => (Harness as unknown as { last: Canvas }).last
  const canvas = () => screen.getByTestId('canvas-editor')
  /** World = screen minus the starting view offset (120, 100) at zoom 1. */
  const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })
  const press = (x: number, y: number) => act(() => { fireEvent.pointerDown(canvas(), at(x, y)) })
  const moveTo = (x: number, y: number) => act(() => { fireEvent.pointerMove(window, at(x, y)) })
  const release = (x: number, y: number) => act(() => { fireEvent.pointerUp(window, at(x, y)) })
  const undo = () => act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })

  it('the line tool draws a straight line between two empty points, its ends on the grid; a click draws nothing', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(100, 100)
    release(103, 101)
    expect(latest().connectors).toEqual([])
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(100, 100)
    moveTo(300, 160)
    release(300, 160)
    expect(latest().connectors).toEqual([{ id: expect.any(String), fromPt: { x: 96, y: 96 }, toPt: { x: 300, y: 156 }, line: 'straight' }])
    expect(screen.getByTestId('canvas-connector').dataset.line).toBe('straight')
  })

  it('a click with the line tool beside a shape draws nothing, though it lands within a side dot\'s reach', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(210, 100)
    release(210, 100)
    expect(latest().connectors).toEqual([])
  })

  it('a click on a free end\'s handle beside a shape leaves it free', () => {
    const line: Connector = { id: 'l', fromPt: { x: 0, y: 500 }, toPt: { x: 210, y: 100 }, line: 'straight' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)], connectors: [line] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(105, 300)) })
    release(105, 300)
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(210, 100)) })
    release(211, 101)
    expect(latest().connectors).toEqual([line])
  })

  it('a line released back inside the shape it starts from draws nothing', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(60, 60)
    moveTo(140, 140)
    release(140, 140)
    expect(latest().connectors).toEqual([])
  })

  it('an end dragged onto the shape the other end is on keeps the line as it was', () => {
    const ab: Connector = { id: 'ab', from: 'a', to: 'b' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [ab] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(400, 100)) })
    moveTo(100, 150)
    release(100, 150)
    expect(latest().connectors).toEqual([ab])
  })

  it('a canvas holding only free lines does not show the blank-canvas hint, and its free points count toward its extent', () => {
    const line: Connector = { id: 'l', fromPt: { x: 2000, y: 1500 }, toPt: { x: 2400, y: 1700 }, line: 'straight' }
    render(<Harness initial={{ ...emptyCanvas(), connectors: [line] }} />)
    expect(screen.queryByText('A blank canvas')).toBeNull()
    expect(freePoints([line, { id: 'x', from: 'a', to: 'b' }])).toEqual([{ x: 2000, y: 1500 }, { x: 2400, y: 1700 }])
  })

  it('the line tool from empty canvas onto a shape attaches the end it lands on', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('b', 400, 0)] }} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(0, 100)
    moveTo(500, 100)
    release(500, 100)
    expect(latest().connectors).toEqual([{ id: expect.any(String), fromPt: { x: 0, y: 96 }, to: 'b' }])
  })

  it('a line dragged from a connect dot onto empty canvas keeps its end there', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0)] }} />)
    act(() => { fireEvent.pointerMove(canvas(), at(100, 100)) })
    act(() => { fireEvent.pointerDown(screen.getAllByTestId('connect-dot')[1], at(214, 100)) })
    moveTo(600, 300)
    release(600, 300)
    expect(latest().connectors).toEqual([{ id: expect.any(String), from: 'a', fromSide: 'right', toPt: { x: 600, y: 300 } }])
  })

  it('a free end dropped on a shape attaches to it', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('b', 400, 0)], connectors: [{ id: 'l', fromPt: { x: 0, y: 500 }, toPt: { x: 100, y: 500 }, line: 'straight' }] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(50, 500)) })
    release(50, 500)
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(100, 500)) })
    moveTo(500, 100)
    release(500, 100)
    expect(latest().connectors).toEqual([{ id: 'l', fromPt: { x: 0, y: 500 }, to: 'b', line: 'straight' }])
  })

  it('a free line moves by its body as one undo step, its start on the grid; a line on a shape does not', () => {
    const free: Connector = { id: 'l', fromPt: { x: 0, y: 504 }, toPt: { x: 200, y: 504 }, line: 'straight' }
    const half: Connector = { id: 'h', fromPt: { x: 0, y: 700 }, to: 'b' }
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [free, { id: 'ab', from: 'a', to: 'b' }, half] }} />)
    const [line, joined, onShape] = screen.getAllByTestId('canvas-connector')
    act(() => { fireEvent.pointerDown(line, at(100, 504)) })
    moveTo(150, 564)
    release(150, 564)
    expect(latest().connectors[0]).toEqual({ ...free, fromPt: { x: 48, y: 564 }, toPt: { x: 248, y: 564 } })
    undo()
    expect(latest().connectors[0]).toEqual(free)
    for (const [el, from] of [[joined, at(300, 100)], [onShape, at(200, 400)]] as const) {
      act(() => { fireEvent.pointerDown(el, from) })
      moveTo(350, 200)
      release(350, 200)
    }
    expect(latest().connectors.slice(1)).toEqual([{ id: 'ab', from: 'a', to: 'b' }, half])
  })

  it('deleting a shape deletes its lines, free lines on it included, keeps the rest, and undo brings them back', () => {
    const free: Connector = { id: 'f', fromPt: { x: 0, y: 600 }, toPt: { x: 200, y: 600 } }
    const initial: Canvas = {
      ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)],
      connectors: [{ id: 'ab', from: 'a', to: 'b' }, { id: 'fa', fromPt: { x: 0, y: 400 }, to: 'a' }, free],
    }
    render(<Harness initial={initial} />)
    press(100, 100)
    release(100, 100)
    act(() => { fireEvent.keyDown(canvas(), { key: 'Delete' }) })
    expect(latest().shapes.map(s => s.id)).toEqual(['b'])
    expect(latest().connectors).toEqual([free])
    undo()
    expect(latest()).toEqual(initial)
  })

  it('a short drag whose two ends snap onto one grid point draws nothing', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(91, 96)
    moveTo(101, 96)
    release(101, 96)
    expect(latest().connectors).toEqual([])
  })

  it('a free end dropped onto the other end\'s point leaves the line as it was', () => {
    const line: Connector = { id: 'l', fromPt: { x: 0, y: 504 }, toPt: { x: 204, y: 504 }, line: 'straight' }
    render(<Harness initial={{ ...emptyCanvas(), connectors: [line] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(102, 504)) })
    release(102, 504)
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-to'), at(204, 504)) })
    moveTo(2, 502)
    release(2, 502)
    expect(latest().connectors).toEqual([line])
  })

  it('an end dropped back on the dot it was on records nothing', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'c1', from: 'a', fromSide: 'right', to: 'b', dashed: true }] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    const before = latest().connectors
    act(() => { fireEvent.pointerDown(screen.getByTestId('conn-end-from'), at(200, 100)) })
    moveTo(210, 100)
    release(210, 100)
    expect(latest().connectors).toBe(before)
    expect(sameLine({ id: 'x', from: 'a', to: 'b' }, { to: 'b', id: 'x', from: 'a' })).toBe(true)
  })

  it('two shapes edge to edge can still be joined, though their facing anchors meet', () => {
    expect(collapsed({ id: 'ab', from: 'a', to: 'b' }, new Map([['a', sticky('a', 0, 0)], ['b', sticky('b', 200, 0)]]))).toBe(false)
  })

  it('a free end held off the grid with Ctrl lands exactly where it is let go', () => {
    render(<Harness initial={emptyCanvas()} />)
    fireEvent.click(screen.getByTestId('tool-connector'))
    press(100, 100)
    act(() => { fireEvent.pointerMove(window, { ...at(305, 161), ctrlKey: true }) })
    act(() => { fireEvent.pointerUp(window, { ...at(305, 161), ctrlKey: true }) })
    expect(latest().connectors).toEqual([{ id: expect.any(String), fromPt: { x: 100, y: 100 }, toPt: { x: 305, y: 161 }, line: 'straight' }])
  })
})

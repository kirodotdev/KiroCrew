/**
 * The canvas pen: a press and drag draws one smoothed stroke, kept in the file's
 * added top-level `strokes` list; a stroke is selected on its own, moved,
 * recoloured, thickened and deleted; a board without strokes saves as before.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'
import { strokePath } from '../components/canvas/canvasStrokes'

const reread = (raw: string): Canvas => {
  const p = parseCanvas(raw)
  if (!p.ok) throw new Error('not a canvas')
  return p.canvas
}

const node = { id: 'a', type: 'text', x: 0, y: 0, width: 200, height: 200, text: 'hi' }

describe('pen strokes in the file', () => {
  it('a stroke saves in the strokes list and reads back; a board with none has no strokes field', () => {
    const c: Canvas = { ...emptyCanvas(), strokes: [{ id: 'p1', points: [{ x: 0, y: 0 }, { x: 10.25, y: -4 }, { x: 30, y: 5 }], color: 'red', weight: 'thick' }] }
    const doc = JSON.parse(serializeCanvas(c))
    expect(doc.strokes).toEqual([{ id: 'p1', points: '0,0 10.3,-4 30,5', swatch: 'red', weight: 'thick' }])
    expect(reread(serializeCanvas(c)).strokes).toEqual([{ id: 'p1', points: [{ x: 0, y: 0 }, { x: 10.3, y: -4 }, { x: 30, y: 5 }], color: 'red', weight: 'thick' }])
    expect(JSON.parse(serializeCanvas(emptyCanvas()))).not.toHaveProperty('strokes')
    // An imported board with no strokes writes back exactly as the file had it.
    const raw = JSON.stringify({ kirocanvas: 1, extra: { k: 1 }, nodes: [node], edges: [] }, null, 1)
    expect(serializeCanvas(reread(raw))).toBe(raw)
  })

  it('deleting the last stroke removes the field; untouched and unreadable entries and a foreign non-list value are kept', () => {
    const keep = { id: 'k', points: '1,1 2,2', plugin: 7 }
    const bad = { id: 'b', points: '1,1' }
    const c = reread(JSON.stringify({ nodes: [node], edges: [], strokes: [{ id: 'x', points: '0,0 5,5' }, keep, bad] }))
    expect(c.strokes?.map(s => s.id)).toEqual(['x', 'k'])
    expect(JSON.parse(serializeCanvas({ ...c, strokes: c.strokes!.filter(s => s.id !== 'x') })).strokes).toEqual([keep, bad])
    const only = reread(JSON.stringify({ nodes: [node], edges: [], strokes: [{ id: 'x', points: '0,0 5,5' }] }))
    expect(JSON.parse(serializeCanvas(reread(serializeCanvas({ ...only, strokes: [] }))))).not.toHaveProperty('strokes')
    const foreign = reread(JSON.stringify({ nodes: [node], edges: [], strokes: { by: 'another app' } }))
    expect(foreign.strokes).toBeUndefined()
    expect(JSON.parse(serializeCanvas(foreign)).strokes).toEqual({ by: 'another app' })
  })
})

describe('the pen in the editor', () => {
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
  const moveTo = (x: number, y: number) => act(() => { fireEvent.pointerMove(window, at(x, y)) })
  const release = (x: number, y: number) => act(() => { fireEvent.pointerUp(window, at(x, y)) })
  const key = (k: string, extra: Record<string, boolean> = {}) => act(() => { fireEvent.keyDown(canvas(), { key: k, ...extra }) })
  const sticky: Shape = { id: 's', kind: 'sticky', x: 0, y: 0, w: 200, h: 200, text: '', color: 'yellow' }

  it('draws one smoothed stroke over a shape and stays the tool; a click draws nothing', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky] }} />)
    fireEvent.click(screen.getByTestId('tool-pen'))
    act(() => { fireEvent.pointerDown(canvas(), at(40, 40)) })
    release(40, 40)
    expect(latest().strokes).toBeUndefined()
    act(() => { fireEvent.pointerDown(canvas(), at(40, 40)) })
    moveTo(80, 60)
    moveTo(120, 50)
    moveTo(121, 50)
    release(160, 90)
    expect(latest().strokes).toEqual([{ id: expect.any(String), points: [{ x: 40, y: 40 }, { x: 80, y: 60 }, { x: 120, y: 50 }] }])
    expect(latest().shapes).toEqual([sticky])
    const drawn = screen.getByTestId('canvas-stroke').querySelectorAll('path')
    expect(drawn[drawn.length - 1].getAttribute('d')).toBe(strokePath(latest().strokes![0].points))
    expect(screen.getByTestId('tool-pen').getAttribute('aria-pressed')).toBe('true')
    // Two quick pen presses over the sticky do not open its text.
    act(() => { fireEvent.doubleClick(canvas(), at(50, 50)) })
    expect(screen.queryByTestId('canvas-shape-editor')).toBeNull()
  })

  it('a board whose strokes field is not a list offers no pen, so nothing overwrites it', () => {
    render(<Harness initial={reread(JSON.stringify({ nodes: [node], edges: [], strokes: { by: 'another app' } }))} />)
    expect(screen.queryByTestId('tool-pen')).toBeNull()
    key('p')
    expect(screen.getByTestId('tool-select').getAttribute('aria-pressed')).toBe('true')
    act(() => { fireEvent.pointerDown(canvas(), at(400, 400)) })
    moveTo(450, 450)
    release(450, 450)
    expect(JSON.parse(serializeCanvas(latest())).strokes).toEqual({ by: 'another app' })
  })

  it('a stroke is selected on its own, moved, recoloured, thickened and deleted, each one undo step', () => {
    const points = [{ x: 300, y: 300 }, { x: 400, y: 340 }]
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky], strokes: [{ id: 'p', points }] }} />)
    // Selecting the sticky first: picking the stroke lets the sticky go.
    act(() => { fireEvent.pointerDown(canvas(), at(100, 100)) })
    release(100, 100)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-stroke'), at(350, 320)) })
    moveTo(370, 340)
    release(370, 340)
    expect(latest().strokes).toEqual([{ id: 'p', points: [{ x: 320, y: 320 }, { x: 420, y: 360 }] }])
    expect(screen.queryAllByTestId('handle-se')).toHaveLength(0)
    fireEvent.click(screen.getByRole('radio', { name: 'Thick' }))
    fireEvent.click(screen.getByLabelText('Colour'))
    fireEvent.click(screen.getByLabelText('Colour: Red'))
    expect(latest().strokes).toEqual([{ id: 'p', points: [{ x: 320, y: 320 }, { x: 420, y: 360 }], weight: 'thick', color: 'red' }])
    key('Delete')
    expect(latest().strokes).toEqual([])
    expect(latest().shapes).toEqual([sticky])
    key('z', { metaKey: true })
    key('z', { metaKey: true })
    key('z', { metaKey: true })
    key('z', { metaKey: true })
    expect(latest().strokes).toEqual([{ id: 'p', points }])
  })

  it('a double-click or right-click on a selected stroke over a sticky leaves the sticky alone', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [sticky], strokes: [{ id: 'p', points: [{ x: 50, y: 50 }, { x: 150, y: 150 }] }] }} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-stroke'), at(100, 100)) })
    release(100, 100)
    act(() => { fireEvent.doubleClick(screen.getByTestId('canvas-stroke'), at(100, 100)) })
    expect(screen.queryByTestId('canvas-shape-editor')).toBeNull()
    expect(screen.queryByTestId('canvas-stroke-toolbar')).not.toBeNull()
    act(() => { fireEvent.contextMenu(screen.getByTestId('canvas-stroke'), at(100, 100)) })
    expect(screen.queryByTestId('canvas-stroke-toolbar')).not.toBeNull()
    expect(screen.queryAllByTestId('handle-se')).toHaveLength(0)
  })
})

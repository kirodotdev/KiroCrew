/**
 * A label on a line: the pill's geometry, the JSON Canvas `label` field, and the
 * ways to open the field and keep or drop what was typed.
 */
import { describe, it, expect } from 'vitest'
import { act, createEvent, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'
import { clearOfLabel, labelSize, routeMidpoint } from '../components/canvas/ConnectorLabel'
import { labelFrom } from '../components/canvas/ConnectorLabelEditor'

/** A press stamped with a fixed time, so the gap between two presses is pinned and not the clock's. */
const pressAt = (el: Element, init: object, time: number) => {
  const ev = createEvent.pointerDown(el, init)
  Object.defineProperty(ev, 'timeStamp', { value: time })
  fireEvent(el, ev)
}

const sticky = (id: string, x: number, y: number): Shape => ({ id, kind: 'sticky', x, y, w: 200, h: 200, text: '', color: 'yellow' })
const board = (label?: string): Canvas => ({
  ...emptyCanvas(), shapes: [sticky('a', 0, 0), sticky('b', 400, 0)], connectors: [{ id: 'c1', from: 'a', to: 'b', ...(label ? { label } : {}) }],
})

describe('line label geometry', () => {
  it('the midpoint is halfway along the whole path, not the middle point', () => {
    expect(routeMidpoint([])).toEqual({ x: 0, y: 0 })
    expect(routeMidpoint([{ x: 0, y: 0 }, { x: 100, y: 0 }])).toEqual({ x: 50, y: 0 })
    expect(routeMidpoint([{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 90 }])).toEqual({ x: 10, y: 40 })
  })

  it('the pill grows with its longest line and its line count', () => {
    expect(labelSize('yes').h).toBe(18)
    expect(labelSize('yes, always').w).toBeGreaterThan(labelSize('yes').w)
    expect(labelSize('a\nb').h).toBeGreaterThan(18)
    // Full-width glyphs take about one em each, so the pill holds them.
    expect(labelSize('条件を満たす').w).toBeGreaterThan(labelSize('abcdef').w)
  })

  it('a handle sits mid-segment unless the label is on it, then clear of the label, along the segment and inside it', () => {
    const p = { x: 0, y: 0 }
    const q = { x: 100, y: 0 }
    expect(clearOfLabel(p, q, null, 20)).toEqual({ x: 50, y: 0 })
    expect(clearOfLabel(p, q, { x: 50, y: 40 }, 20)).toEqual({ x: 50, y: 0 })
    expect(clearOfLabel(p, q, { x: 150, y: 0 }, 20)).toEqual({ x: 50, y: 0 })
    expect(clearOfLabel(p, q, { x: 40, y: 0 }, 20)).toEqual({ x: 60, y: 0 })
    expect(clearOfLabel(p, q, { x: 90, y: 0 }, 20)).toEqual({ x: 70, y: 0 })
    // A long label cannot push the handle onto an end handle.
    expect(clearOfLabel(p, q, { x: 40, y: 0 }, 80, 24)).toEqual({ x: 76, y: 0 })
    expect(clearOfLabel(p, q, { x: 90, y: 0 }, 80, 24)).toEqual({ x: 24, y: 0 })
    // Each side is tried against the room left by the margin: 110 along a 150 long segment goes back, not forward.
    expect(clearOfLabel({ x: 0, y: 0 }, { x: 150, y: 0 }, { x: 110, y: 0 }, 36, 24).x).toBeCloseTo(74)
  })

  it('an empty or blank field means no label', () => {
    expect(labelFrom('  yes ')).toBe('yes')
    expect(labelFrom('   ')).toBeUndefined()
  })
})

describe('line label in the file', () => {
  it('is written as the edge label, read back, and left out when unset', () => {
    const doc = JSON.parse(serializeCanvas(board('yes')))
    expect(doc.edges[0].label).toBe('yes')
    const p = parseCanvas(serializeCanvas(board('yes')))
    expect(p.ok && p.canvas.connectors[0].label).toBe('yes')
    expect(JSON.parse(serializeCanvas(board()))).not.toHaveProperty('edges.0.label')
  })

  it('is kept on a free line, and a blank label in a file is ignored', () => {
    const c: Canvas = { ...emptyCanvas(), shapes: [sticky('a', 0, 0)], connectors: [{ id: 'f', fromPt: { x: -50, y: 0 }, to: 'a', label: 'in' }] }
    expect(JSON.parse(serializeCanvas(c)).freeLines[0].label).toBe('in')
    const blank = parseCanvas(JSON.stringify({ nodes: [{ id: 'a', type: 'text', x: 0, y: 0, width: 9, height: 9, text: '' }, { id: 'b', type: 'text', x: 99, y: 0, width: 9, height: 9, text: '' }], edges: [{ id: 'e', fromNode: 'a', toNode: 'b', label: '  ' }] }))
    expect(blank.ok && blank.canvas.connectors[0].label).toBeUndefined()
  })
})

describe('typing a line label', () => {
  function Harness({ initial }: { initial: Canvas }) {
    const [b, setB] = useState(initial)
    ;(Harness as unknown as { last: Canvas }).last = b
    return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={b} onChange={setB} /></div>
  }
  const latest = () => (Harness as unknown as { last: Canvas }).last
  const canvas = () => screen.getByTestId('canvas-editor')
  const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })
  const field = () => screen.getByTestId('canvas-connector-label-input') as HTMLInputElement
  const selectLine = () => act(() => { pressAt(screen.getByTestId('canvas-connector'), at(300, 100), 1000) })
  const type = (v: string) => fireEvent.change(field(), { target: { value: v } })

  it('double-click opens the field; Enter keeps the trimmed text and the pill shows it', () => {
    render(<Harness initial={board()} />)
    fireEvent.doubleClick(screen.getByTestId('canvas-connector'), at(300, 100))
    type('  yes  ')
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(latest().connectors[0].label).toBe('yes')
    expect(screen.queryByTestId('canvas-connector-label-input')).toBeNull()
    expect(screen.getByTestId('canvas-connector-label').textContent).toBe('yes')
  })

  it('the toolbar button and Enter open the field with the current label; the pill is hidden under it', () => {
    render(<Harness initial={board('no')} />)
    selectLine()
    fireEvent.click(screen.getByLabelText('Line label', { selector: 'button' }))
    expect(field().value).toBe('no')
    expect(screen.queryByTestId('canvas-connector-label')).toBeNull()
    fireEvent.keyDown(field(), { key: 'Escape' })
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    expect(field().value).toBe('no')
  })

  it('Escape leaves the label as it was; a click away keeps the text; an empty field removes the label', () => {
    render(<Harness initial={board('no')} />)
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('maybe')
    fireEvent.keyDown(field(), { key: 'Escape' })
    expect(latest().connectors[0].label).toBe('no')
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('maybe')
    fireEvent.blur(field())
    expect(latest().connectors[0].label).toBe('maybe')
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('')
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(latest().connectors[0].label).toBeUndefined()
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors[0].label).toBe('maybe')
  })

  it('leaving the field untouched keeps a multi-line label from a file as it is', () => {
    const c = board('yes\nno')
    render(<Harness initial={c} />)
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    fireEvent.blur(field())
    expect(latest().connectors[0].label).toBe('yes\nno')
  })

  it('Enter hands focus back to the canvas, a click away does not take it', () => {
    render(<Harness initial={board()} />)
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(document.activeElement).toBe(canvas())
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    const other = document.createElement('input')
    document.body.appendChild(other)
    other.focus()
    expect(document.activeElement).toBe(other)
    other.remove()
  })

  it('a double-click on a shape\'s text edits the shape, not a line passing under it', () => {
    render(<Harness initial={board()} />)
    const text = screen.getAllByTestId('canvas-shape')[0]
    fireEvent.doubleClick(text, at(100, 100))
    expect(screen.queryByTestId('canvas-connector-label-input')).toBeNull()
  })

  it('a press on the pill selects its line, so a double-click on the pill opens the field', () => {
    render(<Harness initial={board('yes, always')} />)
    const rect = screen.getByTestId('canvas-connector-label').querySelector('rect')!
    expect(rect.style.pointerEvents).toBe('all')
    act(() => { pressAt(rect, at(300, 100), 1000) })
    expect(screen.getByTestId('canvas-connector-label')).toBeTruthy()
    expect(screen.getAllByTestId('conn-seg').length).toBeGreaterThan(0)
  })

  it('a label being typed is already in the document, so the leave guards see it; Escape puts it back, and the edit is one undo step', () => {
    render(<Harness initial={board('no')} />)
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('m')
    type('maybe')
    expect(latest().connectors[0].label).toBe('maybe')
    fireEvent.keyDown(field(), { key: 'Escape' })
    expect(latest().connectors[0].label).toBe('no')
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('y')
    type('yes')
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(latest().connectors[0].label).toBe('yes')
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors[0].label).toBe('no')
  })

  it('something changed while a label was open is kept when the label edit ends', () => {
    render(<Harness initial={board('no')} />)
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    type('maybe')
    // The line is deselected from outside (an image dropped on, say): the field goes without a blur.
    act(() => { fireEvent.keyDown(canvas(), { key: 'Escape' }) })
    expect(screen.queryByTestId('canvas-connector-label-input')).toBeNull()
    selectLine()
    act(() => { fireEvent.keyDown(canvas(), { key: 'Enter' }) })
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(latest().connectors[0].label).toBe('maybe')
    expect(latest().shapes).toHaveLength(2)
    // The typing that ended with no blur is still one undo step.
    act(() => { fireEvent.keyDown(canvas(), { key: 'z', metaKey: true }) })
    expect(latest().connectors[0].label).toBe('no')
  })

  it('two quick presses released in place open the field', () => {
    render(<Harness initial={board()} />)
    selectLine()
    act(() => { pressAt(screen.getByTestId('conn-seg'), at(300, 100), 1100) })
    act(() => { fireEvent.pointerUp(window, at(300, 100)) })
    expect(field()).toBeTruthy()
  })

  it('a quick press that drags the handle reshapes the line and opens nothing', () => {
    render(<Harness initial={board()} />)
    selectLine()
    act(() => { pressAt(screen.getByTestId('conn-seg'), at(300, 100), 1100) })
    act(() => { fireEvent.pointerMove(window, at(300, 203)) })
    act(() => { fireEvent.pointerUp(window, at(300, 203)) })
    expect(screen.queryByTestId('canvas-connector-label-input')).toBeNull()
    expect(latest().connectors[0].route).toBeDefined()
  })

  it('the segment handle moves clear of the pill', () => {
    render(<Harness initial={board('yes')} />)
    selectLine()
    const left = parseFloat(screen.getByTestId('conn-seg').style.left)
    // Without a label the 24px-wide handle is centred on the segment's middle.
    expect(Math.abs(left + 12 - (212 + 188) / 2 - 120)).toBeGreaterThan(20)
  })
})

describe('line label and the next gesture', () => {
  function Harness({ initial }: { initial: Canvas }) {
    const [b, setB] = useState(initial)
    ;(Harness as unknown as { last: Canvas }).last = b
    return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={b} onChange={setB} /></div>
  }
  const latest = () => (Harness as unknown as { last: Canvas }).last
  const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })

  it('pressing elsewhere keeps the typed label, and undoing the next drag leaves it', () => {
    render(<Harness initial={board()} />)
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-connector'), at(300, 100)) })
    fireEvent.click(screen.getByLabelText('Line label', { selector: 'button' }))
    fireEvent.change(screen.getByTestId('canvas-connector-label-input'), { target: { value: 'yes' } })
    const canvas = screen.getByTestId('canvas-editor')
    act(() => { fireEvent.pointerDown(canvas, at(100, 100)) })
    act(() => { fireEvent.pointerMove(window, at(100, 160)) })
    act(() => { fireEvent.pointerUp(window, at(100, 160)) })
    expect(latest().connectors[0].label).toBe('yes')
    expect(latest().shapes[0].y).toBeGreaterThan(0)
    act(() => { fireEvent.keyDown(canvas, { key: 'z', metaKey: true }) })
    expect(latest().shapes[0].y).toBe(0)
    expect(latest().connectors[0].label).toBe('yes')
  })

  it('a curve\'s label sits on the curve, not on its control polygon', () => {
    const pts = [{ x: 0, y: 0 }, { x: 400, y: 0 }, { x: 400, y: 1000 }, { x: 0, y: 1000 }]
    expect(routeMidpoint(pts, true)).toEqual({ x: 300, y: 500 })
    expect(routeMidpoint(pts)).not.toEqual({ x: 300, y: 500 })
  })
})

it('sizes a label with a huge number of lines without overflowing the call stack', () => {
  expect(labelSize('a\n'.repeat(200000)).w).toBeGreaterThan(0)
})

/**
 * Alignment and spacing guides: the geometry that finds them, and the editor
 * snapping a moved shape to them, drawing them, and dropping them on release.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'
import { gapPath, guidesFor, inView, snapDelta } from '../components/canvas/canvasGuides'

const box = (x: number, y: number, w = 100, h = 100) => ({ x, y, w, h })

describe('guide geometry', () => {
  it('snaps an edge or the centre to the nearest edge or centre within reach, and to nothing beyond it', () => {
    expect(snapDelta(box(203, 500), [box(0, 0)], 6)).toEqual({ dx: null, dy: null })
    expect(snapDelta(box(103, 500), [box(0, 0)], 6)).toEqual({ dx: -3, dy: null })
    // A centre or an edge, whichever is nearest: 47 is 3 short of the other's centre line at 50.
    expect(snapDelta(box(47, 300), [box(0, 0)], 6).dx).toBe(3)
    expect(snapDelta(box(0, 106), [box(300, 0)], 6)).toEqual({ dx: null, dy: -6 })
  })

  it('only the given anchors take part, so a resize moves the dragged side alone', () => {
    expect(snapDelta(box(0, 0, 103, 103), [box(0, 0, 100, 100)], 6, [1], [])).toEqual({ dx: -3, dy: null })
    expect(snapDelta(box(2, 0, 103, 103), [box(0, 0, 100, 100)], 6, [1], [])).toEqual({ dx: -5, dy: null })
  })

  it('draws one line through the dragged shape and every shape it lines up with', () => {
    const g = guidesFor(box(0, 300), [box(0, 0), box(0, 600)])
    expect(g.lines).toContainEqual({ axis: 'x', at: 0, from: 0, to: 700 })
    expect(g.lines.filter(l => l.axis === 'x' && l.at === 0)).toHaveLength(1)
  })

  it('snaps to an equal gap and marks both gaps', () => {
    const others = [box(0, 0), box(150, 0)] // gap 50
    expect(snapDelta(box(305, 0), others, 6, [0, 1], [], true).dx).toBe(-5)
    const g = guidesFor(box(300, 0), others, [], [], true)
    expect(g.gaps).toEqual([{ axis: 'x', from: 100, to: 150, at: 112 }, { axis: 'x', from: 250, to: 300, at: 112 }])
    // Centred between two shapes.
    expect(snapDelta(box(150, 0, 40, 100), [box(0, 0), box(250, 0)], 6, [], [], true).dx).toBe(5)
  })

  it('never offers an equal-gap spot that lands on a neighbour', () => {
    // Gaps 30 and 100: beside B at the 100 gap would sit on A.
    const row = [box(0, 0), box(130, 0, 70, 100), box(300, 0)]
    expect(snapDelta(box(-20, 0, 50, 100), row, 6, [], [], true).dx).toBeNull()
  })

  it('spaces a shape inside a section: the section that holds it is no neighbour and blocks no spot', () => {
    // Section 0..600; A 24..124 and B 170..270 are 46 apart; a 100-wide card at 318 is 2 off the equal gap at 316.
    const others = [box(0, 0, 600, 200), box(24, 20), box(170, 20)]
    expect(snapDelta(box(318, 20), others, 6, [], [], true).dx).toBe(-2)
    const g = guidesFor(box(316, 20), others, [], [], true)
    expect(g.gaps.map(m => [m.from, m.to])).toEqual([[124, 170], [270, 316]])
    // A section beside the card, not around it, still counts as a shape in the row.
    expect(snapDelta(box(318, 20), [box(420, 0, 100, 200), box(24, 20), box(170, 20)], 6, [], [], true).dx).toBe(-2)
  })

  it('counts gaps within a unit as equal, so a centred spot with an odd space still gets its markers', () => {
    // 127 free between A and B leaves a 50-wide card gaps of 38 and 39 once rounded.
    const g = guidesFor(box(138, 0, 50, 100), [box(0, 0, 100, 100), box(227, 0, 100, 100)], [], [], true)
    expect(g.gaps).toHaveLength(2)
  })

  it('draws no spacing marker for a gap that matches nothing', () => {
    expect(guidesFor(box(300, 0), [box(0, 0), box(150, 0)].slice(0, 1), [], [], true).gaps).toEqual([])
  })

  it('draws a spacing marker as a line with a tick at each end, across either axis', () => {
    expect(gapPath({ axis: 'x', from: 10, to: 30, at: 5 }, 2)).toBe('M 10 5 L 30 5 M 10 3 L 10 7 M 30 3 L 30 7')
    expect(gapPath({ axis: 'y', from: 10, to: 30, at: 5 }, 2)).toBe('M 5 10 L 5 30 M 3 10 L 7 10 M 3 30 L 7 30')
  })

  it('knows what is in view', () => {
    expect(inView(box(0, 0), box(50, 50, 100, 100))).toBe(true)
    expect(inView(box(0, 0), box(100, 0, 100, 100))).toBe(false)
  })
})

const rect = (id: string, x: number, y: number, w: number, h: number): Shape => ({ id, kind: 'rect', x, y, w, h, text: '', color: 'blue' })

describe('guides in the editor', () => {
  afterEach(() => vi.restoreAllMocks())
  function Harness({ initial }: { initial: Canvas }) {
    const [board, setBoard] = useState(initial)
    ;(Harness as unknown as { last: Canvas }).last = board
    return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={board} onChange={setBoard} /></div>
  }
  const latest = () => (Harness as unknown as { last: Canvas }).last
  const at = (x: number, y: number, extra = {}) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1, ...extra })
  /** The editor measures its view; jsdom has none, so give it 1200 x 800 at the origin. */
  const show = (shapes: Shape[]) => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 1200, height: 800, right: 1200, bottom: 800, x: 0, y: 0, toJSON: () => ({}) })
    render(<Harness initial={{ ...emptyCanvas(), shapes }} />)
  }
  const drag = (from: [number, number], to: [number, number], extra = {}) => {
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(...from)) })
    act(() => { fireEvent.pointerMove(window, at(...to, extra)) })
  }

  it('a moved shape snaps to a shape in view, shows the guide, and the guide goes at release', () => {
    show([rect('r1', 0, 5, 100, 100), rect('r2', 0, 300, 100, 100)])
    // The grid alone would land the moved shape at y 0, 5 short of the other's top.
    drag([50, 350], [350, 50])
    expect(latest().shapes[1].y).toBe(5)
    expect(screen.getByTestId('canvas-guides')).toBeTruthy()
    act(() => { fireEvent.pointerUp(window, at(350, 50)) })
    expect(screen.queryByTestId('canvas-guides')).toBeNull()
  })

  it('a shape out of view creates no guide and pulls nothing', () => {
    show([rect('r3', 1300, 5, 100, 100), rect('r4', 0, 300, 100, 100)])
    drag([50, 350], [350, 50])
    expect(latest().shapes[1].y).toBe(0)
    expect(screen.queryByTestId('canvas-guides')).toBeNull()
  })

  it('Ctrl turns the guides off along with the grid', () => {
    show([rect('r5', 0, 5, 100, 100), rect('r6', 0, 300, 100, 100)])
    drag([50, 350], [352, 52], { ctrlKey: true })
    expect(latest().shapes[1].y).toBe(2)
    expect(screen.queryByTestId('canvas-guides')).toBeNull()
  })

  it('the dragged side of a resize snaps to a shape in view; the side that stays does not move', () => {
    show([rect('r7', 200, 0, 100, 100), rect('r8', 0, 300, 100, 100)])
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(50, 350)) })
    act(() => { fireEvent.pointerUp(window, at(50, 350)) })
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-se'), at(100, 400)) })
    // The grid alone would put the right side at 204; it lands on the other's left edge, 200.
    act(() => { fireEvent.pointerMove(window, at(203, 410)) })
    expect(latest().shapes[1]).toMatchObject({ x: 0, y: 300, w: 200, h: 108 })
    expect(screen.getByTestId('canvas-guides')).toBeTruthy()
  })

  it('the corner a new shape is drawn to snaps to a shape in view; a sticky stays square', () => {
    show([rect('r9', 404, 0, 100, 100)])
    fireEvent.click(screen.getByTestId('tool-rect'))
    drag([300, 300], [403, 330])
    expect(latest().shapes[1]).toMatchObject({ x: 300, y: 300, w: 104, h: 36 })
    act(() => { fireEvent.pointerUp(window, at(403, 330)) })
    fireEvent.click(screen.getByTestId('tool-sticky'))
    drag([600, 300], [703, 330])
    expect(latest().shapes[2].w).toBe(latest().shapes[2].h)
    expect(screen.queryByTestId('canvas-guides')).toBeNull()
  })

  it('a resize held at the minimum size keeps the side that stays put', () => {
    show([rect('r10', 80, 0, 100, 100), rect('r11', 0, 300, 100, 100)])
    act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(50, 350)) })
    act(() => { fireEvent.pointerUp(window, at(50, 350)) })
    act(() => { fireEvent.pointerDown(screen.getByTestId('handle-w'), at(0, 350)) })
    // The west side is dragged to 76 and snaps to 80, which would leave 20: the minimum is 24, from the fixed east side.
    act(() => { fireEvent.pointerMove(window, at(76, 350)) })
    expect(latest().shapes[1]).toMatchObject({ x: 76, w: 24 })
  })

  it('drawing leftward keeps the pressed corner fixed', () => {
    show([rect('r12', 296, 0, 100, 100)])
    fireEvent.click(screen.getByTestId('tool-rect'))
    drag([300, 300], [298, 400])
    // The press at 300 stays the right edge, whatever snaps the left one.
    expect(latest().shapes[1]).toMatchObject({ x: 276, w: 24 })
  })

  it('a text box drawn beside a shape snaps its width but never its height', () => {
    show([rect('r13', 404, 0, 100, 400)])
    fireEvent.click(screen.getByTestId('tool-text'))
    drag([300, 300], [403, 398])
    expect(latest().shapes[1].w).toBe(104)
    expect(latest().shapes[1].y).toBe(300)
  })

  it('a card moved inside a section snaps to the equal gap between its neighbours', () => {
    const section: Shape = { id: 's', kind: 'section', x: 0, y: 0, w: 600, h: 200, text: '', color: 'silver' }
    show([section, rect('a', 24, 20, 100, 100), rect('b', 170, 20, 100, 100), rect('c', 400, 20, 100, 100)])
    // The grid alone would put the card at 324; the equal gap is 316.
    drag([450, 70], [368, 70])
    expect(latest().shapes.find(s => s.id === 'c')!.x).toBe(316)
  })
})

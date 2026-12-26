/**
 * A rectangle, ellipse or diamond can sit its text at the top (a label for a
 * container); unset stays centred, and the choice survives the saved file.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, parseCanvas, serializeCanvas, valignOf, type Canvas, type Shape } from '../components/canvas/canvasModel'

const shape = (id: string, kind: Shape['kind'], x: number, y: number, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind, x, y, w: 200, h: 120, text: 'VPC', color: kind === 'sticky' ? 'yellow' : 'sky', ...extra })

describe('text at the top of a shape', () => {
  it('is kept only on kinds that centre their text', () => {
    expect(valignOf('rect', 'top')).toEqual({ valign: 'top' })
    expect(valignOf('diamond', 'top')).toEqual({ valign: 'top' })
    expect(valignOf('ellipse', 'top')).toEqual({ valign: 'top' })
    expect(valignOf('sticky', 'top')).toEqual({})
    expect(valignOf('text', 'top')).toEqual({})
    expect(valignOf('rect', 'middle')).toEqual({})
  })

  it('round-trips through the file; a file without it stays centred', () => {
    const raw = serializeCanvas({ ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0, { valign: 'top' }), shape('b', 'rect', 300, 0)] })
    const p = parseCanvas(raw)
    if (!p.ok) throw new Error('not a canvas')
    expect(p.canvas.shapes.map(s => s.valign)).toEqual(['top', undefined])
  })

  it('does not save a top position on a kind that cannot hold it', () => {
    const raw = serializeCanvas({ ...emptyCanvas(), shapes: [shape('s', 'sticky', 0, 0, { valign: 'top' })] })
    expect(JSON.parse(raw).nodes[0]).not.toHaveProperty('valign')
  })

  describe('in the editor', () => {
    let last: Canvas
    function Harness({ initial }: { initial: Canvas }) {
      const [board, setBoard] = useState(initial)
      last = board
      return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={board} onChange={setBoard} /></div>
    }
    const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })

    it('the Vertical rows of the Alignment menu move the text to the top and back, in the drawn layout', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0)] }} />)
      expect(screen.getByTestId('canvas-shape').style.alignItems).toBe('center')
      act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(100, 60)) })
      act(() => { fireEvent.pointerUp(window, at(100, 60)) })
      fireEvent.click(screen.getByRole('button', { name: 'Alignment' }))
      expect(screen.getByRole('menuitemradio', { name: 'Middle' }).getAttribute('aria-checked')).toBe('true')
      fireEvent.click(screen.getByRole('menuitemradio', { name: 'Top' }))
      expect(last.shapes[0].valign).toBe('top')
      expect(screen.getByTestId('canvas-shape').style.alignItems).toBe('flex-start')
      fireEvent.click(screen.getByRole('button', { name: 'Alignment' }))
      expect(screen.getByRole('menuitemradio', { name: 'Top' }).getAttribute('aria-checked')).toBe('true')
      fireEvent.click(screen.getByRole('menuitemradio', { name: 'Middle' }))
      expect(screen.getByTestId('canvas-shape').style.alignItems).toBe('center')
      expect(last.shapes[0]).not.toHaveProperty('valign')
    })

    it('offers no Vertical rows for a sticky, whose text is already at the top', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape('s', 'sticky', 0, 0)] }} />)
      act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(100, 60)) })
      act(() => { fireEvent.pointerUp(window, at(100, 60)) })
      fireEvent.click(screen.getByRole('button', { name: 'Alignment' }))
      expect(screen.queryByRole('menuitemradio', { name: 'Top' })).toBeNull()
    })

    it('turning a top-aligned shape into another kind keeps the position on a centred kind and drops it on a sticky', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0, { valign: 'top' })] }} />)
      act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(100, 60)) })
      act(() => { fireEvent.pointerUp(window, at(100, 60)) })
      fireEvent.click(screen.getByLabelText('Shape'))
      fireEvent.click(screen.getByRole('menuitemradio', { name: 'Ellipse' }))
      expect(last.shapes[0]).toMatchObject({ kind: 'ellipse', valign: 'top' })
      fireEvent.click(screen.getByLabelText('Shape'))
      fireEvent.click(screen.getByRole('menuitemradio', { name: 'Sticky note' }))
      expect(last.shapes[0].kind).toBe('sticky')
      expect(last.shapes[0]).not.toHaveProperty('valign')
    })

    it('insets the text of a top-aligned ellipse or diamond from its own size, so a label stays inside the outline', () => {
      const wide = { w: 800, h: 100 }
      render(<Harness initial={{ ...emptyCanvas(), shapes: [
        shape('e', 'ellipse', 0, 0, { valign: 'top', align: 'left', text: 'Ellipse' }),
        shape('w', 'ellipse', 0, 300, { ...wide, valign: 'top', text: 'Wide' }),
        shape('d', 'diamond', 900, 0, { w: 170, h: 150, valign: 'top', align: 'left', text: 'Diamond' }),
        shape('c', 'ellipse', 900, 300, { text: 'Centred' }),
      ] }} />)
      expect(screen.getByText('Ellipse').style.padding).toBe('18px 44px')
      expect(screen.getByText('Wide').style.padding).toBe('15px 176px')
      expect(screen.getByText('Diamond').style.padding).toBe('39px 48px')
      expect(screen.getByText('Centred').style.padding).toBe('14px')
    })

    it('never starts the first line of a short top-aligned shape lower than a centred one', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [
        shape('r', 'rect', 0, 0, { w: 40, h: 30, valign: 'top', text: 'Tiny' }),
        shape('t', 'rect', 300, 0, { valign: 'top', text: 'Normal' }),
      ] }} />)
      expect(screen.getByText('Tiny').style.padding).toBe('4px 14px')
      expect(screen.getByText('Normal').style.padding).toBe('14px')
    })

    it('a mixed selection highlights neither row, and Top sets every selected shape', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0, { valign: 'top' }), shape('b', 'rect', 0, 300)] }} />)
      fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'a', ctrlKey: true })
      fireEvent.click(screen.getByRole('button', { name: 'Alignment' }))
      expect(screen.getByRole('menuitemradio', { name: 'Top' }).getAttribute('aria-checked')).toBe('false')
      expect(screen.getByRole('menuitemradio', { name: 'Middle' }).getAttribute('aria-checked')).toBe('false')
      fireEvent.click(screen.getByRole('menuitemradio', { name: 'Top' }))
      expect(last.shapes.map(s => s.valign)).toEqual(['top', 'top'])
    })
  })
})

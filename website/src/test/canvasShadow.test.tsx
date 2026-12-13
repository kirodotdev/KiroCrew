/**
 * Shape shadows are optional: new shapes start without one, shapes saved before
 * the option keep theirs, and the shape toolbar switches it per selection.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { newShapeStyle, readStyle, sharedStyle } from '../components/canvas/canvasDefaults'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'
import { shapeLook } from '../components/canvas/shapeLook'

const shape = (id: string, kind: Shape['kind'], x: number, y: number, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind, x, y, w: 200, h: 120, text: '', color: kind === 'sticky' ? 'yellow' : 'sky', ...extra })
const reread = (raw: string): Canvas => {
  const p = parseCanvas(raw)
  if (!p.ok) throw new Error('not a canvas')
  return p.canvas
}

describe('shape shadows', () => {
  it('only a solid shape casts one; unset is an older shape and keeps it', () => {
    const base = { color: 'sky' as const }
    expect(shapeLook(base).shadow).toBe(true)
    expect(shapeLook({ ...base, shadow: true }).shadow).toBe(true)
    expect(shapeLook({ ...base, shadow: false })).toMatchObject({ shadow: false, sticker: true, edge: '#FFFFFF', edgeWidth: 5 })
    expect(shapeLook({ ...base, fill: 'transparent' }).shadow).toBe(false)
    expect(shapeLook({ ...base, border: 'dashed' }).shadow).toBe(false)
  })

  it('new shapes and stickies start without one; text and sections have none', () => {
    expect(newShapeStyle(undefined, 'rect').shadow).toBe(false)
    expect(newShapeStyle(undefined, 'sticky').shadow).toBe(false)
    expect(newShapeStyle(undefined, 'text')).not.toHaveProperty('shadow')
    expect(newShapeStyle(undefined, 'section')).not.toHaveProperty('shadow')
  })

  it('a default keeps a shadow that is on, and a shape without one is the built-in look', () => {
    expect(readStyle('shape', { color: 'sky', shadow: true })).toEqual({ shadow: true })
    expect(readStyle('sticky', { color: 'yellow', shadow: false })).toEqual({})
    expect(newShapeStyle({ shape: { shadow: true } }, 'rect').shadow).toBe(true)
  })

  it('a shape from before the option sets its drawn shadow as the default', () => {
    expect(sharedStyle([shape('a', 'rect', 0, 0)])).toEqual({ group: 'shape', style: { shadow: true } })
    expect(sharedStyle([shape('a', 'sticky', 0, 0)])).toEqual({ group: 'sticky', style: { shadow: true } })
    expect(sharedStyle([shape('a', 'rect', 0, 0, { shadow: false, color: 'red' })])).toEqual({ group: 'shape', style: { color: 'red' } })
    expect(sharedStyle([shape('a', 'rect', 0, 0), shape('b', 'rect', 0, 0, { shadow: false })])).toBeNull()
  })

  it('round-trips through the file; a file without it stays as it was', () => {
    const board = { ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0, { shadow: false }), shape('b', 'rect', 300, 0, { shadow: true }), shape('c', 'rect', 600, 0)] }
    const raw = serializeCanvas(board)
    expect(reread(raw).shapes.map(s => s.shadow)).toEqual([false, true, undefined])
    const nodes = JSON.parse(raw).nodes as { shadow?: boolean }[]
    expect(nodes.map(n => n.shadow)).toEqual([false, true, undefined])
  })

  describe('in the editor', () => {
    function Harness({ initial }: { initial: Canvas }) {
      const [board, setBoard] = useState(initial)
      ;(Harness as unknown as { last: Canvas }).last = board
      return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={board} onChange={setBoard} /></div>
    }
    const latest = () => (Harness as unknown as { last: Canvas }).last
    const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })
    const click = (x: number, y: number) => {
      act(() => { fireEvent.pointerDown(screen.getByTestId('canvas-editor'), at(x, y)) })
      act(() => { fireEvent.pointerUp(window, at(x, y)) })
    }
    const lift = (el: HTMLElement) => el.style.boxShadow.includes('rgba')

    it('draws a lift only for shapes that have the shadow on, and the toolbar switches it for a selection', () => {
      const board = { ...emptyCanvas(), shapes: [shape('old', 'rect', 0, 0), shape('new', 'rect', 400, 0, { shadow: false })] }
      render(<Harness initial={board} />)
      const [old, fresh] = screen.getAllByTestId('canvas-shape')
      expect(lift(old)).toBe(true)
      expect(lift(fresh)).toBe(false)
      // The white edge stays without the shadow.
      expect(fresh.style.boxShadow).toBe('0 0 0 5px #FFFFFF')

      click(500, 60)
      const toggle = screen.getByRole('button', { name: 'Shadow' })
      expect(toggle.getAttribute('aria-pressed')).toBe('false')
      fireEvent.click(toggle)
      expect(latest().shapes[1].shadow).toBe(true)
      expect(lift(screen.getAllByTestId('canvas-shape')[1])).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: 'Shadow' }))
      expect(latest().shapes[1].shadow).toBe(false)
    })

    it('offers no shadow toggle for a dashed shape, which never casts one', () => {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [shape('d', 'rect', 0, 0, { border: 'dashed' })] }} />)
      click(100, 60)
      expect(screen.queryByRole('button', { name: 'Shadow' })).toBeNull()
    })

    it('a mixed selection shows mixed, and one click turns the shadow on for all', () => {
      const board = { ...emptyCanvas(), shapes: [shape('a', 'rect', 0, 0), shape('b', 'rect', 0, 300, { shadow: false })] }
      render(<Harness initial={board} />)
      fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'a', ctrlKey: true })
      const toggle = screen.getByRole('button', { name: 'Shadow' })
      expect(toggle.getAttribute('aria-pressed')).toBe('mixed')
      expect(toggle.getAttribute('title')).toBe('Shadow (some shapes): click to turn on for all')
      expect(screen.getByTestId('toggle-mixed-dot')).toBeTruthy()
      fireEvent.click(toggle)
      expect(latest().shapes.map(s => s.shadow)).toEqual([true, true])
    })
  })
})

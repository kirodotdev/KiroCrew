/**
 * The text-style shortcuts shown next to the toolbar buttons and in the
 * right-click menu, spelled per platform, and the menu items running them.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { emptyCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'

const rect = (id: string, x: number): Shape => ({ id, kind: 'rect', x, y: 0, w: 240, h: 120, text: id, color: 'blue' })

function Harness({ initial }: { initial: Canvas }) {
  const [board, setBoard] = useState(initial)
  ;(Harness as unknown as { last: Canvas }).last = board
  return <div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={board} onChange={setBoard} /></div>
}
const latest = () => (Harness as unknown as { last: Canvas }).last
const canvas = () => screen.getByTestId('canvas-editor')
const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0, pointerId: 1 })
const select = (x: number, y: number) => {
  act(() => { fireEvent.pointerDown(canvas(), at(x, y)) })
  act(() => { fireEvent.pointerUp(window, at(x, y)) })
}

describe('text-style shortcut hints', () => {
  it('off a Mac the toolbar tooltips and menu rows spell Ctrl, and a menu row styles the selection', () => {
    const platform = vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Linux x86_64')
    try {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [rect('a', 0), rect('b', 400)] }} />)
      select(20, 20)
      expect(screen.getByLabelText('Bold').getAttribute('title')).toBe('Bold (Ctrl+B)')
      expect(screen.getByLabelText('Strikethrough').getAttribute('title')).toBe('Strikethrough (Shift+Ctrl+X)')
      act(() => { fireEvent.contextMenu(canvas(), at(20, 20)) })
      for (const name of ['Bold Ctrl+B', 'Italic Ctrl+I', 'Underline Ctrl+U', 'Strikethrough Shift+Ctrl+X']) {
        expect(screen.getByRole('menuitem', { name })).toBeTruthy()
      }
      fireEvent.click(screen.getByRole('menuitem', { name: 'Italic Ctrl+I' }))
      expect(latest().shapes[0].italic).toBe(true)
      expect(latest().shapes[1].italic).toBeUndefined()
    } finally {
      platform.mockRestore()
    }
  })

  it('on a Mac they use the modifier symbols', () => {
    const platform = vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel')
    try {
      render(<Harness initial={{ ...emptyCanvas(), shapes: [rect('a', 0)] }} />)
      select(20, 20)
      expect(screen.getByLabelText('Bold').getAttribute('title')).toBe('Bold (⌘B)')
      expect(screen.getByLabelText('Strikethrough').getAttribute('title')).toBe('Strikethrough (⇧⌘X)')
      act(() => { fireEvent.contextMenu(canvas(), at(20, 20)) })
      expect(screen.getByRole('menuitem', { name: 'Underline ⌘U' })).toBeTruthy()
    } finally {
      platform.mockRestore()
    }
  })

  it('with nothing selected the style rows are disabled', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [rect('a', 0)] }} />)
    act(() => { fireEvent.contextMenu(canvas(), at(900, 600)) })
    for (const name of ['Bold', 'Italic', 'Underline', 'Strikethrough']) {
      expect((screen.getByRole('menuitem', { name: new RegExp(`^${name}`) }) as HTMLButtonElement).disabled).toBe(true)
    }
    expect(screen.getByRole('menuitem', { name: 'Unlock all objects Alt+Shift+Ctrl+L' })).toBeTruthy()
  })

  it('on a picture the style rows are disabled', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [{ ...rect('p', 0), kind: 'image', text: '', file: 'board.assets/shot.png' }] }} />)
    select(20, 20)
    act(() => { fireEvent.contextMenu(canvas(), at(20, 20)) })
    for (const name of ['Bold', 'Italic', 'Underline', 'Strikethrough']) {
      expect((screen.getByRole('menuitem', { name: new RegExp(`^${name}`) }) as HTMLButtonElement).disabled).toBe(true)
    }
  })

  it('on a section title the style rows are disabled', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [{ ...rect('s', 0), kind: 'section' }] }} />)
    select(20, -10)
    act(() => { fireEvent.contextMenu(canvas(), at(20, -10)) })
    for (const name of ['Bold', 'Italic', 'Underline', 'Strikethrough']) {
      expect((screen.getByRole('menuitem', { name: new RegExp(`^${name}`) }) as HTMLButtonElement).disabled).toBe(true)
    }
  })
})

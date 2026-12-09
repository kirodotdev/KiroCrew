/**
 * Embeds on the canvas: a live view of an artifact or a Bot's Dashboard, stored as a
 * pointer the way a picture is, drawn by the host, and entered with a double-click.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { embedTarget } from '../components/canvas/CanvasEmbedBody'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'

const embed: Shape = { id: 'e1', kind: 'embed', x: 0, y: 0, w: 400, h: 300, text: '', color: 'white', file: 'dashboard:release-bot' }

function Harness({ initial }: { initial: Canvas }) {
  const [b, setB] = useState(initial)
  return (
    <div style={{ width: 1200, height: 800 }}>
      <CanvasEditor canvas={b} onChange={setB}
        renderEmbed={(file, { live }) => <div data-testid="host-view">{file} {live ? 'live' : 'card'}</div>} />
    </div>
  )
}

describe('a canvas embed', () => {
  it('is a file node holding a pointer, and keeps it through the file', () => {
    const raw = serializeCanvas({ ...emptyCanvas(), shapes: [embed] })
    const node = (JSON.parse(raw).nodes as Record<string, unknown>[])[0]
    expect(node).toMatchObject({ type: 'file', shape: 'embed', file: 'dashboard:release-bot' })
    const back = parseCanvas(raw)
    if (!back.ok) throw new Error('not a canvas')
    expect(back.canvas.shapes[0]).toMatchObject({ kind: 'embed', file: 'dashboard:release-bot', w: 400, h: 300 })
  })

  it('names its target only for the two kinds it can draw', () => {
    expect(embedTarget('artifact:launch-plan')).toEqual(['artifact', 'launch-plan'])
    expect(embedTarget('dashboard:release-bot')).toEqual(['dashboard', 'release-bot'])
    expect(embedTarget('web:https://x')).toBeNull()
    expect(embedTarget('artifact:')).toBeNull()
  })

  it('draws the host view under a cover until a double-click enters it, and Escape leaves', () => {
    render(<Harness initial={{ ...emptyCanvas(), shapes: [embed] }} />)
    expect(screen.getByTestId('host-view').textContent).toBe('dashboard:release-bot live')
    expect(screen.getByTestId('canvas-embed-cover')).toBeTruthy()
    act(() => { fireEvent.doubleClick(screen.getByTestId('canvas-editor'), { clientX: 120 + 200, clientY: 100 + 150 }) })
    expect(screen.queryByTestId('canvas-embed-cover')).toBeNull()
    act(() => { fireEvent.keyDown(window, { key: 'Escape' }) })
    expect(screen.getByTestId('canvas-embed-cover')).toBeTruthy()
  })

  it('shows a plain card when no host can draw it', () => {
    render(<div style={{ width: 1200, height: 800 }}><CanvasEditor canvas={{ ...emptyCanvas(), shapes: [embed] }} onChange={() => {}} /></div>)
    expect(screen.getByTestId('canvas-embed-unavailable').textContent).toContain('dashboard:release-bot')
  })
})

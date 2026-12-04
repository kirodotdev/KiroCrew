import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import ConnectorLabel, { routeMidpoint } from './ConnectorLabel'
import { fromJsonCanvas, toJsonCanvas } from './jsonCanvas'

describe("a line's label", () => {
  it('sits halfway along the line, round its corners', () => {
    expect(routeMidpoint([{ x: 0, y: 0 }, { x: 100, y: 0 }])).toEqual({ x: 50, y: 0 })
    expect(routeMidpoint([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 100 }])).toEqual({ x: 100, y: 0 })
  })

  it('draws its text', () => {
    render(<svg><ConnectorLabel text="yes" points={[{ x: 0, y: 0 }, { x: 100, y: 0 }]} /></svg>)
    expect(screen.getByTestId('canvas-connector-label').textContent).toBe('yes')
  })

  it('round-trips through the file format, and is unset on a line without one', () => {
    const doc = {
      kirocanvas: 1,
      nodes: [
        { id: 'a', type: 'text', x: 0, y: 0, width: 100, height: 100, text: '' },
        { id: 'b', type: 'text', x: 300, y: 0, width: 100, height: 100, text: '' },
      ],
      edges: [
        { id: 'l1', fromNode: 'a', toNode: 'b', label: 'yes' },
        { id: 'l2', fromNode: 'a', toNode: 'b' },
      ],
    }
    const c = fromJsonCanvas(doc)!
    expect(c.connectors.map(k => k.label)).toEqual(['yes', undefined])
    const out = toJsonCanvas({ ...c, source: undefined }) as { edges: { label?: string }[] }
    expect(out.edges.map(e => e.label)).toEqual(['yes', undefined])
  })
})

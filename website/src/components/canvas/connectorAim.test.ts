import { describe, expect, it } from 'vitest'
import { connectorRoute } from './connectorGeometry'
import { fromJsonCanvas, toJsonCanvas } from './jsonCanvas'

const hub = { x: 0, y: 0, w: 200, h: 100, kind: 'ellipse' }
const box = (x: number, y: number) => ({ x, y, w: 100, h: 100 })

describe('a line aimed at the centres', () => {
  it('runs along the line between the two centres, from outline to outline', () => {
    const r = connectorRoute(hub, box(400, 300), { aim: 'center', line: 'straight', arrows: 'none' })
    const [a, b] = r.points
    // On the ellipse: (x/100)^2 + (y/50)^2 = 1 about its centre (100, 50).
    expect(((a.x - 100) / 100) ** 2 + ((a.y - 50) / 50) ** 2).toBeCloseTo(1)
    // On the box's outline, at its top-left corner side.
    expect(b.x === 400 || b.y === 300).toBe(true)
    // Both ends on the centre-to-centre line.
    const cross = (p: { x: number; y: number }) => (p.x - 100) * (350 - 50) - (p.y - 50) * (450 - 100)
    expect(cross(a)).toBeCloseTo(0)
    expect(cross(b)).toBeCloseTo(0)
  })

  it('round-trips through the file format, and is unset for ordinary lines', () => {
    const doc = {
      kirocanvas: 1,
      nodes: [
        { id: 'a', type: 'text', x: 0, y: 0, width: 100, height: 100, text: '' },
        { id: 'b', type: 'text', x: 300, y: 0, width: 100, height: 100, text: '' },
      ],
      edges: [
        { id: 'l1', fromNode: 'a', toNode: 'b', aim: 'center', line: 'straight' },
        { id: 'l2', fromNode: 'a', toNode: 'b', aim: 'sideways' },
      ],
    }
    const c = fromJsonCanvas(doc)!
    expect(c.connectors.map(k => k.aim)).toEqual(['center', undefined])
    const out = toJsonCanvas({ ...c, source: undefined }) as { edges: { aim?: string }[] }
    expect(out.edges.map(e => e.aim)).toEqual(['center', undefined])
  })
})

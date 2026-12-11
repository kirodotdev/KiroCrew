import { describe, expect, it } from 'vitest'
import type { Connector, Pt, Shape } from './canvasModel'
import { DIAGRAM_LINES } from './connectorGeometry'
import { PASS_GAP, TRUNK_OUT, autoSides, planLines, plansLines, rectOf, segmentHits, separateLanes } from './diagramRoutes'

const node = (id: string, x: number, y: number, w = 160, h = 64, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind: 'rect', x, y, w, h, text: id, color: 'blue', ...extra })
const frame = (id: string, x: number, y: number, w: number, h: number, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind: 'section', x, y, w, h, text: id, color: 'gray', titleInside: true, ...extra })
const line = (id: string, from: string, to: string, extra: Partial<Connector> = {}): Connector => ({ id, from, to, ...extra })

const segs = (pts: Pt[]) => pts.slice(1).map((q, i) => [pts[i], q] as const)
const clearOf = (pts: Pt[], s: Shape) => segs(pts).every(([p, q]) => !segmentHits(p, q, rectOf(s)))

describe('which boards route their lines together', () => {
  it('is a diagram board only', () => {
    expect(plansLines('diagram')).toBe(true)
    expect(plansLines('thinking')).toBe(false)
    expect(plansLines(undefined)).toBe(false)
  })
})

describe('sides', () => {
  it('leaves across the wider gap', () => {
    expect(autoSides(node('a', 0, 0), node('b', 400, 40))).toEqual(['right', 'left'])
    expect(autoSides(node('a', 0, 0), node('b', 40, 300))).toEqual(['bottom', 'top'])
    expect(autoSides(node('a', 400, 0), node('b', 0, 0))).toEqual(['left', 'right'])
  })

  it('keeps a pinned side', () => {
    const plan = planLines([node('a', 0, 0), node('b', 400, 0)], [line('l', 'a', 'b', { fromSide: 'top', toSide: 'top' })], DIAGRAM_LINES)
    expect(plan.get('l')!.sides).toEqual(['top', 'top'])
  })
})

describe('routing', () => {
  it('draws a straight line between two level boxes', () => {
    const r = planLines([node('a', 0, 0), node('b', 400, 0)], [line('l', 'a', 'b')], DIAGRAM_LINES).get('l')!
    expect(r.points).toEqual([{ x: 160, y: 32 }, { x: 400, y: 32 }])
  })

  it('goes round a box that stands between the two ends', () => {
    const block = node('mid', 240, -40, 80, 144)
    const r = planLines([node('a', 0, 0), block, node('b', 560, 0)], [line('l', 'a', 'b')], DIAGRAM_LINES).get('l')!
    expect(clearOf(r.points, block)).toBe(true)
    // And keeps its distance while passing.
    expect(segs(r.points).every(([p, q]) => !segmentHits(p, q, rectOf(block, PASS_GAP - 0.01)))).toBe(true)
  })

  it('goes round a frame that holds neither end, and through one holding an end', () => {
    const other = frame('other', 220, -80, 120, 224, { text: '' })
    const r = planLines([node('a', 0, 0), other, node('b', 560, 0)], [line('l', 'a', 'b')], DIAGRAM_LINES).get('l')!
    expect(clearOf(r.points, other)).toBe(true)
    const home = frame('home', -40, -60, 840, 200, { text: '' })
    const inHome = planLines([home, node('a', 0, 0), node('b', 560, 0)], [line('l', 'a', 'b')], DIAGRAM_LINES).get('l')!
    expect(inHome.points).toHaveLength(2)
  })

  it('leaves lines it does not own to their own route', () => {
    const shapes = [node('a', 0, 0), node('b', 400, 0)]
    const plan = planLines(shapes, [
      line('s', 'a', 'b', { line: 'straight' }),
      line('h', 'a', 'b', { route: [{ x: 200, y: 32 }] }),
      line('m', 'a', 'b', { aim: 'center' }),
      { id: 'free', from: 'a', toPt: { x: 700, y: 0 } },
    ], DIAGRAM_LINES)
    expect(plan.size).toBe(0)
  })
})

describe('ports', () => {
  it('spreads lines on one side by where their far ends are', () => {
    const shapes = [node('hub', 0, 200), node('up', 400, 0), node('down', 400, 400)]
    const plan = planLines(shapes, [line('l1', 'hub', 'down'), line('l2', 'hub', 'up')], DIAGRAM_LINES)
    const a1 = plan.get('l1')!.a
    const a2 = plan.get('l2')!.a
    expect(plan.get('l1')!.sides[0]).toBe('right')
    expect(plan.get('l2')!.sides[0]).toBe('right')
    // The line to the upper box leaves higher, so the two do not cross by the hub.
    expect(a2.y).toBeLessThan(a1.y)
    expect([a1.y, a2.y].sort((p, q) => p - q)).toEqual([200 + 64 / 3, 200 + (64 * 2) / 3])
  })
})

describe('trunks', () => {
  it('runs three or more lines from one side along one trunk', () => {
    const shapes = [node('hub', 0, 200), node('t1', 400, 0), node('t2', 400, 200), node('t3', 400, 400)]
    const plan = planLines(shapes, ['t1', 't2', 't3'].map(t => line(`l-${t}`, 'hub', t)), DIAGRAM_LINES)
    // All leave from the side's middle; the ones that turn do so on one trunk, 40 out.
    for (const t of ['t1', 't2', 't3']) expect(plan.get(`l-${t}`)!.points[0]).toEqual({ x: 160, y: 232 })
    for (const t of ['t1', 't3']) expect(plan.get(`l-${t}`)!.points[1].x).toBe(160 + TRUNK_OUT)
  })

  it('fans out two lines, and lines whose far ends sit before the trunk', () => {
    const two = planLines([node('hub', 0, 200), node('t1', 400, 0), node('t2', 400, 400)],
      [line('a', 'hub', 't1'), line('b', 'hub', 't2')], DIAGRAM_LINES)
    expect(two.get('a')!.points[0]).not.toEqual(two.get('b')!.points[0])
    const close = [node('hub', 0, 200), node('t1', 210, 0), node('t2', 210, 200), node('t3', 210, 400)]
    const near = planLines(close, ['t1', 't2', 't3'].map(t => line(`l-${t}`, 'hub', t)), DIAGRAM_LINES)
    expect(new Set([...near.values()].map(r => r.points[0].y)).size).toBe(3)
  })
})

describe('lanes', () => {
  it('moves the shared middle legs of two lines apart', () => {
    const one = [{ x: 0, y: 0 }, { x: 24, y: 0 }, { x: 24, y: 100 }, { x: 200, y: 100 }, { x: 200, y: 200 }, { x: 224, y: 200 }]
    const two = [{ x: 0, y: 40 }, { x: 24, y: 40 }, { x: 24, y: 100 }, { x: 200, y: 100 }, { x: 200, y: 300 }, { x: 224, y: 300 }]
    separateLanes([one, two])
    expect(Math.abs(one[2].y - two[2].y)).toBe(12)
    expect(one[2].y).toBe(one[3].y)
    expect(two[2].y).toBe(two[3].y)
  })
})

describe('labels', () => {
  it('sits beside its line, clear of it, when there is room', () => {
    const r = planLines([node('a', 0, 0), node('b', 400, 0)], [line('l', 'a', 'b', { label: 'yes' })], DIAGRAM_LINES).get('l')!
    expect(r.label).toBeDefined()
    expect(r.label!.at.y).toBe(32 - 13)
    expect(r.label!.leader).toBeUndefined()
  })

  it('keeps two labels off each other', () => {
    const shapes = [node('a', 0, 0), node('b', 400, 0)]
    const plan = planLines(shapes, [line('l1', 'a', 'b', { label: 'first' }), line('l2', 'a', 'b', { label: 'second' })], DIAGRAM_LINES)
    const p = plan.get('l1')!.label!.at
    const q = plan.get('l2')!.label!.at
    expect(Math.abs(p.x - q.x) > 60 || Math.abs(p.y - q.y) >= 18).toBe(true)
  })

  it('moves out with a leader when every spot on the line would cover a box', () => {
    // A short line squeezed between two boxes stacked above and below it.
    const shapes = [node('a', 0, 0), node('b', 200, 0), node('over', 150, -40, 60, 36), node('under', 150, 68, 60, 36)]
    const r = planLines(shapes, [line('l', 'a', 'b', { label: 'a long label here' })], DIAGRAM_LINES).get('l')!
    expect(r.label!.leader).toBeDefined()
  })
})

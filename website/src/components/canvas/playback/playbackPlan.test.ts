import { describe, expect, it } from 'vitest'
import { emptyCanvas, type Canvas, type Connector, type Shape } from '../canvasModel'
import {
  applyStep, cameraMove, groupSteps, planSteps, sweepMs, sweepWindow, typedAt, viewToShow, within, type SafeArea, type Step,
} from './playbackPlan'

const shape = (id: string, x: number, y: number, extra: Partial<Shape> = {}): Shape =>
  ({ id, kind: 'sticky', x, y, w: 100, h: 80, text: '', color: 'yellow', ...extra })
const section = (id: string, x: number, title: string): Shape =>
  ({ id, kind: 'section', x, y: 0, w: 300, h: 600, text: title, color: 'smoke' })
const board = (shapes: Shape[], connectors: Connector[] = []): Canvas => ({ ...emptyCanvas(), shapes, connectors })

const byId = <T extends { id: string }>(xs: T[]) => Object.fromEntries(xs.map(x => [x.id, x]))
const playAll = (before: Canvas, steps: Step[]) => steps.reduce((c, s) => applyStep(c, s), before)

describe('planning a change', () => {
  const before = board(
    [section('todo', 0, 'To do'), shape('a', 20, 60, { text: 'Write copy' }), shape('gone', 20, 200), shape('b', 20, 340, { text: 'Logo' })],
    [{ id: 'l1', from: 'a', to: 'gone' }],
  )
  const after = board(
    [
      section('todo', 0, 'To do'), section('doing', 320, 'Doing'),
      shape('a', 340, 60, { text: 'Write copy' }),
      shape('b', 20, 340, { text: 'App logo', color: 'red' }),
      shape('c2', 340, 300, { text: 'Second' }), shape('c1', 340, 160, { text: 'First' }),
      shape('loose', 900, 50),
    ],
    [{ id: 'l2', from: 'a', to: 'c1' }],
  )
  const steps = planSteps(before, after)

  it('arrives at exactly the new canvas', () => {
    const end = playAll(before, steps)
    expect(byId(end.shapes)).toEqual(byId(after.shapes))
    expect(byId(end.connectors)).toEqual(byId(after.connectors))
  })

  it('draws each new section and then its own shapes, before the next section', () => {
    const cols = board([section('a', 0, 'A'), section('b', 320, 'B'), shape('b1', 340, 60), shape('a1', 20, 60), shape('a2', 20, 200)])
    const order = planSteps(board([]), cols).map(s => (s.op === 'add' ? s.shape.id : s.op))
    expect(order).toEqual(['a', 'a1', 'a2', 'b', 'b1'])
  })

  it('removes first, then adds section by section, then the rest', () => {
    expect(steps.map(s => s.op === 'add' ? `add:${s.shape.id}` : s.op === 'unlink' || s.op === 'delete' ? `${s.op}:${s.id}` : s.op)).toEqual([
      'unlink:l1', 'delete:gone',
      'add:doing', 'add:c1', 'add:c2', 'add:loose',
      'move', 'text', 'style', 'connect',
    ])
  })

  it('has nothing to play for the same canvas', () => {
    expect(planSteps(after, after)).toEqual([])
  })
})

describe('typing', () => {
  it('keeps the shared start, erases the rest, then types the new end', () => {
    expect(typedAt('Logo', 'App logo', 0)).toBe('Logo')
    expect(typedAt('Logo', 'App logo', 1)).toBe('App logo')
    expect(typedAt('Write', 'Writing', 0.5)).toBe('Writi')
    expect(typedAt('', 'Hello', 0.4)).toBe('He')
  })
})

describe('sweeps', () => {
  const add = (id: string, kind: Shape['kind'] = 'sticky'): Step => ({ op: 'add', shape: shape(id, 0, 0, { kind }) })

  it('groups a change into at most five sweeps, in drawing order, leaving out empty ones', () => {
    const steps: Step[] = [
      add('c1'), { op: 'connect', connector: { id: 'l', from: 'c1', to: 'c2' } }, add('s1', 'section'),
      { op: 'delete', id: 'old' }, { op: 'text', id: 'c0', from: 'a', to: 'b' }, add('c2'),
    ]
    const groups = groupSteps(steps).map(g => g.map(s => s.op === 'add' ? s.shape.id : s.op))
    expect(groups).toEqual([['delete'], ['s1'], ['c1', 'c2'], ['text'], ['connect']])
    expect(groupSteps([add('a'), add('b')])).toHaveLength(1)
  })

  it('draws a sweep of any size in at most 1.6 s, with its items overlapping in order', () => {
    expect(sweepMs(1)).toBeLessThan(sweepMs(10))
    expect(sweepMs(40)).toBe(1600)
    const ws = Array.from({ length: 8 }, (_, i) => sweepWindow(i, 8))
    expect(ws[0][0]).toBe(0)
    expect(ws[7][1]).toBeCloseTo(1)
    for (let i = 1; i < ws.length; i++) {
      expect(ws[i][0]).toBeGreaterThan(ws[i - 1][0])
      expect(ws[i][0]).toBeLessThan(ws[i - 1][1])
    }
    expect(within(ws[3][0] - 0.01, ws[3])).toBe(0)
    expect(within(ws[3][1] + 0.01, ws[3])).toBe(1)
  })
})

describe('the camera', () => {
  const area: SafeArea = { l: 24, t: 84, r: 1176, b: 680 }

  it('stays put for a step already in view, and pans to one out of it without zooming in', () => {
    const v = { x: 0, y: 0, zoom: 1 }
    expect(viewToShow({ x: 100, y: 100, w: 100, h: 100 }, v, area)).toBeNull()
    const to = viewToShow({ x: 3000, y: 100, w: 100, h: 100 }, v, area)!
    expect(to.zoom).toBe(1)
    expect(3050 * to.zoom + to.x).toBeCloseTo((area.l + area.r) / 2)
  })

  it('zooms out only when the step would not fit', () => {
    const to = viewToShow({ x: 0, y: 0, w: 4000, h: 300 }, { x: 0, y: 0, zoom: 1 }, area)!
    expect(to.zoom).toBeLessThan(1)
  })

  it('starts and ends where it should, dipping out mid-way on a far jump', () => {
    const a = { x: 0, y: 0, zoom: 1 }, b = { x: -4000, y: 0, zoom: 1 }
    const move = cameraMove(a, b, area)
    expect(move.at(0)).toEqual(a)
    const end = move.at(1)
    expect(end.x).toBeCloseTo(b.x)
    expect(end.zoom).toBeCloseTo(1)
    expect(move.at(0.5).zoom).toBeLessThan(1)
  })
})

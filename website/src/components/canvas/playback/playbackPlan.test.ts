import { describe, expect, it } from 'vitest'
import { emptyCanvas, type Canvas, type Connector, type Shape } from '../canvasModel'
import {
  BUDGET_MS, TARGET_MS, applyStep, cameraMove, estimate, paceFor, planSteps, typedAt, viewToShow, type SafeArea, type Step,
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

  it('removes first, then adds sections, then each section’s new shapes top to bottom, then the rest', () => {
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

describe('pacing', () => {
  it('plays a short change at its natural speed', () => {
    const two: Step[] = [{ op: 'move', id: 'a', x: 1, y: 1, w: 1, h: 1 }, { op: 'move', id: 'b', x: 1, y: 1, w: 1, h: 1 }]
    expect(paceFor(0, two.reduce((n, s) => n + estimate(s), 0))).toBe(1)
  })

  it('speeds a long change up to finish inside the budget', () => {
    expect(TARGET_MS).toBeLessThan(BUDGET_MS)
    expect(paceFor(0, 40_000)).toBeCloseTo(TARGET_MS / 40_000)
    expect(paceFor(10_000, 20_000)).toBeCloseTo((TARGET_MS - 10_000) / 20_000)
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

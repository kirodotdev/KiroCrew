/**
 * A Work board showing the work going on on it: a ring on each box an agent set a
 * status on, and one caption for the newest running work, which moves with it.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import type { SurfaceRecord, SurfaceStatus } from '../api/client/surfaces'
import type { Shape } from '../components/canvas/canvasModel'
import { statusByShape, workingNow } from '../components/canvas/surface/surfaceModel'
import WorkInProgress from '../components/canvas/surface/WorkInProgress'

const node = (id: string, x: number, y: number): Shape => ({ id, kind: 'rect', x, y, w: 160, h: 64, text: id, color: 'sky' })
const frame = (id: string): Shape => ({ id, kind: 'section', x: 0, y: 0, w: 600, h: 400, text: id, color: 'white' })
const st = (anchor: Record<string, string>, state: string, label: string | null = null): SurfaceStatus =>
  ({ anchor, state, label, conversation: null })
const record = (status: SurfaceStatus[]): SurfaceRecord => ({
  id: 'srf_0123456789abcdef', target: { adapter: 'canvas', artifact: 'b' }, name: null, conductor: null,
  access: { default: 'allow', rules: [] }, status, last_seq: 1,
})
const shapes = [frame('fig'), node('srv', 40, 100), node('kp', 300, 100), node('proc', 300, 260)]
const view = { place: (s: Shape) => ({ x: s.x, y: s.y, w: s.w, h: s.h }), point: (p: { x: number; y: number }) => p }

afterEach(cleanup)

describe('reading the work on a board', () => {
  it('reads a status per box, and the newest running one as what is going on now', () => {
    const r = record([
      st({ shape: 'srv' }, 'done'),
      st({ shape: 'kp' }, 'running', 'writing the client'),
      st({ section: 'fig' }, 'running', 'drawing the plan'),
      st({ shape: 'gone' }, 'running', 'on a deleted box'),
    ])
    expect([...statusByShape(r).keys()]).toEqual(['srv', 'kp', 'gone'])
    // The deleted box's status is the newest, but there is no box to show it by.
    expect(workingNow(r, shapes)).toMatchObject({ id: 'fig', status: { label: 'drawing the plan' } })
    expect(workingNow(record([st({ shape: 'srv' }, 'done')]), shapes)).toBeNull()
  })
})

describe('the work drawn over a Work board', () => {
  it('rings each box by its state and captions the work going on now beside it', () => {
    render(<WorkInProgress view={view} shapes={shapes} record={record([
      st({ shape: 'srv' }, 'done'),
      st({ shape: 'kp' }, 'running', 'writing kirocli-client/helpers.mjs'),
    ])} />)
    expect(screen.getAllByTestId('work-ring').map(r => r.dataset.state)).toEqual(['done', 'running'])
    const caption = screen.getByTestId('work-caption')
    expect(caption.dataset.spot).toBe('kp')
    expect(caption.textContent).toContain('writing kirocli-client/helpers.mjs')
  })

  it('moves the one caption when the work moves on', () => {
    const { rerender } = render(<WorkInProgress view={view} shapes={shapes} record={record([st({ shape: 'kp' }, 'running', 'writing')])} />)
    const first = screen.getByTestId('work-caption')
    rerender(<WorkInProgress view={view} shapes={shapes} record={record([st({ shape: 'kp' }, 'done'), st({ shape: 'proc' }, 'running', 'testing')])} />)
    const moved = screen.getByTestId('work-caption')
    expect(moved).toBe(first)
    expect(moved.dataset.spot).toBe('proc')
    expect(moved.textContent).toContain('testing')
  })

  it('shows no caption once nothing is running', () => {
    render(<WorkInProgress view={view} shapes={shapes} record={record([st({ shape: 'kp' }, 'done')])} />)
    expect(screen.queryByTestId('work-caption')).toBeNull()
    expect(screen.getByTestId('work-ring').dataset.state).toBe('done')
  })
})

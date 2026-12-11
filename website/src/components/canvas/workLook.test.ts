import { describe, expect, it } from 'vitest'
import { DIAGRAM_LINES } from './connectorGeometry'
import { fromJsonCanvas, toJsonCanvas } from './jsonCanvas'
import { FRAME_HEAD } from './canvasModel'
import { ROUND, SQUARER, WORK_HEAD, WORK_HEAD_NESTED, badgeBox, cornersFor, dashOf, frameHeadFor, strokeOf, workText } from './workLook'

describe('a Work board look', () => {
  it('has squarer corners only on a Work board', () => {
    expect(cornersFor('diagram')).toEqual(SQUARER)
    expect(cornersFor('thinking')).toEqual(ROUND)
    expect(cornersFor(undefined)).toEqual(ROUND)
    expect(SQUARER.rect).toBeGreaterThan(0)
    expect(SQUARER.rect).toBeLessThan(ROUND.rect)
  })

  it('draws heavier and dotted lines', () => {
    expect(strokeOf({}, DIAGRAM_LINES)).toBe(1.5)
    expect(strokeOf({ weight: 'medium' }, DIAGRAM_LINES)).toBe(3)
    expect(strokeOf({ weight: 'thick' }, DIAGRAM_LINES)).toBeCloseTo(5)
    expect(dashOf({}, DIAGRAM_LINES)).toBeUndefined()
    expect(dashOf({ dashed: true }, DIAGRAM_LINES)).toBe('4.5 3.75')
    expect(dashOf({ dotted: true, dashed: true }, DIAGRAM_LINES)).toBe('0 3.75')
  })

  it('puts a round plate behind a step number and a squared one behind a word', () => {
    expect(badgeBox({ badge: 'dark', text: '1' }, SQUARER).borderRadius).toBe('50%')
    expect(badgeBox({ badge: 'green', text: 'Live' }, SQUARER).borderRadius).toBe(SQUARER.rect)
    expect(badgeBox({ text: 'Plain' }, SQUARER)).toEqual({})
    expect(workText({ badge: 'dark' }).color).toBe('#FFFFFF')
    expect(workText({ caps: true })).toMatchObject({ textTransform: 'uppercase' })
  })

  it('heads a frame at 32 on the board, 24 inside another, and keeps a figure part small', () => {
    expect(frameHeadFor(true, {}, false).titleSize).toBe(32)
    expect(frameHeadFor(true, {}, true).titleSize).toBe(24)
    expect(frameHeadFor(true, { smallTitle: true }, false)).toEqual(FRAME_HEAD)
    expect(frameHeadFor(false, {}, false)).toEqual(FRAME_HEAD)
    // Each band holds its title and subtitle.
    for (const h of [WORK_HEAD, WORK_HEAD_NESTED]) {
      expect(h.title + h.titleSize * 1.25).toBeLessThanOrEqual(h.band)
      expect(h.subtitle + h.subtitleSize * 1.3).toBeLessThanOrEqual(h.bandWithSubtitle)
    }
  })

  it('keeps badges, capitals, weights and dots through the file', () => {
    const doc = {
      kirocanvas: 1,
      mode: 'diagram',
      nodes: [
        { id: 'a', type: 'text', shape: 'text', x: 0, y: 0, width: 32, height: 32, text: '1', badge: 'dark' },
        { id: 'b', type: 'text', shape: 'text', x: 0, y: 60, width: 120, height: 24, text: 'guests', caps: true },
        { id: 'c', type: 'text', shape: 'rect', x: 300, y: 0, width: 160, height: 64, text: 'C' },
      ],
      edges: [{ id: 'l', fromNode: 'a', toNode: 'c', weight: 'thick', dotted: true }],
    }
    const canvas = fromJsonCanvas(doc)!
    const by = new Map(canvas.shapes.map(s => [s.id, s]))
    expect(by.get('a')!.badge).toBe('dark')
    expect(by.get('b')!.caps).toBe(true)
    expect(canvas.connectors[0]).toMatchObject({ weight: 'thick', dotted: true })
    const back = toJsonCanvas(canvas) as { nodes: Record<string, unknown>[]; edges: Record<string, unknown>[] }
    expect(back.nodes.find(n => n.id === 'a')!.badge).toBe('dark')
    expect(back.edges[0]).toMatchObject({ weight: 'thick', dotted: true })
  })
})

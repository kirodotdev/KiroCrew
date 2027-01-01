import { describe, expect, it } from 'vitest'
import { LITTLE_ROOM, ROOM, groupValues, layTimeline, pillWidth, pillsMeet, roomyTicks, scaleAxis } from './chartLayout'

describe('scaleAxis', () => {
  it.each([[50, 60], [1, 1.5], [0.3, 0.4], [999_999, 1_500_000], [7, 8]])('ends past %d on a round step', (top, max) => {
    const axis = scaleAxis(top)
    expect(axis.max).toBe(max)
    expect(axis.ticks[0]).toBe(0)
    expect(axis.ticks.at(-1)).toBe(max)
    expect(axis.ticks.length).toBeLessThanOrEqual(5)
  })
})

describe('groupValues', () => {
  it('names both ends of values too close to stand apart, and never joins the two sides of the limit', () => {
    expect(groupValues([16, 14, 31], 10, 60)).toEqual([{ from: 14, to: 16, over: true }, { from: 31, to: 31, over: true }])
    expect(groupValues([9, 11], 10, 60)).toEqual([{ from: 9, to: 9, over: false }, { from: 11, to: 11, over: true }])
    expect(groupValues([14, 22, 31], 10, 60, LITTLE_ROOM)).toEqual([{ from: 14, to: 31, over: true }])
    expect(groupValues([14, 14], 10, 60)).toEqual([{ from: 14, to: 14, over: true }])
  })
})

describe('pillsMeet', () => {
  it.each([[[99, 101], 100, true], [[20, 180], 100, false], [[99], 100, false], [[101], 100, false]])('%j against %d: %s', (values, limit, meet) => {
    expect(pillsMeet(groupValues(values, limit, 200), 200)).toBe(meet)
  })
})

describe('pillWidth', () => {
  it('is the width of the number as it is drawn, so a long decimal under the limit stays under its line', () => {
    const v = 1 / 6, limit = 0.2, { max } = scaleAxis(limit)
    const w = pillWidth({ from: v, to: v, over: false })
    expect(w).toBe('0.167'.length * 7.5 + 16)
    // Where the drawing puts it: at its value, kept inside the scale by half its width.
    const middle = Math.max(w / 2, Math.min(ROOM - w / 2, (v / max) * ROOM))
    expect(middle).toBeCloseTo((v / max) * ROOM, 5)
    expect(pillWidth({ from: 999_999, to: 1_500_000, over: true })).toBe('999,999–1,500,000'.length * 7.5 + 16)
  })

  it('takes two values that read the same as one number', () => {
    expect(pillWidth({ from: 0.16661, to: 0.16662, over: false })).toBe('0.167'.length * 7.5 + 16)
  })
})

describe('roomyTicks', () => {
  it('leaves out a number the last one, with its unit, would cover', () => {
    expect(roomyTicks([0, 500_000, 1_000_000, 1_500_000], 108)).toEqual([0, 1_500_000])
    expect(roomyTicks([0, 20, 40, 60], 36)).toEqual([0, 20, 40, 60])
  })
})

describe('layTimeline', () => {
  const backup = { name: 'Backup', from: '23:00', to: '00:40' }
  const deploy = { name: 'Deploy', from: '23:00', to: '23:30' }

  it('takes an end earlier than its start as the next day, and marks the clash and the free slot', () => {
    const { bars, notes, ticks } = layTimeline([backup, { ...deploy, move_to: '02:00' }])
    expect(bars.map(b => [b.row, b.move, b.clash])).toEqual([[0, false, false], [1, false, true], [1, true, false]])
    expect(notes).toEqual([{ kind: 'clash', move: false, at: '23:00' }, { kind: 'free', move: true, at: '02:00' }])
    expect(ticks.map(t => t.label)).toEqual(['22:00', '00:00', '02:00', '04:00'])
    // 100 minutes against 30: the bar that crosses midnight is drawn at its length.
    expect(bars[0].w / bars[1].w).toBeCloseTo(100 / 30)
  })

  it('says a move that still clashes clashes', () => {
    expect(layTimeline([backup, { ...deploy, move_to: '00:15' }]).notes.at(-1)).toEqual({ kind: 'clash', move: true, at: '00:15' })
  })

  it('still marks a clash between two rows that stay when another one moves', () => {
    const rows = [
      { name: 'A', from: '09:00', to: '11:00' },
      { name: 'B', from: '10:00', to: '11:00' },
      { name: 'C', from: '10:30', to: '11:00', move_to: '12:00' },
    ]
    const { bars, notes } = layTimeline(rows)
    expect(bars.map(b => [b.row, b.move, b.clash])).toEqual([[0, false, true], [1, false, true], [2, false, true], [2, true, false]])
    expect(notes).toEqual([
      { kind: 'clash', move: false, at: '10:00' },
      { kind: 'clash', move: false, at: '10:30' },
      { kind: 'free', move: true, at: '12:00' },
    ])
    // With no clash of their own, the rows that stay are not marked for the one that moves.
    expect(layTimeline([rows[0], rows[2]]).bars.map(b => b.clash)).toEqual([false, true, false])
  })

  it('says when the overlap starts, once, not when each row does', () => {
    const at = (...rows: string[][]) => layTimeline(rows.map(([from, to]) => ({ name: from, from, to }))).notes
    expect(at(['09:00', '11:00'], ['10:00', '10:30'])).toEqual([{ kind: 'clash', move: false, at: '10:00' }])
    expect(at(['23:00', '00:40'], ['00:15', '01:00'])).toEqual([{ kind: 'clash', move: false, at: '00:15' }])
    expect(at(['09:00', '12:00'], ['10:00', '10:30'], ['11:00', '13:00']).map(n => n.at)).toEqual(['10:00', '11:00'])
  })

  it('marks every row that overlaps when none moves, and none that only touch', () => {
    expect(layTimeline([backup, deploy]).bars.every(b => b.clash)).toBe(true)
    expect(layTimeline([backup, { name: 'Report', from: '00:40', to: '01:00' }]).bars.some(b => b.clash)).toBe(false)
  })

  it('keeps every bar on the line, also in a day with no empty hour', () => {
    const { bars } = layTimeline([{ name: 'A', from: '00:00', to: '13:00' }, { name: 'B', from: '12:00', to: '01:00' }])
    for (const b of bars) { expect(b.x).toBeGreaterThanOrEqual(0); expect(b.x + b.w).toBeLessThanOrEqual(100.001) }
    expect(bars.every(b => b.clash)).toBe(true)
  })
})

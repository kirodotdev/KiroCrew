// An unmeasured row is priced from its content, not from the mean of the
// measured rows. Measured on a 1000-row transcript (390 px phone, real
// browser): the mean was off by 243 px per row on average and the content
// model, refitted to the measured rows, by 12-17 px. The difference lands as
// content shift when a fast fling mounts never-measured rows.

import { describe, it, expect, beforeEach } from 'vitest'
import { HeightIndex, type RowHeightModel } from '../hooks/virtualizer/HeightIndex'
import { rowHeightFeatures, ROW_HEIGHT_PRIOR } from '../utils/rowHeightFeatures'
import type { DisplayItem } from '../pages/chat/types'

// Two kinds of rows: short text (true height 100 px) and a code row (true
// height 100 + 20 px per code line). Feature vector: [1, code lines].
const SHORT = [1, 0]
const code = (lines: number) => [1, lines]
const truth = (f: readonly number[]) => 100 + 20 * f[1]

function build(features: (readonly number[] | null)[], model: boolean) {
  const keys = features.map((_, i) => `r${i}`)
  const m: RowHeightModel = { features: (i) => features[i] ?? null, prior: [80, 10] }
  const idx = new HeightIndex(`model-${Math.random()}`, {
    rowCount: keys.length,
    estimate: 100,
    keyAt: (i) => keys[i] ?? null,
    model: model ? m : undefined,
  })
  return idx
}

describe('HeightIndex content model', () => {
  beforeEach(() => { localStorage.clear() })

  it('prices an unmeasured code row near its real height once the tail is measured', () => {
    // 200 rows, alternating short and 40-line code rows; the last 40 (the
    // screens the reader opened on) are measured.
    const feats = Array.from({ length: 200 }, (_, i) => (i % 2 ? code(40) : SHORT))
    const idx = build(feats, true)
    for (let i = 160; i < 200; i++) idx.setMeasured(i, truth(feats[i]))
    idx.sync(feats.length)
    const real = truth(code(40)) // 900
    expect(Math.abs(idx.getHeight(1) - real)).toBeLessThan(real * 0.1)
    expect(Math.abs(idx.getHeight(0) - truth(SHORT))).toBeLessThan(truth(SHORT) * 0.3)
    // The tree prices rows the same way.
    expect(idx.offsetOf(2)).toBe(idx.getHeight(0) + idx.getHeight(1))
  })

  it('beats the measured mean that the same rows get without a model', () => {
    const feats = Array.from({ length: 200 }, (_, i) => (i % 2 ? code(40) : SHORT))
    const err = (withModel: boolean) => {
      const idx = build(feats, withModel)
      for (let i = 160; i < 200; i++) idx.setMeasured(i, truth(feats[i]))
      idx.sync(feats.length)
      let e = 0
      for (let i = 0; i < 160; i++) e += Math.abs(idx.getHeight(i) - truth(feats[i]))
      return e / 160
    }
    // Without a model every row is the mean (500 px): 400 px off each.
    expect(err(false)).toBeGreaterThan(300)
    expect(err(true)).toBeLessThan(err(false) / 5)
  })

  it('uses the prior before anything is measured, and the mean for rows it cannot describe', () => {
    const feats = [code(10), null, SHORT]
    const idx = build(feats, true)
    idx.sync(3)
    expect(idx.getHeight(0)).toBe(80 + 10 * 10)
    idx.setMeasured(2, 100)
    idx.sync(3)
    // Row 1 has no features: priced at the measured mean, as without a model.
    expect(idx.getHeight(1)).toBe(100)
  })

  it('refits when a measurement lands, so the next sync prices with it', () => {
    const feats = [code(30), SHORT, code(30), SHORT]
    const idx = build(feats, true)
    idx.sync(4)
    const before = idx.getHeight(0)
    idx.setMeasured(2, 2000) // far above what the prior says for 30 lines
    idx.sync(4)
    expect(idx.getHeight(0)).toBeGreaterThan(before + 200)
  })

  it('learns nothing from a row that draws nothing', () => {
    // A hidden 30-line row: its 0 px says nothing of what a line takes.
    const feats = [code(30), code(30), SHORT]
    const idx = build(feats, true)
    idx.setMeasured(2, 100)
    idx.sync(3)
    const before = idx.getHeight(0)
    idx.setMeasured(1, 0)
    idx.sync(3)
    expect(idx.getHeight(1)).toBe(0)
    expect(idx.getHeight(0)).toBe(before)
  })

  it('keeps an estimate inside bounds for an odd feature vector', () => {
    const feats = [[1, -1000], [1, 1e6]]
    const idx = build(feats, true)
    idx.sync(2)
    expect(idx.getHeight(0)).toBeGreaterThanOrEqual(24)
    expect(idx.getHeight(1)).toBeLessThanOrEqual(4000)
  })
})

describe('rowHeightFeatures', () => {
  const msg = (role: string, content: string) => ({ role, content, cls: `msg msg-${role}` })
  const turn = (...msgs: ReturnType<typeof msg>[]): DisplayItem => ({
    kind: 'turn', complete: true, items: msgs.map((m, i) => ({ kind: 'single', msg: m, idx: i })),
  })

  it('counts code lines, table rows, prose and tool rows', () => {
    const md = [
      '## Title', '', 'One short paragraph.', '',
      '```ts', 'a()', 'b()', 'c()', '```', '',
      '| a | b |', '|---|---|', '| 1 | 2 |', '| 3 | 4 |',
    ].join('\n')
    const f = rowHeightFeatures(900)(turn(msg('user', 'hi'), msg('tool', 'ran'), msg('assistant', md)))
    expect(f).toHaveLength(ROW_HEIGHT_PRIOR.length)
    expect(f[1]).toBe(1) // user lines
    expect(f[4]).toBe(3) // code lines
    expect(f[5]).toBe(1) // code blocks
    expect(f[6]).toBe(3) // table rows (the rule is not a row)
    expect(f[7]).toBe(1) // tool rows
    expect(f[2]).toBe(2) // heading + paragraph, one line each
  })

  it('wraps long text into more lines on a narrow column', () => {
    const long = 'word '.repeat(200)
    const item = turn(msg('assistant', long))
    expect(rowHeightFeatures(390)(item)[2]).toBeGreaterThan(rowHeightFeatures(1200)(item)[2] * 2)
  })
})

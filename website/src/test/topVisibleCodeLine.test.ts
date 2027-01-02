/**
 * `topVisibleCodeLine` reads the editor's first code row at the top edge of its
 * scroll boxes, so Edit -> Preview can open the preview there. Layout is stubbed
 * per element: happy-dom has no layout engine.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { topVisibleCodeLine } from '../utils/pierreShadow'

afterEach(() => { document.body.replaceChildren() })

function box(el: Element, top: number, height: number) {
  el.getBoundingClientRect = () => ({ top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
}

/** An editor surface whose top edge is at `edge`, with one row per `[line, top, height]`. */
function editor(edge: number, rows: [number, number, number][]) {
  const surface = document.createElement('div')
  const host = document.createElement('diffs-container')
  const shadow = host.attachShadow({ mode: 'open' })
  for (const [line, top, height] of rows) {
    const row = document.createElement('div')
    row.setAttribute('data-line', String(line))
    row.textContent = `line ${line}`
    shadow.append(row)
    box(row, top, height)
  }
  surface.append(host)
  document.body.append(surface)
  box(surface, edge, 600)
  return surface
}

describe('topVisibleCodeLine', () => {
  it('reads the first row whose bottom is past the top edge', () => {
    const surface = editor(100, [[40, 60, 20], [41, 80, 20], [42, 100, 20], [43, 120, 20]])
    expect(topVisibleCodeLine(surface, surface)).toBe(42)
  })

  it('reads a row the edge cuts through when most of it shows', () => {
    const surface = editor(100, [[41, 80, 20], [42, 90, 60], [43, 150, 20]])
    expect(topVisibleCodeLine(surface, surface)).toBe(42)
  })

  it('skips a sliver left over from the row above', () => {
    const surface = editor(100, [[41, 76, 30], [42, 106, 30]])
    expect(topVisibleCodeLine(surface, surface)).toBe(42)
  })

  it('keeps a tall wrapped row whose shown part is under half but over the sliver', () => {
    const surface = editor(100, [[41, 0, 200], [42, 200, 20]])
    expect(topVisibleCodeLine(surface, surface)).toBe(41)
  })

  it('uses the lowest top of the scroll boxes passed', () => {
    const surface = editor(50, [[1, 50, 20], [2, 70, 20], [3, 90, 20], [4, 110, 20]])
    const outer = document.createElement('div')
    box(outer, 90, 600)
    expect(topVisibleCodeLine(surface, outer, surface)).toBe(3)
  })

  it('is undefined with no laid-out rows', () => {
    const surface = editor(100, [[1, 0, 0]])
    expect(topVisibleCodeLine(surface, surface)).toBeUndefined()
  })
})

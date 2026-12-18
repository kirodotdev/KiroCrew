/**
 * `alignLineToTop` moves a Pierre surface so a document line sits at its top
 * edge, after Pierre's own reveal has centred it. Rows live in each file's
 * shadow root; layout is stubbed because happy-dom has none.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { alignLineToTop } from '../pierre/PierreEditorImpl'
import { stubManualFrames } from './manualFrames'

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.replaceChildren()
})

function rect(top: number, height: number): DOMRect {
  return { top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) } as DOMRect
}

/** A container holding a 600 px Pierre surface at y=100, scrolled to `scrollTop`. */
function editor(scrollTop: number) {
  const container = document.createElement('div')
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  surface.scrollTop = scrollTop
  surface.getBoundingClientRect = () => rect(100, 600)
  const host = document.createElement('diffs-container')
  // Importing the editor registers Pierre's real `diffs-container`, which opens its own shadow root.
  const shadow = host.shadowRoot ?? host.attachShadow({ mode: 'open' })
  surface.append(host)
  container.append(surface)
  document.body.append(container)
  const addRow = (line: number, top: number) => {
    const row = document.createElement('div')
    row.setAttribute('data-line', String(line))
    row.getBoundingClientRect = () => rect(top, 20)
    shadow.append(row)
  }
  return { container, surface, addRow }
}

describe('alignLineToTop', () => {
  it('scrolls the surface by the row’s distance from its top edge', () => {
    const frames = stubManualFrames()
    const { container, surface, addRow } = editor(1000)
    addRow(350, 400)
    alignLineToTop(container, 350)
    frames.runFrame()
    expect(surface.scrollTop).toBe(1300)
  })

  it('waits for a row that is not built yet', () => {
    const frames = stubManualFrames()
    const { container, surface, addRow } = editor(1000)
    alignLineToTop(container, 350)
    frames.runFrame()
    expect(surface.scrollTop).toBe(1000)
    addRow(350, 250)
    frames.runFrame()
    expect(surface.scrollTop).toBe(1150)
  })

  it('gives up when the row never appears', () => {
    const frames = stubManualFrames()
    const { container, surface } = editor(1000)
    alignLineToTop(container, 350)
    for (let i = 0; i < 20; i++) frames.runFrame()
    expect(surface.scrollTop).toBe(1000)
  })
})

/**
 * `topVisibleSourceLine` reads the source line of the preview block at the top
 * edge of the scroll box, so Preview -> Edit can open the editor there. Layout is
 * stubbed per element: happy-dom has no layout engine.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { topVisibleSourceLine } from '../components/markdownPanelSourcePos'

afterEach(() => { document.body.replaceChildren() })

function box(el: Element, top: number, height: number) {
  el.getBoundingClientRect = () => ({ top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
}

/** A scroll box whose top edge is at `edge`, holding one `[data-block-start]` group. */
function preview(edge: number, blockStart = 1) {
  const viewport = document.createElement('div')
  const root = document.createElement('div')
  const group = document.createElement('div')
  group.setAttribute('data-block-start', String(blockStart))
  root.append(group)
  viewport.append(root)
  document.body.append(viewport)
  box(viewport, edge, 600)
  return { viewport, root, group }
}

function block(parent: Element, tag: string, pos: string, top: number, height: number) {
  const el = document.createElement(tag)
  el.setAttribute('data-sourcepos', pos)
  parent.append(el)
  box(el, top, height)
  return el
}

describe('topVisibleSourceLine', () => {
  it('reads the block that crosses the top edge', () => {
    const { viewport, root, group } = preview(100)
    block(group, 'p', '1:1-1:10', 0, 40)
    block(group, 'p', '3:1-6:20', 60, 80)
    block(group, 'p', '8:1-8:10', 150, 40)
    expect(topVisibleSourceLine(root, viewport)).toBe(3)
  })

  it('takes the first block below the edge when it falls in a gap', () => {
    const { viewport, root, group } = preview(100)
    block(group, 'p', '1:1-1:10', 0, 40)
    block(group, 'h2', '3:1-3:12', 120, 30)
    expect(topVisibleSourceLine(root, viewport)).toBe(3)
  })

  it('prefers the innermost block, so a long list lands on its visible item', () => {
    const { viewport, root, group } = preview(100)
    const list = block(group, 'ul', '10:1-30:5', 0, 400)
    block(list, 'li', '10:1-10:8', 0, 40)
    block(list, 'li', '14:1-16:8', 80, 60)
    block(list, 'li', '18:1-18:8', 150, 40)
    expect(topVisibleSourceLine(root, viewport)).toBe(14)
  })

  it('takes the next item when the edge falls in the gap between two list items', () => {
    const { viewport, root, group } = preview(100)
    const list = block(group, 'ul', '1:1-30:5', 0, 400)
    block(list, 'li', '1:1-1:8', 0, 40)
    block(list, 'li', '14:1-14:8', 50, 45)
    block(list, 'li', '18:1-18:8', 106, 40)
    expect(topVisibleSourceLine(root, viewport)).toBe(18)
  })

  it('keeps a crossing block when the next block below sits inside it but is no list', () => {
    const { viewport, root, group } = preview(100)
    const quote = block(group, 'blockquote', '5:1-12:5', 80, 200)
    block(quote, 'p', '7:1-7:8', 130, 40)
    expect(topVisibleSourceLine(root, viewport)).toBe(5)
  })

  it('shifts by the block group start, as the editor counts lines', () => {
    const { viewport, root, group } = preview(100, 41)
    block(group, 'p', '2:1-2:10', 90, 40)
    expect(topVisibleSourceLine(root, viewport)).toBe(42)
  })

  it('reads a fenced code block from its own source lines', () => {
    const { viewport, root } = preview(100)
    const fence = document.createElement('div')
    fence.setAttribute('data-source-lines', '20-28')
    root.append(fence)
    box(fence, 50, 200)
    expect(topVisibleSourceLine(root, viewport)).toBe(20)
  })

  it('has no line for a preview with no stamped blocks', () => {
    const { viewport, root, group } = preview(100)
    group.append(document.createElement('p'))
    expect(topVisibleSourceLine(root, viewport)).toBeUndefined()
  })
})

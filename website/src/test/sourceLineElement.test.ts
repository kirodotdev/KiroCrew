/**
 * `sourceLineElement` finds the preview element holding a source line, so Edit ->
 * Preview can scroll it to the top. Layout is stubbed per element: happy-dom has
 * no layout engine, and an element with no box counts as not rendered.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { sourceLineElement } from '../components/markdownPanelSourcePos'

afterEach(() => { document.body.replaceChildren() })

function laidOut(el: Element) {
  el.getBoundingClientRect = () => ({ top: 0, bottom: 10, height: 10, width: 100, left: 0, right: 100, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
  return el
}

function group(root: Element, blockStart = 1) {
  const g = document.createElement('div')
  g.setAttribute('data-block-start', String(blockStart))
  root.append(g)
  return g
}

function block(parent: Element, tag: string, pos: string) {
  const el = document.createElement(tag)
  el.setAttribute('data-sourcepos', pos)
  parent.append(laidOut(el))
  return el
}

function fence(parent: Element, lines: string) {
  const el = document.createElement('div')
  el.setAttribute('data-source-lines', lines)
  parent.append(laidOut(el))
  return el
}

function root() {
  const r = document.createElement('div')
  document.body.append(r)
  return r
}

describe('sourceLineElement', () => {
  it('finds the block whose lines take in the line', () => {
    const r = root()
    const g = group(r)
    block(g, 'p', '1:1-2:10')
    const p = block(g, 'p', '4:1-7:20')
    block(g, 'p', '9:1-9:10')
    expect(sourceLineElement(r, 5)).toBe(p)
  })

  it('takes the deepest of nested holders', () => {
    const r = root()
    const g = group(r)
    const list = block(g, 'ul', '3:1-8:10')
    block(list, 'li', '3:1-4:10')
    const li = block(list, 'li', '5:1-8:10')
    const p = block(li, 'p', '5:3-6:10')
    block(li, 'ul', '7:3-8:10')
    expect(sourceLineElement(r, 6)).toBe(p)
  })

  it('finds a fenced code block by its own lines', () => {
    const r = root()
    const g = group(r)
    block(g, 'p', '1:1-1:10')
    const code = fence(g, '3-12')
    block(g, 'p', '14:1-14:10')
    expect(sourceLineElement(r, 8)).toBe(code)
  })

  it('shifts positions by their block group’s first line', () => {
    const r = root()
    block(group(r, 1), 'p', '1:1-3:10')
    const p = block(group(r, 20), 'p', '2:1-4:10')
    expect(sourceLineElement(r, 22)).toBe(p)
  })

  it('takes the block before a line between blocks once a later one is rendered', () => {
    const r = root()
    const g = group(r)
    const first = block(g, 'p', '1:1-3:10')
    expect(sourceLineElement(r, 5)).toBeUndefined()
    block(g, 'p', '6:1-6:10')
    expect(sourceLineElement(r, 5)).toBe(first)
  })

  it('skips an element with no box', () => {
    const r = root()
    const g = group(r)
    const outer = block(g, 'div', '1:1-9:10')
    const hidden = document.createElement('p')
    hidden.setAttribute('data-sourcepos', '4:1-5:10')
    outer.append(hidden)
    expect(sourceLineElement(r, 4)).toBe(outer)
  })
})

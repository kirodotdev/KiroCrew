/**
 * `ref_again.js`: a ref whose element the page drew anew names that element again, or
 * nothing. The table is the one `test_browser_ref_again.py` runs in a real Chromium.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setHtml } from './domFixture'

const ROOT = join(__dirname, '../../..')
const HARNESS_DIR = join(ROOT, 'src/kiro_crew/browser_harness')

function source(name: string): string {
  const lines = readFileSync(join(HARNESS_DIR, name), 'utf8').split('\n')
  while (lines.length && (!lines[0].trim() || lines[0].trimStart().startsWith('//'))) lines.shift()
  return lines.join('\n').trim()
}

type Node = { ref?: string }
type Case = { name: string; shown: string; ref: number; now: string; in: string | null }
type World = Window & {
  __kcRefs: Map<string, Element>
  __kcNote: (shown: { nodes: Node[] }) => { nodes: Node[] }
  __kcAgain: (ref: string) => boolean
}
const world = window as unknown as World
const walk = () => (new Function(`return (${source('snapshot_walker.js')})`)() as { snapshot: () => { nodes: Node[] } }).snapshot()
const snapshot = () => world.__kcNote(walk())
const again = (ref: string) => world.__kcAgain(ref)
const cases = JSON.parse(readFileSync(join(ROOT, 'test/fixtures/browser_ref_again.json'), 'utf8')) as Case[]

beforeEach(() => {
  new Function(`return (${source('ref_again.js')})`)()()
  // happy-dom lays nothing out, so every element that is in the page counts as drawn.
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 10, 10))
})

afterEach(() => {
  vi.restoreAllMocks()
  setHtml(document.body, '')
})

describe('a ref whose element left the page', () => {
  it.each(cases)('$name', one => {
    setHtml(document.body, one.shown)
    const ref = snapshot().nodes.filter(node => node.ref)[one.ref].ref as string
    setHtml(document.body, one.now)
    snapshot()
    const found = again(ref)
    const el = world.__kcRefs.get(ref)
    const where = found ? el?.closest('li, p, label')?.textContent?.split(/\s+/).join(' ').trim() : null
    expect(where).toBe(one.in)
  })

  it('takes no other element for one that is still there, but hidden', () => {
    const page = '<p>Now <button>Go</button></p>'
    setHtml(document.body, page)
    const ref = snapshot().nodes.filter(node => node.ref)[0].ref as string
    const button = world.__kcRefs.get(ref) as HTMLElement
    button.closest('p')?.setAttribute('hidden', '')
    document.body.insertAdjacentHTML('beforeend', page)
    snapshot()
    expect(again(ref)).toBe(false)
    expect(world.__kcRefs.get(ref)).toBe(button)
  })

  it('finds both refs of one snapshot, and each of them again', () => {
    const page = '<p>City <input name="c"></p><p>Name <input name="n"></p>'
    setHtml(document.body, page)
    const [city, name] = snapshot().nodes.filter(node => node.ref).map(node => node.ref as string)
    for (const ref of [city, name, city]) {
      setHtml(document.body, page)
      snapshot()
      expect(again(ref)).toBe(true)
      expect(world.__kcRefs.get(ref)?.isConnected).toBe(true)
    }
  })

  it('takes nothing for the element while an outline was cut', () => {
    const page = '<p>City <input name="c"></p>'
    setHtml(document.body, page)
    const ref = snapshot().nodes.filter(node => node.ref)[0].ref as string
    setHtml(document.body, page)
    world.__kcNote({ ...walk(), error: 'the outline stops there' })
    expect(again(ref)).toBe(false)
  })

  it('takes nothing for an element of a frame', () => {
    const page = '<p>Name <button>Save</button></p>'
    const frame = document.implementation.createHTMLDocument('')
    const shown = { nodes: [{ ref: 'e900', role: 'button', name: 'Save' }] }
    const redraw = (within: Document) => {
      setHtml(within.body, page)
      world.__kcRefs.set('e900', within.querySelector('button') as Element)
      world.__kcNote(shown)
      setHtml(within.body, page)
      world.__kcRefs.set('e901', within.querySelector('button') as Element)
      world.__kcNote({ nodes: [{ ...shown.nodes[0], ref: 'e901' }] })
      return again('e900')
    }
    snapshot()
    expect(redraw(document)).toBe(true)
    expect(redraw(frame)).toBe(false)
  })

  it('takes a ref for nothing when the address names another record', () => {
    setHtml(document.body, '<p>Order <button>Cancel</button></p>')
    const ref = snapshot().nodes.filter(node => node.ref)[0].ref as string
    window.location.hash = '#/orders/102'
    setHtml(document.body, '<p>Order <button>Cancel</button></p>')
    snapshot()
    expect(again(ref)).toBe(false)
  })

  it('takes a ref of the page before for nothing on the next page', () => {
    setHtml(document.body, '<p><button>Go</button></p>')
    const ref = snapshot().nodes.filter(node => node.ref)[0].ref as string
    // A document that was opened since has none of what the one before kept.
    for (const name of ['__kcRefs', '__kcBefore', '__kcLast']) delete (window as unknown as Record<string, unknown>)[name]
    snapshot()
    world.__kcRefs.set(ref, document.querySelector('button') as Element)
    expect(again(ref)).toBe(false)
  })
})

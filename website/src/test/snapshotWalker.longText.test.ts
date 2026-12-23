/**
 * The walker sends page text over its cap as a head and the text after it.
 *
 * Element names, field values, option labels, frame titles, the visible text and
 * `read` answers are cut by the gateway, where the credential detector runs
 * (`credential_cut.cut_field`, `test_credential_cut.py`). The walker never cuts
 * such a text itself: it sends `cutHead`, the text up to the cap, and `cutAfter`,
 * the text the detector reads past it.
 */
import { join } from 'node:path'

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { readSource } from './readSource'
import { setHtml } from './domFixture'

const HARNESS_DIR = join(__dirname, '../../../src/kiro_crew/browser_harness')

function walkerSource(): string {
  const lines = readSource(join(HARNESS_DIR, 'snapshot_walker.js')).split('\n')
  while (lines.length && (!lines[0].trim() || lines[0].trimStart().startsWith('//'))) lines.shift()
  return lines.join('\n').trim()
}

type Cut = { cutHead: string; cutAfter?: string }
type Row = { ref: string; g?: string; w?: string; name: string | Cut; value?: string | Cut; options?: Array<{ label: string | Cut }> }
type Node = { role: string; name: string | Cut }
interface Walker {
  snapshot: () => { nodes: Node[] }
  check: (ref: string, kind: string, guard: string | undefined) => { ok: boolean; code?: string }
  observe: (o: unknown) => { elements?: Row[]; text?: string | Cut; fp?: string; read?: Record<string, unknown> }
}
const walker = (): Walker => new Function(`return (${walkerSource()})`)() as Walker

/** The detector's look-behind (`stream.CONTEXT`), pinned by `test_credential_cut.py`. */
const AFTER = 1024
/** *n* characters, no two places alike enough to hide a shift. */
const words = (n: number): string => Array.from({ length: n }, (_, i) => `${i} `).join('').slice(0, n)
const cutAt = (text: string, cap: number): Cut => ({
  cutHead: text.slice(0, cap),
  cutAfter: text.slice(cap, cap + AFTER),
})

type TickWindow = { __kcTick?: unknown; __kcTickDoc?: unknown }
const saved = {
  element: Element.prototype.getBoundingClientRect,
  range: Range.prototype.getBoundingClientRect,
}
beforeEach(() => {
  // `observe` would start change counters that never end; present ones are reused.
  ;(window as unknown as TickWindow).__kcTick = { m: 0, f: 0 }
  ;(window as unknown as TickWindow).__kcTickDoc = document
  // The test DOM lays nothing out: give every element and text run a box on screen.
  const box = () =>
    ({ x: 10, y: 20, left: 10, top: 20, width: 200, height: 24, right: 210, bottom: 44, toJSON: () => ({}) }) as DOMRect
  Element.prototype.getBoundingClientRect = box
  Range.prototype.getBoundingClientRect = box
  Object.defineProperty(HTMLElement.prototype, 'offsetParent', { configurable: true, get: () => document.body })
})
afterEach(() => {
  delete (window as unknown as TickWindow).__kcTick
  delete (window as unknown as TickWindow).__kcTickDoc
  Element.prototype.getBoundingClientRect = saved.element
  Range.prototype.getBoundingClientRect = saved.range
  delete (HTMLElement.prototype as { offsetParent?: unknown }).offsetParent
  document.body.replaceChildren()
})

describe('text over its cap goes with the text after it', () => {
  const long = 'x' + words(3999)

  it('an element name, a field value, an option label and a frame title', () => {
    setHtml(
      document.body,
      `<main><button aria-label="${long}">b</button><input id="q" value="${long}"><iframe title="${long}"></iframe>` +
        `<select id="s"><option selected>one</option><option>${long}</option></select></main>`,
    )
    const w = walker()
    const nodes = w.snapshot().nodes
    expect(nodes.find((n) => n.role === 'button')?.name).toEqual(cutAt(long, 120))
    expect(nodes.find((n) => n.role === 'iframe')?.name).toEqual(cutAt(long, 120))
    const rows = w.observe({ table: true }).elements ?? []
    expect(rows[0].name).toEqual(cutAt(long, 120))
    expect(rows.find((r) => r.value !== undefined)?.value).toEqual(cutAt(long, 120))
    expect(rows.find((r) => r.options)?.options?.[0]?.label).toEqual(cutAt(long.trim(), 120))
  })

  it('an editable element, whose text is read before it is cut', () => {
    setHtml(document.body, `<main><div id="e" contenteditable="true" role="textbox">${long}</div></main>`)
    const el = document.getElementById('e') as HTMLElement
    Object.defineProperty(el, 'innerText', { configurable: true, get: () => long })
    Object.defineProperty(el, 'isContentEditable', { configurable: true, get: () => true })
    const rows = walker().observe({ table: true }).elements ?? []
    expect(rows.find((r) => r.value !== undefined)?.value).toEqual(cutAt(long.trim(), 120))
  })

  it('the visible text, read on past its cap', () => {
    const lines = Array.from({ length: 80 }, (_, i) => `${i} ` + 'y'.repeat(60))
    setHtml(document.body, `<main>${lines.map((line) => `<p>${line}</p>`).join('')}</main>`)
    expect(walker().observe({ text: true }).text).toEqual(cutAt(lines.join('\n'), 3000))
  })

  it('each kind of read answer, and a run of long ones stays inside the reply cap', () => {
    setHtml(document.body, `<main><p id="p" data-k="${long}">${long}</p><input id="v" value="${long}"></main>`)
    const probes = [
      { name: 't', sel: '#p', prop: 'text' },
      { name: 'a', sel: '#p', prop: 'attr:data-k' },
      { name: 'v', sel: '#v', prop: 'value' },
    ]
    const read = walker().observe({ read: probes }).read
    expect(read).toEqual({ t: cutAt(long.trim(), 200), a: cutAt(long, 200), v: cutAt(long, 200) })
    // The size of the answer counts the heads only: sixteen fit, as sixteen cut texts did.
    const many = Array.from({ length: 16 }, (_, i) => ({ name: `r${i}`, sel: '#v', prop: 'value' }))
    expect(Object.keys(walker().observe({ read: many }).read ?? {})).toHaveLength(16)
  })

  it('a text at its cap goes as it is', () => {
    const text = 'z'.repeat(200)
    setHtml(document.body, `<main><p id="p">${text}</p></main>`)
    expect(walker().observe({ read: [{ name: 't', sel: '#p' }] }).read?.t).toBe(text)
  })
})

describe('only a listed text takes from the size one reply may carry', () => {
  it.each([
    ['Chinese', '\u5361\u7247 '],
    ['English', 'card words '],
  ])('thousands of nested wrappers with %s text leave a later card link its name', (_what, piece) => {
    const main = document.createElement('main')
    for (let group = 0; group < 60; group++) {
      let at: HTMLElement = main
      for (let depth = 0; depth < 50; depth++) at = at.appendChild(document.createElement('div'))
      at.textContent = piece.repeat(400)
    }
    const card = document.createElement('a')
    card.href = '/card'
    // As long as a wrapper's text: it fits only where no wrapper took the size.
    card.textContent = piece.repeat(400).trim()
    main.append(card)
    document.body.replaceChildren(main)
    expect(walker().snapshot().nodes).toMatchObject([{ role: 'link', name: cutAt(card.textContent, 120) }])
  })

  it('a text that does not fit leaves the room to a shorter one after it', () => {
    const main = document.createElement('main')
    const add = (n: number) => {
      const button = document.createElement('button')
      button.setAttribute('aria-label', '\u4e2d'.repeat(n))
      main.append(button)
    }
    const full = Math.floor(1500000 / (AFTER * 6))
    for (let i = 0; i < full; i++) add(2000)
    add(2000)
    add(200)
    document.body.replaceChildren(main)
    const names = walker().snapshot().nodes.map((n) => n.name)
    expect(names[full]).toEqual({ cutHead: '\u4e2d'.repeat(120) })
    expect(names[full + 1]).toEqual(cutAt('\u4e2d'.repeat(200), 120))
  })
})

describe('what a long text counts as', () => {
  it('a change past the cap changes the fingerprint and the hash of the row', () => {
    setHtml(document.body, '<main><button id="b">b</button></main>')
    const seen = (name: string) => {
      document.getElementById('b')?.setAttribute('aria-label', name)
      const out = walker().observe({ table: true })
      return { fp: out.fp, w: out.elements?.[0].w }
    }
    const head = 'w'.repeat(200)
    const first = seen(head + 'Next')
    expect(first.w).toBeTruthy()
    expect(seen(head + 'Next')).toEqual(first)
    const other = seen(head + 'Place order')
    expect(other.fp).not.toBe(first.fp)
    expect(other.w).not.toBe(first.w)
  })

  it('a change past all the walker sends changes neither, nor the text a judge would get', () => {
    // On main the row held 120 characters and an ellipsis, so a change past 120 was unseen.
    setHtml(document.body, '<main><button id="b">b</button></main>')
    const seen = (name: string) => {
      document.getElementById('b')?.setAttribute('aria-label', name)
      const row = walker().observe({ table: true }).elements?.[0]
      return { w: row?.w, name: row?.name }
    }
    const read = 'w'.repeat(120 + AFTER)
    expect(seen(read + 'Next')).toEqual(seen(read + 'Place order'))
    expect(seen(read.slice(0, -1) + 'N').w).not.toBe(seen(read.slice(0, -1) + 'P').w)
  })

  it.each([
    ['Chinese text', '\u4e2d', 6],
    ['accented Latin text', '\u00e9', 6],
    ['quotes', '"', 2],
    ['English letters', 'a', 1],
  ])('past the size one reply may carry, %s goes without the text after it', (_what, char, bytes) => {
    const name = char.repeat(2000)
    const count = Math.floor(1500000 / (AFTER * bytes))
    const total = Math.min(count + 5, 1500)
    const button = document.createElement('button')
    button.setAttribute('aria-label', name)
    const main = document.createElement('main')
    for (let i = 0; i < total; i++) main.append(button.cloneNode())
    document.body.replaceChildren(main)
    const names = walker().snapshot().nodes.map((n) => n.name)
    expect(names).toHaveLength(total)
    expect(names.slice(0, count)).toEqual(Array(Math.min(count, total)).fill(cutAt(name, 120)))
    expect(names.slice(count)).toEqual(Array(total - Math.min(count, total)).fill({ cutHead: name.slice(0, 120) }))
  })
})

describe('an answer about an element whose long text changed is not used', () => {
  const full = 'n'.repeat(120)
  const setups: Array<[string, string, (el: HTMLElement, text: string) => void]> = [
    ['a name', '<main><button id="b">b</button></main>', (el, text) => el.setAttribute('aria-label', text)],
    [
      'the text of an editable element',
      '<main><div id="b" role="textbox" aria-label="Note"></div></main>',
      (el, text) => {
        Object.defineProperty(el, 'innerText', { configurable: true, get: () => text })
        Object.defineProperty(el, 'isContentEditable', { configurable: true, get: () => true })
      },
    ],
    ['the value of a field', '<main><input id="b" aria-label="Note"></main>', (el, text) => {
      ;(el as HTMLInputElement).value = text
    }],
  ]
  const changes: Array<[string, string, string]> = [
    ['grows past the cap', full, `${full} and pay`],
    ['shrinks to the cap', `${full} and pay`, full],
    ['changes past the cap', `${full} and pay`, `${full} and get`],
    ['changes past all the walker sends', `${full.repeat(12)}pay`, `${full.repeat(12)}get`],
  ]
  const cases = setups.flatMap((setup) => changes.map((change) => [setup, change] as const))

  it.each(cases.map(([s, c]) => [`${s[0]} ${c[0]}`, s, c] as const))('%s', (_what, [, html, put], [, before, after]) => {
    setHtml(document.body, html)
    const el = document.getElementById('b') as HTMLElement
    // The test DOM has no hit test: the element is what lies at its centre.
    document.elementFromPoint = () => el
    try {
      put(el, before)
      const w = walker()
      const row = w.observe({ table: true }).elements?.[0]
      expect(w.check(row?.ref ?? '', 'click', row?.g)).toMatchObject({ ok: true })
      put(el, after)
      expect(w.check(row?.ref ?? '', 'click', row?.g)).toEqual({ ok: false, code: 'stale' })
      put(el, before)
      expect(w.check(row?.ref ?? '', 'click', row?.g)).toMatchObject({ ok: true })
    } finally {
      delete (document as { elementFromPoint?: unknown }).elementFromPoint
    }
  })
})

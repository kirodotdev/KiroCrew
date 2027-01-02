/**
 * No reader of the page walker shows what a field marked secret holds.
 *
 * `test/fixtures/walker_secret_fields.json` is the table: page shapes by readers.
 * Each shape is read twice. With its secret mark, no reader shows the value. With
 * the mark taken off, the readers in `shown` do, so an empty cell is the rule at
 * work and not a reader that saw nothing. `test/test_browser_walker_secret_fields.py`
 * runs the same table in a real Chromium, where `shown` is exact.
 *
 * happy-dom has no layout: every node gets one box in the viewport.
 */
import { createRequire } from 'node:module'
import { join } from 'node:path'

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { annotationLabel, type AnnotationItem } from '../utils/browserAnnotations'
import { formatAnnotationDraft } from '../utils/browserAnnotations.prompt'
import { setHtml } from './domFixture'
import { readSource } from './readSource'

const ROOT = join(__dirname, '../../..')

interface Shape {
  name: string
  html: string
  mark: string
  shown: string[]
  shadow?: string
  inner?: string
}
interface Table {
  shells: Array<{ name: string; html: string; shadow?: string }>
  containers: string[]
  value: string
  readers: Record<string, string>
  offered: string
  offeredShown: string[]
  controls: Array<{ html: string; role: string; name: string }>
  terms: string[][]
  oddCapitals: string[]
  ordinary: string[]
  shapes: Shape[]
}
const TABLE = JSON.parse(readSource(join(ROOT, 'test/fixtures/walker_secret_fields.json'))) as Table
const SHAPES = TABLE.shapes.map((shape) => [shape.name, shape] as const)

const SOURCE = readSource(join(ROOT, 'src/kiro_crew/browser_harness/snapshot_walker.js'))
  .split('\n')
  .filter((line) => !line.trimStart().startsWith('//'))
  .join('\n')
  .trim()

function call<T = unknown>(method: string): T {
  return new Function(`return (${SOURCE}).${method}`)() as T
}

/** The html read's reader, which `browser_harness/html_read.py` installs in the walker's world. */
const HTML_READER = readSource(join(ROOT, 'src/kiro_crew/browser_harness/snapshot_walker_html.js'))

/** Whether the text read and the html read of the page keep the value's text node: the html
 * read writes it as one mark in the element that holds it, which a class names. */
function keepsValue(): { text: boolean; html: boolean } {
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  let node = walk.nextNode()
  while (node && !(node as Text).data.includes(TABLE.value)) node = walk.nextNode()
  node!.parentElement!.classList.add('kc-holder')
  new Function(HTML_READER)()
  const html = call<{ content: string }>("read(null, 'html')").content
  const holder = new DOMParser().parseFromString(html, 'text/html').querySelector('.kc-holder')
  return {
    text: String(call('read(null).content')).includes(TABLE.value),
    html: !!holder && [...holder.childNodes].some((n) => n.nodeType === Node.TEXT_NODE),
  }
}

function draw(shape: Shape, marked: boolean): void {
  const mark = marked ? shape.mark : ''
  setHtml(document.body, shape.html.replace('@@', mark))
  let host = document.querySelector('x-otp')
  let slotted: Node | null = host?.firstChild ?? null
  for (const part of [shape.shadow, shape.inner]) {
    if (!host || !part) continue
    const root = host.attachShadow({ mode: 'open' })
    setHtml(root, part.replace('@@', mark))
    const slot = root.querySelector('slot')!
    // happy-dom does not connect a node to its assigned slot, nor a slot to its nodes.
    const node = slotted!
    Object.defineProperty(node, 'assignedSlot', { get: () => slot })
    slot.assignedNodes = () => [node]
    host = root.querySelector('x-otp')
    slotted = slot
  }
}

/** The readers whose answer gives the value away: the text itself, a yes, or a box around it. */
function leaks(): string[] {
  return Object.keys(TABLE.readers).filter((name) => {
    const out = call(TABLE.readers[name])
    return out === true || (name === 'locate' ? (out as unknown[]).length > 0 : JSON.stringify(out).includes(TABLE.value))
  })
}

const BOX = { x: 0, y: 0, left: 0, top: 0, width: 100, height: 20, right: 100, bottom: 20, toJSON: () => ({}) } as DOMRect
const realStyle = window.getComputedStyle.bind(window)

beforeEach(() => {
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(BOX)
  vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([BOX] as unknown as DOMRectList)
  vi.spyOn(Range.prototype, 'getBoundingClientRect').mockReturnValue(BOX)
  vi.spyOn(Range.prototype, 'getClientRects').mockReturnValue([BOX] as unknown as DOMRectList)
  // In a browser no `innerText` around a textarea has its text (`IN_TEXT` in
  // `test_browser_walker_secret_fields.py`); happy-dom's has.
  const own = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'innerText')!
  vi.spyOn(HTMLElement.prototype, 'innerText', 'get').mockImplementation(function (this: HTMLElement) {
    const inside = Array.from(Element.prototype.querySelectorAll.call(this, 'textarea'), (el) => [el, [...el.childNodes]] as const)
    inside.forEach(([el]) => el.replaceChildren())
    const text = own.get!.call(this) as string
    inside.forEach(([el, kids]) => el.replaceChildren(...kids))
    return text
  })
  // happy-dom omits the initial visibility value, and `textTransform`.
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el) => new Proxy(realStyle(el), {
    get: (style, key) => {
      if (key === 'textTransform') return (el as HTMLElement).style.getPropertyValue('text-transform')
      return Reflect.get(style, key) || (key === 'visibility' ? 'visible' : '')
    },
  }))
  // Present change counters are reused; new ones would start a frame loop.
  vi.stubGlobal('__kcTick', { m: 0, f: 0 })
  vi.stubGlobal('__kcTickDoc', document)
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.body.replaceChildren()
})

describe('what a field marked secret holds', () => {
  it.each(SHAPES)('%s: no reader shows it', (_name, shape) => {
    draw(shape, true)
    expect(leaks()).toEqual([])
  })

  it.each(SHAPES)('%s: without the mark, its readers show it', (_name, shape) => {
    draw(shape, false)
    expect(leaks()).toEqual(expect.arrayContaining(shape.shown))
    expect(shape.shown).not.toEqual([])
  })

  it.each(SHAPES.filter(([, shape]) => shape.shown.includes('read')))(
    '%s: the html read leaves out the text the text read leaves out',
    (_name, shape) => {
      draw(shape, false)
      expect(keepsValue()).toEqual({ text: true, html: true })
      draw(shape, true)
      expect(keepsValue()).toEqual({ text: false, html: false })
    },
  )

  it('shows the options a secret select offers, as a native one lists them, but not the chosen one', () => {
    draw({ name: 'offered', html: TABLE.offered, mark: '', shown: [] }, true)
    expect(leaks()).toEqual(TABLE.offeredShown)
    setHtml(
      document.body,
      '<div role="combobox" id="token-picker" aria-label="Token">Blue' +
        '<div role="option" aria-selected="true">Blue</div><div role="option">Red</div></div>' +
        '<select name="token" aria-label="Token"><option selected>Blue</option><option>Red</option></select>',
    )
    type Row = { role: string; name: string; value?: string; options?: Array<{ label: string }> }
    const rows = call<{ elements: Row[] }>('observe({table:true})').elements
    // An element with no name of its own is called by its role.
    expect(rows.map((r) => [r.role, r.name, r.value, r.options?.map((o) => o.label)])).toEqual([
      ['combobox', 'Token', undefined, undefined],
      ['option', 'option', undefined, undefined],
      ['option', 'Red', undefined, undefined],
      ['combobox', 'Token', undefined, ['Red']],
    ])
  })

  it('leaves the field listed, with its label and a ref to fill it by', () => {
    setHtml(
      document.body,
      '<label>Enter the code <span role="textbox" autocomplete="one-time-code">493021</span></label>' +
        '<label>Choose a token<i role="combobox" id="token-picker"><input value="493021"></i></label>' +
        '<input name="passcode" placeholder="Passcode" value="493021">',
    )
    type Node = { role: string; name: string; ref?: string }
    const nodes = call<{ nodes: Node[] }>('snapshot()').nodes
    expect(nodes.map((n) => [n.role, n.name, !!n.ref])).toEqual([
      ['textbox', 'Enter the code', true],
      ['combobox', 'Choose a token', true],
      ['textbox', 'Choose a token', true],
      ['textbox', 'Passcode', true],
    ])
  })
})

describe('an element with several roles', () => {
  it('is listed by the first one known', () => {
    const roles = ['searchbox textbox', 'region textbox', 'heading link', 'BUTTON', 'made-up']
    setHtml(document.body, roles.map((role) => `<div role="${role}" tabindex="0">Words</div>`).join(''))
    expect(call<{ nodes: Array<{ role: string }> }>('snapshot()').nodes.map((n) => n.role))
      .toEqual(['searchbox', 'textbox', 'heading', 'button', 'made-up'])
  })
})

/** A term joined, with each separator and in camelCase, by {alone, a word before, after, both}. */
function spellings(words: string[]): string[] {
  const glued = words.join('')
  const names = [['', ''], ['login', ''], ['', 'input'], ['login', 'input']].flatMap(([before, after]) => {
    const beside = (term: string, sep: string) => [before, term, after].filter(Boolean).join(sep)
    const camel = (parts: string[]) => [before, ...parts, after].filter(Boolean)
      .map((part, i) => (i ? part[0].toUpperCase() + part.slice(1) : part)).join('')
    return [beside(glued, '-'), ...['-', '_', ' '].map((sep) => beside(words.join(sep), sep)), camel(words), camel([glued])]
  })
  return [...new Set(names)]
}

describe('the name rule', () => {
  const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
  const overlayName = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return accName(el)`) as (el: Element) => string

  /** How the walker counts a filled input of that name, and how the annotation overlay names it. */
  function judged(name: string): [number, string] {
    const input = document.createElement('input')
    input.setAttribute('name', name)
    input.setAttribute('value', '1')
    document.body.replaceChildren(input)
    return [call<number>('secretValues()'), overlayName(input)]
  }

  it.each([...TABLE.terms.flatMap(spellings), ...TABLE.oddCapitals])('%s names a secret field', (name) => {
    expect(judged(name)).toEqual([1, ''])
  })

  it.each(TABLE.ordinary)('%s does not', (name) => {
    expect(judged(name)).toEqual([0, '1'])
  })

  it('never joins two attributes into one name', () => {
    setHtml(document.body, '<input name="api" id="key" value="1">')
    expect(call('secretValues()')).toBe(0)
    expect(overlayName(document.querySelector('input')!)).toBe('1')
  })
})

describe('a field in an element with a secret name', () => {
  const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
  const overlayName = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return accName(el)`) as (el: Element) => string
  const read = (field: Element) => JSON.stringify([
    call('snapshot()'), call('observe({ table: true, read: [{ name: "v", sel: "input,textarea", prop: "value" }] })'), call('glance()'), overlayName(field),
  ])

  it.each(TABLE.shells.map((shell) => [shell.name, shell] as const))('takes the name of the custom element around it: %s', (_name, { html, shadow }) => {
    for (const name of ['row', 'otp']) {
      setHtml(document.body, html.replace('@', name))
      let root: ParentNode = document.body
      if (shadow) setHtml((root = document.body.firstElementChild!.attachShadow({ mode: 'open' })) as unknown as Element, shadow)
      const field = root.querySelector('input,textarea')!
      expect(read(field).includes('493021')).toBe(name === 'row')
      expect(call<number>('secretValues()') > 0).toBe(name === 'otp')
      field.setAttribute('aria-label', 'Your code')
      expect([overlayName(field), read(field).includes('Your code')]).toEqual(['Your code', true])
      // A label is no name of its own; with one, it is judged by that alone, but for a one-letter box.
      if (!shadow) expect(read(field).includes('493021')).toBe(name === 'row')
      field.setAttribute('name', 'field1')
      if (!shadow) expect(read(field).includes('493021')).toBe(name === 'row' || !field.hasAttribute('maxlength'))
    }
  })

  it('treats value and note alike as the id of an editable box', () => {
    for (const id of ['otp', 'row']) {
      setHtml(document.body, `<app-otp id="${id}"><b contenteditable="true" id="note">493021</b></app-otp>`)
      const box = document.querySelector('b')!
      const expected = [read(box).replaceAll('note', 'value'), call('secretValues()')]
      box.id = 'value'
      expect([read(box), call('secretValues()')]).toEqual(expected)
    }
  })

  it.each(TABLE.containers)('is not in a container of controls: %s', (html) => {
    const names = ['mei', 'Continue', 'Need help?', 'Keep me signed in']
    setHtml(document.body, html.split('*').join('<input name="user" value="mei"><button>Continue</button><a href="#h">Need help?</a><label><input type="checkbox">Keep me signed in</label>'))
    const outline = call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)
    expect(names.filter((name) => !outline.includes(name))).toEqual([])
    expect([...document.querySelectorAll('input,button,a')].slice(0, 4).map(overlayName)).toEqual(names)
    expect(call('secretValues()')).toBe(0)
  })
})

describe('every source of a text, on every kind of element, by how a secret field holds it', () => {
  it('gives nothing of what the field holds and loses no choice it only offers', () => {
    const sources = readSource(join(ROOT, 'test/fixtures/walker_secret_sources.js')).trim()
    const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
    const overlayName = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return accName(el)`)
    // happy-dom does not hit-test, tells the overlay no slot, and hands out a form as another object than the one its
    // children know. One kind is enough here: Chromium takes them all.
    const run = new Function(`return (${sources})`)() as (...args: unknown[]) => { shown: number; leaks: string[]; losses: string[] }
    const out = run(new Function(`return (${SOURCE})`)(), overlayName, (reader: string, _kind: string, holder: string) => reader === 'pick' || holder.endsWith('is a form') || (reader === 'overlay' && holder.includes('in a slot')), (kind: string) => kind === 'button')
    expect(out.shown).toBeGreaterThan(800)
    expect(out.leaks).toEqual([])
    expect(out.losses).toEqual([])
  })

  it('is one line with a ref and no name, and nothing read, for a frame it holds', () => {
    setHtml(document.body, '<iframe title="Ad"></iframe><div role="textbox" id="otp"><iframe title="493021"></iframe><iframe></iframe></div>')
    const [ad, own, other] = document.querySelectorAll('iframe')
    const inner = document.implementation.createHTMLDocument('')
    setHtml(inner.body, '<button>493021</button>')
    // One this page can read, and two it cannot: only the one outside the field has a slot.
    for (const [frame, doc] of [[ad, null], [own, inner], [other, null]] as const) Object.defineProperty(frame, 'contentDocument', { get: () => doc, configurable: true })
    type Node = { role: string; name: string; ref?: string; slot?: number }
    expect(call<{ nodes: Node[] }>('snapshot()').nodes.map((n) => [n.role, n.name, !!n.ref, n.slot])).toEqual([
      ['iframe', 'Ad', false, 0], ['textbox', '', true, undefined], ['iframe', '', true, undefined], ['iframe', '', true, undefined],
    ])
    expect([call('secretValues()'), call('passwordBoxes()')]).toEqual([2, 2])
  })

  it('finds the list a field points at inside an open shadow root', () => {
    setHtml(document.body, '<x-field></x-field>')
    const root = document.querySelector('x-field')!.attachShadow({ mode: 'open' })
    setHtml(root, '<input role="combobox" id="otp" aria-controls="list"><div role="listbox" id="list"><div role="option">Red</div>' +
      '<div role="option" aria-selected="true">Blue</div></div>')
    const { content } = call<{ content: string }>('read(null)')
    expect([content.includes('Red'), content.includes('Blue')]).toEqual([true, false])
  })

  it('gives no option of an ordinary select that a secret field names, and keeps the others', () => {
    const page = (id: string, chosen: string) =>
      `<input role="combobox" id="${id}" aria-activedescendant="part"><select class="c"><option>Red</option><option>Blue</option><option id="part" ${chosen}>493021</option></select>`
    const read = () => JSON.stringify(call('observe({ table: true, text: true, read: [{ name: "v", sel: ".c", prop: "value" }, { name: "t", sel: ".c", prop: "text" }] })'))
    for (const chosen of ['', 'selected']) {
      setHtml(document.body, page('row', chosen))
      expect(read()).toContain('493021')
      setHtml(document.body, page('otp', chosen))
      expect(read()).not.toContain('493021')
      expect(read()).toContain('Blue')
    }
  })

  it.each([
    ['<option value="r" selected>Red</option><option id="passcode" value="493021" selected>Blue</option>', 'r'],
    ['<option id="passcode" value="493021" selected>Blue</option><option value="r" selected>Red</option>', ''],
    ['<option value="r">Red</option>', ''],
  ])('gives the value of a list by the one option it comes from: %s', (options, value) => {
    setHtml(document.body, `<select multiple class="c">${options}</select>`)
    const out = call<{ read: { v: string }; elements: Array<{ value?: string }> }>('observe({ table: true, read: [{ name: "v", sel: ".c", prop: "value" }] })')
    expect([out.read.v, out.elements[0].value ?? '']).toEqual([value, value])
    expect(JSON.stringify(out)).not.toContain('493021')
  })

  it.each([
    ['true', 'true'], ['FALSE', 'false'], ['mixed', 'mixed'],
    ['', undefined], ['undefined', undefined], ['493021', undefined], ['true 493021', undefined],
  ])('gives an ARIA state as the state it is and nothing else: %s', (raw, state) => {
    setHtml(document.body, `<div role="option" tabindex="0" aria-checked="${raw}" aria-selected="${raw}" aria-expanded="${raw}">Blue</div>`)
    const [row] = call<{ elements: Array<Record<string, unknown>> }>('observe({ table: true })').elements
    expect([row.checked, row.selected, row.expanded]).toEqual([state, state, state])
  })

  it('takes a label from the tree the field stands in', () => {
    setHtml(document.body, '<label id="l" for="f">Search the site</label><b id="b">Page</b><x-field></x-field>')
    const root = document.querySelector('x-field')!.attachShadow({ mode: 'open' })
    setHtml(root as unknown as Element, '<label for="f">Your code</label><span id="b">Sent by text</span>' +
      '<div role="combobox" id="otp"><input id="f"></div><input aria-labelledby="b"><input aria-labelledby="l"><label for="g">Your town</label><input id="g">')
    const names = call<{ nodes: Array<{ role: string; name: string }> }>('snapshot()').nodes.filter((n) => n.role === 'textbox').map((n) => n.name)
    // An id of the page around it names nothing in there.
    expect(names).toEqual(['Your code', 'Sent by text', '', 'Your town'])
    const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
    const overlayName = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return accName(el)`) as (el: Element) => string
    // The overlay picks a secret field, never a part of one.
    expect([...root.querySelectorAll('input')].map(overlayName)).toEqual(['', 'Sent by text', '', 'Your town'])
  })

  it.each([
    ['iframe', 'title', 'Data: quarterly results', true],
    ['iframe', 'name', 'data:row', true],
    ['iframe', 'src', 'https://example.com/', true],
    ['iframe', 'src', 'data:text/html,<input value=493021>', false],
    ['iframe', 'SRC', ' javascript:"493021"', false],
    ['iframe', 'data-src', 'data:text/html,<input value=493021>', false],
    ['iframe', 'srcdoc', '<input value=493021>', false],
    ['object', 'data', 'data:text/html,<input value=493021>', false],
    ['embed', 'src', 'data:text/html,<input value=493021>', false],
    ['object', 'aria-label', 'Data: quarterly results', true],
  ])('reads what describes an embedded page and not what carries it: %s %s %s', (tag, name, text, shown) => {
    const el = document.createElement(tag)
    el.className = 'c'
    // Not in the page while it is set: happy-dom would load it.
    el.setAttribute(name, text)
    document.body.replaceChildren(el)
    const out = call<{ read: { v: string | null } }>(`observe({ read: [{ name: "v", sel: ".c", prop: "attr:${name}" }] })`)
    expect(out.read.v).toBe(shown ? text : null)
  })

  it('names no value it withheld when an option is selected by its words', () => {
    setHtml(document.body, '<select class="c"><option value="r">Red</option><option id="passcode" value="493021">Blue</option></select>')
    const ref = call<{ elements: Array<{ ref: string }> }>('observe({ table: true })').elements[0].ref
    expect(call(`selectOption("${ref}", ["Blue"])`)).toEqual({ ok: true, selected: [''] })
    expect(call(`selectOption("${ref}", ["Red"])`)).toEqual({ ok: true, selected: ['r'] })
  })

  it('gives no value or label that the browser makes of text a field holds', () => {
    const values = (html: string) => {
      setHtml(document.body, html)
      return JSON.stringify(call('observe({ table: true, read: [{ name: "v", sel: ".c", prop: "value" }] })'))
    }
    const shapes = [
      (id: string) => `<output class="c">Code <span role="textbox" id="${id}">493021</span></output>`,
      (id: string) => `<div role="textbox" id="${id}" aria-owns="part"></div><select class="c"><option>Red</option><option><span id="part">493021</span></option></select>`,
      (id: string) => `<div role="textbox" id="${id}" aria-owns="part"></div><select class="c"><option selected><span id="part">493021</span></option></select>`,
    ]
    for (const shape of shapes) {
      expect(values(shape('row'))).toContain('493021')
      expect(values(shape('otp'))).not.toContain('493021')
    }
    // An option whose own name is secret keeps its words, and not what it stands for.
    for (const chosen of ['', 'selected']) {
      const out = values(`<select class="c"><option>Red</option><option id="passcode" value="493021" ${chosen}>Blue</option></select>`)
      expect([out.includes('493021'), chosen ? true : out.includes('Blue')]).toEqual([false, true])
    }
    // An ordinary output gives its value.
    expect(values('<output class="c">12</output>')).toContain('12')
  })

  it('takes no key from a box that is only ticked, unless a field holds it', () => {
    const focused = (html: string) => {
      setHtml(document.body, html)
      document.querySelector<HTMLElement>('.c')!.focus()
      return call<{ secret: boolean; secretish: boolean }>('activeField()')
    }
    const box = '<input type="checkbox" class="c" name="showPassphrase">'
    expect(focused(box)).toMatchObject({ secret: false, secretish: true })
    expect(focused(`<div role="combobox" id="otp">${box}</div>`)).toMatchObject({ secret: true })
    expect(focused('<input class="c" name="passphrase" value="1">')).toMatchObject({ secret: true })
  })

  it('takes no copy key in a frame that a secret field holds, whatever has focus in it', () => {
    for (const [id, held] of [['otp', true], ['row', false]] as const) {
      setHtml(document.body, `<div role="textbox" id="${id}"><iframe></iframe></div>`)
      const frame = document.querySelector('iframe')!
      const inner = document.implementation.createHTMLDocument('')
      setHtml(inner.body, '<p>493021</p><a href="#r">More</a>')
      Object.defineProperty(inner, 'defaultView', { value: { frameElement: frame } })
      Object.defineProperty(frame, 'contentDocument', { get: () => inner, configurable: true })
      Object.defineProperty(document, 'activeElement', { get: () => frame, configurable: true })
      try {
        for (const at of [inner.body, inner.querySelector('a')!]) {
          Object.defineProperty(inner, 'activeElement', { value: at, configurable: true })
          expect(call('activeField()')).toMatchObject({ focused: at !== inner.body, secret: held })
        }
      } finally {
        delete (document as { activeElement?: Element }).activeElement
      }
    }
  })

  it.each([
    ['<input type="checkbox" name="showPassphrase">', false],
    ['<input type="checkbox" name="showPassphrase" checked>', false],
    ['<input type="radio" name="passcode">', false],
    ['<input type="checkbox" name="passcode" value="493021">', true],
    ['<input name="passcode">', false],
    ['<input name="passcode" value="on">', true],
    ['<input type="checkbox" name="agree" data-kc-asked>', true],
  ])('holds back a selector on a value only where a secret field has one: %s', (html, blocked) => {
    setHtml(document.body, html)
    expect(call("selectorBlocked('button[value=continue]')")).toBe(blocked)
  })

  it('gives no document that a frame carries in an attribute', () => {
    setHtml(document.body, '<iframe class="c" title="Ad" srcdoc="<input name=otp value=493021>"></iframe>')
    const probe = (prop: string) => call(`observe({ read: [{ name: "p", sel: ".c", prop: "${prop}" }] }).read.p`)
    expect([probe('attr:srcdoc'), probe('attr:SRCDOC'), probe('attr:title')]).toEqual([null, null, 'Ad'])
    for (const [src, want] of [[' Data:text/html,<input name=otp value=493021>', null], ['javascript:493021', null], [' VBScript:493021', null], ['da&#10;ta:text/html,493021', null], ['java&#9;script:493021', null], ['/ad?id=1', '/ad?id=1']] as const) {
      setHtml(document.body, `<iframe class="c" src="${src}"></iframe>`)
      expect(probe('attr:src')).toBe(want)
    }
  })

  it('reads past a form whose controls are named like its shadow root', () => {
    setHtml(document.body, '<form><input name="shadowRoot"><input name="shadowRoot"></form><div role="textbox" id="otp">493021</div><button>Go</button>')
    const out = call<{ nodes: Array<{ name: string }>; error?: string }>('snapshot()')
    expect([out.error, out.nodes.some((node) => node.name === 'Go')]).toEqual([undefined, true])
  })

  it('knows the same roles as the overlay, whichever comes first', () => {
    const roles = 'button link checkbox radio switch tab menuitem menuitemradio option gridcell combobox textbox searchbox spinbutton slider listbox heading dialog codebox'.split(' ')
    const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
    const overlayRole = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return roleFor(el)`) as (el: Element) => string
    const pairs = roles.flatMap((first) => roles.map((second) => `${first} ${second}`))
    setHtml(document.body, pairs.map((pair) => `<div tabindex="0" role="${pair}">x</div>`).join(''))
    const outline = call<{ nodes: Array<{ role: string }> }>('snapshot()').nodes.map((node) => node.role)
    expect(outline).toEqual([...document.querySelectorAll('[role]')].map(overlayRole))
    expect(outline.filter((role) => role === 'listbox').length).toBeGreaterThan(roles.length)
  })

  it('offers the choices of a secret list that names another role after it', () => {
    setHtml(document.body, '<div role="listbox textbox" id="otp"><div role="option">Red</div><div role="option" aria-selected="true">493021</div></div>')
    expect(call<{ nodes: Array<{ role: string; name: string }> }>('snapshot()').nodes.map((n) => [n.role, n.name])).toEqual([['option', 'Red'], ['option', '']])
  })

  it('lists a control by the first role known, in any case, in the table as in the outline', () => {
    setHtml(document.body, '<div role="switch checkbox" tabindex="0">Wifi</div><div role="Button" tabindex="0">Send</div><div role="codebox TAB" tabindex="0">Home</div>')
    const want = ['switch', 'button', 'tab']
    expect(call<{ elements: Array<{ role: string }> }>('observe({ table: true })').elements.map((row) => row.role)).toEqual(want)
    expect(call<{ nodes: Array<{ role: string }> }>('snapshot()').nodes.map((node) => node.role)).toEqual(want)
  })

  it('lists no invalid field by its own attributes that a secret field owns', () => {
    const page = (id: string) => `<div role="textbox" id="${id}" aria-owns="part"></div><input id="part" aria-invalid="true" aria-label="493021">`
    setHtml(document.body, page('row'))
    expect(JSON.stringify(call('glance()'))).toContain('493021')
    setHtml(document.body, page('otp'))
    expect(JSON.stringify(call('glance()'))).not.toContain('493021')
  })

  it('keeps the label that stands outside for the box a combobox is typed into, and no other name', () => {
    setHtml(
      document.body,
      '<label for="box">One-time code</label><i id="said">Blue</i><div role="combobox" id="token-picker"><input id="box" aria-label="493021" title="493021">' +
        '<button aria-labelledby="said"></button><input type="checkbox" aria-labelledby="said"></div>',
    )
    expect(call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)).toEqual(['', 'One-time code', '', ''])
  })
})

describe('an element picked in the annotation overlay', () => {
  type Row = { key: string; items: unknown[]; hover: string; name: string }
  const annotate = createRequire(import.meta.url)('../../electron/browser-annotate.js') as {
    OVERLAY_SOURCE: string; callExpression: (method: string) => string; sanitizeItems: (items: unknown[]) => AnnotationItem[]
  }

  it('hands over nothing a secret field holds: not in its item, its label, the draft or the hover tag', () => {
    const picks = readSource(join(ROOT, 'test/fixtures/walker_secret_overlay.js')).trim()
    // happy-dom does not hit-test: the picked element is under the pointer.
    const at = (el: Element) => {
      const root = el.getRootNode() as unknown as { host?: Element }
      const hit = (node: object, found: Element) => Object.defineProperty(node, 'elementFromPoint', { configurable: true, value: () => found })
      if (root.host) hit(root, el)
      if (el.shadowRoot) hit(el.shadowRoot, el)
      hit(document, root.host ?? el)
    }
    const poll = () => new Function(`return ${annotate.callExpression('poll')}`)()
    const run = new Function(`return (${picks})`)() as (...args: unknown[]) => Row[]
    const rows = run(annotate.OVERLAY_SOURCE, at, poll)
    expect(rows.length).toBeGreaterThan(60)
    for (const { key, items, hover, name } of rows) {
      const [item] = annotate.sanitizeItems(items).map((found) => ({ ...found, note: 'Look here' }))
      const draft = formatAnnotationDraft([item], { url: 'http://localhost/', title: 'Page' })
      expect([key, [JSON.stringify(items), hover, draft, annotationLabel(item)].join().includes('493021')]).toEqual([key, false])
      expect([key, annotationLabel(item)]).toEqual([key, name])
    }
    Reflect.deleteProperty(document, 'elementFromPoint')
  })
})

describe('two choices a combobox only offers', () => {
  it('are two annotations, each by its own name', () => {
    setHtml(document.body, '<div role="combobox" id="otp"><div role="option" class="a">Red</div><div role="option" class="b">Blue</div></div>')
    const { OVERLAY_SOURCE } = createRequire(import.meta.url)('../../electron/browser-annotate.js') as { OVERLAY_SOURCE: string }
    new Function(OVERLAY_SOURCE)()
    type Overlay = { start: (o: object) => void; poll: () => { items: Array<{ name: string; selector: string }> }; teardown: () => void }
    const overlay = (window as unknown as { __kcAnnotate: Overlay }).__kcAnnotate
    overlay.start({})
    for (const at of ['.a', '.b', '.a']) {
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => document.querySelector(at) })
      document.body.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
    }
    expect(overlay.poll().items.map((item) => item.name)).toEqual(['Red', 'Blue'])
    overlay.teardown()
    Reflect.deleteProperty(document, 'elementFromPoint')
  })
})

describe('every kind of element, by where the name and the secret sit', () => {
  // happy-dom does not hit-test (`pick`), and its `innerText` holds what a browser leaves
  // out of it: a field's own text, and an option's.
  const skip = (reader: string, kind: string) =>
    reader === 'pick' || ((kind === 'textarea' || kind === 'select') && ['probe text', 'present', 'until', 'read'].includes(reader))

  it('shows no withheld secret and loses no other text', () => {
    const cells = readSource(join(ROOT, 'test/fixtures/walker_secret_cells.js')).trim()
    const helpers = createRequire(import.meta.url)('../../electron/browser-page-helpers.js') as { PAGE_HELPERS_SOURCE: string }
    const overlayName = new Function('el', `${helpers.PAGE_HELPERS_SOURCE}; return accName(el)`)
    type Result = { cells: Record<string, unknown>; leaks: string[][]; losses: string[][] }
    const run = new Function(`return (${cells})`)() as (...args: unknown[]) => Result
    const out = run(new Function(`return (${SOURCE})`)(), overlayName, () => 0, skip)
    expect(Object.keys(out.cells).length).toBeGreaterThan(800)
    expect(out.leaks).toEqual([])
    expect(out.losses).toEqual([])
  })
})

describe('random pages with a secret field', () => {
  // happy-dom's `innerText` is not a browser's, so here each page is compared with itself:
  // a value in the field must change nothing. Chromium compares with `innerText` too.
  it('read the same with a value in the field as without', () => {
    const fuzz = readSource(join(ROOT, 'test/fixtures/walker_text_fuzz.js')).trim()
    const cases = JSON.parse(readSource(join(ROOT, 'test/fixtures/walker_text_cases.json'))) as unknown[]
    const source = SOURCE.replace('return api;', 'api.renderedText = (node) => { pointers = new Map(); return renderedText(node); }; return api;')
    const walker = new Function(`return (${source})`)() as Record<string, (...args: unknown[]) => unknown>
    type Run = (...args: unknown[]) => { compared: number; differs: unknown[] }
    const out = (new Function(`return (${fuzz})`)() as Run)(walker.renderedText, 7, 300, cases, null, [() => walker.snapshot(), () => walker.observe({ table: true, text: true }), () => walker.glance(), () => walker.read(null)])
    expect(out.compared).toBeGreaterThan(1000)
    expect(out.differs).toEqual([])
  })

  it('a frame with no body stops no read', () => {
    setHtml(document.body, '<p>Before it</p><iframe></iframe><p>After it</p>')
    const inner = document.implementation.createDocument('http://www.w3.org/2000/svg', 'svg')
    Object.defineProperty(document.querySelector('iframe')!, 'contentDocument', { get: () => inner, configurable: true })
    expect(call<{ content: string }>('read(null)').content).toContain('After it')
  })
})

describe('ordinary content on a page with a secret field', () => {
  // The words each reader finds, on the page and on its twin whose field has an ordinary
  // name and is empty. How lines break is the browser's: the Chromium test compares it.
  const skip = (reader: string) => ['read', 'probe text', 'until', 'cells'].includes(reader)
  // happy-dom's `innerText` holds a textarea's text and a closed section's body, and
  // does not follow `text-transform`.
  const only = (kind: string, _field: string, place: string) =>
    !['textarea', 'closed details', 'uppercase', 'lowercase', 'capitalize'].includes(kind) && ['before', 'ordinary in a label', 'inside'].includes(place)

  it('reads as it does without the secret', () => {
    const pairs = readSource(join(ROOT, 'test/fixtures/walker_secret_pairs.js')).trim()
    type Result = { pages: number; leaks: string[][]; changed: string[][] }
    const run = new Function(`return (${pairs})`)() as (...args: unknown[]) => Result
    const out = run(new Function(`return (${SOURCE})`)(), skip, only)
    expect(out.pages).toBeGreaterThan(500)
    expect(out.leaks).toEqual([])
    expect(out.changed).toEqual([])
  })
})

describe('a control that holds no value', () => {
  it.each(TABLE.controls.map((c) => [c.html, c] as const))('%s keeps its name', (_html, control) => {
    setHtml(document.body, control.html)
    const nodes = call<{ nodes: Array<{ role: string; name: string }> }>('snapshot()').nodes
    expect(nodes.map((n) => [n.role, n.name])).toEqual([[control.role, control.name]])
    if (control.role !== 'heading') {
      expect(call<{ elements: Array<{ name: string }> }>('observe({table:true})').elements[0].name).toBe(control.name)
    }
    expect([call('secretValues()'), call('passwordBoxes()')]).toEqual([0, 0])
  })

  it('keeps the caption a button draws where a role makes it a field', () => {
    setHtml(document.body, '<input type="button" role="combobox" id="otp" value="Choose how to get it">')
    expect(call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)).toEqual(['Choose how to get it'])
  })

  it('keeps its words when a secret field sits inside it, without the field', () => {
    setHtml(document.body, '<button id="copy-token">Copy <span role="textbox" id="otp">493021</span></button>')
    expect(call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)).toEqual(['Copy', ''])
  })
})

describe('a form whose control hides a member the walker reads', () => {
  // Not `nodeType` and `getAttribute`: happy-dom reads those itself. The Chromium test takes every member.
  const MEMBERS = ['matches', 'parentNode', 'tagName', 'hasAttribute', 'isContentEditable',
    'assignedSlot', 'host', 'shadowRoot', 'childNodes', 'querySelectorAll', 'closest', 'innerText', 'textContent', 'localName']

  it.each(MEMBERS)('%s: the readers still work and leave the field out', (member) => {
    setHtml(document.body, '<form>Enter the code <span role="textbox" id="otp">KC-493021-ZZ</span><button>Send it</button></form>')
    const input = document.createElement('input')
    // happy-dom keeps a form's own member over its controls; a browser does not.
    Object.defineProperty(document.querySelector('form')!, member, { configurable: true, get: () => input })
    expect(leaks()).toEqual([])
    expect(call("textPresent('Enter the code')")).toBe(true)
    expect(call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)).toContain('Send it')
  })
})

describe('a page about a secret santa', () => {
  it.each([
    ['uppercase', 'NEXT STEP: WELL-KNOWN'],
    ['lowercase', 'next step: well-known'],
    ['capitalize', 'Next STep: Well-Known'],
    ['none', 'next STep: well-known'],
  ])('reads text drawn in %s beside a secret field', (how, drawn) => {
    setHtml(document.body, `<p style="text-transform:${how}">next STep: well-known <span role="textbox" id="otp">493021</span></p>`)
    expect(call<{ content: string }>('read(null)').content).toBe(drawn)
  })

  it('reads as before: its words are no secret field', () => {
    setHtml(
      document.body,
      '<main id="secret-santa"><h1>Secret Santa rules</h1><p>Draw a secret santa name.</p>' +
        '<div contenteditable="true" aria-label="Wish list">A blue scarf</div>' +
        '<label>Gift idea <input name="gift" value="socks"></label></main>',
    )
    const names = call<{ nodes: Array<{ name: string }> }>('snapshot()').nodes.map((n) => n.name)
    expect(names).toEqual(['Secret Santa rules', 'Wish list', 'Gift idea'])
    const text = call<{ text: string }>('observe({text:true})').text
    expect(text).toBe('Secret Santa rules\nDraw a secret santa name.\nA blue scarf\nGift idea')
    expect(call("cells('main')")).toMatchObject({ cells: [{ t: 'Secret Santa rulesDraw a secret santa na' }] })
    expect(call("textPresent('A blue scarf')")).toBe(true)
    const read = call<{ read: unknown }>("observe({read:[{name:'gift',sel:'input',prop:'value'}]})").read
    expect(read).toEqual({ gift: 'socks' })
  })
})

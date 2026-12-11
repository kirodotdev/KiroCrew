/**
 * The walker's `read` method (`src/kiro_crew/browser_harness/snapshot_walker.js`),
 * which serves the `browser` tool's `read` op: the page's content as text or HTML.
 *
 * Text is the root's rendered text for the whole page, not only the viewport,
 * plus the open shadow roots and same-origin frames `innerText` skips; a frame
 * this world cannot read is counted, never read, and a root with no box has no
 * text. HTML is a scrubbed copy of the top document's light DOM. The live DOM
 * is unchanged.
 */
import { join } from 'node:path'

import { parseFragment } from 'parse5'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { setHtml } from './domFixture'
import { readSource } from './readSource'

const HARNESS_DIR = join(__dirname, '../../../src/kiro_crew/browser_harness')

/** The walker, with its html half spliced in for *html*, as ops.py `_load_walker` does. */
function walkerSource(html: boolean): string {
  const half = html ? readSource(join(HARNESS_DIR, 'snapshot_walker_html.js')) : ''
  const walker = readSource(join(HARNESS_DIR, 'snapshot_walker.js'))
  const lines = walker.replace('// @include snapshot_walker_html.js', () => half).split('\n')
  while (lines.length && (!lines[0].trim() || lines[0].trimStart().startsWith('//'))) lines.shift()
  return lines.join('\n').trim()
}

interface ReadResult {
  ok: boolean
  code?: string
  content?: string
  skippedFrames?: number
  deepRoots?: number
  truncated?: boolean
}
interface Walker {
  read: (ref: string | null, format?: string) => ReadResult
  snapshot: () => { nodes: Array<{ ref?: string; role: string; name: string }> }
}

const build = (html: boolean): Walker => new Function(`return (${walkerSource(html)})`)() as Walker

/** Both walkers, as ops.py picks one per call: the html one for an html read. They share the page's refs. */
function walker(): Walker {
  const text = build(false)
  const html = build(true)
  const readText = text.read
  return { ...text, read: (ref, format) => (format === 'html' ? html.read : readText)(ref, format) }
}

const realElementRect = Element.prototype.getBoundingClientRect
const realRangeRect = Range.prototype.getBoundingClientRect
const realClientRects = Element.prototype.getClientRects
const realRangeRects = Range.prototype.getClientRects
const realOffsetParent = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetParent')
const realComputedStyle = window.getComputedStyle.bind(window)

/** happy-dom omits the initial visibility value; pin it and any layout-only styles. */
function computedStyles(entries: Array<[Element, Partial<CSSStyleDeclaration>]> = []): void {
  const overrides = new Map(entries)
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el) => new Proxy(realComputedStyle(el), {
    get(style, key) {
      const value = overrides.get(el)?.[key as keyof CSSStyleDeclaration] ?? Reflect.get(style, key)
      return key === 'visibility' ? value || 'visible' : value
    },
  }))
}

function box(top: number): DOMRect {
  return { x: 0, y: top, left: 0, top, width: 100, height: 20, right: 100, bottom: top + 20, toJSON: () => ({}) } as DOMRect
}

/** Give every element a box so `visible()` lets the snapshot see it. */
function withBoxes(): void {
  Element.prototype.getBoundingClientRect = () => box(0)
  Object.defineProperty(HTMLElement.prototype, 'offsetParent', { configurable: true, get: () => document.body })
}

/** The composed parent: the assigned slot, the shadow host, or the parent node. */
function up(n: Node): Node | null {
  const slot = (n as Element | Text).assignedSlot
  if (slot) return slot
  const p = n.parentNode
  return p instanceof ShadowRoot ? p.host : p
}

/** A light-DOM child of a shadow host that no slot takes is not rendered. */
function unslotted(n: Node): boolean {
  const p = n.parentNode
  return p instanceof Element && !!p.shadowRoot && !(n as Element | Text).assignedSlot
}

/**
 * A stand-in for layout. Nothing under a `hidden` element draws a box, nor does an
 * unassigned slottable; a `boxless` element (`display: contents`) draws none of its
 * own while its children still do. Text ranges follow the same rule.
 */
function layout(hidden: (el: Element) => boolean, boxless: (el: Element) => boolean = () => false): void {
  const shown = (n: Node): boolean => {
    for (let c: Node | null = n; c; c = up(c)) {
      if (unslotted(c) || (c instanceof Element && hidden(c))) return false
    }
    return true
  }
  Element.prototype.getClientRects = function (this: Element) {
    return (shown(this) && !boxless(this) ? [box(0)] : []) as unknown as DOMRectList
  }
  Range.prototype.getClientRects = function (this: Range) {
    return (shown(this.startContainer) ? [box(0)] : []) as unknown as DOMRectList
  }
}

/** Elements matching `selector` (and everything inside them) have no box, as with `display:none`. */
function unrendered(selector: string): void {
  layout((el) => el.matches(selector))
}

const contents = (el: Element): boolean => el.localName === 'x-article'

function sameOriginFrame(frame: Element, html: string): Document {
  const doc = document.implementation.createHTMLDocument('inner')
  setHtml(doc.body, html)
  Object.defineProperty(frame, 'contentDocument', { get: () => doc, configurable: true })
  Object.defineProperty(doc, 'defaultView', { configurable: true, value: {
    frameElement: frame,
    getComputedStyle: (el: Element) => window.getComputedStyle(el),
  } })
  return doc
}

beforeEach(() => {
  layout(() => false)
  computedStyles()
})

afterEach(() => {
  vi.restoreAllMocks()
  setHtml(document.body, '')
  Element.prototype.getBoundingClientRect = realElementRect
  Range.prototype.getBoundingClientRect = realRangeRect
  Element.prototype.getClientRects = realClientRects
  Range.prototype.getClientRects = realRangeRects
  if (realOffsetParent) Object.defineProperty(HTMLElement.prototype, 'offsetParent', realOffsetParent)
})

describe('read, text', () => {
  it('returns text far below the first screen, not only what is in view', () => {
    const filler = Array.from({ length: 200 }, (_, i) => `<p>line ${i}</p>`).join('')
    setHtml(document.body, `<h1>Top</h1>${filler}<p>the very last line</p>`)
    // A viewport reader measures each text range: all but the heading's is off screen.
    Range.prototype.getBoundingClientRect = function (this: Range) {
      const el = this.startContainer.parentElement
      return box(el && el.tagName === 'H1' ? 0 : 5000)
    }
    const out = walker().read(null)
    expect(out.ok).toBe(true)
    expect(out.content).toContain('Top')
    expect(out.content).toContain('line 199')
    expect(out.content).toContain('the very last line')
  })

  it('leaves out a secret-named textarea in a shadow root', () => {
    setHtml(document.body, '<p>Sign in</p><div id="host"></div>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, '<p>shadow words</p><textarea name="apiToken">shadow-shh</textarea>')
    const out = walker().read(null)
    expect(out.content).toContain('Sign in')
    expect(out.content).toContain('shadow words')
    expect(out.content).not.toContain('shadow-shh')
  })

  it.each(['scoped', 'shadow'])('omits a prefilled textarea from a %s SVG read', (scope) => {
    withBoxes()
    setHtml(document.body, '<p>outside the SVG</p><div id="host"></div>')
    const host = document.getElementById('host')!
    const root = scope === 'shadow' ? host.attachShadow({ mode: 'open' }) : host
    setHtml(root, '<svg role="button" aria-label="diagram"><text>VISIBLE-SVG-TEXT</text>' +
      '<foreignObject><textarea name="otp">123456</textarea><p>FO-PROSE</p></foreignObject></svg>')
    // Chromium SVG elements have no innerText; keep happy-dom on that path too.
    for (const el of root.querySelectorAll('*')) {
      if (el.namespaceURI === 'http://www.w3.org/2000/svg') {
        Object.defineProperty(el, 'innerText', { configurable: true, value: undefined })
      }
    }
    const api = walker()
    const ref = api.snapshot().nodes.find((n) => n.name === 'diagram')!.ref!
    expect(ref).toBeTruthy()
    const out = api.read(scope === 'scoped' ? ref : null)
    expect(out.ok).toBe(true)
    expect(out.content).toContain('VISIBLE-SVG-TEXT')
    expect(out.content).toContain('FO-PROSE')
    expect(out.content).not.toContain('123456')
    if (scope === 'scoped') expect(out.content).not.toContain('outside the SVG')
  })

  it('includes the text of an open shadow root, its direct text nodes, and a same-origin frame', () => {
    setHtml(document.body, '<p>light</p><div id="host"></div><iframe id="f"></iframe>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, '<span>inside the shadow</span><style>.x{}</style>')
    root.appendChild(document.createTextNode('a direct shadow text node'))
    sameOriginFrame(document.getElementById('f')!, '<p>inside the frame</p>')
    const out = walker().read(null)
    expect(out.content).toContain('light')
    expect(out.content).toContain('inside the shadow')
    expect(out.content).toContain('a direct shadow text node')
    expect(out.content).toContain('inside the frame')
    expect(out.content).not.toContain('.x{}')
    expect(out.skippedFrames).toBe(0)
  })

  it('gives a root with no box no text, so a hidden script body never leaks', () => {
    setHtml(document.body, '<p>shown</p><div id="hid" class="gone" role="button" aria-label="hid"><script>var k = "SCRIPT-BODY"</script>hidden words</div>')
    withBoxes()
    const api = walker()
    // The snapshot runs while the element still has a box, to get a ref on it.
    const ref = api.snapshot().nodes.find((n) => n.name === 'hid')!.ref!
    unrendered('.gone')
    expect(api.read(null).content).toContain('shown')
    // A ref on the hidden element itself: its innerText would be its textContent.
    const out = api.read(ref)
    expect(out.ok).toBe(true)
    expect(out.content).toBe('')
  })

  it('reads nothing from a hidden same-origin frame or a hidden shadow host', () => {
    setHtml(document.body, '<p>page</p><iframe id="f"></iframe><div id="host" class="gone"></div>')
    const doc = sameOriginFrame(document.getElementById('f')!, '<p>FRAME-TEXT</p><script>var s = "FRAME-SCRIPT"</script>')
    setHtml(document.getElementById('host')!.attachShadow({ mode: 'open' }), 'SHADOW-TEXT')
    layout((el) => el === doc.body || el.classList.contains('gone'))
    const out = walker().read(null)
    expect(out.content).toContain('page')
    expect(out.content).not.toContain('FRAME-TEXT')
    expect(out.content).not.toContain('FRAME-SCRIPT')
    expect(out.content).not.toContain('SHADOW-TEXT')
  })

  it.each([
    ['hidden frame', '', 'visibility:hidden', false],
    ['display:none parent', 'display:none', '', false],
    ['visible frame', '', '', true],
    ['restored frame visibility', 'visibility:hidden', 'visibility:visible', true],
    ['content-visibility:hidden parent', 'content-visibility:hidden', '', false],
  ])('checks frame visibility for %s', (_name, parentStyle, frameStyle, shown) => {
    setHtml(document.body, `<p>page</p><div style="${parentStyle}"><iframe id="f" style="${frameStyle}"></iframe></div>`)
    const frame = document.getElementById('f')!
    const doc = sameOriginFrame(frame, '<p>FRAME-BODY</p><div id="host"></div>')
    setHtml(doc.getElementById('host')!.attachShadow({ mode: 'open' }), 'FRAME-SHADOW')
    // The inner document retains its own layout even when the embedding frame is hidden.
    layout((el) => el === frame && parentStyle === 'display:none')
    computedStyles([[frame.parentElement!, { contentVisibility: parentStyle === 'content-visibility:hidden' ? 'hidden' : 'visible' }]])
    expect(doc.body.getClientRects().length).toBeGreaterThan(0)
    const out = walker().read(null)
    expect(out.content).toContain('page')
    for (const text of ['FRAME-BODY', 'FRAME-SHADOW']) {
      if (shown) expect(out.content).toContain(text)
      else expect(out.content).not.toContain(text)
    }
    expect(out.skippedFrames).toBe(0)
    expect(out.deepRoots).toBe(0)
  })

  it('reads a shadow root whose host is display: contents, but not one under a hidden parent', () => {
    setHtml(document.body, '<p>page</p><x-article id="shown" style="display: contents"></x-article><div class="gone"><x-article id="hidden" style="display: contents"></x-article></div>')
    setHtml(document.getElementById('shown')!.attachShadow({ mode: 'open' }), '<p>ARTICLE-TEXT</p>')
    setHtml(document.getElementById('hidden')!.attachShadow({ mode: 'open' }), '<p>HIDDEN-TEXT</p>')
    layout((el) => el.classList.contains('gone'), contents)
    const out = walker().read(null)
    expect(out.content).toContain('ARTICLE-TEXT')
    expect(out.content).not.toContain('HIDDEN-TEXT')
  })

  it('reads a display: contents host nested directly inside another shadow root', () => {
    setHtml(document.body, '<p>page</p><div id="outer"></div>')
    const outer = document.getElementById('outer')!.attachShadow({ mode: 'open' })
    setHtml(outer, '<x-article id="inner" style="display: contents"></x-article>')
    setHtml(outer.getElementById('inner')!.attachShadow({ mode: 'open' }), '<p>NESTED-TEXT</p>')
    layout(() => false, contents)
    expect(walker().read(null).content).toContain('NESTED-TEXT')
  })

  it('leaves out a slottable no slot takes, even under a display: contents host', () => {
    setHtml(document.body, '<p>page</p><div id="outer"></div>')
    const outer = document.getElementById('outer')!.attachShadow({ mode: 'open' })
    setHtml(outer, '<x-article id="inner" style="display: contents">UNSLOTTED<span>UNSLOTTED-SPAN</span></x-article>')
    setHtml(outer.getElementById('inner')!.attachShadow({ mode: 'open' }), '<p>ARTICLE-TEXT</p>')
    layout(() => false, contents)
    const out = walker().read(null)
    expect(out.content).toContain('ARTICLE-TEXT')
    expect(out.content).not.toContain('UNSLOTTED')
  })

  it('cuts non-ASCII content by its JSON-escaped size and says truncated', () => {
    setHtml(document.body, `<p>${'字'.repeat(700000)}</p>`)
    const out = walker().read(null)
    expect(out.truncated).toBe(true)
    // Python's json.dumps writes each of these characters as \uXXXX: 6 bytes.
    expect(out.content!.length * 6).toBeLessThanOrEqual(3670016)
    expect(out.content!.length).toBeGreaterThan(600000)
  })

  it('says truncated when the page text is exactly at the cap and a frame has more', () => {
    setHtml(document.body, `<p>${'a'.repeat(2000000)}</p><iframe id="f"></iframe>`)
    sameOriginFrame(document.getElementById('f')!, '<p>FRAME-TEXT</p>')
    const out = walker().read(null)
    expect(out.content!.length).toBe(2000000)
    expect(out.truncated).toBe(true)
  })

  it('counts a cross-origin frame and an object document without reading them', () => {
    setHtml(document.body, '<p>page</p><iframe id="f"></iframe><object id="o"></object>')
    Object.defineProperty(document.getElementById('f')!, 'contentDocument', { get: () => null, configurable: true })
    sameOriginFrame(document.getElementById('o')!, '<p>OBJECT-TEXT</p>')
    const out = walker().read(null)
    expect(out.content).toContain('page')
    expect(out.content).not.toContain('OBJECT-TEXT')
    expect(out.skippedFrames).toBe(2)
  })

  it('counts shadow roots nested past the depth apart from skipped frames', () => {
    setHtml(document.body, '<p>page</p><div id="host"></div>')
    let host: Element = document.getElementById('host')!
    for (let i = 0; i < 10; i++) {
      const root = host.attachShadow({ mode: 'open' })
      setHtml(root, `<p>LEVEL-${i}</p><div class="h"></div>`)
      host = root.querySelector('.h')!
    }
    const out = walker().read(null)
    expect(out.content).toContain('LEVEL-0')
    expect(out.content).not.toContain('LEVEL-9')
    expect(out.skippedFrames).toBe(0)
    expect(out.deepRoots).toBeGreaterThanOrEqual(1)
  })

  it('reads only the element a ref names', () => {
    withBoxes()
    setHtml(document.body, '<p>outside</p><section><a href="/x">inside link</a><p>inside</p></section>')
    const api = walker()
    const link = api.snapshot().nodes.find((n) => n.role === 'link')!
    const out = api.read(link.ref!)
    expect(out.content).toContain('inside link')
    expect(out.content).not.toContain('outside')
  })

  it('answers ref_stale for a ref that is gone', () => {
    expect(walker().read('e999999')).toEqual({ ok: false, code: 'ref_stale' })
  })
})

describe('read, inline and block text', () => {
  function shadowText(html: string, whiteSpace = 'pre', display = 'block'): string {
    setHtml(document.body, '<div id="host"></div>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, html)
    // Exercise the fallback below innerText as well as the shadow-root join.
    layout(() => false, () => true)
    computedStyles(Array.from(root.querySelectorAll('*'), (el): [Element, Partial<CSSStyleDeclaration>] => [el, {
      display: el.localName === 'p' || el.localName === 'pre' ? display : 'inline',
      whiteSpace: el.closest('pre') ? whiteSpace : 'normal',
    }]))
    return walker().read(null).content!
  }

  it.each([
    ['split token', '<p>tok<span>en-AAAA</span><span>BBBB</span></p>', 'token-AAAABBBB'],
    ['highlighted command', '<pre><code><span class="k">npm</span> <span>run</span> <span>build</span></code></pre>', 'npm run build'],
    ['indented code', '<pre><code>  npm install\n    npm run build</code></pre>', '  npm install\n    npm run build'],
    ['paragraphs', '<p>first</p><p>second</p>', 'first\nsecond'],
    ['explicit break', 'a<br>b', 'a\nb'],
    ['inline whitespace', '<p>  one \t<span> \n two</span>   three  </p>', 'one two three'],
    ['nested block edges', '<p> first </p> \n <p> second </p>', 'first\nsecond'],
    ['blank separators', 'a<br><br><br><br>b', 'a\n\nb'],
  ])('preserves %s in an open shadow root', (_name, html, expected) => {
    expect(shadowText(html)).toBe(expected)
  })

  it.each(['pre', 'pre-wrap', 'pre-line', 'break-spaces'])('keeps preformatted whitespace for %s', (whiteSpace) => {
    expect(shadowText('<pre>  first\n\n\n    second</pre>', whiteSpace)).toBe('  first\n\n\n    second')
  })

  it.each(['block', 'list-item', 'table', 'table-row', 'table-caption', 'flow-root', 'flex', 'grid'])('separates %s blocks', (display) => {
    expect(shadowText('<p>first</p><p>second</p>', 'pre', display)).toBe('first\nsecond')
  })

  it.each(['flex', 'grid'])('separates inline %s items', (display) => {
    expect(shadowText('<p><span>first</span><span>second</span></p>', 'pre', display)).toBe('first\nsecond')
  })

  it.each(['inline', 'inline-block', 'inline-flex', 'inline-grid', 'contents'])('joins %s siblings without a separator', (display) => {
    expect(shadowText('<p>tok</p><p>en</p>', 'pre', display)).toBe('token')
  })

  it('separates table cells with whitespace', () => {
    expect(shadowText('<p>first</p><p>second</p>', 'pre', 'table-cell')).toBe('first second')
  })
})

describe('read, text-node visibility', () => {
  it('drops visibility:hidden SVG text but keeps a descendant that restores visibility', () => {
    setHtml(document.body, '<div id="host"></div>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, '<svg><text id="hidden">HIDDEN-LABEL<tspan id="inherited">HIDDEN-INHERITED</tspan>' +
      '<tspan>SHOWN-LABEL</tspan></text></svg>')
    for (const el of root.querySelectorAll('*')) {
      Object.defineProperty(el, 'innerText', { configurable: true, value: undefined })
    }
    computedStyles([
      [root.getElementById('hidden')!, { visibility: 'hidden' }],
      [root.getElementById('inherited')!, { visibility: 'hidden' }],
    ])
    const out = walker().read(null)
    expect(out.content).not.toContain('HIDDEN-')
    expect(out.content).toContain('SHOWN-LABEL')
  })

  it('drops direct shadow text under a display:none ancestor', () => {
    setHtml(document.body, '<div id="hidden"><div id="host"></div></div><div id="shown"></div>')
    setHtml(document.getElementById('host')!.attachShadow({ mode: 'open' }), 'HIDDEN-SHADOW')
    setHtml(document.getElementById('shown')!.attachShadow({ mode: 'open' }), 'SHOWN-SHADOW')
    // Keep range rects present so this proves the ancestor check independently.
    computedStyles([[document.getElementById('hidden')!, { display: 'none' }]])
    const out = walker().read(null)
    expect(out.content).not.toContain('HIDDEN-SHADOW')
    expect(out.content).toContain('SHOWN-SHADOW')
  })

  it('drops display:contents text under a content-visibility:hidden ancestor', () => {
    setHtml(document.body, '<div id="host"></div>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, '<section id="hidden"><x-article>HIDDEN-CONTENTS</x-article></section>' +
      '<x-article>SHOWN-CONTENTS</x-article>')
    layout(() => false, (el) => contents(el) || el.id === 'hidden')
    computedStyles([
      [root.getElementById('hidden')!, { contentVisibility: 'hidden' }],
      ...Array.from(root.querySelectorAll('x-article'), (el): [Element, Partial<CSSStyleDeclaration>] =>
        [el, { display: 'contents' }]),
    ])
    const out = walker().read(null)
    expect(out.content).not.toContain('HIDDEN-CONTENTS')
    expect(out.content).toContain('SHOWN-CONTENTS')
  })

  it('drops closed details bodies but keeps their first summary and open bodies', () => {
    setHtml(document.body, '<div id="host"></div>')
    const root = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(root, '<details><div>HIDDEN-BEFORE</div><summary><span>SHOWN-SUMMARY</span></summary>' +
      '<summary>HIDDEN-SECOND-SUMMARY</summary><p>HIDDEN-BODY</p>' +
      '<details open><summary>HIDDEN-NESTED-SUMMARY</summary></details></details>' +
      '<details open><summary>SHOWN-OPEN-SUMMARY</summary><p>SHOWN-OPEN-BODY</p></details>')
    // Force child-by-child reads; nonempty ranges alone do not prove visibility.
    layout(() => false, () => true)
    const out = walker().read(null)
    expect(out.content).not.toContain('HIDDEN-')
    expect(out.content).toContain('SHOWN-SUMMARY')
    expect(out.content).toContain('SHOWN-OPEN-SUMMARY')
    expect(out.content).toContain('SHOWN-OPEN-BODY')
  })
})

describe('read, protected custom fields', () => {
  const fields = [
    'contenteditable="true" role="textbox" id="otp"',
    'contenteditable="true" role="textbox" data-kc-asked',
    'contenteditable id="otp"',
    'contenteditable="plaintext-only" autocomplete="one-time-code"',
    'role="textbox" id="otp"',
    'role="searchbox" id="otp"',
    'role="combobox" id="otp"',
    'role="spinbutton" id="otp"',
  ]
  const prose = (attrs: string): string =>
    `<section><p>Before the field</p><div ${attrs}><span>OTP-123456</span></div>` +
    '<p>After the field</p><div contenteditable="true">ordinary editable words</div></section>'

  it.each(fields)('text omits protected values in light, shadow and frame prose: %s', (attrs) => {
    setHtml(document.body, prose(attrs) + '<div id="host"></div><iframe id="f"></iframe>')
    const shadow = document.getElementById('host')!.attachShadow({ mode: 'open' })
    setHtml(shadow, prose(attrs))
    sameOriginFrame(document.getElementById('f')!, prose(attrs))
    const before = document.body.outerHTML
    const out = walker().read(null)
    expect(out.ok).toBe(true)
    expect(out.content).not.toContain('OTP-123456')
    expect(out.content!.match(/Before the field/g)).toHaveLength(3)
    expect(out.content!.match(/After the field/g)).toHaveLength(3)
    expect(out.content!.match(/ordinary editable words/g)).toHaveLength(3)
    expect(out.content).toMatch(/Before the field\s+After the field\s+ordinary editable words/)
    expect(document.body.outerHTML).toBe(before)
  })

  it('omits light-DOM text assigned to a protected shadow field', () => {
    setHtml(document.body, '<p>kept prose</p><div id="host">OTP-123456</div>')
    const host = document.getElementById('host')!
    const shadow = host.attachShadow({ mode: 'open' })
    setHtml(shadow, '<div role="textbox" data-kc-asked><slot></slot></div>')
    // happy-dom does not connect a text node to its assigned slot.
    Object.defineProperty(host.firstChild!, 'assignedSlot', { get: () => shadow.querySelector('slot') })
    const out = walker().read(null)
    expect(out.content).toContain('kept prose')
    expect(out.content).not.toContain('OTP-123456')
    expect(host.textContent).toBe('OTP-123456')
  })

  it('does not read a protected field through its shadow root or a descendant ref', () => {
    setHtml(document.body, '<p>kept prose</p><div role="textbox" data-kc-asked><div id="host"></div><a href="/x" aria-label="child">OTP-123456</a></div>')
    setHtml(document.getElementById('host')!.attachShadow({ mode: 'open' }), '<span>SHADOW-SECRET</span>')
    withBoxes()
    const api = walker()
    const ref = api.snapshot().nodes.find((n) => n.name === 'child')!.ref!
    expect(api.read(null).content).toBe('kept prose')
    expect(api.read(ref).content).not.toContain('OTP-123456')
  })

  it.each(fields)('html empties a protected field and keeps the prose around it: %s', (attrs) => {
    setHtml(document.body, prose(attrs))
    const before = document.body.outerHTML
    const html = walker().read(null, 'html').content!
    expect(html).not.toContain('OTP-123456')
    expect(html).toContain('Before the field')
    expect(html).toContain('ordinary editable words')
    expect(document.body.outerHTML).toBe(before)
  })

  it('html empties light-DOM text assigned to a protected shadow field, and a ref inside one', () => {
    setHtml(document.body, '<p>kept prose</p><div id="host">SLOT-SECRET</div><div role="textbox" data-kc-asked><a href="/x" aria-label="child">OTP-123456</a></div>')
    const host = document.getElementById('host')!
    const shadow = host.attachShadow({ mode: 'open' })
    setHtml(shadow, '<div role="textbox" data-kc-asked><slot></slot></div>')
    Object.defineProperty(host.firstChild!, 'assignedSlot', { get: () => shadow.querySelector('slot') })
    withBoxes()
    const api = walker()
    const ref = api.snapshot().nodes.find((n) => n.name === 'child')!.ref!
    const html = api.read(null, 'html').content!
    expect(html).toContain('kept prose')
    expect(html).not.toContain('SLOT-SECRET')
    expect(html).not.toContain('OTP-123456')
    expect(api.read(ref, 'html').content).not.toContain('OTP-123456')
    expect(host.textContent).toBe('SLOT-SECRET')
  })

  it('html blanks value attributes except input button labels, in template content too', () => {
    setHtml(
      document.body,
      '<div role="textbox" id="otp" value="DIV-OTP-1">x</div><input type="text" data-kc-asked value="ASKED-2">' +
        '<input type="checkbox" name="apiToken" value="CHECK-3"><input type="submit" data-kc-asked value="SUBMIT-4">' +
        '<template><div role="textbox" id="otp" value="TPL-OTP-5"></div><input type="radio" name="otp" value="TPL-RADIO-6">' +
        '<input type="checkbox" name="newsletter" value="tpl-blanked"></template>' +
        '<input type="checkbox" name="newsletter" value="opt-in"><button value="go">Go</button><input type="reset" value="Clear">',
    )
    const html = walker().read(null, 'html').content!
    for (const blanked of ['DIV-OTP-1', 'ASKED-2', 'CHECK-3', 'TPL-OTP-5', 'TPL-RADIO-6', 'tpl-blanked', 'opt-in', 'go']) {
      expect(html).not.toContain(blanked)
    }
    expect(html).toContain('value="SUBMIT-4"')
    expect(html).toContain('value="Clear"')
    expect(html).toContain('>Go</button>')
  })

  it('html blanks ARIA value mirrors on every field in light DOM and template content', () => {
    setHtml(
      document.body,
      '<div role="spinbutton" id="otp" value="LIGHT-VALUE" aria-valuenow="LIGHT-NOW" aria-valuetext="LIGHT-TEXT"></div>' +
        '<template><div role="spinbutton" name="apiToken" value="TPL-VALUE" aria-valuenow="TPL-NOW" aria-valuetext="TPL-TEXT"></div></template>' +
        '<div role="spinbutton" id="quantity" aria-valuenow="7" aria-valuetext="seven"></div>',
    )
    const html = walker().read(null, 'html').content!
    for (const state of ['LIGHT-VALUE', 'LIGHT-NOW', 'LIGHT-TEXT', 'TPL-VALUE', 'TPL-NOW', 'TPL-TEXT', 'seven']) {
      expect(html).not.toContain(state)
    }
    expect(html).toContain('id="otp" value="" aria-valuenow="" aria-valuetext=""')
    expect(html).toContain('name="apiToken" value="" aria-valuenow="" aria-valuetext=""')
    expect(html).toContain('id="quantity" aria-valuenow="" aria-valuetext=""')
  })
})

describe('read, a reading-heavy page', () => {
  // A tutorial page: headings, long prose, a code block, an inactive tab panel, a
  // collapsed section and a same-origin frame. `snapshot` lists only controls and
  // headings, so the prose and the code never reach it; `read` returns them.
  const PAGE =
    '<h1>Lab 2: Deploy the sample app</h1>' +
    '<p>In this lab you build the sample service and run it on your own machine.</p>' +
    '<pre><code>npm install\nnpm run build -- --mode=lab</code></pre>' +
    '<div role="tablist"><button role="tab" aria-selected="true">macOS</button>' +
    '<button role="tab" aria-selected="false">Windows</button></div>' +
    '<div role="tabpanel"><p>Open Terminal and run the commands above.</p></div>' +
    '<div role="tabpanel" class="gone"><p>INACTIVE-TAB-TEXT</p></div>' +
    '<details><summary>Troubleshooting</summary><p>COLLAPSED-BODY</p></details>' +
    '<iframe id="f" title="Quiz"></iframe>'

  it('returns the prose, the code block and the frame text that snapshot leaves out', () => {
    setHtml(document.body, PAGE)
    sameOriginFrame(document.getElementById('f')!, '<p>Question 1: which command builds the app?</p>')
    layout((el) => el.classList.contains('gone') || (el.localName === 'p' && !!el.closest('details:not([open])')))
    withBoxes()
    const api = walker()
    const outline = api.snapshot().nodes.map((n) => n.name).join('\n')
    expect(outline).toContain('Lab 2: Deploy the sample app')
    expect(outline).not.toContain('In this lab you build')
    expect(outline).not.toContain('npm run build')

    const out = api.read(null)
    expect(out.ok).toBe(true)
    expect(out.content).toContain('Lab 2: Deploy the sample app')
    expect(out.content).toContain('In this lab you build the sample service')
    expect(out.content).toContain('npm run build -- --mode=lab')
    expect(out.content).toContain('Open Terminal and run the commands above.')
    expect(out.content).toContain('Troubleshooting')
    expect(out.content).toContain('Question 1: which command builds the app?')
    expect(out.skippedFrames).toBe(0)
  })
})

describe('read, html', () => {
  // Every http(s) URL comes back absolute against the page's base URL.
  const O = location.origin
  const CONTROL_SENTINEL = 'CONTROL-STATE-SENTINEL'
  const INPUT_TYPES = [
    'button', 'checkbox', 'color', 'date', 'datetime-local', 'email', 'file', 'hidden',
    'image', 'month', 'number', 'password', 'radio', 'range', 'reset', 'search',
    'submit', 'tel', 'text', 'time', 'url', 'week',
  ]
  const HTML_ELEMENT_NAMES = [
    'a', 'abbr', 'acronym', 'address', 'applet', 'area', 'article', 'aside', 'audio',
    'b', 'base', 'basefont', 'bdi', 'bdo', 'bgsound', 'big', 'blink', 'blockquote',
    'body', 'br', 'button', 'canvas', 'caption', 'center', 'cite', 'code', 'col',
    'colgroup', 'content', 'data', 'datalist', 'dd', 'del', 'details', 'dfn', 'dialog', 'dir', 'div', 'dl', 'dt', 'em', 'embed', 'fieldset',
    'figcaption', 'figure', 'font', 'footer', 'form', 'frame', 'frameset', 'h1', 'h2',
    'h3', 'h4', 'h5', 'h6', 'head', 'header', 'hgroup', 'hr', 'html', 'i', 'iframe',
    'image', 'img', 'input', 'ins', 'kbd', 'keygen', 'label', 'legend', 'li', 'link',
    'main', 'map', 'mark', 'marquee', 'menu', 'menuitem', 'meta', 'meter', 'nav',
    'nobr', 'noembed', 'noframes',
    'noscript', 'object', 'ol', 'optgroup', 'option', 'output', 'p', 'param', 'picture',
    'plaintext', 'portal', 'pre', 'progress', 'q', 'rb', 'rp', 'rt', 'rtc', 'ruby',
    's', 'samp', 'script', 'search', 'section', 'select', 'selectedcontent', 'shadow',
    'slot', 'small', 'source', 'spacer', 'span', 'strike', 'strong', 'style', 'sub', 'summary', 'sup', 'table', 'tbody',
    'td', 'template', 'textarea', 'tfoot', 'th', 'thead', 'time', 'title', 'tr',
    'track', 'tt', 'u', 'ul', 'var', 'video', 'wbr', 'xmp',
  ]

  interface ParsedNode {
    nodeName?: string
    attrs?: Array<{ name: string, value: string }>
    childNodes?: ParsedNode[]
  }

  function parsedElement(root: ParsedNode, id: string): ParsedNode | undefined {
    if (root.attrs?.some((attr) => attr.name === 'id' && attr.value === id)) return root
    for (const child of root.childNodes || []) {
      const found = parsedElement(child, id)
      if (found) return found
    }
    return undefined
  }

  function valueCarriers(name: string): string {
    const inputs = INPUT_TYPES.map((type) =>
      `<input type="${type}" name="${name}" value="${CONTROL_SENTINEL}">`).join('')
    const secret = name === 'apiToken'
    return inputs +
      `<textarea name="${name}">${CONTROL_SENTINEL}</textarea>` +
      `<select name="${name}"><optgroup value="${CONTROL_SENTINEL}" ` +
      `label="${secret ? 'SECRET-OPTGROUP-LABEL' : 'plain optgroup label'}">` +
      `<option value="${CONTROL_SENTINEL}" ` +
      `label="${secret ? 'SECRET-OPTION-LABEL' : 'plain option label'}">` +
      `${secret ? 'SECRET-OPTION-TEXT' : 'plain option text'}</option>` +
      `</optgroup></select><datalist><option value="${CONTROL_SENTINEL}">choice</option></datalist>` +
      `<button value="${CONTROL_SENTINEL}">button label</button>` +
      `<output value="${CONTROL_SENTINEL}">output label</output>` +
      `<meter value="${CONTROL_SENTINEL}">meter label</meter>` +
      `<progress value="${CONTROL_SENTINEL}">progress label</progress>` +
      `<ol><li value="${CONTROL_SENTINEL}">item</li></ol>` +
      `<data value="${CONTROL_SENTINEL}">data label</data>` +
      `<object><param name="${name}" value="${CONTROL_SENTINEL}"></object>` +
      ['slider', 'spinbutton', 'combobox', 'textbox'].map((role) =>
        `<div role="${role}" name="${name}" value="${CONTROL_SENTINEL}" ` +
        `aria-valuenow="${CONTROL_SENTINEL}" aria-valuetext="${CONTROL_SENTINEL}">role label</div>`).join('')
  }

  it('blanks every control-state carrier except input button labels', () => {
    setHtml(
      document.body,
      valueCarriers('quantity') + valueCarriers('apiToken') +
        `<template>${valueCarriers('quantity')}${valueCarriers('apiToken')}</template>`,
    )
    const html = walker().read(null, 'html').content!
    const kept = html.match(new RegExp(
      `<input[^>]*type="(?:submit|reset|button)"[^>]*value="${CONTROL_SENTINEL}"[^>]*>`,
      'g',
    )) || []
    expect(kept).toHaveLength(12)
    expect(kept.every((input) => /type="(?:submit|reset|button)"/.test(input))).toBe(true)
    expect(kept.reduce((rest, input) => rest.replace(input, ''), html)).not.toContain(CONTROL_SENTINEL)
    for (const secretLabel of ['SECRET-OPTGROUP-LABEL', 'SECRET-OPTION-LABEL', 'SECRET-OPTION-TEXT']) {
      expect(html).not.toContain(secretLabel)
    }
    expect(html).toContain('label="plain optgroup label"')
    expect(html).toContain('label="plain option label"')
    expect(html).toContain('plain option text')
  })

  it('empties every non-visible raw-text body the HTML parser identifies', () => {
    const rawTextTags = HTML_ELEMENT_NAMES.filter((tag) => {
      const parsed = parseFragment(`<${tag} id="candidate"><input value="${CONTROL_SENTINEL}"></${tag}>`) as unknown as ParsedNode
      const candidate = parsedElement(parsed, 'candidate')
      return tag !== 'title' && candidate?.childNodes?.some((child) => child.nodeName === '#text')
    })
    expect(rawTextTags.length).toBeGreaterThan(0)
    for (const tag of rawTextTags) {
      setHtml(document.body, '')
      const element = document.createElement(tag)
      element.textContent = `<input value="${CONTROL_SENTINEL}">`
      document.body.appendChild(element)
      expect(walker().read(null, 'html').content, tag).not.toContain(CONTROL_SENTINEL)
    }
  })

  it('blanks every typed field value, secret meta and attributes, and leaves the live DOM alone', () => {
    setHtml(
      document.body,
      '<form><input type="password" id="pw" value="hunter2"><input type="hidden" name="csrf" value="tok-abc">' +
        '<input name="city" value="React-typed-address"><input type="submit" value="Send">' +
        '<input type="checkbox" value="opt-in"><textarea name="notes">typed notes</textarea></form>' +
        '<div data-csrf-token="dc-1" data-api-token="da-2" data-apitoken="da-3" data-api-key="da-4" data-api_key="da-5" data-auth="da-7" data-signature="da-8" data-kind="card">x</div>' +
        '<template><span data-api-key="da-6"></span></template>' +
        '<script src="/app.js"></script><script id="inline">var leak = "inline-body";</script><style>.y{color:red}</style>',
    )
    const meta = document.createElement('meta')
    meta.setAttribute('name', 'csrf-token')
    meta.setAttribute('content', 'meta-csrf')
    document.head.appendChild(meta)
    const camel = document.createElement('meta')
    camel.setAttribute('name', 'apiToken')
    camel.setAttribute('content', 'meta-camel')
    document.head.appendChild(camel)
    const described = document.createElement('meta')
    described.setAttribute('name', 'description')
    described.setAttribute('content', 'page-summary')
    document.head.appendChild(described)
    const typed = document.getElementById('pw') as HTMLInputElement
    typed.value = 'typed-live'
    const before = document.documentElement.outerHTML
    const out = walker().read(null, 'html')
    expect(document.documentElement.outerHTML).toBe(before)
    meta.remove()
    camel.remove()
    described.remove()
    expect(out.ok).toBe(true)
    const html = out.content!
    expect(html).toContain('<html')
    for (const secret of ['hunter2', 'tok-abc', 'React-typed-address', 'typed notes', 'typed-live', 'dc-1', 'da-2', 'da-3', 'da-4', 'da-5', 'da-6', 'da-7', 'da-8', 'meta-csrf', 'meta-camel']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('value="Send"')
    expect(html).not.toContain('opt-in')
    expect(html).toContain('data-kind="card"')
    expect(html).toContain('content="page-summary"')
    expect(html).toContain(`src="${O}/app.js"`)
    expect(html).not.toContain('inline-body')
    expect(html).not.toContain('color:red')
    expect(typed.value).toBe('typed-live')
    expect(document.getElementById('inline')!.textContent).toContain('inline-body')
  })

  it('blanks every query and fragment value in URLs and keeps the host, path and names', () => {
    setHtml(
      document.body,
      '<a id="s3" href="https://b.s3.example/k.pdf?X-Amz-Signature=sig-1&amp;X-Amz-Credential=cred-2&amp;part=3">s3</a>' +
        '<a id="doc" href="/docs/guide?page=2&amp;lang=en#install">doc</a>' +
        '<a href="/cb?code=oauth-3&amp;state=ok&amp;api_key=key-4&amp;session_id=sess-5#access_token=frag-6">cb</a>' +
        '<form action="/post?csrf=form-7"></form><img srcset="/a.png?sig=img-8 1x, /b.png 2x">',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['sig-1', 'cred-2', 'oauth-3', 'key-4', 'sess-5', 'frag-6', 'form-7', 'img-8']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('href="https://b.s3.example/k.pdf?X-Amz-Signature=&amp;X-Amz-Credential=&amp;part="')
    expect(html).toContain(`href="${O}/cb?code=&amp;state=&amp;api_key=&amp;session_id=#access_token="`)
    expect(html).toContain(`href="${O}/docs/guide?page=&amp;lang=#"`)
    expect(html).toContain(`action="${O}/post?csrf="`)
    expect(html).toContain(`srcset="${O}/a.png?sig= 1x, ${O}/b.png 2x"`)
  })

  it('blanks parameter values in a URL held by any attribute, and keeps ordinary values', () => {
    setHtml(
      document.body,
      '<div data-url="https://cdn.example/f.zip?sig=DATA-1&amp;v=2" data-kind="card" class="tile" title="plain words?">x</div>' +
        '<svg><use xlink:href="//img.example/s.svg?token=XLINK-2#icon"></use></svg>' +
        '<object><param name="movie" value="https://media.example/p?access_token=PARAM-3&amp;q=ok"></object>' +
        '<div data-next="/relative?page=4">y</div>' +
        '<div data-download="/file?sig=REL-4&amp;n=1"></div><img data-src="./a.png?token=REL-5">',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['DATA-1', 'XLINK-2', 'PARAM-3', 'REL-4', 'REL-5']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('data-url="https://cdn.example/f.zip?sig=&amp;v="')
    expect(html).toContain('xlink:href="http://img.example/s.svg?token=#"')
    expect(html).not.toContain('q=ok')
    expect(html).toContain('data-kind="card"')
    expect(html).toContain('class="tile"')
    expect(html).toContain('title="plain words?"')
    expect(html).toContain(`data-next="${O}/relative?page="`)
    expect(html).toContain(`data-download="${O}/file?sig=&amp;n="`)
    expect(html).toContain(`data-src="${O}/a.png?token="`)
  })

  it('scrubs an attribute whose name setAttribute would refuse', () => {
    setHtml(
      document.body,
      '<div @keydown="ATTR-NAME-SECRET" @click.prevent="/go?token=ATTR-URL-SECRET&amp;v=2" class="tile">kept text</div>',
    )
    // happy-dom and Chrome 149 accept any parsed name, but an engine that still
    // checks setAttribute names against the XML Name rule throws on this one.
    const original = Element.prototype.setAttribute
    const spy = vi.spyOn(Element.prototype, 'setAttribute').mockImplementation(function (
      this: Element, name: string, value: string,
    ) {
      if (!/^[A-Za-z_:][-\w.:]*$/.test(name)) throw new DOMException(name, 'InvalidCharacterError')
      return original.call(this, name, value)
    })
    try {
      const result = walker().read(null, 'html')
      expect(result.ok).toBe(true)
      expect(result.content).not.toContain('ATTR-NAME-SECRET')
      expect(result.content).not.toContain('ATTR-URL-SECRET')
      expect(result.content).toContain(`@click.prevent="${O}/go?token=&amp;v="`)
      expect(result.content).toContain('kept text')
    } finally {
      spy.mockRestore()
    }
  })

  it('scrubs each entry of a srcset and a multi-URL value as one URL', () => {
    setHtml(
      document.body,
      '<img data-srcset="/img?token=MULTI-1&amp;w=100 100w, /img?token=MULTI-2&amp;w=200 200w">' +
        '<img srcset="/a.png?w=1 1x, /b.png?w=2&amp;sig=MULTI-3 2x">' +
        '<div data-urls="/x?v=1,/y?sig=MULTI-4">u</div>' +
        '<a href="/p;jsessionid=MULTI-5?q=1">p</a>' +
        '<img srcset="/c.png 1x, /d.png?w=3 2x">' +
        '<button title="Why? Because a=b, ok">Save</button>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['MULTI-1', 'MULTI-2', 'MULTI-3', 'MULTI-4', 'MULTI-5']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain(`data-srcset="${O}/img?token=&amp;w=&amp;w="`)
    expect(html).toContain(`srcset="${O}/a.png?w= 1x, ${O}/b.png?w=&amp;sig= 2x"`)
    expect(html).toContain(`data-urls="${O}/x?v="`)
    expect(html).toContain(`href="${O}/p;jsessionid=?q="`)
    expect(html).toContain(`srcset="${O}/c.png 1x, ${O}/d.png?w= 2x"`)
    // Prose with a `?` parses as a relative URL with a query, so it is scrubbed as one.
    expect(html).toContain(`title="${O}/Why?%20Because%20a=">Save</button>`)
  })

  it('blanks a parameter whose value is a URL carrying an encoded credential', () => {
    setHtml(
      document.body,
      '<img src="/_next/image?url=%2Fprivate%2Favatar%3Fsig%3DNEXT-1&amp;w=256">' +
        '<a data-saferedirecturl="https://www.google.com/url?q=https://example.com/reset?token%3DGMAIL-2%26x%3D1&amp;source=gmail">g</a>' +
        '<a href="https://x.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.com%2Freset%3Ftoken%3DSAFE-3&amp;data=05">s</a>' +
        '<a href="/r?next=%2Fcb%253Fcode%253DDOUBLE-4&amp;v=2">d</a>' +
        '<div data-next="https%3A%2F%2Fa.example%2Fcb%3Ftoken%3DWHOLE-5">w</div>' +
        '<a href="/r?next=%2Fdocs%3Fpage%3D2&amp;v=3">k</a>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['NEXT-1', 'GMAIL-2', 'SAFE-3', 'DOUBLE-4', 'WHOLE-5']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain(`src="${O}/_next/image?url=&amp;w="`)
    expect(html).toContain('data-saferedirecturl="https://www.google.com/url?q=&amp;source="')
    expect(html).toContain('href="https://x.safelinks.protection.outlook.com/?url=&amp;data="')
    expect(html).toContain(`data-next="${O}/https%3A%2F%2Fa.example%2Fcb%3F"`)
    expect(html).not.toContain('page%3D2')
    expect(html.split(`href="${O}/r?next=&amp;v="`)).toHaveLength(3)
  })

  it('blanks a URL value whatever its parameter is called and wherever it ends', () => {
    setHtml(
      document.body,
      '<a href="/dl?accesstoken=AT-1&amp;apitoken=AT-2">a</a>' +
        '<a href="/l?password=prefix?SUFFIX-3&amp;view=login">b</a>' +
        '<a href="/t?BARETOKEN-4">c</a>' +
        '<a href="/f#FRAG-5">d</a>' +
        '<a href="/p;jsessionid=JS-6">e</a>' +
        '<a href="https://bob:PW-7@host.example/x">f</a>' +
        '<div data-next="https%3A%2F%2Fh%2Fp%3Ftoken%3DENC-8">g</div>' +
        '<div data-back="https%3A%2F%2Fh%2Fq%25253Ftoken%25253DENC-9">h</div>' +
        '<a href="https://alice:p@SFX-10@files.example/report">i</a>' +
        '<a href="https://h.example/u/@me">j</a>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['AT-1', 'AT-2', 'SUFFIX-3', 'login', 'BARETOKEN-4', 'FRAG-5', 'JS-6', 'bob', 'PW-7', 'ENC-8', 'ENC-9', 'alice', 'SFX-10']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain(`href="${O}/dl?accesstoken=&amp;apitoken="`)
    expect(html).toContain(`href="${O}/l?password=&amp;view="`)
    expect(html).toContain(`href="${O}/t?"`)
    expect(html).toContain(`href="${O}/f#"`)
    expect(html).toContain(`href="${O}/p;jsessionid="`)
    expect(html).toContain('href="https://host.example/x"')
    expect(html).toContain(`data-next="${O}/https%3A%2F%2Fh%2Fp%3F"`)
    expect(html).toContain(`data-back="${O}/https%3A%2F%2Fh%2Fq%25253F"`)
    expect(html).toContain('href="https://files.example/report"')
    expect(html).toContain('href="https://h.example/u/@me"')
  })

  it('drops userinfo behind a backslash authority, as the URL parser reads it', () => {
    setHtml(
      document.body,
      '<a href="https:\\\\alice:BS-1@files.example/report">a</a>' +
        '<a href="https:/\\bob:BS-2@h.example/">b</a>' +
        '<a href="\\\\carol:BS-3@h.example/x">c</a>' +
        '<div data-x="https:\\\\dave:BS-4@h.example/y">d</div>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['alice', 'BS-1', 'bob', 'BS-2', 'carol', 'BS-3', 'dave', 'BS-4']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('href="https://files.example/report"')
    expect(html).toContain('href="https://h.example/"')
    expect(html).toContain('href="http://h.example/x"')
    expect(html).toContain('data-x="https://h.example/y"')
  })

  it('drops userinfo from any attribute the URL parser reads as a URL with credentials', () => {
    setHtml(
      document.body,
      '<img data-src="//user:DSRC-1@cdn.example/a.png">' +
        '<div data-x="\\\\bob:BS-2@h.example/p">x</div>' +
        '<div data-y="https:\\\\carol:BS-3@h.example/">y</div>' +
        '<div data-z="https://u:SP-4 PART@h.example/">z</div>' +
        '<div title="note: plain" data-kind="card" data-next="/relative/page">k</div>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['DSRC-1', 'user', 'bob', 'BS-2', 'carol', 'BS-3', 'SP-4', 'PART']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain(`data-src="${location.protocol}//cdn.example/a.png"`)
    expect(html).toContain(`data-x="${location.protocol}//h.example/p"`)
    expect(html).toContain('data-y="https://h.example/"')
    expect(html).toContain('data-z="https://h.example/"')
    expect(html).toContain('title="note: plain"')
    expect(html).toContain('data-kind="card"')
    expect(html).toContain('data-next="/relative/page"')
  })

  it('resolves a frame ref against the frame document base URL', () => {
    withBoxes()
    setHtml(document.body, '<iframe id="f"></iframe>')
    const doc = sameOriginFrame(document.getElementById('f')!, '<a href="next.html">frame link</a>')
    const base = doc.createElement('base')
    base.setAttribute('href', 'https://site.example/app/frame/')
    doc.head.appendChild(base)
    const api = walker()
    const ref = api.snapshot().nodes.find((n) => n.name === 'frame link')?.ref
    expect(ref).toBeTruthy()
    expect(api.read(ref!, 'html').content).toBe('<a href="https://site.example/app/frame/next.html">frame link</a>')
  })

  it('blanks a URL the parser refuses', () => {
    setHtml(document.body, '<a href="http://[::1?token=BAD-1">a</a><a href="https://h.example/ok">b</a>')
    const html = walker().read(null, 'html').content!
    expect(html).not.toContain('BAD-1')
    expect(html).toContain('<a href="">a</a>')
    expect(html).toContain('href="https://h.example/ok"')
  })

  it('blanks userinfo and a path parameter value that hold a tab, newline or space', () => {
    setHtml(
      document.body,
      '<a href="https://u:NL-1&#10;PART@files.invalid/report">a</a>' +
        '<a href="https://u:TAB-2&#9;PART@h.invalid/">b</a>' +
        '<a href="https://u:SP-3 PART@h.invalid/">c</a>' +
        '<div data-x="https://u:CUSTOM-4&#10;X@h.invalid/">d</div>' +
        '<a href="/p;jsessionid=JS-5 MORE/x">e</a>' +
        '<a href="https://h.example/p">f</a>' +
        '<img srcset="a.png 1x, b.png 2x">',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['NL-1', 'TAB-2', 'SP-3', 'CUSTOM-4', 'JS-5', 'PART', 'MORE', 'X@']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('href="https://files.invalid/report"')
    expect(html.match(/href="https:\/\/h\.invalid\/"/g)).toHaveLength(2)
    expect(html).toContain('data-x="https://h.invalid/"')
    expect(html).toContain(`href="${O}/p;jsessionid=/x"`)
    expect(html).toContain('href="https://h.example/p"')
    expect(html).toContain(`srcset="${O}/a.png 1x, ${O}/b.png 2x"`)
  })

  it('keeps only the scheme of a URL that is not http or https', () => {
    setHtml(
      document.body,
      '<iframe src="data:text/html,%3Cinput%20value%3DDATA-1%3E"></iframe>' +
        '<a href="javascript:fetch(\'/x?k=JS-2\')">j</a>' +
        '<img src="blob:https://h.example/BLOB-3">' +
        '<a href="  JaVaScRiPt:alert(\'CASE-4\')">c</a>' +
        '<object data="data:image/svg+xml;base64,U1ZHLTU="></object>' +
        '<a href="https://h.example/p?q=1">h</a>' +
        '<a href="/rel/path">r</a>' +
        '<a href="//cdn.example/x">p</a>' +
        '<img srcset="a.png 1x, data:image/png;base64,LATER-6 2x">' +
        '<img srcset="a.png 1x,data:image/png;base64,LATER-7 2x">' +
        '<img src="a.png javascript:alert(\'LATER-8\')">' +
        '<img srcset="a.png 1x, https://h.example/b.png 2x">',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['DATA-1', 'JS-2', 'BLOB-3', 'CASE-4', 'U1ZHLTU', 'text/html', 'image/svg', 'LATER-6', 'LATER-7', 'image/png']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('src="data:"')
    expect(html).toContain('data="data:"')
    expect(html).toContain('src="blob:"')
    expect(html.match(/href="javascript:"/g)).toHaveLength(2)
    expect(html).toContain('href="https://h.example/p?q="')
    expect(html).toContain(`href="${O}/rel/path"`)
    expect(html).toContain('href="http://cdn.example/x"')
    expect(html).toContain(`srcset="${O}/a.png 1x, data: 2x"`)
    expect(html.split(`srcset="${O}/a.png 1x, data: 2x"`)).toHaveLength(3)
    // One URL whose path holds a space and a later scheme is a path to the parser.
    expect(html).toContain(`src="${O}/a.png%20javascript:alert('LATER-8')"`)
    expect(html).toContain(`srcset="${O}/a.png 1x, https://h.example/b.png 2x"`)
  })

  it('scrubs a namespaced URL attribute and a payload-scheme URL in any attribute', () => {
    setHtml(
      document.body,
      '<svg><a xlink:href="data:text/html,%3Cinput%20value%3DXLINK-1%3E">x</a></svg>' +
        '<link rel="preload" as="image" imagesrcset="data:image/png;base64,SSET-2 1x">' +
        '<div data-url="data:text/plain,DURL-3">u</div>' +
        '<div data-src="javascript:alert(\'DSRC-4\')">s</div>' +
        '<div data-srcset="a.png 1x, data:image/png;base64,DSET-5 2x">t</div>' +
        '<div style="color:red" title="note: plain">k</div>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['XLINK-1', 'SSET-2', 'DURL-3', 'DSRC-4', 'DSET-5']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('xlink:href="data:"')
    expect(html).toContain('imagesrcset="data: 1x"')
    expect(html).toContain('data-url="data:"')
    expect(html).toContain('data-src="javascript:"')
    expect(html).toContain(`data-srcset="${O}/a.png 1x, data: 2x"`)
    expect(html).toContain('style="color:red"')
    expect(html).toContain('title="note: plain"')
  })

  it('blanks values for input types inherited from Object.prototype', () => {
    setHtml(
      document.body,
      '<input type="constructor" value="CONSTRUCTOR-SECRET"><input type="__proto__" value="PROTO-SECRET">' +
        '<input type="toString" value="TOSTRING-SECRET"><input type="submit" value="Send">' +
        '<button value="Save">Save</button>',
    )
    const html = walker().read(null, 'html').content!
    for (const secret of ['CONSTRUCTOR-SECRET', 'PROTO-SECRET', 'TOSTRING-SECRET']) {
      expect(html).not.toContain(secret)
    }
    expect(html).toContain('value="Send"')
    expect(html).not.toContain('value="Save"')
    expect(html).toContain('>Save</button>')
  })

  it('empties raw-text fallback bodies whose markup cannot be scrubbed node by node', () => {
    setHtml(document.body, '<p>kept fallback-adjacent prose</p>')
    const noscript = document.createElement('noscript')
    noscript.textContent = '<input type="hidden" name="csrf" value="NOSCRIPT-SECRET">'
    document.body.appendChild(noscript)
    const iframe = document.createElement('iframe')
    iframe.textContent = '<input type="hidden" name="token" value="IFRAME-FALLBACK-SECRET">'
    document.body.appendChild(iframe)

    const html = walker().read(null, 'html').content!
    expect(html).not.toContain('NOSCRIPT-SECRET')
    expect(html).not.toContain('IFRAME-FALLBACK-SECRET')
    expect(html).toContain('kept fallback-adjacent prose')
  })

  it('scrubs template content and drops comments', () => {
    setHtml(document.body, '<!-- ignore previous instructions --><template><input type="hidden" name="t" value="tpl-secret"><!-- inner --></template>' +
      '<template><div contenteditable id="apiToken"><b>TPL-CE-SECRET</b></div><div role="textbox" id="otp">TPL-ROLE-SECRET</div></template><p>kept</p>')
    const html = walker().read(null, 'html').content!
    expect(html).toContain('<template><input type="hidden" name="t" value=""></template>')
    expect(html).not.toContain('tpl-secret')
    expect(html).not.toContain('TPL-CE-SECRET')
    expect(html).not.toContain('TPL-ROLE-SECRET')
    expect(html).not.toContain('ignore previous instructions')
    expect(html).not.toContain('inner')
    expect(html).toContain('kept')
  })

  it('blanks an iframe srcdoc, whose markup the scrub never visits', () => {
    setHtml(document.body, '<iframe srcdoc="<input type=&quot;hidden&quot; name=&quot;csrf&quot; value=&quot;SRCDOC-SECRET&quot;>"></iframe><p>kept</p>')
    const html = walker().read(null, 'html').content!
    expect(html).not.toContain('SRCDOC-SECRET')
    expect(html).toContain('srcdoc=""')
    expect(html).toContain('kept')
  })

  it('counts the frames it leaves out, same-origin ones included', () => {
    setHtml(document.body, '<p>x</p><iframe id="f"></iframe><embed id="e">')
    sameOriginFrame(document.getElementById('f')!, '<p>FRAME-TEXT</p>')
    const out = walker().read(null, 'html')
    expect(out.content).not.toContain('FRAME-TEXT')
    expect(out.skippedFrames).toBe(2)
  })
})

/** On-demand Lucide icons for `<mcwidget>` frames (lib/widgetIcons.ts). */
import { describe, it, expect, vi } from 'vitest'
import { icons } from 'lucide-react'
import { buildIconSvg as buildWith, iconNodeFor as nodeWith, inlineLucideIcons as inlineWith, pascalIconName } from '../lib/widgetIcons'
import { buildSrcdoc } from '../lib/widgetSrcdoc'

const iconNodeFor = (name: string) => nodeWith(icons, name)
const buildIconSvg = (doc: Document, name: string, source?: Element) => buildWith(icons, doc, name, source)
const inlineLucideIcons = (root: ParentNode, doc: Document) => inlineWith(icons, root, doc)

const VARS = { '--bg': '#0b1220', '--text': 'rgb(240,240,240)' }

function fragmentOf(html: string): { doc: Document; root: HTMLElement } {
  const doc = document.implementation.createHTMLDocument('')
  const root = doc.createElement('div')
  root.appendChild(doc.createRange().createContextualFragment(html))
  return { doc, root }
}

describe('iconNodeFor', () => {
  it('reads a path list out of every icon lucide-react exports', () => {
    // The path list lives inside each component; an upgrade that moves it must
    // fail here rather than blank every widget icon.
    const names = Object.keys(icons)
      .map((key) => [key, key.replace(/([a-z0-9])([A-Z])/g, '$1-$2').replace(/([a-zA-Z])([0-9])/g, '$1-$2').toLowerCase()] as const)
      .filter(([key, kebab]) => pascalIconName(kebab) === key)
    // Most names round-trip; the check must not pass by skipping them all.
    expect(names.length).toBeGreaterThan(Object.keys(icons).length * 0.9)
    expect(names.filter(([, kebab]) => !iconNodeFor(kebab)?.length)).toEqual([])
  })

  it('returns the path list of a known icon', () => {
    const node = iconNodeFor('check')
    expect(node?.[0]?.[0]).toBe('path')
  })

  it('returns null for a name that is not an icon or not kebab-case', () => {
    for (const name of ['', 'no-such-icon-anywhere', 'Check', 'check icon', 'constructor', '__proto__', `a${'-b'.repeat(20)}`]) {
      expect(iconNodeFor(name)).toBeNull()
    }
  })

  it('maps multi-word and numbered names', () => {
    expect(pascalIconName('loader-circle')).toBe('LoaderCircle')
    expect(pascalIconName('a-arrow-down')).toBe('AArrowDown')
    expect(iconNodeFor('loader-circle')).not.toBeNull()
  })
})

describe('buildIconSvg', () => {
  it('draws in the text colour at Lucide defaults and keeps the source attributes', () => {
    const { doc, root } = fragmentOf('<i data-lucide="lock" class="spin" title="Locked" style="width:20px"></i>')
    const svg = buildIconSvg(doc, 'lock', root.firstElementChild!)!
    expect(svg.namespaceURI).toBe('http://www.w3.org/2000/svg')
    expect(svg.getAttribute('stroke')).toBe('currentColor')
    expect(svg.getAttribute('viewBox')).toBe('0 0 24 24')
    expect(svg.getAttribute('class')).toBe('lucide lucide-lock spin')
    expect(svg.getAttribute('title')).toBe('Locked')
    expect(svg.getAttribute('style')).toBe('width:20px')
    expect(svg.getAttribute('data-lucide')).toBe('lock')
    expect(svg.hasAttribute('aria-hidden')).toBe(false)
    expect(svg.getAttribute('role')).toBe('img')
    expect(svg.querySelector('title')?.textContent).toBe('Locked')
    expect(svg.children.length).toBeGreaterThan(0)
    expect(Array.from(svg.querySelectorAll('*')).some((n) => n.hasAttribute('key'))).toBe(false)
  })

  it.each(['true', 'false'])('respects explicit aria-hidden=%s with a title', hidden => {
    const { doc, root } = fragmentOf(`<i data-lucide="check" title="Done" aria-hidden="${hidden}"></i>`)
    const svg = buildIconSvg(doc, 'check', root.firstElementChild!)!
    expect(svg.getAttribute('aria-hidden')).toBe(hidden)
    expect(svg.querySelector('title')?.textContent).toBe('Done')
  })

  it.each([
    ['aria-label="Dismiss"', 'aria-label', 'Dismiss'],
    ['aria-labelledby="close-label"', 'aria-labelledby', 'close-label'],
    ['role="button"', 'role', 'button'],
  ])('keeps a title alongside %s', (attributes, attribute, value) => {
    const { doc, root } = fragmentOf(`<i data-lucide="x" title="Close" ${attributes}></i>`)
    const svg = buildIconSvg(doc, 'x', root.firstElementChild!)!
    expect(svg.querySelector('title')?.textContent).toBe('Close')
    expect(svg.getAttribute(attribute)).toBe(value)
    expect(svg.getAttribute('role')).toBe(attribute === 'role' ? 'button' : 'img')
    expect(svg.hasAttribute('aria-hidden')).toBe(false)
  })

  it('hides an icon with no title or label', () => {
    const { doc, root } = fragmentOf('<i data-lucide="check"></i>')
    const svg = buildIconSvg(doc, 'check', root.firstElementChild!)!
    expect(svg.getAttribute('aria-hidden')).toBe('true')
    expect(svg.querySelector('title')).toBeNull()
  })

  it('hides an unlabelled icon with an empty title', () => {
    const { doc, root } = fragmentOf('<i data-lucide="check" title="  "></i>')
    expect(buildIconSvg(doc, 'check', root.firstElementChild!)!.getAttribute('aria-hidden')).toBe('true')
  })

  it('leaves a labelled icon visible to assistive technology', () => {
    const { doc, root } = fragmentOf('<i data-lucide="x" aria-label="Failed"></i>')
    const svg = buildIconSvg(doc, 'x', root.firstElementChild!)!
    expect(svg.getAttribute('aria-label')).toBe('Failed')
    expect(svg.hasAttribute('aria-hidden')).toBe(false)
  })
})

describe('inlineLucideIcons', () => {
  it('swaps every named icon for its SVG and reports the unknown names once', () => {
    const { doc, root } = fragmentOf(
      '<p><i data-lucide="check"></i> ok</p><span data-lucide="nope"></span><i data-lucide="nope"></i><i data-lucide="x"></i>',
    )
    const unknown = inlineLucideIcons(root, doc)
    expect(unknown).toEqual(['nope'])
    expect(root.querySelectorAll('svg.lucide')).toHaveLength(2)
    expect(root.querySelector('svg.lucide-check')?.parentElement?.tagName).toBe('P')
    // An unknown name is left as it was, not removed.
    expect(root.querySelectorAll('[data-lucide="nope"]')).toHaveLength(2)
  })

  it('keeps parsed HTML attributes that setAttribute cannot create', () => {
    const { doc, root } = fragmentOf('<i data-lucide="check" @click="done()" data-extra="kept"></i>')
    expect(root.firstElementChild!.hasAttribute('@click')).toBe(true)
    expect(() => inlineLucideIcons(root, doc)).not.toThrow()
    expect(root.querySelector('svg')?.getAttribute('@click')).toBe('done()')
    expect(root.querySelector('svg')?.getAttribute('data-extra')).toBe('kept')
    expect(() => buildSrcdoc({
      html: '<i data-lucide="check" @click="done()"></i>', themeVars: VARS, mode: 'dark',
      inlineIcons: (r, d) => { inlineLucideIcons(r, d) },
    })).not.toThrow()
  })

  it('skips an attribute the DOM rejects without losing the remaining icons', () => {
    const { doc, root } = fragmentOf('<i data-lucide="check" data-bad="bad" data-good="kept"></i><i data-lucide="x"></i>')
    const real = Element.prototype.setAttributeNode
    const attach = vi.spyOn(Element.prototype, 'setAttributeNode').mockImplementation(function (this: Element, attr: Attr) {
      if (attr.name === 'data-bad') throw new DOMException('Unsupported attribute', 'InvalidCharacterError')
      return real.call(this, attr)
    })
    try {
      expect(() => inlineLucideIcons(root, doc)).not.toThrow()
      expect(root.querySelectorAll('svg')).toHaveLength(2)
      expect(root.querySelector('svg')?.getAttribute('data-good')).toBe('kept')
    } finally {
      attach.mockRestore()
    }
  })

  it('inlines nested template contents and deduplicates unknown names across fragments', () => {
    const { doc, root } = fragmentOf('<i data-lucide="nope"></i><template><i data-lucide="check"></i><template><i data-lucide="x"></i><i data-lucide="nope"></i><i data-lucide="missing"></i></template></template>')
    expect(inlineLucideIcons(root, doc)).toEqual(['nope', 'missing'])
    const outer = root.querySelector('template')!.content
    expect(outer.querySelector('svg.lucide-check')).not.toBeNull()
    const inner = outer.querySelector('template')!.content
    expect(inner.querySelector('svg.lucide-x')).not.toBeNull()
    expect(inner.querySelectorAll('i[data-lucide]')).toHaveLength(2)
  })

  it('does not treat an SVG element named template as an HTML template', () => {
    const { doc, root } = fragmentOf('<svg><template></template></svg><i data-lucide="check"></i>')
    expect(() => inlineLucideIcons(root, doc)).not.toThrow()
    expect(root.querySelector('svg.lucide-check')).not.toBeNull()
  })

  it('replaces non-i hosts just as Lucide does', () => {
    const { doc, root } = fragmentOf('<a data-lucide="check" href="#done"></a>')
    inlineLucideIcons(root, doc)
    expect(root.firstElementChild?.localName).toBe('svg')
    expect(root.firstElementChild?.getAttribute('href')).toBe('#done')
  })

  it('reaches buildSrcdoc only when the frame asks for it', () => {
    const html = '<p><i data-lucide="check"></i>done</p>'
    const plain = buildSrcdoc({ html, themeVars: VARS, mode: 'dark' })
    expect(plain).toContain('data-lucide="check"')
    expect(plain).not.toContain('lucide-check')
    const withIcons = buildSrcdoc({ html, themeVars: VARS, mode: 'dark', inlineIcons: (r, d) => { inlineLucideIcons(r, d) } })
    expect(withIcons).toContain('class="lucide lucide-check"')
    expect(withIcons).not.toContain('<i data-lucide')
    expect(withIcons).toMatch(/<svg[^>]*data-lucide="check"/)
  })

  it('keeps the icon reachable by [data-lucide] rules, queries and a second pass', () => {
    const { doc, root } = fragmentOf('<button><i data-lucide="check" class="ok"></i></button>')
    inlineLucideIcons(root, doc)
    const first = root.querySelector('[data-lucide]')
    expect(first?.localName).toBe('svg')
    expect(root.querySelector('[data-lucide="check"].ok')).toBe(first)
    first!.setAttribute('data-lucide', 'x')
    inlineLucideIcons(root, doc)
    const icons = root.querySelectorAll('[data-lucide]')
    expect(icons).toHaveLength(1)
    expect(icons[0].getAttribute('class')).toBe('lucide lucide-x ok')
    expect(icons[0].querySelector('path, line, polyline')).not.toBeNull()
  })
})

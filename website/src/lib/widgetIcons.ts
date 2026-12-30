// On-demand Lucide icons for `<mcwidget>` frames (issue #61183).
//
// A widget writes `<i data-lucide="check"></i>`. The frame has no network and no
// icon library, so the host swaps each such element for the icon's SVG while it
// builds the frame document. Only the icons a widget names are written into it:
// any of lucide-react's icons works, and a widget pays for the few it uses.
//
// The icon data is lucide-react's `icons` map, which the dashboard already ships:
// the app-sdk shared-module registry is the one module allowed to import the
// whole namespace (scripts/lib/lucideDeepImports.mjs), so the caller passes the
// map in rather than this module importing the barrel. lucide-react keeps each
// icon's path list inside the component, so `iconNodeFor` reads it from the
// element the component's render returns. `widgetIcons.test.ts` checks every
// exported icon still yields one, so a lucide-react upgrade that moves it fails
// a test instead of blanking icons.

import { ICON_ATTRIBUTE } from './widgetIconName'

export { ICON_ATTRIBUTE }

/** lucide-react's `icons` export: PascalCase name -> icon component. */
export type IconMap = Readonly<Record<string, unknown>>

/** One SVG child of a Lucide icon: a tag name and its attributes. */
export type IconNode = ReadonlyArray<readonly [string, Readonly<Record<string, string | number>>]>

const SVG_NS = 'http://www.w3.org/2000/svg'

// Lucide's own defaults for a 24-unit icon drawn in the current text colour.
const SVG_DEFAULTS: Readonly<Record<string, string>> = {
  width: '24',
  height: '24',
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  'stroke-width': '2', // phantom-class-ok: SVG attribute name, not a class
  'stroke-linecap': 'round', // phantom-class-ok: SVG attribute name, not a class
  'stroke-linejoin': 'round', // phantom-class-ok: SVG attribute name, not a class
}

// A kebab-case Lucide name. Bounded so an attribute value cannot be long.
const ICON_NAME_RE = /^[a-z0-9]+(?:-[a-z0-9]+){0,7}$/

/** `loader-circle` -> `LoaderCircle`, the key lucide-react's `icons` map uses. */
export function pascalIconName(name: string): string {
  return name.replace(/(?:^|-)([a-z0-9])/g, (_, c: string) => c.toUpperCase())
}

type RenderableIcon = { render?: (props: object, ref: null) => { props?: { iconNode?: unknown } } }

/** The path list of the Lucide icon *name* (kebab-case) in *icons*, or null
 * when there is no such icon. */
export function iconNodeFor(icons: IconMap, name: string): IconNode | null {
  if (!ICON_NAME_RE.test(name)) return null
  const key = pascalIconName(name)
  if (!Object.prototype.hasOwnProperty.call(icons, key)) return null
  const component = icons[key] as RenderableIcon | undefined
  const node = component?.render?.({}, null)?.props?.iconNode
  return Array.isArray(node) ? (node as IconNode) : null
}

/** An `<svg>` for *name* in *doc*, carrying the attributes of the element it
 * replaces, or null when *name* is not a Lucide icon. */
export function buildIconSvg(icons: IconMap, doc: Document, name: string, source?: Element): SVGSVGElement | null {
  const node = iconNodeFor(icons, name)
  if (!node) return null
  const svg = doc.createElementNS(SVG_NS, 'svg') as SVGSVGElement
  for (const [attr, value] of Object.entries(SVG_DEFAULTS)) svg.setAttribute(attr, value)
  if (source) {
    for (const attr of Array.from(source.attributes)) {
      // data-lucide stays, as Lucide's createIcons keeps it: a widget's
      // `[data-lucide]` rules and queries must still find the icon.
      if (attr.name === 'class') continue
      try {
        svg.setAttributeNode(attr.cloneNode() as Attr)
      } catch {
        // One unsupported attribute must not discard the widget document.
      }
    }
  }
  // A second pass over an inlined icon must not stack the old icon's classes.
  const extra = (source?.getAttribute('class') ?? '').split(/\s+/).filter(c => c && c !== 'lucide' && !c.startsWith('lucide-'))
  svg.setAttribute('class', ['lucide', `lucide-${name}`, ...extra].join(' '))
  const title = source?.getAttribute('title')?.trim()
  if (title) {
    const label = doc.createElementNS(SVG_NS, 'title')
    label.textContent = title
    svg.appendChild(label)
    if (!svg.hasAttribute('role')) svg.setAttribute('role', 'img')
  }
  if (!title && !svg.hasAttribute('aria-hidden') && !svg.hasAttribute('aria-label') && !svg.hasAttribute('aria-labelledby')) {
    svg.setAttribute('aria-hidden', 'true')
  }
  for (const [tag, attrs] of node) {
    const child = doc.createElementNS(SVG_NS, tag)
    for (const [attr, value] of Object.entries(attrs)) {
      if (attr !== 'key') child.setAttribute(attr, String(value))
    }
    svg.appendChild(child)
  }
  return svg
}

/** Replace every `[data-lucide]` element under *root* with its icon's SVG.
 * An element naming no Lucide icon is left as it is. Returns the names it could
 * not resolve, in document order, without repeats. */
export function inlineLucideIcons(icons: IconMap, root: ParentNode, doc: Document): string[] {
  const unknown: string[] = []
  for (const el of Array.from(root.querySelectorAll(`[${ICON_ATTRIBUTE}], template`))) {
    if (el instanceof HTMLTemplateElement) {
      for (const name of inlineLucideIcons(icons, el.content, doc)) {
        if (!unknown.includes(name)) unknown.push(name)
      }
    }
    if (!el.hasAttribute(ICON_ATTRIBUTE)) continue
    const name = (el.getAttribute(ICON_ATTRIBUTE) || '').trim()
    const svg = buildIconSvg(icons, doc, name, el)
    if (svg) el.replaceWith(svg)
    else if (!unknown.includes(name)) unknown.push(name)
  }
  return unknown
}

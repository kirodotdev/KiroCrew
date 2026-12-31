/**
 * The Markdown theme hooks (website/docs/theming-contract.md, *Markdown hooks*).
 *
 * `mc-markdown` marks the file preview's root and `mc-md-chrome` marks the root
 * of every product control drawn inside a rendered document. Together they are
 * the bounds a pack's `styles/markdown.css` will be scoped to, so both are
 * reserved: only the renderer writes them, and the sanitizers strip them from
 * authored HTML and from diagram output on every surface. `mc-md-frame` is the
 * product-owned box around the preview root; it sits outside the scope.
 */
import type { Element as HastElement, Root as HastRoot, RootContent } from 'hast'
import { CALLOUT_KINDS } from './remarkGfmAlerts'

/** The file preview's root (`MarkdownRenderer`'s `themeScope`). */
export const MD_THEME_ROOT_CLS = 'mc-markdown'
/** The root of product chrome inside a rendered document. */
export const MD_CHROME_CLS = 'mc-md-chrome'
/** The product-owned frame around the preview root. */
export const MD_FRAME_CLS = 'mc-md-frame'
/** The footnote list `remark-gfm` emits. */
export const MD_FOOTNOTES_CLS = 'mc-md-footnotes'

/** The two classes content may never carry: they open and close the scope. */
export const RESERVED_SCOPE_CLASSES: ReadonlySet<string> = new Set([MD_THEME_ROOT_CLS, MD_CHROME_CLS])

/** The custom element names `rehypeMarkdownHooks` gives a callout's title and
 *  icon, so `MD_COMPONENTS` can draw the localized title row and its glyph. */
export const CALLOUT_TITLE_TAG = 'md-callout-title'
export const CALLOUT_ICON_TAG = 'md-callout-icon'

function classesOf(node: HastElement): string[] {
  const c: unknown = node.properties?.className
  return Array.isArray(c) ? c.map(String) : typeof c === 'string' ? c.split(/\s+/) : []
}

const KINDS: ReadonlySet<string> = new Set(CALLOUT_KINDS)

/** `remarkGfmAlerts` writes the icon as an empty span; an authored span with
 *  content keeps it. */
function isEmptyPlaceholder(node: HastElement): boolean {
  return node.children.every(c => c.type === 'text' && c.value === '')
}

function firstElement(node: HastElement): HastElement | undefined {
  return node.children.find((c): c is HastElement => c.type === 'element')
}

/**
 * Runs after `rehypeSanitize`, so what it adds is the product's and not the
 * author's:
 * - the footnote `<section data-footnotes>` gains `mc-md-footnotes`;
 * - a callout's title `<p>` and its icon `<span>` become `CALLOUT_TITLE_TAG` /
 *   `CALLOUT_ICON_TAG`, which `MD_COMPONENTS` renders as the same `p` / `span`
 *   with their classes (the shared `p` renderer keeps no class) and the glyph.
 */
export function rehypeMarkdownHooks() {
  return (tree: HastRoot) => {
    const walk = (children: RootContent[]) => {
      for (const node of children) {
        if (node.type !== 'element') continue
        if (node.tagName === 'section' && node.properties?.dataFootnotes !== undefined) {
          node.properties.className = [...classesOf(node), MD_FOOTNOTES_CLS]
        } else if (node.tagName === 'div' && classesOf(node).includes('mc-callout')) {
          const title = firstElement(node)
          if (title?.tagName === 'p' && classesOf(title).includes('mc-callout-title')) {
            title.tagName = CALLOUT_TITLE_TAG
            const icon = firstElement(title)
            const kind = classesOf(node).find(c => c.startsWith('mc-callout-') && KINDS.has(c.slice('mc-callout-'.length)))
            if (kind && icon?.tagName === 'span' && classesOf(icon).includes('mc-callout-icon') && isEmptyPlaceholder(icon)) {
              icon.tagName = CALLOUT_ICON_TAG
              icon.properties = { ...icon.properties, dataKind: kind.slice('mc-callout-'.length) }
            }
          }
        }
        walk(node.children)
      }
    }
    walk(tree.children)
  }
}

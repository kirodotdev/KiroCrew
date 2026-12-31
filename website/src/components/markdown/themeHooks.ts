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

function classesOf(node: HastElement): string[] {
  const c: unknown = node.properties?.className
  return Array.isArray(c) ? c.map(String) : typeof c === 'string' ? c.split(/\s+/) : []
}

/**
 * Runs after `rehypeSanitize`, so what it adds is the product's and not the
 * author's: the footnote `<section data-footnotes>` gains `mc-md-footnotes`.
 */
export function rehypeMarkdownHooks() {
  return (tree: HastRoot) => {
    const walk = (children: RootContent[]) => {
      for (const node of children) {
        if (node.type !== 'element') continue
        if (node.tagName === 'section' && node.properties?.dataFootnotes !== undefined) {
          node.properties.className = [...classesOf(node), MD_FOOTNOTES_CLS]
        }
        walk(node.children)
      }
    }
    walk(tree.children)
  }
}

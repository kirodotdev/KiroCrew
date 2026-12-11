import type { Root as HastRoot, Element as HastElement } from 'hast'

/**
 * Marks a raw-HTML `<svg>` that has no width of its own with
 * `data-fills-bubble`, so a crewmate bubble that fits its content spans the
 * column around it instead of drawing it at 0 or 300px (crewmateBubbles.ts).
 *
 * Only an outermost `<svg>` is marked, and only when its width is a percentage,
 * or when it has a viewBox, no width, and no height or a percentage one: a
 * numeric width or height gives it a size of its own, an `<svg>` with neither
 * width nor viewBox draws at its default 300x150, and a nested `<svg>` sizes to
 * the outer one. The marker is this pass's alone: any `data-fills-bubble` the
 * message's own HTML carries, which the sanitizer admits as a `data-*`, is
 * removed first. Runs after `rehypeSanitize` and before `rehypeKatexLazy`, so
 * KaTeX's own `width="100%"` SVGs are never seen.
 */
export function rehypeMarkSvgWithoutWidth() {
  return (tree: HastRoot) => {
    const walk = (node: HastRoot | HastElement, insideSvg: boolean) => {
      for (const child of node.children) {
        if (child.type !== 'element') continue
        for (const key of Object.keys(child.properties ?? {})) {
          if (key.toLowerCase().replace(/-/g, '') === 'datafillsbubble') delete child.properties[key]
        }
        const isSvg = child.tagName === 'svg'
        if (isSvg && !insideSvg && sizesToItsBox(child)) child.properties = { ...child.properties, dataFillsBubble: '' }
        walk(child, insideSvg || isSvg)
      }
    }
    walk(tree, false)
  }
}

const text = (value: unknown) => (value == null ? '' : String(value).trim())

function sizesToItsBox(svg: HastElement): boolean {
  const props = svg.properties ?? {}
  const width = text(props.width)
  if (width.endsWith('%')) return true
  const height = text(props.height)
  return width === '' && text(props.viewBox ?? props.viewbox) !== '' && (height === '' || height.endsWith('%'))
}

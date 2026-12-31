import { useLayoutEffect, useRef, type CSSProperties } from 'react'

/**
 * A `<div>` whose text grows by appending to its one text node.
 *
 * React writes a changed string by setting the value of the text node, which
 * the DOM standard treats as replacing the node's whole data: every range
 * boundary inside the node moves to offset 0, so a reader's selection in
 * streamed text collapses on each chunk. Here the element renders without
 * React children and a layout effect owns the node: text that starts with what
 * the node already holds is added with `appendData`, which leaves ranges where
 * they are, and any other text (a reset, a rewrite) replaces the data whole.
 * The DOM text is the same string at every step either way.
 */
export function AppendOnlyText({ text, className, style, dir }: {
  text: string
  className?: string
  style?: CSSProperties
  dir?: 'auto' | 'ltr' | 'rtl'
}) {
  const elRef = useRef<HTMLDivElement>(null)
  const nodeRef = useRef<Text | null>(null)
  // No deps: the element can be replaced under the same component (a remount of
  // its parent subtree), and the comparison below is a string prefix check.
  useLayoutEffect(() => {
    const el = elRef.current
    if (!el) return
    let node = nodeRef.current
    if (!node || node.parentNode !== el) {
      node = el.ownerDocument.createTextNode('')
      el.replaceChildren(node)
      nodeRef.current = node
    }
    const held = node.data
    if (held === text) return
    if (text.startsWith(held)) node.appendData(text.slice(held.length))
    else node.data = text
  })
  return <div ref={elRef} dir={dir} className={className} style={style} />
}

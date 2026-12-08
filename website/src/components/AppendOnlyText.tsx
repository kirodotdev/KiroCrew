import { useCallback, useLayoutEffect, useRef, type CSSProperties } from 'react'

/**
 * An element whose text grows by appending to its one text node.
 *
 * React writes a changed string by setting the value of the text node, which
 * the DOM standard treats as replacing the node's whole data: every range
 * boundary inside the node moves to offset 0, so a reader's selection in
 * streamed text collapses on each chunk. Here the element renders without
 * React children and a layout effect owns the node: text that starts with what
 * the node already holds is added with `appendData`, which leaves ranges where
 * they are, and any other text (a reset, a rewrite) replaces the data whole.
 * The DOM text is the same string at every step either way.
 *
 * `start` is where `text` begins in the stream it is a window of. When it moves
 * forward and the text still begins with what the node holds after that many
 * characters, the dropped prefix goes with `deleteData` and the new suffix with
 * `appendData`, so a range in the part both windows share stays on the same
 * characters. `inline` renders a `<span>` instead of a `<div>`.
 */
export function AppendOnlyText({ text, start = 0, inline = false, className, style }: { text: string; start?: number; inline?: boolean; className?: string; style?: CSSProperties }) {
  const elRef = useRef<HTMLElement | null>(null)
  const nodeRef = useRef<Text | null>(null)
  const startRef = useRef(start)
  // No deps: the element can be replaced under the same component (a remount of
  // its parent subtree), and the comparison below is a string prefix check.
  useLayoutEffect(() => {
    const el = elRef.current
    if (!el) return
    const shift = start - startRef.current
    startRef.current = start
    let node = nodeRef.current
    if (!node || node.parentNode !== el) {
      node = el.ownerDocument.createTextNode('')
      el.replaceChildren(node)
      nodeRef.current = node
    }
    const held = node.data
    if (held === text && shift === 0) return
    if (shift === 0 && text.startsWith(held)) node.appendData(text.slice(held.length))
    else if (shift > 0 && shift <= held.length && text.startsWith(held.slice(shift))) {
      node.deleteData(0, shift)
      node.appendData(text.slice(held.length - shift))
    } else node.data = text
  })
  const ref = useCallback((el: HTMLElement | null) => { elRef.current = el }, [])
  return inline
    ? <span ref={ref} className={className} style={style} />
    : <div ref={ref} className={className} style={style} />
}

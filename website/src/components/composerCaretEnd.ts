/**
 * Puts a rich composer's caret at the end through the editor itself, for code
 * that holds only the composer's DOM element (the shared focus helpers).
 *
 * The editor registers its root here instead of those helpers importing it:
 * the editor is a lazy chunk, and the helpers load with every page.
 */
const caretToEndByRoot = new WeakMap<HTMLElement, () => void>()

/** Register `toEnd` for `root`; the returned function undoes it. */
export function registerCaretToEnd(root: HTMLElement, toEnd: () => void): () => void {
  caretToEndByRoot.set(root, toEnd)
  return () => {
    if (caretToEndByRoot.get(root) === toEnd) caretToEndByRoot.delete(root)
  }
}

/** Put the caret at the end of `el` through its editor. False when no editor registered `el`. */
export function caretToEnd(el: HTMLElement): boolean {
  const toEnd = caretToEndByRoot.get(el)
  if (!toEnd) return false
  toEnd()
  return true
}

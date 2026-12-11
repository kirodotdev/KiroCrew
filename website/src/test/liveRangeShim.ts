/**
 * Live ranges for tests that select text a component then rewrites.
 *
 * The test DOM leaves live ranges alone when character data changes, which a
 * browser does not. `installRangeShim` applies the DOM standard's "replace
 * data" range steps to the ranges `select` creates, and `removeRangeShim`
 * clears the selection, forgets those ranges and restores the prototypes.
 */

// The DOM standard's "replace data" steps for live ranges (the test DOM skips them):
// a boundary inside the replaced span moves to the replacement's offset, one
// after it shifts by the length change, one at or before it stays.
const tracked = new Set<Range>()
function adjustRanges(node: Node, offset: number, count: number, added: number) {
  for (const r of tracked) {
    const move = (container: Node, at: number) => {
      if (container !== node) return at
      if (at > offset && at <= offset + count) return offset
      if (at > offset + count) return at + added - count
      return at
    }
    const s = move(r.startContainer, r.startOffset)
    const e = move(r.endContainer, r.endOffset)
    if (s !== r.startOffset || e !== r.endOffset) {
      if (e >= r.endOffset) { r.setEnd(r.endContainer, e); r.setStart(r.startContainer, s) }
      else { r.setStart(r.startContainer, s); r.setEnd(r.endContainer, e) }
    }
  }
}
// The test DOM routes appendData and nodeValue through the data setter; only
// the outermost call is the one the standard defines, so nested ones are skipped.
let depth = 0
const outermost = <T,>(fn: () => T, after: () => void): T => {
  depth++
  try { return fn() } finally { depth--; if (depth === 0) after() }
}
type Setter = { get?: () => unknown; set?: (v: unknown) => void }
let restoreShim: Array<() => void> = []
export function installRangeShim() {
  const patchSetter = (proto: object, name: string, textOnly: boolean) => {
    const orig = Object.getOwnPropertyDescriptor(proto, name) as Setter & PropertyDescriptor
    Object.defineProperty(proto, name, {
      configurable: true,
      get: orig.get,
      set(this: Node & { length?: number }, v: unknown) {
        const isText = this.nodeType === Node.TEXT_NODE
        const old = isText ? (this as unknown as CharacterData).length : 0
        outermost(() => orig.set!.call(this, v), () => {
          if (isText || !textOnly) adjustRanges(this, 0, old, String(v ?? '').length)
        })
      },
    })
    restoreShim.push(() => Object.defineProperty(proto, name, orig))
  }
  patchSetter(CharacterData.prototype, 'data', false)
  patchSetter(Node.prototype, 'nodeValue', true)
  const origReplace = CharacterData.prototype.replaceData
  CharacterData.prototype.replaceData = function (this: CharacterData, offset: number, count: number, data: string) {
    outermost(() => origReplace.call(this, offset, count, data), () => adjustRanges(this, offset, count, data.length))
  }
  restoreShim.push(() => { CharacterData.prototype.replaceData = origReplace })
  const origAppend = CharacterData.prototype.appendData
  CharacterData.prototype.appendData = function (this: CharacterData, data: string) {
    const at = this.length
    outermost(() => origAppend.call(this, data), () => adjustRanges(this, at, 0, data.length))
  }
  restoreShim.push(() => { CharacterData.prototype.appendData = origAppend })
}
export function removeRangeShim() {
  window.getSelection()?.removeAllRanges()
  tracked.clear()
  restoreShim.forEach(f => f()); restoreShim = []
}
export const select = (node: Node, start: number, end: number) => {
  const range = document.createRange()
  tracked.add(range)
  range.setStart(node, start)
  range.setEnd(node, end)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  return range
}

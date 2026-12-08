/**
 * The DOM standard's live-range steps for character data, for tests that
 * check a reader's selection survives streamed text.
 *
 * The test DOM does not apply the standard's steps when a text node's data
 * changes (it only clamps a selected range to the node's new length), which a
 * browser does: writing a node's data replaces all of it and moves every range
 * boundary inside the node to offset 0, `appendData` leaves them where they
 * are, and `deleteData` moves the ones after the deleted span back.
 * `installRangeShim` applies the standard's "replace data" steps to the ranges
 * `select` creates, and `removeRangeShim` undoes it; call the pair from
 * `beforeEach` and `afterEach`.
 */

// The "replace data" steps: a boundary inside the replaced span moves to the
// replacement's offset, one after it shifts by the length change, one at or
// before it stays.
// The steps read each boundary as it was before the call: the test DOM clamps
// a selected range's offsets to the node's new length while the data changes.
const tracked = new Set<Range>()
type Bounds = [Node, number, Node, number]
let before = new Map<Range, Bounds>()
function adjustRanges(node: Node, offset: number, count: number, added: number) {
  for (const r of tracked) {
    const held = before.get(r)
    if (!held) continue
    const [sc, so, ec, eo] = held
    const move = (container: Node, at: number) => {
      if (container !== node) return at
      if (at > offset && at <= offset + count) return offset
      if (at > offset + count) return at + added - count
      return at
    }
    r.setStart(sc, move(sc, so))
    r.setEnd(ec, move(ec, eo))
  }
}
// The test DOM routes appendData and nodeValue through the data setter; only
// the outermost call is the one the standard defines, so nested ones are skipped.
let depth = 0
const outermost = <T,>(fn: () => T, after: () => void): T => {
  if (depth === 0) before = new Map([...tracked].map(r => [r, [r.startContainer, r.startOffset, r.endContainer, r.endOffset]]))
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
  const origDelete = CharacterData.prototype.deleteData
  CharacterData.prototype.deleteData = function (this: CharacterData, offset: number, count: number) {
    const cut = Math.min(count, this.length - offset)
    outermost(() => origDelete.call(this, offset, count), () => adjustRanges(this, offset, cut, 0))
  }
  restoreShim.push(() => { CharacterData.prototype.deleteData = origDelete })
}

/** Restores the patched prototypes, forgets the tracked ranges and clears the page's selection. */
export function removeRangeShim() {
  window.getSelection()?.removeAllRanges()
  tracked.clear()
  before = new Map()
  for (const restore of restoreShim.reverse()) restore()
  restoreShim = []
}

/** Selects `node` from `start` to `end` as the page's selection, with a range the shim tracks. */
export function select(node: Node, start: number, end: number) {
  const range = document.createRange()
  tracked.add(range)
  range.setStart(node, start)
  range.setEnd(node, end)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  return range
}

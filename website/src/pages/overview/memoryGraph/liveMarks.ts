/**
 * The Graph tab's one lookup of live memories. A drawn mark can outlive its
 * memory for a while: a forget or a gone check takes the memory out of the
 * picture at once, but the canvas redraws later (after a running motion, or the
 * next tile swap). Every reader that acts on a mark (the hover title, the
 * keyboard focus row, a tap and Enter) asks here first, so a mark whose memory
 * left the picture is draw-only: it takes no pointer or key input and shows no
 * title.
 */
import type { Picture } from './graphPicture'

const idsOf = new WeakMap<Picture, Set<string>>()

/** `item` when its memory is in `picture`, else undefined. */
export function liveMark<T extends { id: string }>(picture: Picture | null, item: T | undefined): T | undefined {
  if (!item || !picture) return undefined
  let ids = idsOf.get(picture)
  if (!ids) { ids = new Set(picture.ids); idsOf.set(picture, ids) }
  return ids.has(item.id) ? item : undefined
}

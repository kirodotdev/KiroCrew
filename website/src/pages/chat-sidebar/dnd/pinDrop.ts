/** Drag to pin: an unpinned session released on a pinned row of its own list
 *  joins the pinned section there, above or below that row. The collision layer
 *  works out the place on every pointer move and stamps it on the first
 *  collision (`withPinPlace`), so the drop, the row's insertion line and the drag
 *  preview's pin badge all read one answer and cannot disagree. */
import type { ClientRect, Collision, DroppableContainer, UniqueIdentifier } from '@dnd-kit/core'

/** Where a joining session lands relative to the pinned row it is dropped on. */
export type PinPlace = 'before' | 'after'

/** The fields of a session drag's `data` this module reads. */
export interface SessionDragData {
  type?: string
  key?: string
  pinned?: boolean
  container?: string
}

/** The fields of a row droppable's `data` this module reads. */
export interface RowDropData {
  type?: string
  key?: string
  container?: string
}

/** Whether releasing the drag *active* over *over* pins the dragged session: an
 *  unpinned session over a pinned row drawn in the same list. A session from
 *  another folder is not one: over that folder's rows the drop files it there,
 *  as it always did, and the pin is a second decision the person makes after. */
export function dropPinsSession(active: SessionDragData | undefined, over: RowDropData | undefined): boolean {
  return active?.type === 'session' && active.pinned !== true
    && over?.type === 'pinned-session' && !!over.key
    && !!active.container && over.container === active.container
}

/** The place `withPinPlace` stamped on the first collision; 'before' when it
 *  stamped none. */
export function pinPlaceOf(collisions: readonly Collision[] | null | undefined): PinPlace {
  return collisions?.[0]?.data?.pinPlace === 'after' ? 'after' : 'before'
}

/** *collisions* from the near-miss fallback (`closestEdge`), without each pinned
 *  row the drag would pin onto that is one row height or more from the drag.
 *  The fallback has no distance limit. Where the pinned rows are a list's only
 *  enabled targets, as in the flat list with "Group by kind" on, the nearest one
 *  would win from anywhere, and a release meant to abandon the drag would pin
 *  the session. A near miss still pins. Farther away, the fallback answers as it
 *  did before pinned rows took unpinned drags: the nearest other target, or
 *  none. The distance is the one the fallback ranked by, so a drag with no
 *  pointer (keyboard) is held to the same limit, center to center. */
export function withoutFarPinDrops(
  collisions: Collision[],
  active: SessionDragData | undefined,
  rects: ReadonlyMap<UniqueIdentifier, ClientRect>,
): Collision[] {
  return collisions.filter(c => {
    const over = (c.data?.droppableContainer as DroppableContainer | undefined)?.data?.current as RowDropData | undefined
    if (!dropPinsSession(active, over)) return true
    const rect = rects.get(c.id)
    return !!rect && typeof c.data?.value === 'number' && c.data.value < rect.height
  })
}

/** *collisions*, with the joining place stamped on the first one when it is a
 *  pinned row the drag would pin onto: 'after' when the pointer is in the row's
 *  lower half, 'before' otherwise. Halves, not the index rule a pinned reorder
 *  uses: a joining session comes from below the section, so the index rule
 *  would always put it above the hovered row and no drop could seat it last. A
 *  drag with no pointer (keyboard) has no half and lands before the row. */
export function withPinPlace(
  collisions: Collision[],
  active: SessionDragData | undefined,
  pointer: { x: number; y: number } | null,
  rects: ReadonlyMap<UniqueIdentifier, ClientRect>,
): Collision[] {
  const first = collisions[0]
  const over = (first?.data?.droppableContainer as DroppableContainer | undefined)?.data?.current as RowDropData | undefined
  if (!first || !dropPinsSession(active, over)) return collisions
  const rect = rects.get(first.id)
  const pinPlace: PinPlace = pointer && rect && pointer.y > rect.top + rect.height / 2 ? 'after' : 'before'
  return [{ ...first, data: { ...first.data, pinPlace } }, ...collisions.slice(1)]
}

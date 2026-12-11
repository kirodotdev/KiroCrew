/**
 * A hand-off from the memory page's Graph tab to its Memories tab: list exactly
 * these records (by `memory_record_facets.record_ref`) and, for a single node,
 * open its detail. `seq` makes each jump a new one, even to the same records.
 */
import { createContext, useContext } from 'react'
import type { GraphDiscBox } from '../../../api/client/memory'
import type { MemoryRecordRef } from '../../../types/memoryEditing'

/** A graph box selection of any size: the list asks the server for the records in it.
 *  `boxes`: one per disc the box covered, in the layout's build frame, so the same
 *  memories whatever the picture shifted the discs by. */
export type GraphBoxPick = { boxes: GraphDiscBox[]; layout: string; kinds?: string[]; count: number; q?: string; mode?: 'words' | 'meaning' }
/** A set of memories named one by one (a clicked memory's Select all): their graph ids, which
 *  the canvas keeps in colour, and their records, which Copy and Show in Memories send.
 *  `layout`: the build the ids belong to (they are salted per layout file). */
export type GraphIdPick = { ids: string[]; refs: string[]; items: { kind: 'fact' | 'directive' | 'episode'; id: string }[]; layout: string; count: number }
/** What the graph's selection chip acts on: a drawn box, or memories named one by one. */
export type GraphPick = GraphBoxPick | GraphIdPick
export const isIdPick = (pick: GraphPick | null | undefined): pick is GraphIdPick => !!pick && 'ids' in pick
export type MemoryJump = { refs: string[]; box?: GraphBoxPick; open?: MemoryRecordRef; seq: number }
export type JumpToMemories = (refs: string[], open?: MemoryRecordRef, box?: GraphBoxPick) => void

export const MemoryJumpContext = createContext<JumpToMemories | null>(null)

/** The page's jump, or null where the graph is shown outside the memory page. */
export const useJumpToMemories = () => useContext(MemoryJumpContext)

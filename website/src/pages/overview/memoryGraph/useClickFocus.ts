/**
 * The opened memory's focus on the canvas and its card's list of connected
 * memories. It sets the tab's ClickFocus (its links, what keeps its colour
 * and whether the rest dims) whenever the opened memory, its links or the
 * dim's permission change, and has the canvas repainted. A connected memory
 * whose title no view has read yet is read at its place (the tab's nameDot),
 * NAMING_LANES at a time, and joins the list when it lands.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { GraphNodeRow } from '../../../api/client/memory'
import type { ConnectedRow } from '../memoryPage/ConnectedMemories'
import { connectedOf, keptIds, rowTitle, type ClickFocus } from './clickFocus'

/** Titles read at once for a hub's unnamed neighbours: a 40-link hub sends no 40 reads together. */
export const NAMING_LANES = 4

export function useClickFocus({ openedId, dim, pick, rowOf, nameDot, focus, repaint, grow }: {
  openedId: string | null
  /** A standing Select all: its memories keep their colour and the rest stays dim, card open or not. */
  pick: ReadonlySet<string> | null
  /** No search is lit and no box selection stands: those dim on their own, and one dim shows at a time. */
  dim: boolean
  /** A memory's row as the picture holds it now (with its title and links once a view read them). */
  rowOf: (id: string) => GraphNodeRow | undefined
  nameDot: (row: GraphNodeRow, named: () => void, ended: () => void) => void
  focus: React.MutableRefObject<ClickFocus | null>
  /** Draw the canvas again from `focus`. */
  repaint: () => void
  /** Another memory opened, or its lines arrived after the open (true: they grow from it), or none is open now (false); called before that repaint. */
  grow: (open: boolean) => void
}): { rows: ConnectedRow[]; kept: ReadonlySet<string> | null; ids: readonly string[] } {
  // Bumped when a connected memory's title lands, so the list reads it.
  const [, setNamed] = useState(0)
  const links = openedId ? rowOf(openedId)?.links : undefined
  // By content: a re-read of the opened row hands back a new array with the same links.
  const linksKey = links?.map(([id, sim]) => `${id}:${sim}`).join(',') ?? ''
  // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the links' content, read through `links`
  const connected = useMemo(() => (openedId ? connectedOf({ id: openedId, links }) : []), [openedId, linksKey])
  const kept = useMemo(() => (openedId ? keptIds(openedId, connected) : null), [openedId, connected])
  const painted = useRef(false)
  const grownFor = useRef<string | null>(null)
  useEffect(() => {
    // A standing pick shapes the canvas. An opened memory lights its lines only when it and
    // every memory they reach are in the pick, so no bright line ends on a memory it dims.
    const lights = !!openedId && !!pick?.has(openedId) && connected.every(c => pick.has(c.id))
    focus.current = pick ? { id: lights ? openedId : '', connected: lights ? connected : [], kept: pick, dim: true, pick: true }
      : openedId && kept ? { id: openedId, connected, kept, dim } : null
    // Lines read after the open grow then, instead of appearing whole.
    const key = openedId ? `${openedId}:${connected.length > 0}` : null
    if (grownFor.current !== key) { grownFor.current = key; grow(!!openedId) }
    // Nothing opened before or now: the canvas has nothing to change.
    if (!focus.current && !painted.current) return
    painted.current = !!focus.current
    repaint()
  }, [openedId, connected, kept, dim, pick, focus, repaint, grow])
  // Leaving the tab leaves nothing dimmed.
  useEffect(() => () => { focus.current = null }, [focus])
  // The memories of this open whose title read ended, whatever it brought: a failed or empty
  // read is left out of the list, and the next lane moves up instead of waiting on it.
  const tried = useRef({ openedId, ids: new Set<string>(), asked: new Set<string>() })
  if (tried.current.openedId !== openedId) tried.current = { openedId, ids: new Set(), asked: new Set() }
  const rows = connected.map(c => ({ id: c.id, row: rowOf(c.id) }))
  const unnamed = rows.filter(r => r.row && !rowTitle(r.row) && !tried.current.ids.has(r.id)).slice(0, NAMING_LANES).map(r => r.row!)
  const unnamedKey = unnamed.map(r => r.id).join(',')
  useEffect(() => {
    const { ids, asked } = tried.current
    // A lane still reading is not asked again.
    for (const row of unnamed) {
      if (asked.has(row.id)) continue
      asked.add(row.id)
      nameDot(row, () => setNamed(n => n + 1), () => { ids.add(row.id); setNamed(n => n + 1) })
    }
    // Asked once per set of unnamed memories; each read's end re-renders, and the next lane's set follows.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [unnamedKey, nameDot])
  return { rows: rows.flatMap(({ id, row }) => { const title = rowTitle(row); return title ? [{ id, title }] : [] }), kept: pick ?? (dim ? kept : null), ids: kept ? [...kept] : [] }
}

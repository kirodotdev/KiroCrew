import { useState } from 'react'

/** How an item slides to its new group. The app drops it for reduced motion. */
export const GROUP_MOVE = { layout: { duration: 0.35, ease: [0.2, 0.8, 0.2, 1] } } as const

/**
 * How the items of a grouped list move when one changes group: the servers on the
 * MCP page, the cards on the Connections page. `layoutKey` changes only then: typing
 * in the filter, opening details, adding or removing an item slides nothing. The MCP
 * page scrolls to the notice of a removal, and items that slide while it scrolls start
 * from where they were on the screen, a whole list away. `moved` are the items the
 * last change took to another group: they are drawn above the ones they pass.
 */
export function useGroupMoves<G extends string>(groups: ReadonlyMap<string, G>): { layoutKey: number; moved: ReadonlySet<string> } {
  const listed = [...groups].map(([name, group]) => `${group}:${name}`).join('\n')
  const [last, setLast] = useState<{ listed: string; groups: ReadonlyMap<string, G>; layoutKey: number; moved: ReadonlySet<string> }>(() => ({ listed, groups, layoutKey: 0, moved: new Set() }))
  if (last.listed !== listed) {
    const moved = [...groups].filter(([name, group]) => last.groups.has(name) && last.groups.get(name) !== group).map(([name]) => name)
    setLast({ listed, groups, layoutKey: last.layoutKey + (moved.length > 0 ? 1 : 0), moved: new Set(moved) })
  }
  return last
}

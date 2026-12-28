import { useState } from 'react'
import type { McpGroup } from './mcpServerModel'

/**
 * How the rows move when a server changes group. `layoutKey` changes only then:
 * typing in the filter, opening details, adding or removing a server slides nothing.
 * The page scrolls to the notice of a removal, and rows that slide while it scrolls
 * start from where they were on the screen, a whole list away.
 * `moved` are the servers the last change took to another group: their rows are
 * drawn above the ones they pass.
 */
export function useMcpRowMoves(groups: ReadonlyMap<string, McpGroup>): { layoutKey: number; moved: ReadonlySet<string> } {
  const listed = [...groups].map(([name, group]) => `${group}:${name}`).join('\n')
  const [last, setLast] = useState<{ listed: string; groups: ReadonlyMap<string, McpGroup>; layoutKey: number; moved: ReadonlySet<string> }>(() => ({ listed, groups, layoutKey: 0, moved: new Set() }))
  if (last.listed !== listed) {
    const moved = [...groups].filter(([name, group]) => last.groups.has(name) && last.groups.get(name) !== group).map(([name]) => name)
    setLast({ listed, groups, layoutKey: last.layoutKey + (moved.length > 0 ? 1 : 0), moved: new Set(moved) })
  }
  return last
}

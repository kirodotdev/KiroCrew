import type { ChatFolder } from '../types'

export function badgeSkipAncestor(folder: ChatFolder, folders: readonly ChatFolder[]): ChatFolder | null {
  const byId = new Map(folders.map(f => [f.id, f]))
  const seen = new Set<string>([folder.id])
  let cur = folder.parent_id ? byId.get(folder.parent_id) : undefined
  while (cur && !seen.has(cur.id)) {
    if (cur.skip_sessions_badge === true) return cur
    seen.add(cur.id)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  return null
}

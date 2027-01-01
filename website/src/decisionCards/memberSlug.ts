const MEMBER_SLOT_PREFIX = 'member-'
const MEMORY_SUFFIX = '.memory-'

/** The Bot's slug a member thread's slot key names (`member-<slug>[.memory-<store>]`). */
export function memberSlugOf(slot: string): string | null {
  if (!slot.startsWith(MEMBER_SLOT_PREFIX)) return null
  const rest = slot.slice(MEMBER_SLOT_PREFIX.length)
  const cut = rest.indexOf(MEMORY_SUFFIX)
  return (cut < 0 ? rest : rest.slice(0, cut)) || null
}

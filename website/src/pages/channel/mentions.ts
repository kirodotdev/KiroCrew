/** The fields of a room member that a post's `@role` text is resolved against. */
export interface MentionAgent {
  id: string
  role: string
  departed?: boolean
}

// A role ends at the text's end or at a character that is not ASCII `\w` (a
// space, most punctuation, a CJK character). MentionInput's pick inserts `@<role> `,
// so a picked role is always followed by one.
const WORD = /\w/

/**
 * Ids of the live members `text` names, in roster order. Each `@` names the
 * live members holding the longest role (a departed member's role included)
 * that starts right after it and ends at the text's end or a non-word
 * character, compared case-insensitively, so `@developer` never names `dev`,
 * `@developers` names neither, and `@Writer Lead` names no one when only
 * `Writer` is still in the room. A departed member is never named, an empty
 * role never matches, and each role is named once however often it is typed.
 */
export function resolveMentions(text: string, agents: readonly MentionAgent[]): string[] {
  const lower = text.toLowerCase()
  const named = new Set<string>()
  for (let at = lower.indexOf('@'); at !== -1; at = lower.indexOf('@', at + 1)) {
    let best = ''
    for (const { role } of agents) {
      const r = role.toLowerCase()
      if (r.length > best.length && lower.startsWith(r, at + 1) && !WORD.test(lower.charAt(at + 1 + r.length))) best = r
    }
    if (best) named.add(best)
  }
  return agents.filter(a => !a.departed && named.has(a.role.toLowerCase())).map(a => a.id)
}

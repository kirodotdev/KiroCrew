/** The conductor's goal text, read for the conductor mode Board's Status view.
 *
 *  The conductor writes its goal as up to five labelled parts (Outcome, Done when,
 *  Plan, Parked, Changed: the `goal_plan` rule in `agent_parts/spec_prompts.py`),
 *  in free text: one part per line, bullets under a label, or all on one line.
 *  Nothing here is stored; every value is re-read from the goal on each render. */

/** The five part labels, as the goal-plan rule names them. */
export type GoalPartName = 'outcome' | 'done when' | 'plan' | 'parked' | 'changed'

/** A label starts a part when it opens the text or follows a space, a line break
 *  or a sentence end, with optional bullet marks before it, and a colon after it. */
const PART_RE = /(^|[\s.;。])[-*•\s]*\b(outcome|done when|plan|parked|changed)\s*:/gi

/** A work-ledger item id, as `work_ledger_store.mint_item_id` mints it. */
const ITEM_ID_RE = /\bit_[0-9a-f]{8}\b/g

/** A part that says there is nothing in it. */
const EMPTY_PART_RE = /^(?:none|nothing|n\/a|-|—)?[.。]?$/i

/** The text of the goal's *name* part: from after its label to the next part's
 *  label or the end, trimmed. `''` when the goal has no such part. */
export function goalPart(raw: string, name: GoalPartName): string {
  const text = raw || ''
  const marks = [...text.matchAll(PART_RE)].map(m => ({
    name: m[2].toLowerCase().replace(/\s+/g, ' ') as GoalPartName,
    start: (m.index ?? 0) + m[1].length,
    body: (m.index ?? 0) + m[0].length,
  }))
  const i = marks.findIndex(m => m.name === name)
  if (i < 0) return ''
  const end = i + 1 < marks.length ? marks[i + 1].start : text.length
  return text.slice(marks[i].body, end).trim()
}

/** A part's entries, in the order written: one per bulleted or numbered line,
 *  else one per inline number ("1) a 2) b", "(1) a (2) b"), else one per ";",
 *  else the whole part. A line that carries no bullet continues the entry above
 *  it when other lines do. A part that says "none" has no entries. */
export function partEntries(part: string): string[] {
  const text = (part || '').trim()
  if (EMPTY_PART_RE.test(text)) return []
  const tidy = (s: string) => s.replace(/\s+/g, ' ').replace(/[;；]\s*$/, '').trim()
  const BULLET = /^\s*(?:[-*•]|\(?\d+[.)]|\(\d+\))\s+/
  const lines = text.split(/\r?\n/).filter(l => l.trim())
  if (lines.length > 1) {
    const bulleted = lines.some(l => BULLET.test(l))
    const out: string[] = []
    for (const line of lines) {
      if (!bulleted || BULLET.test(line) || out.length === 0) out.push(line.replace(BULLET, ''))
      else out[out.length - 1] += ` ${line.trim()}`
    }
    return out.map(tidy).filter(e => e && !EMPTY_PART_RE.test(e))
  }
  const one = tidy(text.replace(/^\s*[-*•]\s+/, ''))
  if (EMPTY_PART_RE.test(one)) return []
  // Inline numbers only when the part opens with one, so "under 1. Then" is not a list.
  if (/^(?:\(\d+\)|\d+[.)])\s+/.test(one)) return one.split(/(?:^|\s)(?:\(\d+\)|\d+[.)])\s+/).map(tidy).filter(Boolean)
  // The part's closing period belongs to the list, not to its last entry.
  const parts = one.split(/[;；]\s*/).map(tidy).filter(Boolean)
  return parts.length > 1 ? parts.map(e => e.replace(/[.。]$/, '')) : [one]
}

/** The Plan's steps that are still to come: every step except one whose item ids
 *  are all already on the board (Milestones shows that work). A step that names
 *  no item id, or names one the board does not hold, stays. */
export function upcomingPlanSteps(raw: string, boardItemIds: readonly string[]): string[] {
  const onBoard = new Set(boardItemIds)
  return partEntries(goalPart(raw, 'plan')).filter(step => {
    const ids = step.match(ITEM_ID_RE) ?? []
    return ids.length === 0 || !ids.every(id => onBoard.has(id))
  })
}

/** The Parked part's entries: findings the conductor set aside, which only the
 *  person moves into the goal. */
export function parkedEntries(raw: string): string[] {
  return partEntries(goalPart(raw, 'parked'))
}

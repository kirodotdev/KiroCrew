/**
 * The row's order. The gateway lists the cards in the order they were opened; the row shows them so,
 * or the newest first (`traySettings.newCards`).
 *
 * While a card is open the row keeps the order it has: a card that comes then goes to the row's far
 * end, so nothing moves under the card being read, and takes its own place once no card is open.
 */
import type { DecisionCard } from '../../api/decisionCards'
import type { NewCardEnd } from './traySettings'

/** The two lists as one, by when each card was asked. Each keeps its own order. */
export function byTime(asking: readonly DecisionCard[], commands: readonly DecisionCard[]): readonly DecisionCard[] {
  if (!commands.length) return asking
  const at = (c: DecisionCard) => Date.parse(c.created_at ?? '') || 0
  const out: DecisionCard[] = []
  let i = 0
  for (const c of [...commands].sort((a, b) => at(a) - at(b))) {
    while (i < asking.length && at(asking[i]) <= at(c)) out.push(asking[i++])
    out.push(c)
  }
  return [...out, ...asking.slice(i)]
}

/** The commands of one reply are run in its order, so they keep it: `run:<chat>:<time>:<n>` less its *n*. */
const replyOf = (c: DecisionCard) => (c.card_id.startsWith('run:') ? c.card_id.slice(0, c.card_id.lastIndexOf(':')) : c.card_id)
function newestFirst(cards: readonly DecisionCard[]): readonly DecisionCard[] {
  const out: DecisionCard[][] = []
  for (const c of cards) {
    if (out.length && replyOf(out[0][0]) === replyOf(c)) out[0].push(c)
    else out.unshift([c])
  }
  return out.flat()
}

/** *cards* in the row's order; *held* is the order to keep (card ids), while a card is open. */
export function orderCards(cards: readonly DecisionCard[], end: NewCardEnd, held: readonly string[] | null): readonly DecisionCard[] {
  const now = end === 'first' ? newestFirst(cards) : cards
  if (!held?.length) return now
  const at = new Map(held.map((id, i) => [id, i]))
  return [...now].sort((a, b) => (at.get(a.card_id) ?? Infinity) - (at.get(b.card_id) ?? Infinity) || 0)
}

/**
 * The row: *cards* in its order, with each card on its way out (*leaving*) still where it stands in *was*, the row
 * drawn before (card ids): after the card before it there. The place it had when it began to leave (*at*) counts
 * only for a card not in *was*: once another card has gone, that number is a place too far.
 */
export function rowOf(cards: readonly DecisionCard[], leaving: readonly { card: DecisionCard; at: number }[], was: readonly string[]): DecisionCard[] {
  const out = [...cards], place = (id: string) => out.findIndex(c => c.card_id === id)
  const stood = leaving.map(l => ({ ...l, i: was.indexOf(l.card.card_id) })).sort((a, b) => (a.i < 0 || b.i < 0 ? a.at - b.at : a.i - b.i))
  for (const { card, at, i } of stood) {
    if (place(card.card_id) >= 0) continue
    const before = was.slice(0, Math.max(0, i)).reverse().find(id => place(id) >= 0)
    out.splice(i < 0 ? Math.min(at, out.length) : before === undefined ? 0 : place(before) + 1, 0, card)
  }
  return out
}

/**
 * The row's order. The gateway lists the cards in the order they were opened; the row shows them so,
 * or the newest first (`traySettings.newCards`).
 *
 * While a card is open the row keeps the order it has: a card that comes then goes to the row's far
 * end, so nothing moves under the card being read, and takes its own place once no card is open.
 */
import type { DecisionCard } from '../../api/decisionCards'
import type { NewCardEnd } from './traySettings'

/** *cards* in the row's order; *held* is the order to keep (card ids), while a card is open. */
export function orderCards(cards: readonly DecisionCard[], end: NewCardEnd, held: readonly string[] | null): readonly DecisionCard[] {
  const now = end === 'first' ? [...cards].reverse() : cards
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

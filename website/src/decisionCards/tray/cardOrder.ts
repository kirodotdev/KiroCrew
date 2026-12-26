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

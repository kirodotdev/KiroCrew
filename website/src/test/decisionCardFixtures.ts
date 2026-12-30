/** The cards the tray's tests stand on. */
import type { DecisionCard } from '../api/decisionCards'

export const SLOT = 'member-ada'

export function card(over: Partial<DecisionCard> = {}): DecisionCard {
  return {
    card_id: 'a'.repeat(32),
    open_id: 'open-1',
    slot: SLOT,
    owner_kind: 'bot',
    owner_name: 'ada',
    kind: 'choose',
    title: 'Which page?',
    subtitle: 'Both pass the tests.',
    answers: [
      { id: 'a', label: 'Use A', send: 'Go with A' },
      { id: 'b', label: 'Use B', send: 'Go with B', recommended: true },
      // Three answers: they are picked first, then sent (`CardActions.test.tsx` has a card with two).
      { id: 'c', label: 'Use C', send: 'Go with C' },
    ],
    ...over,
  }
}

export const second = (over: Partial<DecisionCard> = {}) =>
  card({ card_id: 'c'.repeat(32), title: 'Second card', answers: [{ id: 'x', label: 'Go', send: 'Go' }], ...over })

/** A list body as the gateway sends it, at version *seq* of run 1. */
export function body(cards: DecisionCard[], seq: number) {
  return { epoch: 1, seq, cards }
}

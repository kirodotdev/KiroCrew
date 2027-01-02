import { expect, it } from 'vitest'
import type { DecisionCard } from '../../api/decisionCards'
import { byTime, orderCards } from './cardOrder'

const at = (card_id: string, created_at?: string) => ({ card_id, created_at }) as DecisionCard
const ids = (cards: readonly DecisionCard[]) => cards.map(c => c.card_id)

it('puts questions and commands in one order, by when each was asked', () => {
  const asking = [at('q1', '2027-01-01T10:00:00Z'), at('q2', '2027-01-01T10:02:00+00:00')]
  const commands = [at('c2', '2027-01-01T10:03:00Z'), at('c1', '2027-01-01T10:01:00Z')]
  expect(ids(orderCards(byTime(asking, commands), 'last', null))).toEqual(['q1', 'c1', 'q2', 'c2'])
  expect(ids(orderCards(byTime(asking, commands), 'first', null))).toEqual(['c2', 'q2', 'c1', 'q1'])
  expect(ids(byTime([at('q', '2027-01-01T10:00:00Z')], [at('c', '2027-01-01T10:00:00Z')]))).toEqual(['q', 'c'])
  expect(byTime(asking, [])).toBe(asking)
})

it('keeps the commands of one reply in its order, also with the newest first', () => {
  const t = '2027-01-01T10:00:00Z', cards = [at('q1'), at(`run:a:${t}:0`, t), at(`run:a:${t}:1`, t), at(`run:b:${t}:0`, t), at('q2')]
  expect(ids(orderCards(cards, 'first', null))).toEqual(['q2', `run:b:${t}:0`, `run:a:${t}:0`, `run:a:${t}:1`, 'q1'])
})

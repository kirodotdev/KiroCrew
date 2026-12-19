import { describe, it, expect } from 'vitest'
import { applyDecisionCards, type DecisionCard, type DecisionCardList, type DecisionCardsUpdate } from './decisionCards'

// Every update of the held list, in every order of every pair: the gateway's newest list
// wins, a press's own edit holds only on the version it edited, and a refused press puts
// its card back only on that same version.

function card(id: string): DecisionCard {
  return { card_id: id.repeat(32), slot: 'member-ada', owner_kind: 'bot', owner_name: 'Ada', kind: 'go', title: id, answers: [{ id: 'y', label: 'Yes', send: 'Yes' }] }
}
const A = card('a')
const B = card('b')
const C = card('c')
const START: DecisionCardList = { epoch: 1, seq: 5, cards: [A, B] }

/** The gateway lists a tab can be handed, each with its version. */
const LISTS: Record<string, DecisionCardList> = {
  'a read older than the held list': { epoch: 1, seq: 4, cards: [A] },
  'a newer frame that still lists A': { epoch: 1, seq: 6, cards: [A, C] },
  'a newer frame without A': { epoch: 1, seq: 7, cards: [C] },
  'a list from a restarted gateway': { epoch: 2, seq: 1, cards: [B] },
  'a list from a gateway restarted under a clock set back': { epoch: 0, seq: 1, cards: [C] },
}
const ANSWER = 'a press on A'
const ROLLBACK = 'A refused and put back'
type Step = string

function newer(a: DecisionCardList, b: DecisionCardList): boolean {
  // Another epoch is the gateway run this tab reaches now, earlier wall clock or not.
  return a.epoch !== b.epoch || a.seq > b.seq
}

/** Run *steps* through `applyDecisionCards`, as the hook hands them over. */
function run(steps: Step[]): DecisionCardList | undefined {
  let held: DecisionCardList | undefined = START
  let press: { at: number; from: { epoch: number; seq: number } } | undefined
  for (const step of steps) {
    let update: DecisionCardsUpdate
    if (step === ANSWER) {
      press = { at: held!.cards.findIndex(c => c.card_id === A.card_id), from: { epoch: held!.epoch, seq: held!.seq } }
      update = { take: A.card_id }
    } else if (step === ROLLBACK) {
      update = { putBack: A, at: press!.at, from: press!.from }
    } else {
      update = LISTS[step]
    }
    held = applyDecisionCards(held, update)
  }
  return held
}

/** The rule, written out on its own: what the held list must be after *steps*. */
function expected(steps: Step[]): DecisionCardList {
  let truth = START
  let pressFrom: DecisionCardList | undefined
  let pressAt = -1
  let putBack = false
  for (const step of steps) {
    if (step === ANSWER) {
      pressFrom = truth
      pressAt = truth.cards.findIndex(c => c.card_id === A.card_id)
    } else if (step === ROLLBACK) {
      putBack = true
    } else if (newer(LISTS[step], truth)) {
      truth = LISTS[step]
    }
  }
  // A newer gateway list since the press is the truth, whatever the press did.
  if (!pressFrom || truth !== pressFrom) return truth
  const cards = truth.cards.filter(c => c.card_id !== A.card_id)
  if (putBack && pressAt >= 0) cards.splice(pressAt, 0, A)
  return { ...truth, cards }
}

const EVENTS = [...Object.keys(LISTS), ANSWER]
const CASES: Step[][] = []
for (const x of EVENTS) for (const y of EVENTS) if (x !== y) CASES.push([x, y])
// A put-back follows its press; every other update comes before or after it.
for (const x of Object.keys(LISTS)) {
  CASES.push([ANSWER, x, ROLLBACK])
  CASES.push([ANSWER, ROLLBACK, x])
}

describe('applyDecisionCards', () => {
  it.each(CASES.map(steps => [steps.join(', then '), steps] as const))('%s', (_name, steps) => {
    const got = run([...steps])
    const want = expected([...steps])
    expect({ epoch: got?.epoch, seq: got?.seq, cards: got?.cards.map(c => c.title) })
      .toEqual({ epoch: want.epoch, seq: want.seq, cards: want.cards.map(c => c.title) })
  })

  it('walks every pair in both orders', () => {
    expect(CASES).toHaveLength(EVENTS.length * (EVENTS.length - 1) + 2 * Object.keys(LISTS).length)
  })
})

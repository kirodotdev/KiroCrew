import { describe, it, expect } from 'vitest'
import { applyDecisionCards, decisionCardPageQuery, sameQuestion, type DecisionCard, type DecisionCardList } from './decisionCards'

// Every update of the held list, in every order of every pair: the gateway's newest list
// wins, and an answered card leaves only the version it was taken from.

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
const ANSWER = 'A answered'
type Step = string

function newer(a: DecisionCardList, b: DecisionCardList): boolean {
  // Another epoch is the gateway run this tab reaches now, earlier wall clock or not.
  return a.epoch !== b.epoch || a.seq > b.seq
}

/** Run *steps* through `applyDecisionCards`, as the hook hands them over. */
function run(steps: Step[]): DecisionCardList | undefined {
  let held: DecisionCardList | undefined = START
  for (const step of steps) held = applyDecisionCards(held, step === ANSWER ? { take: A } : LISTS[step])
  return held
}

/** The rule, written out on its own: what the held list must be after *steps*. */
function expected(steps: Step[]): DecisionCardList {
  let truth = START
  let takenFrom: DecisionCardList | undefined
  for (const step of steps) {
    if (step === ANSWER) takenFrom = truth
    else if (newer(LISTS[step], truth)) truth = LISTS[step]
  }
  // A newer gateway list since the answer is the truth.
  return truth === takenFrom ? { ...truth, cards: truth.cards.filter(c => c.card_id !== A.card_id) } : truth
}

const EVENTS = [...Object.keys(LISTS), ANSWER]
const CASES: Step[][] = []
for (const x of EVENTS) for (const y of EVENTS) if (x !== y) CASES.push([x, y])

describe('applyDecisionCards', () => {
  it.each(CASES.map(steps => [steps.join(', then '), steps] as const))('%s', (_name, steps) => {
    const got = run([...steps])
    const want = expected([...steps])
    expect({ epoch: got?.epoch, seq: got?.seq, cards: got?.cards.map(c => c.title) })
      .toEqual({ epoch: want.epoch, seq: want.seq, cards: want.cards.map(c => c.title) })
  })

  it('walks every pair in both orders', () => {
    expect(CASES).toHaveLength(EVENTS.length * (EVENTS.length - 1))
  })
})

describe('sameQuestion', () => {
  const at = { ...A, open_id: 'o1', created_at: '2030-01-01T00:00:00Z' }
  it.each([
    ['a card back after its answer did not go through', { ...at, open_id: 'o2' }, true],
    ['a card the Bot opened anew', { ...at, open_id: 'o2', created_at: '2030-01-01T00:05:00Z' }, false],
    ['another card of the same moment', { ...at, card_id: B.card_id }, false],
    ['another open with no time to tell by', { ...at, open_id: 'o2', created_at: undefined }, false],
  ])('%s: %#', (_name, other, same) => {
    expect(sameQuestion(at, other)).toBe(same)
  })
})

describe('a card\'s page', () => {
  it('is read once for a question, and again for one the Bot opened anew', () => {
    const at = { ...A, open_id: 'o1', created_at: '2030-01-01T00:00:00Z' }
    const key = (over: Partial<DecisionCard>) => decisionCardPageQuery({ ...at, ...over }).queryKey
    expect(key({ open_id: 'o2' })).toEqual(key({}))
    expect(key({ open_id: 'o2', created_at: '2030-01-01T00:05:00Z' })).not.toEqual(key({}))
    expect(key({ open_id: 'o2', created_at: undefined })).not.toEqual(key({ created_at: undefined }))
  })
})

describe('an answer to a card the Bot has since reopened', () => {
  it('takes only the open that was answered, so the reopened card stays', () => {
    const old = { ...A, open_id: 'o1' }
    const reopened = { ...A, open_id: 'o2' }
    const held: DecisionCardList = { epoch: 1, seq: 6, cards: [reopened, B] }
    expect(applyDecisionCards(held, { take: old })?.cards).toEqual([reopened, B])
    expect(applyDecisionCards(held, { take: reopened })?.cards).toEqual([B])
  })
})

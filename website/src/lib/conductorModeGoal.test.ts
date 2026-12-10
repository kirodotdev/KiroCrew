import { describe, expect, it } from 'vitest'
import { goalPart, parkedEntries, partEntries, upcomingPlanSteps } from './conductorModeGoal'

const MULTILINE = [
  'Outcome: the exporter writes one CSV per board.',
  'Done when: every board exports; CI is green.',
  'Plan:',
  '- it_0000000a write the exporter',
  '- it_0000000b add the fixture boards',
  '- review the CSV columns with the owner',
  'Parked:',
  '- a JSON export (asked in round 1)',
  'Changed:',
  '- 2026-12-01T10:00Z: split the fixtures out',
].join('\n')

describe('goalPart', () => {
  it('reads one part up to the next label, multiline', () => {
    expect(goalPart(MULTILINE, 'outcome')).toBe('the exporter writes one CSV per board.')
    expect(goalPart(MULTILINE, 'parked')).toBe('- a JSON export (asked in round 1)')
  })

  it('reads parts written on one line', () => {
    const one = 'Outcome: faster replies. Done when: p95 under 0.63 s. Plan: profile; cache the prompt. Parked: none. Changed: 10:20 first plan'
    expect(goalPart(one, 'plan')).toBe('profile; cache the prompt.')
    expect(goalPart(one, 'parked')).toBe('none.')
    expect(goalPart(one, 'done when')).toBe('p95 under 0.63 s.')
  })

  it('is empty for a part the goal does not have, and for no goal', () => {
    expect(goalPart('Outcome: x. Done when: y.', 'plan')).toBe('')
    expect(goalPart('', 'plan')).toBe('')
  })

  it('needs a colon: the word alone in prose is not a label', () => {
    expect(goalPart('Outcome: follow the plan as written. Plan: step one', 'plan')).toBe('step one')
  })
})

describe('partEntries', () => {
  it('one entry per bulleted or numbered line, continuation lines joined', () => {
    expect(partEntries('- first\n- second\n  still second\n* third')).toEqual(['first', 'second still second', 'third'])
    expect(partEntries('1. first\n2) second\n(3) third')).toEqual(['first', 'second', 'third'])
  })

  it('lines with no bullets are one entry each', () => {
    expect(partEntries('first\nsecond')).toEqual(['first', 'second'])
  })

  it('inline numbers only when the part opens with one', () => {
    expect(partEntries('1) profile 2) cache 3) ship')).toEqual(['profile', 'cache', 'ship'])
    expect(partEntries('(1) profile (2) cache')).toEqual(['profile', 'cache'])
    expect(partEntries('get it under 1. Then ship')).toEqual(['get it under 1. Then ship'])
  })

  it('splits on ";" when there is no list, else keeps the whole part', () => {
    expect(partEntries('profile; cache the prompt.')).toEqual(['profile', 'cache the prompt'])
    expect(partEntries('profile the reply path.')).toEqual(['profile the reply path.'])
  })

  it('a part that says none has no entries', () => {
    for (const none of ['', 'none', 'None.', 'nothing', 'n/a', '-', '- none']) expect(partEntries(none)).toEqual([])
  })
})

describe('upcomingPlanSteps', () => {
  it('drops a step whose item ids are all on the board, keeps the rest', () => {
    expect(upcomingPlanSteps(MULTILINE, ['it_0000000a'])).toEqual(['it_0000000b add the fixture boards', 'review the CSV columns with the owner'])
    expect(upcomingPlanSteps(MULTILINE, ['it_0000000a', 'it_0000000b'])).toEqual(['review the CSV columns with the owner'])
  })

  it('keeps a step that also names an item the board does not hold', () => {
    const goal = 'Plan:\n- it_0000000a then it_0000000c merge'
    expect(upcomingPlanSteps(goal, ['it_0000000a'])).toEqual(['it_0000000a then it_0000000c merge'])
  })

  it('matches whole ids only', () => {
    const goal = 'Plan:\n- xit_0000000a and it_0000000ab'
    expect(upcomingPlanSteps(goal, ['it_0000000a'])).toHaveLength(1)
  })

  it('no Plan part, no steps', () => {
    expect(upcomingPlanSteps('Outcome: x.', [])).toEqual([])
  })
})

describe('parkedEntries', () => {
  it('reads the Parked part as entries', () => {
    expect(parkedEntries(MULTILINE)).toEqual(['a JSON export (asked in round 1)'])
    expect(parkedEntries('Plan: a. Parked: none. Changed: 10:00 x')).toEqual([])
  })
})

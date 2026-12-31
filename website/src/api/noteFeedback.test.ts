/**
 * The shape checks behind "Learn when to ping from my answers": stored notes
 * and the rules read are untrusted, so a malformed field reads as absent and a
 * malformed rule row is dropped, never rendered.
 */
import { describe, expect, it, vi } from 'vitest'

vi.mock('./client', () => ({ api: {} }))

import { noteFeedback, noteLearnBot, noteLearnedRule, noteLearnedRuleId, parseBotRules, ruleMadeBy, ruleThatShaped } from './noteFeedback'
import type { Notification } from '../types'

const note = (over: Partial<Notification> & Record<string, unknown>): Notification =>
  ({ kind: 'agent', title: 'T', body: 'B', ts: 'n2', source: 'system', channel: 'system.monitor', ...over }) as Notification

const RULE_ID = 'a'.repeat(32)
const OTHER_RULE_ID = 'c'.repeat(32)
const rule = { id: RULE_ID, bot: 'helper', name: 'Helper', source: 'system.monitor', rule: 'digest', since: '2026-12-16T00:00:00Z', from: ['n1', 'n2'] }

describe('note field shape checks', () => {
  it('reads each gateway field only in its own shape', () => {
    expect(noteLearnBot(note({ learn_bot: 'helper' }))).toBe('helper')
    expect(noteLearnBot(note({ learn_bot: 'helper', source: 'app:weather' }))).toBeNull()
    expect(noteLearnBot(note({ learn_bot: '' }))).toBeNull()
    expect(noteLearnBot(note({ learn_bot: 7 as unknown as string }))).toBeNull()
    expect(noteFeedback(note({ feedback: 'later' }))).toBe('later')
    expect(noteFeedback(note({ feedback: 'maybe' as unknown as 'later' }))).toBeNull()
    expect(noteLearnedRule(note({ learned_rule: 'silent' }))).toBe('silent')
    expect(noteLearnedRule(note({ learned_rule: 'loud' as unknown as 'now' }))).toBeNull()
    expect(noteLearnedRuleId(note({ learned_rule_id: RULE_ID }))).toBe(RULE_ID)
    expect(noteLearnedRuleId(note({ learned_rule_id: '' }))).toBeNull()
  })
})

describe('parseBotRules', () => {
  it('keeps well-formed rows and drops the rest', () => {
    const rows = parseBotRules({ rules: [
      rule,
      { ...rule, bot: '' },
      { ...rule, source: 3 },
      { ...rule, rule: 'loud' },
      null,
      { bot: 'gone', source: 'system.member', rule: 'now', from: ['a', 4] },
      { id: OTHER_RULE_ID, bot: 'gone', source: 'system.member', rule: 'now', from: ['a', 4] },
    ] })
    expect(rows).toEqual([
      rule,
      { id: OTHER_RULE_ID, bot: 'gone', name: '', source: 'system.member', rule: 'now', since: '', from: ['a'] },
    ])
  })

  it('reads an answer with no rule list as no rules', () => {
    expect(parseBotRules({})).toEqual([])
    expect(parseBotRules(null)).toEqual([])
    expect(parseBotRules({ rules: 'x' })).toEqual([])
  })
})

describe('matching a note to its rule', () => {
  const [parsed] = parseBotRules({ rules: [rule] })

  it('names the rule on the note its last answer was given on, for its own Bot and channel', () => {
    expect(ruleMadeBy([parsed], note({ learn_bot: 'helper' }))).toEqual(parsed)
    expect(ruleMadeBy([parsed], note({ learn_bot: 'helper', ts: 'n1' }))).toBeNull()
    expect(ruleMadeBy([parsed], note({ learn_bot: 'other' }))).toBeNull()
    expect(ruleMadeBy([parsed], note({ learn_bot: 'helper', channel: 'system.member' }))).toBeNull()
  })

  it('names the rule that shaped a note only while it is still that rule instance', () => {
    expect(ruleThatShaped([parsed], note({ learn_bot: 'helper', learned_rule: 'digest', learned_rule_id: RULE_ID, ts: 'n9' }))).toEqual(parsed)
    expect(ruleThatShaped([parsed], note({ learn_bot: 'helper', learned_rule: 'now', learned_rule_id: RULE_ID, ts: 'n9' }))).toEqual(parsed)
  })

  it('matches a private system note by rule id and channel only', () => {
    const shaped = { learned_rule: 'digest', learned_rule_id: RULE_ID, restricted: true } as const
    expect(ruleThatShaped([parsed], note(shaped))).toEqual(parsed)
    expect(ruleThatShaped([parsed], note({ ...shaped, source: 'app:weather' }))).toBeNull()
    expect(ruleThatShaped([parsed], note({ ...shaped, learned_rule_id: OTHER_RULE_ID }))).toBeNull()
    expect(ruleThatShaped([parsed], note({ ...shaped, channel: 'system.member' }))).toBeNull()
  })
})

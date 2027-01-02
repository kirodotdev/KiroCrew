// The one rule both room composers resolve a post's `@role` text with: each `@`
// names the live members holding the longest role that starts right after it
// and ends at the text's end or a non-word character.
import { describe, it, expect } from 'vitest'
import { resolveMentions, type MentionAgent } from './mentions'

const DEVS: MentionAgent[] = [{ id: 'd1', role: 'dev' }, { id: 'd2', role: 'developer' }]
const WRITERS: MentionAgent[] = [{ id: 'w1', role: 'Writer' }, { id: 'w2', role: 'Writer Lead' }]
const CODERS: MentionAgent[] = [{ id: 'c1', role: 'code' }, { id: 'c2', role: 'code-reviewer' }]
const DEVELOPER_LEFT: MentionAgent[] = [{ id: 'd1', role: 'dev' }, { id: 'd2', role: 'developer', departed: true }]
const REVIEWER_LEFT: MentionAgent[] = [{ id: 'w1', role: 'Writer' }, { id: 'r1', role: 'Reviewer', departed: true }]
const WRITER_LEAD_LEFT: MentionAgent[] = [{ id: 'w1', role: 'Writer' }, { id: 'w2', role: 'Writer Lead', departed: true }]
const DEV_SEAT_LEFT: MentionAgent[] = [{ id: 'd0', role: 'dev', departed: true }, { id: 'd1', role: 'dev' }]
const TWO_DEVS: MentionAgent[] = [{ id: 'd1', role: 'dev' }, { id: 'd3', role: 'dev' }]
const CJK: MentionAgent[] = [{ id: 'k1', role: '开发' }]
const NO_ROLE: MentionAgent[] = [{ id: 'e1', role: '' }, { id: 'd1', role: 'dev' }]

describe('resolveMentions', () => {
  it.each<[string, MentionAgent[], string, string[]]>([
    ['@developer names developer, not dev', DEVS, '@developer hi', ['d2']],
    ['@dev names dev', DEVS, '@dev hi', ['d1']],
    ['a comma ends a role', DEVS, '@dev, hi', ['d1']],
    ['the end of the text ends a role', DEVS, 'hi @dev', ['d1']],
    ['a full stop ends a role', DEVS, '@developer.', ['d2']],
    ['a question mark ends a role', DEVS, '@developer?', ['d2']],
    ['case does not matter', DEVS, '@DEVELOPER hi', ['d2']],
    ['a word that runs on names no one', DEVS, '@developers', []],
    ['a role with a space wins over its first word', WRITERS, '@Writer Lead please', ['w2']],
    ['the first word alone names its own role', WRITERS, '@Writer please', ['w1']],
    ['each @ names its own role', WRITERS, '@Writer, @Writer Lead', ['w1', 'w2']],
    ['ids come in roster order, not text order', WRITERS, '@Writer Lead, then @Writer', ['w1', 'w2']],
    ['a hyphenated role wins over its first part', CODERS, '@code-reviewer', ['c2']],
    ['a departed member is never named, and its role does not fall back to a shorter one', DEVELOPER_LEFT, '@developer hi', []],
    ['naming only a departed member names no one', REVIEWER_LEFT, '@Reviewer, still there?', []],
    ['a departed member\'s longer role takes the match, so its live prefix is not named', WRITER_LEAD_LEFT, '@Writer Lead please', []],
    ['the live prefix alone is still named beside a departed longer role', WRITER_LEAD_LEFT, '@Writer please', ['w1']],
    ['a live member sharing a departed member\'s role is named, the departed one not', DEV_SEAT_LEFT, '@dev hi', ['d1']],
    ['a role typed twice is named once', DEVS, '@dev, then again @dev', ['d1']],
    ['every live seat holding the role is named', TWO_DEVS, '@dev', ['d1', 'd3']],
    ['an @ inside a word still starts a role', DEVS, 'a@dev.io', ['d1']],
    ['a CJK character ends a role', CJK, '@开发请看', ['k1']],
    ['an empty role never matches', NO_ROLE, '@ hi', []],
    ['text with no @ names no one', DEVS, 'hi', []],
  ])('%s', (_name, agents, text, ids) => {
    expect(resolveMentions(text, agents)).toEqual(ids)
  })
})

import { describe, it, expect } from 'vitest'

import { propsEqualExceptRoster, rosterUnchangedFor } from './sessionRoster'

const A = 'chat-7-1790000000'
const B = 'chat-12-1790000100'
const roster = (entries: [string, string][]) => new Map(entries)

describe('rosterUnchangedFor', () => {
  const before = roster([[A, 'Alpha'], [B, 'Beta']])

  it('treats the same map, and an equal rebuild, as unchanged', () => {
    expect(rosterUnchangedFor(before, before, ['anything'])).toBe(true)
    expect(rosterUnchangedFor(before, roster([[A, 'Alpha'], [B, 'Beta']]), [`see ${A}`])).toBe(true)
  })

  it('keeps absent apart from present', () => {
    expect(rosterUnchangedFor(undefined, before, ['text'])).toBe(false)
    expect(rosterUnchangedFor(before, undefined, ['text'])).toBe(false)
    expect(rosterUnchangedFor(undefined, undefined, ['text'])).toBe(true)
  })

  it('ignores a retitle the text does not name', () => {
    const after = roster([[A, 'Alpha'], [B, 'Beta renamed']])
    expect(rosterUnchangedFor(before, after, ['Ran the tests, all green.'])).toBe(true)
    expect(rosterUnchangedFor(before, after, [`Asked ${A} for help.`])).toBe(true)
  })

  it('counts a retitle the text names by full key, short name or dashboard key', () => {
    const after = roster([[A, 'Alpha'], [B, 'Beta renamed']])
    expect(rosterUnchangedFor(before, after, [`see \`${B}\``])).toBe(false)
    expect(rosterUnchangedFor(before, after, ['see `chat-12`'])).toBe(false)
    expect(rosterUnchangedFor(before, after, [`[it](/chat?sid=dashboard_${B})`])).toBe(false)
  })

  it('counts an added or removed session the text names', () => {
    const added = roster([[A, 'Alpha'], [B, 'Beta'], ['chat-30-1790000200', 'New']])
    expect(rosterUnchangedFor(before, added, ['ask chat-30'])).toBe(false)
    expect(rosterUnchangedFor(before, added, ['nothing here'])).toBe(true)
    const removed = roster([[B, 'Beta']])
    expect(rosterUnchangedFor(before, removed, ['chat-7 is done'])).toBe(false)
  })

  it('matches a key of another shape only by the whole key', () => {
    const cron = '_nightly-report-1790000300'
    const prev = roster([[cron, 'Nightly']])
    const next = roster([[cron, 'Nightly v2']])
    expect(rosterUnchangedFor(prev, next, ['the nightly report ran'])).toBe(true)
    expect(rosterUnchangedFor(prev, next, [`\`${cron}\``])).toBe(false)
  })

  it('counts text that could spell a key in escaped form as changed', () => {
    const after = roster([[A, 'Alpha'], [B, 'Beta renamed']])
    expect(rosterUnchangedFor(before, after, ['[x](/chat?sid=%63hat-12)'])).toBe(false)
    expect(rosterUnchangedFor(before, after, ['chat&hyphen;12'])).toBe(false)
    expect(rosterUnchangedFor(before, after, ['chat\\-12'])).toBe(false)
  })

  it('checks every text it is given', () => {
    const after = roster([[A, 'Alpha'], [B, 'Beta renamed']])
    expect(rosterUnchangedFor(before, after, ['plain', undefined, 'variant names chat-12'])).toBe(false)
  })
})

describe('propsEqualExceptRoster', () => {
  const sessions = roster([[A, 'Alpha']])

  it('compares every other prop shallowly', () => {
    const onOpen = () => {}
    expect(propsEqualExceptRoster({ content: 'x', onOpen, sessions }, { content: 'x', onOpen, sessions: roster([[A, 'Alpha 2']]) }, ['x'])).toBe(true)
    expect(propsEqualExceptRoster({ content: 'x', onOpen, sessions }, { content: 'x', onOpen: () => {}, sessions }, ['x'])).toBe(false)
    expect(propsEqualExceptRoster({ content: 'x', sessions } as { content: string; sessions?: Map<string, string>; extra?: number }, { content: 'x', sessions, extra: 1 }, ['x'])).toBe(false)
  })

  it('re-renders when the text names the changed session', () => {
    expect(propsEqualExceptRoster({ content: 'chat-7', sessions }, { content: 'chat-7', sessions: roster([[A, 'Alpha 2']]) }, ['chat-7'])).toBe(false)
  })
})

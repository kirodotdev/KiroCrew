import { afterEach, describe, expect, it } from 'vitest'

import { nextPromptAboveRead, notePromptAbove, patchPromptAbove, promptAboveFor, resetPromptAboveForTests } from '../api/promptAbove'

const prompt = (content: string) => ({ role: 'user', content, cls: 'msg msg-u', ts: '2026-11-20T09:01:00+00:00' })

afterEach(() => resetPromptAboveForTests())

describe('api/promptAbove: the newest prompt above each page read', () => {
  it('answers for the exact page start the read named', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: prompt('the ask') } }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 120)?.message.content).toBe('the ask')
    // Another start is another page: rows between the two may hold a prompt.
    expect(promptAboveFor('s1', 140)).toBeNull()
    expect(promptAboveFor('s2', 120)).toBeNull()
  })

  it('keeps each page start, so a kept older cursor still has its answer after a newer read', () => {
    notePromptAbove('s1', { next_before: 20, prompt_above: { index: 3, message: prompt('older ask') } }, nextPromptAboveRead())
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 40, message: prompt('newer ask') } }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 20)?.message.content).toBe('older ask')
    expect(promptAboveFor('s1', 120)?.message.content).toBe('newer ask')
  })

  it('records "none" from a read that found nothing, replacing an older answer', () => {
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: prompt('gone after a rewind') } }, nextPromptAboveRead())
    notePromptAbove('s1', { next_before: 50, prompt_above: null }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 50)).toBeNull()
  })

  it('ignores a read that did not ask, and a malformed or impossible answer', () => {
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: prompt('kept') } }, nextPromptAboveRead())
    notePromptAbove('s1', { next_before: 50 }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 50)?.message.content).toBe('kept')
    notePromptAbove('s2', { next_before: 50, prompt_above: { index: 50, message: prompt('not above') } }, nextPromptAboveRead())
    notePromptAbove('s3', { next_before: 50, prompt_above: { index: 3, message: { role: 'assistant', content: 'x' } } }, nextPromptAboveRead())
    expect(promptAboveFor('s2', 50)).toBeNull()
    expect(promptAboveFor('s3', 50)).toBeNull()
    expect(promptAboveFor('s1', 0)).toBeNull()
  })

  it('keeps an entry a reader keeps using while other slots and pages are recorded', () => {
    notePromptAbove('shown', { next_before: 50, prompt_above: { index: 3, message: prompt('shown ask') } }, nextPromptAboveRead())
    for (let i = 0; i < 40; i++) {
      // A mounted reader looks its entry up again on every record (useSyncExternalStore).
      expect(promptAboveFor('shown', 50)?.message.content).toBe('shown ask')
      notePromptAbove(`other-${i}`, { next_before: 50, prompt_above: { index: 3, message: prompt('other') } }, nextPromptAboveRead())
      notePromptAbove('shown', { next_before: 100 + i, prompt_above: null }, nextPromptAboveRead())
    }
    expect(promptAboveFor('shown', 50)?.message.content).toBe('shown ask')
    // An entry nobody reads is evicted in time.
    expect(promptAboveFor('other-0', 50)).toBeNull()
  })

  it('keeps the newest page of a slot however many older ones a reader goes through', () => {
    for (const start of [3000, ...Array.from({ length: 40 }, (_, i) => 2000 - i * 100)].filter(n => n > 0)) {
      notePromptAbove('s1', { next_before: start, prompt_above: { index: start - 1, message: prompt(`above ${start}`) } }, nextPromptAboveRead())
    }
    expect(promptAboveFor('s1', 3000)?.message.content).toBe('above 3000')
    expect(promptAboveFor('s1', 2000)).toBeNull()
  })

  it('a read that started earlier and answers later does not replace a newer answer', () => {
    const older = nextPromptAboveRead()
    const newer = nextPromptAboveRead()
    notePromptAbove('s1', { next_before: 50, prompt_above: null }, newer)
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: prompt('stale ask') } }, older)
    expect(promptAboveFor('s1', 50)).toBeNull()
  })

  it('a live row patch reaches the recorded prompt, by mid', () => {
    const asked = { ...prompt('a steer'), meta: { mid: 'm-steer', steer: true } }
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: asked } }, nextPromptAboveRead())
    patchPromptAbove('s1', { mid: 'm-other', meta: { steerState: 'retracted' } })
    expect(promptAboveFor('s1', 50)?.message.meta?.steerState).toBeUndefined()
    patchPromptAbove('s1', { mid: 'm-steer', ts: asked.ts, meta: { steerState: 'retracted' } })
    expect(promptAboveFor('s1', 50)?.message.meta).toMatchObject({ mid: 'm-steer', steer: true, steerState: 'retracted' })
  })

  it('an answer whose read started before a live patch lands with the patch applied', () => {
    const asked = { ...prompt('a steer'), meta: { mid: 'm-steer', steer: true } }
    const started = nextPromptAboveRead()
    // The steer is taken back while the read is on the wire, before any entry exists.
    patchPromptAbove('s1', { mid: 'm-steer', meta: { steerState: 'retracted' } })
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: asked } }, started)
    expect(promptAboveFor('s1', 50)?.message.meta?.steerState).toBe('retracted')
    // A read that starts after the patch already carries the server's own state.
    notePromptAbove('s1', { next_before: 50, prompt_above: null }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 50)).toBeNull()
  })

  it('returns the same object for the same answer, so a reader does not re-render', () => {
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: prompt('same') } }, nextPromptAboveRead())
    const first = promptAboveFor('s1', 50)
    notePromptAbove('s1', { next_before: 50, prompt_above: { index: 3, message: prompt('same') } }, nextPromptAboveRead())
    expect(promptAboveFor('s1', 50)).toBe(first)
  })
})

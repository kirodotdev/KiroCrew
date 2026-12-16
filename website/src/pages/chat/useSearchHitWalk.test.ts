/** "Show in chat" on a bot's chat pane (`useSearchHitWalk`): land a held hit,
 *  page older history in until it arrives, and say when it never does. */
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ChatMessage } from '../../types'
import { holdsSearchHit, useSearchHitWalk, type SearchHitWalkOptions } from './useSearchHitWalk'

const row = (ts: string, mid?: string) => ({ role: 'assistant', content: ts, cls: '', ts, meta: mid ? { mid } : {} }) as unknown as ChatMessage

type Over = Partial<Omit<SearchHitWalkOptions, 'older'>> & { older?: Partial<SearchHitWalkOptions['older']> }

function mount(initial: Over = {}) {
  const land = vi.fn()
  const miss = vi.fn()
  const load = vi.fn()
  const build = (o: Over): SearchHitWalkOptions => ({
    messages: o.messages ?? [row('t5', 'm5')],
    older: { hasMore: true, loading: false, failed: false, load, ...o.older },
    land, miss, resetKey: o.resetKey ?? 'bot-a',
  })
  const view = renderHook((o: Over) => useSearchHitWalk(build(o)), { initialProps: initial })
  return { ...view, land, miss, load }
}

describe('useSearchHitWalk', () => {
  it('lands a held hit at once and loads nothing', () => {
    const { result, land, load, miss } = mount()
    act(() => { result.current.showHit({ ts: 't5', mid: 'm5' }) })
    expect(land).toHaveBeenCalledWith({ ts: 't5', mid: 'm5' })
    expect(load).not.toHaveBeenCalled()
    expect(miss).not.toHaveBeenCalled()
    expect(result.current.walking).toBe(false)
  })

  it('pages older history one page at a time until the hit arrives', () => {
    const { result, rerender, land, load } = mount()
    act(() => { result.current.showHit({ ts: 't1', mid: 'm1' }) })
    expect(load).toHaveBeenCalledTimes(1)
    expect(result.current.walking).toBe(true)
    rerender({ older: { loading: true } })
    expect(load).toHaveBeenCalledTimes(1)
    // A page that does not hold it yet: the next one is asked for.
    rerender({ messages: [row('t3', 'm3'), row('t5', 'm5')] })
    expect(load).toHaveBeenCalledTimes(2)
    rerender({ messages: [row('t1', 'm1'), row('t3', 'm3'), row('t5', 'm5')] })
    expect(land).toHaveBeenCalledWith({ ts: 't1', mid: 'm1' })
    expect(load).toHaveBeenCalledTimes(2)
    expect(result.current.walking).toBe(false)
  })

  it('says the hit is gone when the history runs out without it, or the pane cannot page', () => {
    const ended = mount({ older: { hasMore: false } })
    act(() => { ended.result.current.showHit({ mid: 'm1' }) })
    expect(ended.miss).toHaveBeenCalledWith('gone')
    expect(ended.load).not.toHaveBeenCalled()

    const stuck = mount({ older: { load: null } })
    act(() => { stuck.result.current.showHit({ mid: 'm1' }) })
    expect(stuck.miss).toHaveBeenCalledWith('gone')
  })

  it('stops on a page it asked for that failed, but not on a failure left from before', () => {
    const { result, rerender, miss, load } = mount({ older: { failed: true } })
    act(() => { result.current.showHit({ mid: 'm1' }) })
    expect(miss).not.toHaveBeenCalled()
    expect(load).toHaveBeenCalledTimes(1)
    rerender({ older: { loading: true, failed: false } })
    rerender({ older: { loading: false, failed: true } })
    expect(miss).toHaveBeenCalledWith('failed')
    expect(result.current.walking).toBe(false)
  })

  it('drops a walk when the pane shows another chat', () => {
    const { result, rerender, land, load } = mount()
    act(() => { result.current.showHit({ mid: 'm1' }) })
    expect(load).toHaveBeenCalledTimes(1)
    rerender({ resetKey: 'bot-b', messages: [row('t1', 'm1')] })
    expect(land).not.toHaveBeenCalled()
    expect(result.current.walking).toBe(false)
  })

  it('finds a hit by its id and never by a same-tick twin', () => {
    const held = [row('t1', 'other')]
    expect(holdsSearchHit(held, { ts: 't1', mid: 'm1' })).toBe(false)
    expect(holdsSearchHit(held, { ts: 't1' })).toBe(true)
    expect(holdsSearchHit(held, {})).toBe(false)
  })
})

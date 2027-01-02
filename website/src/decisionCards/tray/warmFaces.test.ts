import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { WARM_AFTER_MS, holdWarm, inOwnFrame, warmLater } from './warmFaces'

describe('faces drawn ahead of the press', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.runAllTimers(); vi.useRealTimers() })

  it('are drawn one at a time once the tray has rested', () => {
    const drawn: string[] = []
    warmLater(() => drawn.push('a'))
    warmLater(() => drawn.push('b'))
    vi.advanceTimersByTime(WARM_AFTER_MS - 1)
    expect(drawn).toEqual([])
    while (!drawn.length) vi.advanceTimersToNextTimer()
    expect(drawn).toEqual(['a'])
    vi.runAllTimers()
    expect(drawn).toEqual(['a', 'b'])
  })

  it('wait while a card stands open, and a card that has gone is never drawn', () => {
    const drawn: string[] = []
    warmLater(() => drawn.push('a'))
    const drop = warmLater(() => drawn.push('b'))
    const release = holdWarm()
    vi.advanceTimersByTime(10_000)
    expect(drawn).toEqual([])
    drop()
    release()
    vi.runAllTimers()
    expect(drawn).toEqual(['a'])
  })

  it('keep no timer once the last card that waited has gone', () => {
    const drop = [warmLater(() => {}), warmLater(() => {})]
    drop[0]()
    expect(vi.getTimerCount()).toBe(1)
    drop[1]()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('that come after a press share no frame', () => {
    const drawn: string[] = []
    for (const n of ['a', 'b', 'c']) inOwnFrame(() => drawn.push(n))
    vi.advanceTimersToNextFrame()
    expect(drawn).toEqual(['a'])
    vi.advanceTimersToNextFrame()
    expect(drawn).toEqual(['a', 'b'])
  })
})

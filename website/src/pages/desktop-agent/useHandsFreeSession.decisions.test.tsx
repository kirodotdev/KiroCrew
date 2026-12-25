/**
 * The hands-free session's addressee checks still out when it would close
 * (`useHandsFreeSession.ts`): the idle timeout waits for one; a check nothing
 * answers ends as a none at the client's deadline, so the idle close still
 * comes on time; and a check a closed session started neither holds a later
 * session open nor acts when it comes. An answer for words a later
 * utterance's delivery overtook holds them rather than sending them after it.
 * Fake timers drive every wait; the fake voice is
 * `test/handsFreeSessionSetup.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { addressed, cancelVoice, deliver, endHandsFreeSessionCase, mount, openSession, resetHandsFreeSessionCase, say } from '../../test/handsFreeSessionSetup'
import { ADDRESSED_DEADLINE_MS } from '../../api/client/browserAndComputerUse'
import { FOLLOW_UP_MS, SESSION_IDLE_MS } from './handsFree'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  resetHandsFreeSessionCase()
})

afterEach(() => {
  vi.useRealTimers()
  // A case may answer the addressee check itself; its answer ends with the case.
  addressed.mockRestore()
  endHandsFreeSessionCase()
})

/** The gateway takes the addressee check and answers nothing until the request
 *  is aborted, as a route stalled on a settings read does. The client's own
 *  call runs, over that fetch. */
function stallTheCheck() {
  addressed.mockRestore()
  vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => reject(init.signal?.reason))
  })))
}

describe('hands-free session: an addressee check still out when it would close', () => {
  it('the idle timeout waits for a decision still out, and an answer meant for the agent keeps it open', async () => {
    let answer: (v: 'act') => void = () => {}
    addressed.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
    await say(view, 'open Notes')
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(view.result.current.open).toBe(true)
    await act(async () => { answer('act') })
    expect(deliver).toHaveBeenCalledWith('open Notes')
    await act(async () => { vi.advanceTimersByTime(FOLLOW_UP_MS) })
    expect(view.result.current.open).toBe(true)
  })

  it(`a check nothing answers is a none at ${ADDRESSED_DEADLINE_MS} ms, and the idle timeout still closes on time`, async () => {
    stallTheCheck()
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    await act(async () => { await vi.advanceTimersByTimeAsync(ADDRESSED_DEADLINE_MS) })
    // Held for a press, as a none is.
    expect(view.result.current.holding).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_IDLE_MS - ADDRESSED_DEADLINE_MS - 1) })
    expect(view.result.current.open).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(view.result.current.open).toBe(false)
    expect(cancelVoice).toHaveBeenCalledTimes(1)
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a check a closed session started neither holds the next session open nor counts as its own, and acts on nothing', async () => {
    const answers: ((v: 'act') => void)[] = []
    addressed.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }))
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    act(() => view.result.current.close())
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS) })
    expect(view.result.current.open).toBe(false)
    // The next session waits for its own check alone, whatever the old one answers.
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
    await say(view, 'open Mail')
    await act(async () => { answers[0]('act') })
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(view.result.current.open).toBe(true)
    expect(deliver).not.toHaveBeenCalled()
    await act(async () => { answers[1]('act') })
    expect(deliver).toHaveBeenCalledWith('open Mail')
  })
})

describe('hands-free session: an addressee answer a later delivery overtook', () => {
  it('words whose check answers after a named correction was delivered are held for a press, never sent after it', async () => {
    let answer: (v: 'act') => void = () => {}
    addressed.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const view = mount()
    await openSession(view)
    await say(view, 'use blue')
    await say(view, 'Kiro, red instead')
    expect(deliver.mock.calls).toEqual([['red instead']])
    await act(async () => { answer('act') })
    expect(deliver.mock.calls).toEqual([['red instead']])
    expect(view.result.current.holding).toBe(true)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver.mock.calls).toEqual([['red instead'], ['use blue']])
  })

  it('of two checks out, one answered after the later one sent its words is held; one answered first is sent', async () => {
    const answers: ((v: 'act') => void)[] = []
    addressed.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }))
    const view = mount()
    await openSession(view)
    await say(view, 'use blue')
    await say(view, 'make it bigger')
    await act(async () => { answers[1]('act') })
    expect(deliver.mock.calls).toEqual([['make it bigger']])
    await act(async () => { answers[0]('act') })
    expect(deliver.mock.calls).toEqual([['make it bigger']])
    expect(view.result.current.holding).toBe(true)
    // In their own order, both go.
    await say(view, 'open Notes')
    await say(view, 'then Mail')
    await act(async () => { answers[2]('act') })
    await act(async () => { answers[3]('act') })
    expect(deliver.mock.calls.slice(1)).toEqual([['open Notes'], ['then Mail']])
  })
})

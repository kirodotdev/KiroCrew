/**
 * What the hands-free session gives the panel's face (`useHandsFreeSession.ts`):
 * the microphone's level for the level bars and the ring, and whether speech
 * is coming in now, for a session and for one plain capture. Both are empty
 * while nothing listens. Fake timers hold
 * every wait of the session; the fake voice is `test/handsFreeSessionSetup.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { endHandsFreeSessionCase, mount, openSession, resetHandsFreeSessionCase, voice } from '../../test/handsFreeSessionSetup'
import { SPEECH_ONSET_LEVEL } from './handsFree'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  resetHandsFreeSessionCase()
})

afterEach(() => {
  vi.useRealTimers()
  endHandsFreeSessionCase()
})

describe('hands-free session: what its face shows', () => {
  it('gives them for one plain capture too, with no session, and nothing once it ends', () => {
    const view = mount()
    act(() => { voice.setLevel(0.5); voice.setRecording(true) })
    expect(view.result.current.open).toBe(false)
    expect(view.result.current.level).toBe(0.5)
    expect(view.result.current.hearing).toBe(true)
    act(() => voice.setRecording(false))
    expect(view.result.current.level).toBe(0)
    expect(view.result.current.hearing).toBe(false)
  })

  it('gives the microphone level and whether speech comes in, only while the session is open', async () => {
    const view = mount()
    act(() => voice.setLevel(0.5))
    expect(view.result.current.level).toBe(0)
    expect(view.result.current.hearing).toBe(false)
    await openSession(view)
    expect(view.result.current.level).toBe(0.5)
    expect(view.result.current.hearing).toBe(true)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL / 2))
    expect(view.result.current.level).toBe(SPEECH_ONSET_LEVEL / 2)
    expect(view.result.current.hearing).toBe(false)
    // Words still forming count as speech coming in, whatever the level.
    act(() => voice.setPartial('add milk'))
    expect(view.result.current.hearing).toBe(true)
    act(() => voice.setPartial(''))
    expect(view.result.current.hearing).toBe(false)
  })
})

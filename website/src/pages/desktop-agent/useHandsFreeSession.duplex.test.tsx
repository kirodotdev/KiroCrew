/** The roll of a hands-free capture while a duplex provider reads a reply on that capture's socket. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { disarmForSend, endHandsFreeSessionCase, flush, mount, openSession, resetHandsFreeSessionCase, startsPlaying, stopsPlaying } from '../../test/handsFreeSessionSetup'
import { ROLL_AFTER_MS, SOUND_WITHOUT_WORDS_MS } from './handsFree'

const provider = vi.hoisted(() => ({ reads: false }))
vi.mock('../../lib/duplexVoice', () => ({ beginVoiceSession: () => {}, endVoiceSession: () => {}, duplexSession: () => true, duplexLive: () => true, duplexReads: () => provider.reads, onListeningOff: () => () => {}, dropDuplex: () => {} }))

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  resetHandsFreeSessionCase()
})
afterEach(() => {
  vi.useRealTimers()
  endHandsFreeSessionCase()
})

it.each(['its audio plays', 'no audio of it plays yet, or none between two pieces'])('waits while the provider has a sentence and %s, so its voice does not change half way', async how => {
  const view = mount()
  await openSession(view)
  if (how === 'its audio plays') startsPlaying(view, 'One is done.')
  else provider.reads = true
  await act(async () => { vi.advanceTimersByTime(ROLL_AFTER_MS + SOUND_WITHOUT_WORDS_MS) })
  expect(disarmForSend).not.toHaveBeenCalled()
  if (how === 'its audio plays') stopsPlaying(view)
  provider.reads = false
  await act(async () => { vi.advanceTimersByTime(SOUND_WITHOUT_WORDS_MS) })
  await flush()
  expect(disarmForSend).toHaveBeenCalledTimes(1)
})

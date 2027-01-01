/** A hands-free session over a duplex provider's socket: its roll while the provider reads a reply, and its words, which go by the session's one rule. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { deliver, disarmForSend, endHandsFreeSessionCase, field, flush, mount, openSession, resetHandsFreeSessionCase, say, startsPlaying, stopsPlaying, voice } from '../../test/handsFreeSessionSetup'
import { BARGE_IN_LEVEL, ECHO_TAIL_MS, LATE_WORDS_MS, ROLL_AFTER_MS, SOUND_WITHOUT_WORDS_MS, SPEECH_ONSET_LEVEL } from './handsFree'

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

it('sends the words the provider heard as they end, whenever they are said', async () => {
  const view = mount()
  await openSession(view)
  act(() => { vi.advanceTimersByTime(LATE_WORDS_MS + 1) })
  await say(view, 'hiro, open Notes')
  await say(view, 'and Mail')
  expect(deliver.mock.calls).toEqual([['hiro, open Notes'], ['and Mail']])
})

it('compares nothing by its letters: that was measured with the local recognizer only', async () => {
  const view = mount()
  await openSession(view)
  startsPlaying(view, 'Open Contacts.')
  act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
  act(() => { vi.advanceTimersByTime(1_500) })
  stopsPlaying(view)
  act(() => voice.setPartial('Open Contracts.'))
  field.current = 'Open Contracts.'
  act(() => view.result.current.onEndpoint())
  await flush()
  expect(deliver.mock.calls).toEqual([['Open Contracts.']])
})

it('takes no words for the person\'s by how long they sounded: that was measured with the local recognizer only', async () => {
  const view = mount()
  await openSession(view)
  startsPlaying(view, 'Close the back door.')
  act(() => { vi.advanceTimersByTime(1_000) })
  act(() => voice.setLevel(BARGE_IN_LEVEL))
  act(() => { vi.advanceTimersByTime(500) })
  stopsPlaying(view)
  act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
  act(() => voice.setLevel(0))
  act(() => { vi.advanceTimersByTime(700) })
  act(() => voice.setPartial("Don't close the back door."))
  field.current = "Don't close the back door."
  act(() => view.result.current.onEndpoint())
  await flush()
  expect(deliver).not.toHaveBeenCalled()
})

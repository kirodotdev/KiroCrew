/**
 * The desktop agent's hands-free session (`useHandsFreeSession.ts`) over a fake
 * voice input: when it opens and closes, the one capture it keeps across
 * utterances, who each utterance is judged to be for, the pulse and the press
 * that takes words judged none, words a send hands back, and barge-in over a
 * reply. Fake timers drive every wait. The fake voice and the field are
 * `test/handsFreeSessionSetup.tsx`'s; a decision still out when the session
 * would close is `useHandsFreeSession.decisions.test.tsx`'s, when an
 * utterance began is `useHandsFreeSession.onset.test.tsx`'s, and the words of
 * one the voice wrote ahead of typed words `useHandsFreeSession.words.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { addressed, cancelVoice, cutUtterance, deliver, disarmForSend, endHandsFreeSessionCase, fake, field, flush, fx, mount, onLost, openSession, rejectStart, replyPlayed, resetHandsFreeSessionCase, say, settleStart, shownError, START_ERROR, startsPlaying, startVoice, stopsPlaying, stopVoice, voice } from '../../test/handsFreeSessionSetup'
import { setVoicePlaying } from '../../store/chatSlice'
import { beginVoiceSession, endVoiceSession, setDuplexPicked } from '../../lib/duplexVoice'
import { noteAudible, noteReplyComplete, noteSpoken, noteVoiceCut, noteVoiceIdle } from '../../lib/spokenLines'
import {
  BARGE_IN_LEVEL,
  BARGE_IN_SPEECH_MS,
  BARGE_IN_STOP_MS,
  BargeIn,
  DOUBLE_ESCAPE_MS,
  ECHO_STRIKES,
  ECHO_TAIL_MS,
  FOLLOW_UP_MS,
  ROLL_AFTER_MS,
  ROLL_LATEST_MS,
  SESSION_IDLE_MS,
  SOUND_WITHOUT_WORDS_MS,
} from './handsFree'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  vi.setSystemTime(new Date('2026-01-01T12:00:00Z'))
  resetHandsFreeSessionCase()
})

afterEach(() => {
  vi.useRealTimers()
  setDuplexPicked('')
  beginVoiceSession()
  endVoiceSession()
  // A case may answer the addressee check itself; its answer ends with the case.
  addressed.mockRestore()
  endHandsFreeSessionCase()
})

/** An utterance judged none, whose end the server said came once the next one
 *  had begun: no sound goes on after it, and none of the next one's words came. */
async function markedEndJudgedNone(view: ReturnType<typeof mount>) {
  act(() => voice.setLevel(BARGE_IN_LEVEL))
  act(() => voice.setPartial('did you see the game'))
  field.current = 'did you see the game'
  act(() => view.result.current.onEndpoint(true))
  act(() => voice.setPartial(''))
  act(() => voice.setLevel(0))
  await flush()
}

describe('hands-free session: opening and the capture it keeps running', () => {
  it('opens with a duplex capture, and keeps that one capture across utterances', async () => {
    const view = mount()
    await openSession(view)
    expect(view.result.current.open).toBe(true)
    expect(startVoice).toHaveBeenLastCalledWith({ duplex: true, silent: false, wanted: expect.any(Function) })
    await say(view, 'Kiro, open Notes')
    await say(view, 'Kiro, open Mail')
    expect(cutUtterance).toHaveBeenCalledTimes(2)
    expect(disarmForSend).not.toHaveBeenCalled()
    expect(stopVoice).not.toHaveBeenCalled()
    expect(field.current).toBe('')
    expect(startVoice).toHaveBeenCalledTimes(1)
    expect(deliver.mock.calls).toEqual([['open Notes'], ['open Mail']])
  })

  it('opens no session while Computer Use is off', async () => {
    const view = mount({ current: false })
    await openSession(view)
    expect(view.result.current.open).toBe(false)
    expect(startVoice).not.toHaveBeenCalled()
  })

  it(`past ${ROLL_AFTER_MS / 1_000} s the capture ends at a quiet moment and the next one starts`, async () => {
    const view = mount()
    await openSession(view)
    act(() => { vi.advanceTimersByTime(ROLL_AFTER_MS) })
    await flush()
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(startVoice).toHaveBeenLastCalledWith({ duplex: true, silent: true, wanted: expect.any(Function) })
    expect(view.result.current.open).toBe(true)
  })

  it(`past ${ROLL_AFTER_MS / 1_000} s with speech in progress the capture ends at that utterance's end`, async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('Kiro, open'))
    field.current = 'Kiro, open'
    act(() => { vi.advanceTimersByTime(ROLL_AFTER_MS) })
    await flush()
    expect(disarmForSend).not.toHaveBeenCalled()
    field.current = 'Kiro, open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(cutUtterance).not.toHaveBeenCalled()
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  it(`past ${ROLL_AFTER_MS / 1_000} s an end that came once the next utterance began keeps the capture until that one's end`, async () => {
    const view = mount()
    await openSession(view)
    act(() => { vi.advanceTimersByTime(ROLL_AFTER_MS - 2_000) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(500) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(500) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(1_500) })
    act(() => voice.setPartial('Kiro, open Notes'))
    field.current = 'Kiro, open Notes'
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(disarmForSend).not.toHaveBeenCalled()
    expect(cutUtterance).toHaveBeenCalledTimes(1)
    act(() => voice.setPartial('and Mail'))
    field.current = 'and Mail'
    act(() => voice.setLevel(0))
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  /** Past `ROLL_AFTER_MS`, an utterance's end the server said came once the
   *  next utterance had begun, with no sound going when it comes. */
  async function markedEndPastTheRoll(view: ReturnType<typeof mount>) {
    await openSession(view)
    act(() => { vi.advanceTimersByTime(ROLL_AFTER_MS - 1_000) })
    act(() => voice.setPartial('Kiro, open'))
    field.current = 'Kiro, open'
    act(() => { vi.advanceTimersByTime(1_000) })
    field.current = 'Kiro, open Notes'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
  }

  it(`past ${ROLL_AFTER_MS / 1_000} s an end the server said came once the next utterance began keeps the capture until that one's end, though no sound goes on`, async () => {
    const view = mount()
    await markedEndPastTheRoll(view)
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(disarmForSend).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(SOUND_WITHOUT_WORDS_MS) })
    await flush()
    expect(disarmForSend).not.toHaveBeenCalled()
    act(() => voice.setPartial('and Mail'))
    field.current = 'and Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  it('a capture that starts forgets that the last end came once the next utterance began', async () => {
    const view = mount()
    await markedEndPastTheRoll(view)
    act(() => { vi.advanceTimersByTime(ROLL_LATEST_MS - ROLL_AFTER_MS) })
    await flush()
    expect(startVoice).toHaveBeenCalledTimes(2)
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenLastCalledWith('the second one')
  })

  it(`speech that began just before ${ROLL_AFTER_MS / 1_000} s, with no words yet, keeps the capture until that utterance's end`, async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(ROLL_AFTER_MS - 100) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    await act(async () => { vi.advanceTimersByTime(100) })
    expect(disarmForSend).not.toHaveBeenCalled()
    act(() => voice.setPartial('what is the weather'))
    field.current = 'what is the weather'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('what is the weather', 'Written last line', false)
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  it('the addressee check is sent the last line that played, not a later one handed to speech that never played', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    act(() => noteAudible('Which file should I open?'))
    act(() => noteAudible(null))
    noteSpoken('🙂')
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('the second one', 'Which file should I open?', false)
  })

  it(`a sound with no words just before ${ROLL_AFTER_MS / 1_000} s holds the roll back only until it is forgotten`, async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(ROLL_AFTER_MS - 100) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    await act(async () => { vi.advanceTimersByTime(100) })
    act(() => voice.setLevel(0))
    await act(async () => { vi.advanceTimersByTime(SOUND_WITHOUT_WORDS_MS - 1) })
    expect(disarmForSend).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['a partial in the field', 'and then the'],
    ['no partial yet', ''],
  ])(`an utterance still in progress at ${ROLL_LATEST_MS / 1_000} s, with %s, ends with its capture as a draft, before the stream's cap, and the drain's last words are kept for a press`, async (_case, partialWords) => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    if (partialWords) act(() => voice.setPartial(partialWords))
    field.current = partialWords
    act(() => voice.setTranscribing(true))
    await act(async () => { vi.advanceTimersByTime(ROLL_LATEST_MS - 1) })
    expect(stopVoice).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(1) })
    await flush()
    // A stop that never sends, and leaves dictation writing: the drain's final
    // still lands in the field.
    expect(stopVoice).toHaveBeenCalledTimes(1)
    expect(stopVoice).toHaveBeenCalledWith(undefined)
    expect(disarmForSend).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(false)
    field.current = 'and then the end'
    act(() => voice.setTranscribing(false))
    await flush()
    expect(field.current).toBe('')
    expect(view.result.current.holding).toBe(true)
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(deliver).not.toHaveBeenCalled()
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('and then the end')
  })

  it('with no stream to cut, the capture ends, drains, and the next one starts', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    act(() => voice.setTranscribing(true))
    field.current = 'Kiro, open Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(disarmForSend).toHaveBeenCalledTimes(1)
    expect(startVoice).toHaveBeenCalledTimes(1)
    act(() => voice.setTranscribing(false))
    await flush()
    expect(startVoice).toHaveBeenCalledTimes(2)
  })

  it('a capture the voice ended by itself with no error takes its words out of the field, keeps them for a press, and the next one starts', async () => {
    const view = mount()
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setPartial('did you'))
    field.current = 'draft did you'
    act(() => voice.setRecording(false))
    await flush()
    expect(field.current).toBe('draft')
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(view.result.current.open).toBe(true)
    expect(view.result.current.pulse).toBe(1)
    expect(view.result.current.holding).toBe(true)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('did you')
  })

  it('a next capture the voice refused is tried again, and the session closes and says so once it never starts', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'refuse'
    await say(view, 'Kiro, open Notes')
    expect(startVoice).toHaveBeenCalledTimes(2)
    act(() => { vi.advanceTimersByTime(100) })
    await flush()
    expect(startVoice).toHaveBeenCalledTimes(3)
    fake.startOutcome = 'record'
    act(() => { vi.advanceTimersByTime(100) })
    await flush()
    expect(startVoice).toHaveBeenCalledTimes(4)
    expect(view.result.current.open).toBe(true)
    fake.startOutcome = 'refuse'
    await say(view, 'Kiro, open Mail')
    for (let i = 0; i < 25; i++) {
      act(() => { vi.advanceTimersByTime(100) })
      await flush()
    }
    expect(view.result.current.open).toBe(false)
    expect(onLost).toHaveBeenCalledTimes(1)
  })

  it('a next capture that started and recorded nothing is tried again, and the session stays open', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'fail'
    await say(view, 'Kiro, open Notes')
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(view.result.current.open).toBe(true)
    fake.startOutcome = 'record'
    act(() => { vi.advanceTimersByTime(100) })
    await flush()
    expect(startVoice).toHaveBeenCalledTimes(3)
    expect(view.result.current.open).toBe(true)
    expect(onLost).not.toHaveBeenCalled()
  })

  it('a next capture that never records closes the session and says so', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'fail'
    await say(view, 'Kiro, open Notes')
    for (let i = 0; i < 25; i++) {
      act(() => { vi.advanceTimersByTime(100) })
      await flush()
    }
    expect(view.result.current.open).toBe(false)
    expect(onLost).toHaveBeenCalledTimes(1)
  })

  it('a first start that never records closes the session', async () => {
    fake.startOutcome = 'fail'
    const view = mount()
    await openSession(view)
    expect(view.result.current.open).toBe(false)
  })

  /** Every wait the session could retry on, run out. */
  async function noRetry() {
    for (let i = 0; i < 25; i++) {
      act(() => { vi.advanceTimersByTime(100) })
      await flush()
    }
  }

  it('a next capture that fails to start with an error (a microphone that opened with no audio track) closes the session as lost at once, with no retry, and keeps the field', async () => {
    fake.canCut = false
    const view = mount()
    field.others('draft ')
    await openSession(view)
    fake.startOutcome = 'error'
    await say(view, 'did you see')
    expect(view.result.current.open).toBe(false)
    expect(onLost).toHaveBeenCalledTimes(1)
    expect(shownError).toBe(START_ERROR)
    await noRetry()
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(onLost).toHaveBeenCalledTimes(1)
    expect(field.current).toBe('draft ')
  })

  it('a first start that fails with an error closes on the error, not as lost', async () => {
    fake.startOutcome = 'error'
    const view = mount()
    await openSession(view)
    expect(view.result.current.open).toBe(false)
    expect(shownError).toBe(START_ERROR)
    expect(onLost).not.toHaveBeenCalled()
  })

  it.each([
    ['a next', false],
    ['a first', true],
  ])('%s start that rejects closes the session as lost, with no retry, and leaves no unhandled rejection', async (_which, first) => {
    const unhandled = vi.fn()
    process.on('unhandledRejection', unhandled)
    try {
      fake.canCut = false
      const view = mount()
      if (first) fake.startOutcome = 'reject'
      await openSession(view)
      if (!first) {
        fake.startOutcome = 'reject'
        await say(view, 'did you see')
      }
      expect(view.result.current.open).toBe(false)
      expect(onLost).toHaveBeenCalledTimes(1)
      await noRetry()
      expect(startVoice).toHaveBeenCalledTimes(first ? 1 : 2)
      // Node reports a rejection nothing handled once the turn it settled in
      // ends; the next turn of the loop comes after that report.
      await new Promise(resolve => setImmediate(resolve))
      expect(unhandled).not.toHaveBeenCalled()
    } finally {
      process.off('unhandledRejection', unhandled)
    }
  })
})

describe('hands-free session: closing', () => {
  it(`closes ${SESSION_IDLE_MS / 60_000} minutes after the last utterance meant for the agent, and the capture stops`, async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    await say(view, 'Kiro, open Notes')
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
    expect(view.result.current.open).toBe(true)
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(view.result.current.open).toBe(false)
    expect(cancelVoice).toHaveBeenCalledTimes(1)
  })

  it('speech judged none does not hold the session open', async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    await say(view, 'did you see the game')
    act(() => { vi.advanceTimersByTime(1_000) })
    expect(view.result.current.open).toBe(false)
  })

  it('one Escape keeps it; two in a row close it', async () => {
    const view = mount()
    await openSession(view)
    expect(view.result.current.escape()).toBe(true)
    act(() => { vi.advanceTimersByTime(DOUBLE_ESCAPE_MS + 1) })
    expect(view.result.current.escape()).toBe(true)
    expect(view.result.current.open).toBe(true)
    act(() => { vi.advanceTimersByTime(DOUBLE_ESCAPE_MS) })
    act(() => { expect(view.result.current.escape()).toBe(true) })
    expect(view.result.current.open).toBe(false)
    expect(view.result.current.escape()).toBe(false)
  })

  it('Computer Use turned off closes it', async () => {
    const available = { current: true }
    const view = mount(available)
    await openSession(view)
    available.current = false
    view.rerender()
    expect(view.result.current.open).toBe(false)
  })

  it('Computer Use turned off closes a conversation with a provider, and the words stay as a draft', async () => {
    setDuplexPicked('acme')
    const available = { current: true }
    const view = mount(available)
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setPartial('did you see'))
    field.current = 'draft did you see'
    available.current = false
    view.rerender()
    await flush()
    expect(view.result.current.open).toBe(false)
    expect(field.current).toBe('draft did you see')
    expect(stopVoice).toHaveBeenCalledTimes(1)
  })

  it('a voice error closes it', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setError('Microphone unavailable'))
    expect(view.result.current.open).toBe(false)
  })

  it('a voice error keeps the words heard before it in the field', async () => {
    const view = mount()
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setPartial('did you see'))
    field.current = 'draft did you see'
    act(() => voice.setError('Microphone unavailable'))
    await flush()
    expect(view.result.current.open).toBe(false)
    expect(field.current).toBe('draft did you see')
    expect(deliver).not.toHaveBeenCalled()
  })

  describe('a capture that ended with a voice error', () => {
    /** The session closed on the error alone: the field as it stood, the error
     *  still there to show, nothing kept for a press, no capture after the
     *  first *starts* ones, not lost. */
    function closedOnTheError(view: ReturnType<typeof mount>, fieldNow: string, error: string, starts = 1) {
      expect(view.result.current.open).toBe(false)
      expect(field.current).toBe(fieldNow)
      expect(shownError).toBe(error)
      expect(startVoice).toHaveBeenCalledTimes(starts)
      expect(view.result.current.holding).toBe(false)
      expect(onLost).not.toHaveBeenCalled()
    }

    it('an error frame that ends the capture in the same commit keeps its words in the field, shows the error, starts nothing and closes', async () => {
      const view = mount()
      field.current = 'draft'
      await openSession(view)
      act(() => voice.setPartial('Kuro, tell me about the soul'))
      field.current = 'draft Kuro, tell me about the soul'
      act(() => {
        voice.setError('Speech recognition failed')
        voice.setRecording(false)
      })
      await flush()
      closedOnTheError(view, 'draft Kuro, tell me about the soul', 'Speech recognition failed')
      expect(view.result.current.pulse).toBe(0)
      expect(deliver).not.toHaveBeenCalled()
    })

    it('a stream that closes mid-utterance with no error frame (its last words, the lost connection and the end in one commit) keeps the words and shows the drop', async () => {
      const view = mount()
      await openSession(view)
      act(() => voice.setPartial('Kiro, tell me about'))
      field.current = 'Kiro, tell me about'
      act(() => {
        voice.setPartial('Kiro, tell me about the')
        field.current = 'Kiro, tell me about the'
        voice.setError('Connection lost')
        voice.setRecording(false)
      })
      await flush()
      closedOnTheError(view, 'Kiro, tell me about the', 'Connection lost')
      expect(view.result.current.pulse).toBe(0)
      expect(deliver).not.toHaveBeenCalled()
    })

    it('an error that ends the drain keeps the words in the field and starts nothing', async () => {
      const view = mount()
      field.current = 'draft'
      await openSession(view)
      act(() => voice.setPartial('did you see'))
      field.current = 'draft did you see'
      act(() => {
        voice.setTranscribing(true)
        voice.setRecording(false)
      })
      await flush()
      act(() => {
        voice.setError('Speech recognition failed')
        voice.setTranscribing(false)
      })
      await flush()
      closedOnTheError(view, 'draft did you see', 'Speech recognition failed')
    })

    it('an error that ends the roll\'s drain starts no next capture', async () => {
      const view = mount()
      field.current = 'draft'
      await openSession(view)
      act(() => voice.setTranscribing(true))
      act(() => { vi.advanceTimersByTime(ROLL_AFTER_MS) })
      expect(disarmForSend).toHaveBeenCalledTimes(1)
      act(() => {
        voice.setError('Speech recognition failed')
        voice.setTranscribing(false)
      })
      await flush()
      closedOnTheError(view, 'draft', 'Speech recognition failed')
    })

    it('an error in the commit that ends the wait before a retry starts no capture', async () => {
      fake.canCut = false
      const view = mount()
      await openSession(view)
      fake.startOutcome = 'refuse'
      await say(view, 'Kiro, open Notes')
      expect(startVoice).toHaveBeenCalledTimes(2)
      act(() => {
        vi.advanceTimersByTime(100)
        voice.setError('Microphone unavailable')
      })
      await flush()
      closedOnTheError(view, '', 'Microphone unavailable', 2)
    })

    it('an error in the commit where a start settled unrecorded closes on the error, not as lost', async () => {
      const view = mount()
      fake.startOutcome = 'fail'
      await act(async () => {
        view.result.current.openSession()
        voice.setError('Microphone unavailable')
        await Promise.resolve()
        await Promise.resolve()
      })
      await flush()
      closedOnTheError(view, '', 'Microphone unavailable')
    })
  })

  it('the idle timeout waits for the utterance in progress, which is judged before it closes', async () => {
    addressed.mockResolvedValue('act')
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    act(() => voice.setPartial('open'))
    field.current = 'open'
    await act(async () => { vi.advanceTimersByTime(1_000) })
    expect(view.result.current.open).toBe(true)
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    await act(async () => { vi.advanceTimersByTime(FOLLOW_UP_MS) })
    expect(view.result.current.open).toBe(true)
  })

  it(`an utterance still in progress ${FOLLOW_UP_MS / 1_000} s past the idle timeout stays in the field when it closes`, async () => {
    const view = mount()
    field.current = 'draft'
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    act(() => voice.setPartial('did you see'))
    field.current = 'draft did you see'
    await act(async () => { vi.advanceTimersByTime(1_000 + FOLLOW_UP_MS - 1) })
    expect(view.result.current.open).toBe(true)
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(view.result.current.open).toBe(false)
    expect(field.current).toBe('draft did you see')
    expect(cancelVoice).not.toHaveBeenCalled()
  })

  it('speech that began just before the idle timeout, with no words yet, keeps the capture: its words are judged', async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    await act(async () => { vi.advanceTimersByTime(1_000) })
    expect(view.result.current.open).toBe(true)
    expect(cancelVoice).not.toHaveBeenCalled()
    act(() => voice.setPartial('what is the weather'))
    field.current = 'what is the weather'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('what is the weather', 'Written last line', false)
  })

  it('an utterance the server said began before the last end, with no words yet, keeps the capture past the idle timeout: its words are judged', async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    await markedEndJudgedNone(view)
    expect(addressed).toHaveBeenCalledWith('did you see the game', 'Written last line', false)
    await act(async () => { vi.advanceTimersByTime(1_000) })
    expect(view.result.current.open).toBe(true)
    expect(cancelVoice).not.toHaveBeenCalled()
    act(() => voice.setPartial('Kiro, open Notes'))
    field.current = 'Kiro, open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
  })

  it(`an end the server marked that no utterance follows closes the session ${FOLLOW_UP_MS / 1_000} s past the idle timeout, its capture stopped as a draft`, async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
    await markedEndJudgedNone(view)
    await act(async () => { vi.advanceTimersByTime(1_000 + FOLLOW_UP_MS - 1) })
    expect(view.result.current.open).toBe(true)
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(view.result.current.open).toBe(false)
    expect(stopVoice).toHaveBeenCalledTimes(1)
    expect(stopVoice).toHaveBeenCalledWith(undefined)
    expect(cancelVoice).not.toHaveBeenCalled()
  })

  it('a close keeps the capture when asked, for the shortcut that sends it', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.close({ keepCapture: true }))
    expect(view.result.current.open).toBe(false)
    expect(stopVoice).not.toHaveBeenCalled()
    expect(cancelVoice).not.toHaveBeenCalled()
    expect(field.current).toBe('open Notes')
  })

  it('typing in the field closes it, keeps what the field holds and stops the capture as a draft', async () => {
    const view = mount()
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setPartial('did you see'))
    field.current = 'draft did you see, and the notes'
    act(() => voice.setEdited(true))
    await flush()
    expect(view.result.current.open).toBe(false)
    expect(stopVoice).toHaveBeenCalledTimes(1)
    expect(stopVoice).toHaveBeenCalledWith(undefined)
    expect(cancelVoice).not.toHaveBeenCalled()
    expect(deliver).not.toHaveBeenCalled()
    expect(field.current).toBe('draft did you see, and the notes')
  })

  const closers: [string, (view: ReturnType<typeof mount>, available: { current: boolean }) => void][] = [
    ['Stop', view => act(() => view.result.current.close())],
    ['a double Escape', view => {
      act(() => { view.result.current.escape() })
      act(() => { view.result.current.escape() })
    }],
    ['Computer Use turned off', (view, available) => {
      available.current = false
      view.rerender()
    }],
    ['streaming turned off', () => act(() => voice.setStreaming(false))],
  ]
  it.each(closers)('%s takes the words nothing judged out of the field', async (_name, closeIt) => {
    const available = { current: true }
    const view = mount(available)
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setPartial('did you see'))
    field.current = 'draft did you see'
    closeIt(view, available)
    await flush()
    expect(view.result.current.open).toBe(false)
    expect(field.current).toBe('draft')
  })

  it('the shortcut during a next start discards that start at once, while it waits, and it records nothing', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'defer'
    await say(view, 'Kiro, open Notes')
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(cancelVoice).not.toHaveBeenCalled()
    const asked = (startVoice.mock.calls[1][0] as { wanted: () => boolean }).wanted
    act(() => view.result.current.close({ keepCapture: true }))
    expect(cancelVoice).toHaveBeenCalledTimes(1)
    expect(asked()).toBe(false)
    await act(async () => { settleStart() })
    await flush()
    expect(cancelVoice).toHaveBeenCalledTimes(1)
    expect(view.result.current.open).toBe(false)
  })

  it('every close during the first start discards it at once, the field kept', async () => {
    for (const how of [undefined, { keepField: true }, { keepCapture: true }]) {
      cancelVoice.mockClear()
      const view = mount()
      fake.startOutcome = 'defer'
      field.current = 'my own note'
      await openSession(view)
      act(() => view.result.current.close(how))
      expect(cancelVoice).toHaveBeenCalledTimes(1)
      expect(field.current).toBe('my own note')
      await act(async () => { settleStart() })
      await flush()
      expect(cancelVoice).toHaveBeenCalledTimes(1)
      view.unmount()
    }
  })

  it('a close after the start resolved but before its recording shows discards the capture', async () => {
    for (const how of [undefined, { keepField: true }, { keepCapture: true }]) {
      cancelVoice.mockClear()
      const view = mount()
      fake.startOutcome = 'defer'
      field.current = 'my own note'
      await openSession(view)
      await act(async () => {
        settleStart()
        await Promise.resolve()
        view.result.current.close(how)
      })
      await flush()
      expect(cancelVoice).toHaveBeenCalledTimes(1)
      expect(field.current).toBe('my own note')
      expect(view.result.current.open).toBe(false)
      view.unmount()
    }
  })

  it('a start still opening the microphone is not wanted once the session closes, the shortcut\'s close included', async () => {
    const view = mount()
    fake.startOutcome = 'defer'
    await openSession(view)
    const asked = (startVoice.mock.calls[0][0] as { wanted: () => boolean }).wanted
    expect(asked()).toBe(true)
    act(() => view.result.current.close({ keepCapture: true }))
    expect(asked()).toBe(false)
    // A session opened after it does not make the old start wanted again.
    fake.startOutcome = 'record'
    await openSession(view)
    expect(asked()).toBe(false)
    expect((startVoice.mock.calls.at(-1)?.[0] as { wanted: () => boolean }).wanted()).toBe(true)
  })

  it('a start that rejects after the session closed says nothing', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'defer'
    await say(view, 'did you see')
    act(() => view.result.current.close())
    await act(async () => { rejectStart() })
    await flush()
    expect(onLost).not.toHaveBeenCalled()
  })

  it('a start that rejects after the session closed and reopened leaves the new session open', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'defer'
    await say(view, 'did you see')
    const rejectOld = rejectStart
    act(() => view.result.current.close())
    fake.startOutcome = 'record'
    await openSession(view)
    await act(async () => { rejectOld() })
    await flush()
    expect(view.result.current.open).toBe(true)
    expect(onLost).not.toHaveBeenCalled()
  })

  it('words typed while the next capture starts stay when the session closes', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'defer'
    await say(view, 'did you see')
    expect(startVoice).toHaveBeenCalledTimes(2)
    field.current = 'my own note'
    act(() => view.result.current.close())
    expect(view.result.current.open).toBe(false)
    expect(field.current).toBe('my own note')
    await act(async () => { settleStart() })
    await flush()
    expect(field.current).toBe('my own note')
  })

  it('a capture that starts after the session closed and reopened is the new session\'s', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'record'
    await say(view, 'Kiro, open Notes')
    act(() => view.result.current.close())
    expect(cancelVoice).toHaveBeenCalledTimes(1)
    await openSession(view)
    expect(view.result.current.open).toBe(true)
    expect(cancelVoice).toHaveBeenCalledTimes(1)
  })
})

describe('hands-free session: who each utterance is for', () => {
  it('the name sends the rest, with no decision asked for', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'Kiro Crew, open Notes')
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('words the voice writes before text already in the field are the utterance, and the field\'s own address sends nothing', async () => {
    const view = mount()
    field.others('Kiro, open Notes')
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('what time is it'))
    field.write('Kiro, what time is it open Notes', 'what time is it')
    act(() => view.result.current.onEndpoint())
    act(() => voice.setLevel(0))
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).toHaveBeenCalledTimes(1)
    expect(addressed.mock.calls[0][0]).toBe('what time is it')
    expect(field.current).toBe('Kiro, open Notes')
  })

  it('a bare name sends nothing and makes the next utterance a follow-up', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'Kiro')
    expect(deliver).not.toHaveBeenCalled()
    await say(view, 'open Notes')
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(addressed).not.toHaveBeenCalled()
  })

  it(`an utterance within ${FOLLOW_UP_MS / 1_000} s after a reply that asked a question played to its end is a follow-up`, async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'I found two files.', 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS - 1_000) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a quick answer just after a question played to its end is a follow-up, though it repeats the question', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which should I open, Notes or Mail?')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS - 100) })
    await say(view, 'Mail')
    expect(deliver).toHaveBeenCalledWith('Mail')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('words that repeat the voice, begun just after a reply with no question, are kept for a press', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Kiro Crew opened Notes for you.')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS - 100) })
    await say(view, 'opened Notes for you')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(view.result.current.pulse).toBe(1)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('opened Notes for you')
  })

  it('the follow-up window takes one utterance', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which file should I open?')
    await say(view, 'the second one')
    await say(view, 'and the third one')
    expect(deliver).toHaveBeenCalledTimes(1)
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it(`an utterance that begins later than ${FOLLOW_UP_MS / 1_000} s after it is not a follow-up`, async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS + 1) })
    await say(view, 'the second one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  /** A question read aloud to its end before its turn is over, and the turn's
   *  end (`chat_done`) *late* ms after its audio stopped. */
  function questionEndsBeforeItsTurn(view: ReturnType<typeof mount>, late: number) {
    noteSpoken('Which file should I open?')
    startsPlaying(view, 'Which file should I open?')
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    act(() => { vi.advanceTimersByTime(late) })
    noteReplyComplete()
    act(() => noteVoiceIdle())
  }

  it(`a turn that ends over ${FOLLOW_UP_MS / 1_000} s after its question stopped playing opens no window then: the next utterance goes to the check`, async () => {
    const view = mount()
    await openSession(view)
    questionEndsBeforeItsTurn(view, FOLLOW_UP_MS + 1)
    await say(view, 'the second one')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a turn that ends soon after its question stopped playing keeps the window that started at that stop', async () => {
    const view = mount()
    await openSession(view)
    questionEndsBeforeItsTurn(view, 2_000)
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS - 3_000) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a turn that ends soon after its question stopped playing gives no more than the window from that stop', async () => {
    const view = mount()
    await openSession(view)
    questionEndsBeforeItsTurn(view, 2_000)
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS - 1_000) })
    await say(view, 'the second one')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a turn whose question was synthesized to no audio opens no window: the next utterance goes to the check', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('@@ -1,2 +1,2 @@ ok?')
    noteReplyComplete()
    act(() => noteVoiceIdle())
    await say(view, 'the second one')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).toHaveBeenCalledTimes(1)
    expect(addressed).toHaveBeenCalledWith('the second one', expect.any(String), false)
  })

  it('a reply that was stopped opens no follow-up, though its last line was a question', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    noteVoiceCut()
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    await say(view, 'the second one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a reply whose early sentence was cut opens no follow-up, though its last question then played to its end', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('I found two files.')
    noteVoiceCut()
    replyPlayed(view, 'Which should I open?')
    await say(view, 'the second one')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a question between two sentences of a reply opens no follow-up', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    startsPlaying(view, 'Which file should I open?')
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    await say(view, 'the second one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('an utterance that began before the reply ended is not a follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('the second'))
    field.current = 'the second'
    act(() => { vi.advanceTimersByTime(1_000) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(1_000) })
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('the second one', 'Which file should I open?', true)
  })

  it('an utterance that began before the window opened leaves the window to the next one', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('the second'))
    field.current = 'the second'
    act(() => { vi.advanceTimersByTime(1_000) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(1_000) })
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledTimes(1)
    deliver.mockClear()
    await say(view, 'the third one')
    expect(deliver).toHaveBeenCalledWith('the third one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a reply that played to its end while no session was open opens no follow-up', async () => {
    const view = mount()
    replyPlayed(view, 'Which file should I open?')
    await openSession(view)
    await say(view, 'the second one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('a new session forgets the last one\'s follow-up window', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which file should I open?')
    act(() => view.result.current.close())
    await openSession(view)
    await say(view, 'the second one')
    expect(addressed).toHaveBeenCalledTimes(1)
  })

  it('anything else goes to the decision model, with the agent\'s last line and whether it spoke lately', async () => {
    addressed.mockResolvedValue('act')
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    expect(addressed).toHaveBeenCalledWith('open Notes', 'Written last line', false)
    expect(deliver).toHaveBeenCalledWith('open Notes')
    replyPlayed(view, 'Done.')
    addressed.mockResolvedValue('reply')
    await say(view, 'thanks a lot')
    expect(addressed).toHaveBeenLastCalledWith('thanks a lot', 'Done.', true)
    expect(deliver).toHaveBeenLastCalledWith('thanks a lot')
  })

  it('the agent\'s own voice is never sent and asks no decision: it is kept, as a none is, for a press', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('The weather in Seattle is rainy today.')
    startsPlaying(view, 'The weather in Seattle is rainy today.')
    await say(view, 'weather in Seattle is rainy')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(view.result.current.pulse).toBe(1)
    expect(view.result.current.holding).toBe(true)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('weather in Seattle is rainy')
  })

  it('an answer begun over the end of a question, repeating its words, stops it and is kept for a press: not sent, not lost', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Two plus two is four.')
    noteSpoken('Is there anything else?')
    noteReplyComplete()
    startsPlaying(view, 'Is there anything else?')
    act(() => { vi.advanceTimersByTime(500) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS) })
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    noteVoiceCut()
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    act(() => voice.setPartial('Anything else? Yes, there is.'))
    field.current = 'Anything else? Yes, there is.'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(field.current).toBe('')
    expect(view.result.current.holding).toBe(true)
    expect(view.result.current.pulse).toBe(1)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('Anything else? Yes, there is.')
  })

  it('a none is kept for a moment only: the ghost pulses, and a press in that time takes it', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.pulse).toBe(1)
    expect(view.result.current.holding).toBe(true)
    expect(view.result.current.heardUntil).toBe(Date.now() + FOLLOW_UP_MS)
    act(() => { expect(view.result.current.takeHeard()).toBe(true) })
    expect(deliver).toHaveBeenCalledWith('did you see the game')
    expect(view.result.current.holding).toBe(false)
  })

  it(`a none not taken within ${FOLLOW_UP_MS / 1_000} s is gone`, async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'did you see the game')
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS) })
    expect(view.result.current.holding).toBe(false)
    act(() => { expect(view.result.current.takeHeard()).toBe(false) })
    expect(deliver).not.toHaveBeenCalled()
  })

  it('an answer that comes after the session closed does nothing', async () => {
    let answer: (v: 'act') => void = () => {}
    addressed.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    act(() => view.result.current.close())
    await act(async () => { answer('act') })
    expect(deliver).not.toHaveBeenCalled()
  })
})

describe('hands-free session: words a send hands back', () => {
  it('between utterances they join the field at once, and the next utterance is only its own words', async () => {
    const view = mount()
    await openSession(view)
    let taken = false
    act(() => { taken = view.result.current.handBack('open Notes') })
    expect(taken).toBe(true)
    expect(field.current).toBe('open Notes')
    expect(cutUtterance).toHaveBeenCalledTimes(1)
    await say(view, ' Kiro, open Mail')
    expect(deliver.mock.calls).toEqual([['open Mail']])
    expect(field.current).toBe('open Notes')
  })

  it('after an end the server marked, before the next utterance\'s words came, they join the field at once, and that utterance is only its own words', async () => {
    const view = mount()
    await openSession(view)
    await markedEndJudgedNone(view)
    act(() => { view.result.current.handBack('open Notes') })
    expect(field.current).toBe('open Notes')
    expect(cutUtterance).toHaveBeenCalledTimes(2)
    await say(view, ' and the score')
    expect(addressed).toHaveBeenLastCalledWith('and the score', 'Written last line', false)
    expect(field.current).toBe('open Notes')
  })

  it('during an utterance they wait for its end, and are neither sent with it nor taken out with it', async () => {
    addressed.mockResolvedValue('none')
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('did you'))
    field.current = 'did you'
    act(() => { view.result.current.handBack('open Notes') })
    expect(field.current).toBe('did you')
    field.current = 'did you see the game'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('did you see the game', 'Written last line', false)
    expect(field.current).toBe('open Notes')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('during speech with no words yet they wait for its end, and the capture is not cut', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { view.result.current.handBack('open Notes') })
    expect(field.current).toBe('')
    expect(cutUtterance).not.toHaveBeenCalled()
    act(() => voice.setPartial('did you see the game'))
    field.current = 'did you see the game'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('did you see the game', 'Written last line', false)
    expect(field.current).toBe('open Notes')
  })

  it('during an utterance meant for the agent they stay in the field, not in the request', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('Kiro, open'))
    field.current = 'Kiro, open'
    act(() => { view.result.current.handBack('open Notes') })
    field.current = 'Kiro, open Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['open Mail']])
    expect(field.current).toBe('open Notes')
  })

  it('while the next capture starts they wait for it, so its words start after them', async () => {
    fake.canCut = false
    const view = mount()
    await openSession(view)
    fake.startOutcome = 'defer'
    await say(view, 'Kiro, open Notes')
    act(() => { view.result.current.handBack('open Notes') })
    expect(field.current).toBe('')
    await act(async () => { settleStart() })
    await flush()
    field.current = 'Kiro, open Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['open Notes'], ['open Mail']])
    expect(field.current).toBe('open Notes')
  })

  it('the shortcut close puts them in the field it sends', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('and Mail'))
    field.current = 'and Mail'
    act(() => { view.result.current.handBack('open Notes') })
    act(() => view.result.current.close({ keepCapture: true }))
    expect(field.current).toBe('and Mail open Notes')
  })

  it('with no session open they are the panel\'s to place', () => {
    const view = mount()
    let taken = true
    act(() => { taken = view.result.current.handBack('open Notes') })
    expect(taken).toBe(false)
    expect(field.current).toBe('')
  })
})

describe('hands-free session: a field someone else wrote', () => {
  /** A draft, then an utterance in progress after it. */
  async function draftAndSpeech(view: ReturnType<typeof mount>) {
    field.current = 'draft'
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('did you'))
    field.current = 'draft did you'
  }

  it('a send that empties the field before its capture drained leaves it empty, keeps nothing and starts the next capture', async () => {
    const view = mount()
    await draftAndSpeech(view)
    act(() => voice.setTranscribing(true))
    act(() => voice.send())
    field.others('')
    act(() => voice.setTranscribing(false))
    await flush()
    expect(field.current).toBe('')
    expect(view.result.current.holding).toBe(false)
    expect(view.result.current.pulse).toBe(0)
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(view.result.current.open).toBe(true)
  })

  it('a capture a send ended that drains before the send empties the field leaves the field to the send', async () => {
    const view = mount()
    await draftAndSpeech(view)
    act(() => voice.setTranscribing(true))
    act(() => voice.send())
    act(() => voice.setTranscribing(false))
    await flush()
    expect(field.current).toBe('draft did you')
    expect(view.result.current.holding).toBe(false)
    expect(startVoice).toHaveBeenCalledTimes(2)
    // The send empties the field; the next utterance, written on that empty
    // field, takes the field back to it.
    field.others('')
    act(() => voice.setPartial('open Notes'))
    field.current = 'Kiro, open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(field.current).toBe('')
    expect(deliver).toHaveBeenCalledWith('open Notes')
  })

  it('words typed while the capture drains stay as typed, and nothing is kept for a press', async () => {
    const view = mount()
    await draftAndSpeech(view)
    act(() => voice.setTranscribing(true))
    act(() => voice.setRecording(false))
    field.others('draft did you, and the notes')
    act(() => voice.setTranscribing(false))
    await flush()
    expect(field.current).toBe('draft did you, and the notes')
    expect(view.result.current.holding).toBe(false)
    expect(startVoice).toHaveBeenCalledTimes(2)
    expect(view.result.current.open).toBe(true)
  })

  it('a field emptied during an utterance stays empty at its end, and nothing is judged', async () => {
    const view = mount()
    await draftAndSpeech(view)
    field.others('')
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(field.current).toBe('')
    expect(addressed).not.toHaveBeenCalled()
    expect(deliver).not.toHaveBeenCalled()
    expect(cutUtterance).toHaveBeenCalledTimes(1)
  })

  it('voice words written over a field someone else emptied are not the session\'s to take out', async () => {
    const view = mount()
    await draftAndSpeech(view)
    field.others('')
    field.current = 'see the game'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(field.current).toBe('see the game')
    expect(addressed).not.toHaveBeenCalled()
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(false)
  })

  it('words someone else wrote into the field are not judged as speech at the endpoint, the name included', async () => {
    const view = mount()
    await draftAndSpeech(view)
    field.others('Kiro, open Mail')
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(field.current).toBe('Kiro, open Mail')
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(false)
  })

  it('a close after someone else emptied the field leaves it empty', async () => {
    const view = mount()
    await draftAndSpeech(view)
    field.others('')
    act(() => { view.result.current.escape() })
    act(() => { view.result.current.escape() })
    expect(view.result.current.open).toBe(false)
    expect(cancelVoice).toHaveBeenCalledTimes(1)
    expect(field.current).toBe('')
  })

  it('words a send gave back join a field someone else wrote, at the utterance\'s end', async () => {
    const view = mount()
    await draftAndSpeech(view)
    act(() => { view.result.current.handBack('open Mail') })
    field.others('')
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(field.current).toBe('open Mail')
  })
})

describe('hands-free session: the agent\'s own voice across the stretches of a reply', () => {
  it('an echo that began in one stretch and ends during the next is still the agent\'s own voice, kept for a press', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Kiro Crew opened Notes for you.')
    startsPlaying(view, 'Kiro Crew opened Notes for you.')
    act(() => { vi.advanceTimersByTime(1_000) })
    stopsPlaying(view)
    act(() => { vi.advanceTimersByTime(200) })
    act(() => voice.setPartial('Kiro Crew opened Notes'))
    field.current = 'Kiro Crew opened Notes'
    act(() => { vi.advanceTimersByTime(800) })
    noteSpoken('Anything else?')
    startsPlaying(view, 'Anything else?')
    act(() => { vi.advanceTimersByTime(300) })
    field.current = 'Kiro Crew opened Notes for you'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(true)
  })
})

describe('hands-free session: a line still queued is not the voice\'s own sound', () => {
  const PLAYING = 'I found two windows.'
  const QUEUED = 'Next I will open Safari for you.'

  /** *PLAYING* plays, with *QUEUED* handed to synthesis after it. */
  async function queuedBehind(view: ReturnType<typeof mount>) {
    await openSession(view)
    noteSpoken(PLAYING)
    noteSpoken(QUEUED)
    startsPlaying(view, PLAYING)
  }

  it('an utterance over the reply whose words only a queued line holds is the person\'s: the name sends it', async () => {
    const view = mount()
    await queuedBehind(view)
    await say(view, 'Kiro, open Safari')
    expect(deliver).toHaveBeenCalledWith('open Safari')
    expect(view.result.current.holding).toBe(false)
  })

  it.each([
    ['while it plays', () => {}],
    ['in its tail, after it stopped', (view: ReturnType<typeof mount>) => { stopsPlaying(view); act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS - 100) }) }],
  ])('once that line played, the same words begun %s are its echo, kept for a press', async (_when, after) => {
    const view = mount()
    await queuedBehind(view)
    act(() => noteAudible(QUEUED))
    after(view)
    await say(view, 'Kiro, open Safari')
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(true)
  })

  it('a partial over the reply whose words only a queued line holds stops the reply', async () => {
    const view = mount()
    await queuedBehind(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(100) })
    act(() => voice.setPartial('open Safari'))
    act(() => { vi.advanceTimersByTime(BARGE_IN_SPEECH_MS - 100) })
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })
})

describe('hands-free session: barge-in over a reply', () => {
  async function overReply(view: ReturnType<typeof mount>, reply: string) {
    await openSession(view)
    noteSpoken(reply)
    startsPlaying(view, reply)
  }

  it(`speech that lasts ${BARGE_IN_SPEECH_MS} ms with words of its own stops the reply`, async () => {
    const view = mount()
    await overReply(view, 'Here is what I found about the weather.')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(100) })
    act(() => voice.setPartial('stop, open my mail'))
    act(() => { vi.advanceTimersByTime(BARGE_IN_SPEECH_MS - 101) })
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })

  it(`with no words yet it stops the reply ${BARGE_IN_STOP_MS} ms later`, async () => {
    const view = mount()
    await overReply(view, 'Here is what I found about the weather.')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS - 1) })
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })

  it('the reply\'s own words stop nothing', async () => {
    const view = mount()
    await overReply(view, 'Here is what I found about the weather.')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('what I found about the weather'))
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  it(`after ${ECHO_STRIKES} echoes speech stops no reply for the rest of the session`, async () => {
    const view = mount()
    await overReply(view, 'Here is what I found about the weather.')
    for (let i = 0; i < ECHO_STRIKES; i++) {
      act(() => voice.setLevel(BARGE_IN_LEVEL))
      act(() => voice.setPartial(i % 2 ? 'what I found' : 'about the weather'))
      act(() => voice.setLevel(0))
      act(() => voice.setPartial(''))
      act(() => { vi.advanceTimersByTime(1_000) })
    }
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('stop, open my mail'))
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  it('the reply\'s own words going on schedule a bounded number of checks', async () => {
    const view = mount()
    await overReply(view, 'Here is what I found about the weather.')
    const check = vi.spyOn(BargeIn.prototype, 'check')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('what I found about the weather'))
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(check.mock.calls.length).toBeLessThanOrEqual(3)
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(check.mock.calls.length).toBeLessThanOrEqual(5)
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  it('no reply playing, speech stops nothing', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('open my mail'))
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  describe('a long reply, its first sentence playing with nine queued after it', () => {
    const playing = 'Here is what I found about the weather.'
    async function longReply(view: ReturnType<typeof mount>) {
      await openSession(view)
      noteSpoken(playing)
      act(() => noteAudible(playing))
      for (let i = 1; i <= 9; i++) noteSpoken(`Then step number ${i} follows.`)
      act(() => { view.store.dispatch(setVoicePlaying(true)) })
    }

    it('the words of the sentence that plays are its own sound and stop nothing', async () => {
      const view = mount()
      await longReply(view)
      act(() => voice.setLevel(BARGE_IN_LEVEL))
      act(() => voice.setPartial('what I found about the weather'))
      act(() => { vi.advanceTimersByTime(2_000) })
      expect(fx.stopSpeaking).not.toHaveBeenCalled()
    })

    it(`they are still its own sound within ${ECHO_TAIL_MS} ms after it stopped`, async () => {
      const view = mount()
      await longReply(view)
      act(() => noteAudible('Then step number 1 follows.'))
      act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS) })
      act(() => voice.setLevel(BARGE_IN_LEVEL))
      act(() => voice.setPartial('what I found about the weather'))
      act(() => { vi.advanceTimersByTime(BARGE_IN_SPEECH_MS) })
      expect(fx.stopSpeaking).not.toHaveBeenCalled()
    })

    it('once it stopped and its echo tail passed, the same words are speech and stop the reply', async () => {
      const view = mount()
      await longReply(view)
      act(() => noteAudible('Then step number 1 follows.'))
      act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 1) })
      act(() => voice.setLevel(BARGE_IN_LEVEL))
      act(() => voice.setPartial('what I found about the weather'))
      act(() => { vi.advanceTimersByTime(2_000) })
      expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    })

    it('an utterance of its words that began while it played and ends after it is its echo, kept for a press', async () => {
      const view = mount()
      await longReply(view)
      act(() => voice.setLevel(BARGE_IN_LEVEL))
      act(() => voice.setPartial('what I found'))
      act(() => noteAudible('Then step number 1 follows.'))
      act(() => { vi.advanceTimersByTime(1_000) })
      act(() => voice.setPartial('what I found about the weather'))
      field.current = 'what I found about the weather'
      act(() => view.result.current.onEndpoint())
      await flush()
      expect(deliver).not.toHaveBeenCalled()
      expect(addressed).not.toHaveBeenCalled()
      expect(view.result.current.holding).toBe(true)
    })
  })
})

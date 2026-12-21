/**
 * When each utterance of the desktop agent's hands-free session began
 * (`useHandsFreeSession.ts`, `SpeechStart`), over a fake voice input: the
 * moment the echo rule, the follow-up windows and the addressee check's "spoke
 * lately" all read, from the capture level and not from when the words came,
 * also for an utterance already going when the last one's end came. Fake
 * timers drive every wait; the fake voice and the field are
 * `test/handsFreeSessionSetup.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { addressed, deliver, endHandsFreeSessionCase, field, flush, mount, openSession, replyPlayed, resetHandsFreeSessionCase, say, startsPlaying, stopsPlaying, voice } from '../../test/handsFreeSessionSetup'
import { noteReplyComplete, noteSpoken, noteVoiceIdle } from '../../lib/spokenLines'
import { BARGE_IN_LEVEL, BARGE_IN_QUIET_MS, ECHO_TAIL_MS, FOLLOW_UP_MS, SOUND_WITHOUT_WORDS_MS, SPEECH_ONSET_LEVEL } from './handsFree'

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

describe('hands-free session: when an utterance began', () => {
  it('each utterance begins at its own sound: the words right after a slowly said name are its follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(600) })
    await say(view, 'Kiro')
    act(() => { vi.advanceTimersByTime(300) })
    await say(view, 'open Notes')
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(addressed).not.toHaveBeenCalled()
  })

  /** An utterance said and over, then the next one's sound, still going,
   *  before the first one's words and end come: a decoder running behind
   *  sends them that late. */
  function overBeforeItsEndCame() {
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(400) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(700) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(600) })
  }

  it('the words after a name whose end came late, already going then, are its follow-up', async () => {
    const view = mount()
    await openSession(view)
    overBeforeItsEndCame()
    act(() => voice.setPartial('Kiro'))
    field.current = 'Kiro'
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    await flush()
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('an utterance already going when the last one\'s end came, begun before the question ended, is not a follow-up', async () => {
    const view = mount()
    await openSession(view)
    overBeforeItsEndCame()
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
    act(() => voice.setPartial('let me see'))
    field.current = 'let me see'
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    await flush()
    act(() => voice.setPartial('the second one'))
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenLastCalledWith('the second one', 'Which file should I open?', true)
    expect(deliver).not.toHaveBeenCalled()
  })

  it.each([
    ['gone quiet', 0],
    ['still going', BARGE_IN_LEVEL],
  ])('an utterance the server said had begun before the last end came, %s then, takes no question window; the next one does', async (_case, level) => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(400) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(400) })
    replyPlayed(view, 'Which file should I open?')
    // The next utterance's sound, then the last one's words and its late end.
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setLevel(level))
    act(() => { vi.advanceTimersByTime(BARGE_IN_QUIET_MS + 200) })
    act(() => voice.setPartial('let me see'))
    field.current = 'let me see'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    act(() => voice.setPartial('the second one'))
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    act(() => voice.setLevel(0))
    await flush()
    expect(addressed).toHaveBeenLastCalledWith('the second one', 'Which file should I open?', true)
    expect(deliver).not.toHaveBeenCalled()
    // The window is still the next utterance's.
    act(() => { vi.advanceTimersByTime(500) })
    await say(view, 'the third one')
    expect(deliver).toHaveBeenCalledWith('the third one')
  })

  it('the words after a bare name whose late end the server marked are its follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(400) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(700) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(BARGE_IN_QUIET_MS + 200) })
    act(() => voice.setPartial('Kiro'))
    field.current = 'Kiro'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a quick answer after a request said with a pause in it, whose end came after its silence, is a follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(400) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('Kiro, open Notes'))
    field.current = 'Kiro, open Notes'
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(700) })
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    await flush()
    expect(deliver).toHaveBeenCalledWith('open Notes')
    act(() => { vi.advanceTimersByTime(100) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenLastCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a partial its final took back ends at its boundary, which sends nothing: a quick answer to the next question is a follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('um'))
    act(() => voice.setPartial(''))
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(false)
    act(() => { vi.advanceTimersByTime(5_000) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(100) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  /** A reply that asks a question plays for 1 s, with the capture hearing
   *  sound over the speech level from 600 ms to 900 ms into it. */
  function questionWithSoundOverIt(view: ReturnType<typeof mount>) {
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(600) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(100) })
    stopsPlaying(view)
    act(() => noteVoiceIdle())
  }

  it('words that come after the voice stopped, of sound heard while it played, are its echo and not a follow-up', async () => {
    const view = mount()
    await openSession(view)
    questionWithSoundOverIt(view)
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
    act(() => voice.setPartial('should I open'))
    field.current = 'should I open'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    expect(view.result.current.holding).toBe(true)
  })

  it('with no sound at the speech level, words begin at the end of the last utterance, not when they came', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'Kiro, open Notes')
    expect(deliver).toHaveBeenCalledTimes(1)
    act(() => { vi.advanceTimersByTime(100) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(ECHO_TAIL_MS + 100) })
    act(() => voice.setPartial('should I open'))
    field.current = 'should I open'
    act(() => view.result.current.onEndpoint())
    await flush()
    // Begun before the question ended, so no follow-up takes it.
    expect(addressed).toHaveBeenCalledWith('should I open', 'Which file should I open?', true)
    expect(deliver).toHaveBeenCalledTimes(1)
  })

  it(`a sound that went quiet ${SOUND_WITHOUT_WORDS_MS / 1_000} s before any words leaves a quick answer a follow-up`, async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(100) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(SOUND_WITHOUT_WORDS_MS + 500) })
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    act(() => { vi.advanceTimersByTime(100) })
    await say(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  /** *words* said under the speech level: their sound reaches only
   *  `SPEECH_ONSET_LEVEL`, 300 ms before the words come. */
  async function sayQuietly(view: ReturnType<typeof mount>, words: string) {
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setPartial(words))
    field.current += words
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    act(() => voice.setLevel(0))
    await flush()
  }

  it('a quiet answer within the window, under the level that stops a reply, is a follow-up', async () => {
    const view = mount()
    await openSession(view)
    act(() => { vi.advanceTimersByTime(5_000) })
    replyPlayed(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(200) })
    await sayQuietly(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a quiet utterance begun while the question played is not a follow-up', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    act(() => { vi.advanceTimersByTime(600) })
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    act(() => { vi.advanceTimersByTime(400) })
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    act(() => { vi.advanceTimersByTime(300) })
    act(() => voice.setPartial('the second one'))
    field.current = 'the second one'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('the second one', 'Which file should I open?', true)
    expect(deliver).not.toHaveBeenCalled()
  })

  it(`a quiet sound that went quiet ${SOUND_WITHOUT_WORDS_MS / 1_000} s before any words leaves a quiet answer a follow-up`, async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    act(() => { vi.advanceTimersByTime(100) })
    act(() => voice.setLevel(0))
    act(() => { vi.advanceTimersByTime(SOUND_WITHOUT_WORDS_MS + 500) })
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    act(() => { vi.advanceTimersByTime(100) })
    await sayQuietly(view, 'the second one')
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(addressed).not.toHaveBeenCalled()
  })

  it('the decision model hears that the agent spoke lately from when the utterance began, not when it ended', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Done.')
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS - 500) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => { vi.advanceTimersByTime(1_000) })
    act(() => voice.setPartial('thanks a lot'))
    field.current = 'thanks a lot'
    act(() => { vi.advanceTimersByTime(500) })
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(addressed).toHaveBeenCalledWith('thanks a lot', 'Done.', true)
  })
})

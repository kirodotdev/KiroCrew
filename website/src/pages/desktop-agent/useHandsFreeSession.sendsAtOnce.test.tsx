/**
 * The hands-free session's rule (`useHandsFreeSession.ts`): the person opened it, so what is said in
 * it is sent as it ends. Only the agent's own voice is not: it is dropped, and the ghost pulses once.
 * The fake voice is `test/handsFreeSessionSetup.tsx`'s, and fake timers measure each wait.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { deliver, disarmForSend, endHandsFreeSessionCase, field, flush, mount, openSession, replyPlayed, resetHandsFreeSessionCase, say, startsPlaying, stopsPlaying, stopVoice, voice } from '../../test/handsFreeSessionSetup'
import { noteReplyComplete, noteSpoken, noteVoiceIdle, noteWords, PERSON_WAIT_MS, personPauses } from '../../lib/spokenLines'
import { BARGE_IN_LEVEL, ECHO_TAIL_MS, LATE_WORDS_MS, ROLL_AFTER_MS, ROLL_LATEST_MS, SOUND_WITHOUT_WORDS_MS, SPEECH_ONSET_LEVEL } from './handsFree'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  vi.setSystemTime(new Date('2026-01-01T12:00:00Z'))
  resetHandsFreeSessionCase()
})

afterEach(() => {
  vi.useRealTimers()
  endHandsFreeSessionCase()
})

const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

/** Say *words* and return how long after their end they were sent, or null within 10 s. */
async function sentAfter(view: ReturnType<typeof mount>, words: string): Promise<number | null> {
  const ended = Date.now()
  await say(view, words)
  for (let ms = 0; ms < 10_000; ms += 50) {
    if (deliver.mock.calls.some(([sent]) => sent === words)) return Date.now() - ended
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
  }
  return null
}

describe('hands-free session: everything said is sent', () => {
  it('sends each sentence 0 ms after its end, whenever it is said', async () => {
    const view = mount()
    await openSession(view)
    // A pause in a request (0.8 s, 2 s) or a long one after it: each phrase goes by itself, and the panel joins them.
    const waits = []
    for (const [pause, words] of [[0, 'open Notes'], [800, 'and Mail'], [2_000, 'no, not that one'], [60_000, 'hero, make it bigger'], [LATE_WORDS_MS + 1, '打开我的邮件']] as const) {
      wait(pause)
      waits.push(await sentAfter(view, words))
    }
    expect(waits).toEqual([0, 0, 0, 0, 0])
    expect(view.result.current.pulse).toBe(0)
  })

  it('sends what is said over a reply, in words of its own', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('The weather in Seattle is rainy today.')
    startsPlaying(view, 'The weather in Seattle is rainy today.')
    wait(1_000)
    expect(await sentAfter(view, 'stop and open Notes')).toBe(0)
  })

  it('a voice too quiet for the level meter is sent too, also just after a reply', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'I opened the first file.')
    wait(1_000)
    act(() => voice.setPartial('make it bigger'))
    field.current = 'make it bigger'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['make it bigger']])
  })

  it('words the end of a long capture cut off are sent, not kept', async () => {
    const view = mount()
    await openSession(view)
    await act(async () => { vi.advanceTimersByTime(ROLL_AFTER_MS - 1_000) })
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('and then the other'))
    field.current = 'and then the other'
    await act(async () => { vi.advanceTimersByTime(ROLL_LATEST_MS - ROLL_AFTER_MS + 1_000) })
    await flush()
    expect(stopVoice).toHaveBeenCalledTimes(1)
    expect(disarmForSend).not.toHaveBeenCalled()
    expect(deliver.mock.calls).toEqual([['and then the other']])
  })
})

describe('hands-free session: the agent\'s own voice is never sent by itself', () => {
  const LINE = 'The weather in Seattle is rainy today.'

  it('also when a noise that began before the reply dates its words', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(1_000)
    noteSpoken(LINE)
    startsPlaying(view, LINE)
    wait(2_000)
    act(() => voice.setPartial('weather in Seattle is rainy'))
    field.current = 'weather in Seattle is rainy'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.pulse).toBe(1)
  })

  it.each([[2_900, 0], [LATE_WORDS_MS + ECHO_TAIL_MS + 1, 1]])('also when no sound dates its words, which come %i ms after it: sent %i times', async (late, sent) => {
    const view = mount()
    await openSession(view)
    noteSpoken(LINE)
    startsPlaying(view, LINE)
    wait(2_000)
    stopsPlaying(view)
    wait(late)
    act(() => voice.setPartial('weather in Seattle is rainy'))
    field.current = 'weather in Seattle is rainy'
    act(() => view.result.current.onEndpoint())
    await flush()
    // Nothing of the voice comes later than that: it is the person who says them.
    expect(deliver).toHaveBeenCalledTimes(sent)
  })

  it('also when all of a long reply comes back as one phrase', async () => {
    const view = mount()
    await openSession(view)
    // Each line has words of its own, so the last ones alone say little of the phrase.
    const lines = Array.from({ length: 16 }, (_, n) => `alpha${n} beta${n} gamma${n} delta${n}.`)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    for (const line of lines) {
      noteSpoken(line)
      startsPlaying(view, line)
      wait(2_000)
    }
    act(() => voice.setPartial(lines.join(' ')))
    field.current = lines.join(' ')
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a question another reply followed has no answer: that reply\'s echo is dropped', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which file should I open?')
    wait(1_000)
    noteSpoken(LINE)
    startsPlaying(view, LINE)
    wait(1_000)
    await say(view, 'weather in Seattle is rainy')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a quiet answer right after a question goes unless it is the whole question, or words of a line before it', async () => {
    for (const [lines, words, sent] of [[['Notes or Mail?'], 'Mail', true], [['Notes or Mail?'], 'notes or mail', false], [['I opened Mail.'], 'Mail', false], [['Open Notes.', 'Which file should I read next?'], 'open notes', false], [['Open 2 files?'], 'two', true], [['Open 2 files?'], 'open two files', false], [['Send it?'], "Don't send it", true], [['Send it?'], 'Yes, send it', true], [['Send it?'], 'send it', false], [['I can send it now.', 'Send it?'], "Don't send it", true], [['发送吗？'], '不要发送', true], [['发送吗？'], '发送', true], [['发送吗？'], '发送吗', false]] as const) {
      const view = mount()
      await openSession(view)
      noteWords('Open 2 files?', 'Open two files?')
      replyPlayed(view, ...lines)
      wait(1_000)
      act(() => voice.setPartial(words))
      field.current = words
      act(() => view.result.current.onEndpoint())
      await flush()
      expect(deliver.mock.calls).toEqual(sent ? [[words]] : [])
      expect(view.result.current.pulse).toBe(sent ? 0 : 1)
      view.unmount()
      resetHandsFreeSessionCase()
    }
  })

  it('useHandsFreeSession: words that two lines before a question hold between them are an answer, and those of one line its echo', async () => {
    for (const [words, sent] of [['Open Mail', true], ['Kiro Crew', true], ['Mail is ready', false], ['I can open', false]] as const) {
      const view = mount()
      await openSession(view)
      replyPlayed(view, 'I can open Notes.', 'Mail is ready.', 'Which one?')
      wait(1_000)
      act(() => voice.setPartial(words))
      field.current = words
      act(() => view.result.current.onEndpoint())
      await flush()
      expect(deliver.mock.calls).toEqual(sent ? [[words]] : [])
      view.unmount()
      resetHandsFreeSessionCase()
    }
  })

  it('useHandsFreeSession: a question is not answered in a later session, so the name alone sends nothing there', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which app?')
    wait(1_000)
    act(() => view.result.current.close())
    await flush()
    await openSession(view)
    act(() => voice.setPartial('Kiro Crew'))
    field.current = 'Kiro Crew'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a part of a question whose words came while it was read is its echo, though its endpoint comes after', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Notes or Mail?')
    noteReplyComplete()
    startsPlaying(view, 'Notes or Mail?')
    wait(600)
    act(() => voice.setPartial('Mail'))
    wait(300)
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    wait(300)
    field.current = 'Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.pulse).toBe(1)
  })

  it('a part of a question that began, as the endpoint before it said, while the question was read is its echo', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Notes or Mail?')
    noteReplyComplete()
    startsPlaying(view, 'Notes or Mail?')
    act(() => voice.setPartial('first some other matter'))
    field.current = 'first some other matter'
    act(() => view.result.current.onEndpoint(true))
    wait(300)
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    wait(300)
    act(() => voice.setPartial('Mail'))
    field.current = 'Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['first some other matter']])
    expect(view.result.current.pulse).toBe(1)
  })

  it('a line that begins to play once the words had come is not what they repeat', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('I closed the file.')
    startsPlaying(view, 'I closed the file.')
    wait(300)
    act(() => voice.setPartial('Mail'))
    wait(300)
    startsPlaying(view, 'Now I look at Mail.')
    wait(300)
    field.current = 'Mail'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['Mail']])
  })

  it('an echo that comes as the third of three late phrases is still one', async () => {
    const view = mount()
    await openSession(view)
    wait(1_000)
    replyPlayed(view, 'I will open Notes.')
    wait(1_000)
    for (const words of ['some other matter', 'and one more']) {
      act(() => voice.setPartial(words))
      field.current = words
      act(() => view.result.current.onEndpoint(true))
      wait(300)
    }
    act(() => voice.setPartial('I will open Notes'))
    field.current = 'I will open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls.map(([words]) => words)).toEqual(['some other matter', 'and one more'])
  })

  it.each([[20_000, true], [3_000, false]])('words that began before the endpoint of a phrase %i ms long are compared with what played up to 8 s before they came (sent: %s)', async (long, sent) => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'I will open Notes.')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('first some other matter'))
    wait(long)
    field.current = 'first some other matter'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setLevel(0))
    // The meter hears the second phrase start.
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls.map(([words]) => words)).toEqual(['first some other matter', ...(sent ? ['open Notes'] : [])])
  })

  it('an answer begun just after a question goes, though it repeats its words; after any other line the same words are the echo', async () => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, 'Which should I open, Notes or Mail?')
    wait(ECHO_TAIL_MS - 100)
    await say(view, 'Mail')
    replyPlayed(view, 'I can open Mail.')
    wait(ECHO_TAIL_MS - 100)
    await say(view, 'open Mail')
    expect(deliver.mock.calls).toEqual([['Mail']])
    expect(view.result.current.pulse).toBe(1)
  })

  it('words that come after the voice stopped, of sound heard while it played, are its echo, also after a question', async () => {
    const view = mount()
    await openSession(view)
    noteSpoken('Which file should I open?')
    noteReplyComplete()
    startsPlaying(view, 'Which file should I open?')
    wait(600)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(300)
    act(() => voice.setLevel(0))
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    wait(ECHO_TAIL_MS + 100)
    act(() => voice.setPartial('should I open'))
    field.current = 'should I open'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
  })

  it('also when the server says that they began before the last utterance ended', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('let me see'))
    wait(300)
    act(() => voice.setLevel(0))
    noteSpoken(LINE)
    startsPlaying(view, LINE)
    wait(1_000)
    stopsPlaying(view)
    wait(3_000)
    field.current = 'let me see'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    wait(100)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('weather in Seattle is rainy'))
    field.current = 'weather in Seattle is rainy'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver.mock.calls).toEqual([['let me see']])
  })
})

describe('hands-free session: a reply waits for the person', () => {
  it('while a phrase is in progress, until its end', async () => {
    const view = mount()
    await openSession(view)
    expect(personPauses()).toBeNull()
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('and also'))
    const began = vi.fn()
    void personPauses()?.then(began)
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
    expect(began).not.toHaveBeenCalled()
    field.current = 'and also Mail'
    act(() => voice.setLevel(0))
    act(() => view.result.current.onEndpoint())
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(began).toHaveBeenCalledTimes(1)
  })

  it('while a second phrase the recognizer has reported is still too quiet to hear', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    const began = vi.fn()
    void personPauses()?.then(began)
    expect(personPauses()).not.toBeNull()
    field.current = 'and Mail'
    act(() => view.result.current.onEndpoint())
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(began).toHaveBeenCalledTimes(1)
  })

  it('not for a noise the recognizer took for the next phrase, once no word of it came', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    wait(SOUND_WITHOUT_WORDS_MS - 1)
    expect(personPauses()).not.toBeNull()
    wait(1)
    expect(personPauses()).toBeNull()
    // Its words, when they come after all, count from then on.
    act(() => voice.setPartial('and Mail'))
    expect(personPauses()).not.toBeNull()
  })

  it('while a voice too quiet to stop a reply is heard, before its first words come', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel((SPEECH_ONSET_LEVEL + BARGE_IN_LEVEL) / 2))
    expect(personPauses()).not.toBeNull()
  })

  it('no longer than its limit though the looks come late', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setPartial('and also'))
    const began = vi.fn()
    void personPauses()?.then(began)
    // A busy page looks again only after the time is up.
    vi.setSystemTime(Date.now() + PERSON_WAIT_MS)
    await act(async () => { await vi.advanceTimersByTimeAsync(200) })
    expect(began).toHaveBeenCalledWith(false)
  })

  it('no longer than its limit when a noise never stops, and not at all once the session closes', async () => {
    const view = mount()
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    const began = vi.fn()
    void personPauses()?.then(began)
    await act(async () => { await vi.advanceTimersByTimeAsync(PERSON_WAIT_MS - 100) })
    expect(began).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(began).toHaveBeenCalledTimes(1)
    act(() => view.result.current.close())
    expect(personPauses()).toBeNull()
  })
})

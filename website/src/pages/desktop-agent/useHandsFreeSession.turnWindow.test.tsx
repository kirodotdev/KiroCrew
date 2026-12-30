/**
 * The hands-free session's turn window (`useHandsFreeSession.ts`): with no
 * decision model to judge it, the first sentence after the person started
 * listening and the next one after a whole reply go to the agent without its
 * name. One sentence per window, for `FOLLOW_UP_MS`, after the echo rule; with
 * a model, its answer decides. The fake voice is `test/handsFreeSessionSetup.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { addressed, deliver, endHandsFreeSessionCase, fake, field, flush, mount, openSession, replyPlayed, resetHandsFreeSessionCase, say, settleStart, startsPlaying, startVoice, stopsPlaying, voice } from '../../test/handsFreeSessionSetup'
import { noteReplyComplete, noteSpoken, noteVoiceCut, noteVoiceIdle } from '../../lib/spokenLines'
import { BARGE_IN_LEVEL, ECHO_TAIL_MS, FOLLOW_UP_MS, SOUND_WITHOUT_WORDS_MS, SPEECH_ONSET_LEVEL } from './handsFree'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  vi.setSystemTime(new Date('2026-01-01T12:00:00Z'))
  resetHandsFreeSessionCase()
  addressed.mockResolvedValue('unjudged')
})

afterEach(() => {
  vi.useRealTimers()
  addressed.mockRestore()
  endHandsFreeSessionCase()
})

const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

/** A session whose first window has run out. */
async function longOpen() {
  const view = mount()
  await openSession(view)
  wait(FOLLOW_UP_MS + 1)
  return view
}

describe('hands-free session: the first sentence after the person starts listening', () => {
  it.each(['open Notes', 'hero, open Notes', '打开我的邮件'])('"%s" goes to the agent without the name when no decision model judged it', async words => {
    const view = mount()
    await openSession(view)
    await say(view, words)
    expect(deliver).toHaveBeenCalledWith(words)
    expect(view.result.current.holding).toBe(false)
  })

  it('takes one sentence: the second one is held', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual([['open Notes']])
    expect(view.result.current.heard).toBe('did you see the game')
  })

  it('a sentence said with the name uses it up too', async () => {
    const view = mount()
    await openSession(view)
    await say(view, 'Kiro, open Notes')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual([['open Notes']])
  })

  it.each(['the start', 'a reply'])('a sentence the person sent from the field uses up the window of %s', async opened => {
    const view = opened === 'the start' ? mount() : await longOpen()
    if (opened === 'the start') await openSession(view)
    else replyPlayed(view, 'I opened Notes.')
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('open Notes'))
    field.current += 'open Notes'
    // The panel's send takes the field, then ends the capture.
    field.others('')
    act(() => voice.send())
    act(() => voice.setPartial(''))
    act(() => voice.setLevel(0))
    await flush()
    await say(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.heard).toBe('did you see the game')
  })

  it(`counts from the moment it listens, for ${FOLLOW_UP_MS / 1_000} s`, async () => {
    fake.startOutcome = 'defer'
    const view = mount()
    await openSession(view)
    wait(FOLLOW_UP_MS)
    await act(async () => { settleStart() })
    wait(FOLLOW_UP_MS)
    await say(view, 'open Notes')
    expect(deliver).toHaveBeenCalledWith('open Notes')
  })

  it('a sentence that begins later is held', async () => {
    const view = await longOpen()
    await say(view, 'open Notes')
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.heard).toBe('open Notes')
  })

  it.each([[1_000, 1], [FOLLOW_UP_MS + 1, 0]])('a voice too quiet for the level meter counts by when its words came: after %i ms, %i sent', async (ms, sent) => {
    const view = mount()
    fake.startOutcome = 'defer'
    await openSession(view)
    wait(60)
    await act(async () => { settleStart() })
    wait(ms)
    act(() => voice.setPartial('open'))
    field.current = 'open'
    wait(1_000)
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledTimes(sent)
  })

  it.each([[1_000, 1], [12_000, 0]])('a speech model still loading: what was said %i ms after the start goes out %i times', async (ms, sent) => {
    const view = mount()
    act(() => voice.setLoading(true))
    await openSession(view)
    wait(ms)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(1_000)
    act(() => voice.setLevel(0))
    wait(20_000)
    act(() => voice.setLoading(false))
    wait(500)
    act(() => voice.setPartial('open Notes'))
    field.current = 'open Notes'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledTimes(sent)
  })

  it.each([BARGE_IN_LEVEL, SPEECH_ONSET_LEVEL])('a sound while the speech model loads does not date what is said at level %f once it is ready', async level => {
    const view = mount()
    act(() => voice.setLoading(true))
    await openSession(view)
    wait(1_000)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(100)
    act(() => voice.setLevel(0))
    wait(20_000)
    act(() => voice.setLoading(false))
    wait(1_000)
    act(() => voice.setLevel(level))
    act(() => voice.setPartial('did you'))
    field.current = 'did you see the game'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
  })

  it.each(['the start', 'a question'])('a noise that never stops does not keep the window of %s open for words said later', async opened => {
    const view = mount()
    await openSession(view)
    if (opened === 'a question') replyPlayed(view, 'When should I send it?')
    wait(1_000)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(29_000)
    act(() => voice.setPartial('did you see'))
    field.current = 'did you see the game'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    expect(view.result.current.heard).toBe('did you see the game')
  })

  it('a quiet request that repeats the words of the reply this start cut off is not its echo once the microphone opened late', async () => {
    fake.startOutcome = 'defer'
    const view = mount()
    noteSpoken('I opened Notes for you.')
    startsPlaying(view, 'I opened Notes for you.')
    noteVoiceCut()
    stopsPlaying(view)
    wait(100)
    await openSession(view)
    wait(ECHO_TAIL_MS + 1_000)
    await act(async () => { settleStart() })
    act(() => voice.setPartial('opened Notes'))
    field.current = 'opened Notes for you'
    act(() => view.result.current.onEndpoint())
    await flush()
    expect(deliver).toHaveBeenCalledWith('opened Notes for you')
  })

  it.each(['none', 'act'] as const)('with a decision model, its answer decides: %s', async answer => {
    addressed.mockResolvedValue(answer)
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    expect(deliver).toHaveBeenCalledTimes(answer === 'act' ? 1 : 0)
  })

  it('a capture the session starts by itself opens no window', async () => {
    fake.canCut = false
    const view = await longOpen()
    await say(view, 'did you see the game')
    expect(startVoice).toHaveBeenCalledTimes(2)
    await say(view, 'it was close')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('the end of a reply this start cut off is not the first sentence', async () => {
    const view = mount()
    noteSpoken('Kiro Crew opened Notes for you.')
    startsPlaying(view, 'Kiro Crew opened Notes for you.')
    noteVoiceCut()
    stopsPlaying(view)
    await openSession(view)
    wait(ECHO_TAIL_MS - 100)
    await say(view, 'opened Notes for you')
    expect(deliver).not.toHaveBeenCalled()
    expect(addressed).not.toHaveBeenCalled()
    await say(view, 'open Mail')
    expect(deliver.mock.calls).toEqual([['open Mail']])
  })

  it('an echo whose end came once the person had begun leaves the first sentence its window', async () => {
    const view = mount()
    noteSpoken('I opened Notes for you.')
    startsPlaying(view, 'I opened Notes for you.')
    noteVoiceCut()
    stopsPlaying(view)
    await openSession(view)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('opened Notes for you'))
    field.current = 'opened Notes for you'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    await say(view, 'open Mail')
    expect(deliver.mock.calls).toEqual([['open Mail']])
  })

  it('a check still out when the session closes sends nothing', async () => {
    let answer: (v: 'unjudged') => void = () => {}
    addressed.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const view = mount()
    await openSession(view)
    await say(view, 'open Notes')
    act(() => view.result.current.close())
    await act(async () => { answer('unjudged') })
    expect(deliver).not.toHaveBeenCalled()
  })
})

describe('hands-free session: the next sentence after a reply', () => {
  it('goes to the agent without the name, whatever the reply ended with, and the one after it is held', async () => {
    const view = await longOpen()
    replyPlayed(view, 'I opened Notes.')
    wait(FOLLOW_UP_MS - 1_000)
    await say(view, 'now open Mail')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual([['now open Mail']])
  })

  it('a sentence that begins later is held', async () => {
    const view = await longOpen()
    replyPlayed(view, 'I opened Notes.')
    wait(FOLLOW_UP_MS + 1)
    await say(view, 'now open Mail')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a reply that was stopped opens no window', async () => {
    const view = await longOpen()
    noteSpoken('I opened Notes.')
    noteReplyComplete()
    startsPlaying(view, 'I opened Notes.')
    noteVoiceCut()
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    await say(view, 'now open Mail')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('the reply\'s own words are held and leave the window to the person', async () => {
    const view = await longOpen()
    replyPlayed(view, 'Kiro Crew opened Notes for you.')
    wait(ECHO_TAIL_MS - 100)
    await say(view, 'opened Notes for you')
    expect(deliver).not.toHaveBeenCalled()
    await say(view, 'now open Mail')
    expect(deliver.mock.calls).toEqual([['now open Mail']])
  })

  it('a sentence said before a late end of the turn was the next one: the one after it is held', async () => {
    const view = await longOpen()
    noteSpoken('I opened Notes.')
    startsPlaying(view, 'I opened Notes.')
    stopsPlaying(view)
    act(() => noteVoiceIdle())
    wait(600)
    await say(view, 'thank you')
    wait(2_000)
    noteReplyComplete()
    act(() => noteVoiceIdle())
    await say(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
  })

  /** *words* in a voice too quiet for the level meter. */
  async function sayQuietly(view: Awaited<ReturnType<typeof longOpen>>, words: string) {
    act(() => voice.setPartial(words))
    field.current += words
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    await flush()
  }

  it.each([[3_000, 1], [1_000, 0]])('a voice too quiet for the level meter uses the window up: words %i ms after the reply go out %i times, the next ones never', async (ms, sent) => {
    const view = await longOpen()
    replyPlayed(view, 'I opened Notes.')
    wait(ms)
    await sayQuietly(view, 'now open Mail')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual(sent ? [['now open Mail']] : [])
  })

  it('a noise before the reply ended does not date a quiet sentence after it', async () => {
    const view = await longOpen()
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(100)
    act(() => voice.setLevel(0))
    replyPlayed(view, 'I opened Notes.')
    wait(3_000)
    await sayQuietly(view, 'now open Mail')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual([['now open Mail']])
  })

  it.each([['I can open Notes.', 3_000], ['What now?', 1_000]])('a quiet request with the name uses up the window of "%s"', async (reply, ms) => {
    const view = await longOpen()
    replyPlayed(view, reply)
    wait(ms)
    await sayQuietly(view, 'Kiro, open Notes')
    await say(view, 'did you see the game')
    expect(deliver.mock.calls).toEqual([['open Notes']])
  })

  it.each([['Which file should I open?', 'the second one'], ['Notes or Mail?', 'Mail']])('a quiet answer to "%s" goes before the check: %s', async (question, words) => {
    const view = await longOpen()
    replyPlayed(view, question)
    wait(SOUND_WITHOUT_WORDS_MS + 200)
    await sayQuietly(view, words)
    expect(deliver).toHaveBeenCalledWith(words)
    expect(addressed).not.toHaveBeenCalled()
  })

  it('a sentence that began before the last one\'s late end uses up the window of a statement', async () => {
    const view = await longOpen()
    replyPlayed(view, 'I opened Notes.')
    wait(500)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('let me see'))
    field.current += 'let me see'
    act(() => view.result.current.onEndpoint(true))
    act(() => voice.setPartial(''))
    await flush()
    deliver.mockClear()
    await say(view, 'the second one')
    await say(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a quiet sentence long after a question is not its answer, whatever ended in between', async () => {
    const view = await longOpen()
    replyPlayed(view, 'When should I send it?')
    wait(1_000)
    await sayQuietly(view, 'tomorrow')
    deliver.mockClear()
    wait(30_000)
    await sayQuietly(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('the reply\'s own words that come late are not a request and leave the window to the person', async () => {
    const view = await longOpen()
    replyPlayed(view, 'Kiro Crew opened Notes for you.')
    wait(SOUND_WITHOUT_WORDS_MS + ECHO_TAIL_MS + 500)
    await sayQuietly(view, 'opened Notes for you')
    expect(deliver).not.toHaveBeenCalled()
    await say(view, 'now open Mail')
    expect(deliver.mock.calls).toEqual([['now open Mail']])
  })

  it('a sentence that began before the reply ended is held and leaves the window to the next', async () => {
    const view = await longOpen()
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    act(() => voice.setPartial('did you'))
    field.current = 'did you'
    wait(1_000)
    replyPlayed(view, 'I opened Notes.')
    wait(1_000)
    field.current = 'did you see it'
    act(() => view.result.current.onEndpoint())
    act(() => voice.setPartial(''))
    act(() => voice.setLevel(0))
    await flush()
    expect(deliver).not.toHaveBeenCalled()
    await say(view, 'now open Mail')
    expect(deliver.mock.calls).toEqual([['now open Mail']])
  })

  it('with a decision model, its none holds the sentence', async () => {
    addressed.mockResolvedValue('none')
    const view = await longOpen()
    replyPlayed(view, 'I opened Notes.')
    await say(view, 'did you see the game')
    expect(deliver).not.toHaveBeenCalled()
  })
})

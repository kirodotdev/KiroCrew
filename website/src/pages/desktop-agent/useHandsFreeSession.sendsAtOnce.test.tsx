/**
 * The hands-free session's rule (`useHandsFreeSession.ts`): the person opened it, so what is said in
 * it is sent as it ends. Only the agent's own voice is not: it is dropped, and the ghost pulses once.
 * The fake voice is `test/handsFreeSessionSetup.tsx`'s, and fake timers measure each wait.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { deliver, disarmForSend, endHandsFreeSessionCase, field, flush, fx, mount, openSession, replyPlayed, resetHandsFreeSessionCase, say, startsPlaying, stopsPlaying, stopVoice, voice } from '../../test/handsFreeSessionSetup'
import { noteReplyComplete, noteSpoken, noteVoiceCut, noteVoiceIdle, noteWords, PERSON_WAIT_MS, personPauses } from '../../lib/spokenLines'
import { BARGE_IN_LEVEL, BARGE_IN_SPEECH_MS, BARGE_IN_STOP_MS, ECHO_TAIL_MS, LATE_WORDS_MS, ROLL_AFTER_MS, ROLL_LATEST_MS, SOUND_WITHOUT_WORDS_MS, SPEECH_ONSET_LEVEL } from './handsFree'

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

  /** A reply of *lines* is read to its end, 3 s each. */
  const readsAloud = (view: ReturnType<typeof mount>, lines: readonly string[]) => {
    for (const line of lines) {
      noteSpoken(line)
      if (line === lines.at(-1)) noteReplyComplete()
      startsPlaying(view, line)
      wait(3_000)
    }
    stopsPlaying(view)
    act(() => noteVoiceIdle())
  }
  /** *words* come and end now; the recognizer says that their sound began at *began*. */
  const hears = async (view: ReturnType<typeof mount>, words: string, began?: number, nextBegan = false) => {
    act(() => voice.setPartial(words))
    field.current = words
    act(() => view.result.current.onEndpoint(nextBegan, began))
    await flush()
  }

  // Each line has words of its own, so the last 8 s of them say little of the phrase.
  const LONG = Array.from({ length: 16 }, (_, n) => `alpha${n} beta${n} gamma${n} delta${n}.`)
  const ALL = LONG.join(' ')
  const SEND = 'Send the final report to everyone on the list.'
  const FOLDER = ['The requested file is in your folder.', 'Open it now?']
  const NOTES = 'I found your notes in the shared project folder under meeting minutes.'
  const REPORT = ['Your weekly report is now ready.', 'Both files appear under Recent Documents.']
  const BACKUP = 'I found the backup you requested from 2026 and it is ready for you to open now.'
  const CANCEL = 'Please cancel my upcoming meeting with Alex.'
  it.each<[string, readonly string[], string, string | null]>([
    ['all of it at once', LONG, ALL, null],
    ['all of it, some words misheard', LONG, ALL.replace('beta3 gamma3', 'better grandma').replace('delta9', ''), null],
    ['the person\'s words behind it', LONG, `${ALL} Make it red`, 'Make it red'],
    ['a number under zero behind it', LONG, `${ALL} -5`, '-5'],
    ['only words of the person, which it said long before', LONG, 'alpha1 beta1 gamma2 delta5', 'alpha1 beta1 gamma2 delta5'],
    ['a line and its opposite', [SEND], `${SEND} Do not send the final report to everyone on the list.`, 'Do not send the final report to everyone on the list.'],
    ['a line and the opposite of one before it', ['Send the report to everyone.', 'Done.'], 'Done. Do not send the report to everyone.', 'Do not send the report to everyone.'],
    ['the same, but the voice read on', ['Send the report to everyone.', 'Done.', 'The next file is open.'], 'Done. Do not send the report to everyone.', null],
    ['a statement and its question', FOLDER, FOLDER.join(' '), null],
    ['a statement, its question and the answer', FOLDER, `${FOLDER.join(' ')} No.`, 'No.'],
    ['a part of a line and a request', [NOTES], 'I found your notes in the shared project folder. Cancel tomorrow\'s meeting.', null],
    ['a line heard as two sentences, one of them wrongly', ['If you want to keep these changes, press Save.'], 'If you want to keep the changes. Press Save.', null],
    ['a request between two lines', REPORT, `${REPORT[0]} ${CANCEL} ${REPORT[1]}`, `${CANCEL} ${REPORT[1]}`],
    ['a line with its number in words', [BACKUP], BACKUP.replace('2026', 'two thousand twenty six'), null],
    ['a line whose end is there twice', ['The meeting is at noon.'], 'The meeting is at noon at noon.', null],
  ])('also when the recognizer kept a reply it hardly heard, and then gives %s', async (_what, lines, words, sent) => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    readsAloud(view, lines)
    wait(ECHO_TAIL_MS + 1)
    await hears(view, words, began)
    expect(deliver.mock.calls).toEqual(sent === null ? [] : [[sent]])
    expect(view.result.current.pulse).toBe(sent === null ? 1 : 0)
  })

  // A numbered list, as text-to-speech reads it. What it heard back was the first of them.
  const LIST = ['1, Pull weeds.', '2, Sunday.', '3, Mow the grass.']
  it.each<[string, number, number | 'told' | 'stopped', string, string | null]>([
    ['its first item heard wrongly is not sent', 1, 100, 'One, poweeds.', null],
    ['nor where only the recognizer tells when it began', 1, 'told', 'One, poweeds.', null],
    ['what the person says behind it goes, all of it', 1, 100, 'One, poweeds. Make it red.', 'One, poweeds. Make it red.'],
    ['what began in the middle of it goes', 1, 900, 'One, poweeds.', 'One, poweeds.'],
    ['what the person says over it goes, as it was stopped', 1, 'stopped', 'One, poweeds.', 'One, poweeds.'],
    ['a correction that begins as the next item does goes', 2, 100, 'No, Sunday.', 'No, Sunday.'],
    ['so does the number of an item, as it ends', 2, 1_900, 'Two.', 'Two.'],
  ])('a list read aloud: %s', async (_what, count, when, words, sent) => {
    const view = mount()
    await openSession(view)
    let began = 0
    LIST.slice(0, count).forEach((line, n) => {
      noteWords(line, `${['one', 'two', 'three'][n]}${line.slice(1)}`, 'reading')
      noteSpoken(line)
      startsPlaying(view, line)
      const at = typeof when === 'number' ? when : 100
      wait(at)
      began = Date.now()
      if (n === count - 1 && when !== 'told') act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
      wait(2_000 - at)
      if (when === 'stopped') noteVoiceCut(true)
      stopsPlaying(view)
    })
    act(() => voice.setLevel(0))
    await hears(view, words, when === 'told' ? began : undefined)
    expect(deliver.mock.calls).toEqual(sent === null ? [] : [[sent]])
  })

  it('nor where its words come long after a sound too soft for the meter', async () => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    noteWords(LIST[0], 'one, Pull weeds.', 'reading')
    startsPlaying(view, LIST[0])
    wait(2_000)
    startsPlaying(view, 'The first of them is the longest.')
    wait(LATE_WORDS_MS)
    await hears(view, 'One, poweeds.', began)
    expect(deliver).not.toHaveBeenCalled()
  })

  it.each([
    ['once its words are there, and goes on', 400, true],
    ['once its words are there, and only for a moment', 100, true],
    ['and its words come with its end', 400, false],
  ])('nor where the person begins to speak %s; what they say goes', async (_what, ms, shown) => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    noteWords(LIST[0], 'one, Pull weeds.', 'reading')
    startsPlaying(view, LIST[0])
    wait(1_000)
    act(() => voice.setPartial(shown ? 'One, poweeds.' : 'One, pow'))
    wait(500)
    stopsPlaying(view)
    wait(200)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(ms)
    if (ms < 400) act(() => voice.setLevel(0))
    wait(400 - ms)
    await hears(view, 'One, poweeds.', began)
    expect(deliver).not.toHaveBeenCalled()
    wait(600)
    act(() => voice.setLevel(0))
    await hears(view, 'Open Notes.')
    expect(deliver.mock.calls).toEqual([['Open Notes.']])
  })

  it('a short line just before it does not hide the line that was heard wrongly', async () => {
    const view = mount()
    await openSession(view)
    noteWords(LIST[0], 'one, Pull weeds.', 'reading')
    startsPlaying(view, 'Yes.')
    wait(400)
    startsPlaying(view, LIST[0])
    wait(50)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_950)
    stopsPlaying(view)
    await hears(view, 'One, poweeds.')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('a line that began once the words were there is not one of them', async () => {
    const view = mount()
    await openSession(view)
    noteWords(LIST[0], 'one, Pull weeds.', 'reading')
    startsPlaying(view, LIST[0])
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_900)
    act(() => voice.setPartial('One, poweeds. Open Maps.'))
    wait(100)
    startsPlaying(view, 'Open Mail.')
    wait(100)
    await hears(view, 'One, poweeds. Open Maps.')
    expect(deliver.mock.calls).toEqual([['One, poweeds. Open Maps.']])
  })

  it('words that were all there long before the line ended are the person\'s', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, 'Open Notes.')
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_000)
    act(() => voice.setPartial('Open Photos.'))
    wait(1_000)
    stopsPlaying(view)
    await hears(view, 'Open Photos.')
    expect(deliver.mock.calls).toEqual([['Open Photos.']])
  })

  it('words that began in silence, before the line did, are the person\'s', async () => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    wait(400)
    startsPlaying(view, 'Open Mail.')
    wait(1_500)
    stopsPlaying(view)
    await hears(view, 'Open Maps.', began)
    expect(deliver.mock.calls).toEqual([['Open Maps.']])
  })

  it('so are words that began when a short line was over', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, 'Go left.')
    wait(350)
    stopsPlaying(view)
    wait(100)
    const began = Date.now()
    wait(1_000)
    await hears(view, 'Go west.', began)
    expect(deliver.mock.calls).toEqual([['Go west.']])
  })

  it('a sound between two lines is not the second of them', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, 'Gardens need water.')
    wait(2_000)
    stopsPlaying(view)
    wait(100)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(300)
    startsPlaying(view, 'Open Mail.')
    wait(1_000)
    stopsPlaying(view)
    await hears(view, 'Open Maps.')
    expect(deliver.mock.calls).toEqual([['Open Maps.']])
  })

  it('a start told a little early, between two lines, is still that of the second', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, 'Gardens need water.')
    wait(2_000)
    stopsPlaying(view)
    wait(300)
    const began = Date.now()
    wait(300)
    startsPlaying(view, 'The third one lists tools for winter.')
    wait(2_500)
    stopsPlaying(view)
    await hears(view, 'The third one lifts two for winters.', began)
    expect(deliver).not.toHaveBeenCalled()
  })

  // By its letters each of these is like the line, so only when it began tells it from the line's own sound.
  const LIKE_THE_LINE = [['Block Alice.', 'Unblock Alice.'], ['Open Mail.', 'Open Maps.'], ['Meet Tuesday.', 'Meet Thursday.'], ['Increase volume.', 'Decrease volume.']]
  const FRONT = ['the line before, shown at once', 'the line before, shown at the end', 'the line before, loud to its end', 'the line before, and a soft sound of this one', 'the line before, loud and heard wrongly', 'no other words'] as const
  /** *line* is read behind another one and before more. *ms* after it began *said* is said, and heard with some of
   *  the voice's own sound in *front* of it. Its end comes *late* ms after the sound. What was heard is given back. */
  async function saysAfter(line: string, said: string, ms: number, front: typeof FRONT[number], late = 500): Promise<string> {
    const view = mount()
    await openSession(view)
    const before = 'I found two contacts.'
    const soft = front === FRONT[3] ? SPEECH_ONSET_LEVEL : 0
    let began = Date.now()
    startsPlaying(view, before)
    act(() => voice.setLevel(front === FRONT[2] || front === FRONT[4] ? BARGE_IN_LEVEL : soft))
    wait(1_900)
    if (front !== FRONT[2]) act(() => voice.setLevel(0))
    if (front === FRONT[0] || front === FRONT[2]) act(() => voice.setPartial(before))
    wait(200)
    if (front === FRONT[5]) began = Date.now()
    for (let at = 0; at < ms + 1_000 + late; at += 500) {
      if (at % 1_000 === 0) startsPlaying(view, at === 0 ? line : `Number ${at / 1_000} has a phone.`)
      act(() => voice.setLevel(at >= ms && at < ms + 1_000 ? BARGE_IN_LEVEL : soft))
      wait(500)
    }
    const heard = front === FRONT[5] ? said : `${front === FRONT[4] ? 'I found to contracts.' : before} ${said}`
    await hears(view, heard, began)
    return heard
  }
  it.each(LIKE_THE_LINE.flatMap(([line, said]) => [1_500, 4_000, 7_000].flatMap(ms => FRONT.map(front => [said, ms, line, front] as const))))('"%s" said %i ms after "%s" began goes, with this in front of it: %s', async (said, ms, line, front) => {
    const heard = await saysAfter(line, said, ms, front)
    expect(deliver.mock.calls).toEqual([[front === FRONT[4] ? heard : said]])
  })

  it.each(FRONT.filter(front => front !== FRONT[3]))('and when the recognizer ends it only 3 s after the sound, with this in front of it: %s', async front => {
    const heard = await saysAfter('Block Alice.', 'Unblock Alice.', 1_500, front, 3_000)
    expect(deliver.mock.calls).toEqual([[front === FRONT[4] ? heard : 'Unblock Alice.']])
  })

  it.each(FRONT.flatMap(front => [500, 3_000].map(late => [front, late] as const)))('a line heard wrongly is not sent, with this in front of it: %s, and its end %i ms after the sound', async (front, late) => {
    await saysAfter('Block Alice.', 'Block a lease.', 0, front, late)
    expect(deliver).not.toHaveBeenCalled()
  })

  it.each([
    ['the sign of a number', 'Set it to 5.', 'Set it to five.', 'Set it to -5. Keep the other settings unchanged.'],
    ['a number', 'Set a timer for 50 minutes.', 'Set a timer for fifty minutes.', 'Set a timer for fifty five minutes. Start it now.'],
  ])('a correction that changes only %s goes whole', async (_what, line, reading, said) => {
    const view = mount()
    await openSession(view)
    noteWords(line, reading, 'reading')
    startsPlaying(view, line)
    wait(100)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_400)
    stopsPlaying(view)
    await hears(view, said)
    expect(deliver.mock.calls).toEqual([[said]])
  })

  it.each([
    ['Open Mail?', 'Open Maps.'],
    ['“Open Mail?”', 'Open Maps.'],
    ['打开地址？', '打开地图。'],
    ['「打开地址？」', '打开地图。'],
  ])('an answer said softly as its question begins goes, in quotes or not: %s', async (question, said) => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, question)
    wait(100)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_400)
    stopsPlaying(view)
    await hears(view, said)
    expect(deliver.mock.calls).toEqual([[said]])
  })

  // A correction has most of the words of its line. Times are from the line's end: when each of its sounds began and
  // ended, when its words came (*came*, else with the endpoint), and when the next line was read (*next*). The
  // loudspeaker plays *late* ms after the player, as the browser says, and null where it does not. The player may
  // have *waited* for it.
  const DOOR = 'Close the back door.'
  const CORRECTION = "Don't close the back door."
  const MISHEARD = 'Lows the back door.'
  const LATE = 700
  it.each<[string, string, [number, number][], boolean, { came?: number; next?: number; nextBegan?: boolean; late?: number | null; waited?: boolean }?]>([
    ['goes when its sound went on after the voice ended', CORRECTION, [[-800, ECHO_TAIL_MS + 1]], true],
    ['goes when it began once the voice had ended', CORRECTION, [[100, ECHO_TAIL_MS + 100]], true],
    ['goes with pauses in it, when one part of it is long enough', CORRECTION, [[-800, -500], [200, ECHO_TAIL_MS + 200], [1_000, 1_100]], true],
    ['goes when the next line is read before its endpoint', CORRECTION, [[-800, ECHO_TAIL_MS + 100]], true, { came: ECHO_TAIL_MS + 150, next: ECHO_TAIL_MS + 200 }],
    ['is taken for the voice when its sound ended with it', CORRECTION, [[-800, ECHO_TAIL_MS]], false],
    ['is taken for it when the meter did not hear it', CORRECTION, [], false],
    ['heard wrongly, with a short noise behind it, is the voice', MISHEARD, [[-800, 0], [400, ECHO_TAIL_MS + 399]], false],
    ['heard wrongly, with a long noise before it, is the voice', MISHEARD, [[-3_000, -2_100]], false],
    ['heard wrongly, in a noise that does not end, is the voice', MISHEARD, [[-800, Infinity]], false],
    ['heard wrongly, with a long noise that goes on once its words came, is the voice', MISHEARD, [[-800, ECHO_TAIL_MS + 200]], false, { came: 100 }],
    ['heard wrongly, with a noise behind it that was short when its words came, is the voice', MISHEARD, [[-800, 0], [300, 1_000]], false, { came: 600 }],
    ['heard wrongly, with the next phrase begun behind it, is the voice', MISHEARD, [[-800, 0], [800, 1_500]], false, { nextBegan: true }],
    ['with no other word in it is the voice', 'The back door.', [[-800, ECHO_TAIL_MS + 200]], false],
    ['heard wrongly, from a loudspeaker that plays late, is the voice', MISHEARD, [[LATE - 2_000, LATE]], false, { late: LATE }],
    ['heard wrongly, where nothing says how late it plays, is the voice', MISHEARD, [[LATE - 2_000, LATE]], false, { late: null }],
    ['heard wrongly, where the player did not wait for a late loudspeaker, is the voice', MISHEARD, [[LATE - 2_000, LATE]], false, { late: LATE, waited: true }],
    ['goes when its sound went on after the voice ended in a late loudspeaker', CORRECTION, [[LATE - 800, LATE + ECHO_TAIL_MS + 1]], true, { late: LATE }],
    ['in part, as a phrase of its own from a late loudspeaker, is the voice', 'The back door.', [[ECHO_TAIL_MS + 50, LATE]], false, { late: LATE }],
  ])('what is said over a line %s', async (_what, words, sounds, goes, { came, next, nextBegan, late, waited } = {}) => {
    const view = mount()
    await openSession(view)
    const end = Date.now() + 4_000
    const events: [number, () => void][] = [[-2_000, () => startsPlaying(view, DOOR, late)], [0, () => stopsPlaying(view, late, waited)]]
    for (const [from, until] of sounds) {
      events.push([from, () => act(() => voice.setLevel(SPEECH_ONSET_LEVEL))])
      if (until < Infinity) events.push([until, () => act(() => voice.setLevel(0))])
    }
    if (came !== undefined) events.push([came, () => act(() => voice.setPartial(words))])
    if (next !== undefined) events.push([next, () => startsPlaying(view, 'Lock the gate.')])
    for (const [when, run] of events.sort(([a], [b]) => a - b)) {
      wait(end + when - Date.now())
      run()
    }
    wait(700)
    await hears(view, words, undefined, nextBegan)
    expect(deliver.mock.calls).toEqual(goes ? [[words]] : [])
  })

  it.each(['One, pull weeds, two, Sunday.', '1, pull weeds, 2, Sunday.'])('a list with a long noise behind it is the voice, its numbers in words or not: %s', async heard => {
    const view = mount()
    await openSession(view)
    for (const [line, words] of [['1, Pull weeds.', 'one, Pull weeds.'], ['2, Sunday.', 'two, Sunday.']]) {
      noteWords(line, words, 'reading')
      startsPlaying(view, line)
      wait(1_000)
      act(() => voice.setPartial('One,'))
    }
    stopsPlaying(view)
    wait(300)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(ECHO_TAIL_MS + 100)
    act(() => voice.setLevel(0))
    wait(700)
    await hears(view, heard)
    expect(deliver).not.toHaveBeenCalled()
  })

  it('two lines heard as one sentence are the voice, though the meter hears only a long noise over the end of the second', async () => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    startsPlaying(view, 'Please.')
    wait(1_000)
    startsPlaying(view, DOOR)
    wait(ECHO_TAIL_MS + 100)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    wait(1_000)
    stopsPlaying(view)
    wait(ECHO_TAIL_MS + 100)
    act(() => voice.setLevel(0))
    wait(700)
    await hears(view, 'Please close the back door.', began)
    expect(deliver).not.toHaveBeenCalled()
  })

  it.each([[ECHO_TAIL_MS + 100, true], [100, false]])('a correction that stops the voice and goes on for %i ms more is sent: %s', async (more, goes) => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, DOOR)
    wait(700)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    noteVoiceCut(true)
    stopsPlaying(view)
    wait(more)
    act(() => voice.setLevel(0))
    wait(700)
    await hears(view, CORRECTION)
    expect(deliver.mock.calls).toEqual(goes ? [[CORRECTION]] : [])
  })

  it('a line that a late loudspeaker still plays does not stop the next one', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, DOOR, LATE)
    wait(2_000)
    startsPlaying(view, 'Lock the gate.', LATE)
    wait(300)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(ECHO_TAIL_MS - 200)
    act(() => voice.setPartial('the back door'))
    wait(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS)
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  it('the words of a line that a late loudspeaker has yet to play are the person\'s, and stop the voice', async () => {
    const view = mount()
    await openSession(view)
    startsPlaying(view, 'Lock the gate.', LATE)
    wait(2_000)
    startsPlaying(view, DOOR, LATE)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(BARGE_IN_SPEECH_MS)
    act(() => voice.setPartial('the back door'))
    wait(BARGE_IN_STOP_MS)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })

  // A media element says that it ended once the loudspeaker is through (Chromium's), the PCM player before that.
  it.each([
    ['PCM player', 0, 100, true],
    ['media element', 0, 100, true],
    ['media element', LATE, 100, true],
    ['PCM player', LATE, LATE + 100, true],
    ['PCM player', LATE, LATE, true],
    ['PCM player', LATE, 100, false],
  ])('a question that the %s ended, with the loudspeaker %i ms late, is answered with a word of its own %i ms after: %s', async (player, late, began, goes) => {
    const view = mount()
    await openSession(view)
    noteSpoken('Notes or Mail?')
    noteReplyComplete()
    startsPlaying(view, 'Notes or Mail?', late)
    wait(2_000)
    stopsPlaying(view, late, player === 'media element')
    act(() => noteVoiceIdle())
    wait(began)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    await hears(view, 'Mail')
    expect(deliver.mock.calls).toEqual(goes ? [['Mail']] : [])
  })

  it('an answer that sounds like the question goes, as it began after it', async () => {
    const view = mount()
    await openSession(view)
    readsAloud(view, ['Which one?'])
    wait(100)
    act(() => voice.setLevel(SPEECH_ONSET_LEVEL))
    await hears(view, 'Which won.', Date.now())
    expect(deliver.mock.calls).toEqual([['Which won.']])
  })

  const PAYMENT = 'Your payment is due on the first Monday.'
  it.each<[string, readonly string[], 'over it' | 'after it' | null, string, string]>([
    ['goes without the soft echo that came with it', LONG, 'over it', `${ALL} Make it red`, 'Make it red'],
    ['and answers a question goes without that question, where its sound came too', [...LONG, 'Which one?'], 'over it', `${ALL} Which one? The red one`, 'The red one'],
    ['and answers a question goes whole when it began after it', [...LONG, 'Which one?'], 'after it', 'Which one? The red one', 'Which one? The red one'],
    ['goes whole when it quotes a line', [PAYMENT], null, 'Search my email for the exact phrase "your payment is due on the first Monday" and show only unread messages.', 'Search my email for the exact phrase "your payment is due on the first Monday" and show only unread messages.'],
  ])('what the person says aloud %s', async (_what, lines, when, words, sent) => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    readsAloud(view, lines)
    wait(ECHO_TAIL_MS - 200)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    await hears(view, words, when === 'after it' ? Date.now() : when === 'over it' ? began : undefined)
    expect(deliver.mock.calls).toEqual([[sent]])
  })

  it.each([
    ['My recommendation for this week is that you send the quarterly report to everyone on the team.', 'Send the quarterly report to everyone on the team only after Priya has checked every figure and signed off in writing.'],
    ['Open the file.', 'Open the file. Then read all of it to me.'],
  ])('what the person says over a line goes whole, as the line did not play to its end: %s', async (line, words) => {
    const view = mount()
    await openSession(view)
    noteSpoken(line)
    startsPlaying(view, line)
    const began = Date.now()
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    wait(300)
    noteVoiceCut(true)
    stopsPlaying(view)
    await hears(view, words, began)
    expect(deliver.mock.calls).toEqual([[words]])
  })

  it.each([
    ['aloud, where the recognizer tells no start', BARGE_IN_LEVEL, 'Move the blue folder into the archive directory.', 'Move the blue folder into the archive directory.'],
    ['softly, where it tells one', 0, 'Open Notes.', 'Open Notes. Then create a folder for tomorrow\'s meeting.'],
  ])('a line that the person says back once its echo has faded goes: %s', async (_how, level, line, words) => {
    const view = mount()
    await openSession(view)
    readsAloud(view, [line])
    wait(600)
    act(() => voice.setLevel(level))
    await hears(view, words, level === 0 ? Date.now() : undefined)
    expect(deliver.mock.calls).toEqual([[words]])
  })

  // A key or a chair before them: the recognizer then takes the start of the recording for that of the words.
  it.each([
    ['Yes.', ['Yes.', 'The report is ready.', 'Should I send it now?']],
    ['Yes. Send it to Ana too.', ['Yes.', 'The report is ready.', 'Should I send it now?']],
    ['好的。', ['好的。', '报告写好了。', '现在发送吗？']],
    ['Should I send it now? Yes.', ['Should I send it now?'], 'Yes.'],
    ['How are you? I\'m fine.', ['How are you?', 'I\'m fine.', 'Now you try.', 'How are you?']],
    ['How are you? I\'m fine. Now you try. How are you? Yes.', ['How are you?', 'I\'m fine.', 'Now you try.', 'How are you?'], 'Yes.'],
  ])('an answer that begins with a line before the question goes whole, also when an early sound dates it: %s', async (words, lines, sent = words) => {
    const view = mount()
    await openSession(view)
    const began = Date.now()
    readsAloud(view, lines)
    wait(2_000)
    act(() => voice.setLevel(BARGE_IN_LEVEL))
    await hears(view, words, began)
    expect(deliver.mock.calls).toEqual([[sent]])
  })

  // By decision: with no time for the words, a soft echo of the line and then a request read the same.
  it('a line just read, said back softly with a new request and no start told, sends only the request', async () => {
    const view = mount()
    await openSession(view)
    readsAloud(view, ['Open Notes.'])
    wait(2_000)
    await hears(view, 'Open Notes. Then create a folder for tomorrow\'s meeting.')
    expect(deliver.mock.calls).toEqual([['Then create a folder for tomorrow\'s meeting.']])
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

  it.each(['Which should I open, Notes or Mail?', 'The window asks “Notes or Mail?”'])('an answer begun just after a question goes, though it repeats its words; after any other line the same words are the echo: %s', async question => {
    const view = mount()
    await openSession(view)
    replyPlayed(view, question)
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

/**
 * The hands-free session's rules (`handsFree.ts`): the name said first, the
 * self-echo guard and barge-in. Every time is passed in, so nothing here waits.
 */
import { describe, expect, it } from 'vitest'
import {
  areMisheard,
  asksQuestion,
  BARGE_IN_LEVEL,
  BARGE_IN_QUIET_MS,
  BARGE_IN_SPEECH_MS,
  BARGE_IN_STOP_MS,
  BargeIn,
  beganWith,
  casefold,
  ECHO_STRIKES,
  ECHO_TAIL_MS,
  echoShare,
  isEcho,
  LATE_WORDS_MS,
  SESSION_IDLE_MS,
  SOUND_WITHOUT_WORDS_MS,
  SPEECH_ONSET_LEVEL,
  SpeechStart,
  type Stretch,
  tokens,
  withoutAddress,
  withoutLines,
} from './handsFree'

const NAME = 'Kiro Crew'

describe('the constants the RFC names', () => {
  it('holds the session for 5 minutes, late words for 8 s, and barge-in to 300 ms within 150 ms', () => {
    expect(SESSION_IDLE_MS).toBe(5 * 60_000)
    expect(LATE_WORDS_MS).toBe(8_000)
    expect(BARGE_IN_SPEECH_MS).toBe(300)
    expect(BARGE_IN_STOP_MS).toBe(150)
    expect(ECHO_STRIKES).toBe(3)
  })
})

describe('tokens', () => {
  it('casefolds and splits on words, not punctuation', () => {
    expect(casefold('ＫＩＲＯ')).toBe('kiro')
    expect(tokens('Hey, KIRO! Open   Notes.')).toEqual(['hey', 'kiro', 'open', 'notes'])
    expect(tokens('   ')).toEqual([])
  })
})

describe('withoutAddress: the name said first, as whole casefolded tokens', () => {
  it('takes the full name or its first word at the start, and its mark', () => {
    expect(withoutAddress('Kiro Crew, open Notes', NAME)).toBe('open Notes')
    expect(withoutAddress('kiro: open Notes', NAME)).toBe('open Notes')
    expect(withoutAddress('KIRO open Notes', NAME)).toBe('open Notes')
  })

  it('takes it after one greeting word, the greeting with it', () => {
    expect(withoutAddress('Hey Kiro Crew, open Mail', NAME)).toBe('open Mail')
    expect(withoutAddress('hi kiro open mail', NAME)).toBe('open mail')
    expect(withoutAddress('Hello, Kiro. Open Mail', NAME)).toBe('Open Mail')
    expect(withoutAddress('OK Kiro, open Mail', NAME)).toBe('open Mail')
    expect(withoutAddress('Okay Kiro Crew: open Mail', NAME)).toBe('open Mail')
  })

  it('a greeting alone, two of them, or another word first is no address', () => {
    expect(withoutAddress('Hey, open Mail', NAME)).toBe('Hey, open Mail')
    expect(withoutAddress('hey hey Kiro open Mail', NAME)).toBe('hey hey Kiro open Mail')
    expect(withoutAddress('please kiro crew open mail', NAME)).toBe('please kiro crew open mail') // brand-ok: a transcript in lowercase
    expect(withoutAddress('so Kiro, open Mail', NAME)).toBe('so Kiro, open Mail')
  })

  it('the name anywhere but first is a mention: nothing is taken out', () => {
    const room = 'Tell Kiro Crew to open Mail when you get back'
    expect(withoutAddress(room, NAME)).toBe(room)
    expect(withoutAddress('open Mail, Kiro', NAME)).toBe('open Mail, Kiro')
    expect(withoutAddress('what is Kiro Crew?', NAME)).toBe('what is Kiro Crew?')
  })

  it('never matches inside a word or the second word alone', () => {
    expect(withoutAddress('Kirov is a city', NAME)).toBe('Kirov is a city')
    expect(withoutAddress('crew, open Mail', NAME)).toBe('crew, open Mail')
    expect(withoutAddress('kirocrew open Mail', NAME)).toBe('kirocrew open Mail')
  })

  it('follows the name the edition gives, not a fixed one', () => {
    expect(withoutAddress('Nova, open Mail', 'Nova Desk')).toBe('open Mail')
    expect(withoutAddress('Kiro, open Mail', 'Nova Desk')).toBe('Kiro, open Mail')
  })

  it('a bare name, greeted or not, leaves nothing', () => {
    expect(withoutAddress('Kiro.', NAME)).toBe('')
    expect(withoutAddress('Hey Kiro Crew!', NAME)).toBe('')
  })

  it('a later mention of the name stays in the request', () => {
    expect(withoutAddress('Kiro, what is Kiro Crew?', NAME)).toBe('what is Kiro Crew?')
    expect(withoutAddress('Kiro Crew, what is Kiro?', NAME)).toBe('what is Kiro?')
  })
})

describe('the self-echo guard', () => {
  const said = ['The weather in Seattle is rainy today.']

  it('reads an utterance whose words mostly appear in what was said as echo', () => {
    expect(echoShare('weather in Seattle is rainy', said)).toBe(1)
    expect(isEcho('the weather in Seattle', said)).toBe(true)
    expect(isEcho('open my calendar please', said)).toBe(false)
    expect(isEcho('', said)).toBe(false)
  })

  it('counts at the share, not below it', () => {
    // 3 of 5 words: exactly the share.
    expect(isEcho('weather Seattle rainy open mail', said)).toBe(true)
    // 2 of 5.
    expect(isEcho('weather Seattle open my mail', said)).toBe(false)
  })
})

/** A line read to its end: as written, and as a duplex provider said it. */
const line = (...forms: string[]) => ({ forms, said: forms[forms.length - 1], from: 0, whole: true })
/** One that text-to-speech reads as *said*. */
const reads = (text: string, said: string) => ({ ...line(text), said })

describe('withoutLines', () => {
  const [opened, pages, read] = [line('I opened it.'), line('It has 2 pages.', 'It has two pages'), line('Read them?')]
  const played = [opened, pages, read]

  it('takes whole lines off the front, in the order they played', () => {
    expect(withoutLines('I opened it. It has two pages. Read them? No.', played)).toEqual({ rest: 'No.', off: played, left: [] })
    expect(withoutLines('i opened it! Read them? -5', played)).toEqual({ rest: '-5', off: [opened, read], left: [] })
    expect(withoutLines('Read them? I opened it.', played)).toEqual({ rest: 'I opened it.', off: [read], left: [] })
    expect(withoutLines('It has 2 pages. Read it', played)).toEqual({ rest: 'Read it', off: [pages], left: [opened, read] })
    expect(withoutLines('I opened it. Opened it.', [opened, { ...opened }])).toEqual({ rest: 'Opened it.', off: [opened], left: [opened] })
    expect(withoutLines('我打开了。好的', [line('我打开了。')])).toMatchObject({ rest: '好的', left: [] })
    expect(withoutLines('Two.', [reads('2.', 'two.')])).toBeNull()
    expect(withoutLines('One hundred.', [reads('100', 'one hundred')])).toBeNull()
    expect(withoutLines('One, pull weeds. Make it red.', [reads('1, Pull weeds.', 'one, Pull weeds.')])).toMatchObject({ rest: 'Make it red.', left: [] })
  })

  it('takes nothing from the middle or the end, no part of a line, and none the sentence goes on after', () => {
    for (const heard of ['Please say: I opened it.', 'I opened.', 'I opened it and closed it.', 'It has 2 pages, read them', 'It has -2 pages. Go on.']) {
      expect(withoutLines(heard, played)).toBeNull()
    }
    expect(withoutLines('I opened it. Go on.', [{ ...opened, whole: false }])).toBeNull()
    expect(withoutLines('Use 4-2. Go on.', [line('Use 4+2.')])).toBeNull()
  })
})

describe('areMisheard: lines heard wrongly and nothing else, by their letters', () => {
  const list = [reads('1, Pull weeds.', 'one, Pull weeds.'), reads('2, Water plants.', 'two, Water plants.'), reads('3, Mow the grass.', 'three, Mow the grass.')]

  it.each([
    // What the recognizers wrote on a Mac for these lines.
    ['One, poweeds.', list],
    ['One did the soil.', [reads('1. Dig the soil.', 'one. Dig the soil.')]],
    ['One, loose and hard soil.', [reads('1. Loosen hard soil.', 'one. Loosen hard soil.')]],
    ['Trash Ken Harmer River.', [line('Trash can harm a river.')]],
    ['To mail.', [reads('2, Mail.', 'two, Mail.')]],
    ['One, well known park.', [reads('1, Well-known parks.', 'one, Well-known parks.')]],
    // With its digit, several lines in one sentence, each in its own, and some of them heard right.
    ['1. Pull wheats.', list],
    ['8. Guess list.', [reads('8, Guest list.', 'eight, Guest list.')]],
    ['One, poweeds, two, water plans.', list],
    ['One, poweeds. Two, water plans. Three, now the grass.', list],
    ['One, poweeds. Done. Two, water plans. Ready.', [list[0], line('Done.'), list[1], line('Ready.')]],
    ['One, poweeds. Done. Ready.', [list[0], line('Done.'), line('Ready.')]],
    ['The third one lifts tools for winter. Which one should I open?', [line('The third one lists tools for winter.'), line('Which one should I open?')]],
  ])('%s', (heard, played) => {
    expect(areMisheard(heard, played)).toBe(true)
  })

  it.each([
    ['another first word', 'No, pull weeds.', list],
    ['its first word alone', 'Three.', [reads('3, May.', 'three, May.')]],
    ['a sentence that goes on after it', 'One, pull weeds, stop.', list],
    ['its first word and something else', 'One more coffee, please.', list],
    ['a later line', 'Two, waiter plants.', list],
    ['a correction behind it', 'One, poweeds. No, Sunday.', [list[0], reads('2, Sunday.', 'two, Sunday.')]],
    ['that correction in the same sentence', 'One, poweeds, no Sunday.', [list[0], reads('2, Sunday.', 'two, Sunday.')]],
    ['a word behind it that a later line has', 'One, poweeds. Stop.', [list[0], line('Water the garden.'), line('Stop.')]],
    ['a word behind it, also one that was read', 'One, poweeds. Two, water plans. Two.', list],
    ['a request behind sixty of them', `${'Pull wheats now. '.repeat(60)}Stop it.`, Array.from({ length: 60 }, () => line('Pull weeds now.'))],
    ['an answer like the question behind it', 'One, poweeds. Open Maps.', [list[0], line('Open Mail?')]],
    ['an answer like a question in quotes', 'Open Maps.', [line('“Open Mail?”')]],
    ['an answer like a Chinese question in quotes', '打开地图。', [line('「打开地址？」')]],
    ['a number with another sign', 'Set it to -5 degrees.', [line('Set it to 5 degrees.')]],
    ['a number without its sign', 'Set it to 5.', [line('Set it to -5.')]],
    ['another number', 'Room 15, floor 3.', [line('Room 14, floor 2.')]],
    ['another number in words', 'Room forty.', [reads('Room 14.', 'Room fourteen.')]],
    ['a number with one more word', 'Set a timer for fifty five minutes.', [reads('Set a timer for 50 minutes.', 'Set a timer for fifty minutes.')]],
    ['another number that begins the line', '-5% discount.', [line('5% discount.')]],
    ['the number of an item in two words', 'Twenty one.', [reads('21, May.', 'twenty-one, May.')]],
    ['every word of the line with one more', 'One, pull five weeds.', list],
    ['two sentences where the line has one', 'Stop. Record.', [line('Stop recording.')]],
    ['the number of an item and a word like the item', 'One. Stop.', [reads('1, Shop.', 'one, Shop.')]],
    ['that number in digits', '1. Stop.', [reads('1, Shop.', 'one, Shop.')]],
    ['that number and a request like the item', 'One. Stop recording.', [reads('1, Start recording.', 'one, Start recording.')]],
    ['a line that was stopped', 'One, poweeds.', [{ ...list[0], whole: false }]],
    ['nothing read', 'One, poweeds.', []],
  ])('not for %s', (_what, heard, played) => {
    expect(areMisheard(heard, played)).toBe(false)
  })
})

describe('asksQuestion', () => {
  it('reads a line that ends with a question mark, in any script', () => {
    expect(asksQuestion('Which file should I open?')).toBe(true)
    expect(asksQuestion('要打开哪个文件？  ')).toBe(true)
    expect(asksQuestion('I opened it.')).toBe(false)
  })

  it.each<[string, boolean]>([
    ['"Open Mail?"', true],
    ['“Open Mail?”', true],
    ['‘Open Mail?’', true],
    ['„Open Mail?“', true],
    ['« Open Mail ? »', true],
    ['「打开邮件？」', true],
    ['『打开邮件？』', true],
    ['“打开邮件？”', true],
    ['（打开邮件？）', true],
    ['(Open Mail?)', true],
    ['Open Mail?!', true],
    ['“Open Mail.”', false],
    ['“Open Mail?” is what it asks.', false],
  ])('with marks behind it: %s', (line, asks) => {
    expect(asksQuestion(line)).toBe(asks)
  })
})

describe('BargeIn', () => {
  const LOUD = BARGE_IN_LEVEL
  const SOFT = BARGE_IN_LEVEL / 2

  it('speech over a reply with words that are not the reply stops it once it lasted 300 ms', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(100, false, true)
    expect(b.check(BARGE_IN_SPEECH_MS - 1, true)).toBe(false)
    expect(b.dueAt()).toBe(BARGE_IN_SPEECH_MS)
    expect(b.check(BARGE_IN_SPEECH_MS, true)).toBe(true)
    // Once per stretch.
    expect(b.check(BARGE_IN_SPEECH_MS + 10, true)).toBe(false)
  })

  it('with no words yet it stops the reply 150 ms after the 300', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    expect(b.dueAt()).toBe(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS)
    expect(b.check(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS - 1, true)).toBe(false)
    expect(b.check(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS, true)).toBe(true)
  })

  it('speech of 300 ms that went quiet before any words came still stops the reply at 450 ms', () => {
    // A short word such as "stop": 350 ms of speech, then quiet, and the
    // recogniser's words come later. The meter sends no level while it stays quiet.
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.level(350, SOFT, true)
    const due = BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS
    expect(b.dueAt()).toBe(due)
    expect(b.check(due - 1, true)).toBe(false)
    expect(b.check(due, true)).toBe(true)
  })

  it('speech of 300 ms with words that went quiet stops the reply at its quiet deadline', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(100, false, true)
    b.level(320, SOFT, true)
    expect(b.dueAt()).toBe(BARGE_IN_SPEECH_MS)
    expect(b.check(320 + BARGE_IN_QUIET_MS, true)).toBe(true)
  })

  it('a stretch whose quiet ran out before the check stops nothing', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.level(350, SOFT, true)
    expect(b.check(350 + BARGE_IN_QUIET_MS + 1, true)).toBe(false)
    expect(b.dueAt()).toBeNull()
  })

  it('speech shorter than 300 ms stops nothing', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(50, false, true)
    b.level(200, SOFT, true)
    expect(b.check(400, true)).toBe(false)
    // The quiet ended the stretch.
    expect(b.check(200 + BARGE_IN_QUIET_MS, true)).toBe(false)
    expect(b.dueAt()).toBeNull()
  })

  it('late words of a sound that already ended start no stretch while the meter stays under the speech level', () => {
    // A short background word, quiet long enough to end its stretch, and then
    // the recogniser's words for it. The meter sends no level while it stays quiet.
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.level(100, SOFT, true)
    b.partial(100 + BARGE_IN_QUIET_MS + 50, false, true)
    expect(b.dueAt()).toBeNull()
    expect(b.check(1_000, true)).toBe(false)
    // Speech at the level starts a stretch, and the next words judge it.
    b.level(1_100, LOUD, true)
    b.partial(1_150, false, true)
    expect(b.check(1_100 + BARGE_IN_SPEECH_MS, true)).toBe(true)
  })

  it('words that come while the speech level holds from before the reply start the stretch', () => {
    const b = new BargeIn()
    b.level(0, LOUD, false)
    b.partial(100, false, true)
    expect(b.dueAt()).toBe(100 + BARGE_IN_SPEECH_MS)
    expect(b.check(100 + BARGE_IN_SPEECH_MS, true)).toBe(true)
  })

  it('nothing starts while no reply plays, and nothing stops once it ended', () => {
    const b = new BargeIn()
    b.level(0, LOUD, false)
    b.partial(10, false, false)
    expect(b.dueAt()).toBeNull()
    b.level(20, LOUD, true)
    expect(b.check(1_000, false)).toBe(false)
  })

  it('the reply\'s own words have nothing to decide until the stretch goes quiet, and then only its end', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(100, true, true)
    expect(b.dueAt()).toBeNull()
    expect(b.check(BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS, true)).toBe(false)
    expect(b.dueAt()).toBeNull()
    b.level(1_000, SOFT, true)
    expect(b.dueAt()).toBe(1_000 + BARGE_IN_QUIET_MS)
    expect(b.check(1_000 + BARGE_IN_QUIET_MS, true)).toBe(false)
    expect(b.dueAt()).toBeNull()
  })

  it('speech that went quiet short of 300 ms waits for its end, not for a deadline already past', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(50, false, true)
    b.level(200, SOFT, true)
    expect(b.dueAt()).toBe(200 + BARGE_IN_QUIET_MS)
    expect(b.check(BARGE_IN_SPEECH_MS, true)).toBe(false)
    expect(b.dueAt()).toBe(200 + BARGE_IN_QUIET_MS)
  })

  it('the reply\'s own words stop nothing and count once per stretch', () => {
    const b = new BargeIn()
    b.level(0, LOUD, true)
    b.partial(100, true, true)
    b.partial(150, true, true)
    expect(b.check(1_000, true)).toBe(false)
    expect(b.strikes).toBe(1)
    expect(b.off).toBe(false)
  })

  it(`after ${ECHO_STRIKES} echoes speech stops no reply for the session`, () => {
    const b = new BargeIn()
    let t = 0
    for (let i = 0; i < ECHO_STRIKES; i++) {
      b.level(t, LOUD, true)
      b.partial(t + 50, true, true)
      b.reset()
      t += 1_000
    }
    expect(b.strikes).toBe(ECHO_STRIKES)
    expect(b.off).toBe(true)
    b.level(t, LOUD, true)
    b.partial(t + 50, false, true)
    expect(b.dueAt()).toBeNull()
    expect(b.check(t + 2_000, true)).toBe(false)
  })
})

describe('SpeechStart: when an utterance began, and whether one is in progress', () => {
  const LOUD = BARGE_IN_LEVEL
  const SOFT = BARGE_IN_LEVEL / 2
  const QUIET = SPEECH_ONSET_LEVEL
  const UNDER = SPEECH_ONSET_LEVEL / 2

  it('is the first moment since the last utterance ended that the level reached speech', () => {
    const s = new SpeechStart(0)
    s.level(100, SOFT)
    s.level(400, LOUD)
    s.level(500, SOFT)
    s.level(700, LOUD)
    expect(s.at(1_500)).toBe(400)
  })

  it('with no sound at the speech level, it is the end of the last utterance', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.reset(1_000)
    s.level(1_200, SOFT)
    expect(s.at(1_900)).toBe(1_000)
    s.level(2_000, LOUD)
    expect(s.at(2_500)).toBe(2_000)
  })

  it(`forgets a sound that went quiet ${SOUND_WITHOUT_WORDS_MS / 1_000} s before any words came`, () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.level(200, SOFT)
    expect(s.at(200 + SOUND_WITHOUT_WORDS_MS - 1)).toBe(100)
    const later = 200 + SOUND_WITHOUT_WORDS_MS
    s.level(later, LOUD)
    expect(s.at(later + 300)).toBe(later)
  })

  it(`a sound at the speech level is speech in progress, with no words, until it is forgotten`, () => {
    const s = new SpeechStart(0)
    expect(s.speaking(50)).toBe(false)
    s.level(100, LOUD)
    expect(s.speaking(100)).toBe(true)
    s.level(200, SOFT)
    expect(s.speaking(200 + SOUND_WITHOUT_WORDS_MS - 1)).toBe(true)
    expect(s.speaking(200 + SOUND_WITHOUT_WORDS_MS)).toBe(false)
  })

  it('words keep it in progress until the utterance ends, and keep the moment it began', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.level(200, SOFT)
    s.words(300)
    expect(s.speaking(200 + 10 * SOUND_WITHOUT_WORDS_MS)).toBe(true)
    expect(s.at(200 + 10 * SOUND_WITHOUT_WORDS_MS)).toBe(100)
    s.reset(30_000)
    expect(s.speaking(30_000)).toBe(false)
    s.words(30_500)
    expect(s.speaking(30_500)).toBe(true)
    expect(s.at(31_000)).toBe(30_000)
  })

  it('dates a sound at the speech level by the onset level too, which is under it', () => {
    expect(SPEECH_ONSET_LEVEL).toBeLessThan(BARGE_IN_LEVEL)
  })

  it('a voice too quiet to stop a reply is dated by its own sound, though it is not speech in progress', () => {
    const s = new SpeechStart(0)
    s.reset(1_000)
    s.level(1_200, QUIET)
    expect(s.speaking(1_300)).toBe(false)
    s.words(1_500)
    expect(s.at(1_900)).toBe(1_200)
  })

  it('a voice at the speech level is dated by it, not by a quieter sound before it', () => {
    const s = new SpeechStart(0)
    s.reset(1_000)
    // The reply's own sound under the speech level, then the person's voice.
    s.level(1_200, QUIET)
    s.level(1_300, UNDER)
    s.level(2_000, LOUD)
    s.words(2_200)
    expect(s.at(2_300)).toBe(2_000)
  })

  it('a sound under the onset level leaves the utterance at the end of the last one, though words came', () => {
    const s = new SpeechStart(0)
    s.reset(1_000)
    s.level(1_200, UNDER)
    s.words(1_500)
    expect(s.at(1_900)).toBe(1_000)
  })

  it(`forgets a quiet sound once it has been under the onset level for ${SOUND_WITHOUT_WORDS_MS / 1_000} s with no words`, () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.level(200, QUIET)
    // Under the speech level but at the onset level: the speech lapses, the onset stays.
    expect(s.speaking(200 + SOUND_WITHOUT_WORDS_MS)).toBe(false)
    expect(s.at(200 + SOUND_WITHOUT_WORDS_MS)).toBe(100)
    s.level(3_000, UNDER)
    expect(s.at(3_000 + SOUND_WITHOUT_WORDS_MS - 1)).toBe(100)
    expect(s.at(3_000 + SOUND_WITHOUT_WORDS_MS)).toBe(0)
    const later = 3_000 + SOUND_WITHOUT_WORDS_MS
    s.level(later, QUIET)
    expect(s.at(later + 300)).toBe(later)
  })
})

describe('beganWith: whether what was heard began as a line of the reply did', () => {
  const from = 10_000
  it.each<[string, boolean, number, Stretch[]]>([
    ['its sound began with the line', true, from, []],
    ['just before the time an echo takes is over', true, from + ECHO_TAIL_MS, []],
    ['just after it', false, from + ECHO_TAIL_MS + 1, []],
    ['it began with an earlier line, and nothing is heard later', true, 8_000, [{ from: 8_000, until: 9_900 }]],
    ['it began with an earlier line, and the next sound came late', false, 8_000, [{ from: 8_000, until: 9_900 }, { from: 11_500, until: null }]],
    ['one of its sounds began with the line', true, 8_000, [{ from: 8_000, until: 9_900 }, { from: 10_200, until: 10_900 }, { from: 11_500, until: null }]],
    ['a short word of the line is heard, and then the rest of it', true, 8_000, [{ from: 8_000, until: 9_900 }, { from: 10_100, until: 10_400 }, { from: 10_700, until: 11_200 }]],
    ['one sound goes on from the line before', true, 8_000, [{ from: 8_000, until: from + ECHO_TAIL_MS + 1 }, { from: 11_500, until: 12_000 }]],
    ['the line before is heard to its end, and the next sound came late', false, 8_000, [{ from: 8_000, until: from + ECHO_TAIL_MS }, { from: 11_500, until: 12_000 }]],
    ['the sound of the line before goes on', true, 8_000, [{ from: 8_000, until: null }]],
  ])('%s: %s', (_what, with_, since, sounds) => {
    expect(beganWith({ ...line('Block Alice.'), from }, since, sounds)).toBe(with_)
  })

  it('the sounds are those of the utterance in progress, a short break in one left out', () => {
    const s = new SpeechStart(0)
    s.level(100, SPEECH_ONSET_LEVEL)
    s.level(1_000, 0)
    s.level(1_000 + BARGE_IN_QUIET_MS - 1, SPEECH_ONSET_LEVEL)
    s.level(1_500, 0)
    s.level(1_900, BARGE_IN_LEVEL)
    s.level(1_950, 0)
    expect(s.sounds(2_200)).toEqual([{ from: 100, until: 1_500 }, { from: 1_900, until: 1_950 }])
    // Long over they date nothing that comes, and are its sounds all the same.
    const late = 1_950 + SOUND_WITHOUT_WORDS_MS
    expect([s.at(late), s.hears(late), s.sounds(late).length]).toEqual([0, false, 2])
  })

  it('a sound that began after the last words, or goes on at the end, is the next one\'s', () => {
    const s = new SpeechStart(0)
    s.level(100, SPEECH_ONSET_LEVEL)
    s.words(600)
    // The one it began with is its own, also while it goes on.
    expect(s.sounds(700)).toEqual([{ from: 100, until: null }])
    s.level(1_000, 0)
    s.level(1_300, BARGE_IN_LEVEL)
    s.level(1_400, 0)
    // It is over by then, and began after the words.
    expect(s.sounds(1_600)).toEqual([{ from: 100, until: 1_000 }])
    s.level(1_700, BARGE_IN_LEVEL)
    s.words(1_800)
    // The words came with the end: the one that goes on is kept for the next utterance.
    expect(s.sounds(1_800)).toEqual([{ from: 100, until: 1_000 }, { from: 1_300, until: 1_400 }])
    s.ended(1_800, s.at(1_800))
    expect(s.at(2_000)).toBe(1_700)
  })
})

describe('SpeechStart: an utterance whose end came once the next one began', () => {
  const LOUD = BARGE_IN_LEVEL
  const QUIET = SPEECH_ONSET_LEVEL
  const UNDER = SPEECH_ONSET_LEVEL / 2

  it('a sound still going at the end began the next utterance: it keeps that onset, and is speech in progress', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.words(300)
    s.level(1_000, UNDER)
    s.level(1_900, LOUD)
    // A dip shorter than the quiet that ends speech is the same stretch.
    s.level(2_100, UNDER)
    s.level(2_100 + BARGE_IN_QUIET_MS - 1, LOUD)
    s.level(2_400, UNDER)
    s.ended(2_400 + BARGE_IN_QUIET_MS - 1, s.at(2_400))
    expect(s.at(2_700)).toBe(1_900)
    expect(s.speaking(2_700)).toBe(true)
  })

  it(`a sound under the floor for ${BARGE_IN_QUIET_MS} ms at the end is over: the next utterance begins at the end`, () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    // A pause within the utterance: its last stretch began after its onset.
    s.level(400, UNDER)
    s.level(700, LOUD)
    s.words(800)
    s.level(1_200, UNDER)
    const end = 1_200 + BARGE_IN_QUIET_MS
    s.ended(end, s.at(end))
    expect(s.at(end + 100)).toBe(end)
    expect(s.speaking(end + 100)).toBe(false)
  })

  it('an end that cut one stretch of sound dates the next utterance at the cut', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.words(200)
    s.ended(5_000, s.at(5_000))
    expect(s.at(5_100)).toBe(5_000)
    expect(s.speaking(5_100)).toBe(false)
  })

  it('a quiet voice going at the end keeps its own onset, though it is not speech in progress', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.words(200)
    s.level(1_000, UNDER)
    s.level(1_900, QUIET)
    s.ended(2_500, s.at(2_500))
    expect(s.at(2_600)).toBe(1_900)
    expect(s.speaking(2_600)).toBe(false)
  })

  it('a capture that starts keeps no sound from before it', () => {
    const s = new SpeechStart(0)
    s.level(100, LOUD)
    s.level(1_000, UNDER)
    s.level(1_900, LOUD)
    s.reset(2_500)
    expect(s.at(2_600)).toBe(2_500)
    expect(s.speaking(2_600)).toBe(false)
  })
})

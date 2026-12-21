/**
 * The hands-free session's rules (`handsFree.ts`): who an utterance is for, the
 * self-echo guard and barge-in. Every time is passed in, so nothing here waits.
 */
import { describe, expect, it } from 'vitest'
import {
  addressee,
  asksQuestion,
  BARGE_IN_LEVEL,
  BARGE_IN_QUIET_MS,
  BARGE_IN_SPEECH_MS,
  BARGE_IN_STOP_MS,
  BargeIn,
  casefold,
  ECHO_STRIKES,
  ECHO_TAIL_MS,
  echoShare,
  FOLLOW_UP_MS,
  isEcho,
  leadingAddress,
  SESSION_IDLE_MS,
  SOUND_WITHOUT_WORDS_MS,
  SPEECH_ONSET_LEVEL,
  SpeechStart,
  tokens,
  type Heard,
  voiceAt,
} from './handsFree'

const NAME = 'Kiro Crew'
const quiet: Heard = { voice: 'clear', followUp: false, spoken: [], productName: NAME }

describe('the constants the RFC names', () => {
  it('holds the session for 5 minutes, a follow-up for 8 s, and barge-in to 300 ms within 150 ms', () => {
    expect(SESSION_IDLE_MS).toBe(5 * 60_000)
    expect(FOLLOW_UP_MS).toBe(8_000)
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

describe('leadingAddress: the name said first, as whole casefolded tokens', () => {
  it('takes the full name or its first word at the start, and its mark', () => {
    expect(leadingAddress('Kiro Crew, open Notes', NAME)).toEqual({ named: true, rest: 'open Notes' })
    expect(leadingAddress('kiro: open Notes', NAME)).toEqual({ named: true, rest: 'open Notes' })
    expect(leadingAddress('KIRO open Notes', NAME)).toEqual({ named: true, rest: 'open Notes' })
  })

  it('takes it after one greeting word, the greeting with it', () => {
    expect(leadingAddress('Hey Kiro Crew, open Mail', NAME)).toEqual({ named: true, rest: 'open Mail' })
    expect(leadingAddress('hi kiro open mail', NAME)).toEqual({ named: true, rest: 'open mail' })
    expect(leadingAddress('Hello, Kiro. Open Mail', NAME)).toEqual({ named: true, rest: 'Open Mail' })
    expect(leadingAddress('OK Kiro, open Mail', NAME)).toEqual({ named: true, rest: 'open Mail' })
    expect(leadingAddress('Okay Kiro Crew: open Mail', NAME)).toEqual({ named: true, rest: 'open Mail' })
  })

  it('a greeting alone, two of them, or another word first is no address', () => {
    expect(leadingAddress('Hey, open Mail', NAME)).toEqual({ named: false, rest: 'Hey, open Mail' })
    expect(leadingAddress('hey hey Kiro open Mail', NAME).named).toBe(false)
    expect(leadingAddress('please kiro crew open mail', NAME).named).toBe(false) // brand-ok: a transcript in lowercase
    expect(leadingAddress('so Kiro, open Mail', NAME).named).toBe(false)
  })

  it('the name anywhere but first is a mention: nothing is taken out', () => {
    const room = 'Tell Kiro Crew to open Mail when you get back'
    expect(leadingAddress(room, NAME)).toEqual({ named: false, rest: room })
    expect(leadingAddress('open Mail, Kiro', NAME)).toEqual({ named: false, rest: 'open Mail, Kiro' })
    expect(leadingAddress('what is Kiro Crew?', NAME)).toEqual({ named: false, rest: 'what is Kiro Crew?' })
  })

  it('never matches inside a word or the second word alone', () => {
    expect(leadingAddress('Kirov is a city', NAME).named).toBe(false)
    expect(leadingAddress('crew, open Mail', NAME).named).toBe(false)
    expect(leadingAddress('kirocrew open Mail', NAME).named).toBe(false)
  })

  it('follows the name the edition gives, not a fixed one', () => {
    expect(leadingAddress('Nova, open Mail', 'Nova Desk')).toEqual({ named: true, rest: 'open Mail' })
    expect(leadingAddress('Kiro, open Mail', 'Nova Desk').named).toBe(false)
  })

  it('a bare name, greeted or not, leaves nothing', () => {
    expect(leadingAddress('Kiro.', NAME)).toEqual({ named: true, rest: '' })
    expect(leadingAddress('Hey Kiro Crew!', NAME)).toEqual({ named: true, rest: '' })
  })

  it('a later mention of the name stays in the request', () => {
    expect(leadingAddress('Kiro, what is Kiro Crew?', NAME)).toEqual({ named: true, rest: 'what is Kiro Crew?' })
    expect(leadingAddress('Kiro Crew, what is Kiro?', NAME)).toEqual({ named: true, rest: 'what is Kiro?' })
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

describe('asksQuestion', () => {
  it('reads a line that ends with a question mark, in any script', () => {
    expect(asksQuestion('Which file should I open?')).toBe(true)
    expect(asksQuestion('要打开哪个文件？  ')).toBe(true)
    expect(asksQuestion('I opened it.')).toBe(false)
  })
})

describe('voiceAt', () => {
  it('is over while the voice plays, tail for a short while after it, clear otherwise', () => {
    expect(voiceAt(1_000, [])).toBe('clear')
    expect(voiceAt(1_000, [{ since: 500, ended: null }])).toBe('over')
    expect(voiceAt(400, [{ since: 500, ended: null }])).toBe('clear')
    expect(voiceAt(2_000, [{ since: 500, ended: 2_000 }])).toBe('over')
    expect(voiceAt(2_001, [{ since: 500, ended: 2_000 }])).toBe('tail')
    expect(voiceAt(2_000 + ECHO_TAIL_MS, [{ since: 500, ended: 2_000 }])).toBe('tail')
    expect(voiceAt(2_001 + ECHO_TAIL_MS, [{ since: 500, ended: 2_000 }])).toBe('clear')
  })

  it('counts every stretch of a reply, not only the latest', () => {
    // The echo began in the first stretch's tail; a second stretch began after it.
    const spans = [
      { since: 500, ended: 2_000 },
      { since: 3_000, ended: null },
    ]
    expect(voiceAt(1_200, spans)).toBe('over')
    expect(voiceAt(2_200, spans)).toBe('tail')
    expect(voiceAt(2_800, spans)).toBe('clear')
    expect(voiceAt(3_100, spans)).toBe('over')
  })
})

describe('addressee: the core rules, in order', () => {
  it('no words is empty', () => {
    expect(addressee('  ', quiet)).toEqual({ to: 'empty' })
  })

  it('the agent\'s own voice is echo, even with the name in it', () => {
    const heard: Heard = { ...quiet, voice: 'over', spoken: ['Kiro Crew opened Notes for you.'] }
    expect(addressee('Kiro Crew opened Notes', heard)).toEqual({ to: 'echo' })
  })

  it('begun while the voice played, it is echo even in a follow-up window', () => {
    const heard: Heard = { ...quiet, voice: 'over', followUp: true, spoken: ['Which should I open, Notes or Mail?'] }
    expect(addressee('Notes or Mail', heard)).toEqual({ to: 'echo' })
  })

  it('begun just after the voice, a follow-up window takes it before the echo rule', () => {
    const heard: Heard = { ...quiet, voice: 'tail', followUp: true, spoken: ['Which should I open, Notes or Mail?'] }
    expect(addressee('Mail', heard)).toEqual({ to: 'agent', words: 'Mail' })
  })

  it('begun just after the voice with no window open, words that repeat it are echo', () => {
    const heard: Heard = { ...quiet, voice: 'tail', spoken: ['Kiro Crew opened Notes for you.'] }
    expect(addressee('opened Notes', heard)).toEqual({ to: 'echo' })
  })

  it('the same words, begun after the voice, are not echo', () => {
    const heard = { ...quiet, spoken: ['Kiro Crew opened Notes for you.'] }
    expect(addressee('Kiro Crew opened Notes', heard)).toEqual({ to: 'agent', words: 'opened Notes' })
  })

  it('the name said first makes it meant for the agent, and the address is taken out', () => {
    expect(addressee('Kiro, open Notes', quiet)).toEqual({ to: 'agent', words: 'open Notes' })
    expect(addressee('Hey Kiro Crew, open Mail', quiet)).toEqual({ to: 'agent', words: 'open Mail' })
    expect(addressee('Kiro, what is Kiro Crew?', quiet)).toEqual({ to: 'agent', words: 'what is Kiro Crew?' })
  })

  it('the name said anywhere else is for the decision model, with every word kept', () => {
    const room = 'Tell Kiro Crew to open Mail when you get back'
    expect(addressee(room, quiet)).toEqual({ to: 'open', words: room })
    expect(addressee('open Mail, Kiro', quiet)).toEqual({ to: 'open', words: 'open Mail, Kiro' })
  })

  it('a bare name opens a follow-up and sends nothing', () => {
    expect(addressee('Kiro', quiet)).toEqual({ to: 'name' })
    expect(addressee('Hey Kiro', quiet)).toEqual({ to: 'name' })
  })

  it('a follow-up is meant for the agent as it is, a mention of the name included', () => {
    expect(addressee('the second one', { ...quiet, followUp: true })).toEqual({ to: 'agent', words: 'the second one' })
    expect(addressee('ask Kiro Crew later', { ...quiet, followUp: true })).toEqual({ to: 'agent', words: 'ask Kiro Crew later' })
  })

  it('anything else is for the decision model to judge', () => {
    expect(addressee('did you see the game', quiet)).toEqual({ to: 'open', words: 'did you see the game' })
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

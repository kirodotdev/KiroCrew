/**
 * The desktop agent's hands-free voice session, apart from React: the agent's
 * name said first, the self-echo guard and barge-in. Pure, and no regex: text
 * is cut into words with `Intl.Segmenter` and compared as casefolded tokens.
 *
 * An utterance begins when the capture level first reached speech for it
 * (`SpeechStart`), never when its words arrived: a transcript lags the sound it
 * is of, so the agent's own voice heard back has stopped by the time its words
 * come.
 *
 * The person opened the session and sees that it listens, so every ended
 * utterance is for the agent and is sent, with the agent's name taken out where
 * it begins with it (`withoutAddress`). The one exception is the agent's own
 * voice (`withoutLines`, `isEcho`), which the microphone can hear back.
 */

import type { ReadLine } from '../../lib/spokenLines'

/** The session closes after this long without an utterance meant for the agent. */
export const SESSION_IDLE_MS = 5 * 60_000

/** The longest that words come after their sound: how long an idle close waits
 *  for an utterance in progress, and how far back words no sound dates are
 *  compared with what the agent's voice read aloud. */
export const LATE_WORDS_MS = 8_000

/** A session's capture runs one stream for many utterances, and the server ends
 *  a stream at its 300 s cap. Past this long the session ends the capture at the
 *  next quiet moment and starts the next one, so the cap never cuts speech. */
export const ROLL_AFTER_MS = 240_000
/** Past this long a capture ends even with an utterance in progress, whose
 *  words, the drain's last ones included, are sent as those of any capture that
 *  ended with no error: 20 s before the cap would end the stream with an error. */
export const ROLL_LATEST_MS = 280_000

/** Speech this long over a reply stops the reply... */
export const BARGE_IN_SPEECH_MS = 300
/** ...within this long: at once on a partial that is not the reply's own words,
 *  or this long later when no partial has come. */
export const BARGE_IN_STOP_MS = 150
/** The capture level (0 to 1) that counts as speech. */
export const BARGE_IN_LEVEL = 0.12
/** The lowest capture level that dates an utterance's start: two steps of the
 *  level meter, which reports in steps of 0.04, so a voice too quiet to stop a
 *  reply still has an onset and a single step of noise does not. It counts for
 *  when an utterance began only, never as speech in progress. */
export const SPEECH_ONSET_LEVEL = 0.08
/** A level under `BARGE_IN_LEVEL` for this long ends the speech. */
export const BARGE_IN_QUIET_MS = 150

/** The share of an utterance's words found in what the agent said that makes it
 *  the agent's own voice. */
export const ECHO_SHARE = 0.6
/** After this many echoes in one session, speech no longer stops a reply; the
 *  shortcut and the mic still do. */
export const ECHO_STRIKES = 3
/** An utterance that began this long after a line stopped playing is not that
 *  line's echo. */
export const ECHO_TAIL_MS = 500
/** Sound that went quiet this long before any words of it came was not speech:
 *  the utterance's onset is taken from a later sound. Long enough for the
 *  transcript of a short word to arrive. */
export const SOUND_WITHOUT_WORDS_MS = 2_000

/** Two Escapes this close together close the session. */
export const DOUBLE_ESCAPE_MS = 600

/** One word of *text* and where it sits. */
interface Word {
  token: string
  start: number
  end: number
}

/** *text* casefolded the same way on every machine. */
export function casefold(text: string): string {
  return text.normalize('NFKC').toLowerCase()
}

function isSpace(ch: string): boolean {
  return ch.trim() === ''
}

/** The words of *text*, in order. */
function wordsOf(text: string): Word[] {
  const out: Word[] = []
  const Segmenter = (Intl as { Segmenter?: typeof Intl.Segmenter }).Segmenter
  if (Segmenter) {
    for (const part of new Segmenter(undefined, { granularity: 'word' }).segment(text)) {
      if (part.isWordLike) out.push({ token: casefold(part.segment), start: part.index, end: part.index + part.segment.length })
    }
    return out
  }
  // No segmenter: whitespace separates the words.
  let start = -1
  for (let i = 0; i <= text.length; i++) {
    const space = i === text.length || isSpace(text[i])
    if (space && start >= 0) {
      out.push({ token: casefold(text.slice(start, i)), start, end: i })
      start = -1
    } else if (!space && start < 0) {
      start = i
    }
  }
  return out
}

/** The casefolded words of *text*. */
export function tokens(text: string): string[] {
  return wordsOf(text).map(w => w.token)
}

/** Commas, colons and the like that may follow a name said as an address. */
const ADDRESS_MARKS = new Set([',', ':', ';', '.', '!', '?', '，', '、', '：', '；', '。', '！', '？', '-'])

/** The words that may come before the name in an address, as in "Hey Kiro". */
const GREETINGS: ReadonlySet<string> = new Set(['hey', 'hi', 'hello', 'ok', 'okay'])

/** *text* without the agent's name said first: *name*, or its first word, as its
 *  first whole tokens, or as the tokens right after one greeting word
 *  (`GREETINGS`); the whole name where both match. The marks that follow it go
 *  with it. The name said anywhere else is no address and stays. */
export function withoutAddress(text: string, name: string): string {
  const full = tokens(name)
  const heard = wordsOf(text)
  if (full.length === 0 || heard.length === 0) return text.trim()
  const forms = full.length > 1 ? [full, full.slice(0, 1)] : [full]
  const starts = GREETINGS.has(heard[0].token) ? [0, 1] : [0]
  for (const i of starts) {
    const form = forms.find(f => i + f.length <= heard.length && f.every((token, k) => heard[i + k].token === token))
    if (!form) continue
    let end = heard[i + form.length - 1].end
    while (end < text.length && (isSpace(text[end]) || ADDRESS_MARKS.has(text[end]))) end++
    return text.slice(end).trim()
  }
  return text.trim()
}

/** The share of *heard*'s words that appear in *spoken*, 0 for no words. */
export function echoShare(heard: string, spoken: readonly string[]): number {
  const words = tokens(heard)
  if (words.length === 0) return 0
  const said = new Set(spoken.flatMap(tokens))
  return words.filter(w => said.has(w)).length / words.length
}

/** Whether *heard* is mostly what the agent said. */
export function isEcho(heard: string, spoken: readonly string[]): boolean {
  return echoShare(heard, spoken) >= ECHO_SHARE
}

/** Whether one line of *spoken* alone has every word of *heard*: two lines together can hold
 *  the words of an answer that neither said. */
export function oneLineSaidAll(heard: string, spoken: readonly string[]): boolean {
  return spoken.some(line => echoShare(heard, [line]) === 1)
}

/** Whether *heard* is one of the lines *spoken*, whole, word for word. */
export function isWholeLine(heard: string, spoken: readonly string[]): boolean {
  const words = tokens(heard).join('\n')
  return spoken.some(line => tokens(line).join('\n') === words)
}

/** The marks that end a sentence in a transcript. */
const SENTENCE_ENDS = new Set(['.', '!', '?', '…', '。', '！', '？', '؟', '।', '۔'])
/** The marks that change the word they touch, as in "-5", "$5", "5%" or "C++". */
const SIGNS = new Set(['-', '−', '+', '#', '%', '°', '$', '€', '£', '¥'])

/** *heard* without the lines of *played* it begins with (*off*), and the lines the rest can be an echo of:
 *  each comes off whole and word for word, in the order they played, and only where a sentence of *heard*
 *  ends with it. Null where none does. */
export function withoutLines(heard: string, played: readonly ReadLine[]): { rest: string; off: readonly ReadLine[]; left: readonly ReadLine[] } | null {
  const sign = (mark: string) => (SIGNS.has(mark) ? mark : '')
  const signed = (text: string) => wordsOf(text).map(w => ({ ...w, token: sign(text[w.start - 1]) + w.token + sign(text[w.end]) }))
  const words = signed(heard)
  const endsSentence = (n: number) => n === words.length || [...heard.slice(words[n - 1].end, words[n].start)].some(mark => SENTENCE_ENDS.has(mark))
  let n = 0
  const off = played.filter(({ forms, whole }) => {
    const line = whole && forms.map(signed).find(form => form.length > 0 && form.every((w, i) => w.token === words[n + i]?.token) && endsSentence(n + form.length))
    if (line) n += line.length
    return line
  })
  if (n === 0) return null
  // Once the last line read came off, its sound is over.
  const left = off.at(-1) === played.at(-1) ? [] : played.filter(line => !off.includes(line))
  if (n === words.length) return { rest: '', off, left }
  let at = words[n - 1].end
  while (!SENTENCE_ENDS.has(heard[at])) at++
  while (SENTENCE_ENDS.has(heard[at])) at++
  return { rest: heard.slice(at).trim(), off, left }
}

/** Whether *line* ends as a question. */
export function asksQuestion(line: string): boolean {
  const end = line.trimEnd()
  return end.endsWith('?') || end.endsWith('？') || end.endsWith('؟')
}

/** *words* after what the field holds, or *words* alone in an empty field. */
export function afterFieldText(field: string, words: string): string {
  return field.trim() ? `${field.trimEnd()} ${words}` : words
}

/** Phrases a field was given, and where they began in it. */
export interface ParkedPhrases { said: string; at: number }

/** *words* put into *text* before *behind*, the phrases said after them, or at its end. The
 *  person can have edited the text since: the phrases are looked for from their place on. */
export function beforePhrases(text: string, words: string, behind: ParkedPhrases | null): string {
  const from = behind?.said ? text.indexOf(behind.said, behind.at) : -1
  const at = from < 0 && behind?.said ? text.indexOf(behind.said) : from
  return at < 0 ? afterFieldText(text, words) : afterFieldText(afterFieldText(text.slice(0, at), words), text.slice(at))
}

/**
 * Barge-in: speech over a reply stops it.
 *
 * Fed the capture level and each partial while a reply plays; `check` says when
 * to stop. A stretch of speech starts only at the speech level: a partial while
 * the meter reads under it (late words of a sound that already ended) judges
 * the stretch in progress, and starts none. Speech that lasted
 * `BARGE_IN_SPEECH_MS` stops the reply at once when a partial that is not the
 * reply's own words has come, and `BARGE_IN_STOP_MS` later when none has. A
 * partial that is the reply's own words stops nothing
 * and counts once per stretch of speech; at `ECHO_STRIKES` the echo canceller is
 * not holding on this device, and speech stops no reply for the rest of the
 * session.
 */
export class BargeIn {
  strikes = 0
  /** Speech no longer stops a reply in this session. */
  off = false
  private onset: number | null = null
  private quietAt: number | null = null
  private heard: 'nothing' | 'echo' | 'speech' = 'nothing'
  private struck = false
  private stopped = false
  /** The meter's last level was at the speech level. It sends a level only
   *  when the level changes, so this is the level now. */
  private loud = false

  /** The capture level at *now*, while *playing*. */
  level(now: number, value: number, playing: boolean): void {
    this.expire(now)
    this.loud = value >= BARGE_IN_LEVEL
    if (this.loud) {
      if (this.onset === null) {
        if (!playing) return
        this.begin(now)
      }
      this.quietAt = null
    } else if (this.onset !== null && this.quietAt === null) {
      this.quietAt = now
    }
  }

  /** A partial at *now*: *echo* when its words are the reply's own. */
  partial(now: number, echo: boolean, playing: boolean): void {
    this.expire(now)
    if (this.onset === null) {
      if (!playing || !this.loud) return
      this.begin(now)
    }
    if (!echo) {
      this.heard = 'speech'
      return
    }
    this.heard = 'echo'
    if (this.struck) return
    this.struck = true
    this.strikes += 1
    if (this.strikes >= ECHO_STRIKES) this.off = true
  }

  /** When `check` next has something to decide, or null: the stop deadline of
   *  the stretch, or its end, whichever comes first. A stretch that cannot
   *  stop the reply until the next level or partial (its words are the
   *  reply's own, or it went quiet too short to be speech) has only its end,
   *  or nothing while it goes on. */
  dueAt(): number | null {
    if (this.onset === null || this.stopped || this.off) return null
    const end = this.quietAt === null ? null : this.quietAt + BARGE_IN_QUIET_MS
    const voicedEnough = this.quietAt === null || this.quietAt - this.onset >= BARGE_IN_SPEECH_MS
    if (this.heard === 'echo' || !voicedEnough) return end
    const deadline = this.onset + BARGE_IN_SPEECH_MS + (this.heard === 'speech' ? 0 : BARGE_IN_STOP_MS)
    return end === null ? deadline : Math.min(deadline, end)
  }

  /** Whether the reply should stop at *now*. True once per stretch of speech.
   *  The stretch is judged before a quiet that has run out ends it, so speech
   *  that lasted `BARGE_IN_SPEECH_MS` and went quiet before its partial came
   *  still stops the reply at its deadline. */
  check(now: number, playing: boolean): boolean {
    const stop = this.judge(now, playing)
    this.expire(now)
    return stop
  }

  private judge(now: number, playing: boolean): boolean {
    if (this.onset === null || this.stopped || this.off || !playing) return false
    if (this.quietAt !== null && now - this.quietAt > BARGE_IN_QUIET_MS) return false
    const voiced = (this.quietAt ?? now) - this.onset
    if (voiced < BARGE_IN_SPEECH_MS || this.heard === 'echo') return false
    if (this.heard === 'nothing' && now - this.onset < BARGE_IN_SPEECH_MS + BARGE_IN_STOP_MS) return false
    this.stopped = true
    return true
  }

  /** The utterance ended: the next speech starts a new stretch. */
  reset(): void {
    this.onset = null
    this.quietAt = null
    this.heard = 'nothing'
    this.struck = false
    this.stopped = false
  }

  private begin(now: number): void {
    this.onset = now
    this.quietAt = null
    this.heard = 'nothing'
    this.struck = false
    this.stopped = false
  }

  private expire(now: number): void {
    if (this.quietAt !== null && now - this.quietAt >= BARGE_IN_QUIET_MS) this.reset()
  }
}

/**
 * The first moment the capture level reached *floor*, kept until the level has
 * been under it for `SOUND_WITHOUT_WORDS_MS`, and when the stretch of sound
 * last heard began: after `BARGE_IN_QUIET_MS` under the floor, the next sound
 * starts a new stretch.
 */
class Onset {
  private since: number | null = null
  private quietAt: number | null = null
  private stretch: number | null = null

  constructor(private readonly floor: number) {}

  level(now: number, value: number): void {
    this.forget(now)
    if (value >= this.floor) {
      this.since ??= now
      if (this.stretch === null || (this.quietAt !== null && now - this.quietAt >= BARGE_IN_QUIET_MS)) {
        this.stretch = now
      }
      this.quietAt = null
    } else if (this.since !== null && this.quietAt === null) {
      this.quietAt = now
    }
  }

  /** Keep only a stretch still going at *now* (under the floor for less than
   *  `BARGE_IN_QUIET_MS`) that began after *after*, as the onset. */
  keepGoing(now: number, after: number): void {
    this.forget(now)
    const going = this.stretch !== null && this.stretch > after
      && (this.quietAt === null || now - this.quietAt < BARGE_IN_QUIET_MS)
    if (going) this.since = this.stretch
    else this.clear()
  }

  /** The onset kept at *now*, if any. */
  at(now: number): number | null {
    this.forget(now)
    return this.since
  }

  /** Whether an onset is kept at *now*. */
  heard(now: number): boolean {
    return this.since !== null && !this.lapsed(now)
  }

  clear(): void {
    this.since = null
    this.quietAt = null
    this.stretch = null
  }

  private lapsed(now: number): boolean {
    return this.quietAt !== null && now - this.quietAt >= SOUND_WITHOUT_WORDS_MS
  }

  private forget(now: number): void {
    if (this.lapsed(now)) this.clear()
  }
}

/**
 * When the utterance in progress began, and whether one is in progress: from
 * the capture level, and from its words once they come.
 *
 * Fed every level, whatever plays, and each time words of the utterance come
 * (`words`). `at` is the first moment since the last utterance ended that the
 * level reached `BARGE_IN_LEVEL`, or, with none, `SPEECH_ONSET_LEVEL`, so a
 * quiet voice is dated by its own sound; a sound that went quiet for
 * `SOUND_WITHOUT_WORDS_MS` with no words is forgotten. With no such sound, `at` is that end: the earliest the utterance
 * can have begun. A sound already going when that end came (`ended`) is the
 * next utterance's, dated where its stretch began. Once words came, `at` keeps
 * the moment it gave then.
 * `speaking` is the session's one answer to whether the person is speaking:
 * words came, or a sound at `BARGE_IN_LEVEL` that is not forgotten, which is
 * often before any words.
 */
export class SpeechStart {
  /** Sound at the speech level: what `speaking` reads. */
  private readonly loud = new Onset(BARGE_IN_LEVEL)
  /** Sound at the onset level: what `at` reads when none reached the speech
   *  level, so the reply's own sound under that level never dates a voice that
   *  reached it. */
  private readonly low = new Onset(SPEECH_ONSET_LEVEL)
  private from: number
  /** When the utterance began, kept once its words came. */
  private began: number | null = null
  /** When those words came, while no sound dates `began`. */
  private came: number | null = null
  /** When those words came. */
  private first: number | null = null
  /** When its words last came. */
  private last: number | null = null

  constructor(now: number) {
    this.from = now
  }

  /** The capture level at *now*. */
  level(now: number, value: number): void {
    this.loud.level(now, value)
    this.low.level(now, value)
  }

  /** Words of the utterance in progress came at *now*. */
  words(now: number): void {
    this.last = now
    if (this.began !== null) return
    this.first = now
    if (this.sound(now) === null) this.came = now
    this.began = this.at(now)
  }

  /** When the utterance whose words are heard at *now* began. */
  at(now: number): number {
    if (this.began !== null) return this.began
    return this.sound(now) ?? this.from
  }

  /** When the words heard at *now* first came, or null when a sound dates them
   *  (`at`): undated ones are of some moment between `at` and this. */
  undated(now: number): number | null {
    return this.began !== null ? this.came : this.sound(now) === null ? now : null
  }

  /** When the words heard at *now* first came, also when a sound dates them. */
  firstWords(now: number): number {
    return this.first ?? now
  }

  /** When they last came: what plays only after that is not in them. */
  lastWords(now: number): number {
    return this.last ?? now
  }

  private sound(now: number): number | null {
    return this.loud.at(now) ?? this.low.at(now)
  }

  /** Whether an utterance is in progress at *now*. */
  speaking(now: number): boolean {
    return this.began !== null || this.loud.heard(now)
  }

  /** Whether the microphone hears them at *now*, also too quietly for `speaking`. */
  hears(now: number): boolean {
    return this.speaking(now) || this.low.heard(now)
  }

  /** A capture starts at *now*: the next utterance begins after it. */
  reset(now: number): void {
    this.loud.clear()
    this.low.clear()
    this.began = this.came = this.first = this.last = null
    this.from = now
  }

  /** The utterance that began at *at* ended (its endpoint came at *now*): the
   *  next one begins after it. An endpoint can come once the next utterance
   *  began, so a sound still going that began after *at* stays as that one's
   *  onset, and as speech in progress. */
  ended(now: number, at: number): void {
    this.loud.keepGoing(now, at)
    this.low.keepGoing(now, at)
    this.began = this.came = this.first = this.last = null
    this.from = now
  }
}

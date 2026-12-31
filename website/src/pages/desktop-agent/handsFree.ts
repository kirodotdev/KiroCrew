/**
 * The desktop agent's hands-free voice session, apart from React: who an
 * utterance is for, the self-echo guard and barge-in. Pure, and no regex: text
 * is cut into words with `Intl.Segmenter` and compared as casefolded tokens.
 *
 * An utterance begins when the capture level first reached speech for it
 * (`SpeechStart`), never when its words arrived: a transcript lags the sound it
 * is of, so the agent's own voice heard back has stopped by the time its words
 * come.
 *
 * Every ended utterance gets one answer. The core rules run first:
 *
 * - its words mostly repeat what the agent was saying while it began: the
 *   agent's own voice (`echo`), never sent by itself. One that began in the
 *   moment after the voice stopped (`ECHO_TAIL_MS`) is the agent's own voice
 *   only when no follow-up window takes it, since a quick answer to a question
 *   repeats the question's words;
 * - it begins with the agent's name (the product name, or its first word) as
 *   whole tokens, after at most one greeting word ("Hey Kiro, ..."): meant for
 *   the agent, with that address taken out. The name said anywhere else
 *   addresses nothing, so talk about the agent goes to the rules below;
 * - it began within `FOLLOW_UP_MS` after a whole reply that ended on a question
 *   played to its end, or after a bare name: meant for the agent, as a
 *   follow-up;
 * - otherwise it is open, and the decision model is asked (`voice.addressed`).
 *   When no decision model answers, the first utterance that began within
 *   `FOLLOW_UP_MS` after the person started listening, or after any whole reply
 *   played to its end, is meant for the agent without the name.
 */

/** The session closes after this long without an utterance meant for the agent. */
export const SESSION_IDLE_MS = 5 * 60_000

/** How long an utterance that begins needs no name: after the person started
 *  listening, after a reply played to its end and after a bare name. Also how
 *  long an utterance judged none can still be taken from the mark. */
export const FOLLOW_UP_MS = 8_000

/** A session's capture runs one stream for many utterances, and the server ends
 *  a stream at its 300 s cap. Past this long the session ends the capture at the
 *  next quiet moment and starts the next one, so the cap never cuts speech. */
export const ROLL_AFTER_MS = 240_000
/** Past this long a capture ends even with an utterance in progress, whose
 *  words, the drain's last ones included, are kept as those of any capture that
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
/** An utterance that began this long after the agent's voice stopped is not
 *  its echo. */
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

/** Whether *text* begins by addressing *name*: the name, or its first word, as
 *  its first whole tokens, or as the tokens right after one greeting word
 *  (`GREETINGS`); the whole name where both match. *rest* is *text* after that
 *  address and the marks that follow it, or *text* itself when it begins with
 *  none. The name said anywhere else is no address and stays in *text*. */
export function leadingAddress(text: string, name: string): { named: boolean; rest: string } {
  const full = tokens(name)
  const heard = wordsOf(text)
  if (full.length === 0 || heard.length === 0) return { named: false, rest: text.trim() }
  const forms = full.length > 1 ? [full, full.slice(0, 1)] : [full]
  const starts = GREETINGS.has(heard[0].token) ? [0, 1] : [0]
  for (const i of starts) {
    const form = forms.find(f => i + f.length <= heard.length && f.every((token, k) => heard[i + k].token === token))
    if (!form) continue
    let end = heard[i + form.length - 1].end
    while (end < text.length && (isSpace(text[end]) || ADDRESS_MARKS.has(text[end]))) end++
    return { named: true, rest: text.slice(end).trim() }
  }
  return { named: false, rest: text.trim() }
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

/** Whether *line* ends as a question. */
export function asksQuestion(line: string): boolean {
  const end = line.trimEnd()
  return end.endsWith('?') || end.endsWith('？') || end.endsWith('؟')
}

/** Where an utterance began against the agent's voice: while it played
 *  (`over`), within `ECHO_TAIL_MS` after it stopped (`tail`), or apart from it
 *  (`clear`). */
export type VoiceAt = 'over' | 'tail' | 'clear'

/** Where an utterance began, against the agent's voice. */
export interface Heard {
  /** Where it began against the agent's voice. */
  voice: VoiceAt
  /** It began within `FOLLOW_UP_MS` after a spoken question or a bare name. */
  followUp: boolean
  /** What the agent's voice read aloud from just before the utterance began
   *  on (`playedSince`): only a line that played can be its echo. */
  spoken: readonly string[]
  /** The product name, from the brand source. */
  productName: string
}

/** The core rules' answer for one utterance:
 *  - `agent`: meant for the agent; send `words`;
 *  - `name`: the name alone, nothing to send; the next utterance is a follow-up;
 *  - `echo`: the agent's own voice;
 *  - `open`: the core rules cannot tell; ask the decision model about `words`;
 *  - `empty`: no words. */
export type Addressee =
  | { to: 'agent'; words: string }
  | { to: 'name' }
  | { to: 'echo' }
  | { to: 'open'; words: string }
  | { to: 'empty' }

export function addressee(utterance: string, heard: Heard): Addressee {
  const words = utterance.trim()
  if (tokens(words).length === 0) return { to: 'empty' }
  // Begun while the voice played, words that repeat it are its echo. Begun in
  // the moment after, they may be the answer to its question: a follow-up
  // window takes them first.
  const echoes = heard.voice === 'over' || (heard.voice === 'tail' && !heard.followUp)
  if (echoes && isEcho(words, heard.spoken)) return { to: 'echo' }
  const { named, rest } = leadingAddress(words, heard.productName)
  if (named) return tokens(rest).length > 0 ? { to: 'agent', words: rest } : { to: 'name' }
  if (heard.followUp) return { to: 'agent', words }
  return { to: 'open', words }
}

/** One stretch of the agent's voice: from *since* to *ended* (null while it plays). */
export interface PlaySpan {
  since: number
  ended: number | null
}

/** Where an utterance that began at *at* began against the agent's voice:
 *  inside any of *spans* (`over`), else within `ECHO_TAIL_MS` after one
 *  (`tail`), else `clear`. A reply plays as several stretches, and its echo can
 *  begin in one and end after the next began. */
export function voiceAt(at: number, spans: readonly PlaySpan[]): VoiceAt {
  if (spans.some(span => at >= span.since && (span.ended === null || at <= span.ended))) return 'over'
  if (spans.some(span => span.ended !== null && at > span.ended && at <= span.ended + ECHO_TAIL_MS)) return 'tail'
  return 'clear'
}

/** *words* after what the field holds, or *words* alone in an empty field. */
export function afterFieldText(field: string, words: string): string {
  return field.trim() ? `${field.trimEnd()} ${words}` : words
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
  /** The sound is kept until then, however long it is quiet, unless another
   *  begins: a recognizer that is not ready can have no words of it yet. */
  keep = 0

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
    return this.since !== null && (now < this.keep || !this.lapsed(now))
  }

  clear(): void {
    this.since = null
    this.quietAt = null
    this.stretch = null
  }

  /** Whether the sound went quiet long enough that the next one is another. */
  lapsed(now: number): boolean {
    return this.quietAt !== null && now - this.quietAt >= SOUND_WITHOUT_WORDS_MS
  }

  private forget(now: number): void {
    if (now >= this.keep && this.lapsed(now)) this.clear()
  }
}

/** When the first words of an utterance came, and whether the level meter
 *  showed the sound they are of. */
export interface Came {
  at: number
  heard: boolean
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
  /** What `came` says, kept once its words came. */
  private first: Came | null = null

  constructor(now: number) {
    this.from = now
  }

  /** The capture level at *now*. */
  level(now: number, value: number): void {
    // A new sound ends a kept one (`keep`) for both.
    if (value >= SPEECH_ONSET_LEVEL && this.low.lapsed(now)) {
      this.loud.clear()
      this.low.clear()
    }
    this.loud.level(now, value)
    this.low.level(now, value)
  }

  /** Words of the utterance in progress came at *now*. */
  words(now: number): void {
    if (this.began !== null) return
    this.first = this.came(now)
    this.began = this.at(now)
  }

  /** When the utterance whose words are heard at *now* began. */
  at(now: number): number {
    if (this.began !== null) return this.began
    return this.sound(now) ?? this.from
  }

  /** When its first words came, and whether a sound dates `at`. */
  came(now: number): Came {
    return this.first ?? { at: now, heard: this.sound(now) !== null }
  }

  private sound(now: number): number | null {
    return this.loud.at(now) ?? this.low.at(now)
  }

  /** Keep the sound last heard until *until* (`Onset.keep`): the recognizer is
   *  not ready for it. */
  keep(until: number): void {
    this.loud.keep = this.low.keep = until
  }

  /** Whether an utterance is in progress at *now*. */
  speaking(now: number): boolean {
    return this.began !== null || this.loud.heard(now)
  }

  /** A capture starts at *now*: the next utterance begins after it. */
  reset(now: number): void {
    this.loud.clear()
    this.low.clear()
    this.began = null
    this.first = null
    this.from = now
  }

  /** The utterance that began at *at* ended (its endpoint came at *now*): the
   *  next one begins after it. An endpoint can come once the next utterance
   *  began, so a sound still going that began after *at* stays as that one's
   *  onset, and as speech in progress. */
  ended(now: number, at: number): void {
    this.loud.keepGoing(now, at)
    this.low.keepGoing(now, at)
    this.began = null
    this.first = null
    this.from = now
  }
}

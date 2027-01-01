/**
 * What this window read aloud lately (`useVoicePlayback`). The desktop agent's
 * hands-free session reads it to tell the reply's own sound from the person's
 * words, and whether a reply that played to its end asked a question. Kept in memory only.
 *
 * What played (`noteAudible`, `playedSince`) is what the voice read aloud, with
 * when each stretch started and stopped: the echo comparison reads that alone,
 * since only a line that played can come back through the microphone, and a
 * long reply hands many lines to synthesis ahead of the one that plays. Every
 * playback path notes it: the PCM player's oldest chunk not yet ended, the
 * audio element's, and the webview's speech once it starts. A line handed to
 * synthesis (`noteSpoken`) is only of the current reply, below.
 * Whether a reply was HEARD to its end
 * is a separate record, per reply rather than per stretch of audio, because a
 * reply plays as several stretches with gaps between them:
 *
 * A reply does not begin while the person is speaking (`personPauses`).
 *
 * - `noteReplyStart` starts a new reply: a new turn, a replay, a message read
 *   aloud;
 * - `noteSpoken` starts a new reply at the first line, or once the current one
 *   is complete;
 * - `noteReplyComplete` says every line of the current reply has been handed to
 *   synthesis (the turn's tail, or a whole message read aloud);
 * - `noteVoiceCut` says playback was stopped (Stop, barge-in, a new turn, a
 *   failed synthesis), so the current reply did not play to its end, however
 *   much of it plays after: the cut holds until the next reply starts;
 * - `noteVoiceIdle` says nothing is playing, queued or still being synthesized.
 *   A complete reply that was not cut has then played to its end, once, and
 *   the listeners of `onReplyPlayed` hear the last of its lines the voice read
 *   aloud and when it ended: when that line stopped playing, however much
 *   later the reply was marked complete. A reply none of whose lines played
 *   was not heard, and they hear nothing of it.
 */

/** What the voice read aloud, oldest first, with when it started and stopped
 *  (`until` null: it plays now). */
interface Audible {
  text: string
  /** What a duplex provider really says for it ("two" for "2"), for the echo rule. */
  words?: string
  /** How text-to-speech reads it, its numbers in words. */
  reading?: string
  from: number
  until: number | null
  /** It was stopped before its end. */
  cut?: boolean
  /** When the loudspeaker was surely through with it, null where the browser does not say how late that one is. */
  over?: number | null
}

/** How long a stretch that stopped is kept: as long as a phrase can last, since a stream ends
 *  after 300 s. So a phrase is compared with every line that played over it. */
export const KEEP_AUDIBLE_MS = 300_000

let audible: readonly Audible[] = []

/** How the voice says the lines of the current reply that it does not say as they are written. */
let wordsOf: ReadonlyMap<string, Pick<Audible, 'words' | 'reading'>> = new Map()

/** Note that the voice reads *text* as *words*, before it plays: a duplex provider's own words for
 *  it, or the *reading* text-to-speech gives it. */
export function noteWords(text: string, words: string, as: 'words' | 'reading' = 'words'): void {
  wordsOf = new Map([...wordsOf, [text.trim(), { [as]: words }]])
}

interface Reply {
  /** The last of its lines the voice read aloud: a line that never played
   *  (an emoji the gateway synthesized to nothing) is not the one heard. */
  heard: string | null
  complete: boolean
  cut: boolean
  played: boolean
}

let current: Reply | null = null

/** A reply that played to its end: the last of its lines read aloud, and when
 *  it ended (when that line stopped playing). */
export interface ReplyPlayed {
  last: string
  at: number
}

const listeners = new Set<(played: ReplyPlayed) => void>()

/** A new reply starts: the next line is its first. */
export function noteReplyStart(): void {
  current = null
  wordsOf = new Map()
}

/** Note *text* as handed to speech now. */
export function noteSpoken(text: string): void {
  if (text.trim() && (!current || current.complete)) current = { heard: null, complete: false, cut: false, played: false }
}

/** *text* is what the voice reads aloud from *at* on (one synthesis request: a
 *  sentence, or several sent together), or nothing reads aloud (null). The
 *  loudspeaker plays it *late* ms after that, null where the browser gives no
 *  number: a line is kept with the time it is heard, for the microphone hears it
 *  then. *waited*: the player that ended the line before may have waited for the
 *  loudspeaker, so that line is over by *at*, and surely only *late* ms after it. */
export function noteAudible(text: string | null, at: number = Date.now(), late: number | null = null, waited = false): void {
  const line = text?.trim() ?? ''
  const last = audible.at(-1)
  const heard = at + (late ?? 0)
  if (last && last.until === null) {
    if (last.text === line) return
    audible = [...audible.slice(0, -1), { ...last, until: waited ? at : heard, over: late === null ? null : heard }]
  }
  if (!line) return
  audible = [...audible.filter(({ until }) => until !== null && at - until <= KEEP_AUDIBLE_MS), { text: line, ...wordsOf.get(line), from: heard, until: null }]
  if (current) current.heard = line
}

/** Every line of the current reply has been handed to speech. */
export function noteReplyComplete(): void {
  if (current) current.complete = true
}

/** Playback stopped before the current reply played to its end, and with *inLine* in the
 *  middle of the line that plays. */
export function noteVoiceCut(inLine = false): void {
  if (current) current.cut = true
  if (inLine) audible = audible.map(a => (a.until === null ? { ...a, cut: true } : a))
}

/** Nothing plays, waits in a queue or is being synthesized, at *at*. A reply
 *  that plays to its end here ended when the last of its lines read aloud
 *  stopped, the newest stretch, which can be long before *at* when the turn's
 *  end marks it complete after its audio went quiet, and after it while a late
 *  loudspeaker still plays a PCM line. Not when it was surely `over`: an answer can
 *  begin once a media element ends. One none of whose lines played ends here unheard. */
export function noteVoiceIdle(at: number = Date.now()): void {
  const reply = current
  if (!reply || !reply.complete || reply.cut || reply.played) return
  reply.played = true
  // A reply none of whose lines played was not heard: nobody is told of it.
  if (reply.heard === null) return
  const played = { last: reply.heard, at: audible.at(-1)?.until ?? at }
  for (const listener of [...listeners]) listener(played)
}

/** Hear each reply that plays to its end; returns the unsubscribe. */
export function onReplyPlayed(listener: (played: ReplyPlayed) => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Whether the person is in the middle of a phrase: the open hands-free session's
 *  answer, null with none open. */
let personSpeaks: (() => boolean) | null = null

export function setPersonSpeaks(speaks: (() => boolean) | null): void {
  personSpeaks = speaks
}

/** How often a reply that waits for the person looks again, and the longest it waits: a
 *  noise that never stops must not keep it quiet for good. */
const PERSON_POLL_MS = 100
export const PERSON_WAIT_MS = 8_000

/** The end of the phrase the person is in the middle of: a reply begins only then. Null
 *  when they are not speaking, and false when they still spoke at the longest wait. */
export function personPauses(): Promise<boolean> | null {
  if (!personSpeaks?.()) return null
  return (async () => {
    const until = Date.now() + PERSON_WAIT_MS
    while (personSpeaks?.() && Date.now() < until) {
      await new Promise(resolve => setTimeout(resolve, PERSON_POLL_MS))
    }
    return !personSpeaks?.()
  })()
}

/** A line that was read aloud. */
export interface ReadLine {
  /** As written, and as a duplex provider said it. */
  forms: readonly string[]
  /** As the voice says it, whole: the words of its numbers alone ("two") can be the person's. */
  said: string
  /** When it began to sound. */
  from: number
  /** It was heard from its start to its end. */
  whole: boolean
  /** When it was surely over, null while it plays and where the browser does not say how late the loudspeaker is. */
  over: number | null
}

/** What the voice read aloud at any moment from *since* to *until*, oldest first. A line only
 *  queued is not in it. */
export function linesSince(since: number, until = Infinity): readonly ReadLine[] {
  return audible.filter(a => (a.until === null || a.until >= since) && a.from <= until)
    .map(a => ({ forms: a.words ? [a.text, a.words] : [a.text], said: a.words ?? a.reading ?? a.text, from: a.from, whole: a.until !== null && a.until <= until && !a.cut, over: a.over ?? null }))
}

/** The forms of each of *lines* but *except*, a line as written. */
export function formsOf(lines: readonly ReadLine[], except?: string): readonly string[] {
  return lines.filter(line => line.forms[0] !== except).flatMap(line => line.forms)
}

/** `linesSince` *since*, by default what plays now, in every form. What a late loudspeaker has yet to play is not in it. */
export function playedSince(since: number = Date.now()): readonly string[] {
  return formsOf(linesSince(since, Date.now()))
}

/** Forget every line, reply and stretch that played: for tests. */
export function _resetSpoken(): void {
  audible = []
  current = null
  wordsOf = new Map()
}

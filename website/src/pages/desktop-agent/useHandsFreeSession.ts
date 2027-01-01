/**
 * The desktop agent's hands-free voice session: the panel keeps listening
 * across turns, also while a reply is read aloud, and sends what is said to it
 * at once (`handsFree.ts` holds the rules).
 *
 * - It opens from the panel's switch to voice or the shortcut while voice is
 *   chosen, streaming is on and Computer Use is on (`open`). It closes on Stop,
 *   a double Escape, the shortcut, typing, Computer Use or streaming turned off,
 *   a voice error, a capture that will not start again, or `SESSION_IDLE_MS`
 *   without an utterance (`close`), which first lets the utterance in
 *   progress end and be sent. Typing in the field and a voice
 *   error close it and leave the field as it is. Every other close but the
 *   shortcut's takes the words of the utterance in progress out of the field.
 * - One capture serves the whole session, with the microphone open throughout.
 *   It asks the server to end each utterance on silence, with no model, and
 *   each end (the endpoint) hands its words here instead of to the field's
 *   send: the field goes back to what it held, and the capture's next words
 *   start a new utterance on the same stream (`cutUtterance`). The session
 *   puts the field back only while it holds what the voice last wrote: a
 *   field a send, Clear or typing wrote since stays as they left it
 *   (`restoreField`). A document going away keeps, as its draft, the field
 *   that check would leave (`draft`), never words still being said. Past
 *   `ROLL_AFTER_MS` the capture ends at a quiet moment and the next one starts,
 *   below the stream's duration cap; past `ROLL_LATEST_MS` it ends even with an
 *   utterance in progress, whose words, the drain's last ones included, are
 *   sent as at an endpoint. The capture leaves a reply playing (`duplex`).
 * - Speech over a reply stops it (`BargeIn`), unless it is the reply's own
 *   sound. Once that sound has come back `ECHO_STRIKES` times, speech stops no
 *   reply for the rest of the session; the shortcut and the switch still do. A
 *   reply that has not begun waits for the end of the phrase (`setPersonSpeaks`).
 * - Every utterance goes to `deliver` as it ends, in the order they were said,
 *   without the agent's name where it begins with it. Only the agent's own voice
 *   does not: words that are mostly those of what played from just before the
 *   utterance began on are dropped, and the ghost pulses once (`pulse`). The
 *   whole lines of it that an utterance begins with come off first
 *   (`withoutLines`). One that is such lines heard wrongly, and nothing else,
 *   is dropped too (`areMisheard`).
 * - An utterance began when the capture level first reached speech for it
 *   (`SpeechStart`), not when its words arrived: the echo rule reads that time.
 *   Words no sound dates, and those of an utterance the server said began before
 *   the last endpoint (`next_began`), are compared with all that played since
 *   the earliest moment they can have begun. After such an endpoint neither the
 *   roll nor the idle close ends the capture before that utterance's end unless
 *   it drains. Whether the person is speaking is
 *   `SpeechStart.speaking` alone, a sound at the speech level or words; whether
 *   words of an utterance can still come is that or the mark (`inProgress`).
 *   The idle close and the roll ask `inProgress`; a send's words handed back
 *   ask `speaking`.
 * - Words a send gives back (`handBack`) join the field at once,
 *   or at the end of the utterance in progress.
 * - For the session's face it gives the microphone's level (`level`) and
 *   whether speech is coming in now (`hearing`); both are empty while no
 *   session is open.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { useAppSelector } from '../../store'
import type { ComposerVoice } from '../../chat-core/composer/useComposerVoice'
import { getProductName } from '../../i18n'
import { formsOf, linesSince, onReplyPlayed, playedSince, setPersonSpeaks } from '../../lib/spokenLines'
import { beginVoiceSession, dropDuplex, duplexLive, duplexReads, duplexSession, endVoiceSession, onListeningOff } from '../../lib/duplexVoice'
import { stopSpeaking } from '../chat/speakReply'
import {
  afterFieldText,
  beforePhrases,
  type ParkedPhrases,
  areMisheard,
  asksQuestion,
  BargeIn,
  beganWith,
  DOUBLE_ESCAPE_MS,
  ECHO_TAIL_MS,
  echoShare,
  oneLineSaidAll,
  isEcho,
  isWholeLine,
  LATE_WORDS_MS,
  ROLL_AFTER_MS,
  ROLL_LATEST_MS,
  SESSION_IDLE_MS,
  SOUND_WITHOUT_WORDS_MS,
  SPEECH_ONSET_LEVEL,
  SpeechStart,
  type Stretch,
  tokens,
  withoutAddress,
  withoutLines,
} from './handsFree'

export interface HandsFreeHost {
  voice: ComposerVoice
  /** The field's words now, and its setter. */
  textRef: MutableRefObject<string>
  setText: (value: string) => void
  /** An utterance's words: the panel sends or steers them. */
  deliver: (words: string) => void
  /** Computer Use is on, or not known yet. */
  available: boolean
  /** The session closed because its capture would not start again. */
  onLost: (longest?: boolean) => void
}

/** Where the session's capture is: none (closed), starting one, in one, or
 *  waiting to start the next one. */
type Phase = 'closed' | 'starting' | 'capturing' | 'waiting'

/** A next capture the voice refused, or that started and recorded nothing, is
 *  tried again this often, this many times, before the session closes. */
const RESTART_RETRY_MS = 100
const RESTART_TRIES = 20

/** An utterance that ended. *since*: when it began, or, not *dated*, the
 *  earliest moment it can have begun. */
interface Utterance {
  words: string
  since: number
  /** The sounds the level meter heard in it. */
  sounds: readonly Stretch[]
  /** The next one had begun when it ended: the last of them can be that one's. */
  nextBegan: boolean
  /** When its sound began, where the recognizer says so: it can keep a voice it hardly hears
   *  for a minute, and then give all its words at once, with those of a louder one. */
  heardFrom: number | undefined
  dated: boolean
  /** When its words first came. */
  came: number
  /** When they last came. */
  last: number
  /** It had begun by then: the endpoint before it said so (`next_began`). */
  begunBy: number | null
}

export function useHandsFreeSession(host: HandsFreeHost) {
  const hostRef = useRef(host)
  hostRef.current = host
  const { voice } = host
  const recording = voice.voice.recording
  const transcribing = voice.voice.transcribing
  const voiceError = voice.voice.error
  const level = voice.voice.level
  const partial = voice.voice.partial

  const [open, setOpen] = useState(false)
  const openRef = useRef(false)
  const phase = useRef<Phase>('closed')
  /** Bumped when a start settles or a wait is over, so the phase check runs. */
  const [settled, setSettled] = useState(0)
  /** The newest start, whether it has settled, and whether it was the first. */
  const startId = useRef(0)
  const startDone = useRef(false)
  const firstStart = useRef(false)
  const refusals = useRef(0)
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** When the capture began recording, and whether the session is ending it
   *  to start the next one (`ROLL_AFTER_MS`). */
  const captureSince = useRef(0)
  const rolling = useRef(false)
  const rollTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** The field's words when the utterance started, words a send gave back
   *  during it, and when it began and whether one is in progress (`speech`):
   *  from the capture level and its words, never from when the words arrived.
   *  Every check of whether the person is speaking asks `speech.speaking`, and
   *  every end of the capture the session makes asks `inProgress`. */
  const base = useRef('')
  const backlog = useRef('')
  /** The phrases said after them that the field may hold: they go before these. */
  const backlogBehind = useRef<ParkedPhrases | null>(null)
  const speech = useRef(new SpeechStart(0))
  /** When the utterance before began, while the last endpoint came once the one
   *  after it had begun (the server's `next_began`): that one may be dated by
   *  the endpoint's arrival, so it can have begun at any moment since this, and
   *  no end of the capture the session makes comes before its own end unless it
   *  drains (`inProgress`). Null otherwise. */
  const begunAfter = useRef<number | null>(null)
  /** When that endpoint came: the next one had begun by then. */
  const begunBy = useRef<number | null>(null)
  /** Whether words of an utterance can still come on this capture: the person is
   *  speaking, or the last endpoint said the next utterance began and its own end
   *  has not come. Every end of the capture the session makes asks it. */
  const inProgress = useCallback((now: number) => speech.current.speaking(now) || begunAfter.current !== null, [])
  /** Bumped on every open and close: a start or a send of an older session is none of this one's. */
  const generation = useRef(0)
  const barge = useRef(new BargeIn())
  const bargeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** When a reply that ended on a question played to its end, while nothing plays
   *  since: what begins after it is the person's answer, which may repeat it. */
  const asked = useRef<{ at: number; line: string } | null>(null)
  const lastEscape = useRef(0)

  /** How many times the agent's own voice was dropped: the ghost's pulses. */
  const [pulse, setPulse] = useState(0)

  const playing = useAppSelector(s => s.chat.voicePlaying)
  const playingRef = useRef(playing)
  playingRef.current = playing
  useEffect(() => { if (playing) asked.current = null }, [playing])

  useEffect(() => onReplyPlayed(({ last, at }) => { if (asksQuestion(last)) asked.current = { at, line: last } }), [])

  const clearBargeTimer = useCallback(() => {
    if (bargeTimer.current) clearTimeout(bargeTimer.current)
    bargeTimer.current = null
  }, [])

  const clearRollTimer = useCallback(() => {
    if (rollTimer.current) clearTimeout(rollTimer.current)
    rollTimer.current = null
  }, [])

  /** What the field is once the utterance's words are out of it, and those
   *  words: while the field still holds what the voice last wrote, what it held
   *  before the voice's run of writes, and the recognizer's words that run
   *  carried (`DictationWriteRun`). The words are never read off the field:
   *  dictation writes at its caret, which can sit ahead of words typed since,
   *  and a field diff then takes a typed word for a spoken one. A field anyone
   *  else wrote since (a send, Clear, typing) is theirs: it stays as it is,
   *  and there are no words. Words a send gave back join it either way. Reads
   *  only, so `restoreField` and the panel's draft park ask the one rule. */
  const leftField = useCallback((): { field: string; words: string } => {
    const h = hostRef.current
    const field = h.textRef.current
    const run = h.voice.lastWrite()
    const own = run !== null && run.value === field && run.from !== null ? run : null
    const start = own?.from ?? field
    const back = backlog.current
    return { field: back ? beforePhrases(start, back, backlogBehind.current) : start, words: own === null ? '' : own.words.trim() }
  }, [])

  /** Take the utterance's words out of the field and return them (`leftField`);
   *  the next utterance starts from what the field is then. */
  const restoreField = useCallback((): string => {
    const { field, words } = leftField()
    backlog.current = ''
    backlogBehind.current = null
    hostRef.current.setText(field)
    base.current = field
    barge.current.reset()
    return words
  }, [leftField])

  /** The field as a draft to keep past this document: with a session open,
   *  the field `restoreField` would leave, so words still being said are
   *  not kept; with none, the field as it is, dictation's words included,
   *  since only the person said those to the field. *switchedOff*: the preview went off and
   *  took the panel, so a provider's session keeps its words, as `switchedOff` does. Reads only. */
  const draft = useCallback((switchedOff = false): string => {
    const field = hostRef.current.textRef.current
    if (!openRef.current) return field
    if (!switchedOff || !duplexSession()) return leftField().field
    return backlog.current ? beforePhrases(field, backlog.current, backlogBehind.current) : field
  }, [leftField])

  /** Words a send gave back during the utterance join the field as it stands. */
  const keepBacklog = useCallback(() => {
    if (!backlog.current) return
    const h = hostRef.current
    h.setText(beforePhrases(h.textRef.current, backlog.current, backlogBehind.current))
    backlog.current = ''
    backlogBehind.current = null
  }, [])

  const close = useCallback((opts?: { keepCapture?: boolean; keepField?: boolean }) => {
    if (!openRef.current) return
    openRef.current = false
    // What was asked is not answered in a later session.
    asked.current = null
    endVoiceSession()
    const wasStarting = phase.current === 'starting'
    const wasCapturing = phase.current === 'capturing'
    phase.current = 'closed'
    generation.current += 1
    setOpen(false)
    for (const timer of [idleTimer, retryTimer]) {
      if (timer.current) clearTimeout(timer.current)
      timer.current = null
    }
    clearBargeTimer()
    clearRollTimer()
    lastEscape.current = 0
    rolling.current = false
    barge.current = new BargeIn()
    const v = hostRef.current.voice
    // With no capture recording or draining, no utterance is in progress: the
    // field holds only the person's own words, and they stay.
    const live = v.voiceOwned && (v.voice.recording || v.voice.transcribing)
    // A start still out records nothing: it asks the session after each of its
    // waits (`startCapture`), and the close discards it now, which stops the
    // tracks it opened while it still waits. A start that resolved but has not
    // yet shown as recording is discarded the same way. Only a capture already
    // recording is the shortcut's to send.
    if (wasStarting) {
      v.cancelVoice()
      if (opts?.keepField || !live) keepBacklog()
      else restoreField()
      return
    }
    if (opts?.keepCapture) {
      // The shortcut sends the field as it stands, as it does outside a
      // session; words a send gave back during the utterance join it first.
      keepBacklog()
      return
    }
    if (opts?.keepField) {
      // The person typed into the field: what it holds is theirs now. The
      // capture stops as a draft, which never sends.
      keepBacklog()
      if (v.voiceOwned && v.voice.recording) v.stopVoice()
      return
    }
    if (!wasCapturing && !live) {
      keepBacklog()
      return
    }
    // The utterance in progress is not sent: its words leave the field.
    if (live) v.cancelVoice()
    restoreField()
  }, [clearBargeTimer, clearRollTimer, restoreField, keepBacklog])

  /** The capture would not start again: the session closes, and says so. */
  const lose = useCallback(() => {
    close()
    hostRef.current.onLost()
  }, [close])

  /** What a provider's session needs was switched off, as the State or its socket tells it,
   *  or it reached its *longest* time: the session closes, says so, and the words in the field
   *  stay as a draft. */
  const switchedOff = useCallback((longest = false) => {
    if (!openRef.current) return
    close({ keepField: true })
    dropDuplex() // no last sound of a withdrawn session goes out
    hostRef.current.onLost(longest)
  }, [close])
  useEffect(() => onListeningOff(switchedOff), [switchedOff])

  /** An utterance came: the session stays open for `SESSION_IDLE_MS` more. It
   *  then waits for an utterance in progress (`inProgress`) up to
   *  `LATE_WORDS_MS`, so it is sent first; one still in progress then stays in
   *  the field. */
  const touch = useCallback(() => {
    if (idleTimer.current) clearTimeout(idleTimer.current)
    const idle = (waited: boolean) => {
      idleTimer.current = null
      const speaking = inProgress(Date.now())
      if (speaking && !waited) {
        idleTimer.current = setTimeout(() => idle(true), LATE_WORDS_MS)
        return
      }
      close({ keepField: speaking })
    }
    idleTimer.current = setTimeout(() => idle(false), SESSION_IDLE_MS)
  }, [close, inProgress])

  /** An utterance goes to the agent, unless it is the agent's own voice. The name
   *  alone sends nothing. */
  const hear = useCallback(({ words, since, sounds, nextBegan, heardFrom, dated, came, last, begunBy: by }: Utterance) => {
    if (tokens(words).length === 0) return
    const question = asked.current
    const answers = dated && question !== null && since >= question.at
    const began = heardFrom ?? since
    // The lines it begins with are the voice's, and the rest is not compared with them again: it can
    // be the same words after a "Do not". What began after a question can say it back.
    const read = linesSince(began - ECHO_TAIL_MS, last)
    const begins = question !== null && began >= question.at ? null : withoutLines(words, read)
    // An echo that reaches an answer went through the question, the last line read and not one before it
    // with the same words: with that not in front, the answer goes as it is.
    const cut = answers && begins?.off.at(-1) !== read.at(-1) ? null : begins
    const said = cut?.rest ?? words
    // Lines heard wrongly and nothing else are the voice's too, but for one whose sound the meter dates later
    // than its start. The first began when it was read, or stands behind a line that came off. Its words can be
    // there before it ends: its sound is quiet at the end. What began in silence, before all of them, is the
    // person's; between two the recognizer, not the meter, tells a start early.
    const now = linesSince(began - ECHO_TAIL_MS, last + ECHO_TAIL_MS).filter(line => line.from <= last)
      .map(line => ({ ...line, whole: line.whole && beganWith(line, dated ? since : began, sounds) }))
    const ended = now.length - linesSince(began, last).length
    const known = dated || heardFrom !== undefined
    const starts = cut ? [read.indexOf(cut.off.at(-1)!) + 1] : now.flatMap((line, n) => (known && n >= ended && began >= (heardFrom === undefined ? line : now[0]).from && Math.abs(began - line.from) <= ECHO_TAIL_MS ? [n] : []))
    // The live voice has its own recognizer, and this was not measured with it.
    const misheard = !answers && !duplexSession() && starts.some(n => areMisheard(said, now.slice(n)))
    const lines = cut?.left ?? linesSince(since - ECHO_TAIL_MS, last)
    // A correction has most words of its line, and one that was not read. An echo ends with the voice, and a cough or
    // a knock is short: one sound that was still heard for `ECHO_TAIL_MS` once the last line was over is the person's.
    // What sounds, or is read, only after its last words came is not in them. Where nothing says how late the
    // loudspeaker plays, that sound can be the line's own.
    const all = cut?.left ?? read
    const corrects = !duplexSession() && !nextBegan && echoShare(said, [...formsOf(all), ...all.map(line => line.said)]) < 1
      && sounds.some(({ from, until }) => until !== null && Math.min(until, last) - from >= ECHO_TAIL_MS
        && lines.every(({ over }) => over !== null && over < Math.min(until, last) - ECHO_TAIL_MS))
    // Words of no known start that came once a question had ended are its late sound only
    // as the whole question, or with nothing in them that one line before it did not say.
    const echo = !dated && question !== null && came >= question.at && (by === null || by >= question.at)
      ? isWholeLine(said, formsOf(lines)) || oneLineSaidAll(said, formsOf(lines, question.line))
      : !corrects && isEcho(said, formsOf(lines))
    if (tokens(said).length === 0 || misheard || (!answers && echo)) {
      setPulse(n => n + 1)
      return
    }
    touch()
    const request = withoutAddress(said, getProductName())
    // After a question the name alone is the answer ("Which app?").
    if (tokens(request).length > 0) hostRef.current.deliver(request)
    else if (question !== null) hostRef.current.deliver(said)
  }, [touch])

  /** The utterance in progress ended: its words leave the field. *nextBegan*:
   *  the server says that the next one had begun by then. *beganAt*: when the sound
   *  of its words began, where the recognizer says so. */
  const endUtterance = useCallback((nextBegan = false, beganAt?: number): Utterance => {
    const now = Date.now()
    const at = speech.current.at(now)
    const earliest = begunAfter.current ?? at
    const dated = speech.current.undated(now) === null && begunAfter.current === null
    const came = speech.current.firstWords(now)
    const since = dated ? at : Math.max(earliest, came - LATE_WORDS_MS)
    const last = speech.current.lastWords(now)
    const by = begunBy.current
    begunAfter.current = nextBegan ? since : null
    begunBy.current = nextBegan ? now : null
    const sounds = speech.current.sounds(now)
    const words = restoreField()
    speech.current.ended(now, at)
    return { words, since, sounds, nextBegan, heardFrom: beganAt, dated, came, last, begunBy: by }
  }, [restoreField])

  /** Try the next start again after `RESTART_RETRY_MS`, or give up. */
  const waitToStart = useCallback(() => {
    if (++refusals.current > RESTART_TRIES) {
      lose()
      return
    }
    phase.current = 'waiting'
    retryTimer.current = setTimeout(() => {
      retryTimer.current = null
      setSettled(n => n + 1)
    }, RESTART_RETRY_MS)
  }, [lose])

  const startCapture = useCallback((first: boolean) => {
    const h = hostRef.current
    base.current = h.textRef.current
    speech.current.reset(Date.now())
    begunAfter.current = begunBy.current = null
    barge.current.reset()
    clearBargeTimer()
    clearRollTimer()
    rolling.current = false
    const id = ++startId.current
    const gen = generation.current
    startDone.current = false
    firstStart.current = first
    // A session that closes while the start opens the microphone and its
    // audio records nothing: the start asks after each of its waits.
    const started = h.voice.startVoice({ duplex: true, silent: !first, wanted: () => gen === generation.current })
    if (!started) {
      // Refused at once. The first start says why itself (the setup line);
      // a next one waits for the last capture to drain, and tries again.
      if (first) close()
      else waitToStart()
      return
    }
    phase.current = 'starting'
    const settle = () => {
      if (id !== startId.current) return
      startDone.current = true
      setSettled(n => n + 1)
    }
    // A start that throws has failed as one that reports an error has: the
    // session closes as lost, with no retry, and the rejection ends here.
    void started.then(settle, () => {
      settle()
      if (id === startId.current && openRef.current) lose()
    })
  }, [clearBargeTimer, clearRollTimer, close, lose, waitToStart])

  /** End the capture and start the next one, below the stream's duration
   *  cap: at a quiet moment, or, past `ROLL_LATEST_MS`, with an utterance in
   *  progress (*quiet* false). That one's capture stops as a draft, so the
   *  drain still writes its last words to the field, and the capture's end
   *  sends them, as those of any capture that ended with no error. */
  const roll = useCallback((quiet = true) => {
    clearRollTimer()
    if (!openRef.current || phase.current !== 'capturing') return
    if (!quiet) {
      hostRef.current.voice.stopVoice()
      return
    }
    rolling.current = true
    hostRef.current.voice.disarmForSend()
  }, [clearRollTimer])

  /** A duplex provider has a sentence, or its audio plays: a roll now would change the voice. */
  const readsHere = useCallback(() => duplexReads() || (duplexLive() && playingRef.current), [])

  /** The capture's age passed `ROLL_AFTER_MS`: roll now if no utterance is in
   *  progress (`inProgress`), else at its end (`onEndpoint`), looking again
   *  every `SOUND_WITHOUT_WORDS_MS` for a sound that ended with no words, until
   *  `ROLL_LATEST_MS`. */
  const rollWhenQuiet = useCallback(() => {
    rollTimer.current = null
    const h = hostRef.current
    const now = Date.now()
    if (!inProgress(now) && !readsHere() && h.textRef.current === base.current) roll()
    else if (now - captureSince.current >= ROLL_LATEST_MS) roll(false)
    else rollTimer.current = setTimeout(rollWhenQuiet, Math.min(SOUND_WITHOUT_WORDS_MS, captureSince.current + ROLL_LATEST_MS - now))
  }, [roll, inProgress, readsHere])

  const openSession = useCallback(() => {
    if (!hostRef.current.available) return
    if (openRef.current) {
      if (phase.current === 'closed') startCapture(true)
      return
    }
    // The windows open only while a session is open, and its close forgets
    // them. The agent's voice up to now stays known, so a reply this press cut
    // off is still told from the person's first sentence.
    openRef.current = true
    beginVoiceSession()
    generation.current += 1
    barge.current = new BargeIn()
    refusals.current = 0
    backlog.current = ''
    backlogBehind.current = null
    setOpen(true)
    touch()
    startCapture(true)
  }, [startCapture, touch])

  // The capture's course: a start that recorded is the session's capture; one
  // that recorded nothing is tried again (the first one closes the session); a
  // capture that ended and drained starts the next one.
  useEffect(() => {
    if (!openRef.current) return
    if (phase.current === 'starting' && recording) {
      phase.current = 'capturing'
      refusals.current = 0
      captureSince.current = Date.now()
      // No utterance of the session began before the microphone recorded.
      if (firstStart.current) speech.current.reset(captureSince.current)
      clearRollTimer()
      rollTimer.current = setTimeout(rollWhenQuiet, ROLL_AFTER_MS)
      return
    }
    // A capture that ended with a voice error (the microphone, a dropped stream,
    // the stream's cap) is the error close's alone, below, even when the error
    // and the end come in one commit: nothing here takes its words out of the
    // field, keeps them for a press or starts a capture on the failed voice.
    if (voiceError) return
    if (phase.current === 'starting') {
      if (startDone.current && !transcribing) {
        if (firstStart.current) lose()
        else waitToStart()
      }
      return
    }
    if (phase.current === 'waiting') {
      if (retryTimer.current === null && !recording && !transcribing) startCapture(false)
      return
    }
    if (phase.current === 'capturing' && !recording && !transcribing) {
      // Ended by the session (`roll`), by a send, or by the voice on its own
      // with no error. Words the voice's own end cut off are sent as at an
      // endpoint. A send's end leaves the field to the send (`restoreField`).
      if (!rolling.current) hear(endUtterance())
      startCapture(false)
    }
  }, [recording, transcribing, settled, voiceError, clearRollTimer, rollWhenQuiet, lose, waitToStart, startCapture, hear, endUtterance])

  // A voice error ends the session: the next capture would fail the same way.
  // This close alone settles a capture that ended with one, and the field keeps
  // what it holds, words heard before the error included. A next capture that
  // failed to start (a microphone that opened with no audio track) ends it as
  // lost, at once: the session was listening, and says it stopped.
  useEffect(() => {
    if (!voiceError) return
    if (openRef.current && phase.current === 'starting' && !firstStart.current) lose()
    else close({ keepField: true })
  }, [voiceError, close, lose])
  // Computer Use turned off ends it too, and so does streaming turned off: only
  // a stream ends an utterance by itself.
  useEffect(() => { if (!host.available) (duplexSession() ? switchedOff : close)() }, [host.available, switchedOff, close])
  const streaming = voice.voice.streamEnabled
  useEffect(() => { if (!streaming) close() }, [streaming, close])
  // Typing in the field ends it as well, keeping the field: an edit stops the
  // capture's endpoints, and the field now holds the person's own words.
  const edited = voice.voiceOwned && voice.voice.recording && voice.editedDuringCapture
  useEffect(() => { if (edited) close({ keepField: true }) }, [edited, close])
  // A reply waits for the person's phrase while the capture hears them. A phrase that is only
  // said to have begun counts as long as a sound with no words: a noise has no end to wait for.
  useEffect(() => {
    if (!open) return
    setPersonSpeaks(() => {
      const now = Date.now()
      const said = begunBy.current !== null && now - begunBy.current < SOUND_WITHOUT_WORDS_MS
      return phase.current === 'capturing' && (said || speech.current.hears(now))
    })
    return () => setPersonSpeaks(null)
  }, [open])
  // A closed panel document listens to nothing.
  useEffect(() => () => {
    if (openRef.current) endVoiceSession()
    generation.current += 1
    for (const timer of [idleTimer, bargeTimer, retryTimer, rollTimer]) if (timer.current) clearTimeout(timer.current)
  }, [])

  /** Stop the reply now when the speech over it says so. */
  const checkBarge = useCallback(() => {
    bargeTimer.current = null
    if (!openRef.current) return
    const now = Date.now()
    if (barge.current.check(now, playingRef.current)) stopSpeaking()
    const due = barge.current.dueAt()
    if (due !== null && playingRef.current) bargeTimer.current = setTimeout(checkBarge, Math.max(0, due - now))
  }, [])
  const scheduleBarge = useCallback(() => {
    clearBargeTimer()
    checkBarge()
  }, [clearBargeTimer, checkBarge])

  useEffect(() => {
    if (!openRef.current || phase.current !== 'capturing') return
    const now = Date.now()
    speech.current.level(now, level)
    barge.current.level(now, level, playingRef.current)
    scheduleBarge()
  }, [level, scheduleBarge])

  useEffect(() => {
    if (!openRef.current || phase.current !== 'capturing' || !partial.trim()) return
    const now = Date.now()
    speech.current.words(now)
    // Only what plays now, or stopped within its echo tail, is the voice's own
    // sound: a line still queued has not been heard.
    barge.current.partial(now, isEcho(partial, playedSince(now - ECHO_TAIL_MS)), playingRef.current)
    scheduleBarge()
  }, [partial, scheduleBarge])

  /** The end of an utterance (the endpoint): its words leave the field, the
   *  capture goes on with the next utterance, and the words are sent. */
  const onEndpoint = useCallback((nextBegan = false, beganAt?: number) => {
    if (!openRef.current) return
    const h = hostRef.current
    const now = Date.now()
    const utterance = endUtterance(nextBegan, beganAt)
    clearBargeTimer()
    // An utterance already going, or the one this endpoint says began, waits
    // for its own end to roll (`rollWhenQuiet`). It is asked after the mark is
    // set and `speech.ended` ran (`endUtterance`), so it reads this endpoint's.
    if (now - captureSince.current >= ROLL_AFTER_MS && !inProgress(now) && !readsHere()) roll()
    else if (!h.voice.cutUtterance()) {
      // No stream to cut: the capture ends, and the next one starts once it drained.
      rolling.current = true
      h.voice.disarmForSend()
    }
    hear(utterance)
  }, [endUtterance, clearBargeTimer, roll, hear, inProgress, readsHere])

  /** Words a send did not deliver come back: into the field now when no
   *  utterance is in progress, else at its end (or when the session closes).
   *  *behind*: the phrases said after them. False when no session is open. */
  const handBack = useCallback((words: string, behind: ParkedPhrases | null = null): boolean => {
    if (!openRef.current) return false
    const h = hostRef.current
    if (behind && !backlog.current) backlogBehind.current = behind
    backlog.current = backlog.current ? afterFieldText(backlog.current, words) : words
    // Only between utterances, and only with no start out: a write under a live
    // span, or under one about to open, reads as typing and ends the session's
    // endpoints. The capture's span is moved onto the new field, which must
    // hold no word of an utterance for that. It asks `speaking`, not
    // `inProgress`: after an endpoint the server marked, no word of the next
    // utterance has reached the field, so this is the same put-back and cut
    // that endpoint just made, and it ends nothing. Waiting on the mark would
    // keep the words out of the field until an end a sound with no words
    // never sends.
    const between = !speech.current.speaking(Date.now()) && h.textRef.current === base.current
    if (between && (phase.current === 'waiting' || phase.current === 'capturing')) {
      restoreField()
      if (phase.current === 'capturing') h.voice.cutUtterance()
    }
    return true
  }, [restoreField])

  /** A check, taken now, that says whether the session that is current now
   *  (open, or the closed state after one) still is: every open and every
   *  close moves it on. A delivery that waits (the shell's live answer, the
   *  summon, `ask`) asks it before it sends, so words said in a session Stop
   *  listening, a hide or a screen lock ended are never sent after that end. */
  const sameSession = useCallback((): (() => boolean) => {
    const gen = generation.current
    return () => gen === generation.current
  }, [])

  /** An Escape while the session is open: the first arms, a second within
   *  `DOUBLE_ESCAPE_MS` closes it. False when no session is open. */
  const escape = useCallback((): boolean => {
    if (!openRef.current) return false
    const now = Date.now()
    if (lastEscape.current && now - lastEscape.current <= DOUBLE_ESCAPE_MS) close()
    else lastEscape.current = now
    return true
  }, [close])

  const isOpen = useCallback(() => openRef.current, [])

  // What a listening face shows, a session's or one capture's: the
  // microphone's level (0 to 1) for the level bars and the ring, and whether
  // speech is coming in now (a sound at the speech level, or words).
  const listens = open || (voice.voice.recording && voice.voiceOwned)
  const shownLevel = listens ? level : 0
  const hearing = listens && (level >= SPEECH_ONSET_LEVEL || partial.trim() !== '')

  return { open, isOpen, openSession, close, onEndpoint, handBack, escape, draft, pulse, sameSession, level: shownLevel, hearing }
}

export type HandsFreeSession = ReturnType<typeof useHandsFreeSession>

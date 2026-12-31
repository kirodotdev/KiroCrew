/**
 * The desktop agent's hands-free voice session: the panel keeps listening
 * across turns, also while a reply is read aloud, and answers only what is
 * said to it (`handsFree.ts` holds the rules).
 *
 * - It opens from the panel's switch to voice or the shortcut while voice is
 *   chosen, streaming is on and Computer Use is on (`open`). It closes on Stop,
 *   a double Escape, the shortcut, typing, Computer Use or streaming turned off,
 *   a voice error, a capture that will not start again, or `SESSION_IDLE_MS`
 *   without an utterance meant for the agent (`close`), which first lets the
 *   utterance in progress end and be judged. Typing in the field and a voice
 *   error close it and leave the field as it is. Every other close but the
 *   shortcut's takes the words of the utterance in progress out of the field:
 *   nothing judged them.
 * - One capture serves the whole session, with the microphone open throughout.
 *   It asks the server to end each utterance on silence, with no model, and
 *   each end (the endpoint) hands its words here instead of to the field's
 *   send: the field goes back to what it held, and the capture's next words
 *   start a new utterance on the same stream (`cutUtterance`). The session
 *   puts the field back only while it holds what the voice last wrote: a
 *   field a send, Clear or typing wrote since stays as they left it
 *   (`restoreField`). A document going away keeps, as its draft, the field
 *   that check would leave (`draft`), never words nothing judged. Past
 *   `ROLL_AFTER_MS` the capture ends at a quiet moment and the next one starts,
 *   below the stream's duration cap; past `ROLL_LATEST_MS` it ends even with an
 *   utterance in progress, whose words, the drain's last ones included, are
 *   kept for a press. The capture leaves a reply playing (`duplex`).
 * - Speech over a reply stops it (`BargeIn`), unless it is the reply's own
 *   sound. Once that sound has come back `ECHO_STRIKES` times, speech stops no
 *   reply for the rest of the session; the shortcut and the switch still do.
 * - An utterance began when the capture level first reached speech for it
 *   (`SpeechStart`), not when its words arrived: the echo rule, the follow-up
 *   windows and the addressee check's "spoke lately" all read that one time.
 *   An endpoint the server sent once the next utterance had begun says so
 *   (`next_began`): that one may be dated by the endpoint's arrival, so no
 *   reply's window takes it, and neither the roll nor the idle close ends the
 *   capture before its end unless it drains. Whether the person is speaking is
 *   `SpeechStart.speaking` alone, a sound at the speech level or words; whether
 *   words of an utterance can still come is that or the mark (`inProgress`).
 *   The idle close and the roll ask `inProgress`; a send's words handed back
 *   ask `speaking`.
 * - An utterance the core rules cannot place goes to the gateway's addressee
 *   check (`voice.addressed`), which answers none whenever it cannot tell. An
 *   answer for words a later utterance's delivery overtook holds them rather
 *   than sending them after it.
 * - The person's start of listening and a whole reply played to its end
 *   (`onReplyPlayed`) each open the turn window: the first utterance that begins
 *   within `FOLLOW_UP_MS` needs no name. After a reply that ended on a question
 *   it is taken before the check. Otherwise the check goes first, and the window
 *   takes the utterance only when no decision model judged it. A capture the
 *   session starts by itself opens no window.
 * - Words judged meant for the agent go to `deliver`. Words judged none, words
 *   judged the agent's own voice and words cut off by a capture that ended with
 *   no error are kept in memory for `FOLLOW_UP_MS` and nowhere else: the ghost
 *   pulses once, and a press on it in that time takes them (`takeHeard`). Words
 *   a send gives back (`handBack`) join the field at once, or at the end of the
 *   utterance in progress.
 * - For the session's face it gives the microphone's level (`level`) and
 *   whether speech is coming in now (`hearing`); both are empty while no
 *   session is open.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { api } from '../../api/client'
import { useAppSelector } from '../../store'
import type { ComposerVoice } from '../../chat-core/composer/useComposerVoice'
import { getProductName } from '../../i18n'
import { lastHeard, onReplyPlayed, playedSince } from '../../lib/spokenLines'
import { beginVoiceSession, dropDuplex, duplexLive, duplexReads, duplexSession, endVoiceSession, onListeningOff } from '../../lib/duplexVoice'
import { stopSpeaking } from '../chat/speakReply'
import {
  addressee,
  afterFieldText,
  asksQuestion,
  BargeIn,
  type Came,
  DOUBLE_ESCAPE_MS,
  ECHO_TAIL_MS,
  FOLLOW_UP_MS,
  isEcho,
  type PlaySpan,
  ROLL_AFTER_MS,
  ROLL_LATEST_MS,
  SESSION_IDLE_MS,
  SOUND_WITHOUT_WORDS_MS,
  SPEECH_ONSET_LEVEL,
  SpeechStart,
  tokens,
  voiceAt,
} from './handsFree'

export interface HandsFreeHost {
  voice: ComposerVoice
  /** The field's words now, and its setter. */
  textRef: MutableRefObject<string>
  setText: (value: string) => void
  /** Words judged meant for the agent: the panel sends or steers them. */
  deliver: (words: string) => void
  /** The agent's last written line, when nothing was read aloud. */
  lastLine: () => string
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

/** How many stretches of the agent's voice the echo rule remembers. */
const PLAY_SPANS = 8

/** A time window: an utterance that begins in it is a follow-up. */
interface Window {
  from: number
  until: number
}

function inWindow(at: number, window: Window | null): boolean {
  return window !== null && window.from <= at && at <= window.until
}

/** The turn window that opens at *at*. */
const turnWindow = (at: number, asked: boolean) => ({ from: at, until: at + FOLLOW_UP_MS, asked, by: wordsBy(at) })
/** The latest the words of an utterance come that began within `FOLLOW_UP_MS` of *at*. */
const wordsBy = (at: number) => at + FOLLOW_UP_MS + SOUND_WITHOUT_WORDS_MS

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
  const speech = useRef(new SpeechStart(0))
  /** The last endpoint came once the utterance after it had begun (the
   *  server's `next_began`): that one may be dated by the endpoint's arrival,
   *  so it takes no reply's window, and no end of the capture the session
   *  makes comes before its own end unless it drains (`inProgress`). */
  const begunBefore = useRef(false)
  /** Whether words of an utterance can still come on this capture: the person is
   *  speaking, or the last endpoint said the next utterance began and its own end
   *  has not come. Every end of the capture the session makes asks it. */
  const inProgress = useCallback((now: number) => speech.current.speaking(now) || begunBefore.current, [])
  /** Bumped on every open and close: an answer for an older session is dropped. */
  const generation = useRef(0)
  /** This session's utterances whose decision-model answer is still out. A
   *  close returns it to 0, and an answer for an older session counts nothing. */
  const judging = useRef(0)
  /** Utterances judged so far, and the newest of them whose words went to the
   *  agent: an addressee answer for words older than ones already delivered
   *  holds them, so a check that answers late never sends an instruction after
   *  the one said since. */
  const said = useRef(0)
  const sent = useRef(0)
  const barge = useRef(new BargeIn())
  const bargeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** The turn window: after the person started listening, and after a reply
   *  played to its end. *asked*: the reply ended on a question. *by*: the
   *  latest its words may come. The other window is the one after a bare name. */
  const turn = useRef<(Window & { asked: boolean; by: number }) | null>(null)
  const named = useRef<Window | null>(null)
  /** When the last utterance that was no echo began. */
  const lastBegan = useRef(0)
  const lastEscape = useRef(0)

  /** Words judged none, kept for `FOLLOW_UP_MS`, and the ghost's pulse count. */
  const heard = useRef<string | null>(null)
  const heardTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [pulse, setPulse] = useState(0)
  /** The words kept for a press, shown on the control that takes them. */
  const [heardWords, setHeardWords] = useState<string | null>(null)
  /** When they go, as `Date.now()` tells it: the timer's own end, so every
   *  face that shows them counts down to the one moment. */
  const [heardUntil, setHeardUntil] = useState(0)
  const holding = heardWords !== null

  // The agent's voice, as stretches of audio: what the echo rule reads.
  const playing = useAppSelector(s => s.chat.voicePlaying)
  const playingRef = useRef(playing)
  playingRef.current = playing
  const spans = useRef<PlaySpan[]>([])
  useEffect(() => {
    const now = Date.now()
    if (playing) {
      spans.current = [...spans.current.slice(1 - PLAY_SPANS), { since: now, ended: null }]
      return
    }
    const last = spans.current.at(-1)
    if (last && last.ended === null) last.ended = now
  }, [playing])

  // A whole reply played to its end: the turn window opens at that end, only
  // while a session is open. The turn can end well after its audio: a sentence
  // said in between was the next one, so the one after it gets no window. A
  // question's window stays open for the answer said again.
  useEffect(() => onReplyPlayed(({ last, at }) => {
    if (!openRef.current) return
    const asked = asksQuestion(last)
    turn.current = asked || lastBegan.current < at ? turnWindow(at, asked) : null
  }), [])

  const forgetHeard = useCallback(() => {
    if (heardTimer.current) clearTimeout(heardTimer.current)
    heardTimer.current = null
    heard.current = null
    setHeardWords(null)
  }, [])

  /** Keep *words*, which nothing sent, for `FOLLOW_UP_MS`: the ghost pulses,
   *  and a press in that time takes them. */
  const hold = useCallback((words: string) => {
    forgetHeard()
    heard.current = words
    setHeardWords(words)
    setHeardUntil(Date.now() + FOLLOW_UP_MS)
    setPulse(n => n + 1)
    heardTimer.current = setTimeout(forgetHeard, FOLLOW_UP_MS)
  }, [forgetHeard])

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
    return { field: back ? afterFieldText(start, back) : start, words: own === null ? '' : own.words.trim() }
  }, [])

  /** Take the utterance's words out of the field and return them (`leftField`);
   *  the next utterance starts from what the field is then. */
  const restoreField = useCallback((): string => {
    const { field, words } = leftField()
    backlog.current = ''
    hostRef.current.setText(field)
    base.current = field
    barge.current.reset()
    return words
  }, [leftField])

  /** The field as a draft to keep past this document: with a session open,
   *  the field `restoreField` would leave, so words no check has judged are
   *  not kept; with none, the field as it is, dictation's words included,
   *  since only the person said those to the field. *switchedOff*: the preview went off and
   *  took the panel, so a provider's session keeps its words, as `switchedOff` does. Reads only. */
  const draft = useCallback((switchedOff = false): string => {
    const field = hostRef.current.textRef.current
    if (!openRef.current) return field
    if (!switchedOff || !duplexSession()) return leftField().field
    return backlog.current ? afterFieldText(field, backlog.current) : field
  }, [leftField])

  /** Words a send gave back during the utterance join the field as it stands. */
  const keepBacklog = useCallback(() => {
    if (!backlog.current) return
    const h = hostRef.current
    h.setText(afterFieldText(h.textRef.current, backlog.current))
    backlog.current = ''
  }, [])

  const close = useCallback((opts?: { keepCapture?: boolean; keepField?: boolean }) => {
    if (!openRef.current) return
    openRef.current = false
    endVoiceSession()
    const wasStarting = phase.current === 'starting'
    const wasCapturing = phase.current === 'capturing'
    phase.current = 'closed'
    generation.current += 1
    judging.current = 0
    setOpen(false)
    for (const timer of [idleTimer, retryTimer]) {
      if (timer.current) clearTimeout(timer.current)
      timer.current = null
    }
    clearBargeTimer()
    clearRollTimer()
    // Words kept for a press were never the field's (judged none or an echo,
    // or cut off by an end with no error): every close forgets them, whatever
    // it does with the field.
    forgetHeard()
    turn.current = null
    named.current = null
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
    // Nothing judged the utterance in progress: its words leave the field.
    if (live) v.cancelVoice()
    restoreField()
  }, [clearBargeTimer, clearRollTimer, forgetHeard, restoreField, keepBacklog])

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

  /** An utterance meant for the agent came: the session stays open for
   *  `SESSION_IDLE_MS` more. It then waits for a decision still out, and for
   *  an utterance in progress (`inProgress`) up to `FOLLOW_UP_MS`, so it is
   *  judged first; one still in progress then stays in the field. */
  const touch = useCallback(() => {
    if (idleTimer.current) clearTimeout(idleTimer.current)
    const idle = (waited: boolean) => {
      idleTimer.current = null
      const speaking = inProgress(Date.now())
      if (judging.current > 0 || (speaking && !waited)) {
        idleTimer.current = setTimeout(() => idle(true), FOLLOW_UP_MS)
        return
      }
      close({ keepField: speaking })
    }
    idleTimer.current = setTimeout(() => idle(false), SESSION_IDLE_MS)
  }, [close, inProgress])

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
    begunBefore.current = false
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
   *  progress (*quiet* false). Nothing judges that one: its capture stops as a
   *  draft, so the drain still writes its last words to the field, and the
   *  capture's end keeps them for a press, as those of any capture that ended
   *  with no error. */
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
    setOpen(true)
    touch()
    startCapture(true)
  }, [startCapture, touch])

  // A speech model still loading gets what the microphone recorded only once
  // it is ready: the sound is kept until then, and its words have a whole
  // window's time from there.
  const loading = !!voice.voice.download
  useEffect(() => {
    if (!loading) return
    const s = speech.current
    s.keep(Infinity)
    return () => {
      const by = wordsBy(Date.now())
      s.keep(by)
      if (turn.current) turn.current.by = by
    }
  }, [loading])

  // The capture's course: a start that recorded is the session's capture; one
  // that recorded nothing is tried again (the first one closes the session); a
  // capture that ended and drained starts the next one.
  useEffect(() => {
    if (!openRef.current) return
    if (phase.current === 'starting' && recording) {
      phase.current = 'capturing'
      refusals.current = 0
      captureSince.current = Date.now()
      // The session's first capture is the person's own start. No utterance of
      // it began before the microphone recorded.
      if (firstStart.current) {
        speech.current.reset(captureSince.current)
        turn.current = turnWindow(captureSince.current, false)
      }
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
      // with no error. Words the voice's own end cut off were never judged:
      // they leave the field and are kept, as a none is, for a press to take.
      // A send's end leaves the field to the send (`restoreField`). Either way
      // the sentence of an open window is spent.
      if (!rolling.current) {
        turn.current = null
        const words = restoreField()
        if (tokens(words).length > 0) hold(words)
      }
      startCapture(false)
    }
  }, [recording, transcribing, settled, voiceError, clearRollTimer, rollWhenQuiet, lose, waitToStart, startCapture, restoreField, hold])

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
  // A closed panel document listens to nothing.
  useEffect(() => () => {
    if (openRef.current) endVoiceSession()
    generation.current += 1
    for (const timer of [idleTimer, bargeTimer, heardTimer, retryTimer, rollTimer]) if (timer.current) clearTimeout(timer.current)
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

  /** *words* go to the agent; *seq* is the utterance they are, the newest by
   *  default (a press). */
  const meant = useCallback((words: string, seq = said.current) => {
    sent.current = seq
    touch()
    forgetHeard()
    hostRef.current.deliver(words)
  }, [touch, forgetHeard])

  /** Who *words*, which began at *at*, are for, and what that does. *came*:
   *  when its words came (`SpeechStart.came`). *early*: they began before the
   *  last endpoint came, so no reply's window takes them. */
  const judge = useCallback((words: string, at: number, came: Came, early: boolean) => {
    const h = hostRef.current
    const now = Date.now()
    const seq = ++said.current
    // An utterance the endpoint's arrival may date still began after the start.
    const next = early && turn.current?.from !== captureSince.current ? null : turn.current
    // Words of no sound the meter showed began at some moment up to
    // `SOUND_WITHOUT_WORDS_MS` before they came. The window takes them when all
    // of that is in it; they use it up when any of it is, unless they are a reply's.
    const soonest = came.heard ? at : Math.max(at, came.at - SOUND_WITHOUT_WORDS_MS)
    // An answer may repeat the question's words; after any other reply, words
    // that repeat it may be its sound, however late they come.
    const own = !came.heard && isEcho(words, playedSince(next?.asked ? soonest : at))
    const inTurn = next !== null && (came.heard
      ? inWindow(at, next) && came.at <= next.by
      : !own && soonest >= next.from && came.at <= next.until)
    // The answer to a question goes before the check.
    const answers = next?.asked === true && inTurn
    const verdict = addressee(words, {
      voice: voiceAt(at, spans.current),
      followUp: answers || inWindow(at, named.current),
      // Its echo is what played from just before the words began on, not a
      // line still queued.
      spoken: playedSince(at - ECHO_TAIL_MS),
      productName: getProductName(),
    })
    if (verdict.to === 'empty') return
    if (verdict.to === 'echo') {
      // The echo rule decides only that nothing sends it: words that repeat
      // the voice may still be the person's, so they are kept, as a none is,
      // for a press to take.
      hold(words)
      return
    }
    // A window takes one utterance, sent or held: the first that began in it,
    // or whose words came in it when no sound dates it. One that began before
    // it opened leaves it to the next. A question waits for its answer: one
    // with no name that no sound dates, or that began before the last endpoint
    // came, leaves it open too.
    const byName = verdict.to !== 'open'
    const quiet = !came.heard && (!own || byName)
    const held = turn.current
    if (inTurn || (held && (!held.asked || (next !== null && (came.heard || byName)))
      && (came.heard ? at >= held.from : quiet && came.at >= held.from))) turn.current = null
    if (came.heard || quiet) lastBegan.current = came.heard ? at : came.at
    if (inWindow(at, named.current)) named.current = null
    switch (verdict.to) {
      case 'name':
        touch()
        // The window opens where the name ended: at a sound already going
        // after it (`SpeechStart.ended`), else now.
        named.current = { from: speech.current.at(now), until: now + FOLLOW_UP_MS }
        return
      case 'agent':
        meant(verdict.words, seq)
        return
      case 'open': {
        const gen = generation.current
        const lastLine = lastHeard() ?? h.lastLine()
        const lastSpan = spans.current.at(-1)
        const spokeRecently = playingRef.current
          || (lastSpan?.ended != null && at - lastSpan.ended <= FOLLOW_UP_MS)
        judging.current += 1
        // The check answers within its deadline (`ADDRESSED_DEADLINE_MS`), so a
        // stalled one ends as a none and the idle timeout does not wait on it.
        void api.desktopAgentAddressed(verdict.words, lastLine, spokeRecently).then(answer => {
          if (gen !== generation.current) return
          judging.current -= 1
          // Words a later utterance's delivery overtook are held, not sent
          // after it.
          const taken = answer === 'unjudged' ? inTurn : answer !== 'none'
          if (!taken || seq < sent.current) hold(verdict.words)
          else meant(verdict.words, seq)
        })
        return
      }
    }
  }, [meant, hold, touch])

  /** The end of an utterance (the endpoint): its words leave the field, the
   *  capture goes on with the next utterance, and the words are judged. */
  const onEndpoint = useCallback((nextBegan = false) => {
    if (!openRef.current) return
    const h = hostRef.current
    const now = Date.now()
    const at = speech.current.at(now)
    const came = speech.current.came(now)
    const early = begunBefore.current
    begunBefore.current = nextBegan
    const words = restoreField()
    speech.current.ended(now, at)
    clearBargeTimer()
    // An utterance already going, or the one this endpoint says began, waits
    // for its own end to roll (`rollWhenQuiet`). It is asked after the mark is
    // set and `speech.ended` ran above, so it reads this endpoint's.
    if (now - captureSince.current >= ROLL_AFTER_MS && !inProgress(now) && !readsHere()) roll()
    else if (!h.voice.cutUtterance()) {
      // No stream to cut: the capture ends, and the next one starts once it drained.
      rolling.current = true
      h.voice.disarmForSend()
    }
    judge(words, at, came, early)
  }, [restoreField, clearBargeTimer, roll, judge, inProgress, readsHere])

  /** Words a send did not deliver come back: into the field now when no
   *  utterance is in progress, else at its end (or when the session closes).
   *  False when no session is open. */
  const handBack = useCallback((words: string): boolean => {
    if (!openRef.current) return false
    const h = hostRef.current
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
   *  summon, `ask`) asks it before it sends, so words judged by a session Stop
   *  listening, a hide or a screen lock ended are never sent after that end. */
  const sameSession = useCallback((): (() => boolean) => {
    const gen = generation.current
    return () => gen === generation.current
  }, [])

  /** A press on the ghost while words judged none are kept: they are taken as
   *  meant for the agent. False when none are kept. */
  const takeHeard = useCallback((shown: string | null = heard.current): boolean => {
    const words = heard.current
    if (words === null || words !== shown) return false
    meant(words)
    return true
  }, [meant])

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

  return { open, isOpen, openSession, close, onEndpoint, handBack, takeHeard, escape, draft, holding, heard: heardWords, heardUntil, pulse, sameSession, level: shownLevel, hearing }
}

export type HandsFreeSession = ReturnType<typeof useHandsFreeSession>

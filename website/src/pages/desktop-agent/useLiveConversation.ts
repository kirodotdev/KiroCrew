/**
 * The conversation with a voice that talks by itself (`lib/liveConversation.ts`), in the place of
 * the hands-free session while the owner chose that voice: it opens and closes by the same presses,
 * so the panel has one voice session and does not know which.
 *
 * - The gateway hears, answers, starts tasks and stops them. The panel sends the microphone and
 *   plays what comes, and never sends what was said to the chat.
 * - It stays open while a task works, and closes `SESSION_IDLE_MS` after the last sign of anybody.
 * - An end never stops a task. A connection that is lost says so, with Retry.
 * - What was said stays readable until the gateway forgets it. The next conversation goes on from it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useStreamingStt } from '../../hooks/useStreamingStt'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { LiveConversation, NOTHING_SAID, type LiveTalk } from '../../lib/liveConversation'
import { i18nT } from '../../i18n/t'
import { BARGE_IN_LEVEL, DOUBLE_ESCAPE_MS, LATE_WORDS_MS, SESSION_IDLE_MS, SPEECH_ONSET_LEVEL } from './handsFree'
import type { HandsFreeSession } from './useHandsFreeSession'

/** A breath between two words is no end of speech: the icon keeps listening through it. */
export const HEARING_HOLD_MS = 700

/** The gateway keeps what was said this long after the last socket (`KEEP_SECS`), and a page that lost
 *  it does not hear that it forgot. */
export const KEEP_SAID_MS = 600_000

/** The gateway's codes for an end the owner made: no failure. */
const OWNERS_ENDS: ReadonlySet<string> = new Set(['duplex_off', 'duplex_provider_changed'])

/** The words for an end, by its code. *lost*: the connection is gone and no frame said why. */
export function talkEndKey(code: string, lost: boolean): string {
  switch (code) {
    case 'duplex_not_ready': return 'desktopAgent.panel.live_voice_not_ready'
    case 'duplex_no_permission': return 'desktopAgent.panel.live_voice_no_permission'
    case 'duplex_account_waits': return 'desktopAgent.panel.live_voice_account_waits'
    case 'duplex_too_many': return 'desktopAgent.talk.too_many'
    case 'duplex_moved': return 'desktopAgent.talk.moved'
    case 'duplex_max_duration': return 'desktopAgent.talk.longest'
    default: return code || lost ? 'desktopAgent.talk.lost' : ''
  }
}

export interface LiveConversationInputs {
  /** The provider whose model talks by itself, or '' for the hands-free session. */
  provider: string
  /** Changes when the gateway forgets what was said (`voice_forgotten` of the State). */
  forgotten: number
  /** Changes with the confirmation of the AWS account that hears it (`voice_consent` of the State). */
  consent: number
  /** Computer Use and voice input are on, or not known yet. */
  available: boolean
  /** The panel's own run is at work. */
  busy: boolean
  /** The owner switched off what it needs. */
  onOff: () => void
}

const nothing = () => {}
const NO_ERROR = { code: '', words: '' }

export function useLiveConversation(typed: HandsFreeSession, inputs: LiveConversationInputs) {
  const inputsRef = useRef(inputs)
  inputsRef.current = inputs
  const [open, setOpen] = useState(false)
  const openRef = useRef(false)
  const [said, setSaid] = useState<LiveTalk>(NOTHING_SAID)
  const saidRef = useRef(said)
  saidRef.current = said
  /** The open conversation has told something. Until then the tasks are what was known before. */
  const [told, setTold] = useState(false)
  /** The gateway listens. Until then it may wait for a sign-in; what is said is kept. */
  const [ready, setReady] = useState(false)
  const [error, setError] = useState(NO_ERROR)
  const [micLevel, setMicLevel] = useState(0)
  const [hearing, setHearing] = useState(false)
  const loud = micLevel >= SPEECH_ONSET_LEVEL
  useEffect(() => {
    if (loud) { setHearing(true); return }
    const timer = setTimeout(() => setHearing(false), HEARING_HOLD_MS)
    return () => clearTimeout(timer)
  }, [loud])
  const [voiceLevel, setVoiceLevel] = useState(0)
  /** Runs from an end until the gateway tells of a conversation that goes on. */
  const expiry = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const live = useRef<LiveConversation | null>(null)
  const socket = useRef<WebSocket | null>(null)
  const lastEscape = useRef(0)

  const busy = inputs.busy || said.tasks.some(task => task.state === 'running' || task.state === 'job')
  const busyRef = useRef(busy)
  busyRef.current = busy
  const idle = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const closeRef = useRef<() => void>(nothing)
  /** When the microphone last heard somebody. */
  const lastSound = useRef(0)
  /** A sign of somebody: it stays open for `SESSION_IDLE_MS` more. It then waits for a sentence in
   *  progress, whose words come at its end, but not for ever: a room can have a steady noise. */
  const touch = useCallback(() => {
    clearTimeout(idle.current)
    const end = (latest: number) => {
      const now = Date.now()
      if (busyRef.current) touch()
      else if (now < latest && now - lastSound.current < LATE_WORDS_MS) idle.current = setTimeout(() => end(latest), LATE_WORDS_MS)
      else closeRef.current()
    }
    idle.current = setTimeout(() => end(Date.now() + SESSION_IDLE_MS), SESSION_IDLE_MS)
  }, [])

  const { start, cancel, recording } = useStreamingStt({
    // Every word of it comes by the conversation itself.
    onPartial: nothing,
    onFinal: nothing,
    onStopped: nothing,
    onLevel: level => {
      setMicLevel(level)
      if (level >= SPEECH_ONSET_LEVEL) lastSound.current = Date.now()
      live.current?.personSounds(level >= BARGE_IN_LEVEL)
    },
    onError: (message, code = '') => {
      if (!openRef.current) return
      const lost = socket.current !== null && socket.current.readyState > WebSocket.OPEN
      closeRef.current()
      if (OWNERS_ENDS.has(code)) {
        setSaid(NOTHING_SAID)
        inputsRef.current.onOff()
        return
      }
      const key = talkEndKey(code, lost)
      setError({ code, words: key ? i18nT(key) : message })
    },
  })

  const closeLive = useCallback(() => {
    openRef.current = false
    clearTimeout(idle.current)
    lastEscape.current = 0
    setOpen(false)
    cancel()
    socket.current = null
    live.current?.close()
    live.current = null
    // A try to go on that failed is no new end.
    expiry.current ??= setTimeout(() => { expiry.current = undefined; setSaid(NOTHING_SAID) }, KEEP_SAID_MS)
    setTold(false)
    setReady(false)
    setMicLevel(0)
    setVoiceLevel(0)
  }, [cancel])
  closeRef.current = closeLive

  const openLive = useCallback(() => {
    if (openRef.current || !inputsRef.current.available) return
    openRef.current = true
    setOpen(true)
    const onTalk = (now: LiveTalk) => {
      clearTimeout(expiry.current)
      expiry.current = undefined
      setTold(true)
      setSaid(now)
    }
    const talk = new LiveConversation(inputsRef.current.provider, { onReady: () => setReady(true), onTalk, onSign: touch, onLevel: setVoiceLevel }, saidRef.current, inputsRef.current.consent)
    live.current = talk
    talk.unlock()
    touch()
    const wanted = () => live.current === talk
    void start({ wanted, socket: () => (socket.current = talk.socket()) }).then(started => {
      if (!started && wanted()) closeLive()
    }, () => { if (wanted()) closeLive() })
  }, [start, closeLive, touch])

  // The microphone is the panel's: every dashboard window's dictation stops.
  useEffect(() => { if (recording) desktopAgentBridge()?.claimMic() }, [recording])
  // Stop talking, as the panel's Stop reading: the voice alone.
  useEffect(() => {
    if (!open) return
    const hush = () => live.current?.hush()
    window.addEventListener('voice-stop', hush)
    return () => window.removeEventListener('voice-stop', hush)
  }, [open])
  // Another voice, or none: what is open ends with it, a microphone still asked for too. The
  // gateway's own word for it can come later than the State. An error was of the voice chosen then.
  useEffect(() => {
    if (openRef.current) { closeRef.current(); inputsRef.current.onOff() }
    setError(NO_ERROR)
  }, [inputs.provider, inputs.available])
  // The gateway forgets it with what it needs, after a while too.
  useEffect(() => { live.current?.forget(); setSaid(NOTHING_SAID) }, [inputs.provider, inputs.available, inputs.forgotten])
  // The panel can go while its page stays.
  useEffect(() => () => {
    clearTimeout(idle.current)
    clearTimeout(expiry.current)
    live.current?.close()
    live.current = null
  }, [])

  const { isOpen: typedOpen, openSession: openTyped, close: closeTyped, handBack: typedHandBack, escape: typedEscape } = typed
  const isOpen = useCallback(() => openRef.current || typedOpen(), [typedOpen])
  const openSession = useCallback(() => {
    setError(NO_ERROR)
    if (inputsRef.current.provider) openLive()
    else openTyped()
  }, [openLive, openTyped])
  const close = useCallback((opts?: Parameters<typeof closeTyped>[0]) => {
    if (openRef.current) closeLive()
    else closeTyped(opts)
  }, [closeLive, closeTyped])
  // The field is the person's own while the voice talks by itself: words go back into it at once.
  const handBack = useCallback(
    (...args: Parameters<typeof typedHandBack>) => !openRef.current && typedHandBack(...args),
    [typedHandBack],
  )
  /** The person typed into the panel's field, which ends the hands-free session too. */
  const typedIn = useCallback(() => { if (openRef.current) closeLive() }, [closeLive])
  const escape = useCallback(() => {
    if (!openRef.current) return typedEscape()
    const now = Date.now()
    if (lastEscape.current && now - lastEscape.current <= DOUBLE_ESCAPE_MS) closeLive()
    else lastEscape.current = now
    return true
  }, [closeLive, typedEscape])

  const talk = useMemo(() => (!open ? null : told ? said : { ...said, tasks: [] }), [open, told, said])
  const shown = useMemo(() => (open || said !== NOTHING_SAID ? said : null), [open, said])
  return {
    ...typed,
    open: open || typed.open,
    isOpen,
    openSession,
    close,
    handBack,
    escape,
    typedIn,
    level: open ? (said.speaking ? voiceLevel : micLevel) : typed.level,
    hearing: open ? hearing : typed.hearing,
    /** It opens, and nobody hears yet. */
    connecting: open && !(ready && recording),
    /** The conversation that is open now, or null. */
    talk,
    /** What was said, also for a while after its end, or null. */
    said: shown,
    /** The gateway tells of its tasks now. */
    told: open && told,
    error: error.words,
    errorCode: error.code,
  }
}

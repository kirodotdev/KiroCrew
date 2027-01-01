/**
 * The desktop agent panel's voice session over a duplex provider: one socket that
 * carries the microphone out and the reply's audio back.
 *
 * `voiceSessionSocket` stands where the speech-to-text socket stands, so the capture
 * does not know which one it has. A session has one recognizer from its start to its
 * end: when the provider ends, the listening ends, and nothing is opened in its place.
 *
 * Module state, as in `autoSpeakSlots.ts`: only the panel's document opens a hands-free
 * session, so in every other window nothing here is ever live.
 */
import { useSyncExternalStore } from 'react'

const DUPLEX_PATH = '/api/computer-use/desktop-agent/voice'
/** The gateway's `MAX_SAY_CHARS`: a longer sentence goes to text-to-speech. */
const MAX_SAY_CHARS = 2000

/** The gateway's codes for an end the owner made: what listening needs is off (Computer Use,
 *  the preview or voice input), or the choice is another now. */
const OWNERS_ENDS: ReadonlySet<unknown> = new Set(['duplex_off', 'duplex_provider_changed'])
/** The session reached its longest time: an end, and no failure. */
const LONGEST = 'duplex_max_duration'

/** Why a provider did not start, where the page has words for it. Each names what to do, so the
 *  next conversation asks the same provider again. */
const START_CODES: ReadonlySet<unknown> = new Set(['duplex_not_ready', 'duplex_no_permission', 'duplex_no_answer', 'duplex_account_waits', 'duplex_too_many'])

/** The gateway's own close, once it relayed the last words. */
const CLEAN_CLOSE = 1000

/** `done`: it was read. `cut`: it was stopped, or ended with some of it heard, so nothing
 *  reads it again. `tts`: nothing of it was heard, and text-to-speech reads it. */
export type SaidHow = 'done' | 'cut' | 'tts'

export interface Reading {
  /** What the gateway has read in the sentence's place: markup out, secrets masked. */
  onSentence: (text: string) => void
  /** One WAV piece, and with the first one the words the provider really says. */
  onAudio: (wavBase64: string, words?: string) => void
}

interface Asked {
  id: string
  heard: boolean
  reading: Reading
  settle: (how: SaidHow) => void
}

/** The panel's newest State: the provider the owner picked, by name, or ''. */
let picked = ''
/** Whether its model talks by itself, over sockets of its own (`liveConversation.ts`). */
let talks = false
/** Whether a session over it could open now: Computer Use is on. */
let usable = false
/** A picked provider that failed or ended by itself: speech-to-text listens in its place
 *  until the choice changes or the page is loaded again. */
let skipped = ''
/** The one the open voice session runs over, '' for speech-to-text, null with none open. */
let inUse: string | null = null
/** The State's `voice_consent`: the newest, and the one the open session began with. */
let consent = 0
let inUseConsent = 0
let live: DuplexSocket | null = null
/** The newest capture's, from its start. */
let newest: DuplexSocket | null = null
const listeners = new Set<() => void>()
const enders = new Set<(longest: boolean) => void>()

const next = () => (usable && picked !== skipped ? picked : '')

function subscribe(tell: () => void): () => void {
  listeners.add(tell)
  return () => { listeners.delete(tell) }
}

/** Hear that the session ended with no failure: the owner ended what it needs, or it
 *  reached its *longest* time. Returns the unsubscribe. */
export function onListeningOff(listener: (longest: boolean) => void): () => void {
  enders.add(listener)
  return () => { enders.delete(listener) }
}

/** The saved choice, and whether it is *canOpen* now: another name, or the other way to talk
 *  (*byItself*), is another choice. A session open by now ends when that one is picked: what it
 *  heard would still go to the panel's chat. *seen* is the State's `voice_consent`. */
export function setDuplexPicked(name: string, canOpen = true, byItself = false, seen = 0): void {
  consent = seen
  if (picked === name && usable === canOpen && talks === byItself) return
  if (picked !== name || talks !== byItself) skipped = ''
  const ends = byItself && !talks && inUse !== null
  picked = name
  talks = byItself
  usable = canOpen
  listeners.forEach(tell => tell())
  if (ends) enders.forEach(end => end(false))
}

/** Whether listening needs no speech-to-text of its own: the open session runs over a
 *  provider, or with none open the next one would. */
export function useDuplexListens(): boolean {
  return useSyncExternalStore(subscribe, () => (inUse ?? next()) !== '')
}

/** A hands-free session opened: it keeps what is picked by now to its end. */
export function beginVoiceSession(): void {
  inUse = next()
  inUseConsent = consent
  listeners.forEach(tell => tell())
}

export function endVoiceSession(): void {
  inUse = null
  listeners.forEach(tell => tell())
}

/** Whether the open voice session runs over a provider. */
export function duplexSession(): boolean {
  return !!inUse
}

/** Whether a provider holds the voice session now. */
export function duplexLive(): boolean {
  return live !== null
}

/** Whether a sentence is with the provider: asked for, and not yet settled. */
export function duplexReads(): boolean {
  return live?.reads === true
}

/** The socket of a hands-free capture: the provider's while one is in use, else the
 *  speech-to-text one at *sttUrl*. */
export function voiceSessionSocket(sttUrl: string): WebSocket {
  // It has every member the capture uses of a WebSocket, and no other.
  return inUse ? (newest = new DuplexSocket(sttUrl, inUse, inUseConsent)) as unknown as WebSocket : new WebSocket(sttUrl)
}

/** Close the provider's socket now: sound not sent stays here, and no last words are waited for. */
export function dropDuplex(): void {
  newest?.close()
  newest = null
}

/** Have the provider read *text*, one sentence at a time, and answer what became of it. */
export function sayDuplex(id: string, text: string, reading: Reading): Promise<SaidHow> {
  return live && text.length <= MAX_SAY_CHARS ? live.say(id, text, reading) : Promise.resolve('tts')
}

/** Stop the sentence the provider reads now, if any, and answer its id. */
export function interruptDuplex(): string | null {
  return live?.interrupt() ?? null
}

/** The capture on *ws* stopped: its last sound and the stop frame are still to come, so an
 *  end from now on may cut its last words off. */
export function captureStopped(ws: unknown): void {
  if (ws instanceof DuplexSocket) ws.settles()
}

function setLive(socket: DuplexSocket): void {
  live = socket
}

class DuplexSocket {
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  /** Never called: a socket that fails closes too, and that says it. */
  onerror: ((ev: Event) => void) | null = null
  binaryType: BinaryType = 'arraybuffer'

  private ws: WebSocket
  /** `open` until the capture stops or something ends it. `settling`: it stopped, and the
   *  last words may still come. `over`: nothing more is said to the capture. */
  private phase: 'open' | 'settling' | 'over' = 'open'
  private asked: Asked | null = null

  constructor(sttUrl: string, private provider: string, seen: number) {
    const url = new URL(sttUrl)
    url.pathname = url.pathname.replace('/api/ws/stt', DUPLEX_PATH)
    // Named on every capture: the gateway lets no other provider into this session.
    url.search = `?provider=${encodeURIComponent(provider)}`
    // As the session began: under another AWS account by now, the gateway starts nothing.
    if (seen) url.searchParams.set('consent', String(seen))
    this.ws = new WebSocket(url.href)
    this.ws.onmessage = ev => this.receive(ev)
    this.ws.onclose = ev => {
      if (this.phase !== 'over' && (this.phase === 'open' || ev.code !== CLEAN_CLOSE)) {
        this.skip()
        this.failed()
      }
      this.release()
      this.onclose?.(ev)
      // Its callbacks hold what the capture heard.
      if (newest === this) newest = null
    }
  }

  get readyState(): number {
    return this.ws.readyState
  }

  get reads(): boolean {
    return this.asked !== null
  }

  send(data: string | ArrayBuffer): void {
    this.ws.send(data)
  }

  settles(): void {
    if (this.phase === 'open') this.phase = 'settling'
    this.release()
  }

  close(): void {
    this.phase = 'over'
    this.release()
    this.ws.close()
  }

  say(id: string, text: string, reading: Reading): Promise<SaidHow> {
    return new Promise(resolve => {
      this.asked = { id, heard: false, reading, settle: resolve }
      this.ws.send(JSON.stringify({ type: 'say', id, text }))
    })
  }

  interrupt(): string | null {
    const id = this.asked?.id ?? null
    if (id === null) return null
    this.settle('cut')
    if (this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: 'interrupt' }))
    return id
  }

  private receive(ev: MessageEvent): void {
    if (typeof ev.data !== 'string' || this.phase === 'over') return
    let frame: { type?: unknown; id?: unknown; audio?: unknown; text?: unknown; reason?: unknown; words?: unknown; code?: unknown }
    try { frame = JSON.parse(ev.data) } catch { return }
    switch (frame.type) {
      case 'sentence':
        if (this.asked && frame.id === this.asked.id && typeof frame.text === 'string') this.asked.reading.onSentence(frame.text)
        return
      case 'speech':
        if (this.asked && frame.id === this.asked.id && typeof frame.audio === 'string') {
          this.asked.heard = true
          this.asked.reading.onAudio(frame.audio, typeof frame.words === 'string' ? frame.words : undefined)
        }
        return
      case 'said':
        if (!this.asked || frame.id !== this.asked.id) return
        this.settle(frame.reason === 'done' ? 'done' : frame.reason === 'interrupted' ? 'cut' : 'tts')
        return
      case 'error':
        if (!OWNERS_ENDS.has(frame.code) && !START_CODES.has(frame.code)) this.skip()
        if (this.phase === 'open' && (frame.code === LONGEST || OWNERS_ENDS.has(frame.code))) {
          this.phase = 'over'
          enders.forEach(tell => tell(frame.code === LONGEST))
        } else this.failed(START_CODES.has(frame.code) ? String(frame.code) : undefined)
        this.close()
        return
      case 'ready':
        // A capture that stopped meanwhile only drains: no sentence goes to it.
        if (this.phase === 'open') setLive(this)
        break
    }
    this.onmessage?.(ev)
  }

  /** The provider went by itself: the capture hears it as a failure of its recognizer, so it
   *  lets the microphone go and drops the sound not sent. After its stop, that the last words
   *  may be missing. The ones it has stay in the field. */
  private failed(why = 'duplex_failed'): void {
    const code = this.phase === 'settling' ? 'stt_session_failed' : why
    this.phase = 'over'
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type: 'error', code }) }))
  }

  private skip(): void {
    skipped = this.provider
    listeners.forEach(tell => tell())
  }

  /** No sentence is with the provider any more. */
  private release(): void {
    if (live === this) live = null
    this.settle(this.asked?.heard ? 'cut' : 'tts')
  }

  private settle(how: SaidHow): void {
    const asked = this.asked
    this.asked = null
    asked?.settle(how)
  }
}

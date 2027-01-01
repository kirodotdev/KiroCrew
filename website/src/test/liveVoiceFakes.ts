/** The gateway's end of the live voice's sockets, and the loudspeaker, for tests: no sound plays. */
import { vi } from 'vitest'

export class VoiceSocket extends EventTarget {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  static all: VoiceSocket[] = []
  readyState = VoiceSocket.OPEN
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  sent: Record<string, unknown>[] = []
  sound = 0
  constructor(public url: string) {
    super()
    VoiceSocket.all.push(this)
  }
  send(data: unknown) {
    if (typeof data === 'string') this.sent.push(JSON.parse(data) as Record<string, unknown>)
    else this.sound += 1
  }
  close() {
    if (this.readyState === VoiceSocket.CLOSED) return
    this.readyState = VoiceSocket.CLOSED
    this.onclose?.(new CloseEvent('close', { code: 1000 }))
  }
  get(...frames: Record<string, unknown>[]) {
    for (const frame of frames) {
      // The test page's own event target calls `onmessage` too.
      this.dispatchEvent(new MessageEvent('message', { data: JSON.stringify(frame) }))
    }
  }
}

/** A piece of sound that cannot be played. */
export const BROKEN = 'broken'
/** One that is ready to be played only once `speaker.ready()` says so. */
export const LATE = 'late'

/** What was handed to the loudspeaker, by name, and how it ends. */
export const speaker = {
  playing: [] as { of: string; end: () => void }[],
  heard: [] as string[],
  gain: { value: 1 },
  /** Its clock stands. */
  held: false,
  ready: () => {},
  /** The oldest piece is heard to its end. */
  next() { speaker.playing[0]?.end() },
  /** All of it is. */
  all() { while (speaker.playing.length) speaker.next() },
}

/** The computer's own voice. */
export const machine = { said: [] as { text: string; lang: string }[], end: () => {}, fail: () => {} }

const node = () => ({ connect: vi.fn(), disconnect: vi.fn() })

export function installLiveVoiceFakes() {
  VoiceSocket.all = []
  speaker.playing = []
  speaker.heard = []
  speaker.held = false
  machine.said = []
  vi.stubGlobal('WebSocket', VoiceSocket)
  vi.stubGlobal('AudioContext', class {
    state = 'running'
    currentTime = 0
    destination = node()
    resume = async () => { this.state = 'running'; speaker.held = false }
    suspend = async () => { this.state = 'suspended'; speaker.held = true }
    close = async () => {}
    createGain = () => { const gain = { value: 1 }; speaker.gain = gain; return { ...node(), gain } }
    createMediaStreamDestination = () => ({ ...node(), stream: {} })
    decodeAudioData = async (bytes: ArrayBuffer) => {
      const of = new TextDecoder().decode(bytes)
      if (of === BROKEN) throw new Error('no sound')
      if (of === LATE) await new Promise<void>(ready => { speaker.ready = ready })
      return { duration: 1, of }
    }
    createBufferSource() {
      const source = {
        ...node(),
        buffer: null as unknown as { of: string },
        onended: null as null | (() => void),
        start: () => {
          const { of } = source.buffer
          const piece = { of, end: () => { speaker.playing = speaker.playing.filter(p => p !== piece); speaker.heard.push(of); source.onended?.() } }
          speaker.playing.push(piece)
        },
        stop: () => { speaker.playing = speaker.playing.filter(p => p.of !== source.buffer.of) },
      }
      return source
    }
  })
  vi.stubGlobal('SpeechSynthesisUtterance', class { lang = ''; onend: null | (() => void) = null; onstart = null; onerror: null | ((ev: { error: string }) => void) = null; constructor(public text: string) {} })
  vi.stubGlobal('speechSynthesis', {
    paused: false,
    cancel: vi.fn(),
    speak: (u: { text: string; lang: string; onend: null | (() => void); onerror: null | ((ev: { error: string }) => void) }) => {
      machine.said.push({ text: u.text, lang: u.lang })
      machine.end = () => u.onend?.()
      machine.fail = () => u.onerror?.({ error: 'synthesis-failed' })
    },
  })
}

export const sound = (of: string) => btoa(of)
export const reply = (id: string, text: string, extra: Record<string, unknown> = {}) => ({ type: 'reply', id, text, sound: true, spoken: extra.sound === false ? '' : text, ...extra })
export const speech = (id: string, of: string) => ({ type: 'speech', id, audio: sound(of) })
export const said = (id: string, reason = 'done') => ({ type: 'said', id, reason })
export const task = (state: string, extra: Record<string, unknown> = {}) => ({ id: 'task 1', slot: 'chat-7', identity: 'its-chat', name: 'Fix the link.', state, ...extra })

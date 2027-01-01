import { TAB_ID } from '../api/tabId'
import { closeContext } from './audioContext'

let requestSequence = 0

/** HTTP LAN dashboards may lack randomUUID; tab identity plus a counter still
 * distinguishes each playback attempt without depending on a secure context. */
export function createVoiceRequestId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `${TAB_ID}-voice-${++requestSequence}`
}

/** Schedule short PCM WAV chunks on one audio clock instead of opening an audio
 * element per chunk, which introduces a loading gap at every boundary. Each
 * chunk may carry a tag (the text it voices), and `onAudible` hears the tag
 * of the chunk that plays now, the oldest one not yet ended, as it changes:
 * null once none is left. */
export class VoicePcmPlayer {
  private context: AudioContext | null = null
  private sources = new Set<AudioBufferSourceNode>()
  /** The chunks scheduled and not yet ended, in the order they play. */
  private order: { source: AudioBufferSourceNode; tag: string }[] = []
  private audible: string | null = null
  private chain: Promise<void> = Promise.resolve()
  private generation = 0
  private nextStart = 0
  private pending = 0

  constructor(
    private onPlaying: (playing: boolean) => void,
    private onError: (code: string) => void,
    private isPaused: () => boolean,
    private onAudible: (tag: string | null) => void = () => {},
    /** Where the sound goes, the loudspeaker by default: a caller can meter it on the way. */
    private output: (context: AudioContext) => AudioNode = context => context.destination,
  ) {}

  private hear(): void {
    const tag = this.order[0]?.tag ?? null
    if (tag === this.audible) return
    this.audible = tag
    this.onAudible(tag)
  }

  /** Call synchronously inside the user's click/key handler; Safari does not
   * transfer that permission across a synthesis request or a WebSocket frame. */
  unlock(): void {
    try {
      const context = this.context ??= new AudioContext()
      if (context.state === 'suspended' && !this.isPaused()) void context.resume().catch(() => {})
    } catch { /* enqueue reports a failure only when speech was requested */ }
  }

  enqueue(bytes: ArrayBuffer, tag = ''): void {
    const generation = this.generation
    this.pending++
    this.onPlaying(true)
    this.chain = this.chain.then(async () => {
      if (generation !== this.generation) return
      const context = this.context ??= new AudioContext()
      if (this.isPaused()) {
        // Audio that arrives while paused is scheduled on a frozen clock and
        // plays from the start when the listener resumes.
        if (context.state === 'running') await context.suspend()
      } else if (context.state === 'suspended') {
        // Some browsers leave resume pending until a gesture. Bound that wait
        // so an autoplay restriction becomes an actionable error, not a stuck queue.
        await new Promise<void>((resolve, reject) => {
          const timeout = setTimeout(() => reject(new Error('voice_playback_blocked')), 1500)
          context.resume().then(resolve, () => reject(new Error('voice_playback_blocked')))
            .finally(() => clearTimeout(timeout))
        })
      }
      const buffer = await context.decodeAudioData(bytes)
      if (generation !== this.generation) return
      const source = context.createBufferSource()
      source.buffer = buffer
      source.connect(this.output(context))
      this.sources.add(source)
      source.onended = () => {
        source.disconnect()
        if (generation !== this.generation) return
        this.sources.delete(source)
        this.order = this.order.filter(entry => entry.source !== source)
        this.hear()
        this.settle()
      }
      const start = Math.max(context.currentTime + 0.03, this.nextStart)
      this.nextStart = start + buffer.duration
      source.start(start)
      this.order.push({ source, tag })
      this.hear()
    }).catch(error => {
      if (generation !== this.generation) return
      this.onError(error instanceof Error && error.message === 'voice_playback_blocked'
        ? 'voice_playback_blocked' : 'voice_playback_failed')
      if (generation === this.generation) this.stop()
    }).finally(() => {
      if (generation !== this.generation) return
      this.pending--
      this.settle()
    })
  }

  /** Freeze the audio clock; scheduled chunks keep their place. */
  pause(): void {
    void this.context?.suspend().catch(() => {})
  }

  resume(): void {
    void this.context?.resume().catch(() => {})
  }

  /** How many ms after the player the loudspeaker is heard, half a second or more with some wireless
   *  ones, or null: a browser that does not know says 0 or nothing. */
  latency(): number | null {
    const { baseLatency = 0, outputLatency = 0 }: Partial<AudioContext> = this.context ?? {}
    return outputLatency > 0 ? (baseLatency + outputLatency) * 1000 : null
  }

  private settle(): void {
    if (this.pending === 0 && this.sources.size === 0) this.onPlaying(false)
  }

  stop(): void {
    this.generation++
    for (const source of this.sources) {
      source.onended = null
      try { source.stop() } catch { /* already ended or never started */ }
      try { source.disconnect() } catch { /* already detached */ }
    }
    this.sources.clear()
    this.order = []
    this.hear()
    this.pending = 0
    this.nextStart = 0
    this.chain = Promise.resolve()
    this.onPlaying(false)
  }

  close(): void {
    this.stop()
    closeContext(this.context)
    this.context = null
  }
}

/** Offset after the latest safe speech boundary. Fences stay whole so partial
 * code is never spoken as prose. Clauses cap latency for long unpunctuated text.
 * With *sentences*, only a sentence's end (`voiceBoundaries`), for a view that
 * hears each sentence on its own, so a flush never cuts what a sentence holds. */
export function voiceBoundary(text: string, consumed: number, sentences = false): number {
  return voiceBoundaries(text, consumed, sentences).at(-1) ?? consumed
}

/** *text* cut at the end of each sentence and code fence, each piece
 *  trimmed, empty ones dropped: what a view that hears each sentence on its
 *  own synthesizes. */
export function voiceSentences(text: string): string[] {
  const pieces: string[] = []
  let start = 0
  for (const end of [...voiceBoundaries(text, 0, true), text.length]) {
    const piece = text.slice(start, end).trim()
    if (piece) pieces.push(piece)
    start = end
  }
  return pieces
}

/** Whether *line*, up to a stop, is a list item's number alone ("1", "**12"): that stop ends
 *  no sentence. */
function isItemNumber(line: string): boolean {
  let digits = 0
  for (const ch of line) {
    if (ch >= '0' && ch <= '9') digits++
    else if (digits || !' \t#*_>-'.includes(ch)) return false
  }
  return digits > 0 && digits <= 3
}

/** Every safe speech boundary after *consumed*, in order. With *sentences*,
 *  only where a sentence, a code fence or a table ends: a stop, `!` or `?`
 *  before a space the text already holds, a CJK stop, a closed fence, or the
 *  first line after a table's rows. A numbered item's line begins one too, and
 *  its number stays with it in either mode. Never another line break, a clause,
 *  a mark inside a word or a stop inside a table row, so a table and a link's
 *  `?` stay in one piece, and text still arriving is never cut at its end. */
function voiceBoundaries(text: string, consumed: number, sentences = false): number[] {
  const boundaries: number[] = []
  let fenced = false
  let inline = false
  let boundary = consumed
  // The line so far: whether it showed a character yet, whether it is a table
  // row (its first character is `|`), and whether the last line that showed
  // one was a row.
  let lineStart = 0
  let shown = false
  let row = false
  let afterRow = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (c === '\n') {
      if (shown) afterRow = row
      lineStart = i + 1
      shown = false
      row = false
    } else if (!shown && c.trim() !== '') {
      shown = true
      row = c === '|'
      if (sentences && !fenced && afterRow && !row && lineStart > consumed) boundaries.push(lineStart)
    }
    if (text.startsWith('```', i) || text.startsWith('~~~', i)) {
      fenced = !fenced
      i += 2
      if (sentences && !fenced && i + 1 > consumed) boundaries.push(i + 1)
      continue
    }
    if (fenced) continue
    if (text[i] === '`') { inline = !inline; continue }
    if (inline || i < consumed) continue
    const ch = text[i]
    const ends = i + 1 < text.length && text[i + 1].trim() === ''
    if (ch === '.' && isItemNumber(text.slice(lineStart, i))) {
      if (sentences && ends && lineStart > consumed) boundaries.push(lineStart)
      continue
    }
    if (sentences) {
      if (row) continue
      if ('。！？'.includes(ch) || ('.!?'.includes(ch) && ends)) boundaries.push(i + 1)
      continue
    }
    if (/[。！？!?\n]/u.test(ch) || (ch === '.' && (i + 1 === text.length || /\s/u.test(text[i + 1])))) {
      boundary = i + 1
      boundaries.push(boundary)
    } else if (i - boundary >= 60 && /[，、；：,;:\s]/u.test(ch)) {
      boundary = i + 1
      boundaries.push(boundary)
    }
  }
  return boundaries
}

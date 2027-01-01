/**
 * One conversation with a voice that talks by itself (`GET .../desktop-agent/voice?converse=1`,
 * docs/system-specs/modules/computer-use.md, "The live voice as a foreground agent"): what was
 * said, the tasks it started, and its sound. The microphone is the caller's (`useStreamingStt`).
 *
 * - The voice's sentences are heard in the order they came. One it has sound for plays as its
 *   pieces come. One it has none for (`read`: a language the voice cannot speak) is read by the
 *   same provider's read-only session, which checks the words, and by this computer's own voice
 *   when that session did not read it (`Reader`).
 * - An interruption drops all that has not been heard yet, at once. The gateway tells of one late,
 *   and what the voice says meanwhile covers the person's first words, so the first sound of theirs
 *   holds the voice (`personSounds`). It goes on when that was no speech.
 * - The gateway is told while there is sound left (`playing`), again with each sentence: only the
 *   page knows how long a reading takes.
 */
import { useSyncExternalStore } from 'react'
import { VoicePcmPlayer } from './voicePlayback'
import { joinTranscript } from './dictationText'
import { pauseClientSpeech, resumeClientSpeech, speakOnClient, stopClientSpeech } from './clientSpeech'
import { createLevelMeter } from '../hooks/mic'

const PATH = '/api/computer-use/desktop-agent/voice'

export type TaskState = 'running' | 'job' | 'permission' | 'question' | 'paused' | 'finished' | 'failed' | 'stopped' | 'closed'
const TASK_STATES: ReadonlySet<unknown> = new Set<TaskState>(['running', 'job', 'permission', 'question', 'paused', 'finished', 'failed', 'stopped', 'closed'])

export interface LiveTask {
  id: string
  /** The chat it is in, and which conversation that shows: a slot can get another one. */
  slot: string
  identity: string
  name: string
  state: TaskState
}

export interface LiveLine {
  id: number
  who: 'person' | 'voice'
  text: string
  /** The person spoke over it, or stopped it. */
  cut?: boolean
}

export interface LiveTalk {
  lines: readonly LiveLine[]
  tasks: readonly LiveTask[]
  /** The voice has something left to say. */
  speaking: boolean
  /** What the voice did not press in the last wish and left to the person: the step's own result,
   *  since the voice can say too early that it is done. */
  left?: string
  /** The app that it is in. */
  leftIn?: string
  /** The app in which the person paused the last wish, by hand or with the button, before all of it
   *  was done. The run and its state are over a moment later. */
  paused?: string
}

export const NOTHING_SAID: LiveTalk = { lines: [], tasks: [], speaking: false }
/** The gateway keeps 40 entries; a sentence of the voice is one line here. */
const MAX_LINES = 120

/** The tasks of a `tasks` frame. A row that is not one is left out. */
export function readTasks(raw: unknown): LiveTask[] {
  if (!Array.isArray(raw)) return []
  return raw.filter((row): row is LiveTask => !!row && typeof row === 'object'
    && typeof (row as LiveTask).id === 'string' && typeof (row as LiveTask).slot === 'string'
    && typeof (row as LiveTask).identity === 'string' && typeof (row as LiveTask).name === 'string' && TASK_STATES.has((row as LiveTask).state))
}

/** The language of a text this computer's voice needs to be told, by its script, or ''. */
export function scriptLanguage(text: string): string {
  let han = false
  for (const ch of text) {
    const at = ch.codePointAt(0) ?? 0
    if (at >= 0x3040 && at <= 0x30ff) return 'ja-JP'
    if (at >= 0xac00 && at <= 0xd7a3) return 'ko-KR'
    if (at >= 0x4e00 && at <= 0x9fff) han = true
  }
  return han ? 'zh-CN' : ''
}

/** The voice socket over *provider*: the conversation, or the read-only session. */
/** *seen*: the State's `voice_consent` at the press. With another by now, as after another AWS account
 *  was confirmed, the gateway starts nothing. */
function socketUrl(provider: string, converse: boolean, seen: number): string {
  const url = new URL(PATH, window.location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.searchParams.set('provider', provider)
  if (converse) url.searchParams.set('converse', '1')
  if (seen) url.searchParams.set('consent', String(seen))
  return url.href
}

/** How long the reader may take to be ready. A start checks the account, so it can be slow. */
export const READER_START_MS = 4_000
/** With nothing to read for this long its connection is let go: an account has few of them. */
export const READER_IDLE_MS = 20_000
/** After a start that failed, this computer's voice reads at once and no other start is tried. */
export const READER_REST_MS = 60_000
/** The service hears nothing and answers nothing while no sound comes in, so quiet goes out. */
const QUIET_MS = 100
const QUIET = new ArrayBuffer(3200)

/** At once the voice is this loud under a sound of the person's: next to nothing. */
const LOWERED = 0.05
/** A sound this long holds it: longer than the meter takes to tell that a click is over. */
export const HOLD_AFTER_MS = 80
/** Held this long with no interruption told, it was no speech, and the voice goes on. */
export const HOLD_MS = 1_200
/** After this many of those in one reply the microphone hears the voice itself, or a noisy room: no
 *  sound holds that reply any more. Speech the service hears stops it whatever the count. */
export const MAX_FALSE_HOLDS = 3

type Read = 'done' | 'cut' | 'not'

/** The gateway believes `playing` for 60 s, and one long sentence can take more. */
export const PLAYING_AGAIN_MS = 20_000

/** The provider's read-only session, open only while there is something to read. */
class Reader {
  private ws: WebSocket | null = null
  private ready = false
  private restUntil = 0
  private idle: ReturnType<typeof setTimeout> | undefined
  private quiet: ReturnType<typeof setInterval> | undefined
  private starting: ReturnType<typeof setTimeout> | undefined
  private asked: { id: string; text: string; heard: boolean; onAudio: (audio: string) => void; settle: (how: Read) => void } | null = null

  constructor(private provider: string, private seen: number) {}

  /** Open it ahead of the first sentence. */
  warm(): void {
    this.rest()
    if (this.ws || Date.now() < this.restUntil) return
    const ws = this.ws = new WebSocket(socketUrl(this.provider, false, this.seen))
    this.starting = setTimeout(() => this.gone(ws, true), READER_START_MS)
    ws.onmessage = ev => { if (this.ws === ws) this.receive(ws, ev) }
    ws.onclose = () => this.gone(ws, !this.ready)
  }

  /** How it went. */
  read(id: string, text: string, onAudio: (audio: string) => void): Promise<Read> {
    return new Promise(settle => {
      this.asked = { id, text, heard: false, onAudio, settle }
      this.warm()
      if (!this.ws) this.settle('not')
      else if (this.ready) this.ask(this.ws)
    })
  }

  /** Read no further. */
  stop(): void {
    if (this.asked && this.ready) this.ws?.send(JSON.stringify({ type: 'interrupt' }))
    this.settle('cut')
  }

  close(): void {
    if (this.ws) this.gone(this.ws, false)
  }

  private ask(ws: WebSocket): void {
    if (this.asked) ws.send(JSON.stringify({ type: 'say', id: this.asked.id, text: this.asked.text }))
  }

  private receive(ws: WebSocket, ev: MessageEvent): void {
    const frame = parse(ev.data)
    if (frame?.type === 'ready') {
      this.ready = true
      clearTimeout(this.starting)
      this.quiet = setInterval(() => { if (ws.readyState === WebSocket.OPEN) ws.send(QUIET) }, QUIET_MS)
      this.ask(ws)
    } else if (frame?.type === 'error') {
      this.gone(ws, !this.ready)
    } else if (this.asked && frame?.id === this.asked.id) {
      if (frame.type === 'speech' && typeof frame.audio === 'string') {
        this.asked.heard = true
        this.asked.onAudio(frame.audio)
      } else if (frame.type === 'said') this.settle(frame.reason === 'fallback' ? 'not' : frame.reason === 'done' ? 'done' : 'cut')
    }
  }

  private gone(ws: WebSocket, failed: boolean): void {
    if (this.ws !== ws) return
    this.ws = null
    this.ready = false
    if (failed) this.restUntil = Date.now() + READER_REST_MS
    clearTimeout(this.starting)
    clearTimeout(this.idle)
    clearInterval(this.quiet)
    ws.close()
    // Some of it was heard: nothing reads it a second time.
    this.settle(this.asked?.heard ? 'cut' : 'not')
  }

  private rest(): void {
    clearTimeout(this.idle)
    this.idle = setTimeout(() => { if (!this.asked) this.close() }, READER_IDLE_MS)
  }

  private settle(how: Read): void {
    const asked = this.asked
    this.asked = null
    if (!asked) return
    this.rest()
    asked.settle(how)
  }
}

interface Frame { type?: unknown; what?: unknown; app?: unknown; paused?: unknown; begins?: unknown; resumes?: unknown; id?: unknown; text?: unknown; audio?: unknown; sound?: unknown; asked?: unknown; spoken?: unknown; confirm?: unknown; reason?: unknown; keep?: unknown; tasks?: unknown }
function parse(data: unknown): Frame | null {
  if (typeof data !== 'string') return null
  try {
    const frame: unknown = JSON.parse(data)
    return frame && typeof frame === 'object' ? frame : null
  } catch { return null }
}

function bytesOf(base64: string): ArrayBuffer {
  return Uint8Array.from(atob(base64), c => c.charCodeAt(0)).buffer
}

/** A sentence of the voice that waits for its turn to be heard, or is heard now. */
interface Sentence {
  id: string
  /** As it is read: without markup or a link's address. */
  text: string
  read: boolean
  pieces: string[]
  play: ((audio: string) => void) | null
  /** All of it is with the player, or was read. */
  whole: boolean
  /** It was heard to its end, or as far as it will be. */
  heard: boolean
  /** Some of it was. */
  begun: boolean
  /** The player has some of it. */
  given: boolean
  /** The player failed before any of it was: this computer's voice reads it. */
  lost: boolean
  /** The gateway asked to be told once all of it was heard. */
  confirm: boolean
  end: () => void
  ended: Promise<void>
}

/** Whether a conversation is open in this window, for the parts that only name what speaks. */
let talks = false
const listeners = new Set<() => void>()
function setTalks(on: boolean): void {
  talks = on
  listeners.forEach(tell => tell())
}
function subscribe(tell: () => void): () => void {
  listeners.add(tell)
  return () => { listeners.delete(tell) }
}
export function useVoiceTalks(): boolean {
  return useSyncExternalStore(subscribe, () => talks)
}

export interface LiveConversationHost {
  /** The gateway listens: it is signed in to the provider. */
  onReady: () => void
  onTalk: (talk: LiveTalk) => void
  /** Somebody said something, or a task changed. */
  onSign: () => void
  /** The voice's own level, 0 to 1. */
  onLevel: (level: number) => void
}

export class LiveConversation {
  private ws: WebSocket | null = null
  private nextLine: number
  /** The line of what the person says now, the only one the gateway corrects. None from before this
   *  connection is. */
  private personLine: number | null = null
  /** The voice line of each sentence that can still be cut. */
  private lineOf = new Map<string, number>()
  /** The sentences not heard to their end, in their order. */
  private queue: Sentence[] = []
  private running = false
  /** Counts what was dropped: a step of an older one plays nothing. */
  private round = 0
  private sounding = false
  /** The person's sound holds the voice, or will in a moment. */
  private held = false
  private holding: ReturnType<typeof setTimeout> | null = null
  private falseHolds = 0
  private playingAgain: ReturnType<typeof setInterval> | undefined
  /** The person stopped the voice and the gateway has not said that it knows: what it sent before
   *  is shown and not heard. */
  private hushed = false
  private waiters: (() => void)[] = []
  private player: VoicePcmPlayer
  private reader: Reader
  /** The sentence whose sound is first in the player. */
  private playsNow: string | null = null
  private out: { context: AudioContext; node: GainNode; stop: () => void } | null = null

  /** *talk* is what was said before: the gateway goes on from it, or says that it does not. */
  constructor(private provider: string, private host: LiveConversationHost, private talk: LiveTalk = NOTHING_SAID, private seen = 0) {
    this.nextLine = (talk.lines.at(-1)?.id ?? -1) + 1
    setTalks(true)
    this.reader = new Reader(provider, seen)
    this.player = new VoicePcmPlayer(
      on => {
        this.sounding = on
        if (on) return
        if (!this.held) this.begins()
        this.wake()
      },
      () => this.unheard(),
      () => this.held,
      id => { this.playsNow = id; if (!this.held) this.begins() },
      context => this.output(context),
    )
  }

  /** The conversation's socket, for the capture to send the microphone on. */
  socket(): WebSocket {
    const ws = this.ws = new WebSocket(socketUrl(this.provider, true, this.seen))
    ws.addEventListener('message', ev => { if (this.ws === ws) this.receive(parse(ev.data)) })
    return ws
  }

  /** Inside the press that starts it: a browser lets sound begin only there. */
  unlock(): void {
    this.player.unlock()
  }

  /** The person stopped the voice. The work goes on, and so does the listening. */
  hush(): void {
    if (this.queue.length === 0) return
    this.tell({ type: 'interrupt' })
    this.drop()
    this.hushed = true
  }

  /** Whether the microphone hears a voice now. */
  personSounds(on: boolean): void {
    if (this.held) return
    if (!on) { this.noHold(); return }
    // The meter tells of each new level: the first of a sound counts.
    if (this.holding !== null || this.queue.length === 0 || this.falseHolds >= MAX_FALSE_HOLDS) return
    this.lower(true)
    this.holding = setTimeout(() => {
      this.holding = null
      if (this.queue.length === 0) return
      this.held = true
      this.player.pause()
      pauseClientSpeech()
      this.holding = setTimeout(() => { this.falseHolds += 1; this.letGo() }, HOLD_MS)
    }, HOLD_AFTER_MS)
  }

  private noHold(): void {
    if (this.holding !== null) clearTimeout(this.holding)
    this.holding = null
    this.lower(false)
  }

  /** What is first in the player is heard now, and what played before it, or before the quiet, was
   *  heard to its end. A gap before a piece that is not ready yet is no quiet. While the voice is
   *  held nothing is: this waits for the end of that. */
  private begins(): void {
    const at = this.queue.findIndex(s => s.id === this.playsNow)
    if (at >= 0) { this.queue[at].begun = true; this.wake() }
    this.queue.forEach((s, n) => { if (s.begun && (at < 0 ? s.whole && !this.sounding : n < at)) this.wasHeard(s) })
  }

  private lower(on: boolean): void {
    if (this.out) this.out.node.gain.value = on ? LOWERED : 1
  }

  private letGo(): void {
    this.noHold()
    if (!this.held) return
    this.held = false
    this.begins()
    this.player.resume()
    resumeClientSpeech()
    this.wake()
  }

  /** The gateway knows nothing any more of what was said. */
  forget(): void {
    this.personLine = null
    this.lineOf.clear()
    this.set({ lines: [], tasks: [], left: undefined, paused: undefined })
  }

  close(): void {
    this.drop()
    this.noHold()
    this.ws = null
    this.reader.close()
    this.player.close()
    this.out?.stop()
    this.out = null
    setTalks(false)
  }

  private receive(frame: Frame | null): void {
    switch (frame?.type) {
      case 'ready':
        this.host.onReady()
        // It tells the tasks anew. What it does not remember is of a conversation that is over.
        if (this.talk !== NOTHING_SAID) this.set({ tasks: [], ...(frame.resumes !== true && { lines: [], left: undefined, paused: undefined }) })
        return
      case 'final':
        if (typeof frame.text === 'string') this.heard(frame.text, frame.begins === true)
        return
      case 'left':
        if (typeof frame.what === 'string') this.set(frame.paused === true ? { paused: frame.what } : { left: frame.what, leftIn: typeof frame.app === 'string' ? frame.app : '' })
        return
      case 'again': {
        // The person's last sentence is told once more, also when the voice spoke since: only what
        // they said before it stays.
        const { lines } = this.talk
        const id = this.personLine
        const keep = typeof frame.keep === 'string' ? frame.keep : ''
        if (id !== null) this.set({ lines: lines.flatMap(line => (line.id !== id ? [line] : keep ? [{ ...line, text: keep }] : [])) })
        if (!keep) this.personLine = null
        return
      }
      case 'reply':
        if (typeof frame.id === 'string' && typeof frame.text === 'string') this.says(frame.id, frame.text, frame.sound === true, typeof frame.spoken === 'string' ? frame.spoken : '', frame.confirm === true)
        return
      case 'speech': {
        const sentence = this.queue.find(s => s.id === frame.id)
        if (!sentence || typeof frame.audio !== 'string') return
        if (sentence.play) sentence.play(frame.audio)
        else sentence.pieces.push(frame.audio)
        return
      }
      case 'said':
        if (frame.reason === 'interrupted') {
          // One of the person's speech can come before the answer to the press.
          if (frame.asked === true) this.hushed = false
          this.drop()
        } else this.queue.find(s => s.id === frame.id)?.end()
        return
      case 'tasks':
        this.set({ tasks: readTasks(frame.tasks) })
        this.host.onSign()
    }
  }

  /** *begins*: it is another wish than the words before it, also when the voice said nothing between. */
  private heard(text: string, begins: boolean): void {
    // An answer in Chinese has to be read: the reader is there when it comes.
    if (scriptLanguage(text) === 'zh-CN') this.reader.warm()
    if (begins && (this.talk.left || this.talk.paused)) this.set({ left: undefined, paused: undefined })
    const { lines } = this.talk
    const last = lines.at(-1)
    if (last && last.id === this.personLine && !begins) this.set({ lines: [...lines.slice(0, -1), { ...last, text: joinTranscript([last.text, text]) }] })
    else this.personLine = this.line('person', text)
    this.host.onSign()
  }

  /** *spoken*: with no sound of its own, what is read in its place. */
  private says(id: string, text: string, sound: boolean, spoken: string, confirm: boolean): void {
    this.lineOf.set(id, this.line('voice', text))
    this.host.onSign()
    // What a redaction changed is only shown.
    if (!sound && !spoken) return
    if (this.hushed) { this.cut([{ id, heard: false }]); return }
    let end = () => {}
    const ended = new Promise<void>(resolve => { end = resolve })
    this.queue.push({ id, text: spoken, read: !sound, pieces: [], play: null, whole: false, heard: false, begun: false, given: false, lost: false, confirm, end, ended })
    this.set({ speaking: true })
    if (this.running) this.wake()
    else {
      this.falseHolds = 0 // each reply starts anew
      void this.run()
    }
  }

  /** Has the sentences heard, one after another. */
  private async run(): Promise<void> {
    this.running = true
    const round = this.round
    this.playingAgain = setInterval(() => this.tell({ type: 'playing', on: true }), PLAYING_AGAIN_MS)
    while (round === this.round && this.queue.length > 0) {
      const sentence = this.queue.find(s => s.lost || !s.whole)
      if (!sentence) {
        // All is with the player: over once it is heard, unless another one comes meanwhile.
        if (!this.sounding) break
        await this.woken()
        continue
      }
      this.tell({ type: 'playing', on: true })
      const play = (audio: string) => {
        if (round !== this.round || sentence.lost || sentence.heard) return
        sentence.given = true
        this.player.enqueue(bytesOf(audio), sentence.id)
      }
      if (sentence.lost) {
        await this.byMachine(sentence, round)
        sentence.lost = false
      } else {
        if (sentence.read) await this.read(sentence, play, round)
        else {
          sentence.pieces.forEach(play)
          sentence.play = play
          await sentence.ended
        }
        // Its sound can still fail: what comes next waits until it is heard, or read another way.
        while (sentence.given && !sentence.begun && !sentence.lost && this.sounding && round === this.round) await this.woken()
        if (sentence.lost) continue
      }
      sentence.whole = true
      if (sentence.begun && !this.sounding) this.wasHeard(sentence)
    }
    if (round !== this.round) return
    this.running = false
    clearInterval(this.playingAgain)
    this.queue = []
    this.lineOf.clear()
    this.set({ speaking: false })
    this.tell({ type: 'playing', on: false })
  }

  /** To its end. The gateway counts a yes to a card only once its question was. */
  private wasHeard(sentence: Sentence): void {
    if (sentence.heard) return
    sentence.heard = true
    if (sentence.confirm) this.tell({ type: 'heard', id: sentence.id })
  }

  private async read(sentence: Sentence, play: (audio: string) => void, round: number): Promise<void> {
    const how = await this.reader.read(sentence.id, sentence.text, play)
    if (round !== this.round) return
    if (how === 'cut') this.cut([sentence])
    else if (how === 'not') await this.byMachine(sentence, round)
  }

  /** This computer's own voice reads *sentence*. */
  private async byMachine(sentence: Sentence, round: number): Promise<void> {
    const { text } = sentence
    // Two voices know nothing of each other, so this one waits for the end of the other's. It does
    // not begin over the person either.
    while ((this.sounding || this.held) && round === this.round) await this.woken()
    if (round !== this.round) return
    let whole = true
    await new Promise<void>(done => {
      // An engine that never says that it ended must not hold the next sentence for ever, nor speak later.
      const limit = setTimeout(() => { whole = false; stopClientSpeech(); done() }, 5_000 + 400 * text.length)
      const over = () => { clearTimeout(limit); done() }
      this.dropSpeech = over
      const started = speakOnClient(text, {
        onPlaying: on => { if (!on) over() },
        onCut: () => { whole = false },
        onError: () => over(),
        lang: scriptLanguage(text),
      })
      if (!started) { whole = false; over() }
    })
    if (round !== this.round) return
    if (whole) this.wasHeard(sentence)
    else this.cut([sentence])
  }
  private dropSpeech = () => {}

  /** The player failed. What it had of a sentence nobody heard yet is said another way. One heard in
   *  part is over: more of it would come after missing words. */
  private unheard(): void {
    const given = this.queue.filter(s => s.given && !s.heard && !s.lost)
    this.cut(given.filter(s => s.begun))
    given.filter(s => !s.begun).forEach(s => { s.lost = true })
  }

  /** The transcript says that these were not heard to their end. */
  private cut(sentences: readonly Pick<Sentence, 'id' | 'heard'>[]): void {
    if (sentences.length === 0) return
    sentences.forEach(s => { s.heard = true })
    const ids = new Set(sentences.map(s => this.lineOf.get(s.id)))
    this.set({ lines: this.talk.lines.map(line => (ids.has(line.id) ? { ...line, cut: true } : line)) })
  }

  /** The sound ended, another sentence came, or all was dropped. */
  private woken(): Promise<void> {
    return new Promise(wake => { this.waiters.push(wake) })
  }

  private wake(): void {
    this.waiters.splice(0).forEach(wake => wake())
  }

  /** Nothing of what was not heard yet is heard any more. */
  private drop(): void {
    const { queue } = this
    if (queue.length === 0) return
    this.round += 1
    this.running = false
    clearInterval(this.playingAgain)
    this.queue = []
    this.cut(queue.filter(s => !s.heard))
    this.lineOf.clear()
    this.set({ speaking: false })
    this.reader.stop()
    this.player.stop()
    stopClientSpeech()
    this.dropSpeech()
    this.letGo()
    queue.forEach(s => s.end())
    this.wake()
    this.tell({ type: 'playing', on: false })
  }

  private tell(frame: Record<string, unknown>): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(frame))
  }

  private line(who: LiveLine['who'], text: string): number {
    const id = this.nextLine++
    this.set({ lines: [...this.talk.lines, { id, who, text }].slice(-MAX_LINES) })
    return id
  }

  private set(next: Partial<LiveTalk>): void {
    this.talk = { ...this.talk, ...next }
    this.host.onTalk(this.talk)
  }

  /** Where the player's sound goes: the loudspeaker, and a meter beside it. */
  private output(context: AudioContext): AudioNode {
    if (this.out?.context !== context) {
      this.out?.stop()
      const node = context.createGain()
      node.connect(context.destination)
      const tap = context.createMediaStreamDestination()
      node.connect(tap)
      this.out = { context, node, stop: createLevelMeter(tap.stream, level => this.host.onLevel(level)) }
    }
    return this.out.node
  }
}

/**
 * The owner's live view of the window the agent drives (live-stream RFC, "Card").
 *
 * The gateway streams that window to the owner's sockets only while a card says it
 * watches: this hook posts `visible: true` while the chat's live card watches (its turn
 * runs and the card is on screen or expanded) in a visible tab, again every
 * `heartbeat_s` the answer names, and `visible: false` when the card stops watching or
 * the tab is hidden. It paints each frame through the shared decode-and-paint module
 * (`live/livePaint.ts`): one bitmap, the newest frame wins, no replay ring and no buffer
 * of past frames. It acks a frame after it painted it, which is what lets the gateway
 * send the next one.
 *
 * The gateway may send a frame as soon as a `visible: true` post reaches it, and it
 * sends a frame of an unchanged window only once to the cards already watching, while
 * the hook listens only once the answer names the key the frames carry. So from the
 * post to the moment it listens (the card scrolls in, a tab shown again, another
 * session, the join after another socket opened) the store keeps the newest frame of
 * each session for it, and hands that one frame over when it listens. It keeps none
 * while no card of the page watches, and drops it when its stream ends or another
 * stream is named, and when the socket closes or another opens. The last frame it
 * painted stays on the canvas, with the time it was painted, when the stream pauses or
 * ends, when the card stops watching and while the tab is hidden; that frame belongs to
 * its session. A card that unmounts drops it with its canvas, and keeps no copy: mounted
 * again, it shows the relayed screenshot until the next live frame paints. A frame
 * still decoding when the card stops watching or follows another session is dropped
 * unpainted and unacked.
 *
 * Wire, owner sockets only:
 *   - binary `computer_use_live_frame` frames (`live/liveFrame.ts`), routed here by
 *     `useWebSocket` before the browser card's store sees them. Each names the app it
 *     shows, which the card names while the canvas holds that frame;
 *   - the `computer_use_live` event `{session_key, stream, state, reason}`.
 *
 * A refused visibility post (the view or Computer Use is off, or this is not the
 * owner) is not an error: the card keeps showing the relayed screenshots and reads the
 * refusal's code (`refusal`), so a still card can say the view is off. It keeps beating
 * while the view is only off, so turning it on needs no reload: the first answered post
 * drops the refusal and a stream's end that named the switch, and the card then says the
 * view is on (`turnedOn`) until the gateway says something of that session. It stops once the
 * gateway says this page is not the owner's, which no beat can change.
 *
 * Each card posts under a client id of its own (this tab's id and a number of its own),
 * so one card that stops watching a session never ends another card's watch of it, in
 * this tab or another. A session's posts go one at a time, in the order they were
 * made, so a `false` never reaches the gateway before a `true` sent earlier. A socket that opens after
 * the first counts as the card coming back: it posts `false` and then `true`, so the
 * gateway tells it the state again.
 */
import { useEffect, useState, useSyncExternalStore, type RefObject } from 'react'
import { useMutation } from '@tanstack/react-query'

import { api } from '../api/client'
import { TAB_ID } from '../api/tabId'
import type { ComputerUseLiveRefusal, ComputerUseLiveVisibility } from '../api/client/browserAndComputerUse'
import { decodeLiveFrame, type DecodedLiveFrame } from '../live/liveFrame'
import { decodeJpeg, newestWinsPump } from '../live/livePaint'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** The binary frame's header `type` (`computer_use_live_hub.LIVE_FRAME_TYPE`). */
export const COMPUTER_USE_LIVE_FRAME_TYPE = 'computer_use_live_frame'

export type ComputerUseLiveState = 'live' | 'paused' | 'ended'

/** Every reason the gateway may name (`computer_use/live_source.py`, `LIVE_REASONS`). */
export const COMPUTER_USE_LIVE_REASONS = [
  'secure_field',
  'walk_incomplete',
  'window_unavailable',
  'minimized',
  'blank',
  'denied_app',
  'observation_withheld',
  'no_screen_recording',
  'check_pending',
  'no_desktop_session',
  'screen_locked',
  'lock_unreadable',
  'not_responding',
  'not_driving',
  'not_watched',
  'consent_pending',
  'stalled',
  'busy',
  'disabled',
  'not_allowed',
  'live_off',
  'unsupported',
  'another_window',
] as const

export type ComputerUseLiveReason = (typeof COMPUTER_USE_LIVE_REASONS)[number]

/** The stream's state for one session. `reason` is null while live, and a reason
 *  outside the closed set reads as `'other'`, so it never reaches the screen raw. */
export interface ComputerUseLiveStatus {
  stream: string
  state: ComputerUseLiveState
  reason: ComputerUseLiveReason | 'other' | null
}

const STATES: readonly string[] = ['live', 'paused', 'ended']
const REASONS: readonly string[] = COMPUTER_USE_LIVE_REASONS
/** The ends an answered post disproves: a switch, or what is over it, kept the view off. */
const OFF_REASONS: readonly ComputerUseLiveStatus['reason'][] = ['disabled', 'not_allowed', 'live_off']
/** The refusals of a visible post that say the same. */
const OFF_REFUSALS: readonly string[] = ['computer_use_disabled', 'computer_use_not_allowed', 'live_off']
/** The gateway's stream ids are short tokens; anything longer is not one. */
const MAX_STREAM_CHARS = 16
/** The gateway's heartbeat when an answer names none, and the bounds on what it may name. */
export const DEFAULT_HEARTBEAT_S = 10
const MIN_HEARTBEAT_S = 1
const MAX_HEARTBEAT_S = 60

/** A live frame of this view: the common header, the app it shows ('' when it names none)
 *  and the sub-agent's run it shows ('' for a chat's own window). */
interface ComputerUseLiveFrame extends DecodedLiveFrame<typeof COMPUTER_USE_LIVE_FRAME_TYPE> {
  app: string
  run: string
}

/** One binary message as a live frame of this view, or null. Its `app` counts only as a
 *  string (the gateway bounds it, `screencast.app_label`), else the frame names
 *  none. The frame still paints and is acked: an unacked one would make the gateway lower
 *  the picture, for a label. */
function decodeComputerUseLiveFrame(buf: ArrayBuffer): ComputerUseLiveFrame | null {
  const frame = decodeLiveFrame(buf, COMPUTER_USE_LIVE_FRAME_TYPE)
  if (!frame) return null
  const { app, run } = frame.fields
  return { ...frame, app: typeof app === 'string' ? app : '', run: typeof run === 'string' ? run : '' }
}

type FrameListener = (frame: ComputerUseLiveFrame) => void

const quiet = (p: Promise<unknown>) => { p.catch(() => {}) }

/** Refusals no later beat can turn around: this page is not the owner's, or the run it
 *  watches is over (a follow-up is another run, with a watch of its own). */
const FINAL_REFUSALS: readonly string[] = ['owner_only', 'internal_secret_required', 'unknown_run']

/** Each session's last visibility post, which the next one waits for. */
const visibilityTails = new Map<string, Promise<unknown>>()
registerModuleStateReset(() => visibilityTails.clear())

/** The number the next card's client id takes. */
let cardIds = 0

function postVisibility(sessionKey: string, visible: boolean, client: string, run?: string): Promise<ComputerUseLiveVisibility | ComputerUseLiveRefusal> {
  const send = () => api.computerUseLiveVisibility(sessionKey, visible, client, run)
  const watched = `${sessionKey}\n${run ?? ''}`
  const prev = visibilityTails.get(watched)
  const next = prev ? prev.then(send, send) : send()
  visibilityTails.set(watched, next)
  const done = () => { if (visibilityTails.get(watched) === next) visibilityTails.delete(watched) }
  next.then(done, done)
  return next
}

/** The live frames and states the socket delivers, by the gateway's session key. */
export class ComputerUseLiveStore {
  private statuses = new Map<string, ComputerUseLiveStatus>()
  /** Each answers whether it took the frame: one of a sub-agent's run takes that run's alone. */
  private frameListeners = new Map<string, Set<(frame: ComputerUseLiveFrame) => boolean>>()
  /** The newest frame of each session no listener took, kept while a card joins. */
  private waiting = new Map<string, ComputerUseLiveFrame>()
  /** One token per card of this page that watches, or is about to. */
  private joins = new Set<object>()
  /** The chat and run pairs whose last visible post was refused as off. Kept
   *  here, not in a card: the link to the switch leaves the chat, which unmounts the card. */
  private refusedOff = new Set<string>()
  /** The gateway's keys of the sessions whose view came back on and that it told nothing since. */
  private turnedOn = new Set<string>()
  private listeners = new Set<() => void>()
  private opens = 0
  private reopened = 0

  /** One binary message. True when it was a live frame of this view (painted or dropped). */
  applyBinary(buf: ArrayBuffer): boolean {
    const frame = decodeComputerUseLiveFrame(buf)
    if (!frame) return false
    const key = frame.header.session_key
    const status = this.statuses.get(key)
    // A frame means its stream is live, also when the state event that said so was
    // lost with a socket that closed.
    if (!status || status.stream !== frame.header.stream || status.state !== 'live') {
      this.statuses.set(key, { stream: frame.header.stream, state: 'live', reason: null })
      this.turnedOn.delete(key)
      this.notify()
    }
    let taken = false
    for (const l of this.frameListeners.get(key) ?? []) taken = l(frame) || taken
    if (!taken && this.joins.size > 0) this.waiting.set(key, frame)
    return true
  }

  /** A card of this page watches, or is about to: until it listens, the newest frame of
   *  each session waits for it. The returned call ends that; once the last card's ends,
   *  nothing waits. */
  join(): () => void {
    const token = {}
    this.joins.add(token)
    return () => {
      if (this.joins.delete(token) && this.joins.size === 0) this.waiting.clear()
    }
  }

  /** One `computer_use_live` event. A malformed one is dropped whole. */
  applyEvent(data: unknown): void {
    if (!data || typeof data !== 'object') return
    const d = data as Record<string, unknown>
    if (typeof d.session_key !== 'string' || !d.session_key) return
    if (typeof d.stream !== 'string' || d.stream.length > MAX_STREAM_CHARS) return
    if (typeof d.state !== 'string' || !STATES.includes(d.state)) return
    const state = d.state as ComputerUseLiveState
    const raw = typeof d.reason === 'string' ? d.reason : ''
    const reason = state === 'live' ? null : REASONS.includes(raw) ? (raw as ComputerUseLiveReason) : 'other'
    const waiting = this.waiting.get(d.session_key)
    if (waiting && (state === 'ended' || waiting.header.stream !== d.stream)) this.waiting.delete(d.session_key)
    this.statuses.set(d.session_key, { stream: d.stream, state, reason })
    this.turnedOn.delete(d.session_key)
    this.notify()
  }

  /** What every session was last told, for `switchesOn` to tell older from newer. */
  told(): ReadonlyMap<string, ComputerUseLiveStatus> {
    return new Map(this.statuses)
  }

  /** The gateway refused a visible post of *session* (the page's name for it) as *code*. */
  refused(session: string, code: string, run?: string): void {
    if (OFF_REFUSALS.includes(code)) this.refusedOff.add(`${session}\n${run ?? ''}`)
  }

  /** The gateway answered a visible post of *sessionKey* (*session* to the page), which it does only while the live
   *  view and Computer Use are both on: an end that names either as off is over, unless it
   *  came after the post was sent (*before* is what `told` said then). The gateway says
   *  nothing itself until the agent acts again, so the card does (`isTurnedOn`). */
  switchesOn(sessionKey: string, before: ReadonlyMap<string, ComputerUseLiveStatus>, session = sessionKey, run?: string): void {
    const wasRefused = this.refusedOff.delete(`${session}\n${run ?? ''}`)
    const status = this.statuses.get(sessionKey)
    if (status) {
      if (!OFF_REASONS.includes(status.reason) || before.get(sessionKey) !== status) return
      this.statuses.delete(sessionKey)
    } else if (!wasRefused) return
    this.turnedOn.add(sessionKey)
    this.notify()
  }

  /** True from the answered post that found the view on again until the gateway says anything
   *  of that session. */
  isTurnedOn(sessionKey: string | null): boolean {
    return sessionKey !== null && this.turnedOn.has(sessionKey)
  }

  /** The socket closed: what it said may be stale, so the card stops calling a stream live. */
  reset(): void {
    this.waiting.clear()
    if (this.statuses.size === 0) return
    this.statuses.clear()
    this.notify()
  }

  /** A socket opened. One after the first may replace a socket whose close this page
   *  never saw, so what the earlier one said is dropped, and every watching card joins
   *  again (`reopens`). */
  opened(): void {
    this.opens += 1
    if (this.opens === 1) return
    this.statuses.clear()
    this.waiting.clear()
    this.reopened += 1
    this.notify()
  }

  /** How many sockets opened after the first. */
  reopens = (): number => this.reopened

  status(sessionKey: string | null): ComputerUseLiveStatus | null {
    return sessionKey ? this.statuses.get(sessionKey) ?? null : null
  }

  subscribe = (cb: () => void): (() => void) => {
    this.listeners.add(cb)
    return () => { this.listeners.delete(cb) }
  }

  /** *cb* takes the frames of *sessionKey*, and with *run* only those that name it: a
   *  follow-up of a sub-agent's run streams under the same session. */
  subscribeFrames(sessionKey: string, listener: FrameListener, run?: string): () => void {
    const cb = (frame: ComputerUseLiveFrame): boolean => {
      if (run && frame.run !== run) return false
      listener(frame)
      return true
    }
    let set = this.frameListeners.get(sessionKey)
    if (!set) { set = new Set(); this.frameListeners.set(sessionKey, set) }
    set.add(cb)
    // A frame that came before this listener: it takes it, so no later one paints it again.
    const waiting = this.waiting.get(sessionKey)
    if (waiting && cb(waiting)) this.waiting.delete(sessionKey)
    return () => {
      set?.delete(cb)
      if (set && set.size === 0) this.frameListeners.delete(sessionKey)
    }
  }

  __resetForTests(): void {
    this.statuses.clear()
    this.frameListeners.clear()
    this.waiting.clear()
    this.joins.clear()
    this.refusedOff.clear()
    this.turnedOn.clear()
    this.listeners.clear()
    this.opens = 0
    this.reopened = 0
  }

  private notify(): void {
    for (const l of this.listeners) l()
  }
}

export const computerUseLiveStore = new ComputerUseLiveStore()
registerModuleStateReset(() => computerUseLiveStore.__resetForTests())

function documentVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden'
}

function heartbeatMs(seconds: unknown): number {
  const s = typeof seconds === 'number' && Number.isFinite(seconds) ? seconds : DEFAULT_HEARTBEAT_S
  return Math.min(MAX_HEARTBEAT_S, Math.max(MIN_HEARTBEAT_S, s)) * 1000
}

/** Draw *img* on *canvas* at the frame's size, then release it. False when nothing was drawn. */
function paintOn(
  canvas: HTMLCanvasElement | null,
  img: ImageBitmap | HTMLImageElement,
  { w, h }: { w: number; h: number },
): boolean {
  const ctx = canvas?.getContext('2d')
  if (canvas && ctx) {
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w
      canvas.height = h
    }
    ctx.drawImage(img, 0, 0, w, h)
  }
  if ('close' in img) img.close()
  return !!(canvas && ctx)
}

export interface ComputerUseLiveView {
  /** The stream's state, or null while no stream has run for this card. */
  status: ComputerUseLiveStatus | null
  /** Wall-clock ms the canvas painted the live frame it holds for this session, or null. */
  paintedAt: number | null
  /** The app that frame names, or null when it names none or there is no such frame. */
  app: string | null
  /** That frame's size in pixels, or null when there is no such frame. */
  size: { w: number; h: number } | null
  /** True while the stream whose frame is on the canvas is live. */
  live: boolean
  /** The code of the last refused visibility post (`live_off`, `owner_only` ...), null once one is answered or the card does not watch. */
  refusal: string | null
  /** The view was off and is on again, and the gateway has said nothing of this session since. */
  turnedOn: boolean
}

/**
 * Watch `sessionKey`'s live stream while `watch` and the tab is visible, painting its
 * frames into the canvas `canvasRef` holds when each frame is drawn. `sessionKey` is
 * the chat's own session. `run` names a sub-agent of it whose window to watch instead: the
 * gateway checks that the run is that chat's, and answers with the key its frames carry.
 */
export function useComputerUseLive(
  sessionKey: string | null,
  watch: boolean,
  canvasRef: RefObject<HTMLCanvasElement | null>,
  run?: string,
): ComputerUseLiveView {
  const [docVisible, setDocVisible] = useState(documentVisible)
  // The gateway's own spelling of the session, from the visibility answer.
  const [answered, setAnswered] = useState<{ session: string; key: string } | null>(null)
  const [painted, setPainted] = useState<{ session: string; stream: string; app: string; at: number; w: number; h: number } | null>(null)
  const [refusal, setRefusal] = useState<{ session: string; code: string } | null>(null)
  // This card's own visibility client: another card watching the same session keeps
  // its watch when this one stops.
  const [client] = useState(() => `${TAB_ID}:${(cardIds += 1)}`)
  const reopens = useSyncExternalStore(computerUseLiveStore.subscribe, computerUseLiveStore.reopens)
  // The ack after each paint is a server write. 'always', not the default 'online': an
  // offline browser would pause it and send it late, for a frame long replaced. gcTime 0
  // drops each settled ack at once, so a stream keeps no record of the ones before.
  const { mutate: ack } = useMutation({
    mutationFn: ({ session, run: of, stream, seq }: { session: string; run?: string; stream: string; seq: number }) =>
      api.computerUseLiveAck(session, stream, seq, of),
    networkMode: 'always',
    gcTime: 0,
  })

  useEffect(() => {
    const onChange = () => setDocVisible(documentVisible())
    document.addEventListener('visibilitychange', onChange)
    return () => document.removeEventListener('visibilitychange', onChange)
  }, [])

  const watching = watch && docVisible && !!sessionKey
  useEffect(() => {
    if (!watching || !sessionKey) return
    // From here the gateway may send this card a frame; it waits until the card listens.
    const leave = computerUseLiveStore.join()
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const beat = () => {
      const before = computerUseLiveStore.told()
      quiet(postVisibility(sessionKey, true, client, run).then(
        answer => {
          if (stopped) return
          if (!answer?.ok) {
            setAnswered(null)
            if (answer?.code) computerUseLiveStore.refused(sessionKey, answer.code, run)
            setRefusal(answer?.code ? { session: sessionKey, code: answer.code } : null)
            if (answer && FINAL_REFUSALS.includes(answer.code)) return
            timer = setTimeout(beat, heartbeatMs(DEFAULT_HEARTBEAT_S))
            return
          }
          if (answer.session_key) computerUseLiveStore.switchesOn(answer.session_key, before, sessionKey, run)
          setAnswered(answer.session_key ? { session: sessionKey, key: answer.session_key } : null)
          setRefusal(null)
          timer = setTimeout(beat, heartbeatMs(answer.heartbeat_s))
        },
        () => {
          if (!stopped) timer = setTimeout(beat, heartbeatMs(DEFAULT_HEARTBEAT_S))
        },
      ))
    }
    beat()
    return () => {
      stopped = true
      if (timer !== null) clearTimeout(timer)
      setAnswered(null)
      leave()
      // Also after a refused beat: the gateway accepts a leave with the view off, and
      // drops the watch an earlier beat left, so turning the view on starts nothing.
      quiet(postVisibility(sessionKey, false, client, run))
    }
  }, [watching, sessionKey, reopens, client, run])

  // Null as soon as the card stops watching or follows another session.
  const liveKey = watching && answered !== null && answered.session === sessionKey ? answered.key : null
  useEffect(() => {
    if (!liveKey || !sessionKey) return
    let cancelled = false
    const draw = async (frame: ComputerUseLiveFrame) => {
      let img: ImageBitmap | HTMLImageElement
      try { img = await decodeJpeg(frame.jpeg) } catch { return }
      // The card may have stopped watching, or followed another session, meanwhile.
      const canvas = cancelled ? null : canvasRef.current
      const drawn = paintOn(canvas, img, frame.header)
      if (!canvas || !drawn) return
      const { stream, seq, w, h } = frame.header
      setPainted({ session: sessionKey, stream, app: frame.app, at: Date.now(), w, h })
      ack({ session: sessionKey, run, stream, seq })
    }
    const pump = newestWinsPump<ComputerUseLiveFrame>(draw)
    const unsubscribe = computerUseLiveStore.subscribeFrames(liveKey, frame => pump.offer(frame), run)
    return () => {
      cancelled = true
      unsubscribe()
    }
  }, [liveKey, sessionKey, run, canvasRef, ack])

  const status = useSyncExternalStore(
    computerUseLiveStore.subscribe,
    () => computerUseLiveStore.status(liveKey),
  )
  const turnedOn = useSyncExternalStore(
    computerUseLiveStore.subscribe,
    () => computerUseLiveStore.isTurnedOn(liveKey),
  )
  const shown = painted !== null && painted.session === sessionKey ? painted : null
  const live = status?.state === 'live' && shown !== null && shown.stream === status.stream
  // A card that no longer watches does not ask again, so it does not know if this still holds.
  const refused = watching && refusal !== null && refusal.session === sessionKey ? refusal.code : null
  const size = shown ? { w: shown.w, h: shown.h } : null
  return { status, paintedAt: shown?.at ?? null, app: shown?.app || null, size, live, refusal: refused, turnedOn }
}

/**
 * The owner's live view of the window the agent drives (live-stream RFC, "Card").
 *
 * The gateway streams that window to the owner's sockets only while a panel says it
 * watches: this hook posts `visible: true` when the desktop view is open in a visible
 * tab, again every `heartbeat_s` the answer names, and `visible: false` when the panel
 * closes or collapses or the tab is hidden. It paints each frame through the shared
 * decode-and-paint module (`live/livePaint.ts`): one bitmap, the newest frame wins,
 * no replay ring and no buffer of past frames. It acks a frame after it painted it,
 * which is what lets the gateway send the next one.
 *
 * The gateway may send a frame as soon as a `visible: true` post reaches it, and it
 * sends a frame of an unchanged window only once to the panels already watching, while
 * the hook listens only once the answer names the key the frames carry. So from the
 * post to the moment it listens (opening, the chip, a tab shown again, another session,
 * the join after another socket opened) the store keeps the newest frame of each
 * session for it, and hands that one frame over when it listens. It keeps none while no
 * panel of the page watches, and drops it when its stream ends or another stream is
 * named, and when the socket closes or another opens. The last frame it painted stays
 * on the canvas, with the time it was painted, when the stream pauses or ends and while
 * the tab is hidden; that frame belongs to its session. A panel that collapses or closes
 * drops it with its canvas, and keeps no copy: opened again, it shows the relayed
 * screenshot until the next live frame paints. A frame still decoding when the panel
 * stops watching or follows another session is dropped unpainted and unacked.
 *
 * Wire, owner sockets only:
 *   - binary `computer_use_live_frame` frames (`live/liveFrame.ts`), routed here by
 *     `useWebSocket` before the browser card's store sees them. Each names the app it
 *     shows, which the panel's header names while the canvas holds that frame;
 *   - the `computer_use_live` event `{session_key, stream, state, reason}`.
 *
 * A refused visibility post (the view or Computer Use is off, or this is not the
 * owner) is not an error: the panel keeps showing the relayed screenshots. It keeps
 * beating while the view is only off, so turning it on needs no reload, and stops
 * once the gateway says this page is not the owner's, which no beat can change.
 *
 * A session's posts go one at a time, in the order they were made, so a `false`
 * never reaches the gateway before a `true` sent earlier. A socket that opens after
 * the first counts as the panel coming back: it posts `false` and then `true`, so the
 * gateway tells it the state again.
 */
import { useEffect, useState, useSyncExternalStore, type RefObject } from 'react'
import { useMutation } from '@tanstack/react-query'

import { api } from '../api/client'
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
  'no_desktop_session',
  'screen_locked',
  'not_responding',
  'not_driving',
  'not_watched',
  'consent_pending',
  'stalled',
  'busy',
  'disabled',
  'live_off',
  'unsupported',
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
/** The gateway's stream ids are short tokens; anything longer is not one. */
const MAX_STREAM_CHARS = 16
/** The gateway's heartbeat when an answer names none, and the bounds on what it may name. */
export const DEFAULT_HEARTBEAT_S = 10
const MIN_HEARTBEAT_S = 1
const MAX_HEARTBEAT_S = 60

/** A live frame of this view: the common header, and the app it shows ('' when it names none). */
interface ComputerUseLiveFrame extends DecodedLiveFrame<typeof COMPUTER_USE_LIVE_FRAME_TYPE> {
  app: string
}

/** One binary message as a live frame of this view, or null. Its `app` counts only as a
 *  string (the gateway bounds it, `screencast.app_label`), else the frame names
 *  none. The frame still paints and is acked: an unacked one would make the gateway lower
 *  the picture, for a label. */
function decodeComputerUseLiveFrame(buf: ArrayBuffer): ComputerUseLiveFrame | null {
  const frame = decodeLiveFrame(buf, COMPUTER_USE_LIVE_FRAME_TYPE)
  if (!frame) return null
  const app = frame.fields.app
  return { ...frame, app: typeof app === 'string' ? app : '' }
}

type FrameListener = (frame: ComputerUseLiveFrame) => void

const quiet = (p: Promise<unknown>) => { p.catch(() => {}) }

/** Refusals no later beat can turn around: this page is not the owner's. */
const FINAL_REFUSALS: readonly string[] = ['owner_only', 'internal_secret_required']

/** Each session's last visibility post, which the next one waits for. */
const visibilityTails = new Map<string, Promise<unknown>>()
registerModuleStateReset(() => visibilityTails.clear())

function postVisibility(sessionKey: string, visible: boolean): Promise<ComputerUseLiveVisibility | ComputerUseLiveRefusal> {
  const send = () => api.computerUseLiveVisibility(sessionKey, visible)
  const prev = visibilityTails.get(sessionKey)
  const next = prev ? prev.then(send, send) : send()
  visibilityTails.set(sessionKey, next)
  const done = () => { if (visibilityTails.get(sessionKey) === next) visibilityTails.delete(sessionKey) }
  next.then(done, done)
  return next
}

/** The live frames and states the socket delivers, by the gateway's session key. */
export class ComputerUseLiveStore {
  private statuses = new Map<string, ComputerUseLiveStatus>()
  private frameListeners = new Map<string, Set<FrameListener>>()
  /** The newest frame of each session no listener took, kept while a panel joins. */
  private waiting = new Map<string, ComputerUseLiveFrame>()
  /** One token per panel of this page that watches, or is about to. */
  private joins = new Set<object>()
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
      this.notify()
    }
    const ls = this.frameListeners.get(key)
    if (ls) for (const l of ls) l(frame)
    else if (this.joins.size > 0) this.waiting.set(key, frame)
    return true
  }

  /** A panel of this page watches, or is about to: until it listens, the newest frame of
   *  each session waits for it. The returned call ends that; once the last panel's ends,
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
    this.notify()
  }

  /** The socket closed: what it said may be stale, so the panel stops calling a stream live. */
  reset(): void {
    this.waiting.clear()
    if (this.statuses.size === 0) return
    this.statuses.clear()
    this.notify()
  }

  /** A socket opened. One after the first may replace a socket whose close this page
   *  never saw, so what the earlier one said is dropped, and every watching panel joins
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

  subscribeFrames(sessionKey: string, cb: FrameListener): () => void {
    let set = this.frameListeners.get(sessionKey)
    if (!set) { set = new Set(); this.frameListeners.set(sessionKey, set) }
    set.add(cb)
    // A frame that came before this listener: it takes it, so no later one paints it again.
    const waiting = this.waiting.get(sessionKey)
    if (waiting) {
      this.waiting.delete(sessionKey)
      cb(waiting)
    }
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
  /** The stream's state, or null while no stream has run for this panel. */
  status: ComputerUseLiveStatus | null
  /** Wall-clock ms the canvas painted the live frame it holds for this session, or null. */
  paintedAt: number | null
  /** The app that frame names, or null when it names none or there is no such frame. */
  app: string | null
  /** True while the stream whose frame is on the canvas is live. */
  live: boolean
}

/**
 * Watch `sessionKey`'s live stream while `open` and the tab is visible, painting
 * its frames into `canvasRef`. `sessionKey` is the session the relayed frames name.
 */
export function useComputerUseLive(
  sessionKey: string | null,
  open: boolean,
  canvasRef: RefObject<HTMLCanvasElement | null>,
): ComputerUseLiveView {
  const [docVisible, setDocVisible] = useState(documentVisible)
  // The gateway's own spelling of the session, from the visibility answer.
  const [answered, setAnswered] = useState<{ session: string; key: string } | null>(null)
  const [painted, setPainted] = useState<{ session: string; stream: string; app: string; at: number } | null>(null)
  const reopens = useSyncExternalStore(computerUseLiveStore.subscribe, computerUseLiveStore.reopens)
  // The ack after each paint is a server write. 'always', not the default 'online': an
  // offline browser would pause it and send it late, for a frame long replaced. gcTime 0
  // drops each settled ack at once, so a stream keeps no record of the ones before.
  const { mutate: ack } = useMutation({
    mutationFn: ({ key, stream, seq }: { key: string; stream: string; seq: number }) =>
      api.computerUseLiveAck(key, stream, seq),
    networkMode: 'always',
    gcTime: 0,
  })

  useEffect(() => {
    const onChange = () => setDocVisible(documentVisible())
    document.addEventListener('visibilitychange', onChange)
    return () => document.removeEventListener('visibilitychange', onChange)
  }, [])

  const watching = open && docVisible && !!sessionKey
  useEffect(() => {
    if (!watching || !sessionKey) return
    // From here the gateway may send this panel a frame; it waits until the panel listens.
    const leave = computerUseLiveStore.join()
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const beat = () => {
      quiet(postVisibility(sessionKey, true).then(
        answer => {
          if (stopped) return
          if (!answer?.ok) {
            setAnswered(null)
            if (answer && FINAL_REFUSALS.includes(answer.code)) return
            timer = setTimeout(beat, heartbeatMs(DEFAULT_HEARTBEAT_S))
            return
          }
          setAnswered(answer.session_key ? { session: sessionKey, key: answer.session_key } : null)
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
      quiet(postVisibility(sessionKey, false))
    }
  }, [watching, sessionKey, reopens])

  // Null as soon as the panel stops watching or follows another session.
  const liveKey = watching && answered !== null && answered.session === sessionKey ? answered.key : null
  useEffect(() => {
    if (!liveKey || !sessionKey) return
    let cancelled = false
    const draw = async (frame: ComputerUseLiveFrame) => {
      let img: ImageBitmap | HTMLImageElement
      try { img = await decodeJpeg(frame.jpeg) } catch { return }
      // The panel may have stopped watching, or followed another session, meanwhile.
      const canvas = cancelled ? null : canvasRef.current
      const drawn = paintOn(canvas, img, frame.header)
      if (!canvas || !drawn) return
      const { stream, seq } = frame.header
      setPainted({ session: sessionKey, stream, app: frame.app, at: Date.now() })
      ack({ key: liveKey, stream, seq })
    }
    const pump = newestWinsPump<ComputerUseLiveFrame>(draw)
    const unsubscribe = computerUseLiveStore.subscribeFrames(liveKey, frame => pump.offer(frame))
    return () => {
      cancelled = true
      unsubscribe()
    }
  }, [liveKey, sessionKey, canvasRef, ack])

  // A collapsed or closed panel unmounts its canvas, and the one mounted when it opens
  // again starts blank: the frame painted on the old one is no longer shown.
  useEffect(() => {
    if (!open) setPainted(null)
  }, [open])

  const status = useSyncExternalStore(
    computerUseLiveStore.subscribe,
    () => computerUseLiveStore.status(liveKey),
  )
  const shown = painted !== null && painted.session === sessionKey ? painted : null
  const live = status?.state === 'live' && shown !== null && shown.stream === status.stream
  return { status, paintedAt: shown?.at ?? null, app: shown?.app || null, live }
}

/**
 * The live-browser frame wire format and the in-memory frame ring.
 *
 * A frame is ONE binary websocket message from the gateway relay
 * (`browser_harness/screencast.py`), in the shared live-frame shape
 * (`../live/liveFrame`). On top of the common header a browser frame carries
 * the password-box rectangles the card paints over before anyone sees the
 * frame.
 *
 * Pure functions only, no DOM and no React: `useWebSocket` calls
 * `decodeBrowserFrame` on every binary message, and the card's canvas paints
 * what the ring holds. Every field is checked before it is trusted, because
 * the header is whatever answered the socket: a frame that fails a check is
 * dropped, never half-applied.
 */

import { decodeLiveFrame, encodeLiveFrame, isFiniteInt, type LiveFrameHeader } from '../live/liveFrame'

/** The JSON header in front of the JPEG: the common live-frame fields plus the mask. */
export interface BrowserFrameHeader extends LiveFrameHeader<'browser_frame'> {
  /** Password-field boxes `[x, y, w, h]` in frame pixels, painted over by the card. */
  mask: MaskRect[]
}

export type MaskRect = readonly [number, number, number, number]

/** One decoded frame: its checked header and the JPEG bytes, not yet an image. */
export interface DecodedBrowserFrame {
  header: BrowserFrameHeader
  jpeg: Uint8Array
  /** Wall-clock ms when the frame was decoded; the replay keeps its spacing from this. */
  receivedAt: number
}

function readMask(raw: unknown, w: number, h: number): MaskRect[] | null {
  if (raw === undefined || raw === null) return []
  if (!Array.isArray(raw)) return null
  const out: MaskRect[] = []
  for (const r of raw) {
    if (!Array.isArray(r) || r.length !== 4) return null
    const [x, y, rw, rh] = r as unknown[]
    if (!isFiniteInt(x, 0, w) || !isFiniteInt(y, 0, h) || !isFiniteInt(rw, 0, w) || !isFiniteInt(rh, 0, h)) return null
    out.push([x, y, rw, rh])
  }
  return out
}

/**
 * Decode one binary websocket message into a browser frame, or `null` when the
 * bytes are not a well-formed browser frame: the common header through
 * `decodeLiveFrame`, then the mask, which must lie inside the frame.
 */
export function decodeBrowserFrame(buf: ArrayBuffer, now: number = Date.now()): DecodedBrowserFrame | null {
  const frame = decodeLiveFrame(buf, 'browser_frame', now)
  if (!frame) return null
  const mask = readMask(frame.fields.mask, frame.header.w, frame.header.h)
  if (mask === null) return null
  return { header: { ...frame.header, mask }, jpeg: frame.jpeg, receivedAt: frame.receivedAt }
}

/**
 * Encode a frame the way the relay does. Used by the tests and by nothing in
 * production: the dashboard only ever reads frames.
 */
export function encodeBrowserFrame(header: Omit<BrowserFrameHeader, 'type' | 'mask' | 'stream'> & { mask?: MaskRect[]; stream?: string }, jpeg: Uint8Array): ArrayBuffer {
  return encodeLiveFrame({ type: 'browser_frame', ...header, stream: header.stream ?? '', mask: header.mask ?? [] }, jpeg)
}

/**
 * The frames a turn keeps for Replay, bounded by count AND bytes so a long
 * session at 60 fps cannot grow the heap without limit. Memory only, for the
 * life of the page (RFC open question 1): a reload loses the replay, never a
 * screenshot the agent wrote to disk.
 */
export class FrameRing {
  private frames: DecodedBrowserFrame[] = []
  private bytes = 0

  constructor(
    public readonly maxFrames: number = DEFAULT_RING_FRAMES,
    public readonly maxBytes: number = DEFAULT_RING_BYTES,
  ) {}

  push(frame: DecodedBrowserFrame): void {
    this.frames.push(frame)
    this.bytes += frame.jpeg.byteLength
    while (this.frames.length > this.maxFrames || (this.bytes > this.maxBytes && this.frames.length > 1)) {
      const dropped = this.frames.shift()
      if (dropped) this.bytes -= dropped.jpeg.byteLength
    }
  }

  /** Drop every frame: the store evicts the rings of turns too old to replay. */
  clear(): void {
    this.frames = []
    this.bytes = 0
  }

  get length(): number { return this.frames.length }
  get byteLength(): number { return this.bytes }
  get last(): DecodedBrowserFrame | null { return this.frames[this.frames.length - 1] ?? null }
  /** A snapshot of the frames, oldest first, for a replay to walk. */
  all(): readonly DecodedBrowserFrame[] { return this.frames.slice() }
}

/** 10 minutes at 30 fps rounded down, or 48 MB, whichever bites first. */
export const DEFAULT_RING_FRAMES = 1800
export const DEFAULT_RING_BYTES = 48 * 1024 * 1024

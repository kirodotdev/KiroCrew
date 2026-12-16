/**
 * The binary live-frame wire format every live view reads.
 *
 * A frame is ONE binary websocket message from the gateway
 * (`kiro_crew/live_frames.py`): a 4-byte big-endian header length, a UTF-8
 * JSON header, then the JPEG bytes. The header names the view the frame is for
 * (`type`), the session it belongs to, the stream it came from, its sequence
 * number (which the card acks so the gateway can pace the stream) and the
 * JPEG's size. A view adds its own fields after those and checks them itself.
 *
 * Pure functions only, no DOM and no React. Every common field is checked
 * before it is trusted, because the header is whatever answered the socket: a
 * frame that fails a check is dropped, never half-applied.
 */

/** The header fields every live view shares. Mirrors `live_frames.frame_header`. */
export interface LiveFrameHeader<T extends string = string> {
  type: T
  session_key: string
  /**
   * Which stream the frame came from. `seq` restarts at 1 with every stream,
   * so a card scopes its ack dedup to `(stream, seq)`. Empty when an older
   * gateway omits it.
   */
  stream: string
  seq: number
  /** JPEG width and height in pixels. */
  w: number
  h: number
}

/** One decoded frame: its checked common header, the raw header object, and the JPEG bytes. */
export interface DecodedLiveFrame<T extends string = string> {
  header: LiveFrameHeader<T>
  /** The parsed header as sent; only the fields in `header` have been checked. */
  fields: Readonly<Record<string, unknown>>
  jpeg: Uint8Array
  /** Wall-clock ms when the frame was decoded. */
  receivedAt: number
}

/** The header length prefix is 4 bytes; a header can be no larger than this. */
export const MAX_HEADER_BYTES = 64 * 1024

const HEADER_PREFIX_BYTES = 4

/** A frame dimension the gateway could plausibly send; anything else is a bad header. */
const MAX_FRAME_EDGE = 16_384
/** A stream id is 8 hex chars; anything much longer is not a header the gateway wrote. */
const MAX_STREAM_ID_CHARS = 64

export function isFiniteInt(v: unknown, min: number, max: number): v is number {
  return typeof v === 'number' && Number.isInteger(v) && v >= min && v <= max
}

/**
 * Decode one binary websocket message into a frame of `frameType`, or `null`
 * when the bytes are not a well-formed frame of that type. The caller drops a
 * `null` silently: a malformed frame is a bug upstream, and a frame that paints
 * wrong is worse than a frame that never shows.
 */
export function decodeLiveFrame<T extends string>(buf: ArrayBuffer, frameType: T, now: number = Date.now()): DecodedLiveFrame<T> | null {
  if (buf.byteLength < HEADER_PREFIX_BYTES + 2) return null
  const view = new DataView(buf)
  const headerLen = view.getUint32(0, false)
  if (headerLen === 0 || headerLen > MAX_HEADER_BYTES || HEADER_PREFIX_BYTES + headerLen > buf.byteLength) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(new Uint8Array(buf, HEADER_PREFIX_BYTES, headerLen)))
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') return null
  const h = parsed as Record<string, unknown>
  if (h.type !== frameType) return null
  if (typeof h.session_key !== 'string' || !h.session_key) return null
  if (h.stream !== undefined && (typeof h.stream !== 'string' || h.stream.length > MAX_STREAM_ID_CHARS)) return null
  if (!isFiniteInt(h.seq, 0, Number.MAX_SAFE_INTEGER)) return null
  if (!isFiniteInt(h.w, 1, MAX_FRAME_EDGE) || !isFiniteInt(h.h, 1, MAX_FRAME_EDGE)) return null
  const jpeg = new Uint8Array(buf, HEADER_PREFIX_BYTES + headerLen)
  if (jpeg.byteLength === 0) return null
  return {
    header: { type: frameType, session_key: h.session_key, stream: typeof h.stream === 'string' ? h.stream : '', seq: h.seq, w: h.w, h: h.h },
    fields: h,
    jpeg,
    receivedAt: now,
  }
}

/**
 * Encode a frame the way the gateway does. Used by the tests and by nothing in
 * production: the dashboard only ever reads frames.
 */
export function encodeLiveFrame(header: Readonly<Record<string, unknown>>, jpeg: Uint8Array): ArrayBuffer {
  const json = new TextEncoder().encode(JSON.stringify(header))
  const out = new Uint8Array(HEADER_PREFIX_BYTES + json.byteLength + jpeg.byteLength)
  new DataView(out.buffer).setUint32(0, json.byteLength, false)
  out.set(json, HEADER_PREFIX_BYTES)
  out.set(jpeg, HEADER_PREFIX_BYTES + json.byteLength)
  return out.buffer
}

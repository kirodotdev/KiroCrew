import { afterEach, describe, it, expect, vi } from 'vitest'

import {
  decodeBrowserFrame, encodeBrowserFrame, FrameRing,
  type DecodedBrowserFrame,
} from '../hooks/useBrowserLive.frame'
import { decodeLiveFrame, encodeLiveFrame, MAX_HEADER_BYTES } from '../live/liveFrame'
import { decodeJpeg, newestWinsPump } from '../live/livePaint'

afterEach(() => {
  vi.unstubAllGlobals()
})

/** A few bytes that stand in for a JPEG; the decoder never looks inside. */
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 0xff, 0xd9])

const header = (over: Partial<{ session_key: string; seq: number; w: number; h: number; mask: [number, number, number, number][] }> = {}) =>
  ({ session_key: 'sess-1', seq: 7, w: 1280, h: 800, ...over })

/** Encode with an arbitrary header object, so the tests can send malformed ones. */
function rawFrame(headerObj: unknown, jpeg: Uint8Array = JPEG): ArrayBuffer {
  const json = new TextEncoder().encode(JSON.stringify(headerObj))
  const out = new Uint8Array(4 + json.byteLength + jpeg.byteLength)
  new DataView(out.buffer).setUint32(0, json.byteLength, false)
  out.set(json, 4)
  out.set(jpeg, 4 + json.byteLength)
  return out.buffer
}

describe('decodeBrowserFrame', () => {
  it('round-trips the relay encoding: header fields, mask and the JPEG bytes', () => {
    const buf = encodeBrowserFrame(header({ mask: [[10, 20, 100, 30]] }), JPEG)
    const f = decodeBrowserFrame(buf, 1234)
    expect(f).not.toBeNull()
    expect(f!.header).toEqual({ type: 'browser_frame', session_key: 'sess-1', stream: '', seq: 7, w: 1280, h: 800, mask: [[10, 20, 100, 30]] })
    expect(Array.from(f!.jpeg)).toEqual(Array.from(JPEG))
    expect(f!.receivedAt).toBe(1234)
  })

  it('reads the header length as big-endian', () => {
    const buf = encodeBrowserFrame(header(), JPEG)
    const len = new DataView(buf).getUint32(0, false)
    expect(len).toBe(new TextEncoder().encode(JSON.stringify({ type: 'browser_frame', ...header(), stream: '', mask: [] })).byteLength)
  })

  it('treats a missing mask as no mask', () => {
    const f = decodeBrowserFrame(rawFrame({ type: 'browser_frame', ...header() }))
    expect(f!.header.mask).toEqual([])
  })

  it.each<[string, ArrayBuffer]>([
    ['too short to hold a length prefix', new Uint8Array([0, 0]).buffer],
    ['header length past the end', (() => { const b = new Uint8Array(12); new DataView(b.buffer).setUint32(0, 500, false); return b.buffer })()],
    ['header length zero', (() => { const b = new Uint8Array(12); return b.buffer })()],
    ['header length above the cap', (() => { const b = new Uint8Array(16); new DataView(b.buffer).setUint32(0, MAX_HEADER_BYTES + 1, false); return b.buffer })()],
    ['header is not JSON', (() => { const j = new TextEncoder().encode('{nope'); const b = new Uint8Array(4 + j.length + 3); new DataView(b.buffer).setUint32(0, j.length, false); b.set(j, 4); return b.buffer })()],
    ['wrong type', rawFrame({ type: 'computer_use_frame', ...header() })],
    ['no session key', rawFrame({ type: 'browser_frame', ...header({ session_key: '' }) })],
    ['negative seq', rawFrame({ type: 'browser_frame', ...header({ seq: -1 }) })],
    ['fractional seq', rawFrame({ type: 'browser_frame', ...header({ seq: 1.5 }) })],
    ['zero width', rawFrame({ type: 'browser_frame', ...header({ w: 0 }) })],
    ['absurd height', rawFrame({ type: 'browser_frame', ...header({ h: 100_000 }) })],
    ['mask rect with three numbers', rawFrame({ type: 'browser_frame', ...header(), mask: [[1, 2, 3]] })],
    ['mask rect outside the frame', rawFrame({ type: 'browser_frame', ...header(), mask: [[2000, 0, 1, 1]] })],
    ['mask that is not an array', rawFrame({ type: 'browser_frame', ...header(), mask: 'none' })],
    ['no JPEG bytes after the header', rawFrame({ type: 'browser_frame', ...header() }, new Uint8Array(0))],
  ])('drops a frame whose %s', (_label, buf) => {
    expect(decodeBrowserFrame(buf)).toBeNull()
  })

  it('refuses a header that is not valid UTF-8 rather than guessing', () => {
    const bad = new Uint8Array([0xff, 0xfe, 0x7b, 0x7d])
    const b = new Uint8Array(4 + bad.length + 2)
    new DataView(b.buffer).setUint32(0, bad.length, false)
    b.set(bad, 4)
    expect(decodeBrowserFrame(b.buffer)).toBeNull()
  })
})

describe('FrameRing', () => {
  const frame = (seq: number, bytes = 10): DecodedBrowserFrame => ({
    header: { type: 'browser_frame', session_key: 's', seq, w: 10, h: 10, mask: [] },
    jpeg: new Uint8Array(bytes),
    receivedAt: seq,
  })

  it('keeps the newest frames up to the count cap', () => {
    const ring = new FrameRing(3, 10_000)
    for (let i = 0; i < 5; i++) ring.push(frame(i))
    expect(ring.all().map(f => f.header.seq)).toEqual([2, 3, 4])
    expect(ring.last?.header.seq).toBe(4)
    expect(ring.length).toBe(3)
  })

  it('evicts by bytes too, but always keeps the newest frame', () => {
    const ring = new FrameRing(100, 25)
    ring.push(frame(1, 10))
    ring.push(frame(2, 10))
    ring.push(frame(3, 10))
    expect(ring.all().map(f => f.header.seq)).toEqual([2, 3])
    expect(ring.byteLength).toBe(20)
    ring.push(frame(4, 1000))
    expect(ring.all().map(f => f.header.seq)).toEqual([4])
  })

  it('all() is a snapshot: a later push does not change it', () => {
    const ring = new FrameRing()
    ring.push(frame(1))
    const snap = ring.all()
    ring.push(frame(2))
    expect(snap.length).toBe(1)
  })
})

describe('the stream id on the header', () => {
  it('is carried through, and a header without one reads as the empty stream', () => {
    const buf = encodeBrowserFrame({ ...header(), stream: 'a1b2c3d4' }, JPEG)
    expect(decodeBrowserFrame(buf)!.header.stream).toBe('a1b2c3d4')
    expect(decodeBrowserFrame(rawFrame({ type: 'browser_frame', ...header() }))!.header.stream).toBe('')
  })

  it('refuses a stream id that is not a short string', () => {
    expect(decodeBrowserFrame(rawFrame({ type: 'browser_frame', ...header(), stream: 7 }))).toBeNull()
    expect(decodeBrowserFrame(rawFrame({ type: 'browser_frame', ...header(), stream: 'x'.repeat(65) }))).toBeNull()
  })
})

describe('FrameRing.clear', () => {
  it('drops every frame and the byte count', () => {
    const ring = new FrameRing(10, 1_000_000)
    ring.push(decodeBrowserFrame(encodeBrowserFrame(header(), JPEG))!)
    expect(ring.length).toBe(1)
    ring.clear()
    expect(ring.length).toBe(0)
    expect(ring.byteLength).toBe(0)
    expect(ring.last).toBeNull()
  })
})

/** The shared decoder every live view's frame goes through (`live/liveFrame.ts`). */
describe('decodeLiveFrame', () => {
  const common = { session_key: 'sess-1', stream: 'a1b2c3d4', seq: 4, w: 640, h: 400 }

  it('reads the common header of the type it is asked for and hands back the view fields as sent', () => {
    const buf = encodeLiveFrame({ type: 'some_view', ...common, app: 'Notes' }, JPEG)
    const f = decodeLiveFrame(buf, 'some_view', 99)
    expect(f).not.toBeNull()
    expect(f!.header).toEqual({ type: 'some_view', ...common })
    expect(f!.fields.app).toBe('Notes')
    expect(Array.from(f!.jpeg)).toEqual(Array.from(JPEG))
    expect(f!.receivedAt).toBe(99)
  })

  it('refuses a frame whose header names another view', () => {
    const browser = encodeLiveFrame({ type: 'browser_frame', ...common, mask: [] }, JPEG)
    expect(decodeLiveFrame(browser, 'some_view')).toBeNull()
    expect(decodeLiveFrame(browser, 'browser_frame')).not.toBeNull()
    const other = encodeLiveFrame({ type: 'some_view', ...common }, JPEG)
    expect(decodeLiveFrame(other, 'browser_frame')).toBeNull()
  })

  it('refuses a header with no type at all', () => {
    expect(decodeLiveFrame(encodeLiveFrame({ ...common }, JPEG), 'some_view')).toBeNull()
  })

  it('reads a missing stream as empty', () => {
    const { stream: _omit, ...noStream } = common
    void _omit
    expect(decodeLiveFrame(encodeLiveFrame({ type: 'some_view', ...noStream }, JPEG), 'some_view')!.header.stream).toBe('')
  })
})

/** A draw that settles only when the test says so, recording what it was asked to paint. */
function heldDraw() {
  const drawn: number[] = []
  const pending: Array<() => void> = []
  const draw = vi.fn((frame: number) => new Promise<void>((resolve) => { drawn.push(frame); pending.push(resolve) }))
  const finishOne = async () => { pending.shift()?.(); for (let i = 0; i < 5; i += 1) await Promise.resolve() }
  return { draw, drawn, finishOne }
}

describe('newestWinsPump', () => {
  it('draws one frame at a time and skips every frame offered while a draw is in flight but the newest', async () => {
    const { draw, drawn, finishOne } = heldDraw()
    const pump = newestWinsPump(draw)
    pump.offer(1)
    pump.offer(2)
    pump.offer(3)
    expect(drawn).toEqual([1])
    await finishOne()
    expect(drawn).toEqual([1, 3])
    await finishOne()
    expect(draw).toHaveBeenCalledTimes(2)
  })

  it('draws again when a frame comes after the pump went idle', async () => {
    const { drawn, draw, finishOne } = heldDraw()
    const pump = newestWinsPump(draw)
    pump.offer(1)
    await finishOne()
    pump.offer(2)
    expect(drawn).toEqual([1, 2])
  })

  it('drops a frame whose draw fails and still paints the next one', async () => {
    let calls = 0
    const painted: number[] = []
    const pump = newestWinsPump(async (frame: number) => {
      calls += 1
      if (calls === 1) throw new Error('paint')
      painted.push(frame)
    })
    pump.offer(1)
    for (let i = 0; i < 5; i += 1) await Promise.resolve()
    pump.offer(2)
    for (let i = 0; i < 5; i += 1) await Promise.resolve()
    expect(painted).toEqual([2])
  })
})

describe('decodeJpeg', () => {
  it('hands the bytes to createImageBitmap as a JPEG blob', async () => {
    const bitmap = { close: vi.fn() }
    const create = vi.fn(async () => bitmap)
    vi.stubGlobal('createImageBitmap', create)
    expect(await decodeJpeg(new Uint8Array([1, 2, 3]))).toBe(bitmap)
    const blob = create.mock.calls[0][0] as unknown as Blob
    expect(blob.type).toBe('image/jpeg')
    expect(blob.size).toBe(3)
  })

  /** An Image that loads, or fails, as soon as its src is set; the blob URL calls are recorded. */
  const imageRoute = (outcome: 'load' | 'error') => {
    const urls = { made: [] as Blob[], revoked: [] as string[] }
    vi.stubGlobal('createImageBitmap', undefined)
    vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => { urls.made.push(blob as Blob); return 'blob:frame' })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => { urls.revoked.push(url) })
    class FakeImage {
      onload: (() => void) | null = null
      onerror: (() => void) | null = null
      set src(_url: string) { queueMicrotask(() => (outcome === 'load' ? this.onload?.() : this.onerror?.())) }
    }
    vi.stubGlobal('Image', FakeImage)
    return urls
  }

  it('falls back to an Image from a blob URL, and lets the URL go once it loads', async () => {
    const urls = imageRoute('load')
    const img = await decodeJpeg(new Uint8Array([1, 2, 3]))
    expect(img).toBeInstanceOf(Image)
    expect(urls.made[0].type).toBe('image/jpeg')
    expect(urls.revoked).toEqual(['blob:frame'])
    vi.restoreAllMocks()
  })

  it('rejects when the Image cannot decode the frame, and still lets the URL go', async () => {
    const urls = imageRoute('error')
    await expect(decodeJpeg(new Uint8Array([1, 2, 3]))).rejects.toThrow('decode')
    expect(urls.revoked).toEqual(['blob:frame'])
    vi.restoreAllMocks()
  })
})

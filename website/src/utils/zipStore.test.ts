import { describe, expect, it } from 'vitest'
import { crc32, zipStore } from './zipStore'

const enc = new TextEncoder()

/** Read the archive back the way an unzip tool does: from the end record,
 *  through the central directory, to each local header and its bytes. */
function unzip(buf: ArrayBuffer): { name: string; bytes: Uint8Array; crc: number }[] {
  const v = new DataView(buf)
  const endAt = buf.byteLength - 22
  expect(v.getUint32(endAt, true)).toBe(0x06054b50)
  const count = v.getUint16(endAt + 10, true)
  let at = v.getUint32(endAt + 16, true)
  const out = []
  for (let i = 0; i < count; i++) {
    expect(v.getUint32(at, true)).toBe(0x02014b50)
    expect(v.getUint16(at + 10, true)).toBe(0)
    const crc = v.getUint32(at + 16, true)
    const size = v.getUint32(at + 24, true)
    const nameLen = v.getUint16(at + 28, true)
    const local = v.getUint32(at + 42, true)
    const name = new TextDecoder().decode(new Uint8Array(buf, at + 46, nameLen))
    expect(v.getUint32(local, true)).toBe(0x04034b50)
    expect(v.getUint32(local + 14, true)).toBe(crc)
    const localNameLen = v.getUint16(local + 26, true)
    const start = local + 30 + localNameLen + v.getUint16(local + 28, true)
    out.push({ name, bytes: new Uint8Array(buf.slice(start, start + size)), crc })
    at += 46 + nameLen
  }
  return out
}

describe('zipStore', () => {
  it('computes the standard CRC-32 check value', () => {
    expect(crc32(enc.encode('123456789'))).toBe(0xcbf43926)
    expect(crc32(new Uint8Array())).toBe(0)
  })

  it('stores every file in order, with its name, bytes and checksum', async () => {
    const files = [
      { name: 'kiro-crew-wrapped-2026-1.png', bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0, 255]) },
      { name: 'kiro-crew-wrapped-2026-2.png', bytes: new Uint8Array([1, 2, 3]) },
      { name: '回顾.png', bytes: new Uint8Array() },
    ]
    const blob = zipStore(files, new Date(2026, 11, 15, 14, 3, 8))
    expect(blob.type).toBe('application/zip')
    const back = unzip(await blob.arrayBuffer())

    expect(back.map(f => f.name)).toEqual(files.map(f => f.name))
    back.forEach((f, i) => {
      expect(Array.from(f.bytes)).toEqual(Array.from(files[i].bytes))
      expect(f.crc).toBe(crc32(files[i].bytes))
    })
  })

  it('writes the given time as an MS-DOS date and time', async () => {
    const buf = await zipStore([{ name: 'a', bytes: new Uint8Array([7]) }], new Date(2026, 11, 15, 14, 3, 8)).arrayBuffer()
    const v = new DataView(buf)
    expect(v.getUint16(10, true)).toBe((14 << 11) | (3 << 5) | 4)
    expect(v.getUint16(12, true)).toBe(((2026 - 1980) << 9) | (12 << 5) | 15)
  })
})
